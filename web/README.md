# TideHaul Web UI

Windows、macOS 和 Linux 都可从源码运行。Web UI 复用视频和图文解析、格式选择、下载队列，以及网盘分享和 BT 引擎；无需打开桌面客户端。

便携包的运行方式见[项目首页](https://github.com/VailElla/TideHaul#下载与启动)。以下是源码启动方法。

## Windows 启动

准备 Python 3.13 与 [uv](https://docs.astral.sh/uv/getting-started/installation/)。将 `ffmpeg.exe`、`ffprobe.exe` 放在项目的 `ffmpeg\` 目录，或把两者所在的目录加入 `PATH`。解析 YouTube 推荐准备 Deno（加入 `PATH` 或放在项目的 `runtime\deno.exe`）。在项目根目录用 PowerShell 执行：

```powershell
uv venv --python 3.13
uv pip install -r web/requirements.txt
```

如需启用网盘分享和 BT，先安装 Go 1.27 或更新版本，再编译引擎；仅使用视频、图文时可跳过：

```powershell
Push-Location pan
try {
    go build -mod=readonly -tags nowebtorrent,purego_utp -trimpath -ldflags '-s -w' -o ../build/pan-engine.exe ./cmd/pan-engine
    if ($LASTEXITCODE -ne 0) { throw '网盘引擎编译失败' }
} finally {
    Pop-Location
}
```

运行 `.\web\start-windows.bat`，或双击 `web\start-windows.bat`。在同一台 Windows 电脑打开 [127.0.0.1:8787](http://127.0.0.1:8787/)。手动运行时可在终端按 `Ctrl+C` 退出。Web UI 状态默认放在 `%LOCALAPPDATA%\TideHaul`，文件下载到 `%USERPROFILE%\Downloads\TideHaul`。Web UI 不会从桌面版自动迁移登录、配置或历史。

## macOS 启动

准备 Python 3.13、uv、FFmpeg、FFprobe 和 Deno。网盘分享和 BT 功能需要用 Go 1.27 或更新版本编译引擎。

```sh
uv venv --python 3.13
uv pip install -r web/requirements.txt
(cd pan && go build -mod=readonly -tags nowebtorrent,purego_utp -trimpath -ldflags '-s -w' -o ../build/pan-engine ./cmd/pan-engine)
.venv/bin/python -m web.server
```

浏览器地址同为 [127.0.0.1:8787](http://127.0.0.1:8787/)。macOS 默认状态目录为 `~/Library/Application Support/TideHaul`，下载目录为 `~/Downloads/TideHaul`。

## Linux 启动

准备 Python 3.13、uv、FFmpeg 与 FFprobe。解析 YouTube 时推荐将 Deno 加入 `PATH`。在项目根目录启动，无需桌面环境，也无需 `sudo` 运行服务：

```sh
uv venv --python 3.13
uv pip install -r web/requirements.txt
.venv/bin/python -m web.server
```

如需网盘分享和 BT，安装 Go 1.27 或更新版本，在启动前运行：

```sh
(cd pan && go build -mod=readonly -tags nowebtorrent,purego_utp -trimpath -ldflags '-s -w' -o ../build/pan-engine ./cmd/pan-engine)
```

浏览器地址为 [127.0.0.1:8787](http://127.0.0.1:8787/)。状态默认存放于 `~/.local/state/tidehaul`；设置了绝对路径的 `XDG_STATE_HOME` 时使用 `$XDG_STATE_HOME/tidehaul`。下载目录默认为 `~/Downloads/TideHaul`。无桌面服务器可正常解析和下载，但不能从页面打开主机上的文件管理器。

**从另一台电脑访问无桌面 Linux 主机**：保留服务的回环监听，用已授权的 SSH 连接转发（下例中两端都用同一端口，因为服务校验 HTTP Host 和 Origin）：

```sh
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:8787:127.0.0.1:8787 user@linux-host
```

保持终端连接，在本机浏览器打开 [127.0.0.1:8787](http://127.0.0.1:8787/)。若本机端口占用，可在服务器使用 `--port` 改用空闲端口，再同时改动转发的两端端口。

各平台均可用 `--port`、`--data-dir`、`--download-dir` 和 `--pan-engine` 指定目录或端口，用 `--log-file` 将服务日志写入文件。参数可直接传给启动脚本。由父进程管理时，可传 `--exit-on-stdin-eof` 并将标准输入接到专用管道；关闭管道写端后等待服务正常退出，再清理状态目录。默认不监视标准输入。更新源码后，如需使用网盘或 BT，请按上面的命令重新编译对应版本的网盘引擎。

查看 [上游 25 项对照和验收边界](PARITY.md) 与 [账号、网盘、Telegram、Drive](ACCOUNTS.md)。烧录需 FFmpeg 包含 `ass` 过滤器和服务端可用的中文字库。

## 可选局域网共享

默认仅供本机使用。**共享模式没有账号或用户隔离**：所有获准访问者都能提交链接、操作同一队列、查看标题和历史、取回成品。只给可信设备使用，不能当作公开下载站。服务按主机的网络权限访问链接，请限制进程的网络出口（包括内网和元数据服务）、磁盘配额与文件权限。私用与共享实例应使用不同的低权限账户、空的状态目录、专用下载目录和不同端口；不要混入私人文件、登录信息或旧任务。两个目录不要嵌套，不能由其他人写入。

1. 在服务主机上明确指定浏览器使用的唯一源。下例是**示例域名和文档地址**，请替换为自己内网使用的值。便携包可将 `python -m web.server` 换成对应可执行文件。

   ```sh
   python -m web.server --port 18787 --public-origin https://media.example \
     --data-dir ./shared-state --download-dir ./shared-output
   ```

2. 服务仍然只监听 `127.0.0.1:18787`。在同一主机用反向代理绑定特定内网地址，在代理上限制来源、配置认证与受信任的 TLS 证书，禁止公网转发。以下为 Nginx `server` 示例；还需按主机配置证书、密码文件和防火墙。`--public-origin` 只接受 `http(s)://主机[:端口]`，不能包含路径或通配符；使用非默认端口时须保留端口。HTTP 明文会暴露分享、提取码与文件，不要在不可信网络或明文连接中发送凭据。

   ```nginx
   server {
       listen 192.0.2.10:443 ssl;
       server_name media.example;
       ssl_certificate     /etc/nginx/media.crt;
       ssl_certificate_key /etc/nginx/media.key;
       allow 192.0.2.0/24;
       deny all;
       auth_basic "TideHaul";
       auth_basic_user_file /etc/nginx/media.htpasswd;
       # 仅使用配对节点时添加。继承上面的来源限制与 TLS，绝不能扩大到 / 或 /api/。
       location = /node/v1 {
           auth_basic off;  # 节点没有浏览器凭据，此精确路径使用独立 AES-GCM 认证
           if ($request_method != POST) { return 405; }
           client_max_body_size 1m;
           proxy_pass http://127.0.0.1:18787/node/v1;
           proxy_set_header Host $http_host;
           proxy_set_header Authorization "";
           proxy_set_header Cookie "";
           proxy_set_header X-Node $http_x_node;
           proxy_set_header Content-Type $content_type;
       }
       location / {
           proxy_pass http://127.0.0.1:18787;
           proxy_set_header Host $http_host;
           proxy_set_header Authorization "";
           proxy_set_header Cookie "";
           proxy_buffering off;
           proxy_read_timeout 240s;
       }
   }
   ```

3. 在获准的手机或电脑打开 `https://media.example/`，检查“局域网共享”提示，粘贴获许可链接。浏览器不能读剪贴板时可长按输入框粘贴。文件先下载到服务器，在队列或历史点“保存到此设备”取回。验证未获准设备无法打开页面或下载。停用时先关闭代理入口，再停止共享实例；不带 `--public-origin` 重启即回到本机模式。

不要改写 `Host` 为固定值、伪造 `Origin`、开放跨域访问或把后端直接暴露给外部。即使健康检查也要保留外部 `Host`。服务不信任 `Forwarded` 或 `X-Forwarded-*`。共享模式的文件夹按钮改为浏览历史。与本机一样，访问者可以看到原链接、详情、文件路径和具体错误，访问设置、登录、更新和备份。可能包含授权信息，切勿共享给无权使用这些内容的人。

### 成品取回

本机和共享模式均可通过 `GET /api/overview` 中 `tasks` 或 `history` 条目的可选 `download` **相对 URL** 取回。直接同源 `GET`，按附件流式保存，不接受用户指定路径。多文件条目的 `outputs` 逐项提供名称、大小和保存链接，包括实际登记的图集、字幕、评论、弹幕及选中的种子文件。旧历史或未经确认的现有文件不会凭目录扫描自动获得链接。若身份或大小变化、文件被移走或记录失效，链接将消失或返回 404。文件标记是文件系统元数据，不是防篡改校验；使用支持稳定文件标识的本地磁盘。

网盘和 BT 的**移出队列**不会删除文件或已登记的下载历史。即使队列已空，用原状态目录和下载目录重启后，仍可在“下载历史”中逐个取回成品，无需重新登录或启动网盘引擎。**删除记录**或在下载历史中**清空记录**才会移除历史入口，不会删除主机文件。若已完成任务仍在队列中，仍能从队列取回；两处都移除后，原取回链接失效。

有“预览”按钮的成品可直接在浏览器查看。接口条目的 `preview` 为可预览的媒体类型；将对应 `download` 的 `/api/files/` 前缀改为 `/api/preview/` 即可同源读取，支持单个字节范围请求。文本界面仅显示前 256 KB，音视频能否播放取决于浏览器解码支持。不支持预览时仍可保存到设备。

## 同机程序调用

服务只监听 `127.0.0.1`，API 和 Web 页面共用端口。`GET /health` 检查 HTTP 服务，`GET /api/overview` 查询解析结果、下载任务和历史。发送 JSON 写请求时，请设置 `Origin` 为当前回环服务地址、`X-TideHaul: 1`、`Content-Type: application/json`。例如：

```powershell
$base = 'http://127.0.0.1:8787'
Invoke-RestMethod "$base/health"
$headers = @{ Origin = $base; 'X-TideHaul' = '1' }
$body = @{ text = 'https://www.example.com/video.mp4' } | ConvertTo-Json -Compress
# 把示例地址替换为实际获许可的媒体链接。
Invoke-RestMethod "$base/api/parse" -Method Post -Headers $headers -ContentType 'application/json' -Body $body
```

`/api/parse` 返回 `ids`。在 `overview.jobs` 中等待该任务进入 `ready` 状态，再向 `POST /api/download-video` 提交 `{"job":"<id>","video":0,"quality":0}`（两个索引从 0 开始，以返回的选项为准）。对提供弹幕的视频，可加 `"danmakuArea":25`，可选 10、25、50、75（默认）、100，表示 ASS 滚动弹幕占画面的百分比；0 关闭弹幕下载。底部弹幕仍从底部排起。接口返回 `task` ID；在 `overview.tasks` 查询任务状态和文件名。网盘或 BT 使用 `/api/download-share`，提交 `job` 和需要下载的 `entries` ID。

### Bot 示例：同机获取一条已授权任务的成品

**任务 ID 只在同一个受控的 TideHaul 服务进程内有效。** 不同进程可能重复使用同一个 ID，即使地址和端口不变。Bot 必须确认从提交任务到转交文件始终是同一实例；服务重启、切换实例或无法确认时，立即作废旧的任务与会话映射，拒绝转交，避免把其他人的文件发给原会话。

以下 Python 片段使用项目依赖 `requests`。由 Bot 保存自己提交的 `task` ID 与会话的对应关系；传入该 ID 以及 Bot 自己分配的全新目标路径。未就绪时稍后重查，失败或取消时停止，不能让聊天用户任意指定 ID、URL 或本地路径。

```python
import re
import requests


def retrieve(task_id, target):
    base = 'http://127.0.0.1:8787'
    with requests.Session() as client:
        client.trust_env = False
        result = client.get(base + '/api/overview', timeout=5, allow_redirects=False)
        if result.status_code != 200:
            raise RuntimeError('无法查询任务')
        task = next(t for t in result.json()['tasks'] if t['id'] == task_id)
        link = task.get('download', '')
        if not re.fullmatch(r'/api/files/(video|pan)/[A-Za-z0-9_-]+', link):
            return task['state'], False
        with client.get(base + link, stream=True, timeout=30, allow_redirects=False) as response:
            if response.status_code != 200:
                raise RuntimeError('成品不可用')
            with open(target, 'xb') as output:
                for chunk in response.iter_content(256 * 1024):
                    output.write(chunk)
    return task['state'], True
```

只在完整成功返回后转交文件；下载中断时由调用方清理本次临时文件。Bot 还须自行校验发送者、授权、来源、重定向、内容、大小和配额，不能把聊天消息直接转给下载器，也不要将整个队列、原链接或服务地址发到聊天中。

## 版本与更新

本机和局域网入口都在页面下方的「版本与更新」。共享的是**服务主机**的版本、设置和待生效内核，不是访问设备的版本。默认不自动联网检查；开启后，服务启动约 5 秒后检查应用、约 8 秒后检查内核；常驻期间分别约每 12 小时、20 小时检查一次，无须保持浏览器打开。跳过某个应用版本只影响自动提示，手动检查仍可查看。

- **应用**：只查 `VailElla/TideHaul` 的正式发布。按主机平台匹配便携包，其他架构可选源码。服务端先核对 GitHub 公布的大小和 SHA-256，再将附件发给当前浏览器；没有匹配校验值时请查看发布页，不运行外部安装程序。下载并不等于安装。待任务结束，备份状态目录，在主机停止服务，把发布包解压到新目录，按原参数和原状态目录启动并刷新核对版本。源码用户需重建环境和网盘引擎；托管服务请由管理员切换启动目录。保留旧目录及备份以便失败时恢复。
- **解析内核**：选稳定版或预览版后保存设置。「检查并更新内核」从 PyPI 下载 yt-dlp 和它指定的 yt-dlp-ejs，校验后仅暂存到此实例，源码版也不会修改 Python 环境。可取消待生效更新，或选择恢复内置版。按原方式重启服务后刷新核对；只刷新网页无效。启动时校验文件清单并试载，损坏或不兼容时放弃更新并提示。对可能因内核过期失败的任务，「更新内核后重试」会在状态目录暂存该链接，切换到目标版本后重新解析一次。

同源 JSON POST：`/api/updates` 支持 `action` 为 `status`、`check`、`skip`、`settings` 或 `automatic`；`/api/update-package` 只接受刚检查到的 `name` 并返回附件；`/api/core` 支持 `check`、`update`、`reset`。这些接口均不重启进程。

## 源编码与弹幕版输出

下载格式选择的是**源编码**。手动指定原流时仍会保留原片。选择「生成弹幕版」后，另存 MP4，默认跟随原帧率（可手动改为 60 或 120 帧）。外挂弹幕不转码。

- 默认使用「本机性能推荐」。这里的本机是**运行 TideHaul 的 Web 主机**，不是打开网页的浏览器。即使配对设备更快或主机忙碌，也不自动传出原片。只有逐项选择配对设备或「跨机自动」才允许外发。选择指定设备时，推荐仅针对该设备。
- 性能推荐同时选择输出编码和编码器。「低 CPU 硬编推荐」只选硬件。匹配已有实测的硬件，先验证对应路径：Intel N100 的 H.264 VAAPI、M4 Pro 的 H.264 libx264 superfast（原帧率整片实测更快，CPU 占用高，低 CPU 档为高速 HEVC VideoToolbox）、RTX 4070 Ti SUPER 的 AV1 NVENC P1。NVENC 沿用驱动自动拆分，不强制双路。试编结果在进程内复用，不逐任务测速。型号只在设备上识别，不根据节点昵称、平台或解码能力推定支持。其他设备按自身通过的 720p ASS 短试编比较硬件速度；没有可用硬编时仍可用通过验证的 H.264 软件编码。
- 可手选「输出 H.264 · 兼容优先」、AV1 或 HEVC/H.265。后两者请先确认播放设备支持。手选输出后，「最快交付」和「仅硬编」都只在所选格式内比较；也可以指定具体编码器，或点击推荐恢复。刷新设备不会覆盖手选。手选路径同样要求实际生成带 ASS 的 MP4 并由 FFprobe 回读成功；已有匹配的首选硬件时，其余路径只验证 3 帧，不用短到不可信的数字估时。
- 「全部下载」保留各条选择。按预设下载以及 `/api/download-video` 省略 `device` 时也使用 Web 主机。指定单台设备且同时省略 `burnCodec` 和 `encoder` 时，在入队前将推荐解析为具体格式与编码器；没有试编通过的路径则不入队。显式 `device: "auto"` 允许跨机，未指定输出格式时使用 H.264。恢复或重试沿用队列快照，不重新套用新推荐。

仅能解码或 FFmpeg 列出编码器不等于能实际生成弹幕版。若选项不可用，检查驱动与 FFmpeg、FFprobe、libass，重启对应节点后刷新设备。主机会核对回传视频的编码、尺寸、时长和帧率，校验失败不发布成品。

## 局域网弹幕处理设备

只有下载主机运行 Web。其他可信 Windows、macOS 或 Linux 设备不监听端口，只向同一 Web 地址发起请求。给主机配置可从局域网访问的受保护反向代理（推荐 HTTPS），不要把队列开放到公网。每个可以控制共享队列的用户也能配对设备、派发视频或解除配对。节点不能处理登录或下载，不需要网站 Cookie、网盘引擎、挂载目录或外部下载链接。

1. 主机与节点用同版本源码，按上面的 Python 3.13 环境安装 `web/requirements.txt`（含 `pycryptodomex`），执行命令前激活该环境。两端都要有同目录的 FFmpeg、FFprobe；加入 `PATH`，节点也可用 `--ffmpeg` 指定程序。每台实际烧录设备需 FFmpeg 6 或更新版本、`ass` 滤镜、中文字体及所选编码器，软件编码需 `libx264`。运行 `ffmpeg -hide_banner -filters` 确认有 `ass`；macOS 默认安装不一定包含。硬编还需相应驱动和权限（如 Linux VAAPI/QSV 需要可读写 `/dev/dri/renderD*`）。仅远程派发的主机仍要用 FFprobe 验收。
2. Web 页点「弹幕处理设备 → 生成配对码」。在处理设备源码根目录执行以下命令，替换 Web 地址和设备名。按提示粘贴配对码（3 分钟内一次有效，生成新码后旧码失效），不要放进启动参数或日志。

   ```sh
   python -m web.node --server https://media.example --name 工作站 --pair
   ```

3. 下次启动省略 `--pair`。凭据默认写入 `~/.tidehaul-node/pair.json`，也可用 `--state` 指定私有文件。一个状态文件只运行一个实例。`--pair-only` 只配对，`--once` 接一单后退出。默认在凭据所在目录下建立逐单临时目录；`--work-dir` 可改为已有私有目录，须容纳原片、ASS 与弹幕版。异常强制结束后检查并清理残留，不再使用时解除配对并删除节点凭据。
4. `--server` 必须与 `--public-origin` 一致，不加路径或账号。节点不发送 Basic Auth 或浏览器登录信息。使用上文反代的精确 `POST /node/v1` 路由，保留 Web 全站认证和内网限制；只由该路径使用独立 AES-GCM 配对认证。保留 Host（含非标准端口）、`X-Node`、`Content-Type` 和请求体，不注入 Origin，不记录请求体。双端校时（误差小于 5 分钟），证书须获节点 Python 信任。单包不超过 1 MiB，节点请求超时 10 秒，租约 20 秒。
5. 解析支持弹幕的视频，逐项选择「生成弹幕版」。默认本机，不会因配对而自动外发。选具体设备时不跨设备回退；选自动允许每次派发或重试在在线设备间重新选择。最快交付参考 720p ASS 试编、上一次实际表现与双向传输估算；「低 CPU」只用试编通过的硬件编码器，并不保证全流程零 CPU。估计不含排队；帧率、网络、字幕复杂度和驱动都影响实际用时。
6. 主机只发送当前原片（含内嵌轨道及元数据）、本次生成的 ASS 和处理参数。主机检查回传的视频编码、尺寸、时长、帧率和原有普通字幕轨，校验失败不发布、不删除原片。不同设备或编码器不能同时写同一输出。未选择覆盖时，已有同名 ASS 会保留并为本次弹幕另取名；已有同名弹幕版则报冲突，不当作本次成功。
7. 已进入烧录阶段的非直播任务取消或失败后，原片和 ASS 留在主机；当前传输作废，重试会核对原文件并从头烧录，不重复下载。已保存输入标记的任务在正常重启后恢复为暂停，不会自动运行；下载阶段取消不属于这一范围。移出队列会撤销临时原片链接、结束该重试入口，不删除文件或已登记历史。已解除配对的设备即使同名重新配对也有新 ID，普通重试仍锁旧 ID，不会自行换机。要重新派发，点「更换处理设备」后明确选择在线且支持原输出格式及编码器选择的新设备。

「全部暂停」会跳过直播录制；如需结束直播，请单独选择「结束并保存」。历史登记暂时失败时，队列显示具体错误，「重试登记」仅重新登记本轮成品，不重新下载。

**离线真烧录验收**：准备上述软件、字体、`libx264`，在源码根目录设置环境变量 `TIDEHAUL_REQUIRE_BURN=1`，运行 `python tools/test_danmaku_nodes.py -v` 和 `python tools/test_lan_features.py -v`。前者包含本机与回环节点转码、可见弹幕像素、普通字幕内容、取消重启、旧链接失效和缺轨拒收；缺少必要工具时不得把跳过算作通过。回环测试不替代跨设备、反向代理和真实硬件驱动验收。
