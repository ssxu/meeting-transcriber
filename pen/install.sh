#!/bin/sh
# 把录音笔（搜狗 E1）装成 meeting-transcriber 的 WiFi 上传端。
# 用法：./install.sh <录音笔地址> <服务地址> <设备密钥>
#   录音笔地址：adb devices 里看到的序列号（如 2A0B1C3D），或录音笔的 IP（自动 adb connect，端口默认 5555），
#              写 usb 表示自动选第一台已连接的设备
#   服务地址：  录音笔能访问到的服务根地址，不要带 /api/device，例如 http://192.168.1.10:8000
#   设备密钥：  在「管理 ▸ 🔌 设备接入」里新建，mtk_ 开头，只显示一次
set -e
cd "$(dirname "$0")"

PEN="$1"
SERVER_URL="$2"
API_KEY="$3"
if [ -z "$PEN" ] || [ -z "$SERVER_URL" ] || [ -z "$API_KEY" ]; then
  echo "用法: $0 <录音笔地址> <服务地址> <设备密钥>" >&2
  echo "例如: $0 192.168.1.5 http://192.168.1.10:8000 mtk_xxxxx" >&2
  echo "      $0 usb http://192.168.1.10:8000 mtk_xxxxx" >&2
  exit 1
fi
case "$SERVER_URL" in
  */api/device|*/api/device/) echo "服务地址不要带 /api/device，程序会自己拼路径" >&2; exit 1 ;;
esac

command -v adb >/dev/null || { echo "没找到 adb，先执行：brew install --cask android-platform-tools" >&2; exit 1; }
[ -f bin/e1wifi-arm64 ] || { echo "缺少 bin/e1wifi-arm64，按 README 里的命令重新编译" >&2; exit 1; }

connected() { adb devices | awk 'NR>1 && $2=="device" {print $1}' | grep -Fxq "$1"; }

SERIAL="$PEN"
case "$PEN" in
  usb|USB|auto)
    SERIAL=$(adb devices | awk 'NR>1 && $2=="device" {print $1; exit}')
    [ -n "$SERIAL" ] || { echo "没检测到设备：用数据线连上录音笔，并在笔上打开 adb（见 README）" >&2; exit 1; }
    ;;
  *)
    if ! connected "$SERIAL"; then
      case "$SERIAL" in
        *:*) ;;
        *) SERIAL="$SERIAL:5555" ;;
      esac
      adb connect "$SERIAL" >/dev/null 2>&1 || true
      i=0
      while ! connected "$SERIAL" && [ $i -lt 10 ]; do
        i=$((i+1)); sleep 1
      done
    fi
    connected "$SERIAL" || { echo "连不上 $SERIAL：确认笔上开了 adb、和这台电脑在同一网络，或用数据线连接" >&2; exit 1; }
    ;;
esac
echo "目标设备: $SERIAL"

# 录音笔的 /userdata 可写；别的安卓设备不是这样，先确认再推文件，免得装到错的机器上。
adb -s "$SERIAL" shell 'mkdir -p /userdata/e1wifi/state /userdata/e1sync /userdata/cfg/rockchip_test' ||
  { echo "$SERIAL 的 /userdata 不可写，多半不是录音笔，已中止（什么都没改）" >&2; exit 1; }

CFG=$(mktemp -t e1wifi-config)
trap 'rm -f "$CFG"' EXIT
cat > "$CFG" <<EOF
{
  "serverUrl": "$SERVER_URL",
  "apiKey": "$API_KEY",
  "minDurationSec": 0,
  "intervalSec": 60,
  "heartbeatSec": 120,
  "chunkBytes": 1048576
}
EOF
chmod 600 "$CFG"

adb -s "$SERIAL" shell 'kill $(cat /tmp/e1wifi.pid 2>/dev/null) 2>/dev/null; kill $(cat /tmp/e1sync.pid 2>/dev/null) 2>/dev/null; rm -f /tmp/e1sync.pid; true'
adb -s "$SERIAL" push bin/e1wifi-arm64 /userdata/e1wifi/e1wifi.new
adb -s "$SERIAL" push "$CFG" /userdata/e1wifi/config.json
adb -s "$SERIAL" push e1sync.sh /userdata/e1sync/e1sync.sh
adb -s "$SERIAL" push auto_reboot.sh /userdata/cfg/rockchip_test/auto_reboot.sh
adb -s "$SERIAL" shell 'mv /userdata/e1wifi/e1wifi.new /userdata/e1wifi/e1wifi && chmod 755 /userdata/e1wifi/e1wifi /userdata/e1sync/e1sync.sh && chmod 600 /userdata/e1wifi/config.json && sync && (setsid /userdata/e1wifi/e1wifi </dev/null >/dev/null 2>&1 &); sleep 2; pidof e1wifi'

echo
echo "装好了。录音笔连上 WiFi 后会自己上报电量、校时并上传新录音。"
echo "看运行日志：adb -s $SERIAL shell tail -20 /userdata/e1wifi/log"
