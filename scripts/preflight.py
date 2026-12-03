#!/usr/bin/env python3
"""MoviePilot 第三方插件仓库 —— 发布前自动检查（preflight gate）。

只读：不写仓库、不建 tag、不 push。退出码 0 = 可发布，1 = 有 ERROR 阻断。

用法:
    python3 release-preflight.py [repo_root] [--owner WilsonBryanz] [--repo MoviePilot-Plugins]
    python3 release-preflight.py . --skip-net        # 断网/限流时只做本地检查

检查项（对应 MoviePilot 3.x 市场契约）:
  A 索引结构   package.v2.json 顶层键 = 插件类名，必填字段/类型/长度/level/system_version
  B 目录契约   plugins.<gen>/<pid 小写>/__init__.py，目录名 == 类名小写
  C 版本一致   索引 version == 代码 plugin_version == history 键 == CHANGELOG 段落
  D 图标       icons/<Class>.png 存在、PNG、256x256，索引里的 URL owner/repo/路径正确
  E 语法      JSON / YAML(.github/workflows) / Python AST
  F 链接      README 里的 http(s) 链接可达（404 = ERROR，403/429 = WARN）
  G 卫生      .gitignore 覆盖 __pycache__/decisions.log*/.venv/dist/.env，无本地绝对路径/密钥，无未提交改动
  H 许可      LICENSE 文本与 README 声明一致（GPL-3.0）
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

# ---------------------------------------------------------------- 常量
LIMITS = {"name": 256, "description": 4096, "icon": 2048, "author": 256,
          "author_url": 2048, "plugin_readme": 2048, "project_url": 2048,
          "homepage": 2048, "repo_url": 2048}
REQUIRED = ("name", "description", "version", "icon", "author")
VER_RE = re.compile(r"^\d+\.\d+\.\d+([.\-+][0-9A-Za-z.\-+]+)?$")
ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")

ERRORS: list[str] = []
WARNS: list[str] = []
PASSES: list[str] = []


def err(m: str) -> None:
    ERRORS.append(m)


def warn(m: str) -> None:
    WARNS.append(m)


def ok(m: str) -> None:
    PASSES.append(m)


# ---------------------------------------------------------------- 网络（绕本地死代理）
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def head(url: str, timeout: int = 12) -> int:
    req = urllib.request.Request(url, method="HEAD",
                                 headers={"User-Agent": "mp-plugin-preflight/1.0"})
    try:
        with _OPENER.open(req, timeout=timeout) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception:  # noqa: BLE001
        return 0


# ---------------------------------------------------------------- A 索引
def check_index(root: Path, owner: str, repo: str) -> dict:
    idx = root / "package.v2.json"
    if not idx.is_file():
        err("缺 package.v2.json（市场索引，必须在仓库根）")
        return {}
    raw = idx.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        err("package.v2.json 带 UTF-8 BOM，去掉")
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        err(f"package.v2.json 不是合法 JSON: {exc}")
        return {}
    if not isinstance(data, dict):
        err("package.v2.json 顶层必须是 {插件类名: 条目} 映射，不要包 plugins 数组")
        return {}
    if "plugins" in data:
        err("顶层出现 plugins 包装键，与官方市场格式不符")

    for pid, info in data.items():
        w = f"[{pid}]"
        if not ID_RE.match(pid):
            err(f"{w} 键名非法：必须是插件类名（字母开头，仅字母数字下划线）")
        if not isinstance(info, dict):
            err(f"{w} 条目必须是对象")
            continue
        for k in REQUIRED:
            if not info.get(k):
                err(f"{w} 缺必填字段 {k}（缺失会被市场直接跳过）")
        for k, lim in LIMITS.items():
            v = info.get(k)
            if isinstance(v, str) and len(v) > lim:
                err(f"{w} {k} 超长 {len(v)}>{lim} —— 宿主会静默丢弃该字段")
        ver = str(info.get("version", ""))
        if ver and not VER_RE.match(ver):
            err(f"{w} version={ver!r} 不是 X.Y.Z（compare_version 按数字段比较）")
        if info.get("v3") is False:
            err(f'{w} 写了 "v3": false —— 3.x 的兼容判定会直接拒该条目')
        lvl = info.get("level", 1)
        if not isinstance(lvl, int) or isinstance(lvl, bool) or not 0 <= lvl <= 99:
            err(f"{w} level 必须是 0-99 整数（当前 {lvl!r}）")
        sv = info.get("system_version")
        if sv and not re.match(r"^[<>=!~]", str(sv)):
            err(f"{w} system_version={sv!r} 不像 PEP440 范围")
        hist = info.get("history")
        if not isinstance(hist, dict):
            err(f"{w} history 必须是 {{版本: 说明}} 对象")
        elif ver and ver not in hist:
            err(f"{w} history 里没有当前版本 {ver}（界面「更新记录」会缺这一条）")
        icon = str(info.get("icon") or "")
        if icon and not icon.startswith("https://"):
            err(f"{w} icon 必须是 https 绝对地址")
        if icon and f"/{owner}/{repo}/" not in icon:
            err(f"{w} icon 指向的仓库不是 {owner}/{repo}：{icon}")
        rel = info.get("release")
        if rel is not None and not isinstance(rel, bool):
            err(f"{w} release 必须是 bool")
    ok(f"package.v2.json 结构合法（{len(data)} 个插件）")
    return data


# ---------------------------------------------------------------- B/C/D
def check_plugin(root: Path, pid: str, info: dict) -> None:
    w = f"[{pid}]"
    gen = "v2" if (root / "package.v2.json").exists() else ""
    pdir = root / f"plugins.{gen}" / pid.lower()
    if not pdir.is_dir():
        err(f"{w} 缺目录 plugins.{gen}/{pid.lower()}/（目录名必须是类名小写）")
        return
    src = pdir / "__init__.py"
    if not src.is_file():
        err(f"{w} 缺 {src.relative_to(root)}")
        return
    if not (pdir / "README.md").is_file():
        err(f"{w} 缺 {pdir.name}/README.md —— 市场详情页「使用说明」只读这里，根 README 不算")

    text = src.read_text(encoding="utf-8")
    try:
        tree = ast.parse(text)
    except SyntaxError as exc:
        err(f"{w} __init__.py 语法错误: {exc}")
        return
    mod_attrs: dict[str, str] = {}
    classes: list[ast.ClassDef] = [n for n in tree.body if isinstance(n, ast.ClassDef)]
    for node in classes:
        for st in node.body:
            if isinstance(st, ast.Assign) and len(st.targets) == 1:
                tgt = st.targets[0]
                if isinstance(tgt, ast.Name) and isinstance(st.value, ast.Constant):
                    mod_attrs.setdefault(tgt.id, str(st.value.value))
    if not classes:
        err(f"{w} 文件里没有类定义")
        return
    cls_name = classes[0].name
    if cls_name.casefold() != pdir.name.casefold():
        err(f"{w} 目录名 {pdir.name!r} != 类名小写 {cls_name.lower()!r}（安装会报「插件文件路径无效」）")
    if cls_name != pid:
        err(f"{w} 索引键 {pid!r} != 类名 {cls_name!r}（键必须是插件类名）")

    cv = mod_attrs.get("plugin_version", "")
    if cv != str(info.get("version")):
        err(f"{w} 代码 plugin_version={cv!r} != 索引 version={info.get('version')!r}")
    if mod_attrs.get("plugin_name") != info.get("name"):
        err(f"{w} 代码 plugin_name={mod_attrs.get('plugin_name')!r} != 索引 name={info.get('name')!r}")
    if mod_attrs.get("plugin_author") != info.get("author"):
        err(f"{w} 代码 plugin_author={mod_attrs.get('plugin_author')!r} != 索引 author={info.get('author')!r}")
    if mod_attrs.get("plugin_icon") != info.get("icon"):
        err(f"{w} 代码 plugin_icon != 索引 icon（两处必须一致）")
    auth = mod_attrs.get("auth_level")
    if auth and str(auth) != str(info.get("level")):
        warn(f"{w} 代码 auth_level={auth} 与索引 level={info.get('level')} 不一致")

    # CHANGELOG 段落
    cl = root / "CHANGELOG.md"
    if cl.is_file():
        body = cl.read_text(encoding="utf-8")
        if f"{pid} {info.get('version')}" not in body:
            err(f"{w} CHANGELOG.md 里没有 `## {pid} {info.get('version')}` 段落")
        else:
            ok(f"{w} CHANGELOG 段落存在")
    else:
        err("缺 CHANGELOG.md")

    # 图标
    icon = root / "icons" / f"{pid}.png"
    if not icon.is_file():
        err(f"{w} 缺 icons/{pid}.png（命名必须等于类名）")
    else:
        b = icon.read_bytes()
        if b[:8] != b"\x89PNG\r\n\x1a\n":
            err(f"{w} icons/{pid}.png 不是 PNG")
        else:
            wpx, hpx = int.from_bytes(b[16:20], "big"), int.from_bytes(b[20:24], "big")
            if (wpx, hpx) != (256, 256):
                warn(f"{w} 图标尺寸 {wpx}x{hpx}，市场惯例 256x256")
            else:
                ok(f"{w} 图标 256x256")
    ok(f"{w} 目录/元数据/版本一致（{info.get('version')}）")


# ---------------------------------------------------------------- E YAML
def check_yaml(root: Path) -> None:
    files = list((root / ".github" / "workflows").glob("*.y*ml")) if (root / ".github").is_dir() else []
    if not files:
        warn("没有 .github/workflows/ —— 发布质量只能靠人工跑脚本（建议加 CI）")
        return
    try:
        import yaml  # type: ignore
    except ImportError:
        warn("环境无 PyYAML，跳过 workflow 语法校验")
        return
    for f in files:
        try:
            yaml.safe_load(f.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            err(f"{f.relative_to(root)} YAML 语法错误: {exc}")
    ok(f"workflow YAML 语法通过（{len(files)} 个）")


# ---------------------------------------------------------------- F 链接
LINK_RE = re.compile(r"https?://[^\s)\"'<>\]]+")
SKIP_HOSTS = ("img.shields.io", "badge", "shields.io")


def check_links(root: Path, owner: str, repo: str, timeout: int = 10) -> None:
    urls: dict[str, set[str]] = {}
    for md in [root / "README.md", *sorted(root.glob("plugins.v2/*/README.md"))]:
        if not md.is_file():
            continue
        for u in LINK_RE.findall(md.read_text(encoding="utf-8")):
            u = u.rstrip(".,;:、。）]")
            if any(h in u for h in SKIP_HOSTS):
                continue
            urls.setdefault(u, set()).add(str(md.relative_to(root)))
    if not urls:
        warn("README 里没有外链，跳过可达性检查")
        return
    for u, where in sorted(urls.items()):
        code = head(u, timeout)
        own = f"/{owner}/{repo}" in u or f"/{owner}/" in u
        loc = ",".join(sorted(where))
        if code in (200, 301, 302):
            ok(f"链接 {code} {u}")
        elif code == 404 and own and "raw.githubusercontent.com" in u:
            warn(f"链接 404（首次推送前预期）{u} ← {loc}")
        elif code == 404:
            err(f"链接 404 不可达: {u} ← {loc}")
        elif code in (403, 429, 0):
            warn(f"链接未判定（{code}，限流/网络）: {u}")
        else:
            warn(f"链接异常 {code}: {u}")


# ---------------------------------------------------------------- G 卫生
IGNORE_MUST = ["__pycache__/", "*.py[cod]", "decisions.log", ".venv/", "dist/", ".env"]
SECRET_RE = re.compile(r"(ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
                       r"AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----)")
LOCAL_PATH_RE = re.compile(r"(/vol[0-9]+/|/volume[0-9]+/|/home/[a-z0-9_-]+/|C:\\\\Users\\\\)")


def check_hygiene(root: Path) -> None:
    gi = root / ".gitignore"
    if not gi.is_file():
        err("缺 .gitignore")
    else:
        body = gi.read_text(encoding="utf-8")
        for pat in IGNORE_MUST:
            if pat not in body:
                warn(f".gitignore 未覆盖 {pat!r}（decisions.log 含片名、dist/ 含构建产物）")
        ok(".gitignore 存在")

    tracked = subprocess.run(["git", "-C", str(root), "ls-files"],
                             capture_output=True, text=True).stdout.split()
    for f in tracked:
        p = root / f
        if not p.is_file():
            continue
        if p.stat().st_size > 5 * 1024 * 1024:
            err(f"跟踪了大文件 {f}（{p.stat().st_size/1e6:.1f} MB）")
        if p.suffix in {".py", ".md", ".json", ".yml", ".yaml", ".txt"}:
            t = p.read_text(encoding="utf-8", errors="ignore")
            if SECRET_RE.search(t):
                err(f"{f} 里疑似有密钥/私钥")
            if p.suffix == ".py" and LOCAL_PATH_RE.search(t):
                warn(f"{f} 里有本机绝对路径（{LOCAL_PATH_RE.search(t).group(0)}…）")

    st = subprocess.run(["git", "-C", str(root), "status", "--porcelain"],
                        capture_output=True, text=True).stdout.strip()
    if st:
        err("工作区有未提交改动，先 commit 再发布:\n    " + "\n    ".join(st.splitlines()[:12]))
    br = subprocess.run(["git", "-C", str(root), "rev-parse", "--abbrev-ref", "HEAD"],
                        capture_output=True, text=True).stdout.strip()
    if br != "main":
        err(f"当前分支 {br!r}，市场默认读 main")
    ok(f"git 工作区/分支检查完成（{br}）")


def check_license(root: Path) -> None:
    lic = root / "LICENSE"
    if not lic.is_file():
        err("缺 LICENSE")
        return
    t = lic.read_text(encoding="utf-8", errors="ignore")
    readme = (root / "README.md").read_text(encoding="utf-8") if (root / "README.md").is_file() else ""
    is_gpl3 = "GNU GENERAL PUBLIC LICENSE" in t and "Version 3" in t
    claims_gpl = "GPL-3.0" in readme
    if is_gpl3 and claims_gpl:
        ok("LICENSE = GPL-3.0，与 README 声明一致")
    elif is_gpl3 != claims_gpl:
        err(f"许可声明冲突：LICENSE 是 GPL-3.0? {is_gpl3}，README 声明 GPL? {claims_gpl}")
    if "Copyright (C)" not in t and "Copyright (c)" not in t:
        warn("LICENSE 里没有版权人声明（GPL 正文本身不含），建议在 README/NOTICE 里写 Copyright (C) 2026 <作者>")


# ---------------------------------------------------------------- main
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("root", nargs="?", default=".")
    ap.add_argument("--owner", default="WilsonBryanz")
    ap.add_argument("--repo", default="MoviePilot-Plugins")
    ap.add_argument("--skip-net", action="store_true")
    a = ap.parse_args()
    root = Path(a.root).resolve()
    print(f"仓库: {root}  (owner={a.owner}, repo={a.repo})\n")

    data = check_index(root, a.owner, a.repo)
    for pid, info in data.items():
        check_plugin(root, pid, info)
    if data:
        extra = {p.name for p in (root / "plugins.v2").iterdir() if p.is_dir()} - {p.lower() for p in data}
        for d in sorted(extra):
            warn(f"plugins.v2/{d}/ 不在索引里（孤儿目录）")
    check_yaml(root)
    check_license(root)
    check_hygiene(root)
    if not a.skip_net:
        check_links(root, a.owner, a.repo)

    for m in PASSES:
        print(f"  ✅ {m}")
    for m in WARNS:
        print(f"  ⚠️  {m}")
    for m in ERRORS:
        print(f"  ❌ {m}")
    print(f"\n结果: {len(PASSES)} 通过 / {len(WARNS)} 警告 / {len(ERRORS)} 错误")
    return 1 if ERRORS else 0


if __name__ == "__main__":
    sys.exit(main())
