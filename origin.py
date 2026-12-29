"""스킬·에이전트·MCP 서버·CLI를 누가 만들었고 어디서 왔는지, 이 PC에 남은 단서로 추적한다.
파일은 읽기만 한다. 단서마다 확실한 것(sure=True)과 추정(sure=False)을 구분한다."""
import json
import os
import re
import shutil
import time
from pathlib import Path

import analyze

REPO = re.compile(r"https?://(?:github\.com|gitlab\.com|bitbucket\.org)/[\w.-]+/[\w.-]+")
HOSTS = ("github.com", "gitlab.com", "bitbucket.org", "raw.githubusercontent.com")
TOOL_KO = {"Write": "파일 작성", "Edit": "파일 수정", "MultiEdit": "파일 수정", "mcp add": "claude mcp add 실행"}


def jread(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return {}


def day(ts):
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def home(path):
    """홈 폴더를 ~ 로 줄인 경로."""
    s, h = str(path), str(Path.home())
    return "~" + s[len(h):] if s.startswith(h) else s


def times(path, ev):
    try:
        st = os.stat(str(path))
    except OSError:
        return
    born = getattr(st, "st_birthtime", None)
    if born:
        ev.append(("이 PC에 생긴 날", day(born), True))
    ev.append(("마지막으로 바뀐 날", day(st.st_mtime), True))


def git_remote(path):
    """경로에서 위로 올라가며 git 저장소를 찾아 원격 주소를 돌려준다."""
    p = Path(os.path.expanduser(path))
    for d in [p] + list(p.parents)[:6]:
        cfg = d / ".git" / "config"
        if cfg.is_file():
            m = re.search(r"url\s*=\s*(\S+)", analyze.read(cfg))
            return re.sub(r"//[^/@]*@", "//", m.group(1)) if m else ""
    return ""


def where_from(path):
    """macOS가 내려받은 파일에 남겨 둔 출처 주소(쿼리 제외). 없으면 빈 목록."""
    import subprocess
    full = os.path.expanduser(path)
    if not os.path.isfile(full):
        return []
    try:
        out = subprocess.run(["mdls", "-raw", "-name", "kMDItemWhereFroms", full], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return [re.sub(r"//[^/@]*@", "//", u).split("?")[0][:200] for u in re.findall(r"https?://[^\s\",)]+", out)][:2]


def trace_lines(traces, ev, downloads=None, leaf="", born=""):
    if born:                                              # 파일이 생긴 뒤의 "작성·설치" 기록은 만든 기록이 아니다(재설치나 시험)
        traces = [t for t in traces if not (t["t"] in ("셸 작성", "CLI 설치") and t["day"] > born)]
    """대화 기록에 남은 작성·설치 흔적을 단서로 옮긴다. 반환: (이 PC에서 처음 만든 날짜 또는 "", 찾은 출처 주소 또는 "")"""
    made, src = "", ""
    here = [t for t in traces if not t.get("at")]
    writes = [t for t in here if t["t"] in ("Write", "Edit", "MultiEdit")]
    if writes:
        first = writes[0]
        if first["t"] == "Write" and first.get("f", "SKILL.md") in ("SKILL.md", ""):
            made = first["day"]
        ev.append(("Claude Code 세션 기록", "%s에 %s (작업 폴더 %s)%s"
                   % (first["day"], TOOL_KO[first["t"]], first.get("cwd") or "?",
                      ", 이후 %d번 더 고침" % (len(writes) - 1) if len(writes) > 1 else ""), True))
    shell = [t for t in here if t["t"] == "셸 작성" and not (writes and t["day"] >= writes[0]["day"])]
    if shell:                                             # 머리말(--- name: …)째로 셸에서 써 넣은 기록
        ev.append(("Claude Code 세션 기록", "%s에 셸 명령으로 내용을 직접 작성 (작업 폴더 %s)" % (shell[0]["day"], shell[0].get("cwd") or "?"), True))
        made = min(made, shell[0]["day"]) if made else shell[0]["day"]
    for t in here:
        if t["t"] == "CLI 설치":
            ev.append(("Claude Code 세션 기록", "%s에 `%s install` 실행 (작업 폴더 %s)" % (t["day"], leaf, t.get("cwd") or "?"), True))
            break
    edits = [t for t in here if t["t"] == "셸 수정"]
    if edits and not writes and not shell:
        ev.append(("셸 스크립트로 고친 흔적", "%s부터 %d번 (작업 폴더 %s)" % (edits[0]["day"], len(edits), edits[0].get("cwd") or "?"), False))
    for t in traces:
        if t.get("at") and t["t"] == "Write" and not (born and t["day"] > born):      # 같은 이름의 문서를 다른 폴더에서 먼저 쓴 기록
            ev.append(("다른 폴더에서 같은 이름으로 작성한 기록", "%s에 %s (작업 폴더 %s)" % (t["day"], t["at"], t.get("cwd") or "?"), False))
            if not made:
                src = src or "이 PC의 %s 에서 만들어 옮긴 것으로 추정" % t["at"]
            break
    for t in traces:
        if t.get("from"):
            ev.append(("이름을 바꾼 기록", "%s에 %s → %s" % (t["day"], t["from"], leaf), True))
            break
    for t in traces:
        if t["t"] == "mcp add":
            ev.append(("Claude Code 세션 기록", "%s에 claude mcp add 실행 (작업 폴더 %s)" % (t["day"], t.get("cwd") or "?"), True))
            break
    seen = set()
    for t in here:
        if not t.get("src") or (t["t"], t["src"]) in seen:
            continue
        seen.add((t["t"], t["src"]))
        if (made and t["day"] > made) or len(seen) > 1:   # 만든 뒤의 이동·백업은 출처가 아니다. 가장 이른 것 하나만 본다
            continue
        ev.append(("복사·이동 명령 기록", "%s에 %s, 원본 %s" % (t["day"], t["t"], t["src"]), True))
        remote = git_remote(t["src"])
        if remote:
            ev.append(("원본 폴더의 git 원격 저장소", remote, True))
            src = src or remote
        got = [d for d in (downloads or {}).get(t.get("sid") or "-", []) if d["day"] <= t["day"]]
        words = [w for w in re.split(r"[^0-9A-Za-z가-힣]+", leaf.lower()) if len(w) > 2]
        text = lambda d: " ".join(d.get("u", []) + d.get("r", []) + d.get("p", [])).lower()
        near = [d for d in got if any(w in text(d) for w in words) or d["t"] in ("git", "gh", "npx", "압축 풀기")]
        shown = set()
        for d in near[-4:]:
            what = ", ".join(d.get("u", []) + ["github.com/" + r for r in d.get("r", [])] + d.get("p", []))
            if what in shown:
                continue
            shown.add(what)
            ev.append(("같은 세션에서 받아 온 것", "%s에 %s · %s" % (d["day"], d["t"], what), False))
            for f in d.get("p", []) if d["t"] == "압축 풀기" else []:
                if any(w in os.path.basename(f).lower() for w in words):
                    src = src or "내려받은 파일 %s 을 풀어 복사한 것으로 추정" % f
                    for u in where_from(f):
                        ev.append(("그 파일을 내려받은 주소 (macOS 기록)", u, True))
    return made, src


def same_content(path, roots, limit=4000):
    """roots 아래에서 path와 내용이 똑같은 파일을 찾는다."""
    import hashlib
    try:
        want = hashlib.sha256(Path(path).read_bytes()).hexdigest()
        size = os.path.getsize(str(path))
    except OSError:
        return None
    n = 0
    for root in roots:
        for r, dirs, files in os.walk(str(root)):
            dirs[:] = [d for d in dirs if d not in (".git", "node_modules", "__pycache__")]
            for f in files:
                n += 1
                if n > limit:
                    return None
                p = os.path.join(r, f)
                try:
                    if os.path.getsize(p) == size and hashlib.sha256(open(p, "rb").read()).hexdigest() == want:
                        return p
                except OSError:
                    continue
    return None


def py_package(real):
    """실행 파일이 파이썬 패키지의 명령이면 (패키지 이름, 버전, 저장소 주소, 패키지 폴더들)."""
    m = re.match(r"(.*)/bin/[^/]+$", real)
    if not m:
        return None
    name = os.path.basename(real)
    for info in sorted(Path(m.group(1)).glob("lib/python*/site-packages/*.dist-info"))[:600]:
        ep = analyze.read(info / "entry_points.txt", 20000)
        if not re.search(r"^\s*%s\s*=" % re.escape(name), ep, re.M):
            continue
        meta = analyze.read(info / "METADATA", 20000)
        get = lambda k: (re.search(r"^%s:\s*(.+)$" % k, meta, re.M) or [None, ""])[1].strip()
        url = get("Home-page") or (re.search(r"^Project-URL:\s*(?:Homepage|Repository|Source)[^,]*,\s*(\S+)", meta, re.M | re.I) or [None, ""])[1]
        tops = [info.parent / x.strip() for x in analyze.read(info / "top_level.txt", 2000).split() if x.strip()]
        return get("Name"), get("Version"), url, get("Author") or get("Author-email"), [x for x in tops if x.is_dir()]
    return None


def skill_info(d, kind, traces, synced, markets, downloads):
    ev, by, src = [], "", ""
    fm, _ = analyze.frontmatter(analyze.read(d / "SKILL.md"))
    if kind == "동기화":
        meta = synced.get(d.name) or {}
        by = "Anthropic" if str(meta.get("source") or "").startswith("anthropic") else str(meta.get("source") or "")
        src = "claude.ai 계정에서 동기화"
        ev.append(("동기화 목록의 출처 값", meta.get("source") or "값 없음", bool(meta.get("source"))))
        if meta.get("updatedAt"):
            ev.append(("배포 쪽에서 마지막으로 바뀐 날", str(meta["updatedAt"])[:10], True))
    elif kind == "플러그인":
        root = next((p for p in d.parents if (p / ".claude-plugin" / "plugin.json").is_file()), None)
        pj = jread(root / ".claude-plugin" / "plugin.json") if root else {}
        author = pj.get("author")
        by = author.get("name", "") if isinstance(author, dict) else str(author or "")
        src = str(pj.get("repository") or pj.get("homepage") or "")
        market = markets.get(root.parent.parent.name if root else "", {}).get("source", {})
        if market.get("repo"):
            ev.append(("마켓플레이스 저장소", "https://github.com/" + market["repo"], True))
            src = src or "https://github.com/" + market["repo"]
        for label, key in (("플러그인 버전", "version"), ("라이선스", "license"), ("홈페이지", "homepage")):
            if pj.get(key):
                ev.append((label, str(pj[key]), True))
        if isinstance(author, dict) and author.get("url"):
            ev.append(("만든 사람 주소", str(author["url"]), True))
    else:
        if (d / "flow.json").is_file():
            by, src = "이 PC의 사용자", "Claude 보드에서 만든 플로우"
        if d.is_symlink():
            target = os.path.realpath(str(d))
            ev.append(("링크가 가리키는 곳", home(target), True))
            app = re.search(r"/Applications/([^/]+)\.app/", target)
            src = src or ("%s 앱에 들어 있는 스킬" % app.group(1) if app else "다른 폴더에 연결됨")
        git = Path(os.path.realpath(str(d))) / ".git" / "config"
        if git.is_file():
            m = re.search(r"url\s*=\s*(\S+)", analyze.read(git))
            if m:
                src = re.sub(r"//[^/@]*@", "//", m.group(1))
                ev.append(("git 원격 저장소", src, True))
        for key in ("author", "license", "version", "homepage"):
            if fm.get(key):
                ev.append(("머리말의 " + key, fm[key][:120], True))
                by = by or (fm[key][:80] if key == "author" else "")
        for name in ("LICENSE", "LICENSE.txt", "LICENSE.md"):
            m = re.search(r"Copyright\s*(?:(?:\(c\)|©)\s*|(?=\d{4}))([^\n]{2,80})", analyze.read(d / name, 4000), re.I)   # 라이선스 본문의 일반 문구는 제외
            if m:
                ev.append(("라이선스 파일의 저작권 표기", m.group(1).strip(), True))
                by = by or re.sub(r"^[\d\s,–-]+", "", m.group(1)).strip()
                break
        repos = sorted(set(u.rstrip(".").replace(".git", "") for u in REPO.findall(analyze.read(d / "README.md", 60000))))
        mine = [u for u in repos if u.rsplit("/", 1)[-1].lower() == d.name.lower()]
        if mine and not src:
            src = mine[0]
            ev.append(("README에 적힌 같은 이름의 저장소", mine[0], False))
    try:
        born = day(os.stat(str(d / "SKILL.md")).st_birthtime)
    except (OSError, AttributeError):
        born = ""
    made, found = trace_lines(traces, ev, downloads, d.name, born)
    src = src or found
    if kind == "사용자" and not (d / "flow.json").is_file():
        claude = d.parent.parent
        twin = same_content(d / "SKILL.md", [m / "plugins" for m in (claude / "plugins" / "marketplaces").glob("*")] +
                            [m for m in (claude / "plugins" / "marketplaces").glob("*")])
        if twin:                                          # 내려받아 둔 마켓플레이스 사본과 내용이 완전히 같다
            market = Path(twin).relative_to(claude / "plugins" / "marketplaces").parts[0]
            repo = (markets.get(market, {}).get("source") or {}).get("repo")
            ev.append(("내용이 똑같은 마켓플레이스 사본", "%s%s" % (market, " · https://github.com/" + repo if repo else ""), True))
            src = src or ("https://github.com/" + repo if repo else "마켓플레이스 " + market)
            by = by or (repo.split("/")[0] if repo else "")
        exe = shutil.which(d.name)
        pkg = py_package(os.path.realpath(exe)) if exe else None
        if pkg:                                           # 같은 이름의 CLI가 있고, 그 패키지가 스킬 파일을 품고 있는지 본다
            name, ver, url, author, tops = pkg
            inside = same_content(d / "SKILL.md", tops) if tops else None
            ev.append(("같은 이름의 CLI 패키지", "%s %s%s" % (name, ver, " · " + url if url else ""), True))
            if inside:
                ev.append(("그 패키지 안에 내용이 똑같은 파일이 있음", os.path.basename(inside), True))
            else:
                ev.append(("그 CLI가 이 스킬을 설치했을 가능성", "패키지 안에서 같은 내용의 파일은 찾지 못함", False))
            if inside:
                src = url or src
            elif not src and url:
                src = "%s 패키지가 설치한 것으로 추정 (%s)" % (name, url)
            by = by or author
    if made and not by and kind == "사용자":
        by, src = "이 PC의 사용자 (Claude Code로 작성)", src or "이 PC에서 직접 만듦"
    elif not by and "만들어 옮긴 것으로 추정" in src:
        by = "이 PC의 사용자로 추정"
    times(d / "SKILL.md", ev)
    return by, src, ev


def cli_info(name):
    path = shutil.which(name)
    if not path:
        return "", "", [("실행 파일", "이 PC에서 찾지 못함", True)]
    real = os.path.realpath(path)
    ev = [("실행 파일 위치", home(path) + (" → " + home(real) if real != path else ""), True)]
    src = ""
    m = re.search(r"/(?:Cellar|Caskroom)/([^/]+)/", real)
    n = re.search(r"/node_modules/((?:@[^/]+/)?[^/]+)/", real)
    if m:
        src = "Homebrew · " + m.group(1)
    elif n:
        src = "npm · " + n.group(1)
        pj = jread(real[:real.index("/node_modules/")] + "/node_modules/" + n.group(1) + "/package.json")
        repo = pj.get("repository")
        repo = repo.get("url", "") if isinstance(repo, dict) else str(repo or "")
        if repo:
            ev.append(("패키지의 저장소", re.sub(r"^git\+|\.git$", "", repo), True))
        if pj.get("version"):
            ev.append(("패키지 버전", str(pj["version"]), True))
    elif py_package(real):
        name_, ver, url, author, _ = py_package(real)
        src = "Python 패키지 · %s %s" % (name_, ver)
        if url:
            ev.append(("패키지의 저장소", url, True))
        if author:
            ev.append(("패키지에 적힌 만든 사람", author, True))
    elif real.startswith(("/usr/bin/", "/bin/", "/usr/sbin/", "/sbin/", "/System/", "/Library/Developer/")):
        src = "macOS 기본 제공"
    elif "/.local/" in real or "/.cargo/" in real or "/.bun/" in real:
        src = "사용자 폴더에 직접 설치됨"
    times(real, ev)
    return "", src, ev


def mcp_info(name, defs, traces):
    d, ev, src = defs.get(name), [], ""
    if not isinstance(d, dict):
        return "", "", [("등록 정보", "사용자 범위 설정에 없음. claude.ai 커넥터, 플러그인, 프로젝트 범위일 수 있음", True)]
    if d.get("url"):
        host = re.sub(r"^\w+://([^/:@]*@)?", "", str(d["url"])).split("/")[0].split(":")[0]
        src = "원격 서버 · " + host
    else:
        cmd = os.path.basename(str(d.get("command") or ""))
        args = [str(a) for a in d.get("args") or []]
        pkg = next((a for a in args if not a.startswith("-") and re.match(r"^(@[\w.-]+/)?[\w.-]+(@[\w.^~-]+)?$", a)), "")
        if cmd in ("npx", "bunx", "pnpm", "uvx", "uv", "pipx") and pkg:      # 인자 중 패키지 이름만 보여 준다(토큰이 들어갈 수 있는 값은 제외)
            src = "%s 패키지 · %s" % ("npm" if cmd in ("npx", "bunx", "pnpm") else "PyPI", pkg)
            base = re.sub(r"(?<=.)@[\w.^~-]+$", "", pkg)
            ev.append(("패키지 주소", ("https://www.npmjs.com/package/" if cmd in ("npx", "bunx", "pnpm") else "https://pypi.org/project/") + base, False))
        else:
            src = "이 PC의 실행 파일 · " + cmd
            real = shutil.which(str(d.get("command") or "")) or str(d.get("command") or "")
            if os.path.isfile(real):
                times(real, ev)
    trace_lines(traces, ev)
    return "", src, ev


def build(claude, claude_json, parked, nodes, traces):
    """{항목 id: {"by": 만든 사람, "src": 출처, "ev": [[단서 이름, 값, 확실 여부], ...]}}"""
    claude = Path(claude)
    synced = {}
    for m in (claude / "skills" / "synced").glob("*/manifest.json") if (claude / "skills" / "synced").is_dir() else []:
        for s in jread(m).get("skills") or []:
            if isinstance(s, dict):
                synced[str(s.get("skillId") or s.get("name"))] = s
    markets = jread(claude / "plugins" / "known_marketplaces.json")
    defs = dict(parked or {})
    defs.update(jread(claude_json).get("mcpServers") or {})
    dirs = {}
    for d, prefix, kind in analyze.skill_dirs(claude):
        fm, _ = analyze.frontmatter(analyze.read(d / "SKILL.md"))
        dirs["skill:" + prefix + (fm.get("name") or d.name)] = (d, kind)
    agents = {}
    for f in sorted((claude / "agents").rglob("*.md")) if (claude / "agents").is_dir() else []:
        fm, _ = analyze.frontmatter(analyze.read(f))
        if fm:
            agents["agent:" + (fm.get("name") or f.stem)] = f
    downloads = {k[3:]: v for k, v in traces.items() if k.startswith("dl:")}
    for key in [k for k in traces if k.startswith(("skill:", "agent:"))]:      # 이름을 바꾼 항목은 옛 이름의 기록도 잇는다
        for old in {t["from"] for t in traces[key] if t.get("from")}:
            prev = traces.get(key.split(":")[0] + ":" + old, [])
            traces[key] = sorted(prev + traces[key], key=lambda x: x["day"])
    out = {}
    for n in nodes:
        nid, kind = n["id"], n["kind"]
        by, src, ev = "", "", []
        if nid in dirs:
            d, k = dirs[nid]
            by, src, ev = skill_info(d, k, traces.get("skill:" + d.name, []), synced, markets, downloads)
        elif nid in agents:
            f = agents[nid]
            try:
                born = day(os.stat(str(f)).st_birthtime)
            except (OSError, AttributeError):
                born = ""
            made, src = trace_lines(traces.get("agent:" + f.stem, []), ev, downloads, f.stem, born)
            fm, _ = analyze.frontmatter(analyze.read(f))
            if fm.get("author"):
                by = fm["author"][:80]
            if made and not by:
                by, src = "이 PC의 사용자 (Claude Code로 작성)", src or "이 PC에서 직접 만듦"
            times(f, ev)
        elif kind == "agent":
            if n.get("origin") == "기본 제공":
                by, src = "Anthropic", "Claude Code 기본 제공"
        elif kind == "mcp":
            by, src, ev = mcp_info(n["name"], defs, traces.get(nid, []))
        elif kind == "cli":
            by, src, ev = cli_info(n["name"])
        else:
            continue
        out[nid] = {"by": by, "src": src, "ev": [[a, b, bool(c)] for a, b, c in ev]}
    return out
