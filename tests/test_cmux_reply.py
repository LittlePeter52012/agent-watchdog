"""End-to-end cmux reply checks with a fake CLI, a temporary HOME and no live terminal."""
import fcntl
import json
import os
import runpy
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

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
    import time
    (root / "receipt-at").write_text(str(time.time()))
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

    def test_codex_wrapped_status_and_drafts(self):
        self.agent["extra"]["agent"] = self.status["app"] = "codex"
        self.screen.update(cursor_row=1, cursor_col=2)
        self.screen["text"] = "Result\n› Ask Codex to do anything"
        self.save()
        lid = self.lease("--allow-reply")
        for lines in [
            ["  GPT-6.3 Astra persistent · Context 56% used · ~/", "  Desktop · " + SESSION + " ·",
             "  258K window", "  ← for agents   ∞ Persistent · ⚠ 3 · f2"],
            ["  GPT-6.3 Astra persistent · Context 45% used · ~/Desktop · " + SESSION[:24],
             "  " + SESSION[24:] + " · 258K window", "  ← for agents | ? for shortcuts"],
        ]:
            prefix = "Result\n› Ask Codex to do anything\n\n"
            self.screen["text"] = prefix + "\n".join(lines)
            self.save()
            self.token(lid)
            self.screen["text"] = self.screen["text"].replace(SESSION[:8], OWNER[:8])
            self.save()
            self.assertNotEqual(self.reply(lid).returncode, 0)
            for tail in [lines + ["  save this"], lines[:1] + ["  1 queued"] + lines[1:],
                         lines[:1] + ["  save my draft"] + lines[1:], lines[:1] + ["  save this later"],
                         ["  Draft"] + lines, lines + ["  [Image 1]"]]:
                self.screen["text"] = prefix + "\n".join(tail)
                self.save()
                self.assertNotEqual(self.reply(lid).returncode, 0)
        self.assertFalse((self.home / "sent").exists())

    def test_working_program_overrides_idle_agent_and_visible_prompt(self):
        with mock.patch.dict(os.environ, self.env, clear=True):
            wd = runpy.run_path(str(SCRIPT))
        self.status.update(app="codex", state="working")
        self.extra.update(last_output={"at_ms": 1000})
        self.agent["extra"]["agent"] = "codex"
        topo = wd["Topology"](self.scene["snapshot"])
        sup = dict(terminal=TARGET, tab="tab_b")
        target = dict(id=TARGET, kind="terminal")
        screen = dict(self.screen, text="Result\n\n› Ask Codex to do anything")
        def cmux(*args, **kw):
            if args[1:3] == ("agent", "list"):
                return 0, json.dumps([self.agent]), ""
            if "screen" in args:
                return 0, json.dumps(screen), ""
            self.fail(args)
        with mock.patch.dict(wd["supervisor_state"].__globals__, cmux=cmux):
            self.assertEqual(wd["supervisor_state"](topo, sup)[0], "busy")
            self.assertEqual(wd["observe_target"](topo, target, time.time())["status"], "working")
            self.status["state"] = "done"
            self.assertEqual(wd["supervisor_state"](topo, sup)[0], "idle")
            self.assertEqual(wd["observe_target"](topo, target, time.time())["status"], "idle")

    def test_pending_wake_uses_fresh_status_at_supervisor_stop(self):
        with mock.patch.dict(os.environ, self.env, clear=True):
            wd = runpy.run_path(str(SCRIPT))
        self.status["state"] = "working"
        stale = wd["Topology"](self.scene["snapshot"])
        fresh = wd["Topology"](json.loads(json.dumps(self.scene["snapshot"])))
        fresh.terms[TARGET]["extra"]["program_status"][0]["state"] = "done"
        lease = dict(id="333333333333", backend="cmux", supervisor=dict(terminal=TARGET, tab="tab_b"),
                     queue=[dict(terminal=SUP, name="test", count=1, kind="turn_end", at=time.time())])
        def cmux(*args, **kw):
            if args[1:3] == ("agent", "list"):
                return 0, json.dumps([self.agent]), ""
            if "screen" in args:
                return 0, json.dumps(self.screen), ""
            if "keys" in args or "send" in args:
                return 0, "{}", ""
            self.fail(args)
        for topo, result in [(fresh, "sent"), (None, "queued")]:
            refresh = mock.Mock(return_value=topo)
            channel = mock.Mock(side_effect=cmux)
            with mock.patch.dict(wd["deliver_batch"].__globals__, cmux=channel, snapshot=refresh, log=mock.Mock()):
                outcome = wd["deliver_batch"]([lease], stale, wait=True)
            self.assertEqual(outcome[lease["id"]][0], result)
            refresh.assert_called_once()
            self.assertEqual(sum("send" in c.args for c in channel.call_args_list), int(result == "sent"))

    def test_supervisor_change_does_not_redirect_queued_wakes(self):
        with mock.patch.dict(os.environ, self.env, clear=True):
            wd = runpy.run_path(str(SCRIPT))
        topo = wd["Topology"](self.scene["snapshot"])
        sup = dict(terminal=SUP, tab="tab_a", session=OWNER)
        self.assertTrue(wd["supervisor_bound"](topo, sup))
        topo.tabs["tab_a"]["content_id"] = TARGET
        self.assertFalse(wd["supervisor_bound"](topo, sup))
        topo.tabs["tab_a"]["content_id"] = SUP
        topo.agents[0]["extra"]["agent_session_id"] = SESSION
        self.assertFalse(wd["supervisor_bound"](topo, sup))
        topo.agents.clear()
        self.assertTrue(wd["supervisor_bound"](topo, sup))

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

    def test_subsecond_backoff_never_advertises_zero(self):
        lid = self.lease("--allow-reply")
        registry = next(self.home.glob(".local/state/*/leases.json"))
        data = json.loads(registry.read_text())
        now = time.time()
        data["leases"][0]["reply_fault_backoff_until"] = now + 0.2
        registry.write_text(json.dumps(data))
        # Freeze only the isolated CLI process so a slow machine cannot skip the boundary.
        fixed = ("import runpy,sys,time; sys.argv.pop(0); time.time=lambda: %r; "
                 "runpy.run_path(sys.argv[0],run_name='__main__')") % now
        cmd = [sys.executable, "-I", "-c", fixed, str(SCRIPT), "cmux-reply", "--id", lid,
               "--target", TARGET, "--session", SESSION]
        result = subprocess.run(cmd, env=self.env, text=True, input="", capture_output=True, timeout=12)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["fault_backoff_seconds"], 1)
        self.assertFalse((self.home / "sent").exists())

    def test_backoff_begins_at_receipt_and_resets_after_success(self):
        lid = self.lease("--allow-reply")
        self.scene["receipt"] = SUP
        self.save()
        rejected = self.reply(lid, self.token(lid))
        self.assertNotEqual(rejected.returncode, 0)
        registry = next(self.home.glob(".local/state/*/leases.json"))
        data = json.loads(registry.read_text())
        lease = next(x for x in data["leases"] if x["id"] == lid)
        receipt_at = float((self.home / "receipt-at").read_text())
        self.assertGreaterEqual(lease["reply_fault_backoff_until"], receipt_at + 30)
        self.assertEqual(lease["reply_faults"]["transport"], 1)
        self.assertNotIn("reply_delivered_count", lease)
        self.assertNotIn("reply_submitted_count", lease)
        # Advance the disposable fixture past the cooldown and into a new turn.
        lease["reply_fault_backoff_until"] = 0
        registry.write_text(json.dumps(data))
        self.extra["last_input"]["at_ms"] = str(int(self.status["updated_at_ms"]) + 10)
        self.status.update(updated_seq="14", updated_at_ms=str(int(self.status["updated_at_ms"]) + 500))
        self.scene["receipt"] = TARGET
        self.save()
        result = self.reply(lid, self.token(lid))
        self.assertEqual(result.returncode, 0, result.stderr)
        current = next(x for x in json.loads(registry.read_text())["leases"] if x["id"] == lid)
        self.assertFalse(current.get("reply_faults"))
        self.assertNotIn("reply_fault_backoff_until", current)
        self.assertEqual(current["reply_submitted_count"], 1)
        self.assertNotIn("reply_delivered_count", current)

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

    def sent_payloads(self):
        return [json.loads(line) for line in (self.home / "sent").read_text().splitlines()]

    def registry_lease(self, lid):
        reg = json.loads((self.home / ".local/state/agent-watchdog/leases.json").read_text())
        return next(x for x in reg["leases"] if x["id"] == lid)

    def test_submitted_is_transport_only_never_delivered(self):
        """假事件回归：cmux 回执 sent=true 只证明传输被接受，只累加
        reply_submitted_count；reply_delivered_count 保留给 transcript 核实送达，
        任何次数的 submitted 都不得把它顶起来。"""
        lid = self.lease("--allow-reply")
        # 三轮不同 turn 的成功提交（伪造 sent=true 回执路径）
        for seq in ("13", "14", "15"):
            self.status.update(updated_seq=seq,
                               updated_at_ms=str(int(self.status["updated_at_ms"]) + 500))
            self.extra["last_input"]["at_ms"] = str(int(self.status["updated_at_ms"]) - 100)
            self.save()
            res = self.reply(lid, self.token(lid))
            self.assertEqual(res.returncode, 0, res.stderr)
        lease = self.registry_lease(lid)
        self.assertEqual(lease["reply_submitted_count"], 3)
        self.assertNotIn("reply_delivered_count", lease)
        # 人工输出里 submitted 计数如实呈现，且不冒充 delivered
        listed = json.loads(self.cli("list", "--json").stdout)[0]
        self.assertEqual(listed["reply_submitted_count"], 3)
        self.assertNotIn("reply_delivered_count", listed)
        text = self.cli("list").stdout
        self.assertIn("submitted", text)
        self.assertNotIn("delivered 3", text)

    def test_ambiguous_receipt_counts_fault_not_submitted(self):
        """回执不明（sent 缺失/终端不符/超时）计入 reply_faults.transport 并退避，
        不计 reply_submitted_count，也不产生第二次真实投递。"""
        lid = self.lease("--allow-reply")
        token = self.token(lid)
        self.scene["receipt"] = SUP  # 终端不符 → ambiguous
        self.save()
        bad = self.reply(lid, token)
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("ambiguous", bad.stderr)
        lease = self.registry_lease(lid)
        self.assertNotIn("reply_submitted_count", lease)
        self.assertEqual(lease["reply_faults"]["transport"], 1)
        self.assertGreater(lease["reply_fault_backoff_until"], 0)
        # 同一轮 marker 下 ambiguous 记录挡住 check（防重发设计）；推进一轮后
        # 新 marker 的 check 放行但 send 被退避拒绝，且不产生第二次投递。
        self.status.update(updated_seq="14",
                           updated_at_ms=str(int(self.status["updated_at_ms"]) + 500))
        self.extra["last_input"]["at_ms"] = str(int(self.status["updated_at_ms"]) - 100)
        self.save()
        check = self.reply(lid)
        self.assertEqual(check.returncode, 0, check.stderr)
        denied = self.reply(lid, json.loads(check.stdout)["turn"])
        self.assertNotEqual(denied.returncode, 0)
        self.assertIn("backoff", denied.stderr)
        self.assertEqual(len((self.home / "sent").read_text().splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
