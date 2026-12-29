"""End-to-end cmux reply checks with a fake CLI, a temporary HOME and no live terminal."""
import fcntl
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "watchdog" / "agent_watchdog.py"
SUP, TARGET = "term_" + "a" * 32, "term_" + "b" * 32
OWNER = "11111111-1111-4111-8111-111111111111"
SESSION = "22222222-2222-4222-8222-222222222222"
BODY = "Verify the second item again."
FAKE = r'''#!/usr/bin/env python3
import fcntl, json, signal, sys
from pathlib import Path
root = Path.home()
scene = json.loads((root / "scene").read_text())
args = sys.argv[1:]
def blocked(*_):
    (root / "locked").touch()
    sys.exit(4)
signal.signal(signal.SIGALRM, blocked)
for lock in root.glob(".local/state/*/leases.lock"):
    with lock.open("a") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            # A timer can finish a concurrent write. A caller waiting for this child cannot.
            print("registry busy", file=sys.stderr, flush=True)
            signal.alarm(1)
            fcntl.flock(fh, fcntl.LOCK_EX)
            signal.alarm(0)
if args == ["--json", "session", "current", "snapshot"]:
    print(json.dumps(scene["snapshot"]))
elif args[1:2] == ["terminal"] and args[3:5] == ["screen", "read"]:
    print(json.dumps(scene["screen"]))
elif args == ["--json", "terminal", scene["target"], "send", "--text", "-", "--wait", "none"]:
    with (root / "sent").open("a") as out:
        print(json.dumps(sys.stdin.read()), file=out)
    print(json.dumps(dict(sent=True, terminal=scene["receipt"])))
else:
    (root / "unexpected").write_text(str(args))
    sys.exit(3)
'''


class TestCmuxReply(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        fake = self.home / "mock-cmux"
        fake.write_text(FAKE)
        fake.chmod(0o700)
        self.env = dict(PATH=os.environ["PATH"], HOME=tmp.name, CMUX_TUI_CLI=str(fake),
                        CMUX_TUI_TERMINAL_ID=SUP, CODEX_THREAD_ID=OWNER, AGENT_WATCHDOG_NO_OS_NOTIFY="1")
        now = int(time.time() * 1000) - 5000
        self.status = dict(app="antigravity", state="done", updated_seq="12", updated_at_ms=str(now))
        self.extra = dict(program_status=[self.status], last_input=dict(at_ms=str(now - 3000)))
        self.agent = dict(terminal_id=TARGET, state="idle", extra=dict(agent="antigravity", agent_session_id=SESSION))
        self.screen = dict(text="\n".join(["Result", "────", ">", "────", "● Swarm(job)  Done · 2 posts · alt+s board",
                                          "Gemini CLI │ ctx █░ 25%", "cwd ~/work │ no git │ id " + SESSION]),
                           cursor_visible=True, cursor_row=2, cursor_col=2)
        snap = dict(workspaces=[dict(id="ws_a", name="demo")],
                    screens=[dict(id="screen_a", workspace_id="ws_a")],
                    panes=[dict(id="pane_a", screen_id="screen_a")],
                    tabs=[dict(id="tab_a", content_id=SUP, pane_id="pane_a", name="review"),
                          dict(id="tab_b", content_id=TARGET, pane_id="pane_a", name="work")],
                    terminals=[dict(id=SUP, tab_id="tab_a", lifecycle="running"),
                               dict(id=TARGET, tab_id="tab_b", lifecycle="running", extra=self.extra)],
                    agents=[dict(terminal_id=SUP, state="working", extra=dict(agent="codex", agent_session_id=OWNER)),
                            self.agent])
        self.scene = dict(snapshot=snap, screen=self.screen, target=TARGET, receipt=TARGET)
        self.save()
        self.addCleanup(self.cli, "stop", "--all")

    def save(self):
        (self.home / "scene").write_text(json.dumps(self.scene))

    def cli(self, *args, body="", env=None):
        return subprocess.run([sys.executable, "-I", str(SCRIPT), *args], env=env or self.env,
                              text=True, input=body, capture_output=True, timeout=12)

    def lease(self, *flags):
        added = self.cli("add", "--tab", "tab_b", "--ttl", "90", *flags)
        self.assertEqual(added.returncode, 0, added.stderr)
        return json.loads(self.cli("list", "--json").stdout)[0]["id"]

    def reply(self, lid, token=None, sid=SESSION, env=None):
        args = ["cmux-reply", "--id", lid, "--target", TARGET, "--session", sid]
        return self.cli(*args, *(["--turn", token] if token else []), body=BODY, env=env)

    def token(self, lid):
        res = self.reply(lid)
        self.assertEqual(res.returncode, 0, res.stderr)
        return json.loads(res.stdout)["turn"]

    def test_registry_probe_distinguishes_a_writer_from_a_blocked_caller(self):
        lock = self.home / ".local/state/fixture/leases.lock"
        lock.parent.mkdir(parents=True)
        cmd = [self.env["CMUX_TUI_CLI"], "--json", "session", "current", "snapshot"]
        for release in (True, False):
            with lock.open("a") as fh:
                fcntl.flock(fh, fcntl.LOCK_EX)
                with subprocess.Popen(cmd, env=self.env, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, text=True) as child:
                    self.assertEqual(child.stderr.readline().strip(), "registry busy")
                    if release:
                        fcntl.flock(fh, fcntl.LOCK_UN)
                    child.communicate(timeout=5)
                    self.assertEqual(child.returncode, 0 if release else 4)
                    self.assertEqual((self.home / "locked").exists(), not release)

    def test_opt_in_binding_and_revocation(self):
        lid = self.lease()
        self.assertNotEqual(self.reply(lid).returncode, 0)
        self.assertEqual(self.lease("--allow-reply"), lid)
        token = self.token(lid)
        self.assertNotEqual(self.reply(lid, token, sid=OWNER).returncode, 0)
        self.assertNotEqual(self.reply(lid, token, env=dict(self.env, CODEX_THREAD_ID=SESSION)).returncode, 0)
        self.assertEqual(self.lease(), lid)
        self.assertNotEqual(self.reply(lid, token).returncode, 0)
        self.assertFalse((self.home / "sent").exists())

    def test_no_reply_to_supervisor_using_an_inbox_alias(self):
        lid = self.lease("--allow-reply")
        token = self.token(lid)
        r = self.cli("add", "--backend", "inbox", "--supervisor", "inbox:" + SESSION,
                     "--claude-session", "33333333-2222-4222-8222-222222222222", "--ttl", "90")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotEqual(self.reply(lid, token).returncode, 0)
        self.assertFalse((self.home / "sent").exists())

    def test_draft_busy_and_stale_turn(self):
        lid = self.lease("--allow-reply")
        token = self.token(lid)
        text = self.screen["text"]
        for draft in ["> save this", ">\nhidden", "> [Image 1]", ">\n────\n● Agent(task)  Editing · 10m"]:
            self.screen["text"] = text.replace("\n>\n", "\n" + draft + "\n")
            self.save()
            self.assertNotEqual(self.reply(lid, token).returncode, 0, draft)
        self.screen["text"] = text.replace(SESSION, OWNER)
        self.save()
        self.assertNotEqual(self.reply(lid, token).returncode, 0)
        self.screen["text"] = text
        self.agent["state"] = "working"
        self.save()
        self.assertNotEqual(self.reply(lid, token).returncode, 0)
        self.agent["state"] = "idle"
        self.status["updated_seq"] = "13"
        self.save()
        self.assertNotEqual(self.reply(lid, token).returncode, 0)
        self.assertFalse((self.home / "sent").exists())

    def test_race_ambiguous_receipt_and_next_turn(self):
        lid = self.lease("--allow-reply")
        token = self.token(lid)
        self.assertFalse((self.home / "sent").exists())
        self.scene["receipt"] = SUP
        self.save()
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: self.reply(lid, token), range(2)))
        self.assertTrue(all(r.returncode for r in results))
        self.assertIn("ambiguous", "".join(r.stderr for r in results))
        self.assertEqual(len((self.home / "sent").read_text().splitlines()), 1)
        self.cli("stop", "--id", lid)
        lid = self.lease("--allow-reply")
        self.assertNotEqual(self.reply(lid).returncode, 0)
        self.extra["last_input"]["at_ms"] = str(int(self.status["updated_at_ms"]) + 10)
        self.status.update(updated_seq="14", updated_at_ms=str(int(self.status["updated_at_ms"]) + 500))
        self.scene["receipt"] = TARGET
        self.save()
        self.assertIn("submitted", self.reply(lid, self.token(lid)).stdout)
        self.assertEqual(len((self.home / "sent").read_text().splitlines()), 2)
        for f in (self.home / ".local/state").rglob("*"):
            if f.is_file() and f.suffix in (".json", ".log"):
                self.assertNotIn(BODY, f.read_text())
        self.assertFalse((self.home / "unexpected").exists())
        self.assertFalse((self.home / "locked").exists())


if __name__ == "__main__":
    unittest.main()
