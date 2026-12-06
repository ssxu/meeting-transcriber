#!/bin/sh
# 修复搜狗 E1 类录音笔的“已连 WiFi 但无互联网”误判。
# 用法：./fix_wifi.sh [usb|设备序列号|设备IP]
set -eu
cd "$(dirname "$0")"

PEN="${1:-usb}"
case "$PEN" in
  -h|--help)
    echo "用法: $0 [usb|设备序列号|设备IP]"
    echo "不传参数时自动选择唯一一台 USB 设备；有多台 USB 设备时请显式传序列号。"
    exit 0
    ;;
esac

command -v adb >/dev/null || {
  echo "没找到 adb，先执行：brew install --cask android-platform-tools" >&2
  exit 1
}

connected() {
  adb devices | awk -v serial="$1" 'NR > 1 && $1 == serial && $2 == "device" { found=1 } END { exit !found }'
}

case "$PEN" in
  usb|USB|auto)
    SERIAL=$(adb devices -l | awk '$2 == "device" && $0 ~ /usb:/ { print $1; exit }')
    if [ -z "$SERIAL" ]; then
      echo "没检测到 USB 设备：连接录音笔并在笔上打开 adb" >&2
      exit 1
    fi
    USB_COUNT=$(adb devices -l | awk '$2 == "device" && $0 ~ /usb:/ { count++ } END { print count+0 }')
    if [ "$USB_COUNT" -gt 1 ]; then
      echo "检测到多台 USB 设备，请用 adb devices -l 查看序列号并显式传入：" >&2
      adb devices -l >&2
      exit 1
    fi
    ;;
  *)
    SERIAL="$PEN"
    if ! connected "$SERIAL"; then
      case "$SERIAL" in
        *:*) ;;
        *) SERIAL="$SERIAL:5555" ;;
      esac
      adb connect "$SERIAL" >/dev/null 2>&1 || true
      i=0
      while ! connected "$SERIAL" && [ "$i" -lt 10 ]; do
        i=$((i+1))
        sleep 1
      done
    fi
    connected "$SERIAL" || {
      echo "连不上 $SERIAL：确认录音笔已打开 adb，且与电脑在同一网络" >&2
      exit 1
    }
    ;;
esac

echo "目标设备: $SERIAL"
adb -s "$SERIAL" shell '[ -d /userdata ] && [ -x /etc/init.d/S98_lunch_init ] && command -v inetd >/dev/null && command -v wget >/dev/null && command -v mount >/dev/null && command -v awk >/dev/null' || {
  echo "$SERIAL 不是预期的搜狗 E1 类 Buildroot 录音笔，已中止（什么都没改）" >&2
  exit 1
}

PAYLOAD=$(mktemp -t meeting-netfix)
trap 'rm -f "$PAYLOAD"' 0 1 2 15
cat > "$PAYLOAD" <<'DEVICE_SCRIPT'
#!/bin/sh
set -eu

BASE=/userdata/netfix
HOOK=/data/cfg/rockchip_test/auto_reboot.sh
HOST=test01.iot.sogou.com
MARKER='# meeting-transcriber: local portal fix'

port80_listening() {
  awk '$2 ~ /:0050$/ && $4 == "0A" { found=1 } END { exit !found }' /proc/net/tcp 2>/dev/null
}

if port80_listening && ! wget -q -T 2 -O /dev/null http://127.0.0.1/tr/wifi/test.do; then
  echo "80 端口已被其他服务占用，已中止；请先确认该服务用途" >&2
  exit 1
fi

mkdir -p "$BASE" /data/cfg/rockchip_test

if [ ! -f "$BASE/hosts.original" ]; then
  awk '$2 != "test01.iot.sogou.com"' /etc/hosts > "$BASE/hosts.original"
fi
awk '$2 != "test01.iot.sogou.com"' "$BASE/hosts.original" > "$BASE/hosts"
printf '127.0.0.1\t%s\n' "$HOST" >> "$BASE/hosts"

cat > "$BASE/http-reply.sh" <<'HTTP_SCRIPT'
#!/bin/sh
CR=$(printf '\r')
while IFS= read -r line; do
  line="${line%"$CR"}"
  [ -z "$line" ] && break
done
printf 'HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok'
HTTP_SCRIPT

cat > "$BASE/inetd.conf" <<'INETD_CONF'
80	stream	tcp	nowait	root	/userdata/netfix/http-reply.sh	/userdata/netfix/http-reply.sh
INETD_CONF

cat > "$BASE/start.sh" <<'START_SCRIPT'
#!/bin/sh
set -eu

BASE=/userdata/netfix

port80_listening() {
  awk '$2 ~ /:0050$/ && $4 == "0A" { found=1 } END { exit !found }' /proc/net/tcp 2>/dev/null
}

if ! awk '$2 == "/etc/hosts" { found=1 } END { exit !found }' /proc/mounts; then
  mount --bind "$BASE/hosts" /etc/hosts
fi

if ! port80_listening; then
  INETD=$(command -v inetd)
  "$INETD" "$BASE/inetd.conf"
fi

i=0
while ! port80_listening && [ "$i" -lt 10 ]; do
  i=$((i+1))
  sleep 1
done
port80_listening || {
  echo "本地 80 端口服务启动失败" >&2
  exit 1
}
START_SCRIPT

chmod 755 "$BASE/http-reply.sh" "$BASE/start.sh"

touch "$HOOK"
if ! grep -Fq "$MARKER" "$HOOK"; then
  printf '\n%s\n' "$MARKER" >> "$HOOK"
  cat >> "$HOOK" <<'HOOK_SCRIPT'
if [ -x /userdata/netfix/start.sh ]; then
  /bin/sh /userdata/netfix/start.sh </dev/null >/dev/null 2>&1 &
fi
HOOK_SCRIPT
fi

sync
/bin/sh "$BASE/start.sh"

if ! wget -q -T 3 -O /dev/null "http://$HOST/tr/wifi/test.do"; then
  echo "修复已写入，但联网探测验证失败；请检查 /userdata/netfix 和 e1.log" >&2
  exit 1
fi

echo "修复成功：$HOST 已指向本机，探测接口返回 HTTP 200。"
echo "开机钩子已更新：$HOOK"
echo "注意：inetd 监听 0.0.0.0:80，局域网可访问，但只返回固定字符串 ok。"
DEVICE_SCRIPT

adb -s "$SERIAL" shell mkdir -p /userdata/netfix
adb -s "$SERIAL" push "$PAYLOAD" /userdata/netfix/apply-fix.sh >/dev/null
adb -s "$SERIAL" shell 'chmod 755 /userdata/netfix/apply-fix.sh && /bin/sh /userdata/netfix/apply-fix.sh; rc=$?; rm -f /userdata/netfix/apply-fix.sh; exit $rc'

echo
echo "完成。可检查判定日志："
echo "  adb -s $SERIAL shell grep -E 'portal auth|Internet (un)?available' /userdata/log/e1.log | tail -20"
