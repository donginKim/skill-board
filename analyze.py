"""기존 설정의 흐름을 정적으로 분석한다.

스킬·에이전트·CLAUDE.md·훅 파일을 읽어, 문서 안에 글자로 적힌 참조(에이전트, 스킬, MCP 서버, CLI)와
단계 구조(제목·번호 목록)를 뽑아 노드와 선으로 돌려준다. LLM을 쓰지 않으며 파일을 고치지 않는다.
문서에 적히지 않고 Claude가 실행 중에 고르는 도구는 잡지 못한다.
"""
import json
import os
import re
import shutil
from pathlib import Path

BUILTIN_AGENTS = ["general-purpose", "Explore", "Plan"]
SHELL_LANGS = {"", "bash", "sh", "zsh", "shell", "console", "shellsession", "fish"}
# 어디에나 나오는 셸 기본 명령은 흐름을 보는 데 도움이 안 되어 뺀다
NOISE = set("""cd echo if then else elif fi for do done while until test true false cat ls mkdir rm cp mv export set
source printf read sleep exit return grep egrep fgrep sed awk head tail sort uniq wc tr cut tee xargs find date touch
chmod chown which env local kill wait time basename dirname pwd open import case esac function eval exec trap command
type unset alias in sudo timeout nohup less more diff ln stat file du df ps id whoami uname tar zip unzip gzip sh bash
zsh python python3 node npx npm pip pip3 uv make man clear yes seq expr let declare readonly shift getopts mktemp
install say rg jq curl wget git as at last link reset screen size split top units users what write audit shutdown
who look script test more yes from to the a an is it on off run start stop new get put view""".split())
# 위 목록에 있더라도 흐름상 의미가 커서 보여 줄 명령
KEEP = {"codex", "gemini", "agy", "claude", "gh", "docker", "psql", "mysql", "mongosh", "ffmpeg", "yt-dlp",
        "graphify", "npx", "uv"}
TEXT_EXT = {".md", ".py", ".sh", ".js", ".mjs", ".ts", ".txt", ".yaml", ".yml", ".toml"}
STEP_RE = re.compile(r"^(?:(?:step|phase|stage|part|단계)\s*\d+|\d+(?:\.\d+)?\s*(?:단계|[.)\-—:]|$)|\d+\s*단계)", re.I)
_which = {}


def which(cmd):
    if cmd not in _which:
        _which[cmd] = shutil.which(cmd) is not None
    return _which[cmd]


def read(path, limit=300000):
    try:
        return Path(path).read_bytes()[:limit].decode("utf-8", errors="replace")
    except OSError:
        return ""


def frontmatter(text):
    lines = text.split("\n")
    if not lines or lines[0].rstrip() != "---":
        return {}, text
    for i in range(1, len(lines)):
        if lines[i].rstrip() == "---":
            fm = {}
            for ln in lines[1:i]:
                m = re.match(r"^([A-Za-z_-]+):\s*(.*)$", ln)
                if m:
                    v = m.group(2).strip()
                    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                        v = v[1:-1]
                    fm[m.group(1)] = v
            return fm, "\n".join(lines[i + 1:])
    return {}, text


L = r"(?<![A-Za-z0-9_/.-])"        # 이름 앞 경계. 한글 조사가 붙어도 잡히도록 ASCII 글자만 본다
R = r"(?![A-Za-z0-9_-])"           # 이름 뒤 경계


def bound(name):
    return L + re.escape(name) + R


class Refs(object):
    """알려진 이름 목록을 가지고 글에서 참조를 찾는다."""

    def __init__(self, agents, skills, servers):
        self.agents, self.skills, self.servers = agents, skills, servers

    def find(self, text, self_id=None, cli="md"):
        """cli: "md"는 코드 블록·인라인 코드에서, "sh"는 글 전체를 셸로 보고, None이면 CLI를 찾지 않는다."""
        out = set()
        for m in re.finditer(r"mcp__([A-Za-z0-9](?:[A-Za-z0-9.-]|_(?!_))*)__(?=[A-Za-z0-9*])", text):
            out.add("mcp:" + m.group(1))
        for s in self.servers:
            if re.search(bound(s), text):
                out.add("mcp:" + s)
        for a in self.agents:
            if "-" in a:                                   # 하이픈이 든 이름은 일반 단어와 겹칠 일이 적다
                pat = bound(a)
            else:                                          # reviewer 같은 일반 단어는 문맥이 있을 때만 잡는다
                e = re.escape(a)
                pat = (r"`%s`|subagent_type\W{0,6}%s%s|@%s%s|%s%s\s*(?:에이전트|서브에이전트|agent|subagent)"
                       r"|(?<=[가-힣]\s)%s%s|%s%s(?=[가-힣,])" % (e, e, R, e, R, L, e, e, R, L, e))
            if re.search(pat, text):
                out.add("agent:" + a)
        for a in BUILTIN_AGENTS:
            if re.search(r"subagent_type\W{0,6}%s%s" % (re.escape(a), R), text) or (a == "general-purpose" and re.search(bound(a), text)):
                out.add("agent:" + a)
        for s in self.skills:
            e = re.escape(s)
            pat = r"%s/%s(?![A-Za-z0-9_/.:-])|skill\W{1,4}%s%s|%s%s\s*(?:스킬|skill)" % (L, e, e, R, L, e)
            if "-" in s or ":" in s or not s.isascii():   # docs·pdf 같은 일반 단어 이름은 위의 명시적 표기만 인정한다
                pat += "|`%s`|%s" % (e, bound(s))
            if re.search(pat, text, re.I if s.isascii() else 0):
                out.add("skill:" + s)
        if cli:
            out |= set("cli:" + c for c in commands(text, cli == "sh"))
        out.discard(self_id)
        return out


def commands(text, shell=False):
    """실제 설치된 실행 파일 이름을 찾는다. (명령 조각, 확실한 셸 문맥인지) 를 모아 첫 단어를 본다."""
    found = set()
    chunks = []
    if shell:
        chunks.append((text, True))
    else:
        lang, buf, infence = "", [], False
        for ln in text.split("\n"):
            m = re.match(r"^\s*(`{3,}|~{3,})\s*([\w+-]*)", ln)
            if m:
                if infence:
                    if lang in SHELL_LANGS:
                        chunks.append(("\n".join(buf), lang != ""))
                    infence, buf = False, []
                else:
                    infence, lang = True, m.group(2).lower()
                continue
            if infence:
                buf.append(ln)
            else:
                for span in re.findall(r"`([^`\n]{2,200})`", ln):
                    chunks.append((span, False))
    for chunk, sure in chunks:
        for part in re.split(r"\n|&&|\|\||;|\||\$\(", chunk):
            toks = part.strip().split()
            while toks and (toks[0] in ("$", "sudo", "time", "nohup", "!") or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", toks[0])
                            or (toks[0] == "timeout" and len(toks) > 2)):
                toks = toks[2:] if toks[0] == "timeout" else toks[1:]
            if not toks:
                continue
            t = toks[0]
            if not re.match(r"^[a-z][a-z0-9._-]{1,30}$", t) or t in NOISE:
                continue
            # 언어 표시가 없는 블록과 인라인 코드는 영어 단어일 수 있어, 옵션(-x)이 붙은 경우만 명령으로 본다
            looks = sure or any(x.startswith("-") for x in toks[1:])
            if (t in KEEP and (looks or len(toks) > 1 or sure)) or (looks and which(t)):
                found.add(t)
    return found


def stages(body, refs, self_id):
    """(근거 종류, 단계 목록). 단계마다 그 구간에서 찾은 참조를 붙인다.
    근거 종류: "steps"=Step N·N단계 같은 제목, "list"=번호 목록(순서가 아니라 항목 나열일 수 있음), "sections"=제목 구성."""
    lines = body.split("\n")
    heads, items, infence = [], [], False
    for i, ln in enumerate(lines):
        if re.match(r"^\s*(`{3,}|~{3,})", ln):
            infence = not infence
            continue
        if infence:
            continue
        m = re.match(r"^(#{1,4})\s+(.+?)\s*#*$", ln)
        if m:
            heads.append((len(m.group(1)), m.group(2).strip(), i))
            continue
        m = re.match(r"^(\d+)[.)]\s+(.+)$", ln)
        if m:
            items.append((int(m.group(1)), m.group(2).strip(), i))

    def clean(t):
        return re.sub(r"[*_`]", "", t)[:70]

    def section(start, level):
        for lv, _, i in heads:
            if i > start and lv <= level:
                return i
        return len(lines)

    def build(marks, mode):
        out = []
        for title, a, b in marks[:40]:
            found = refs.find("\n".join(lines[a:b]), self_id)
            out.append({"title": clean(title), "refs": sorted(found)})
        return mode, out

    by_level = {}
    for lv, title, i in heads:
        if STEP_RE.match(clean(title)):
            by_level.setdefault(lv, []).append((title, i))
    best = max(by_level.items(), key=lambda kv: len(kv[1])) if by_level else None
    if best and len(best[1]) >= 2:
        return build([(t, i, section(i, best[0])) for t, i in best[1]], "steps")
    run = []
    for k, (n, title, i) in enumerate(items):          # 1부터 이어지는 가장 긴 번호 목록
        if n == 1:
            cur = [(title, i)]
            for n2, t2, i2 in items[k + 1:]:
                if n2 == len(cur) + 1:
                    cur.append((t2, i2))
                elif n2 == 1:
                    break
            if len(cur) > len(run):
                run = cur
    if len(run) >= 3:
        ends = [i for _, i in run[1:]] + [section(run[-1][1], 9)]
        return build([(t, i, e) for (t, i), e in zip(run, ends)], "list")
    level = 2 if any(lv == 2 for lv, _, _ in heads) else (min(lv for lv, _, _ in heads) if heads else 0)
    secs = [(t, i, section(i, lv)) for lv, t, i in heads if lv == level]
    return build(secs, "sections") if len(secs) >= 2 else ("sections", [])


def extra_text(folder, skip):
    """스킬 폴더의 부속 파일 내용을 ({"md":..,"sh":..,"code":..}, 파일 수) 로 돌려준다(용량 제한)."""
    total, count = 0, 0
    parts = {"md": [], "sh": [], "code": []}
    for root, dirs, files in os.walk(str(folder), followlinks=True):
        dirs[:] = [d for d in dirs if d not in ("node_modules", ".git", "__pycache__", "dist", "build")]
        for f in files:
            count += 1
            p = Path(root) / f
            ext = p.suffix.lower()
            if p == skip or ext not in TEXT_EXT or total > 1500000 or count > 400:
                continue
            t = read(p, 150000)
            total += len(t)
            parts["md" if ext in (".md", ".txt") else "sh" if ext == ".sh" else "code"].append(t)
    return dict((k, "\n".join(v)) for k, v in parts.items()), count


def skill_dirs(claude):
    """(폴더, 표시 이름 접두사, 출처) 목록."""
    out = []
    base = claude / "skills"
    if base.is_dir():
        for d in sorted(base.iterdir()):
            if (d / "SKILL.md").is_file():
                out.append((d, "", "사용자"))
        for bucket in sorted((base / "synced").glob("*")) if (base / "synced").is_dir() else []:
            for d in sorted(bucket.iterdir()) if bucket.is_dir() else []:
                if (d / "SKILL.md").is_file():
                    out.append((d, "", "동기화"))
    try:
        plugins = json.loads(read(claude / "plugins" / "installed_plugins.json")).get("plugins", {})
    except ValueError:
        plugins = {}
    for key, installs in plugins.items():
        for inst in installs if isinstance(installs, list) else []:
            root = Path(str(inst.get("installPath", "")))
            for d in sorted((root / "skills").glob("*")) if (root / "skills").is_dir() else []:
                if (d / "SKILL.md").is_file():
                    out.append((d, key.split("@")[0] + ":", "플러그인"))
    return out


def analyze(claude, claude_json, parked):
    claude = Path(claude)
    try:
        registered = (json.loads(read(claude_json, 20000000)).get("mcpServers") or {}).keys()
    except ValueError:
        registered = []
    servers = {n: "사용자 범위" for n in registered}
    for n in parked:
        servers.setdefault(n, "꺼짐(보관)")

    skills = []
    for d, prefix, origin in skill_dirs(claude):
        text = read(d / "SKILL.md")
        fm, body = frontmatter(text)
        skills.append({"dir": d, "name": prefix + (fm.get("name") or d.name), "origin": origin, "fm": fm, "body": body, "text": text})
    agents = []
    for f in sorted((claude / "agents").rglob("*.md")) if (claude / "agents").is_dir() else []:
        text = read(f)
        fm, body = frontmatter(text)
        if fm:
            agents.append({"name": fm.get("name") or f.stem, "fm": fm, "body": body, "text": text})

    refs = Refs([a["name"] for a in agents], [s["name"] for s in skills], list(servers))
    nodes, edges = {}, {}

    def node(nid, **kw):
        nodes[nid] = dict(id=nid, kind=nid.split(":")[0], stages=[], mode=None, **kw)
        return nodes[nid]

    def link(src, found, where):
        for t in found:
            edges.setdefault((src, t), where)

    for s in skills:
        nid = "skill:" + s["name"]
        flow_file = s["dir"] / "flow.json"
        n = node(nid, name=s["name"], origin=s["origin"], desc=s["fm"].get("description", "")[:300],
                 tools=s["fm"].get("allowed-tools", ""), model=s["fm"].get("model", ""))
        flow = None
        if flow_file.is_file():
            try:
                flow = json.loads(read(flow_file))
            except ValueError:
                flow = None
        if flow and isinstance(flow.get("stages"), list):            # 보드가 만든 플로우는 원본에서 정확히 읽는다
            n["origin"], n["mode"] = "보드 플로우", "flow"
            for i, st in enumerate(flow["stages"], 1):
                found = set()
                for step in st:
                    kind = {"agent": "agent", "skill": "skill", "external": "cli"}.get(step.get("kind"))
                    if kind:
                        found.add("%s:%s" % (kind, step.get("ref")))
                    elif step.get("model"):
                        found.add("agent:general-purpose")
                n["stages"].append({"title": "%d단계" % i + (" (동시에 %d개)" % len(st) if len(st) > 1 else ""), "refs": sorted(found)})
                link(nid, found, "플로우")
            n["files"] = 2
            continue
        n["mode"], n["stages"] = stages(s["body"], refs, nid)
        link(nid, refs.find(s["body"] + "\n" + s["fm"].get("allowed-tools", ""), nid), "본문")
        extra, n["files"] = extra_text(s["dir"], s["dir"] / "SKILL.md")
        link(nid, refs.find(extra["md"], nid) | refs.find(extra["sh"], nid, "sh") | refs.find(extra["code"], nid, None), "부속 파일")

    for a in agents:
        nid = "agent:" + a["name"]
        n = node(nid, name=a["name"], origin="사용자", desc=a["fm"].get("description", "")[:300],
                 tools=a["fm"].get("tools", ""), model=a["fm"].get("model", ""))
        n["mode"], n["stages"] = stages(a["body"], refs, nid)
        link(nid, refs.find(a["body"] + "\n" + " ".join(a["fm"].get(k, "") for k in ("tools", "skills", "mcpServers")), nid), "본문")

    md = read(claude / "CLAUDE.md")
    if md:
        n = node("source:CLAUDE.md", name="CLAUDE.md (전역 규칙)", origin="규칙", desc="모든 세션에 적용되는 사용자 지시")
        n["mode"], n["stages"] = stages(md, refs, None)
        link("source:CLAUDE.md", refs.find(md), "본문")

    try:
        hooks = json.loads(read(claude / "settings.json")).get("hooks") or {}
    except ValueError:
        hooks = {}
    for event, groups in hooks.items():
        n = node("hook:" + event, name=event, origin="훅", desc="이 시점에 자동으로 실행되는 명령")
        n["mode"] = "hooks"
        for g in groups if isinstance(groups, list) else []:
            for h in g.get("hooks") or []:
                toks = [t.strip("\"'") for t in str(h.get("command", "")).split()]
                script = next((os.path.basename(t) for t in toks if re.search(r"\.(sh|js|mjs|py|ts)$", t)), "")
                first = os.path.basename(toks[0]) if toks else h.get("type", "")
                # 명령 전체에는 토큰이 들어 있을 수 있어 실행 파일과 스크립트 이름만 보여 준다
                n["stages"].append({"title": "%s → %s" % (g.get("matcher") or "모든 경우", " · ".join(x for x in (first, script) if x)), "refs": []})

    for (src, dst) in list(edges):                      # 참조된 대상 중 아직 노드가 없는 것
        if dst in nodes:
            continue
        kind, name = dst.split(":", 1)
        if kind == "mcp":
            node(dst, name=name, origin=servers.get(name, "등록 목록에 없음"), desc="")
        elif kind == "cli":
            node(dst, name=name, origin="설치됨" if which(name) else "미설치", desc="")
        elif kind == "agent":
            node(dst, name=name, origin="기본 제공" if name in BUILTIN_AGENTS else "찾지 못함", desc="")
        elif kind == "skill":
            node(dst, name=name, origin="찾지 못함", desc="")
    for name, origin in servers.items():
        if "mcp:" + name not in nodes:
            node("mcp:" + name, name=name, origin=origin, desc="")

    return {"nodes": sorted(nodes.values(), key=lambda n: (n["kind"], n["origin"], n["name"].lower())),
            "edges": [{"from": a, "to": b, "where": w} for (a, b), w in sorted(edges.items())]}
