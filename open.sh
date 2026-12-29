#!/bin/sh
# Claude 보드를 기본 브라우저로 연다. 서버가 안 떠 있으면 로그인 항목을 다시 띄운다.
PORT="${BOARD_PORT:-8790}"
TOKEN_FILE="$HOME/.claude/board/token"
if ! curl -s -o /dev/null --max-time 2 "http://127.0.0.1:$PORT/"; then
  launchctl kickstart "gui/$(id -u)/com.steve.claude-board" 2>/dev/null
  sleep 3
fi
if [ ! -s "$TOKEN_FILE" ]; then echo "보드 서버가 아직 키를 만들지 않았습니다. 서버를 먼저 띄우세요."; exit 1; fi
open "http://127.0.0.1:$PORT/?k=$(cat "$TOKEN_FILE")" && echo "Claude 보드를 브라우저로 열었습니다."
