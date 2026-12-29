"""Claude Code 대화 기록(~/.claude/projects/**/*.jsonl)에서 스킬·에이전트·MCP 서버·CLI를 실제로 부른 횟수를 센다.
기록 파일은 읽기만 한다. 파일별 결과를 캐시에 두어 바뀐 파일만 다시 읽는다."""
import json
import os
import re
import time
from pathlib import Path

VERSION = 5
SEG = re.compile(r"(?:^|[;&|\n(]|\$\()\s*(?:(?:sudo|time|nohup|command|exec|env)\s+|[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*([A-Za-z0-9_.+-]+)")
SLASH = re.compile(r"<command-name>/?([^<\s]{1,80})</command-name>")


URL = re.compile(r"https?://[^\s\"'<>)\\]+")
INSTALL = re.compile(r"\b(git\s+clone|curl|wget|npx|bunx|uvx|unzip|tar|cp|mv|ln)\b")
SKILL_PATH = re.compile(r"\.claude/skills/([^/\s\"']+)")
AGENT_PATH = re.compile(r"\.claude/agents/(?:[^\s\"']*/)?([^/\s\"']+)\.md")
MCP_ADD = re.compile(r"claude\s+mcp\s+add(?:-json)?\s+((?:-\S+\s+\S+\s+)*)([A-Za-z0-9_.-]+)")


def clean_url(u):
    return re.sub(r"//[^/@]*@", "//", u).split("?")[0].rstrip(".,;")[:200]      # 계정 정보와 쿼리는 버린다


FM_NAME = re.compile(r"---\s*(?:\\n|\n)name:\s*([0-9A-Za-z가-힣_.-]{1,80})")
SHELL_EDIT = re.compile(r"(python3?\s+-|<<-?\s*['\"]?\w+|\bcat\s*>|\btee\b|\bsed\s+-i|\bperl\s+-p?i|>\s*[\"']?[~$/\w])")
COPY = re.compile(r"\b(cp|mv|ln|rsync|ditto)\b((?:\s+-\S+)*)\s+([^;&|\n]+)")
ASSIGN = re.compile(r"(?:^|[\s;])([A-Za-z_][A-Za-z0-9_]*)=([^\s;\"']+|\"[^\"]*\"|'[^']*')")
FETCH = re.compile(r"\b(git\s+clone|gh\s+repo\s+clone|npx\s+(?:-y\s+)?(?:skills|add-skill|openskills)\b[^\n;|&]*|curl\b[^\n;|&]*?\s-[A-Za-z]*[oOL]|wget|pipx?\s+install|uv\s+tool\s+install|brew\s+install|npm\s+(?:i|install)\s+-g)")
SLUG = re.compile(r"(?:^|\s)([A-Za-z0-9][\w.-]*/[A-Za-z0-9][\w.-]*)(?=\s|$)")
FM_HEAD = re.compile(r"\s*---\s*\nname:\s*([0-9A-Za-z가-힣_.-]{1,80})\s*\n")
CLI_INSTALL = re.compile(r"(?:^|[;&|\n]\s*|\s)([a-z][a-z0-9_-]{2,40})\s+(?:claude\s+)?install\b")
NOT_CLI = {"npm", "pip", "pip3", "pipx", "brew", "uv", "apt", "apt-get", "cargo", "gem", "yarn", "pnpm", "bun", "npx", "playwright", "tool", "plugin", "make", "poetry", "conda", "port"}
UNPACK = re.compile(r"\b(tar\s+-?[A-Za-z]*x[A-Za-z]*\s+(?:-\S+\s+)*|unzip\s+(?:-\S+\s+)*)([^\s;&|]+)")
READ_ONLY = re.compile(r"\s*(ls|cat|grep|rg|sed -n|head|tail|stat|find|wc|diff|shasum|file)\b")


def expand(text, cmd):
    """명령 안에서 정한 변수(S=/path 같은 것)를 풀어 준다. 못 푸는 것은 그대로 둔다."""
    env = {k: v.strip("\"'") for k, v in ASSIGN.findall(cmd)}
    for _ in range(3):
        text = re.sub(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?", lambda m: env.get(m.group(1), m.group(0)), text)
    return text.replace("$HOME", "~")


def short(path):
    path = path.strip("\"'")
    h = os.path.expanduser("~")
    return ("~" + path[len(h):] if path.startswith(h) else path)[:160]


def leaf_of(path):
    return os.path.basename(path.strip("\"'").rstrip("/")).split(".")[0]


def traces_of(name, inp, sid=""):
    """도구 호출 하나 → 이 PC에서 만들거나 설치한 흔적 [(항목 id, 정보), ...]. 명령 원문은 남기지 않는다."""
    if name in ("Write", "Edit", "MultiEdit"):
        path = str(inp.get("file_path") or "")
        out = [("skill:" + m, {"t": name, "f": os.path.basename(path)}) for m in SKILL_PATH.findall(path)[:1] if m != "synced"]
        out = out or [("agent:" + m, {"t": name}) for m in AGENT_PATH.findall(path)[:1]]
        if not out:                                                # 다른 폴더에 쓴 뒤 옮겨 왔을 수 있다
            at = {"t": name, "f": os.path.basename(path), "at": short(os.path.dirname(path))}
            m = FM_HEAD.match(str(inp.get("content") or "")[:400]) if name == "Write" else None
            if m:                                                  # 머리말의 name 으로 잇는다
                out = [(k + m.group(1), at) for k in ("skill:", "agent:")]
            elif path.endswith("/SKILL.md"):
                out = [("skill:" + os.path.basename(os.path.dirname(path)), at)]
        return out
    if name != "Bash":
        return []
    cmd = str(inp.get("command") or "")
    out = [("mcp:" + m.group(2), {"t": "mcp add"}) for m in MCP_ADD.finditer(cmd)]
    full = expand(cmd, cmd)
    skills = [m for m in sorted(set(SKILL_PATH.findall(full))) if m != "synced" and not m.startswith(("$", "*", "{", "("))][:5]
    agents = sorted(set(AGENT_PATH.findall(full)))[:5]
    targets = ["skill:" + m for m in skills] + ["agent:" + m for m in agents]
    if SHELL_EDIT.search(cmd) and targets:                         # 스킬·에이전트 폴더를 건드리는 명령일 때만 본다
        for m in sorted(set(FM_NAME.findall(cmd)))[:3]:            # 셸에서 머리말(--- name: X)째로 내용을 쓴 경우
            out += [("skill:" + m, {"t": "셸 작성"}), ("agent:" + m, {"t": "셸 작성"})]
    copied = set()
    for m in COPY.finditer(full):
        args = [a for a in re.findall(r"\"[^\"]*\"|'[^']*'|\S+", m.group(3)) if not a.startswith("-")]
        if len(args) < 2:
            continue
        dest, srcs = args[-1], args[:-1]
        for kind, kind_dir in (("skill:", ".claude/skills"), ("agent:", ".claude/agents")):
            if kind_dir not in dest:
                continue
            for s in srcs:
                if "$" in s or "*" in s:                           # 풀지 못한 변수는 믿지 않는다
                    continue
                if kind_dir in s:                                  # 같은 폴더 안에서 옮겼으면 이름을 바꾼 것, 밖으로 나간 백업은 제외
                    if m.group(1) == "mv" and leaf_of(dest) not in ("skills", "agents", "") and leaf_of(s) != leaf_of(dest):
                        out.append((kind + leaf_of(dest), {"t": "mv", "from": leaf_of(s)}))
                    continue
                leaf = leaf_of(dest) if leaf_of(dest) not in ("skills", "agents", "") else leaf_of(s)
                if leaf and not leaf.startswith(("$", "*")):
                    out.append((kind + leaf, {"t": m.group(1), "src": short(s)}))
                    copied.add(kind + leaf)
    if SHELL_EDIT.search(cmd) and not READ_ONLY.match(cmd):
        for tgt in targets:
            leaf = tgt.split(":", 1)[1]
            if tgt not in copied and re.search(r"(>>?\s*|tee\s+(?:-a\s+)?|sed\s+-i\b[^\n;|]*\s|perl\s+-p?i\b[^\n;|]*\s|open\(|expanduser\(|Path\()[\"']?[^\s\"']*" + re.escape(leaf), full):
                out.append((tgt, {"t": "셸 수정"}))
    for m in CLI_INSTALL.finditer(cmd):                            # `graphify install` 처럼 CLI가 스킬을 깔아 주는 경우
        if m.group(1) not in NOT_CLI:
            out.append(("skill:" + m.group(1), {"t": "CLI 설치"}))
    packs = [short(expand(m.group(2), cmd)) for m in UNPACK.finditer(cmd) if not m.group(2).startswith("-")][:3]
    if sid and packs:
        out.append(("dl:" + sid, {"t": "압축 풀기", "u": [], "r": [], "p": packs}))
    if sid and FETCH.search(cmd):                                  # 같은 세션에서 받아 온 것. 복사 원본의 출처를 짐작하는 데 쓴다
        urls = sorted({clean_url(u) for u in URL.findall(cmd) if not re.search(r"//(localhost|127\.|0\.0\.0\.0|\[::1\])", u)})[:4]
        slugs = sorted(set(SLUG.findall(" " + " ".join(re.findall(r"(?:clone|skills\s+add|add-skill)\s+(\S+)", cmd)) + " ")))[:3]
        pkgs = [x.strip()[:80] for x in re.findall(r"(?:pipx?\s+install|uv\s+tool\s+install|brew\s+install|npm\s+(?:i|install)\s+-g)\s+((?:[@\w][\w@/.=-]*[ \t]*)+)", cmd)[:2]]
        if urls or slugs or pkgs:
            out.append(("dl:" + sid, {"t": FETCH.search(cmd).group(1).split()[0], "u": urls, "r": slugs, "p": pkgs}))
    return out


def keys_of(name, inp, clis):
    """도구 호출 하나 → 분석 지도의 항목 id 목록."""
    if name == "Skill":
        s = str(inp.get("skill") or "").lstrip("/")
        return ["skill:" + s] if s else []
    if name in ("Agent", "Task"):
        t = str(inp.get("subagent_type") or "general-purpose")
        return [] if t == "fork" else ["agent:" + t]
    if name.startswith("mcp__"):
        parts = name.split("__")
        return ["mcp:" + parts[1]] if len(parts) > 2 else []
    if name == "Bash":
        return sorted({"cli:" + w for w in SEG.findall(str(inp.get("command") or "")) if w in clis})
    return []


def scan_file(path, clis):
    """[[호출 id, 항목 id, 날짜], ...]"""
    with open(path, encoding="utf-8", errors="replace") as fh:
        return scan_lines(fh, clis)


def scan_lines(lines, clis):
    out = []
    if True:
        for ln in lines:
            tool, slash = '"tool_use"' in ln, "<command-name>" in ln
            if not tool and not slash:
                continue
            try:
                j = json.loads(ln)
            except ValueError:
                continue
            msg = j.get("message") if isinstance(j, dict) else None
            if not isinstance(msg, dict):
                continue
            day = str(j.get("timestamp") or "")[:10]
            content = msg.get("content")
            if tool and msg.get("role") == "assistant" and isinstance(content, list):
                for c in content:
                    if isinstance(c, dict) and c.get("type") == "tool_use" and isinstance(c.get("input"), dict):
                        for k in keys_of(str(c.get("name") or ""), c["input"], clis):
                            out.append([str(c.get("id") or "")[-12:], k, day])
                        sid = str(j.get("sessionId") or "")[:8]
                        for k, info in traces_of(str(c.get("name") or ""), c["input"], sid):
                            info = dict(info, sid=sid)
                            out.append([str(c.get("id") or "")[-12:], k, day, dict(info, cwd=os.path.basename(str(j.get("cwd") or "")))])
            elif slash and msg.get("role") == "user":             # 사용자가 직접 친 /스킬
                text = content if isinstance(content, str) else " ".join(
                    c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text") if isinstance(content, list) else ""
                for name in SLASH.findall(text):
                    out.append([str(j.get("uuid") or "")[-12:], "skill:" + name, day])
    return out


def scan(roots, cache_file, clis, days=30):
    """{"days":.., "files":.., "counts": {항목 id: {"n": 횟수, "last": 마지막 날짜}}, "traces": {항목 id: [흔적, ...]}}
    횟수는 최근 days일만 세고, 만들거나 설치한 흔적은 남아 있는 기록 전체에서 찾는다."""
    clis = sorted(clis)
    cutoff = time.time() - days * 86400
    since = time.strftime("%Y-%m-%d", time.localtime(cutoff))
    try:
        cache = json.loads(Path(cache_file).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cache = {}
    if cache.get("v") != VERSION or cache.get("clis") != clis:
        cache = {"v": VERSION, "clis": clis, "files": {}}
    files, seen, counts, traces, changed = {}, set(), {}, {}, False
    for top in roots:
      for root, _, names in os.walk(str(top)):
        for name in names:
            if not name.endswith(".jsonl"):
                continue
            p = os.path.join(root, name)
            try:
                st = os.stat(p)
            except OSError:
                continue
            old = cache["files"].get(p)
            if old and old["m"] == st.st_mtime and old["s"] == st.st_size:
                files[p] = old
            else:
                try:
                    files[p] = {"m": st.st_mtime, "s": st.st_size, "e": scan_file(p, set(clis))}
                except OSError:
                    continue
                changed = True
    for p in sorted(files):
        for e in files[p]["e"]:
            cid, key, day = e[0], e[1], e[2]
            if cid and (cid, key, len(e)) in seen:               # 이어 하기·분기로 복사된 기록은 한 번만 센다
                continue
            seen.add((cid, key, len(e)))
            if len(e) > 3:
                traces.setdefault(key, []).append(dict(e[3], day=day))
                continue
            if day < since:
                continue
            c = counts.setdefault(key, {"n": 0, "last": ""})
            c["n"] += 1
            c["last"] = max(c["last"], day)
    if changed or set(files) != set(cache["files"]):
        cache["files"] = files
        tmp = str(cache_file) + ".tmp"
        Path(cache_file).parent.mkdir(parents=True, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(cache, fh, ensure_ascii=False)
        os.chmod(tmp, 0o600)
        os.replace(tmp, str(cache_file))
    for v in traces.values():
        v.sort(key=lambda x: x["day"])
    return {"days": days, "files": len(files), "counts": counts, "traces": traces}


def scan_packs(folder, cache_file, progress=None):
    """압축 보관된 기록(*.tar.gz 안의 jsonl)에서 만들거나 설치한 흔적만 찾는다. {항목 id: [흔적, ...]}
    묶음은 한 번 만들어지면 바뀌지 않으므로 묶음별 결과를 캐시에 두고, 새 묶음만 읽는다. 풀어서 디스크에 쓰지 않는다."""
    import tarfile
    try:
        cache = json.loads(Path(cache_file).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cache = {}
    if cache.get("v") != VERSION:
        cache = {"v": VERSION, "packs": {}}
    packs = {}
    names = sorted(str(p) for p in Path(folder).glob("*.tar.gz")) if Path(folder).is_dir() else []
    for i, p in enumerate(names):
        st = os.stat(p)
        old = cache["packs"].get(p)
        if old and old["m"] == st.st_mtime and old["s"] == st.st_size:
            packs[p] = old
            continue
        if progress:
            progress(i, len(names))
        found = []
        try:
            with tarfile.open(p, "r|gz") as tar:                 # 앞에서부터 흘려 읽는다
                for m in tar:
                    base = os.path.basename(m.name)
                    if not m.isfile() or not base.endswith(".jsonl") or base.startswith("._"):
                        continue
                    fh = tar.extractfile(m)
                    if fh is None:
                        continue
                    lines = (b.decode("utf-8", "replace") for b in fh if b'"tool_use"' in b)
                    found += [e for e in scan_lines(lines, set()) if len(e) > 3]
        except (OSError, tarfile.TarError, EOFError):
            continue                                             # 못 읽은 묶음은 캐시에 넣지 않아 다음에 다시 시도한다
        packs[p] = {"m": st.st_mtime, "s": st.st_size, "e": found}
        cache["packs"] = dict(cache["packs"], **{p: packs[p]})
        tmp = str(cache_file) + ".tmp"
        Path(cache_file).parent.mkdir(parents=True, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as out:
            json.dump(cache, out, ensure_ascii=False)
        os.chmod(tmp, 0o600)
        os.replace(tmp, str(cache_file))
    traces, seen = {}, set()
    for p in sorted(packs):
        for cid, key, day, info in packs[p]["e"]:
            if cid and (cid, key) in seen:
                continue
            seen.add((cid, key))
            traces.setdefault(key, []).append(dict(info, day=day))
    return traces
