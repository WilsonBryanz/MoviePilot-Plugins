#!/usr/bin/env python3
"""
MoviePilot 插件仓库发布前静态校验（在宿主机就能跑，不需要 docker / 不需要 MoviePilot 在跑）。

校验的契约来自 MoviePilot v3.1.6 / v3.3.0 源码（两版对同一批事件类字段逐字一致）：
  adapters/external/plugin/client.py   -> package.<gen>.json 解析、字段长度上限（超长静默丢弃）
  adapters/system/plugin/package.py    -> plugins.<gen>/<pid.lower()>/ 路径校验
  runtime/extensions/plugin/metadata.py-> name/description/version/icon/author/labels/level/history 映射
  runtime/config.py                    -> VERSION_FLAG 硬编码 "v3"，候选 v3 -> v2 -> 空（v2 属向后兼容代际）

用法:
    python3 verify-plugin-repo.py [repo_root]     # 默认当前目录
    python3 verify-plugin-repo.py . --json         # CI 机器可读

退出码: 0 全通过 / 1 有 ERROR（可直接当发布闸门）
"""
from __future__ import annotations

import ast
import json
import re
import sys
import types
from pathlib import Path

ROOT = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path.cwd()

# client.py:71-82 PLUGIN_INDEX_TEXT_LIMITS
LIMITS = {"name": 256, "description": 4096, "icon": 2048, "author": 256,
          "author_url": 2048, "plugin_readme": 2048, "project_url": 2048,
          "homepage": 2048, "repo_url": 2048}
ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
VER_RE = re.compile(r"^\d+\.\d+\.\d+([.\-+][0-9A-Za-z.\-+]+)?$")
# 删/移文件的调用：整理类插件出现即 ERROR（这类插件只该改事件数据）
DESTRUCTIVE = {"rmtree": "递归删目录", "unlink": "删文件", "remove": "删文件",
               "removedirs": "删目录", "move": "移动/改名磁盘文件"}
ALLOWED_THIRD_PARTY = {"jinja2"}          # 镜像自带；其它第三方必须写 requirements.txt

E: list[str] = []
W: list[str] = []
OK: list[str] = []


def err(m: str) -> None:
    E.append(m)


def warn(m: str) -> None:
    W.append(m)


def ok(m: str) -> None:
    OK.append(m)


# --------------------------------------------------------------- 索引
def index_files() -> list[tuple[Path, str]]:
    """返回 [(索引文件, 目录代际)]；package.json -> '' ，package.v2.json -> 'v2'。"""
    out = []
    for p in sorted(ROOT.glob("package*.json")):
        m = re.fullmatch(r"package(?:\.(v\d+))?\.json", p.name)
        if m:
            out.append((p, m.group(1) or ""))
    return out


def check_index(path: Path, gen: str) -> dict:
    raw = path.read_bytes()
    tag = path.name
    if raw.startswith(b"\xef\xbb\xbf"):
        err(f"{tag} 带 UTF-8 BOM，去掉（工具链/diff 会出错）")
    if len(raw) > 1024 * 1024:
        err(f"{tag} 超过 1MB（client.py PLUGIN_INDEX_MAX_BYTES），整份索引会被拒")
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        err(f"{tag} 不是合法 JSON: {exc}")
        return {}
    if not isinstance(data, dict):
        err(f"{tag} 顶层必须是 {{插件ID: 条目}}；官方市场用裸映射，不要包 plugins 列表")
        return {}
    if not gen and "plugins" in data:
        err(f"{tag} 顶层含 plugins 包装键，与官方市场格式不一致")

    for pid, info in data.items():
        w = f"[{pid}]"
        if not ID_RE.match(pid):
            err(f"{w} 插件ID 非法：字母开头、仅 ASCII 字母数字下划线（validate_plugin_id）")
        if not isinstance(info, dict):
            err(f"{w} 条目必须是对象")
            continue
        for key in ("name", "description", "version", "icon", "author"):
            if not info.get(key):
                err(f"{w} 缺必填字段 {key}")
        for key, lim in LIMITS.items():
            v = info.get(key)
            if isinstance(v, str) and len(v) > lim:
                err(f"{w} {key} 超长 {len(v)}>{lim} —— client.py 会静默丢弃该字段")
        ver = str(info.get("version", ""))
        if ver and not VER_RE.match(ver):
            err(f"{w} version={ver!r} 不是 X.Y.Z；compare_version 按数字段比较，带 -rc 会乱")
        labels = info.get("labels")
        if not (isinstance(labels, str)
                or (isinstance(labels, list) and len(labels) <= 64
                    and all(isinstance(x, str) and len(x) <= 128 for x in labels))):
            err(f"{w} labels 只能字符串或 ≤64 项字符串数组")
        lvl = info.get("level", 1)
        if not isinstance(lvl, int) or isinstance(lvl, bool) or not 0 <= lvl <= 99:
            err(f"{w} level 必须 0-99 整数（当前 {lvl!r}）；它还兼职可见性过滤")
        if info.get("v3") is False:
            err(f"{w} 写了 \"v3\": false —— 3.x 的 is_package_plugin_compatible 会直接拒该条目")
        sv = info.get("system_version")
        if sv:
            try:
                from packaging.specifiers import SpecifierSet  # type: ignore
                SpecifierSet(sv)
            except ImportError:
                if not re.match(r"^[<>=!~]", str(sv)):
                    err(f"{w} system_version={sv!r} 不像 PEP440 范围")
            except Exception:  # noqa: BLE001
                err(f"{w} system_version={sv!r} 不是合法 PEP440 范围（例 >=3.0.0,<4）")
        icon = str(info.get("icon", ""))
        if icon and not icon.startswith("https://"):
            err(f"{w} icon 必须是 https 绝对地址（前端直接当 <img src> 用）")
        hist = info.get("history")
        if not isinstance(hist, dict) or not hist:
            err(f"{w} 缺 history —— 界面「更新记录」直接读它")
        elif ver and ver not in hist:
            err(f"{w} history 里没有当前版本 {ver}，用户看不到本次更新说明")
        if not info.get("release"):
            warn(f"{w} release 未置 true：本地没有「选择旧版本」入口，也没有 Release 资产安装通道")
    ok(f"{tag} 解析通过（{len(data)} 条，代际 '{gen or 'v1'}'）")
    return data


# --------------------------------------------------------------- 源码
class Src:
    def __init__(self, path: Path):
        self.path = path
        self.tree: ast.Module | None = None
        self.cls: ast.ClassDef | None = None
        self.attrs: dict[str, object] = {}


def literal(node: ast.AST):
    try:
        return ast.literal_eval(node)
    except Exception:  # noqa: BLE001
        return None


def check_source(pid: str, info: dict, gen: str) -> Src | None:
    root = ROOT / (f"plugins.{gen}" if gen else "plugins")
    d = root / pid.lower()
    w = f"[{pid}]"
    if not d.is_dir():
        err(f"{w} 缺目录 {root.name}/{pid.lower()}/（安装时按 contents API 取这里，缺了整个装不上）")
        return None
    init = d / "__init__.py"
    if not init.is_file():
        err(f"{w} 缺 {init.relative_to(ROOT)}")
        return None
    src = init.read_text(encoding="utf-8")
    try:
        tree = ast.parse(src, filename=str(init))
    except SyntaxError as exc:
        err(f"{w} 语法错误: {exc}")
        return None
    s = Src(init)
    s.tree = tree

    classes = [n for n in tree.body if isinstance(n, ast.ClassDef)
               and any(isinstance(b, ast.Name) and b.id == "_PluginBase" for b in n.bases)]
    if len(classes) != 1:
        err(f"{w} 应恰好 1 个继承 _PluginBase 的类，实际 {len(classes)}")
        return s
    cls = classes[0]
    s.cls = cls
    if cls.name.lower() != pid.lower():
        err(f"{w} 类名 {cls.name} 与索引ID {pid} 不一致（目录/ID 由类名小写派生）")
    if d.name != cls.name.lower():
        err(f"{w} 目录名 {d.name} 必须等于类名小写 {cls.name.lower()}")

    for st in cls.body:
        if isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name):
            s.attrs[st.targets[0].id] = literal(st.value)
    for key in ("plugin_name", "plugin_desc", "plugin_version", "plugin_icon", "plugin_author"):
        if not s.attrs.get(key):
            err(f"{w} 类属性 {key} 缺失或不是字面量")
    if s.attrs.get("plugin_version") != info.get("version"):
        err(f"{w} 版本不一致：代码 {s.attrs.get('plugin_version')!r} vs 索引 {info.get('version')!r} "
            f"（→ 反复提示更新 / 装了没反应）")
    if s.attrs.get("plugin_name") != info.get("name"):
        warn(f"{w} 卡片名不一致：代码 {s.attrs.get('plugin_name')!r} vs 索引 {info.get('name')!r}")
    pre = s.attrs.get("plugin_config_prefix")
    if pre and pre != f"{pid.lower()}_":
        warn(f"{w} plugin_config_prefix={pre!r}，建议 {pid.lower() + '_'} 避免与其它插件配置键撞车")
    if s.attrs.get("auth_level") is not None and s.attrs.get("auth_level") != info.get("level", 1):
        warn(f"{w} auth_level={s.attrs.get('auth_level')} 与索引 level={info.get('level')} 不一致")

    std = set(getattr(sys, "stdlib_module_names", ())) | set(sys.builtin_module_names)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func
            name = fn.attr if isinstance(fn, ast.Attribute) else (fn.id if isinstance(fn, ast.Name) else "")
            if name in DESTRUCTIVE:
                err(f"{w} 第 {node.lineno} 行调用 {name}()（{DESTRUCTIVE[name]}）—— "
                    f"介质整理类插件出现删除/移动调用，必须人工确认")
            if name == "Popen" or (name == "run" and any(k.arg == "shell" for k in node.keywords)):
                warn(f"{w} 第 {node.lineno} 行有 shell 执行，确认参数不含用户文件名")
        if isinstance(node, ast.ExceptHandler) and node.type is None:
            warn(f"{w} 第 {node.lineno} 行是裸 except，建议收窄")
        roots: list[str] = []
        if isinstance(node, ast.Import):
            roots = [a.name.split(".")[0] for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            roots = [node.module.split(".")[0]]
        for r in roots:
            if r in std or r == "app" or r in ALLOWED_THIRD_PARTY:
                continue
            err(f"{w} 第 {node.lineno} 行导入第三方 {r!r}：没写 requirements.txt 时安装会 import 失败")

    readme = d / "README.md"
    if not readme.is_file():
        err(f"{w} 缺 {root.name}/{pid.lower()}/README.md（市场详情页说明书探测的就是它，根 README 不算）")
    elif len(readme.read_text(encoding="utf-8")) < 500:
        warn(f"{w} 插件 README 过短，至少写清功能/配置/回滚")
    ok(f"{w} 源码结构通过（{len(src.encode())} 字节）")
    return s


# --------------------------------------------------------------- 桩导入
def _dummy(name: str) -> types.ModuleType:
    m = types.ModuleType(name)

    class Dummy:
        def __init__(self, *a, **k):
            pass

        def __call__(self, *a, **k):
            # @eventmanager.register(X) 这类「带参装饰器」要能原样返回被装饰函数
            if len(a) == 1 and callable(a[0]) and not isinstance(a[0], Dummy):
                return a[0]
            return self

        def __getattr__(self, item):
            return Dummy()

        def __iter__(self):
            return iter(())

    m.__getattr__ = lambda item: Dummy()  # type: ignore[attr-defined]
    return m


def stub_import(pid: str, s: Src) -> None:
    """真跑一次 exec_module：装饰器求值、类体、模块级代码的 NameError 都能抓到。"""
    if not s.cls:
        return
    names = ["app", "app.plugins", "app.schemas", "app.schemas.event", "app.schemas.types",
             "app.sdk", "app.sdk.events", "app.sdk.logging", "jinja2"]
    saved = {n: sys.modules.get(n) for n in names}
    for n in names:
        sys.modules[n] = _dummy(n)
    base = type("_PluginBase", (), {"get_data_path": lambda self: "/tmp",
                                    "get_data": lambda self, k, d=None: d,
                                    "save_data": lambda self, k, v=None: None})
    sys.modules["app.plugins"]._PluginBase = base            # type: ignore[attr-defined]
    sys.modules["jinja2"].Template = object                  # type: ignore[attr-defined]
    mod_name = f"_probe_{pid.lower()}"
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location(mod_name, s.path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = mod
        spec.loader.exec_module(mod)                         # type: ignore[union-attr]
        obj = getattr(mod, s.cls.name)
        if getattr(obj, "plugin_version", None) != s.attrs.get("plugin_version"):
            err(f"[{pid}] 导入后 plugin_version 与静态解析不一致")
        ok(f"[{pid}] 桩导入通过（装饰器/类体求值无异常）")
    except Exception as exc:  # noqa: BLE001
        err(f"[{pid}] 桩导入失败：{type(exc).__name__}: {exc}")
    finally:
        for n in names:
            if saved[n] is None:
                sys.modules.pop(n, None)
            else:
                sys.modules[n] = saved[n]
        sys.modules.pop(mod_name, None)


# --------------------------------------------------------------- CHANGELOG
def check_changelog(data: dict) -> None:
    p = ROOT / "CHANGELOG.md"
    if not p.is_file():
        warn("缺 CHANGELOG.md：Release notes 建议直接抽 `## <PluginID> <version>` 段")
        return
    text = p.read_text(encoding="utf-8")
    for pid, info in data.items():
        ver = str(info.get("version", ""))
        if not re.search(rf"^##\s+{re.escape(pid)}\s+{re.escape(ver)}\b", text, re.M):
            err(f"[{pid}] CHANGELOG.md 缺 `## {pid} {ver}` 段")
    ok("CHANGELOG.md 与索引版本对齐")


def main() -> int:
    idx = index_files()
    if not idx:
        err(f"{ROOT} 下没有 package.json / package.v<N>.json —— 市场索引必须在仓库根")
    seen: set[str] = set()
    for path, gen in idx:
        data = check_index(path, gen)
        for pid, info in data.items():
            if pid in seen:
                warn(f"[{pid}] 出现在多个索引文件里（扫描按 pid 去重、保留高代际，确认是有意的）")
            seen.add(pid)
            s = check_source(pid, info, gen)
            if s:
                stub_import(pid, s)
        check_changelog(data)

    if "--json" in sys.argv:
        print(json.dumps({"root": str(ROOT), "ok": OK, "warn": W, "error": E},
                         ensure_ascii=False, indent=2))
    else:
        print(f"仓库: {ROOT}")
        for m in OK:
            print(f"  \033[32m✅\033[0m {m}")
        for m in W:
            print(f"  \033[33m⚠️ \033[0m {m}")
        for m in E:
            print(f"  \033[31m❌\033[0m {m}")
        print(f"\n结果: {len(OK)} 通过 / {len(W)} 警告 / {len(E)} 错误")
    return 1 if E else 0


if __name__ == "__main__":
    sys.exit(main())
