# Douyin-Downloader

独立抖音下载器，业务骨架与 BLBLD 对齐，平台接口、签名、解析、直播取流保持抖音独立实现。

## 功能

- 必须先设置有效的抖音 Cookie 才能使用整站功能（未设置或无效时只保留 DYD 登录与 Cookie 设置门）
- 粘贴抖音分享短链 / 视频链接 / 图文 note 链接 / 分享文案（支持一次多个）
- 解析视频与图文作品：优先使用登录 Cookie 的签名详情接口，失败自动回退分享页 `_ROUTER_DATA`
- 视频 MP4 下载；图文多图、文案、封面落盘
- **共创视频**：解析 `cooperation_info`，保存共创作者；作品按主作者 `author` 落盘；历史/动态/收藏卡片显示「共创」标签
- 作者主页解析：主页链接 / 分享链接 / 纯 sec_uid → 资料卡 + 作品列表 + 翻页 + 批量下载
- 我的抖音（点赞 / 收藏）纯 HTTP 签名抓取，分页、直达、下载
- 常用作者收藏、自动监控（监控列表、起始日期、定时检查、冷却、Webhook 通知、自动入队）
- 下载历史分页/搜索/作者过滤/移除/清空、去重
- 直播录制：手动粘贴直播间链接 + 自动开播检测/自动录播
- 百度网盘同步：`/apps/blblbdy/<remote_dir>/<抖音账号昵称>/...`
- 设置/记录备份到百度网盘、5 份归档、从网盘恢复最新备份
- 单用户登录鉴权（PBKDF2 + HMAC 令牌）、改密、备份本地导出/导入
- 移动端优先单页界面，沿用 BLBLD 风格

## 目录结构

```text
server.py                     HTTP 服务与业务接口入口
start.bat                     Windows 本地一键启动脚本
dy/
  core/                       基础层：db、auth、util、account、author_dir、item_cache
  douyin/                     抖音平台层：client、parser、webclient、links、user、cooperation
    sign/                     A-Bogus / WebSign 纯 Python 签名实现（保留原始 LICENSE/NOTICE）
  download/                   下载任务管理与媒体下载
  auto/                       自动监控调度
  live/                       直播录制管理器与取流 worker
  sync/                       百度网盘同步与 blblbdy 客户端
static/                       前端单页资源
.github/workflows/            CI 与发布工作流
```

## 解析与下载

- **作品解析**：优先请求签名详情接口 `/aweme/v1/web/aweme/detail/`；无 Cookie、签名失败、接口空数据、作品不可见或媒体缺失时自动回退分享页解析。
- **解析缓存**：成功解析的 item 在内存中缓存 5 分钟（最多 256 条）；`/api/resolve`、作者作品列表、我的列表都会写入缓存。手动下载携带 `aweme_id` 时会命中缓存，避免再次请求详情接口。
- **直链过期**：下载遇到 403/410/非媒体内容会绕过缓存重新解析一次。
- **下载队列**：并发受 `max_concurrent` 限制；单任务串行执行，支持取消、重试、任务进度增量同步。
- **重试保护**：已下载作品、正在下载中的作品不会被 `/api/retry` 重复提交；自动监控任务重试会保留自动监控回调。
- **完整性校验**：单流下载在已知 `Content-Length` 时校验实际字节数；视频多线程分段下载校验每个分段和合并后大小。
- **文件保存**：先写入任务临时目录，完成后移入最终目录；任务结束或取消时清理临时文件。
- **队列恢复**：未结束任务持久化到 `download_queue`，服务重启后恢复；已下载作品会跳过恢复。
- **任务清理**：完成任务超过阈值时自动淘汰旧记录，并释放任务持有的作品元数据。

## 作者目录与命名

- 作者目录由 `authors.author_dir` 锁定，作者改名不自动变目录
- 业务规则：新作者按**首次昵称**生成：
  ```text
  首次昵称-UID/
  ```
  历史存量目录曾执行一次当前昵称快照更新，之后不自动跟随；`current_nickname` 只更新资料，不改 `author_dir`
- 文件夹模板默认：
  ```text
  {author_dir}/{type}/{date}-{title}
  ```
- 文件名模板默认：
  ```text
  {title}-{author}-{id}
  ```
  主文件名超过 80 字符时只压缩标题，作者、作品 ID、日期保持完整
- 变量：`{author_dir}`、`{author}`、`{title}`、`{date}`、`{type}`、`{uid}`、`{id}`
- 收藏/点赞来源会去掉模板中的作者层，固定落入：
  ```text
  收藏夹/我的收藏/<视频|图文>/<date>-<title>/
  收藏夹/我的喜欢/<视频|图文>/<date>-<title>/
  ```

## 自动监控

- 支持监控列表、检查间隔、起始日期 `auto_cutoff_date`、风控冷却、企业微信 Webhook、日志
- 首次检查：未设置起始日期时处理当前未下载作品；设置起始日期后按日期边界扫描/补下载
- 带起始日期时日常最多快速扫最新 2 批；每 24 小时完整补扫一次（最多 50 批）；起始日期变化或手动「立即检查」强制完整补扫
- 每轮最多提交 `auto_batch_limit` 个新任务（默认 5，可在高级设置调整），避免一次性大量入队触发风控
- 多监控用户按轮次轮换起始顺序，避免全局额度被前面的用户长期占用
- 下载失败移出已见名单；风控/解析类失败累计达到阈值后按 `auto_cooldown_minutes` 冷却；冷却状态持久化，重启后继续冷却
- 作品不存在/已删除、分享页不支持、无可用媒体等永久失败会写入阻塞记录并跳过自动重试；可在界面点击失败标记清除
- 下载成功才保留已见状态；取消自动任务保持已见且不计入失败冷却
- 监控作者可单独开启「录播」标记；自动监控检查时若录播总开关开启会联动直播检测

## 直播录制

- 总开关 `live_record_enabled`（关闭时禁止任何录制入口，并停止当前录制）
- 手动：粘贴 `https://live.douyin.com/{房间号}` 开始/停止
- 自动：监控列表逐作者「录播」开关，系统每 90 秒独立检测开播；下播自动停
- 配置：`live_qn`（兼容配置项）、`live_segment_minutes`、`live_reconnect_delay`、`live_max_retry`
- POSIX 下 ffmpeg 通过 `ionice -c2 -n7 nice -n 10` 降低 CPU/IO 优先级；命令不存在或 Windows 时保持原样
- 取流使用独立的 `dy/live/worker.py`（Playwright 无头浏览器）获取流地址，再由 ffmpeg 直录 `.flv`（不转码）
- 直播取流需要可用的 Playwright 环境，可用 `DY_BROWSER_PYTHON` / `DY_BROWSER_PATH` 指定；直播录制需要 `ffmpeg`（或 `DY_FFMPEG`）
- 保存目录：`下载根目录/<抖音账号昵称>/录播/<主播昵称>/`

## 百度网盘同步

- 下载成功后立即唤醒同步线程扫描新文件；同步线程也按 `interval_seconds` 定期扫描下载目录
- 只上传稳定文件（默认等待 `settle_seconds`）；上传成功后可按 `delete_local` 删除本地文件
- 远端目录默认 `/apps/blblbdy/<remote_dir>/...`
- 设置/记录备份：上传新 latest 前把旧 latest 归档为 `dydl-backup-YYYYMMDD-HHMMSS.json`，保留最近 5 份
- 支持「从网盘恢复最新备份」：恢复前自动生成本地 SQLite 快照（保留最近 5 份）

## 备份与恢复

本地/手动导出包含：

- 下载设置、登录凭据、抖音 Cookie
- 自动监控配置 `auto_config` / 监控作者 `auto_users`
- 网盘同步配置 `sync_config`
- 作者目录映射 `authors`
- 下载历史
- 百度网盘应用/授权凭据（仅手动导出；网盘自动备份不包含）

本地「账号设置 → 备份与恢复」可导出/导入 JSON 备份；网盘备份也可下载后导入。
注意：手动导出的备份包含 Cookie、登录密码哈希和百度凭据，请妥善保管。

## 本地运行

Linux / macOS：

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
DY_AUTH=off DY_PORT=8010 .venv/bin/python server.py
```

打开 http://127.0.0.1:8010 。

Windows：

- 双击项目根目录的 `start.bat`，会自动查找/安装 Python 3.10+、创建 `.venv`、安装依赖并启动
- 默认打开 http://localhost:8010；端口可用 `set DY_PORT=8080` 覆盖
- 直播录制需要系统 PATH 中有 `ffmpeg`，或设置 `DY_FFMPEG`；直播取流需要可用的 Playwright 环境

生产/反代部署必须设置 `DY_AUTH=on` 与强密码 `DY_PASSWORD`（首次初始化账号 `DY_USER`，默认 admin）。

## 环境变量

- `DY_PORT`：监听端口（默认 8010）
- `DY_HOST`：监听地址（默认 127.0.0.1）
- `DY_AUTH`：on / off / auto（默认 auto：仅非回环监听时开启）
- `DY_USER` / `DY_PASSWORD`：首次启动写入默认登录凭据
- `DY_DATA_DIR`：SQLite 与缓存目录（默认 `./data`）
- `DY_DOWNLOAD_DIR`：默认下载目录（默认 `./downloads`）
- `DY_LOG_DIR`：日志目录（默认 `./logs`）
- `DY_BROWSER_PYTHON` / `DY_BROWSER_PATH`：直播取流子进程使用的 Python 与浏览器目录
- `DY_FFMPEG`：ffmpeg 可执行文件路径（默认 PATH 中 ffmpeg）
- `DY_BAIDU_KEY` / `DY_BAIDU_SECRET`：百度网盘应用凭据（或 `<数据目录>/.baidu_app.json`，权限 600）

## 本地检查

```bash
python -m compileall -q server.py dy/
python -c "import server; print('import ok')"
for f in static/*.js; do node --check "$f"; done
```

CI 使用同样三项检查（依赖安装后执行），见 `.github/workflows/ci.yml`。

## 打包发布

`.github/workflows/release.yml` 支持推送 `v*` tag 或手动触发发布：

```bash
git tag v0.5.37
git push origin v0.5.37
```

生成两个压缩包并上传 GitHub Release：

- `douyin-downloader-server-<版本>.zip`：服务器版，不含 `start.bat`、ffmpeg、开发与运行期文件
- `douyin-downloader-local-<版本>.zip`：本地版，包含 `start.bat`，适用于 Windows 双击启动
- `SHA256SUMS`：两个压缩包的校验和

发布前会执行 Python 语法检查、静态 JS 检查、发行包内容断言。

## 说明

- 仅保存公开可访问作品，不绕过付费/私密/DRM；失效或受限链接会提示错误
- 媒体直链会过期，下载失败（403/410/非媒体内容）自动重新解析一次
- Cookie 失效时接口提示错误，请到账号设置更新
- 抖音 CDN 常规封面/多图优先直连，失败后回退 `/api/thumbnail` 代理；非头像请求不落服务端缓存
- 头像类（当前登录用户、资料卡、常用作者、监控列表）走 `/api/thumbnail?...&avatar=1&v=2`：服务端缓存到 `data/.cache/avatars/`，30MB LRU、7 天 TTL、Pillow 缩放转 WebP，浏览器缓存 1 天
- 明确不缓存：搜索候选头像、视频封面、动态多图、表情、直播封面、全屏预览原图、内联 SVG
- `/api/thumbnail` 代理并发 1，保留域名白名单、图片验证、大小上限、普通请求失败后浏览器指纹回退
