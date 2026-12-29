"""보드 서버 자동 테스트. 임시 폴더를 설정 폴더로 삼아 서버를 띄우므로 실제 ~/.claude 는 건드리지 않는다.

    python3 -m unittest discover -s tests -v
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class BoardBase(unittest.TestCase):
    """테스트마다 새 임시 설정 폴더와 새 서버를 쓴다."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="board-test-"))
        self.claude = self.home / ".claude"
        (self.claude / "skills" / "demo").mkdir(parents=True)
        (self.claude / "skills" / "demo" / "SKILL.md").write_text("---\nname: demo\ndescription: 시험용 스킬\n---\n\n본문\n", encoding="utf-8")
        (self.claude / "agents").mkdir()
        (self.claude / "agents" / "helper.md").write_text("---\nname: helper\ndescription: 시험용 에이전트\nmodel: sonnet\n---\n\n본문\n", encoding="utf-8")
        self.settings = self.claude / "settings.json"
        self.settings.write_text(json.dumps({"theme": "dark"}), encoding="utf-8")
        self.cjson = self.home / "claude.json"
        self.cjson.write_text(json.dumps({"mcpServers": {"local-one": {"command": "true", "args": []}},
                                          "claudeAiMcpEverConnected": ["claude.ai Demo"],
                                          "mcpNeedsAuthNoticed": ["plugin:demo:srv"]}), encoding="utf-8")
        self.proc = None
        self.start()

    def tearDown(self):
        self.stop()
        shutil.rmtree(self.home, ignore_errors=True)

    def start(self):
        self.port = free_port()
        env = {"HOME": str(self.home), "PATH": os.environ.get("PATH", ""), "BOARD_CLAUDE_DIR": str(self.claude),
               "BOARD_CLAUDE_JSON": str(self.cjson), "BOARD_PORT": str(self.port), "BOARD_NO_TRANSLATE": "1", "LANG": "en_US.UTF-8"}
        self.proc = subprocess.Popen([sys.executable, "-u", str(ROOT / "server.py")], env=env,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        token_file = self.claude / "board" / "token"
        for _ in range(100):
            if token_file.is_file():
                self.token = token_file.read_text().strip()
                if self.call("GET", "/api/ping")[0] == 200:
                    return
            time.sleep(0.1)
        self.fail("서버가 뜨지 않았습니다")

    def stop(self):
        if self.proc:
            self.proc.terminate()
            self.proc.wait(timeout=10)
            self.proc = None

    def call(self, method, path, body=None, token=True, headers=None):
        h = {"Host": "127.0.0.1:%d" % self.port}
        if token:
            h["X-Board-Token"] = self.token if token is True else token
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            h["Content-Type"] = "application/json"
        h.update(headers or {})
        req = urllib.request.Request("http://127.0.0.1:%d%s" % (self.port, path), data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                raw, code = r.read(), r.status
        except urllib.error.HTTPError as e:
            raw, code = e.read(), e.code
        except OSError:
            return 0, None
        try:
            return code, json.loads(raw.decode("utf-8"))
        except ValueError:
            return code, raw.decode("utf-8", "replace")

    def post(self, path, body, **kw):
        return self.call("POST", path, body, **kw)

    def read_settings(self):
        return json.loads(self.settings.read_text(encoding="utf-8"))

class Board(BoardBase):
    # ---------- 접근 제한 ----------
    def test_page_needs_key(self):
        self.assertEqual(self.call("GET", "/", token=False)[0], 403)
        self.assertEqual(self.call("GET", "/?k=wrong", token=False)[0], 403)
        code, html = self.call("GET", "/?k=" + self.token, token=False)
        self.assertEqual(code, 200)
        self.assertIn("<html", html.lower())

    def test_api_needs_token(self):
        self.assertEqual(self.call("GET", "/api/state", token=False)[0], 403)
        self.assertEqual(self.call("GET", "/api/state", token="x" * 32)[0], 403)
        self.assertEqual(self.post("/api/skill", {"name": "demo", "enabled": False}, token=False)[0], 403)
        self.assertNotIn("skillOverrides", self.read_settings())

    def test_other_origin_and_host_refused(self):
        self.assertEqual(self.post("/api/skill", {"name": "demo", "enabled": False}, headers={"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(self.call("GET", "/api/state", headers={"Host": "evil.example"})[0], 403)
        self.assertNotIn("skillOverrides", self.read_settings())

    def test_unknown_path(self):
        self.assertEqual(self.call("GET", "/api/nope")[0], 404)
        self.assertEqual(self.post("/api/nope", {})[0], 404)

    def test_token_survives_restart(self):
        before = self.token
        self.stop()
        self.start()
        self.assertEqual(self.token, before)
        self.assertEqual((self.claude / "board" / "token").stat().st_mode & 0o777, 0o600)

    # ---------- 상태 ----------
    def test_state_lists_everything(self):
        code, s = self.call("GET", "/api/state")
        self.assertEqual(code, 200)
        self.assertEqual([x["name"] for x in s["skills"]], ["demo"])
        self.assertTrue(s["skills"][0]["enabled"])
        self.assertEqual([(a["name"], a["model"]) for a in s["agents"]], [("helper", "sonnet")])
        self.assertEqual([(m["name"], m["enabled"]) for m in s["mcp"]], [("local-one", True)])
        other = {m["real"]: m for m in s["mcpOther"] if m.get("canBlock")}
        self.assertEqual(other["claude.ai Demo"]["group"], "connector")
        self.assertEqual(other["plugin:demo:srv"]["group"], "plugin")

    def test_analysis_runs(self):
        code, a = self.call("GET", "/api/analysis")
        self.assertEqual(code, 200)
        ids = {n["id"] for n in a["nodes"]}
        self.assertIn("skill:demo", ids)
        self.assertIn("agent:helper", ids)

    # ---------- 스킬 ----------
    def test_skill_off_and_on(self):
        code, s = self.post("/api/skill", {"name": "demo", "enabled": False})
        self.assertEqual(code, 200)
        self.assertEqual(self.read_settings()["skillOverrides"], {"demo": "off"})
        self.assertEqual(self.read_settings()["theme"], "dark")                 # 다른 설정은 그대로
        self.assertTrue(list((self.claude / "board" / "backups").iterdir()))   # 고치기 전 사본
        self.assertEqual(self.post("/api/skill", {"name": "demo", "enabled": True})[0], 200)
        self.assertEqual(self.read_settings().get("skillOverrides", {}), {})

    def test_skill_restores_previous_override(self):
        self.settings.write_text(json.dumps({"skillOverrides": {"demo": "name-only"}}), encoding="utf-8")
        self.post("/api/skill", {"name": "demo", "enabled": False})
        self.assertEqual(self.read_settings()["skillOverrides"]["demo"], "off")
        self.post("/api/skill", {"name": "demo", "enabled": True})
        self.assertEqual(self.read_settings()["skillOverrides"]["demo"], "name-only")

    def test_unknown_skill_refused(self):
        code, r = self.post("/api/skill", {"name": "없는스킬", "enabled": False})
        self.assertEqual(code, 400)
        self.assertNotIn("skillOverrides", self.read_settings())

    # ---------- 에이전트 ----------
    def test_agent_model(self):
        self.assertEqual(self.post("/api/agent", {"name": "helper", "model": "opus"})[0], 200)
        text = (self.claude / "agents" / "helper.md").read_text(encoding="utf-8")
        self.assertIn("model: opus", text)
        self.assertIn("description: 시험용 에이전트", text)
        self.assertTrue(text.rstrip().endswith("본문"))

    def test_agent_bad_input_refused(self):
        before = (self.claude / "agents" / "helper.md").read_text(encoding="utf-8")
        self.assertEqual(self.post("/api/agent", {"name": "helper", "model": "opus; rm -rf ~"})[0], 400)
        self.assertEqual(self.post("/api/agent", {"name": "nobody", "model": "opus"})[0], 400)
        self.assertEqual((self.claude / "agents" / "helper.md").read_text(encoding="utf-8"), before)

    # ---------- MCP ----------
    def test_block_connector_and_plugin(self):
        self.settings.write_text(json.dumps({"deniedMcpServers": [{"serverUrl": "https://keep.example/*"}]}), encoding="utf-8")
        self.assertEqual(self.post("/api/mcp/block", {"name": "claude.ai Demo", "blocked": True})[0], 200)
        self.assertEqual(self.post("/api/mcp/block", {"name": "claude.ai Demo", "blocked": True})[0], 200)   # 두 번 눌러도 한 줄
        code, s = self.post("/api/mcp/block", {"name": "plugin:demo:srv", "blocked": True})
        self.assertEqual(self.read_settings()["deniedMcpServers"],
                         [{"serverUrl": "https://keep.example/*"}, {"serverName": "claude.ai Demo"}, {"serverName": "plugin:demo:srv"}])
        self.assertTrue(all(m["blocked"] for m in s["state"]["mcpOther"] if m.get("canBlock")) if "state" in s else
                        all(m["blocked"] for m in s["mcpOther"] if m.get("canBlock")))
        self.post("/api/mcp/block", {"name": "claude.ai Demo", "blocked": False})
        self.post("/api/mcp/block", {"name": "plugin:demo:srv", "blocked": False})
        self.assertEqual(self.read_settings()["deniedMcpServers"], [{"serverUrl": "https://keep.example/*"}])   # 남이 넣은 줄은 그대로

    def test_block_removes_empty_list(self):
        self.post("/api/mcp/block", {"name": "claude.ai Demo", "blocked": True})
        self.post("/api/mcp/block", {"name": "claude.ai Demo", "blocked": False})
        self.assertNotIn("deniedMcpServers", self.read_settings())

    def test_block_refuses_other_kinds(self):
        for name in ("아무거나", "computer-use", "local-one", ""):
            self.assertEqual(self.post("/api/mcp/block", {"name": name, "blocked": True})[0], 400, name)
        self.assertNotIn("deniedMcpServers", self.read_settings())

    def test_user_mcp_not_touched_under_test_config(self):
        """claude 명령은 실제 ~/.claude.json 을 고치므로, 다른 설정 경로로 띄운 보드는 거부해야 한다."""
        before = self.cjson.read_text(encoding="utf-8")
        self.assertEqual(self.post("/api/mcp", {"name": "local-one", "enabled": False})[0], 400)
        self.assertEqual(self.cjson.read_text(encoding="utf-8"), before)

    # ---------- 플로우 ----------
    def flow(self, **kw):
        f = {"title": "시험 플로우", "description": "설명", "stages": [
            [{"kind": "agent", "ref": "helper", "model": "haiku", "prompt": "조사한다"}],
            [{"kind": "claude", "prompt": "정리한다"}, {"kind": "skill", "ref": "demo", "prompt": ""}]]}
        f.update(kw)
        return f

    def test_flow_save_export_delete(self):
        code, r = self.post("/api/flow", self.flow())
        self.assertEqual(code, 200, r)
        fid, skill = r["id"], r["skill"]
        skill_md = self.claude / "skills" / skill / "SKILL.md"
        self.assertTrue(skill_md.is_file())
        self.assertIn("helper", skill_md.read_text(encoding="utf-8"))
        code, r = self.post("/api/flow/export", {"id": fid})
        self.assertEqual(code, 200, r)
        js = self.claude / "workflows" / (r["name"] + ".js")
        text = js.read_text(encoding="utf-8")
        self.assertIn("export const meta", text)
        self.assertEqual(self.post("/api/flow/delete", {"id": fid})[0], 200)
        self.assertFalse(skill_md.exists())
        self.assertFalse(js.exists())

    def test_flow_export_never_overwrites_foreign_file(self):
        code, r = self.post("/api/flow", self.flow())
        fid = r["id"]
        name = self.post("/api/flow/export", {"id": fid})[1]["name"]
        js = self.claude / "workflows" / (name + ".js")
        js.write_text("// 사용자가 직접 쓴 파일\n", encoding="utf-8")
        self.assertEqual(self.post("/api/flow/export", {"id": fid})[0], 400)
        self.assertEqual(js.read_text(encoding="utf-8"), "// 사용자가 직접 쓴 파일\n")

    def test_flow_bad_input_refused(self):
        bad = [self.flow(title=""), self.flow(stages=[]),
               self.flow(stages=[[{"kind": "shell", "ref": "x", "prompt": ""}]]),
               self.flow(stages=[[{"kind": "agent", "ref": "../../etc", "prompt": ""}]]),
               self.flow(stages=[[{"kind": "agent", "ref": "helper", "model": "gpt", "prompt": ""}]]),
               self.flow(stages=[[{"kind": "external", "ref": "unknown-ai", "prompt": ""}]])]
        before = sorted(p.name for p in (self.claude / "skills").iterdir())
        for f in bad:
            self.assertEqual(self.post("/api/flow", f)[0], 400, f)
        self.assertEqual(self.post("/api/flow/export", {"id": "../../x"})[0], 400)
        self.assertEqual(sorted(p.name for p in (self.claude / "skills").iterdir()), before)

    def test_does_not_delete_skill_it_did_not_make(self):
        self.assertEqual(self.post("/api/flow/delete", {"id": "demo"})[0], 400)
        self.assertTrue((self.claude / "skills" / "demo" / "SKILL.md").is_file())


class McpList(unittest.TestCase):
    """`claude mcp list` 출력 읽기."""

    SAMPLE = """Checking MCP server health…

claude.ai Slack: https://mcp.slack.com/mcp - ✔ Connected
claude.ai Google Calendar 33a275df: https://calendarmcp.googleapis.com/mcp/v1 - ✔ Connected
claude.ai PlayMCP: https://playmcp.kakao.com/mcp - ! Needs authentication
plugin:exa:exa: https://mcp.exa.ai/mcp (HTTP) - ! Needs authentication
plugin:data:snowflake:  (HTTP) - - Not configured
plugin:product-management:google calendar:  (HTTP) - - Not configured
chrome-devtools: npx -y chrome-devtools-mcp@1.15.0 --autoConnect - - Not checked (folder not trusted; run `claude` here)
claude.ai Spotify: https://example.net/mcp - ⊘ Disabled for this project (re-enable via /mcp)
"""

    def test_parse(self):
        sys.path.insert(0, str(ROOT))
        import mcplist
        got = mcplist.parse(self.SAMPLE)
        self.assertEqual(got, {
            "claude.ai Slack": "연결됨", "claude.ai Google Calendar 33a275df": "연결됨", "claude.ai PlayMCP": "로그인 필요",
            "plugin:exa:exa": "로그인 필요", "plugin:data:snowflake": "설정 안 됨",
            "plugin:product-management:google calendar": "설정 안 됨", "chrome-devtools": "확인 안 함",
            "claude.ai Spotify": "이 폴더에서 꺼짐"})
        self.assertEqual(mcplist.parse("Checking MCP server health…\n\nNo MCP servers configured.\n"), {})
        self.assertEqual([mcplist.group_of(n) for n in ("claude.ai Slack", "plugin:exa:exa", "chrome-devtools", "plugin:x")],
                         ["connector", "plugin", None, None])


class Seen(BoardBase):
    """실제 목록에서 본 서버 이름이 기억돼 있으면, 과거 연결 기록에 없어도 스위치가 붙는다."""

    def setUp(self):
        super().setUp()
        self.stop()
        (self.claude / "board" / "mcp-seen.json").write_text(json.dumps({
            "claude.ai Extra 33a275df": {"status": "연결됨", "at": "2026-01-01"},
            "plugin:data:snowflake": {"status": "설정 안 됨", "at": "2026-01-01"},
            "plugin:old:gone": {"status": "", "at": "2026-01-01"},
            "not-a-connector": {"status": "연결됨", "at": "2026-01-01"}}), encoding="utf-8")
        self.start()

    def test_seen_servers_get_switches(self):
        s = self.call("GET", "/api/state")[1]
        self.assertFalse(s["probing"])                                       # 시험용 설정에서는 실제 목록을 읽지 않는다
        other = {m["real"]: m for m in s["mcpOther"] if m.get("canBlock")}
        self.assertEqual(other["claude.ai Extra 33a275df"]["group"], "connector")
        self.assertIn("설정 안 됨", other["plugin:data:snowflake"]["origin"])
        self.assertIn("plugin:old:gone", other)
        self.assertNotIn("not-a-connector", other)
        self.assertEqual(self.post("/api/mcp/block", {"name": "claude.ai Extra 33a275df", "blocked": True})[0], 200)
        self.assertEqual(self.read_settings()["deniedMcpServers"], [{"serverName": "claude.ai Extra 33a275df"}])


class OpenScript(unittest.TestCase):
    """실행 스크립트. 빈 임시 홈에서 돌리고, 브라우저를 여는 명령은 가짜로 바꾼다."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="board-open-"))
        self.stub = self.home / "stub"
        self.stub.mkdir()
        for name in ("open", "xdg-open"):
            f = self.stub / name
            f.write_text('#!/bin/sh\nprintf "%s" "$1" > "$HOME/opened"\n')
            f.chmod(0o755)
        self.port = free_port()

    def tearDown(self):
        self.run_open("stop")
        shutil.rmtree(self.home, ignore_errors=True)

    def run_open(self, *args):
        env = {"HOME": str(self.home), "PATH": "%s:%s" % (self.stub, os.environ.get("PATH", "")),
               "BOARD_PORT": str(self.port), "BOARD_NO_TRANSLATE": "1"}
        return subprocess.run(["sh", str(ROOT / "scripts" / "open.sh")] + list(args), env=env, capture_output=True, text=True, timeout=60)

    def test_unknown_argument(self):
        r = self.run_open("nope")
        self.assertEqual(r.returncode, 1)

    def test_start_open_stop(self):
        self.assertIn("꺼져", self.run_open("status").stdout)
        r = self.run_open()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        token = (self.home / ".claude" / "board" / "token").read_text().strip()
        self.assertEqual((self.home / "opened").read_text(), "http://127.0.0.1:%d/?k=%s" % (self.port, token))
        self.assertNotIn(token, r.stdout)                                   # 키는 화면에 찍지 않는다
        self.assertIn("실행 중", self.run_open("status").stdout)
        self.assertEqual(self.run_open().returncode, 0)                     # 이미 떠 있으면 그대로 연다
        self.assertIn("껐습니다", self.run_open("stop").stdout)
        self.assertIn("꺼져", self.run_open("status").stdout)


if __name__ == "__main__":
    unittest.main()
