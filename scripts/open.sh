#!/bin/sh
# Claude 보드를 기본 브라우저로 연다. 서버가 없으면 먼저 띄운다.
#   open.sh                보드 열기 (필요하면 서버 시작)
#   open.sh status|stop    상태 보기 / 이 스크립트가 띄운 서버 끄기
#   open.sh autostart|autostart-off   로그인할 때 자동 실행 등록 / 해제 (macOS)
ROOT=$(cd "$(dirname "$0")/.." && pwd -P)
PORT="${BOARD_PORT:-8790}"
DATA="${BOARD_CLAUDE_DIR:-$HOME/.claude}/board"
TOKEN_FILE="$DATA/token"; PID_FILE="$DATA/server.pid"; LOG="$DATA/server.log"
LABEL="com.claude-board"; PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

up() { curl -s -o /dev/null --max-time 2 "http://127.0.0.1:$PORT/"; }
ours() { [ -s "$TOKEN_FILE" ] && [ "$(curl -s -o /dev/null --max-time 3 -w '%{http_code}' -H "X-Board-Token: $(cat "$TOKEN_FILE")" "http://127.0.0.1:$PORT/api/ping")" = "200" ]; }
agent() { ls "$HOME"/Library/LaunchAgents/*claude-board.plist 2>/dev/null | head -1; }
label_of() { basename "$1" .plist; }
py() { for c in python3 python; do command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null && { command -v "$c"; return 0; }; done; return 1; }

start() {
  A=$(agent)
  if [ -n "$A" ] && command -v launchctl >/dev/null 2>&1; then          # 자동 실행에 등록돼 있으면 그쪽을 다시 띄운다
    launchctl kickstart "gui/$(id -u)/$(label_of "$A")" 2>/dev/null
  else
    PY=$(py) || { echo "Python 3.9 이상이 필요합니다."; exit 1; }
    mkdir -p "$DATA" && chmod 700 "$DATA"
    # Claude Code 세션의 환경 변수를 물려주지 않는다(물려주면 서버가 부르는 claude 명령이 세션 안으로 오인될 수 있다)
    nohup env -i HOME="$HOME" PATH="$PATH" USER="${USER:-}" LANG="${LANG:-en_US.UTF-8}" BOARD_PORT="$PORT" \
      "$PY" -u "$ROOT/server.py" >>"$LOG" 2>&1 </dev/null &
    echo $! >"$PID_FILE"
  fi
  i=0; while [ $i -lt 20 ] && ! ours; do sleep 0.5; i=$((i + 1)); done
}

case "${1:-}" in
  status)
    if ours; then echo "Claude 보드가 127.0.0.1:$PORT 에서 실행 중입니다."; elif up; then echo "포트 $PORT 을 다른 프로그램이 쓰고 있습니다."; else echo "Claude 보드가 꺼져 있습니다."; fi
    [ -n "$(agent)" ] && echo "로그인할 때 자동 실행: 등록됨 ($(agent))" || echo "로그인할 때 자동 실행: 등록 안 됨"
    exit 0 ;;
  stop)
    if [ -n "$(agent)" ]; then echo "자동 실행에 등록돼 있어 꺼도 다시 뜹니다. 먼저 autostart-off 를 실행하세요."; exit 1; fi
    if [ -s "$PID_FILE" ] && kill "$(cat "$PID_FILE")" 2>/dev/null; then rm -f "$PID_FILE"; echo "Claude 보드를 껐습니다."; else echo "이 명령이 띄운 보드 서버가 없습니다."; fi
    exit 0 ;;
  autostart)
    [ "$(uname)" = "Darwin" ] || { echo "자동 실행 등록은 지금 macOS만 지원합니다."; exit 1; }
    A=$(agent); [ -n "$A" ] && { echo "이미 등록돼 있습니다: $A"; exit 0; }
    PY=$(py) || { echo "Python 3.9 이상이 필요합니다."; exit 1; }
    [ -s "$PID_FILE" ] && kill "$(cat "$PID_FILE")" 2>/dev/null && rm -f "$PID_FILE" && sleep 1
    mkdir -p "$DATA" "$HOME/Library/LaunchAgents"
    cat >"$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>$PY</string><string>-u</string><string>$ROOT/server.py</string></array>
  <key>WorkingDirectory</key><string>$ROOT</string>
  <key>EnvironmentVariables</key><dict>
    <key>BOARD_PORT</key><string>$PORT</string>
    <key>PATH</key><string>$PATH</string>
  </dict>
  <key>RunAtLoad</key><true/><key>KeepAlive</key><true/><key>ThrottleInterval</key><integer>30</integer>
  <key>StandardOutPath</key><string>$LOG</string><key>StandardErrorPath</key><string>$LOG</string>
</dict></plist>
PL
    launchctl bootstrap "gui/$(id -u)" "$PLIST" && echo "로그인할 때 자동으로 뜨게 등록했습니다: $PLIST"
    echo "플러그인을 업데이트하면 설치 경로가 바뀌므로 autostart-off 후 autostart 를 다시 실행하세요."
    exit 0 ;;
  autostart-off)
    A=$(agent); [ -n "$A" ] || { echo "등록된 자동 실행이 없습니다."; exit 0; }
    launchctl bootout "gui/$(id -u)/$(label_of "$A")" 2>/dev/null; rm -f "$A"; echo "자동 실행을 해제했습니다: $A"
    exit 0 ;;
  "") ;;
  *) echo "쓸 수 있는 인자: status, stop, autostart, autostart-off"; exit 1 ;;
esac

if ! ours; then
  if up; then echo "포트 $PORT 을 다른 프로그램이 쓰고 있습니다. BOARD_PORT 를 다른 값으로 바꿔 실행하세요."; exit 1; fi
  start
  ours || { echo "보드 서버를 띄우지 못했습니다. 로그: $LOG"; exit 1; }
fi
URL="http://127.0.0.1:$PORT/?k=$(cat "$TOKEN_FILE")"
if command -v open >/dev/null 2>&1; then open "$URL"
elif command -v xdg-open >/dev/null 2>&1; then xdg-open "$URL" >/dev/null 2>&1
elif command -v cmd.exe >/dev/null 2>&1; then cmd.exe /c start "" "$URL"
else echo "브라우저를 여는 명령을 찾지 못했습니다. $TOKEN_FILE 의 키를 붙여 http://127.0.0.1:$PORT/?k=<키> 를 직접 여세요."; exit 1; fi
echo "Claude 보드를 브라우저로 열었습니다."
