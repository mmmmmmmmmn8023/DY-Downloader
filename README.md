# Douyin-Downloader

独立抖音下载器，业务骨架与 BLBLD 对齐，平台接口/解析/取流保持抖音独立实现。

## 功能
- 必须先设置有效的抖音 Cookie 才能使用整站功能（未设置或无效时只保留 DYD 登录与 Cookie 设置门）
- 粘贴抖音分享短链 / 视频链接 / 图文 note 链接 / 分享文案（支持一次多个）
- 解析视频与图文作品（分享页 `_ROUTER_DATA`，需要有效 Cookie）
- 视频 MP4 下载；图文多图、文案、封面落盘
- **共创视频**：解析 `cooperation_info`，保存共创作者；作品按主作者 `author` 落盘；历史/动态/收藏卡片显示「共创」标签并悬停查看共创作者
- 作者主页解析：主页链接 / 分享链接 / 纯 sec_uid → 资料卡 + 作品动态卡 + 翻页 + 批量下载
- 我的抖音（点赞 / 收藏）纯 HTTP 签名抓取，分页、直达、下载
- 常用作者收藏、自动监控（监控列表、起始日期、定时检查、冷却、Webhook 通知、自动入队）
- 下载历史分页/搜索/作者过滤/移除/清空、去重
- 直播录制：手动粘贴直播间链接 + 自动开播检测/自动录播
- 百度网盘同步：`/apps/blblbdy/<remote_dir>/<抖音账号昵称>/...`
- 设置/记录备份到百度网盘、5 份归档、从网盘恢复最新备份
- 单用户登录鉴权（PBKDF2 + HMAC 令牌）、改密、备份本地导出/导入
- 移动端优先单页界面，沿用 BLBLD 风格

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
  生产常用 `{title}-{author}-{id}-{date}`；主文件名超过 80 字符时只压缩标题，作者、作品 ID、日期保持完整
- 变量：`{author_dir}`、`{author}`、`{title}`、`{date}`、`{type}`、`{uid}`、`{id}`
- 收藏/点赞来源会去掉模板中的作者层，固定落入：
  ```text
  收藏夹/我的收藏/<视频|图文>/<date>-<title>/
  收藏夹/我的喜欢/<视频|图文>/<date>-<title>/
  ```

## 自动监控
- 监控列表、检查间隔、起始日期 `auto_cutoff_date`、风控冷却、企业微信 Webhook、日志
- 首次检查与 BLBLD 对齐：未设置起始日期时处理当前未下载作品；设置起始日期后按日期边界扫描/补下载
- 日常自动检查带起始日期时最多快速扫最新 2 批；每 24 小时完整补扫一次（最多 50 批）；起始日期变化立即完整补扫；手动「立即检查」强制完整补扫
- 自动监控每轮最多提交 `auto_batch_limit` 个新任务（默认 5，可在高级设置调整），避免一次性大量入队触发风控
- 自动下载失败会移出已见名单；解析/风控失败累计达到阈值后按 `auto_cooldown_minutes` 冷却，冷却结束后小批量重试；下载成功才保留已见状态
- 监控作者可单独开启「录播」标记；自动监控检查时若录播总开关开启会联动直播检测

## 直播录制
- 总开关 `live_record_enabled`（关闭时禁止任何录制入口，并停止当前录制）
- 手动：粘贴 `https://live.douyin.com/{房间号}` 开始/停止
- 自动：监控列表逐作者「录播」开关，系统每 90 秒独立检测开播；下播自动停
- 配置：`live_qn`（兼容配置项）、`live_segment_minutes`、`live_reconnect_delay`、`live_max_retry`
- POSIX 下 ffmpeg 通过 `ionice -c2 -n7 nice -n 10` 降低 CPU/IO 优先级；命令不存在或 Windows 时保持原样
- 取流保持 DYD 独立实现：Playwright 无头浏览器 worker 获取流 → ffmpeg 直录 `.flv`（不转码）
- 保存目录：`下载根目录/<抖音账号昵称>/录播/<主播昵称>/`

## 备份与恢复
本地/手动导出包含：
- 下载设置、登录凭据、抖音 Cookie
- 自动监控配置 `auto_config` / 监控作者 `auto_users`
- 网盘同步配置 `sync_config`
- 作者目录映射 `authors`
- 下载历史
- 百度网盘应用/授权凭据（仅手动导出；网盘自动备份不包含）

网盘备份：
- 路径：`<remote_dir>/<抖音账号昵称>/backup/dydl-backup-latest.json`
- 上传新 latest 前把旧 latest 归档为 `dydl-backup-YYYYMMDD-HHMMSS.json`
- 保留最近 5 份（latest + 4 个归档）
- 设置与下载记录备份可自动/手动触发
- 支持「从网盘恢复最新备份」：恢复前自动生成本地 SQLite 快照（保留最近 5 份）

本地「账号设置 → 备份与恢复」可导出/导入 JSON 备份；网盘备份也可下载后导入。

## 本地运行
```bash
cd /root/DYD
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
DY_AUTH=off DY_PORT=8010 .venv/bin/python server.py
```
打开 http://127.0.0.1:8010 。

Windows：双击项目根目录的 `start.bat`，会自动查找/安装 Python 3.10+、创建 `.venv`、安装依赖并启动，默认打开 http://localhost:8010；端口可用 `set DY_PORT=8080` 覆盖。直播录制需要系统 PATH 中有 `ffmpeg`，或设置 `DY_FFMPEG`。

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

## 说明
- 仅保存公开可访问作品，不绕过付费/私密/DRM；失效或受限链接会提示错误
- 媒体直链会过期，下载失败（403/410/非媒体内容）自动重新解析一次
- Cookie 失效时接口提示错误，请到账号设置更新
- 抖音 CDN 常规封面/多图优先直连，失败后回退 `/api/thumbnail` 代理；非头像请求不落服务端缓存
- 头像类（当前登录用户、资料卡、常用作者、监控列表）走 `/api/thumbnail?...&avatar=1&v=2`：服务端缓存到 `data/.cache/avatars/`，30MB LRU、7 天 TTL、Pillow 缩放转 WebP，浏览器缓存 1 天
- 明确不缓存：搜索候选头像、视频封面、动态多图、表情、直播封面、全屏预览原图、内联 SVG
- `/api/thumbnail` 代理并发 1，保留域名白名单、图片验证、大小上限、普通请求失败后浏览器指纹回退
