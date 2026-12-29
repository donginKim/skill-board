---
name: open
description: Claude 보드(스킬·에이전트·MCP 관리 화면)를 브라우저로 연다. 사용자가 슬래시 명령으로 직접 불렀을 때만 쓴다.
argument-hint: "[stop | status | autostart | autostart-off]"
disable-model-invocation: true
allowed-tools: Bash(sh ${CLAUDE_PLUGIN_ROOT}/scripts/open.sh *), Bash(sh ${CLAUDE_PLUGIN_ROOT}/scripts/open.sh)
---

Bash로 아래 명령을 그대로 한 번 실행한다. 다른 일은 하지 않는다.

```
sh ${CLAUDE_PLUGIN_ROOT}/scripts/open.sh $ARGUMENTS
```

- 인자가 없으면 보드 서버가 떠 있는지 보고, 없으면 띄운 뒤 브라우저로 연다.
- `stop`은 이 명령이 띄운 서버를 끄고, `status`는 상태만 알려 준다.
- `autostart`는 로그인할 때 자동으로 뜨게 등록하고(macOS), `autostart-off`는 해제한다.

출력된 내용을 사용자에게 그대로 전한다. 주소에 들어가는 키는 출력하지도, 읽지도 않는다.
