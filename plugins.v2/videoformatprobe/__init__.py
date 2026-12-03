import os
import re
import subprocess
from collections import OrderedDict
from typing import Any, Dict, List, Optional, Tuple

from app.plugins import _PluginBase
from app.schemas.event import TransferRenameBuildEventData
from app.schemas.types import ChainEventType
from app.sdk.events import Event, eventmanager
from app.sdk.logging import logger

# ffprobe 结果缓存上限（按路径缓存，防止长期运行内存无界增长）
_CACHE_MAX = 2048

# 源路径是目录时（BDMV、一集一个文件夹），在目录里找视频文件的边界
_VIDEO_EXTS = (".mkv", ".mp4", ".ts", ".m2ts", ".m2t", ".avi", ".mov",
               ".wmv", ".flv", ".webm", ".mpg", ".mpeg", ".rmvb", ".vob")
_DIR_MAX_DEPTH = 3
_DIR_MAX_ENTRIES = 500


class VideoFormatProbe(_PluginBase):
    """
    分辨率探测插件

    整理重命名时，如果源文件名里没有分辨率（如 s01e01.mp4 / 希望(2026).mkv），
    核心的 videoFormat 字段为空，重命名结果也就不带分辨率。
    本插件在 TransferRenameBuild 事件里用 ffprobe 读取源文件真实分辨率，
    写入 rename_dict["videoFormat"]，由宿主自己渲染文件名。

    设计要点：
      · 只用 TransferRenameBuild（渲染前、只写字段），不在 TransferRename 里重渲染
        —— 否则会冲掉前序插件（如整理守卫补的集号、SmartRename 的词替换）的改写。
      · 任何异常都不抛出，直接放行，绝不阻断正常整理流程。
    """

    # 插件名称
    plugin_name = "分辨率探测"
    # 插件描述
    plugin_desc = "文件名不带分辨率、入库后也不带 1080p/2160p 时安装：用 ffprobe 读真实宽高，写入重命名模板的 videoFormat（模板需引用）。"
    # 插件图标
    plugin_icon = "https://raw.githubusercontent.com/WilsonBryanz/MoviePilot-Plugins/main/icons/VideoFormatProbe.png"
    # 插件版本
    plugin_version = "1.2.0"
    # 插件作者
    plugin_author = "WilsonBryanz"
    # 项目主页：本插件不提供独立数据页，宿主「进入项目主页」菜单在 repo_url 为空时
    # 回退到本字段。填仓库地址才能跳到正确的 GitHub 项目，个人主页会跳错。
    author_url = "https://github.com/WilsonBryanz/MoviePilot-Plugins"
    # 插件配置项ID前缀
    plugin_config_prefix = "videoformatprobe_"
    # 可使用的用户级别
    auth_level = 1

    # 私有属性
    _enabled: bool = False
    _timeout: int = 20
    _overwrite_existing: bool = False
    _ffprobe_path: str = "ffprobe"
    _cache_size: int = 512
    _cache: "OrderedDict[str, str]" = OrderedDict()

    def init_plugin(self, config: dict = None):
        if not config:
            self._enabled = False
            return
        self._enabled = bool(config.get("enabled"))
        try:
            self._timeout = max(1, int(config.get("timeout") or 20))
        except (TypeError, ValueError):
            self._timeout = 20
        try:
            _raw = int(config.get("cache_size") if config.get("cache_size") is not None else 512)
            # 硬上限 _CACHE_MAX：防止误填超大值导致内存无界增长
            self._cache_size = min(_CACHE_MAX, max(0, _raw))
        except (TypeError, ValueError):
            self._cache_size = 512
        self._overwrite_existing = bool(config.get("overwrite_existing"))
        self._ffprobe_path = str(config.get("ffprobe_path") or "ffprobe").strip() or "ffprobe"
        self._cache.clear()
        if self._enabled:
            logger.info(
                "分辨率探测已启用（ffprobe=%s，超时 %ss，覆盖已有分辨率=%s，缓存上限 %s 条）"
                % (self._ffprobe_path, self._timeout, self._overwrite_existing, self._cache_size)
            )

    def get_state(self) -> bool:
        return self._enabled

    @staticmethod
    def get_command() -> List[Dict[str, Any]]:
        return []

    def get_api(self) -> List[Dict[str, Any]]:
        return []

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
                                "props": {"cols": 12, "md": 6},
                                "content": [
                                    {
                                        "component": "VSwitch",
                                        "props": {
                                            "model": "enabled",
                                            "label": "启用插件",
                                            "hint": "开启后，整理重命名时会自动探测源文件分辨率",
                                            "persistent-hint": True,
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 6},
                                "content": [
                                    {
                                        "component": "VSwitch",
                                        "props": {
                                            "model": "overwrite_existing",
                                            "label": "覆盖文件名里已有的分辨率",
                                            "hint": "关闭时只在文件名没有分辨率时才探测（推荐）",
                                            "persistent-hint": True,
                                        },
                                    }
                                ],
                            },
                        ],
                    },
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 6},
                                "content": [
                                    {
                                        "component": "VTextField",
                                        "props": {
                                            "model": "timeout",
                                            "label": "ffprobe 超时（秒）",
                                            "type": "number",
                                            "hint": "云盘挂载上单文件约 1 秒；超时即放弃本次探测（整理线程是串行的，别设太大）",
                                            "persistent-hint": True,
                                        },
                                    }
                                ],
                            }
                        ],
                    },
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 6},
                                "content": [
                                    {
                                        "component": "VTextField",
                                        "props": {
                                            "model": "ffprobe_path",
                                            "label": "ffprobe 路径",
                                            "hint": "默认 ffprobe，走容器 PATH；自编译 ffmpeg 时填绝对路径",
                                            "persistent-hint": True,
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 6},
                                "content": [
                                    {
                                        "component": "VTextField",
                                        "props": {
                                            "model": "cache_size",
                                            "label": "缓存条数",
                                            "type": "number",
                                            "hint": "按路径缓存探测结果，0 = 不缓存",
                                            "persistent-hint": True,
                                        },
                                    }
                                ],
                            },
                        ],
                    },
                ],
            }
        ], {"enabled": False, "timeout": 20, "overwrite_existing": False,
            "ffprobe_path": "ffprobe", "cache_size": 512}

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
        self._cache.clear()

    # ------------------------------------------------------------------ 事件

    @eventmanager.register(ChainEventType.TransferRenameBuild)
    def handle_transfer_rename_build(self, event: Event):
        """
        整理重命名「渲染前」事件：只把 videoFormat 写进 rename_dict。

        宿主随后自己渲染模板，因此不会覆盖任何前序插件的字符串改写。
        """
        try:
            if not self._enabled or not event or not event.event_data:
                return

            event_data = event.event_data
            if not isinstance(event_data, TransferRenameBuildEventData):
                return

            rename_dict = event_data.rename_dict
            if rename_dict is None:
                return

            existing = rename_dict.get("videoFormat")
            if existing and not self._overwrite_existing:
                return

            source_path = event_data.source_path
            if not source_path:
                return

            # 目录型源（整季文件夹 / BDMV）先在目录里定位唯一视频，定位不到就放行：
            # 多集的目录无法用一个分辨率代表整体，宁可不写也不写错
            probe_target = self._resolve_probe_target(str(source_path))
            if not probe_target:
                logger.debug(f"分辨率探测：源目录内没有唯一视频，跳过: {source_path}")
                return

            pix = self._probe_resolution(probe_target)
            if not pix or pix == existing:
                return

            rename_dict["videoFormat"] = pix
            logger.info(f"分辨率探测：{os.path.basename(str(source_path))} → {pix}")

        except Exception as e:
            logger.error(f"分辨率探测插件处理失败（已放行原流程）: {type(e).__name__}: {e}")

    # ---------------------------------------------------------------- 探测

    @staticmethod
    def _resolve_probe_target(path: str) -> Optional[str]:
        """
        把「源路径」解析成真正能喂给 ffprobe 的文件。

        普通文件直接返回；源是目录时（整季文件夹、一集一个文件夹、BDMV 蓝光结构）
        在有限深度内找视频文件：
          · BDMV/STREAM 下有多个 m2ts（蓝光正片 + 花絮）时取体积最大的那个
          · 其它情况下只有「恰好一个视频文件」才返回，多个则返回 None
        宁可跳过，也不拿某一集的分辨率代表整季。
        """
        if not path:
            return None
        try:
            if not os.path.isdir(path):
                return path

            # 蓝光目录：STREAM 里只有一个/多个 m2ts
            stream_dir = os.path.join(path, "BDMV", "STREAM")
            if os.path.isdir(stream_dir):
                best, best_size = None, -1
                for entry in os.scandir(stream_dir):
                    if entry.is_file() and entry.name.lower().endswith((".m2ts", ".m2t")):
                        size = entry.stat().st_size
                        if size > best_size:
                            best, best_size = entry.path, size
                return best

            found: List[str] = []
            seen = 0
            stack = [(path, 0)]
            while stack:
                current, depth = stack.pop()
                try:
                    entries = list(os.scandir(current))
                except OSError:
                    continue
                for entry in entries:
                    seen += 1
                    if seen > _DIR_MAX_ENTRIES:
                        return None
                    try:
                        if entry.is_dir():
                            if depth + 1 <= _DIR_MAX_DEPTH:
                                stack.append((entry.path, depth + 1))
                        elif entry.is_file() and entry.name.lower().endswith(_VIDEO_EXTS):
                            found.append(entry.path)
                            if len(found) > 1:
                                return None
                    except OSError:
                        continue
            return found[0] if len(found) == 1 else None
        except Exception as e:
            logger.debug(f"解析探测目标失败: {type(e).__name__}: {e}")
            return None

    def _probe_resolution(self, path: str) -> Optional[str]:
        """用 ffprobe 读宽高，返回 2160p/1080p/720p/480p，失败返回 None"""
        cache = self._cache
        if not isinstance(cache, OrderedDict):
            cache = self._cache = OrderedDict(cache or {})
        if self._cache_size > 0 and path in cache:
            cache.move_to_end(path)
            return cache[path]

        try:
            proc = subprocess.run(
                [
                    self._ffprobe_path, "-v", "error",
                    "-select_streams", "v:0",
                    "-show_entries", "stream=width,height",
                    "-of", "csv=p=0",
                    path,
                ],
                capture_output=True, text=True, timeout=self._timeout,
            )
            if proc.returncode != 0:
                logger.debug(f"ffprobe 失败（{proc.returncode}）: {path} | {str(proc.stderr)[:120]}")
                return None

            out = (proc.stdout or "").strip().splitlines()
            if not out:
                return None

            # csv 输出形如 "3840,2160"
            m = re.match(r"\s*(\d+)\s*,\s*(\d+)", out[0])
            if not m:
                return None
            width, height = int(m.group(1)), int(m.group(2))

            pix = self._classify(width, height)
            if pix:
                if self._cache_size > 0:
                    cache[path] = pix
                    cache.move_to_end(path)
                    while len(cache) > self._cache_size:
                        cache.popitem(last=False)
            return pix

        except subprocess.TimeoutExpired:
            logger.warning(f"ffprobe 超时（{self._timeout}s），跳过: {path}")
            return None
        except FileNotFoundError:
            logger.error("ffprobe 不存在（%s），分辨率探测无法工作；请检查插件配置里的 ffprobe 路径" % self._ffprobe_path)
            self._enabled = False
            return None
        except Exception as e:
            logger.debug(f"探测异常: {type(e).__name__}: {e}")
            return None

    @staticmethod
    def _classify(width: int, height: int) -> Optional[str]:
        """
        按宽度为主、高度为辅判定分辨率档位。
        以宽度为主是为了兼容上下裁边的宽银幕片源（如 3840x1640、1920x800）。
        """
        if width <= 0 or height <= 0:
            return None
        if width >= 3200 or height >= 1800:
            return "2160p"
        if width >= 1700 or height >= 900:
            return "1080p"
        if width >= 1100 or height >= 600:
            return "720p"
        return "480p"
