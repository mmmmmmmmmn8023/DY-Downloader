# Douyin-Downloader

独立抖音下载器，平台接口、签名、解析、直播取流保持抖音独立实现。

抖音视频 / 图文下载工具。粘贴分享链接即可解析下载，支持作者主页批量下载、
我的点赞/收藏、下载历史与自定义命名、自动监控、直播录制，下载完成后自动同步到百度网盘。

代码**跨平台**：同一份代码既能在 Linux 服务器部署，也能在 Windows 本地单机运行，区别只在打包。

响应式断点与新增 CSS 写法约定见 [RESPONSIVE.md](https://github.com/mmmmmmmmmn8023/DY-Downloader/blob/main/RESPONSIVE.md)（开发文档，不随发行包分发）。

## 两个分发版本

| 版本 | 说明 | 打包内容 |
|---|---|---|
| **服务器版** | Linux 部署，监听 `127.0.0.1:8010` + Nginx 反代 | 纯净代码（无 `start.bat` / `ffmpeg`）|
| **本地版** | Windows 单机，双击 `start.bat` 一键启动 | 代码 + `start.bat` + `ffmpeg/ffmpeg.exe` |

GitHub Releases 每个版本号附带两个压缩包：`douyin-downloader-server-*.zip`（服务器版）、
`douyin-downloader-local-*.zip`（本地版）。

> 普通下载/自动监控/网盘同步**不需要** ffmpeg 和 Playwright。直播录制需要 ffmpeg 与 Playwright 取流：
> 本地版已内置 `ffmpeg.exe`，Playwright Chromium 由 `start.bat` 首次启动时自动安装；
> 服务器版需要系统安装 ffmpeg，并执行一次 `python -m playwright install chromium`。

## 部署

### 服务器版（Linux）

```bash
mkdir -p /www/wwwroot/dy-downloader/{data,logs,downloads}
cd /www/wwwroot/dy-downloader

python3 -m venv /www/server/pyporject_evn/dy-downloader
/www/server/pyporject_evn/dy-downloader/bin/pip install -r requirements.txt

DY_HOST=127.0.0.1 \
DY_PORT=8010 \
DY_AUTH=on \
DY_DATA_DIR=/www/wwwroot/dy-downloader/data \
DY_DOWNLOAD_DIR=/www/wwwroot/dy-downloader/downloads \
DY_LOG_DIR=/www/wwwroot/dy-downloader/logs \
/www/server/pyporject_evn/dy-downloader/bin/python -u server.py
```

普通下载/自动监控/网盘同步不需要 ffmpeg；直播录制需要系统 **ffmpeg**（`apt install ffmpeg`），
并执行一次 Playwright 浏览器安装：

```bash
/www/server/pyporject_evn/dy-downloader/bin/python -m playwright install chromium
```

> **注意：本程序不是 WSGI 应用**，`server.py` 用 `ThreadingHTTPServer` 自己监听端口，
> 不要用 gunicorn/uwsgi 的 `server:app` 拉起。面板项目请用 `command` 类型。

#### Nginx 反代

```nginx
location / {
    proxy_pass http://127.0.0.1:8010;
    proxy_set_header Host              $host;
    proxy_set_header X-Real-IP         $remote_addr;
    proxy_set_header X-Forwarded-For   $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_read_timeout 300s;
    proxy_buffering    off;
}
```

**必须下发 `X-Real-IP`**：登录失败按来源 IP 节流，否则所有访客共用 `127.0.0.1`，
一人连错密码会把管理员一起锁在门外。

**`DY_AUTH=on` 不能省**：反代场景下应用看到的请求都来自本机，不显式开启登录门形同虚设。

#### 环境变量

| 变量 | 作用 |
| --- | --- |
| `DY_HOST` | 监听地址，反代填 `127.0.0.1` |
| `DY_PORT` | 端口，默认 `8010` |
| `DY_AUTH` | `on`/`off`/`auto`，反代**必须 `on`** |
| `DY_USER` / `DY_PASSWORD` | 首次启动写入默认登录凭据 |
| `DY_DATA_DIR` | 数据库与缓存目录 |
| `DY_DOWNLOAD_DIR` | 下载落盘目录 |
| `DY_LOG_DIR` | 日志目录 |
| `DY_FFMPEG` | 指定 ffmpeg 路径；未指定时依次查找项目 `ffmpeg/ffmpeg.exe`、`ffmpeg/ffmpeg`、系统 PATH |
| `DY_BROWSER_PYTHON` / `DY_BROWSER_PATH` | 直播取流子进程使用的 Python 与 Playwright 浏览器目录 |
| `DY_BAIDU_KEY` / `DY_BAIDU_SECRET` | 百度网盘应用凭据（也可放 `<数据目录>/.baidu_app.json`） |
| `DY_ALLOW_ANY_DOWNLOAD_DIR` | `1` 时允许下载目录指向项目外 |

#### 升级与备份

**升级**：备份 `data/`、`logs/`、`downloads/` → 停止服务 → 覆盖代码 → 启动（数据库 schema 自动迁移）。
**备份**：拷 `data/` 整个目录；改动前建议额外备份到 `/www/backup/`。

### 本地版（Windows）

解压 `douyin-downloader-local-*.zip`，双击 `start.bat`。脚本自动查找/安装 Python 3.10+、
创建 `.venv`、安装依赖（含 Playwright）、首次安装 Playwright Chromium 并启动，
默认监听 `127.0.0.1:8010`，无需反代与鉴权。端口可用 `set DY_PORT=8080` 覆盖。

本地版压缩包内置 `ffmpeg/ffmpeg.exe`；直播录制会自动使用它，无需系统 PATH 中另装 ffmpeg。
如果 Playwright Chromium 安装失败（网络原因），普通功能仍可用，直播录制会提示取流失败。

## 配置

配置只存数据库（`data/dydl.db`），首次启动自动建表；页面「设置」里改。

### 默认账号密码

首次启动（全新库）时，登录账号与密码都是 **`admin`**：

```text
账号：admin
密码：admin
```

登录后请立刻在「设置 → 修改密码」里改掉 —— 尤其公网部署时，默认口令形同虚设。
程序启动时若检测到鉴权已开启但未设置 `DY_PASSWORD`，会打印安全提醒。

> 密码以 **PBKDF2-SHA256** 存储，库里只有哈希、无法反查；忘记只能重置：

```bash
python3 - <<'PY'
from dy.core import auth, db
db.set_config_values({
    'login_user': 'admin',
    'login_password': auth.hash_password('新口令'),
})
auth.rotate_token_secret()
PY
```

改完重启进程生效；旧登录令牌失效。

### 关键配置项

| 配置项 | 说明 |
| --- | --- |
| `douyin_cookie` | 抖音登录 Cookie，**切勿提交到公开仓库** |
| `download_dir` | 下载根目录，留空用内置 `downloads/`（受边界校验）|
| `download_target` | 手动下载去向：`server`（默认，下载到服务器）/ `local`（下载到当前浏览器设备）|
| `folder_template` / `file_template` | 文件夹/文件名命名模板 |
| `proxy` | 抖音接口与下载的 HTTP 代理 |
| `speed_limit` | 单文件限速（KB/s，0=不限）|
| `max_duration` | 单作品最大时长（分钟，0=不限）|
| `max_concurrent` | 同时下载任务数（默认 2，1~8）|
| `download_threads` | 单文件分段线程数（默认 2，1~8）|
| `auto_enabled` | 是否启用自动监控定时调度；关闭时仍可手动检查 |
| `auto_interval` | 定时检查间隔（分钟，默认 30，最短 5；生产可按需设为 5）|
| `auto_cutoff_date` | 只下载此日期及之后发布的内容（YYYY-MM-DD，含当天）|
| `auto_cooldown_minutes` | 监控用户连续失败后的冷却时长（分钟，默认 30，0=不冷却）|
| `auto_batch_limit` | 每轮最多提交的新任务数（默认 5，1~50）|
| `wecom_webhook` | 企业微信群机器人 webhook，自动检查完成通知（留空关闭）|
| `live_record_enabled` | 录播总开关（关闭时禁止任何录制入口）|
| `live_qn` | 直播录制画质档位（兼容配置项，默认 `10000` 原画）|
| `live_segment_minutes` | 录播分段时长（分钟，0=整场一个文件，默认 30）|
| `live_reconnect_delay` | 断流重连间隔（秒，默认 30）|
| `live_max_retry` | 断流最大重试次数（默认 10）|

自动监控用户列表、已见作品（`monitor_seen`）、永久失败阻塞（`monitor_blocked`）、下载历史（`downloads`）、
待恢复任务（`download_queue`）和同步状态（`sync_files`）都在 `data/dydl.db` 中。

### 命名模板

DYD 默认：

```text
folder_template = {author_dir}/{type}/{date}-{title}
file_template   = {title}-{author}-{id}
```

生产常用 `{title}-{author}-{id}-{date}`；主文件名超过 80 字符时只压缩标题，作者、作品 ID、日期保持完整。
变量值里的非法字符和 emoji 会被清洗。

变量：`{author_dir}`、`{author}`、`{title}`、`{date}`、`{type}`、`{uid}`、`{id}`。

作者目录由 `authors.author_dir` 锁定：新作者按**首次昵称**生成 `首次昵称-UID/`；历史存量目录曾执行一次
当前昵称快照更新，之后不自动跟随；`current_nickname` 只更新资料，不改 `author_dir`。

收藏/点赞来源会去掉模板中的作者层，固定落入：

```text
收藏夹/我的收藏/<视频|图文>/<date>-<title>/
收藏夹/我的喜欢/<视频|图文>/<date>-<title>/
```

### 登录与 Cookie

DYD 使用抖音 Cookie（无扫码登录）：浏览器登录抖音后从开发者工具复制完整 Cookie，粘贴到
「账号设置 → Cookie」保存。顶部状态灯区分未设置/有效/过期/验证受限；页面可见时每 5 分钟静默复检一次，
保存 Cookie 后会立即验证。校验请求会使用配置里的 HTTP 代理。

- 只有完全未设置 Cookie 时才触发整页 Cookie 门禁；已保存但过期的 Cookie 只变橙灯并提示重新设置，不会直接锁死页面。
- HTTP 403/429/444 或其他非 8 的 `status_code` 归为风控/限流，网络异常归为临时错误：只提示“验证受限/失败”，不删除 Cookie、不误判过期；自动监控跳过本轮，下轮继续。
- Cookie 缺少 UIFID 时无法生成受保护接口的 WebSign，校验会按需要重新获取 Cookie 处理。
- Cookie 只保存在数据库配置中，接口不会明文返回；手动导出和网盘备份包含 Cookie，请妥善保管。

## 解析与下载流程

- **作品解析**：优先请求签名详情接口 `/aweme/v1/web/aweme/detail/`；无 Cookie、签名失败、接口空数据、
  作品不可见或媒体缺失时自动回退分享页 `_ROUTER_DATA` 解析。
- **签名**：A-Bogus 覆盖所有请求；只有受保护路径附加 WebSign/UIFID，优先使用 Cookie 中的真实 msToken，缺失时才生成临时 msToken。
- **解析缓存**：成功解析的 item 在内存中缓存 5 分钟（最多 256 条）；`/api/resolve`、作者作品列表、
  我的列表都会写入缓存。手动下载携带 `aweme_id` 时优先命中缓存，避免重复请求详情接口。
- **下载全部**：作者主页点击「下载全部」先选范围（全部作品 / 仅视频 / 仅图文，默认跟随当前筛选），
  前端从第 1 页开始汇总该作者未下载作品，单次最多提交 100 条、最多扫描 30 页；按 10 条一批并发提交，
  已下载/正在下载自动跳过；达到上限或未翻完时可再次点击继续。普通链接解析模式只处理当前列表。
- **直链过期**：下载遇到 403/410/非媒体内容会绕过缓存重新解析一次。
- **下载与保存**：支持视频/图文、并发上限、Range 分段、取消、重试、`.part` 临时文件、
  单流 `Content-Length` 完整性校验；完成后移入最终目录，失败/取消清理临时文件。
- **队列与恢复**：未结束任务持久化到 `download_queue`，服务重启后恢复；已下载作品跳过恢复。
- **下载去向（`download_target`）**：`server`（默认）落盘服务器并写历史/参与网盘同步；`local` 仅对手动下载生效，任务写入 `data/.local_stage/<task_id>/`（独立并发槽，不占普通下载队列），浏览器完整下载后自动删除暂存（中断/超时自动清理）；本地任务不写服务器历史、不去重、不参与重启队列恢复、不上传网盘。多文件（如视频+文案/封面）自动打 zip，回传支持 Range 与短期票据鉴权。本地模式下服务器已下载的作品仍可勾选或点「下载到本机」，顶栏显示「下载到本机」模式胶囊，登录后自动同步下载去向设置。自动监控与直播录制始终下载到服务器。
- **静态资源缓存**：带 `?v=` 的 JS/CSS 响应返回 `immutable` 长缓存（`index.html` 与不带 `?v=` 的资源保持 `no-cache`）；修改任何 `static/*.js` 或 `app.css` 时须同步 bump `index.html` 中全部 `?v=`。
- **重试保护**：已下载或正在下载中的作品不会通过 `/api/retry` 重复提交。
- **任务清理**：已完成任务超过阈值时自动淘汰旧记录并释放任务持有的元数据。

## 自动监控

- 监控列表、检查间隔、起始日期、风控冷却、企业微信 Webhook、日志；弹窗内启停/录播/列表增删与参数均为本地草稿，点「保存设置」在同一事务内原子写入（保留冷却/初始化等运行态字段），有未保存草稿时点「立即检查」先自动保存再检查（保存失败不检查）；弹窗外作者卡「+ 监控」仍立即生效
- 首次检查：未设置起始日期时处理当前未下载作品；设置起始日期后按日期边界扫描/补下载
- 带起始日期时日常最多快速扫最新 2 批；每 24 小时完整补扫一次（最多 50 批）；
  起始日期变化或手动「立即检查」强制完整补扫
- 每轮最多提交 `auto_batch_limit` 个新任务（默认 5，可在高级设置调整），避免一次性大量入队触发风控
- 多监控用户按轮次轮换起始顺序，避免全局额度被前面的用户长期占用
- 每轮检查前校验抖音 Cookie；Cookie 过期时自动暂停定时检查并显示「已暂停」，保存新 Cookie 后会解除暂停并重新校验，新 Cookie 有效则继续，无效会再次暂停；不修改用户的自动监控开关
- 无起始日期时首次检查会完整扫描作品直到翻到底（受单轮提交上限会下一轮继续），之后每 24 小时做一次全量扫描；有起始日期时最多快速看最新 2 批
- 下载失败移出已见名单；解析/风控失败累计达到阈值后按 `auto_cooldown_minutes` 冷却；
  冷却状态持久化，重启后继续冷却
- 单个监控用户检查成功后清除其失败计数，避免非连续失败累计触发冷却
- 作品不存在/已删除、分享页不支持、无可用媒体等永久失败写入阻塞记录并跳过自动重试；
  可在界面点击失败标记清除
- 下载成功才保留已见状态；取消自动任务保持已见且不计入失败冷却

## 直播录制

- 总开关 `live_record_enabled`（关闭时禁止任何录制入口，并停止当前录制）
- 手动：粘贴 `https://live.douyin.com/{房间号}` 开始/停止
- 自动：监控列表逐作者「录播」开关，系统每 90 秒独立检测开播；下播自动停；自动会话按 `live_segment_minutes` 分段落盘，段结束后自动续录
- 手动：粘贴直播间链接开始/停止，不自动分段，录到手动停止或断流
- 监控列表会显示「录制中」；直播录制面板状态显示总开关、录制中数量、会话数和总大小
- 取流使用 `dy/live/worker.py`（Playwright 无头浏览器）获取流地址，再由 ffmpeg 直录 `.flv`（不转码）
- POSIX 下 ffmpeg 通过 `ionice -c2 -n7 nice -n 10` 降低 CPU/IO 优先级
- 本地版自带 `ffmpeg/ffmpeg.exe`；服务器版使用系统 ffmpeg；也可用 `DY_FFMPEG` 指定路径
- `live_qn` 画质档位目前为兼容项，实际取流清晰度以直播解析返回的首个可用流为准；备份仍支持已列出的全部档位
- Playwright Chromium 由本地版 `start.bat` 首次自动安装；服务器版需手动执行 `python -m playwright install chromium`
- 保存目录：`下载根目录/<抖音账号昵称>/录播/<主播昵称>/`

## 网盘同步

下载完成后自动同步到百度网盘，用项目自带的 `blblbdy` 上传，失败不影响主服务。

首次使用：设置 → 网盘同步 → 打开授权页 → 登录百度账号 → 复制授权码粘贴提交。
授权 token 落在数据目录 `data/.blblbdy_token.json`，应用凭据放在 `data/.baidu_app.json`；
之后自动免授权。

同步设置（页面里可改）：`enabled`（默认关）、`remote_dir`（相对路径）、`app_dir_name`（百度应用目录名，
默认 `blblbdy`）、`interval_seconds`（扫描间隔）、`delete_local` + `local_retention_hours` /
`record_retention_hours`（上传后按小时保留并删本地）、`upload_speed_limit`（限速）、
`upload_window`（仅指定时段上传，如 `23:00-06:00`）。

远端默认路径为 `/apps/blblbdy/<remote_dir>`。同步弹窗还支持自动/手动把设置、作者目录映射与下载记录备份为
`<远端目录>/backup/dydl-backup-latest.json`，并自动把旧 latest 归档为时间戳文件，网盘保留最近 5 份备份；
支持「从网盘恢复最新备份」和「账号设置 → 备份与恢复」手动导入；两者都会在恢复前创建本地数据库快照，
快照失败会中止恢复；恢复中途任一步失败会自动用快照回滚数据库与网盘凭据，并重载自动监控/同步运行状态。
网盘自动备份不含百度网盘凭据。
- 远端路径会自动做 NFKC 归一化、清理每段首尾空格和平台非法字符（如数学花体字符会转为普通字母），本地文件名不变。
- 同名文件策略：`overwrite`（默认，覆盖云端）或 `skip`（保留云端旧版本；跳过记录不参与本地删除清理）。
- 授权失效（token 过期/被拒等）会立即中止整轮同步并在状态里提示，不会把同一错误逐文件记为失败。
- 自动备份与手动备份单份上限 20MB（与恢复下载上限一致）；超过时会失败且不覆盖云端 latest，可关闭「包含下载记录」后重试。

## 功能

- 粘贴分享短链 / 视频链接 / 图文 note 链接 / 分享文案，支持一次多个
- 搜索框输入单个视频链接或 15–25 位视频 ID 时按单视频解析，只展示一个视频；也支持作者主页链接
- 视频 MP4 下载；图文多图、文案、封面落盘
- **共创视频**：解析 `cooperation_info`，保存共创作者；作品按主作者 `author` 落盘；
  历史/动态/收藏卡片显示「共创」标签
- 作者主页：主页链接 / 分享链接 / 纯 sec_uid → 资料卡 + 作品列表 + 翻页 + 批量下载 / 下载全部（跨页，每次最多 100 条）；视频卡固定 3:4 封面，点击封面打开封面原图，左下角播放按钮打开纯视频播放预览（只显示视频与原生控制条，无标题栏和关闭按钮，点视频外黑色背景或按 Esc 关闭）；图文卡使用首图 3:4 封面 + 多图角标，点击打开全屏图集
- 我的抖音（点赞 / 收藏）纯 HTTP 签名抓取，分页、直达、下载；收藏下支持收藏夹子目录（全部收藏 / 自定义收藏夹）；已下载作品显示「已下载」，提交下载不关闭当前视图；支持在点赞/收藏列表点「移除」取消点赞/取消收藏（只操作抖音账号，不动本地记录/文件）
- 自定义命名模板与稳定作者目录
- 自动化定时监控 + Webhook 通知
- 下载历史（分页、搜索、按作者过滤、移除/清空；日期显示月-日不含年份）
- 直播录制（自动分段落盘 / 手动录到停止）
- 设置弹窗表单统一「点保存才生效」，登出前弹窗二次确认
- 任务队列持久化（重启自动恢复）
- 百度网盘同步、设置/记录备份、云端恢复
- 单用户登录鉴权（PBKDF2 + HMAC 令牌）、改密、本地备份导出/导入
- 移动端优先单页界面

## HTTP API

完整路由定义见 `server.py` 末尾的 `_ROUTES_GET` / `_ROUTES_POST`，此处仅列要点：

- **鉴权**：除 `/api/health`、`/api/me`、`/api/login` 外都需令牌（`X-Access-Token` 头，或 `dydl_token` Cookie）；
- **Cookie 门**：除登录/账号/备份导入等少数接口外，未配置抖音 Cookie 时返回 403 `need_cookie`；
- **GET**：`/api/status` `/api/history` `/api/auto/status` `/api/sync/status` `/api/live/status` `/api/config` `/api/thumbnail` 等
- **POST**：`/api/resolve` `/api/video/resolve` `/api/download` `/api/retry` `/api/cancel` `/api/auto/users` `/api/auto/check` 等
- **我的列表移除**：`POST /api/self/likes/remove`、`POST /api/self/favorites/remove`（`{aweme_id, aweme_type}`），调用抖音取消点赞/取消收藏接口
- **写接口**校验同源（Origin/Referer），防跨站请求；请求体上限 4MB。

## 常见问题

| 错误/现象 | 含义与处理 |
| --- | --- |
| `分享页未找到作品数据（可能被风控或页面结构变化）` | 详情接口与分享页回退都失败；等待冷却或检查 Cookie/网络 |
| `HTTP 412` / `HTTP 429` / `抖音请求冷却中` | 风控/限流拦截；进入冷却，避免继续批量请求 |
| `作品不存在或已被删除` / 分享页暂不支持 | 永久失败，自动监控会阻塞该作品；可手动下载或清除失败记录 |
| `该作品已下载过，无需重试` | 重试保护命中；需要重新下载请走手动下载入口 |
| `媒体地址失效（HTTP 403/404/410）` | 媒体直链过期；下载器会自动重新解析一次 |
| `ffmpeg` 相关错误 | 直播录制需要 ffmpeg；本地版用内置 `ffmpeg/ffmpeg.exe`，服务器版 `apt install ffmpeg` 或设置 `DY_FFMPEG` |
| 直播取流失败 / `playwright install` | 本地版重新运行 `start.bat` 安装 Chromium；服务器版执行 `python -m playwright install chromium` |
| 默认密码失效 | 修改 `DY_PASSWORD` 后首次初始化，或按上文重置密码 |

**备份数据**：保留 `downloads/`、`data/`、`logs/`（配置与历史在 `data/`）。

## 安全须知

- **切勿提交 `data/`**（含抖音 Cookie、口令哈希、下载记录），`.gitignore` 白名单已屏蔽
- 服务器不向前端返回明文 Cookie 或令牌
- 公网部署必须 `DY_AUTH=on`，并设置强 `DY_PASSWORD`
- 手动导出的备份包含 Cookie、登录密码哈希和百度凭据，请妥善保管，不要上传到公开位置
- 下载目录有边界校验；下载/保存路径使用安全拼接，防止路径穿越
- 配置写入有白名单；写接口校验同源（Origin/Referer），防跨站请求
- 通知 Webhook 在日志中脱敏，不输出 key 明文
- 不要绕过付费、私密、DRM 或账号权限限制；仅保存公开可访问内容

## 项目结构

```text
server.py              入口：HTTP 服务、配置、下载调度、鉴权、备份与静态资源
start.bat              Windows 本地一键启动脚本
ffmpeg/ffmpeg.exe      本地版内置 ffmpeg（服务器版打包时排除）
dy/
├── core/              基础层：数据库、鉴权、工具、账号/作者目录、解析缓存
│   ├── db.py          SQLite 存储层（历史 / 配置 / 任务 / 同步状态）
│   ├── auth.py        PBKDF2 口令与 HMAC 令牌
│   ├── account.py     当前抖音账号昵称目录
│   ├── author_dir.py  作者目录（按 UID 锁定首次昵称）
│   ├── item_cache.py  解析结果短期缓存（5 分钟 / LRU 256）
│   └── util.py        通用工具
├── douyin/            抖音平台层
│   ├── client.py      详情接口 / 分享页解析客户端
│   ├── parser.py      分享页 `_ROUTER_DATA` 解析
│   ├── webclient.py   作者资料 / 作品列表 / 点赞收藏 / Cookie 检测
│   ├── links.py       抖音链接提取与短链校验
│   ├── user.py        用户主页链接解析
│   ├── cooperation.py 共创信息解析
│   └── sign/          A-Bogus / WebSign 纯 Python 签名实现
├── download/
│   └── downloader.py  下载任务管理、媒体下载、队列恢复、重试保护
├── auto/
│   └── monitor.py     自动监控调度、冷却/阻塞/轮换
├── live/
│   ├── manager.py     直播录制管理器
│   └── worker.py      Playwright 取流 worker
└── sync/
    ├── cloud.py       下载目录 → 百度网盘同步调度
    └── blblbdy.py     百度网盘客户端
static/                前端静态资源（index.html / app.css / app*.js）
data/                  运行数据（配置、历史、数据库；不入库）
downloads/ logs/       下载与日志目录（不入库）
```

## 许可证

[Apache License 2.0](LICENSE)
