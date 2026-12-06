# 录音笔（搜狗 E1）WiFi 上传端安装说明

录音笔连上 WiFi 后会自动做五件事：跟服务器对时、上报电量/充电状态/剩余存储、把新录音分片断点续传到本服务、读回每条录音的处理状态（已上传 / 转录中 / 转录完成 / 总结中 / 总结完成 / 失败）、上报笔上现有的全部录音文件。设备上传的录音在总结完成后，标题会由模型重新概括，不再用录音时间。

后台「设备接入 ▸ 设备文件」里能看到笔上的每个文件、是否已完整上传到系统；已上传的文件可以点「删除」，指令在笔下次心跳时下发，笔删掉音频文件（wav 和关联的 mp3）释放空间并回报结果。笔自带的数据库始终只读，删除后笔自带 App 里会留下无法播放的条目，本服务上报清单时会自动跳过它们。

## 目录里有什么

| 文件 | 装到录音笔的哪里 | 作用 |
| --- | --- | --- |
| `bin/e1wifi-arm64` | `/userdata/e1wifi/e1wifi` | 上传程序（linux/arm64 静态编译，约 6 MB） |
| `e1sync.sh` | `/userdata/e1sync/e1sync.sh` | 开机时兜底校时；配置了 `serverUrl` 后不再跑 NTP，时钟交给 e1wifi |
| `auto_reboot.sh` | `/userdata/cfg/rockchip_test/auto_reboot.sh` | 开机钩子，启动校时、上传程序和联网探测修复 |
| `config.example.json` | `/userdata/e1wifi/config.json` | 配置模板（服务地址 + 密钥 + 可选调优） |
| `install.sh` | — | 在 Mac 上一键推送安装 |
| `fix_wifi.sh` | — | 修复厂商联网探测域名下线导致的“已连 WiFi 但无互联网”误判 |
| `e1wifi/` | — | 上传程序源码（`main.go` / `main_test.go` / `go.mod`） |

上传程序只写 `/userdata/e1wifi` 和 `/userdata/e1sync/state`；可选 WiFi 修复会写 `/userdata/netfix` 并 bind mount `/etc/hosts`，不改只读系统分区，录音笔自带的数据库始终只读。

本目录自包含（程序、脚本、源码、说明都在这里），不再依赖 `yinloo-main`。

## 一、准备

**服务端**

1. 数据库迁移要手动执行一次（应用启动不会自动跑迁移）：
   ```bash
   cd backend && alembic upgrade head
   # Docker 部署：docker compose exec backend alembic upgrade head
   ```
2. 在 Web 界面「管理 ▸ 🔌 设备接入 ▸ 新建密钥」，起个名字（比如「书房录音笔」），创建后弹窗里的 `mtk_` 开头明文**只显示一次**，复制好；关掉就看不到了，只能重置。
3. 确认录音笔能访问到服务：后端监听 `0.0.0.0:8000`（`docker-compose.yml` 已映射 8000），走 nginx 则是 80 端口。防火墙要放行。

**录音笔**

1. 打开 adb：通用设置 › 关于本机 › 连续点「MAC 地址」› 开发者模式 › 基本设置 › adb。
2. 用数据线连到 Mac。
3. 笔上连好 WiFi，和服务器在同一个网段。

**Mac**

```bash
brew install --cask android-platform-tools   # 提供 adb
adb devices                                  # 能看到设备才算连上
```

## 二、服务地址和密钥怎么填

`config.json` 里只有两个必填项：

```json
{
  "serverUrl": "http://192.168.1.10:8000",
  "apiKey": "mtk_刚才复制的明文"
}
```

- `serverUrl` 填**服务根地址，不要带 `/api/device`**，程序自己拼 `/api/device/heartbeat` 等路径。管理页面「接口地址」那一行显示的是 `http://<host>/api/device`，那是给别的设备调接口看的，填进笔里要去掉 `/api/device`。
- 直连后端：`http://<电脑局域网IP>:8000`；走 nginx：`http://<电脑局域网IP>`。
- 不能填 `localhost`、`127.0.0.1`、`host.docker.internal`——那是录音笔自己，不是服务器。
- `apiKey` 是设备密钥，和网页登录密码无关；一台笔一个密钥，丢了就重置。

可选调优（不填用默认值）：

| 字段 | 默认 | 含义 |
| --- | --- | --- |
| `minDurationSec` | 0 | 短于这个秒数的录音不上传 |
| `intervalSec` | 60 | 多久扫一次新录音 |
| `heartbeatSec` | 120 | 多久上报一次电量/对时 |
| `chunkBytes` | 1048576 | 分片大小（1 MB） |

注意：第一次心跳成功后，服务器会在响应里下发这四个值并覆盖 `config.json` 里的设置（后端在 `config.py` 的 `device_*` 配置里改）。所以想调最小时长或分片大小，改服务端，不用改笔上的文件。

## 三、安装

**一键**

```bash
cd pen
./install.sh <录音笔地址> <服务地址> <设备密钥>

# 录音笔走网络 adb：直接写 IP，脚本自己 adb connect（端口默认 5555）
./install.sh 192.168.1.5 http://192.168.1.10:8000 mtk_xxxxxxxx

# 用数据线连着：写 usb，自动选第一台已连接的设备
./install.sh usb http://192.168.1.10:8000 mtk_xxxxxxxx
```

录音笔地址也可以写 `adb devices` 里看到的序列号（如 `2A0B1C3D`）或带端口的 `192.168.1.5:5555`。脚本会检查 adb 和设备、生成 `config.json`、推送四个文件、设好权限并启动。推文件前会先确认 `/userdata` 可写，不是录音笔的设备会直接中止、什么都不改。

**手动**（等价的 adb 命令）

```bash
SERIAL=$(adb devices | awk 'NR>1 && $2=="device"{print $1;exit}')

# 1. 建目录，停掉旧进程
adb -s $SERIAL shell 'mkdir -p /userdata/e1wifi/state /userdata/e1sync /userdata/cfg/rockchip_test; kill $(cat /tmp/e1wifi.pid 2>/dev/null) 2>/dev/null; kill $(cat /tmp/e1sync.pid 2>/dev/null) 2>/dev/null; rm -f /tmp/e1sync.pid; true'

# 2. 写配置（本地先存成 config.json，权限 600）
adb -s $SERIAL push config.json /userdata/e1wifi/config.json

# 3. 推程序和脚本
adb -s $SERIAL push bin/e1wifi-arm64 /userdata/e1wifi/e1wifi.new
adb -s $SERIAL push e1sync.sh /userdata/e1sync/e1sync.sh
adb -s $SERIAL push auto_reboot.sh /userdata/cfg/rockchip_test/auto_reboot.sh

# 4. 生效并启动
adb -s $SERIAL shell 'mv /userdata/e1wifi/e1wifi.new /userdata/e1wifi/e1wifi && chmod 755 /userdata/e1wifi/e1wifi /userdata/e1sync/e1sync.sh && chmod 600 /userdata/e1wifi/config.json && sync && (setsid /userdata/e1wifi/e1wifi </dev/null >/dev/null 2>&1 &); sleep 2; pidof e1wifi'
```

`pidof e1wifi` 打印出进程号就说明起来了。重启录音笔后 `auto_reboot.sh` 会自动拉起，不用再连数据线。

## 四、验证

```bash
adb -s $SERIAL shell tail -30 /userdata/e1wifi/log
```

正常日志里有 `e1wifi 2.1.0 started, sn=... server=...`、`state: ready`、`uploaded <标题> (N秒)`，以及录音状态变化（如 `<标题>: summarized`）。后台下发删除指令后会有 `deleted <标题> (<路径>)`。

然后在「管理 ▸ 🔌 设备接入」页面：

- 「已接入设备」里出现这台笔，能看到电量、是否充电、剩余存储、WiFi、固件、时钟偏差、IP。
- 点某台设备的「录音状态」，能看到它上传过的每条录音现在处于哪个阶段。
- 点某台设备的「设备文件」，能看到笔上现有的全部录音文件、是否已上传到系统，并对已上传的文件下发删除指令。
- 录音列表里，设备上传的录音在总结完成后标题会变成模型概括的标题。

只想试一次、不想让它常驻：`adb -s $SERIAL shell 'E1WIFI_ONCE=1 /userdata/e1wifi/e1wifi'`，跑完一轮（心跳 + 扫描上传）就退出。

## 五、更新与卸载

```bash
# 换服务地址或密钥：改完 config.json 再推一次，然后重启进程
adb -s $SERIAL push config.json /userdata/e1wifi/config.json
adb -s $SERIAL shell 'kill $(cat /tmp/e1wifi.pid 2>/dev/null) 2>/dev/null; (setsid /userdata/e1wifi/e1wifi </dev/null >/dev/null 2>&1 &)'

# 卸载（已上传的录音不受影响）
adb -s $SERIAL shell 'kill $(cat /tmp/e1wifi.pid 2>/dev/null) 2>/dev/null; rm -rf /userdata/e1wifi; sync'
```

升级程序就是重跑一遍 `install.sh`，它会先停旧进程再推新的。

## 六、修复“已连 WiFi 但无互联网”

搜狗 E1 的 Qt 界面每秒请求 `http://test01.iot.sogou.com/tr/wifi/test.do`，只有 HTTP 200 才判定有网络。该厂商探测域名已下线（NXDOMAIN），因此会出现 WiFi 已连接但界面显示无互联网的误判。

在 Mac 上执行一次即可，脚本会推送本地 200 响应服务、覆盖 `/etc/hosts`，并把启动逻辑幂等写入开机钩子；重复执行不会重复追加：

```bash
cd pen
./fix_wifi.sh usb

# 连接了多台设备时，显式指定 adb devices 里的序列号或网络 adb 地址
./fix_wifi.sh cf00c73811df7f3e
./fix_wifi.sh 192.168.1.5:5555
```

脚本只支持带 `/etc/init.d/S98_lunch_init` 和可写 `/userdata` 的搜狗 E1 类 Buildroot 设备，推文件前会做校验。`install.sh` 附带的 `auto_reboot.sh` 模板也已包含修复启动块，以后重装上传程序不会覆盖掉持久化配置。

验证：

```bash
adb -s <序列号> shell 'wget -q -O - http://test01.iot.sogou.com/tr/wifi/test.do'
adb -s <序列号> shell grep -E 'portal auth|Internet (un)?available' /userdata/log/e1.log | tail -20
```

正常应输出 `ok`，日志出现 `http rsp code: 200` 和 `Internet available`。

注意：设备内核没有 iptables 模块，本地服务会监听 `0.0.0.0:80`，局域网可访问，但只返回固定字符串 `ok`。撤销时执行 `adb shell 'umount /etc/hosts; killall inetd'`，再删除 `/userdata/netfix` 和开机钩子中的 `meeting-transcriber: local portal fix` 块。

## 七、重新编译与测试

改了 `e1wifi/main.go` 之后：

```bash
cd pen/e1wifi
go vet ./... && go test ./...                       # 本机跑测试
GOOS=linux GOARCH=arm64 CGO_ENABLED=0 go build -trimpath -buildvcs=false -ldflags "-s -w" -o ../bin/e1wifi-arm64 .
```

需要 Go 1.22+。`bin/e1wifi-arm64` 是构建产物，可以随时删掉重新生成。

## 八、常见问题

| 现象 | 原因 / 处理 |
| --- | --- |
| 日志 `no usable config.json (need serverUrl and apiKey)` | `config.json` 没推上去，或 `serverUrl`/`apiKey` 为空 |
| 日志 `HTTP 401: 设备密钥无效或已停用` | 密钥填错、被停用，或服务端重建过数据库；在「设备接入」里重置密钥再填 |
| 日志 `heartbeat: ... connection refused` / 超时 | 录音笔访问不到服务：地址写成了 localhost、IP 变了、防火墙拦了、笔和服务器不在同一网段 |
| 笔上时间不对 | 心跳会跟服务器对时，偏差超过 30 秒才改时钟；`e1sync.sh` 在配置了 `serverUrl` 后不跑 NTP，避免两边打架 |
| 新录音没上传 | 正在录音（笔会等录音保存完）、录音短于 `minDurationSec`、电量低于 15% 且没在充电、或已经传过（记录在 `/userdata/e1wifi/state/uploaded`） |
| 上传到一半断了 | 下次扫描自动续传：先问服务器已收到多少字节，再从那个偏移接着传；重试最多 5 次，卡住超过 90 秒会放弃这一条，下次再试 |
| 录音状态一直是「已上传」 | 说明转录/总结没跑起来，看服务端日志和转录队列，不是笔的问题 |
| 点删除后一直没反应 | 指令要等笔下次心跳（默认 120 秒）才下发；笔离线时指令一直挂着，等它上线 |
| 删不掉，状态显示「失败」 | 笔上文件删失败（权限或占用），日志里有 `delete <标题>: ...`；失败后指令会撤销，修好后重新点删除 |
| 笔自带 App 里还有那条录音 | 只删了音频文件，笔的数据库不改动，所以条目还在但点开无法播放 |
| 显示“已连 WiFi 但无互联网” | 厂商探测域名 `test01.iot.sogou.com` 已下线；执行 `./fix_wifi.sh usb` 修复，见第六节 |
