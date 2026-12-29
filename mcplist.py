"""`claude mcp list` 출력에서 서버 이름과 상태를 읽는다. 표준 라이브러리만 쓴다."""
import re

STATUS = [("Connected", "연결됨"), ("Needs authentication", "로그인 필요"), ("Not configured", "설정 안 됨"),
          ("Disabled", "이 폴더에서 꺼짐"), ("Pending approval", "승인 대기"), ("Rejected", "거부됨"),
          ("Not checked", "확인 안 함"), ("Failed", "연결 실패")]


def parse(text):
    """{서버 이름: 상태}. 줄 꼴: `<이름>: <주소나 명령> - <기호> <상태>`. 이름 안의 `:` 뒤에는 공백이 없다."""
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if " - " not in line or ": " not in line and not line.split(" - ")[0].rstrip().endswith(":"):
            continue
        head, tail = line.rsplit(" - ", 1)
        name = re.split(r":(?:\s|$)", head, 1)[0].strip()
        if not name or len(name) > 120:
            continue
        out[name] = next((ko for en, ko in STATUS if en.lower() in tail.lower()), "알 수 없음")
    return out


def group_of(name):
    """이름 꼴로 종류를 가른다. 커넥터는 `claude.ai <이름>`, 플러그인 서버는 `plugin:<플러그인>:<서버>`."""
    if name.startswith("claude.ai "):
        return "connector"
    if name.startswith("plugin:") and name.count(":") >= 2:
        return "plugin"
    return None
