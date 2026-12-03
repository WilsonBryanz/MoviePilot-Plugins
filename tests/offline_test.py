"""脱机验证：用桩模块模拟 MoviePilot 运行时，端到端跑两个插件的事件处理器。
不依赖 docker / 宿主，验证的是插件自身逻辑与事件契约字段用法。
"""
import os
import sys
import types
import enum
import tempfile
import subprocess

PLUGIN_DIR = os.environ.get("PLUGIN_DIR") or os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "plugins.v2")


# ----------------------------------------------------------------- 桩：app 包
def make_stubs():
    app = types.ModuleType("app")
    app.__path__ = []

    plugins = types.ModuleType("app.plugins")

    class _PluginBase:
        plugin_name = ""
        plugin_desc = ""
        plugin_version = ""
        plugin_author = ""
        plugin_icon = ""
        plugin_config_prefix = ""
        auth_level = 1

        def get_data_path(self, plugin_id=None):
            p = os.path.join(tempfile.gettempdir(), "mp_plugin_data", self.__class__.__name__)
            os.makedirs(p, exist_ok=True)
            return p

        def get_data(self, key=None, plugin_id=None):
            return {}

        def save_data(self, key, value, plugin_id=None):
            return None

        def update_config(self, config=None):
            return None

    plugins._PluginBase = _PluginBase

    schemas = types.ModuleType("app.schemas")
    schemas.__path__ = []

    class ChainEventData:
        pass

    class TransferRenameEventData(ChainEventData):
        def __init__(self, template_string="", rename_dict=None, path=None,
                     render_str="", source_path=None, source_item=None):
            self.template_string = template_string
            self.rename_dict = rename_dict if rename_dict is not None else {}
            self.path = path
            self.render_str = render_str
            self.source_path = source_path
            self.source_item = source_item
            self.updated = False
            self.updated_str = None
            self.source = "未知拦截源"

    class TransferRenameBuildEventData(ChainEventData):
        def __init__(self, template_string="", rename_dict=None, source_path=None, source_item=None):
            self.template_string = template_string
            self.rename_dict = rename_dict if rename_dict is not None else {}
            self.source_path = source_path
            self.source_item = source_item

    class _FileItem:
        def __init__(self, path=""):
            self.path = path

    class TransferOverwriteCheckEventData(ChainEventData):
        def __init__(self, fileitem, target_item, target_path="", overwrite_mode="size",
                     target_storage="local", transfer_type="copy"):
            self.fileitem = fileitem
            self.target_item = target_item
            self.target_storage = target_storage
            self.target_path = target_path
            self.overwrite_mode = overwrite_mode
            self.transfer_type = transfer_type
            self.options = None
            self.source_size = None
            self.target_size = None
            self.overwrite = None
            self.source = "未知处理源"
            self.reason = ""

    event_mod = types.ModuleType("app.schemas.event")
    event_mod.TransferRenameEventData = TransferRenameEventData
    event_mod.TransferRenameBuildEventData = TransferRenameBuildEventData
    event_mod.TransferOverwriteCheckEventData = TransferOverwriteCheckEventData
    event_mod.FileItem = _FileItem
    schemas.event = event_mod

    class ChainEventType(enum.Enum):
        TransferRename = "transfer.rename"
        TransferRenameBuild = "transfer.rename.build"
        TransferOverwriteCheck = "transfer.overwrite.check"

    types_mod = types.ModuleType("app.schemas.types")
    types_mod.ChainEventType = ChainEventType
    schemas.types = types_mod

    sdk = types.ModuleType("app.sdk")
    sdk.__path__ = []

    class Event:
        def __init__(self, event_data):
            self.event_data = event_data

    class EventManager:
        def __init__(self):
            self.handlers = []
            self.instances = {}   # 模拟 EventBindingResolver：类名 -> 插件实例

        def register(self, etype, priority=10):
            def deco(fn):
                self.handlers.append((etype, priority, fn))
                return fn
            return deco

        def send_event(self, etype, data):
            ev = Event(data)
            for t, p, fn in list(self.handlers):
                if t != etype:
                    continue
                cls_name = fn.__qualname__.split(".")[0]
                inst = self.instances.get(cls_name)
                if inst is not None:
                    fn(inst, ev)
                else:
                    fn(ev)
            return ev

    eventmanager = EventManager()

    class _Logger:
        def info(self, m): print("[INFO]", m)
        def warning(self, m): print("[WARN]", m)
        def error(self, m): print("[ERROR]", m)
        def debug(self, m): pass

    events_mod = types.ModuleType("app.sdk.events")
    events_mod.Event = Event
    events_mod.eventmanager = eventmanager
    sdk.events = events_mod

    logging_mod = types.ModuleType("app.sdk.logging")
    logging_mod.logger = _Logger()
    sdk.logging = logging_mod

    for name, mod in [
        ("app", app), ("app.plugins", plugins), ("app.schemas", schemas),
        ("app.schemas.event", event_mod), ("app.schemas.types", types_mod),
        ("app.sdk", sdk), ("app.sdk.events", events_mod), ("app.sdk.logging", logging_mod),
    ]:
        sys.modules[name] = mod

    return eventmanager, Event, TransferRenameEventData, TransferRenameBuildEventData, \
        TransferOverwriteCheckEventData, _FileItem, ChainEventType


(eventmanager, Event, TransferRenameEventData, TransferRenameBuildEventData,
 TransferOverwriteCheckEventData, FileItem, ChainEventType) = make_stubs()


def load_plugin(pid, class_name):
    sys.path.insert(0, os.path.join(PLUGIN_DIR, pid))
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "plug_" + pid, os.path.join(PLUGIN_DIR, pid, "__init__.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules["plug_" + pid] = mod
    spec.loader.exec_module(mod)
    return getattr(mod, class_name)


# ----------------------------------------------------------------- 造测试视频
def make_video(path, w, h):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
         "-i", "testsrc=size=%dx%d:rate=1:duration=1" % (w, h),
         "-c:v", "libx264", "-pix_fmt", "yuv420p", path],
        check=True,
    )


def main():
    results = []
    tmp = tempfile.mkdtemp(prefix="mpv_test_")

    # ---------------- VideoFormatProbe
    VFP = load_plugin("videoformatprobe", "VideoFormatProbe")
    p = VFP.__new__(VFP)
    p._enabled = True
    p._timeout = 20
    p._overwrite_existing = False
    p._ffprobe_path = "ffprobe"
    p._cache_size = 512
    p._cache = __import__("collections").OrderedDict()
    eventmanager.instances["VideoFormatProbe"] = p

    cases = [(1920, 1080, "1080p"), (3840, 1640, "2160p"), (1280, 720, "720p"), (720, 480, "480p")]
    for w, h, expect in cases:
        f = os.path.join(tmp, "v_%dx%d.mkv" % (w, h))
        make_video(f, w, h)
        rd = {"title": "测试剧", "videoFormat": "", "fileExt": ".mkv"}
        ed = TransferRenameBuildEventData(
            template_string="{{title}}.{{videoFormat}}{{fileExt}}",
            rename_dict=rd, source_path=f)
        eventmanager.send_event(ChainEventType.TransferRenameBuild, ed) if hasattr(ChainEventType, "TransferRenameBuild") else None
        got = ed.rename_dict.get("videoFormat")
        results.append(("VFP %dx%d 探测" % (w, h), got == expect, "%s (期望 %s)" % (got, expect)))

    # 已有分辨率 + 不覆盖 → 保持不变
    f = os.path.join(tmp, "v_1920x1080.mkv")
    rd = {"title": "测试剧", "videoFormat": "2160p", "fileExt": ".mkv"}
    ed = TransferRenameBuildEventData(template_string="x", rename_dict=rd, source_path=f)
    eventmanager.send_event(ChainEventType.TransferRenameBuild, ed)
    results.append(("VFP 已有分辨率不被覆盖", ed.rename_dict.get("videoFormat") == "2160p",
                    ed.rename_dict.get("videoFormat")))

    # 文件不存在 → 不改
    rd = {"title": "测试剧", "videoFormat": "", "fileExt": ".mkv"}
    ed = TransferRenameBuildEventData(template_string="x", rename_dict=rd,
                                      source_path=os.path.join(tmp, "nope.mkv"))
    eventmanager.send_event(ChainEventType.TransferRenameBuild, ed)
    results.append(("VFP 文件不存在时放行", ed.rename_dict.get("videoFormat") == "", repr(ed.rename_dict.get("videoFormat"))))

    # cache_size 硬上限钳制（防止误填超大值导致内存无界增长）
    expect_clamp = {"999999": 2048, "5000": 2048, "512": 512, "100": 100, "0": 0, "-5": 0, "abc": 512}
    for raw, exp in expect_clamp.items():
        q = VFP.__new__(VFP)
        q.init_plugin(config={"enabled": True, "cache_size": raw})
        results.append(("VFP cache_size=%s 钳制" % raw, q._cache_size == exp,
                        "%s (期望 %s)" % (q._cache_size, exp)))
    # None → 默认 512
    q = VFP.__new__(VFP)
    q.init_plugin(config={"enabled": True})
    results.append(("VFP cache_size 缺省", q._cache_size == 512, "%s (期望 512)" % q._cache_size))

    # 目录型源：整季文件夹 / 一集一个文件夹 / BDMV 蓝光结构
    ep_dir = os.path.join(tmp, "EpFolder")
    make_video(os.path.join(ep_dir, "Show.S01E01.mkv"), 3840, 2160)
    rd = {"title": "测试剧", "videoFormat": "", "fileExt": ".mkv"}
    ed = TransferRenameBuildEventData(template_string="x", rename_dict=rd, source_path=ep_dir)
    eventmanager.send_event(ChainEventType.TransferRenameBuild, ed)
    results.append(("VFP 单集目录取目录内视频", ed.rename_dict.get("videoFormat") == "2160p",
                    repr(ed.rename_dict.get("videoFormat"))))

    pack = os.path.join(tmp, "SeasonPack")
    make_video(os.path.join(pack, "Show.S01E01.mkv"), 1920, 1080)
    make_video(os.path.join(pack, "Show.S01E02.mkv"), 1920, 1080)
    rd = {"title": "测试剧", "videoFormat": "", "fileExt": ".mkv"}
    ed = TransferRenameBuildEventData(template_string="x", rename_dict=rd, source_path=pack)
    eventmanager.send_event(ChainEventType.TransferRenameBuild, ed)
    results.append(("VFP 整季多集目录跳过", ed.rename_dict.get("videoFormat") == "",
                    repr(ed.rename_dict.get("videoFormat"))))

    bdmv = os.path.join(tmp, "BDMV")
    make_video(os.path.join(bdmv, "BDMV", "STREAM", "00001.m2ts"), 1280, 720)
    make_video(os.path.join(bdmv, "BDMV", "STREAM", "00002.m2ts"), 1920, 1080)
    rd = {"title": "测试片", "videoFormat": "", "fileExt": ".mkv"}
    ed = TransferRenameBuildEventData(template_string="x", rename_dict=rd, source_path=bdmv)
    eventmanager.send_event(ChainEventType.TransferRenameBuild, ed)
    results.append(("VFP BDMV 取最大 m2ts", ed.rename_dict.get("videoFormat") == "1080p",
                    repr(ed.rename_dict.get("videoFormat"))))

    # ---------------- TransferGuard
    TG = load_plugin("transferguard", "TransferGuard")
    _tg_mod = sys.modules["plug_transferguard"]
    TG_DEFAULT_EPISODE_PATTERNS = _tg_mod.DEFAULT_EPISODE_PATTERNS
    TG_DEFAULT_JUNK_PATTERNS = _tg_mod.DEFAULT_JUNK_PATTERNS
    g = TG.__new__(TG)
    g._enabled = True
    g._rescue_by_episode = True
    g._guard_overwrite = True
    g._log_decisions = True
    g._log_max_bytes = 8 * 1024 * 1024
    g._episode_patterns = [dict(x) for x in TG_DEFAULT_EPISODE_PATTERNS]
    g._junk_patterns = list(TG_DEFAULT_JUNK_PATTERNS)
    g._log_path = os.path.join(tmp, "decisions.log")
    eventmanager.instances["TransferGuard"] = g

    # 1) 模板含 season_episode → 重渲染补集号
    tpl = "{{title}} ({{year}})/Season {{season}}/{{title}}.{{season_episode}}{{fileExt}}"
    rd = {"title": "某剧", "year": "2026", "season": "1", "season_episode": "",
          "videoFormat": "1080p", "fileExt": ".mkv"}
    ed = TransferRenameEventData(template_string=tpl, rename_dict=rd,
                                 render_str="某剧 (2026)/Season 1/某剧..mkv",
                                 source_path="/dl/某剧.S01E05.1080p.mkv")
    eventmanager.send_event(ChainEventType.TransferRename, ed)
    ok = ed.updated and "S01E05" in (ed.updated_str or "") and "S01E005" not in (ed.updated_str or "")
    results.append(("TG 模板重渲染补集号", ok, ed.updated_str))

    # 2) 目标已有集号 → 不动
    ed = TransferRenameEventData(template_string=tpl, rename_dict=rd,
                                 render_str="某剧 (2026)/Season 1/某剧.S01E05.mkv",
                                 source_path="/dl/某剧.S01E05.1080p.mkv")
    eventmanager.send_event(ChainEventType.TransferRename, ed)
    results.append(("TG 已含集号不改写", not ed.updated, str(ed.updated)))

    # 3) 源无集号（电影）→ 放行
    ed = TransferRenameEventData(template_string=tpl, rename_dict=rd,
                                 render_str="某电影 (2026)/某电影.mkv",
                                 source_path="/dl/Some.Movie.2026.1080p.mkv")
    eventmanager.send_event(ChainEventType.TransferRename, ed)
    results.append(("TG 电影放行", not ed.updated, str(ed.updated)))

    # 4) 覆盖拦截：目标无集号
    src = FileItem("/dl/剧.S01E05.mkv")
    tgt = FileItem("/lib/剧/Season 1/剧.mkv")
    ed = TransferOverwriteCheckEventData(fileitem=src, target_item=tgt, target_path="/lib/剧/Season 1/剧.mkv")
    eventmanager.send_event(ChainEventType.TransferOverwriteCheck, ed)
    results.append(("TG 拦截覆盖(目标无集号)", ed.overwrite is False and bool(ed.reason),
                    "overwrite=%s reason=%s" % (ed.overwrite, ed.reason)))

    # 5) 覆盖拦截：集号不同
    ed = TransferOverwriteCheckEventData(fileitem=FileItem("/dl/剧.S01E05.mkv"),
                                         target_item=FileItem("/lib/剧.S01E02.mkv"),
                                         target_path="/lib/剧.S01E02.mkv")
    eventmanager.send_event(ChainEventType.TransferOverwriteCheck, ed)
    results.append(("TG 拦截覆盖(集号不同)", ed.overwrite is False and "S01E05" in (ed.reason or "")
                    and "S01E02" in (ed.reason or ""), ed.reason))

    # 6) 同集 → 不表态
    ed = TransferOverwriteCheckEventData(fileitem=FileItem("/dl/剧.S01E05.1080p.mkv"),
                                         target_item=FileItem("/lib/剧.S01E05.720p.mkv"),
                                         target_path="/lib/剧.S01E05.720p.mkv")
    eventmanager.send_event(ChainEventType.TransferOverwriteCheck, ed)
    results.append(("TG 同集不插手", ed.overwrite is None, str(ed.overwrite)))

    # 7) 季集格式覆盖度：中英文常见写法都要认得，电影不能被误判
    episode_cases = [
        ("S01E01", "Show.S01E01.mkv", (1, 1)),
        ("S02E05", "Show.S02E05.1080p.mkv", (2, 5)),
        ("S01E01E02 多集", "Show.S01E01E02.mkv", (1, 1)),
        ("S01E01-E02 多集", "Show.S01E01-E02.mkv", (1, 1)),
        ("第1季第1集", "庆余年.第1季第1集.mkv", (1, 1)),
        ("第2季第5集", "庆余年.第2季第5集.mkv", (2, 5)),
        ("第2季.第5集", "庆余年.第2季.第5集.mkv", (2, 5)),
        ("第二季第五集", "庆余年.第二季.第五集.mkv", (2, 5)),
        ("第一季第一集", "庆余年.第一季.第一集.mkv", (1, 1)),
        ("第十集", "庆余年.第十集.mkv", (1, 10)),
        ("第二十三集", "庆余年.第二十三集.mkv", (1, 23)),
        ("第5-6集", "庆余年.第5-6集.mkv", (1, 5)),
        ("1x05", "Show.1x05.mkv", (1, 5)),
        ("12x08", "Show.12x08.mkv", (12, 8)),
        ("Season 2 Episode 5", "Show.Season.2.Episode.5.mkv", (2, 5)),
        ("S02EP05", "Show.S02EP05.mkv", (2, 5)),
        ("S02.E05", "Show.S02.E05.mkv", (2, 5)),
        ("EP05", "Show.EP05.mkv", (1, 5)),
        ("E05", "Show.E05.mkv", (1, 5)),
        ("[05]", "[Group] Show [05].mkv", (1, 5)),
        ("- 05", "Show - 05.mkv", (1, 5)),
    ]
    for label, name, want in episode_cases:
        s_, e_, _ = g.parse_episode(name)
        results.append(("TG 季集识别 " + label, (s_, e_) == want,
                        "(%s,%s) 期望 %s" % (s_, e_, want)))

    movie_cases = ["Interstellar.2014.2160p.mkv", "流浪地球2.2023.mkv", "1917.2019.mkv",
                   "Blade.Runner.2049.2017.mkv", "Some.Movie.2023.1080p.x265.mkv"]
    for name in movie_cases:
        s_, e_, _ = g.parse_episode(name)
        results.append(("TG 电影不误判 " + name, e_ is None, "(%s,%s)" % (s_, e_)))

    # 8) 跨季同集号必须拦：以前「第2季第5集」的季号会丢成 1，导致误放行
    ed = TransferOverwriteCheckEventData(fileitem=FileItem("/dl/剧.第2季第5集.mkv"),
                                         target_item=FileItem("/lib/剧/Season 1/剧.S01E05.mkv"),
                                         target_path="/lib/剧/Season 1/剧.S01E05.mkv")
    eventmanager.send_event(ChainEventType.TransferOverwriteCheck, ed)
    results.append(("TG 跨季同集号拦截(中文季集)", ed.overwrite is False, str(ed.reason)))

    # ---------------- 交互入口（点卡片去哪里 / 项目主页跳哪）
    # 宿主判定规则（app/foundation/reflection.py: ObjectUtils.check_method）：
    # 解析方法体 AST，体全部是占位语句（文档字符串 / pass / ...）时视为「未实现」→ has_page=False
    # → 前端 ta() 走 Hn() 打开配置页；否则走 zn() 打开数据页（我们的页是空的，就成空白页）。
    # 这里用同样的 AST 规则复现，避免改回 return [] 又被判成 has_page=True。
    import ast
    import inspect
    import textwrap

    REPO_URL = "https://github.com/WilsonBryanz/MoviePilot-Plugins"

    def _is_placeholder_stmt(stmt) -> bool:
        if isinstance(stmt, ast.Pass):
            return True
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant):
            return isinstance(stmt.value.value, (str, type(Ellipsis)))
        return False

    def _hook_is_placeholder(fn) -> bool:
        tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
        node = tree.body[0]
        return bool(node.body) and all(_is_placeholder_stmt(st) for st in node.body)

    for _name, _cls in (("VFP", VFP), ("TG", TG)):
        _fn = getattr(_cls, "get_page", None)
        _ok = _fn is not None and _hook_is_placeholder(_fn)
        results.append((_name + " has_page=False（点卡片直接进配置页）", _ok,
                        "get_page 为占位" if _ok else "get_page 有实现 → 会先弹空数据页"))
        _au = getattr(_cls, "author_url", "")
        results.append((_name + " 项目主页指向仓库", _au == REPO_URL, str(_au)))

    # ---------------- 结果
    print("\n" + "=" * 60)
    passed = 0
    for name, ok, detail in results:
        print(("PASS " if ok else "FAIL ") + name + "  ->  " + str(detail))
        passed += 1 if ok else 0
    print("=" * 60)
    print("%d/%d 通过" % (passed, len(results)))
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
