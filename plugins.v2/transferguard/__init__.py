import json
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from jinja2 import Template

from app.plugins import _PluginBase
from app.schemas.event import (
    TransferOverwriteCheckEventData,
    TransferRenameEventData,
)
from app.schemas.types import ChainEventType
from app.sdk.events import Event, eventmanager
from app.sdk.logging import logger

# 年份区间：集号落在这个区间的一律不当集号（防止 [2012]、2021 这类被当成 EP）
_YEAR_MIN = 1900
_YEAR_MAX = 2099

# 中文数字 → 阿拉伯数字：中文命名里「第二季第五集」「第十集」很常见
_CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3,
              "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_CN_UNITS = {"十": 10, "百": 100, "千": 1000}
# 季/集字段允许的写法：阿拉伯数字（含全角）或中文数字
_NUM = r"[0-9０-９]{1,4}|[零〇一二两三四五六七八九十百千]{1,4}"

DEFAULT_EPISODE_PATTERNS = [
    # 中文「第N季第M集」必须排在「第n集」之前，否则季号会被丢成 1
    {"name": "第n季第m集", "regex": r"第\s*(%s)\s*季[^0-9０-９第]{0,6}第\s*(%s)\s*[集话話]" % (_NUM, _NUM), "season": 1, "episode": 2},
    # 多集连写 S01E01E02 / S01E01-E02-E03，必须先于 SxxExx（否则被当成单集）
    {"name": "SxxExx多集", "regex": r"(?i)\bS(\d{1,2})[ ._-]?E(\d{1,3})(?:[ ._-]?E\d{1,3})+\b", "season": 1, "episode": 2},
    {"name": "SxxExx", "regex": r"(?i)\bS(\d{1,2})[ ._-]?E(\d{1,3})\b", "season": 1, "episode": 2},
    {"name": "SxxExx范围", "regex": r"(?i)\bS(\d{1,2})E(\d{1,3})\s*-\s*E?(\d{1,3})", "season": 1, "episode": 2},
    # S02EP05 / S02.EP05：E 与集号之间多一个 P，SxxExx 匹配不到
    {"name": "SxxEPxx", "regex": r"(?i)\bS(\d{1,2})[ ._-]?EP(\d{1,3})\b", "season": 1, "episode": 2},
    # Season 2 Episode 5 / Season.02.Ep.05
    {"name": "SeasonXEpisodeY", "regex": r"(?i)\bSeason[\s._-]*(\d{1,2})[\s._-]*(?:Episode|Ep)[\s._-]*(\d{1,3})\b", "season": 1, "episode": 2},
    # 1x05：前后都要求词边界，避免把 2023x264 这类编码串当成季集
    {"name": "NxNN", "regex": r"(?i)(?<!\w)(\d{1,2})[xX](\d{1,3})(?!\w)", "season": 1, "episode": 2},
    {"name": "Exx-Exx", "regex": r"(?i)\bEP?(\d{1,3})\s*-\s*EP?(\d{1,3})", "season": 0, "episode": 1},
    {"name": "EPnn", "regex": r"(?i)\bEP(\d{1,3})\b", "season": 0, "episode": 1},
    {"name": "Enn", "regex": r"(?i)(?:^|[\s._-])E(\d{1,3})(?:[\s._\]\[-]|$)", "season": 0, "episode": 1},
    {"name": "方括号集号", "regex": r"\[(\d{1,4})\]", "season": 0, "episode": 1},
    {"name": "连字符集号", "regex": r"\s-\s(\d{1,4})(?:\s|\[|\.|$)", "season": 0, "episode": 1},
    # 集数区间要先于「第n集」，否则「第5-6集」只会取到 5 之外还漏判
    {"name": "第n-m集", "regex": r"第\s*(%s)\s*[-~]\s*(%s)\s*[集话話]" % (_NUM, _NUM), "season": 0, "episode": 1},
    {"name": "第n集", "regex": r"第\s*(%s)\s*[集话話]" % _NUM, "season": 0, "episode": 1},
]

DEFAULT_JUNK_PATTERNS = [
    r"(?i)\bsample\b",
    r"(?i)\btrailer\b",
    r"预告",
    r"花絮",
    r"\.exe$",
    r"\.rar$",
    r"\.nfo$",
    r"\.txt$",
    r"\.jpg$",
    r"\.png$",
]

DEFAULT_CONFIG = {
    "enabled": False,
    "rescue_by_episode": True,
    "guard_overwrite": True,
    "log_decisions": True,
    "episode_patterns": json.dumps(DEFAULT_EPISODE_PATTERNS, ensure_ascii=False, indent=1),
    "junk_patterns": json.dumps(DEFAULT_JUNK_PATTERNS, ensure_ascii=False, indent=1),
}

# 路径分隔符与 Windows 保留字符，出现在标题里会污染目标路径
_UNSAFE_PATH_CHARS = re.compile(r'[\\/:*?"<>|\r\n\t]')


class TransferGuard(_PluginBase):
    """
    整理守卫插件

    解决整理入库时的两类数据丢失：
      1. 撞名覆盖：多集被判成同一部电影 → 目标文件名相同 → 后写覆盖前写（丢集）
      2. 集号缺失：模板没有集号字段时，同一部剧所有文件生成同名

    做法：
      · TransferRename        解析源文件集号；目标名里没有集号时改写成 TV 风格唯一名
      · TransferOverwriteCheck 源/目标不是同一集 → 拒绝覆盖（源文件留在下载目录，不丢）
      · 所有判定写决策日志，积累后可反过来补充规则库
    """

    plugin_name = "整理守卫"
    plugin_desc = "整理剧集出现一季只入库一集、集号缺失或跨集同名覆盖时安装：补全集号并在覆盖前拦截跨集覆盖，不改不删源文件。"
    plugin_icon = "https://raw.githubusercontent.com/WilsonBryanz/MoviePilot-Plugins/main/icons/TransferGuard.png"
    plugin_version = "1.2.0"
    plugin_author = "WilsonBryanz"
    # 项目主页：本插件不提供独立数据页，宿主「进入项目主页」菜单在 repo_url 为空时
    # 回退到本字段。填仓库地址才能跳到正确的 GitHub 项目，个人主页会跳错。
    author_url = "https://github.com/WilsonBryanz/MoviePilot-Plugins"
    plugin_config_prefix = "transferguard_"
    auth_level = 1

    _enabled: bool = False
    _rescue_by_episode: bool = True
    _guard_overwrite: bool = True
    _log_decisions: bool = True
    _episode_patterns: List[Dict[str, Any]] = []
    _junk_patterns: List[str] = []
    _log_path: str = ""
    _log_max_bytes: int = 8 * 1024 * 1024

    # ------------------------------------------------------------ 生命周期

    def init_plugin(self, config: dict = None):
        cfg = dict(DEFAULT_CONFIG)
        if config:
            cfg.update(config)
        self._enabled = bool(cfg.get("enabled"))
        self._rescue_by_episode = bool(cfg.get("rescue_by_episode", True))
        self._guard_overwrite = bool(cfg.get("guard_overwrite", True))
        self._log_decisions = bool(cfg.get("log_decisions", True))
        self._episode_patterns = self._parse_patterns(cfg.get("episode_patterns"))
        self._junk_patterns = self._parse_junk(cfg.get("junk_patterns"))
        self._log_path = self._resolve_log_path()
        if self._enabled:
            logger.info(
                "整理守卫已启用（修正文件名=%s，拦截覆盖=%s，集号规则 %d 条）"
                % (self._rescue_by_episode, self._guard_overwrite, len(self._episode_patterns))
            )

    def get_state(self) -> bool:
        return self._enabled

    @staticmethod
    def get_command() -> List[Dict[str, Any]]:
        return []

    def get_api(self) -> List[Dict[str, Any]]:
        return []

    def get_page(self) -> Optional[List[dict]]:
        """
        不提供数据详情页。

        函数体保持占位（仅文档字符串 + pass），宿主的 ObjectUtils.check_method
        会据此判定 has_page=False，点击插件卡片直接进入配置页，
        而不是先弹出一个空的数据页再让用户点右下角「设置」。
        """
        pass

    def stop_service(self):
        self._enabled = False

    # ---------------------------------------------------------------- 表单

    def get_form(self) -> Tuple[List[dict], Dict[str, Any]]:
        return [
            {
                "component": "VForm",
                "content": [
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 3},
                                "content": [{
                                    "component": "VSwitch",
                                    "props": {"model": "enabled", "label": "启用插件"},
                                }],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 3},
                                "content": [{
                                    "component": "VSwitch",
                                    "props": {"model": "rescue_by_episode", "label": "修正目标文件名"},
                                }],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 3},
                                "content": [{
                                    "component": "VSwitch",
                                    "props": {"model": "guard_overwrite", "label": "拦截同名覆盖"},
                                }],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 3},
                                "content": [{
                                    "component": "VSwitch",
                                    "props": {"model": "log_decisions", "label": "记录决策日志"},
                                }],
                            },
                        ],
                    },
                    {
                        "component": "VRow",
                        "content": [{
                            "component": "VCol",
                            "props": {"cols": 12},
                            "content": [{
                                "component": "VTextarea",
                                "props": {
                                    "model": "episode_patterns",
                                    "label": "集号识别规则库（JSON 数组）",
                                    "rows": 12,
                                    "placeholder": "每条: {name, regex, season, episode}；season/episode 是捕获组序号，0 表示无",
                                },
                            }],
                        }],
                    },
                    {
                        "component": "VRow",
                        "content": [{
                            "component": "VCol",
                            "props": {"cols": 12},
                            "content": [{
                                "component": "VTextarea",
                                "props": {
                                    "model": "junk_patterns",
                                    "label": "垃圾文件规则（JSON 数组，正则）",
                                    "rows": 4,
                                },
                            }],
                        }],
                    },
                ],
            }
        ], {
            "enabled": False,
            "rescue_by_episode": True,
            "guard_overwrite": True,
            "log_decisions": True,
            "episode_patterns": DEFAULT_CONFIG["episode_patterns"],
            "junk_patterns": DEFAULT_CONFIG["junk_patterns"],
        }

    # ------------------------------------------------------------ 配置解析

    @staticmethod
    def _parse_patterns(raw: Any) -> List[Dict[str, Any]]:
        try:
            data = json.loads(raw) if isinstance(raw, str) else raw
            out = []
            for item in data or []:
                rx = item.get("regex")
                if not rx:
                    continue
                re.compile(rx)                      # 预校验
                out.append({
                    "name": item.get("name") or "自定义",
                    "regex": rx,
                    "season": int(item.get("season") or 0),
                    "episode": int(item.get("episode") or 0),
                })
            return out or [dict(x) for x in DEFAULT_EPISODE_PATTERNS]
        except Exception as e:
            logger.warning("整理守卫：集号规则解析失败，使用默认规则 - %s" % e)
            return [dict(x) for x in DEFAULT_EPISODE_PATTERNS]

    @staticmethod
    def _parse_junk(raw: Any) -> List[str]:
        try:
            data = json.loads(raw) if isinstance(raw, str) else raw
            return [str(x) for x in (data or [])]
        except Exception:
            return list(DEFAULT_JUNK_PATTERNS)

    def _resolve_log_path(self) -> str:
        base = ""
        try:
            base = str(self.get_data_path())
        except Exception:
            base = ""
        try:
            os.makedirs(base, exist_ok=True)
        except Exception:
            pass
        return os.path.join(base, "decisions.log") if base else ""

    # ------------------------------------------------------------ 核心：解析

    @staticmethod
    def _is_year(value: Optional[int]) -> bool:
        return value is not None and _YEAR_MIN <= value <= _YEAR_MAX

    def extract_year(self, name: str) -> Optional[int]:
        """从文件名里取年份（1900-2099），取最后一个匹配（标题里也可能有数字）"""
        try:
            hits = re.findall(r"(?<!\d)((?:19|20)\d{2})(?!\d)", name or "")
            return int(hits[-1]) if hits else None
        except Exception:
            return None

    @staticmethod
    def _to_int(token: Any) -> Optional[int]:
        """把捕获组转成整数：支持阿拉伯数字、全角数字和中文数字（五 / 十二 / 二十三 / 一百零五）"""
        if token is None:
            return None
        s = str(token).strip()
        if not s:
            return None
        try:
            return int(s)
        except (TypeError, ValueError):
            pass
        total = 0
        section = 0
        last = 0
        for ch in s:
            if ch in _CN_DIGITS:
                last = _CN_DIGITS[ch]
                section = last
            elif ch in _CN_UNITS:
                unit = _CN_UNITS[ch]
                if last == 0 and unit == 10:
                    last = 1
                total += (last or 1) * unit
                last = 0
                section = 0
            else:
                return None
        return total + section

    def parse_episode(self, name: str) -> Tuple[Optional[int], Optional[int], str]:
        """返回 (season, episode, 命中规则名)；年份不会被当成集号"""
        if not name:
            return None, None, ""
        for p in self._episode_patterns:
            try:
                m = re.search(p["regex"], name)
            except re.error:
                continue
            if not m:
                continue
            try:
                season = self._to_int(m.group(p["season"])) if p["season"] else None
                episode = self._to_int(m.group(p["episode"])) if p["episode"] else None
            except (IndexError, ValueError, TypeError):
                continue
            if episode is None:
                continue
            # 方括号 / 连字符这类「裸数字」规则容易把年份当集号，单独拦掉
            if p.get("season") == 0 and self._is_year(episode):
                continue
            if season is not None and self._is_year(season):
                continue
            return season or 1, episode, p["name"]
        return None, None, ""

    def is_junk(self, name: str) -> bool:
        for rx in self._junk_patterns:
            try:
                if re.search(rx, name):
                    return True
            except re.error:
                continue
        return False

    @staticmethod
    def _safe_component(text: str, fallback: str = "") -> str:
        """把标题里的路径分隔符等非法字符替换掉，避免生成多级路径或越权路径"""
        cleaned = _UNSAFE_PATH_CHARS.sub("-", str(text or "")).strip().strip(".")
        cleaned = re.sub(r"-{2,}", "-", cleaned)
        return cleaned or fallback

    # ------------------------------------------------------------ 决策日志

    def log_decision(self, kind: str, src: str, detail: str):
        if not self._log_decisions or not self._log_path:
            return
        try:
            # 简单体积控制：超过上限就轮转一份 .1，避免长期运行无限增长
            if os.path.exists(self._log_path) and os.path.getsize(self._log_path) > self._log_max_bytes:
                try:
                    os.replace(self._log_path, self._log_path + ".1")
                except Exception:
                    pass
            line = json.dumps({
                "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
                "kind": kind,
                "src": src,
                "detail": detail,
            }, ensure_ascii=False)
            with open(self._log_path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass

    # -------------------------------------------------- 钩子1：修正文件名

    @eventmanager.register(ChainEventType.TransferRename)
    def handle_transfer_rename(self, event: Event):
        """目标名里没有集号、但源文件能解析出集号 → 改写成带集号的唯一名"""
        try:
            if not self._enabled or not self._rescue_by_episode:
                return
            if not event or not event.event_data:
                return

            ed: TransferRenameEventData = event.event_data
            rd = ed.rename_dict or {}
            src = str(ed.source_path or "")
            base_name = os.path.basename(src)

            if self.is_junk(base_name):
                self.log_decision("JUNK", src, "命中垃圾文件规则")
                return

            current = ed.updated_str or ed.render_str or ""
            cur_ep = self.parse_episode(os.path.basename(current))[1]
            if cur_ep is not None:
                return                                   # 已经有集号，无需处理

            season, episode, rule = self.parse_episode(base_name)
            if episode is None:
                self.log_decision("NOEP", src, "源文件名解析不出集号，放行")
                return

            title = self._safe_component(rd.get("title") or "")
            if not title:
                self.log_decision("NOEP", src, "rename_dict 缺 title，放行")
                return

            se = "S%02dE%02d" % (season or 1, episode)
            new_str = self._rebuild(current, rd, se, getattr(ed, "template_string", None))
            if not new_str or new_str == current:
                return
            if self.parse_episode(os.path.basename(new_str))[1] is None:
                self.log_decision("SKIP", src, "重渲染后仍无集号，放行")
                return

            ed.updated_str = new_str
            ed.updated = True
            ed.source = "整理守卫"
            logger.info("整理守卫：修正文件名 %s → %s（规则 %s）" % (base_name, new_str, rule))
            self.log_decision("RENAME", src, "%s ⇒ %s | 规则=%s" % (current, new_str, rule))

        except Exception as e:
            logger.error("整理守卫 [rename] 异常（已放行）: %s: %s" % (type(e).__name__, e))

    def _rebuild(self, current: str, rd: Dict[str, Any], se: str,
                 template_string: Optional[str] = None) -> Optional[str]:
        """
        优先用宿主传入的模板重渲染（保留用户自己的目录结构与分段顺序），
        模板里没有集号字段时才退化为把集号插在扩展名前。
        """
        cur_dir = os.path.dirname(current)
        cur_name = os.path.basename(current)

        if template_string:
            try:
                rd2 = dict(rd)
                rd2["season_episode"] = se
                rd2["season"] = int(se[1:3])
                rd2["episode"] = int(se[4:])
                cand = self._sanitize_path(Template(template_string).render(**rd2))
                if cand and cand != current and self._looks_episodic(cand):
                    return cand
            except Exception:
                pass

        stem, ext = os.path.splitext(cur_name)
        name = _UNSAFE_PATH_CHARS.sub("", "%s.%s%s" % (stem, se, ext))
        return ("%s/%s" % (cur_dir, name)) if cur_dir else name

    @staticmethod
    def _sanitize_path(p: str) -> str:
        """
        按路径段清洗：丢弃空段与 . / ..，再剔除段内非法字符。
        模板变量里带斜杠或 .. 时不会生成多级路径、也不会越出媒体库根目录。
        """
        if not p:
            return ""
        raw = str(p).replace("\\", "/")
        parts = [x for x in raw.split("/") if x not in ("", ".", "..")]
        return "/".join(_UNSAFE_PATH_CHARS.sub("", x) for x in parts)

    @staticmethod
    def _looks_episodic(s: str) -> bool:
        return re.search(r"(?i)S\d{1,2}[ ._-]?E\d{1,3}", os.path.basename(s)) is not None

    # -------------------------------------------------- 钩子2：拦截覆盖

    @eventmanager.register(ChainEventType.TransferOverwriteCheck)
    def handle_overwrite_check(self, event: Event):
        """目标已存在且不是同一集 → 拒绝覆盖，保住源文件"""
        try:
            if not self._enabled or not self._guard_overwrite:
                return
            if not event or not event.event_data:
                return

            ed: TransferOverwriteCheckEventData = event.event_data
            src = str(getattr(getattr(ed, "fileitem", None), "path", "") or "")
            tgt_item = getattr(ed, "target_item", None)
            tgt = str(getattr(tgt_item, "path", "") or getattr(ed, "target_path", "") or "")
            if not src or not tgt:
                return

            src_name = os.path.basename(src)
            tgt_name = os.path.basename(tgt)

            s_season, s_ep, _ = self.parse_episode(src_name)
            t_season, t_ep, _ = self.parse_episode(tgt_name)

            if s_ep is None:
                # 源没有集号 → 当电影处理。
                # 但若目标名年份与源不同，说明是两部不同的片，必须拒绝覆盖，
                # 否则多个文件会全部撞到同一个电影目标名上。
                s_year = self.extract_year(src_name)
                t_year = self.extract_year(tgt_name)
                if s_year and t_year and s_year != t_year:
                    self._block(ed, src, tgt,
                                "电影年份不同 %s vs %s，拒绝覆盖" % (s_year, t_year),
                                "电影年份不同 %s≠%s → %s" % (s_year, t_year, tgt_name))
                return

            if t_ep is None:
                # 目标名没有集号（电影模板），源有集号 → 一定是不同集，拒绝覆盖
                self._block(ed, src, tgt,
                            "目标无集号但源是 S%02dE%02d，拒绝覆盖" % (s_season, s_ep),
                            "目标无集号，源=%s → %s" % (src_name, tgt_name))
                return

            if s_season != t_season or s_ep != t_ep:
                # ★ 必须同时比较季号：S02E01 与 S01E01 是不同的两集
                self._block(ed, src, tgt,
                            "集号不同 S%02dE%02d vs S%02dE%02d，拒绝覆盖" % (s_season, s_ep, t_season, t_ep),
                            "集号不同 S%02dE%02d≠S%02dE%02d → %s" % (s_season, s_ep, t_season, t_ep, tgt_name))
                return

            self.log_decision("SAME", src, "同集，交回原有覆盖策略比较体积")

        except Exception as e:
            logger.error("整理守卫 [overwrite] 异常（已放行）: %s: %s" % (type(e).__name__, e))

    def _block(self, ed, src: str, tgt: str, reason: str, detail: str):
        """统一的拒绝覆盖出口：置 overwrite=False，并尽量填 reason（v3.1.6 起该字段已存在）"""
        ed.overwrite = False
        ed.source = "整理守卫"
        try:
            ed.reason = reason          # 宿主会把 reason 作为整理跳过原因展示
        except Exception:
            pass
        logger.warning("整理守卫：拦截覆盖（%s）→ %s" % (reason, tgt))
        self.log_decision("BLOCK", src, "%s → %s" % (reason, tgt))
