# Changelog

## VideoFormatProbe 1.2.0 — 2026-12-03

- **支持目录型源**：`transfer.rename.build` 拿到的 `source_path` 有时是目录而不是文件（一集一个文件夹、BDMV 蓝光结构）。
  旧版直接把它丢给 ffprobe，ffprobe 读不了目录 → 探测失败 → 放行，所以这类片源永远不带分辨率。现在先定位视频文件：
  `BDMV/STREAM` 取体积最大的 `m2ts`；其它目录只在里面有**唯一一个**视频文件时探测；深度上限 3 层、条目上限 500。
- **整季多集目录跳过**：一个文件夹里多集分辨率可能不同，不拿一集代表整季。
- **电影与剧集同一套判定**：插件不解析文件名，只读真实像素。剧集 `Show.S01E01.mkv`、`庆余年.第1季第1集.mkv`、
  `[组] 番剧 - 05 [1080p].mkv` 实测都正确写入 `videoFormat`；电影行为不变（已用 9 个电影样本回归，无误判）。
- 文档澄清：季集号由 MoviePilot 主程序解析，本插件只负责 `videoFormat` 字段。
- 版本号 1.1.1 → 1.2.0；事件契约、配置项无变化。

## TransferGuard 1.2.0 — 2026-12-03

- **季集识别规则 9 → 14 条**，补齐常见剧集命名：
  - 新增 `第N季第M集`（`第1季第1集`、`第2季.第5集`、`第二季第五集`）
  - 新增中文数字支持：`十`、`二十三`、`一百零五` 自动转阿拉伯数字（`_to_int`）
  - 新增 `S01E01E02` / `S01E01-E02-E03` 多集连写（必须先于单集规则，否则只取第一集）
  - 新增 `S02EP05`（`EP` 写法）、`Season 2 Episode 5`、`1x05`
- **规则顺序修正**：`第n季第m集` 排在 `第n集` 之前，否则季号会被丢成 1；`第n-m集` 排在 `第n集` 之前，否则区间只取到首集。
- **电影不误判**：`1x05` 前后加词边界，`2023x264`、`1080p`、`1917`、`2049` 不会被当成季集（已用 9 个电影样本回归）。
- 版本号 1.1.1 → 1.2.0；事件契约、配置项、覆盖判定逻辑无变化。

## VideoFormatProbe 1.1.1 — 2026-12-03

- **点卡片不再先弹空白页**：宿主按 `has_page` 决定点击去向（`has_page ? 打开数据页 : 打开配置页`）。
  旧版 `get_page()` 写成 `return []`，宿主的 `ObjectUtils.check_method` 认为「方法已实现」→ `has_page=True`
  → 打开一个空数据页，用户还得再点右下角「设置」。现按官方插件（`AutoDiagnosis` / `HistoryClear`）写法，
  `get_page()` 改为只含占位语句，`has_page=False`，点卡片直接进配置页。
- **「进入项目主页」跳到正确仓库**：宿主取 `repo_url`，为空时回退 `author_url`。本插件 `repo_url`
  由来源绑定注入，未绑定时为 `None`；旧版 `author_url` 是个人主页 `https://github.com/WilsonBryanz`，所以跳错。
  现改为仓库地址 `https://github.com/WilsonBryanz/MoviePilot-Plugins`，两条路径都指向正确项目
  （与同为自建市场的第三方插件 `Fnmvscheduler` 写法一致）。
- 版本号 1.1.0 → 1.1.1；事件契约、配置项、整理行为均无变化。

## TransferGuard 1.1.1 — 2026-12-03

- **点卡片不再先弹空白页**：宿主按 `has_page` 决定点击去向（`has_page ? 打开数据页 : 打开配置页`）。
  旧版 `get_page()` 写成 `return []`，宿主的 `ObjectUtils.check_method` 认为「方法已实现」→ `has_page=True`
  → 打开一个空数据页，用户还得再点右下角「设置」。现按官方插件（`AutoDiagnosis` / `HistoryClear`）写法，
  `get_page()` 改为只含占位语句，`has_page=False`，点卡片直接进配置页。
- **「进入项目主页」跳到正确仓库**：宿主取 `repo_url`，为空时回退 `author_url`。本插件 `repo_url`
  由来源绑定注入，未绑定时为 `None`；旧版 `author_url` 是个人主页 `https://github.com/WilsonBryanz`，所以跳错。
  现改为仓库地址 `https://github.com/WilsonBryanz/MoviePilot-Plugins`，两条路径都指向正确项目
  （与同为自建市场的第三方插件 `Fnmvscheduler` 写法一致）。
- 版本号 1.1.0 → 1.1.1；事件契约、配置项、整理行为均无变化。

## 仓库首次公开（v1.1.0）

- 许可证采用 **GPL-3.0-only**：插件以 `from app.plugins import _PluginBase` 在主程序进程内运行，与 GPL-3.0 的 MoviePilot 构成单一组合作品。
- 市场结构：根 `package.v2.json`（索引）+ `plugins.v2/<插件ID小写>/`（代码与详情页）。`plugins.v2/<id>/README.md` 就是插件市场详情页正文。
- 兼容范围声明为 `>=3.1.6,<4`。依据（已核对源码，非推测）：v3.1.6 的 `app/modules/filemanager/transhandler.py:2041` 已构造并发出 `TransferRenameBuild` 事件；`TransferRenameEventData` / `TransferRenameBuildEventData` / `TransferOverwriteCheckEventData` 三个类的字段在 v3.1.6 与 v3.3.0 逐字一致（含 `reason`）。
- 文档与代码对齐：市场描述与插件类 `plugin_desc` 为同一句；整理守卫的「集号识别规则」「排除规则」两个配置补入说明；决策日志上限 8 MB 为固定值，不开放配置。
- 新增 `scripts/verify-plugin-repo.py`（静态契约校验）、`scripts/preflight.py`（发布前八组检查）、`.github/workflows/preflight.yml`（CI 闸门）。

## VideoFormatProbe 1.1.0 — 2026-12-03

- **改用 `transfer.rename.build`**：在渲染前只写 `rename_dict["videoFormat"]`，不再自己重渲染模板。
  修掉旧实现的两个问题：① 会冲掉 SmartRename 一类插件对文件名的改写；② 模板不引用 `videoFormat` 时静默无效。
- 新增配置：`ffprobe_path`（ffprobe 路径）、`cache_size`（缓存条数，0 = 不缓存）。
- 缓存改为有上限的 LRU，旧版是无界 dict（长时间运行会一直涨）。`cache_size` 除按配置生效外还有硬上限 2048 条（`_CACHE_MAX`），防止误填超大值导致内存无界增长。
- ffprobe 路径可配置（自编译 ffmpeg 时不依赖容器 PATH）。

## TransferGuard 1.1.0 — 2026-12-03

- **拦截覆盖时写入 `reason`**：界面提示从「插件决定不覆盖已有文件」变成具体原因（如「源是 S01E05，目标是 S01E02，不是同一集」）。
- **补集号改为用用户模板重渲染**：旧版硬编码 `Season %02d` 目录和 `SxxExx` 文件名，会覆盖用户自定义的目录结构与命名顺序；新版沿用 `template_string`，保留既有目录结构，模板里没有集号字段时才退化为插入集号。
- 集号格式从 `S01E005` 修正为 `S01E05`（与 MoviePilot / Emby 惯例一致，100+ 集仍是三位）。
- 决策日志按大小轮转（默认 8 MB → `.1`），避免长期运行写满磁盘。
- 去掉未使用的导入。

## 兼容性说明（v1.1.0）

- 已在 MoviePilot **v3.3.0** 源码上逐字段核对事件契约：
  `TransferRenameEventData`（`rename_dict` / `render_str` / `source_path` / `updated_str` / `updated` / `source`）、
  `TransferRenameBuildEventData`（`rename_dict` / `source_path`）、
  `TransferOverwriteCheckEventData`（`fileitem` / `target_item` / `target_path` / `overwrite` / `reason`）全部一致。
- 验证方式与结果（均为真实执行）：
  - 12 条离线桩用例：4 档分辨率（含 `3840x1640` 裁边 4K）、已有分辨率不覆盖、文件不存在放行、模板补集号、已含集号不改写、电影放行、两种拦截、同集放行。
  - 14 条真实契约用例：在 MoviePilot v3.3.0 容器内（Python 3.14.7）用镜像自带的 `app.schemas.event` 事件类驱动，全部通过。
- 已在运行中的 v3.3.0 实例上部署验证：两插件均 `state=True`、版本 1.1.0，启动日志无异常。

## VideoFormatProbe 1.0.0 / TransferGuard 1.0.0 — 初始版本

- VideoFormatProbe：ffprobe 探宽高，按宽度判档，注入 `videoFormat`。
- TransferGuard：解析集号补文件名 + 拦截不同集覆盖 + 决策日志。
