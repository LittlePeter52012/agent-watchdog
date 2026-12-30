"""CLI regression checks against a disposable HOME, with no live terminal or timers."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "watchdog/agent_watchdog.py"
LID = "1234abcd5678"
SID = "11111111-2222-4333-8444-555555555555"
OTHER = "99999999-2222-4333-8444-555555555555"


def row(text, mid="m1", **kw):
    return {"type": "response_item", "payload": dict(
        type="message", role="assistant", id=mid, content=[{"type": "output_text", "text": text}], **kw)}


class TestReviewSnapshot(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.home = Path(d.name).resolve()
        self.state = self.home / ".local/state/agent-watchdog"
        self.state.mkdir(parents=True)
        self.reg = self.state / "leases.json"
        self.base = self.state / ("review-" + LID + ".json")
        self.log = self.home / (".codex/sessions/2026/12/30/rollout-date-" + SID + ".jsonl")
        self.log.parent.mkdir(parents=True)
        self.lease = dict(id=LID, backend="inbox", scope={"kind": "codex_session", "id": SID},
                          supervisor={"terminal": "inbox:" + OTHER}, created_at=123,
                          last_activity=time.time(), ttl=300, queue=[], seq=0, last_event={}, targets={})
        self.save()

    def save(self):
        self.reg.write_text(json.dumps({"version": 1, "leases": [self.lease]}))

    def append(self, *rows):
        self.log.parent.mkdir(parents=True, exist_ok=True)
        with self.log.open("ab") as out:
            for entry in rows:
                out.write(json.dumps(entry, ensure_ascii=False).encode() + b"\n")

    def cli(self, *args, fail=False):
        env = dict(HOME=str(self.home), PATH="/usr/bin:/bin", CMUX_TUI_CLI="/no/cmux",
                   AGENT_WATCHDOG_TMUX_CLI="/no/tmux", AGENT_WATCHDOG_NO_OS_NOTIFY="1")
        proc = subprocess.run([sys.executable, "-I", "-B", str(SCRIPT), *args, "--id", LID],
                              env=env, cwd=self.home, capture_output=True, text=True, timeout=8)
        if fail:
            self.assertNotEqual(proc.returncode, 0)
            self.assertNotIn("Traceback", proc.stderr)
        else:
            self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout

    def snapshot(self, *args):
        return json.loads(self.cli("status-block", "--json", *args))

    def delta(self, *args):
        return json.loads(self.cli("diff-since", "--json", *args))

    def checkpoint(self, snap):
        self.base.write_text(json.dumps(snap))

    def test_portable_skill_matches_plugin_and_review_commands(self):
        root = SCRIPT.parents[1]
        skill = Path("skills/agent-watchdog/SKILL.md")
        guide = (root / skill).read_text()
        self.assertEqual(guide, (root / "plugin" / skill).read_text())
        for token in ("tmux", "inbox", "wait --ack", "Four review & convergence principles"):
            self.assertIn(token, guide)
        for filename in ("README.md", "README.zh-CN.md", skill):
            text = (root / filename).read_text()
            for command in ("status-block", "diff-since"):
                self.assertIn("agent-watchdog " + command, text)

    def test_read_only_expired_and_corrupt_registry(self):
        self.lease.update(last_activity=0, reply_submitted_count=7)
        self.save()
        self.append(row("done"))
        before = {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in self.state.iterdir()}
        r = self.snapshot()
        self.assertTrue(r["expired"])
        self.assertEqual(r["counts"]["submitted"], 7)
        self.assertIsNone(r["counts"]["delivered"])
        self.assertIsNone(r["counts"]["no_progress"])
        self.assertIsNone(r["pending"])
        self.assertEqual(before, {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in self.state.iterdir()})
        self.reg.write_text("{broken")
        self.cli("status-block", fail=True)
        self.assertEqual(list(self.state.iterdir()), [self.reg])
        self.assertEqual(self.reg.read_text(), "{broken")

    def test_codex_cursor_files_checklist_and_repeat(self):
        self.lease.update(reply_submitted_count=9, reply_delivered_count=3,
                          reply_session_delivered={SID: 2, OTHER: 1},
                          reply_session_mark={SID: {"stall": 1, "fp": "a", "at": 1}})
        self.save()
        self.append(row("old"), {"type": "event_msg", "payload": {
            "type": "task_complete", "thread_id": SID, "turn_id": "turn1"}})
        doc = self.home / "report.md"
        stable = self.home / "same.txt"
        checks = self.home / "review.md"
        doc.write_text("first")
        stable.write_text("same")
        checks.write_text("- [x] closed\n- [ ] verify file\n* [ ] verify status\n")
        first = self.snapshot("--file", doc.name, "--file", stable.name, "--checklist", checks.name)
        self.assertEqual(first["cursor"]["turn"], "turn1")
        self.assertEqual(first["counts"], dict(delivered=3, session_delivered=2,
                                               no_progress=1, strikes=None, submitted=9))
        self.assertEqual(first["pending"]["items"], ["verify file", "verify status"])
        self.checkpoint(first)
        self.assertEqual(self.snapshot()["pending"], first["pending"])
        stale = doc.stat()
        doc.write_text("other")
        os.utime(doc, ns=(stale.st_atime_ns, stale.st_mtime_ns))
        checks.write_text("- [x] verify file\n- [ ] verify status\n")
        self.append({"type": "event_msg", "payload": {"type": "task_started", "turn_id": "turn2"}},
                    row("not visible", thread_id=OTHER), row("hidden", phase="analysis"),
                    row("verified\nokay", "m2"),
                    {"type": "event_msg", "payload": {"type": "item_completed", "thread_id": SID,
                     "turn_id": "turn2", "item": {"type": "AgentMessage", "id": "m2",
                     "content": [{"type": "text", "text": "verified\nokay"}]}}})
        second = self.delta()
        self.assertEqual(second, self.delta("--since", str(self.base)))
        self.assertEqual(second["cursor"]["turn"], "turn2")
        self.assertEqual(second["assistant"]["excerpts"], ["verified okay"])
        self.assertEqual(second["changed"], [str(doc)])
        self.assertEqual(second["files"][str(doc)]["sha256"], hashlib.sha256(b"other").hexdigest())
        self.assertEqual(second["pending"]["items"], ["verify status"])
        self.assertNotIn("same.txt", self.cli("diff-since"))
        self.assertEqual(json.loads(self.base.read_text()), first)
        self.checkpoint(second)
        self.assertEqual(self.delta()["assistant"]["count"], 0)
        self.assertEqual(self.delta()["changed"], [])
        doc.unlink()
        self.assertEqual(self.delta()["files"][str(doc)]["status"], "missing")

    def test_lease_target_and_rotation_boundaries(self):
        self.append(row("before"))
        self.cli("diff-since", fail=True)
        snap = self.snapshot()
        for key, value in (("id", "different"), ("created_at", 100), ("session", OTHER),
                           ("target", "other"), ("scope", ["claude_session", SID])):
            self.checkpoint(dict(snap, **{key: value}))
            self.cli("diff-since", fail=True)
        self.checkpoint(snap)
        self.log.write_bytes(b"")
        self.cli("diff-since", fail=True)
        self.append(row("change"))
        self.cli("diff-since", fail=True)
        self.log.rename(self.home / "rotated")
        self.append(row("before"))
        self.cli("diff-since", fail=True)
        self.log.unlink()
        self.cli("diff-since", fail=True)

    def test_partial_row_truncated_output_and_skip_bad(self):
        self.append(row("first"))
        self.checkpoint(self.snapshot())
        encoded = json.dumps(row("second", "m2")).encode()
        with self.log.open("ab") as out:
            out.write(encoded[:-1])
        partial = self.delta()
        self.assertTrue(partial["assistant"]["partial"])
        self.assertEqual(partial["assistant"]["count"], 0)
        self.checkpoint(partial)
        with self.log.open("ab") as out:
            out.write(encoded[-1:] + b"\n{broken\n")
        self.assertEqual(self.delta()["assistant"]["excerpts"], ["second"])
        self.append(*(row("x" * 9000, "item%d" % i) for i in range(8)))
        summary = self.delta()["assistant"]
        self.assertEqual((summary["skipped"], summary["count"]), (1, 9))
        self.assertEqual(len(summary["excerpts"]), 3)
        self.assertTrue(all(len(s) <= 160 for s in summary["excerpts"]))

    def test_large_log_tail_and_pagination(self):
        self.append(row("outside tail"))
        self.append(*({"type": "tool", "result": "Z" * 64000} for _ in range(6)), row("last"))
        first = self.snapshot()
        self.assertEqual(first["assistant"]["excerpts"], ["last"])
        self.checkpoint(first)
        self.append(*({"type": "tool", "result": "X" * 65536} for _ in range(18)), row("after page", "m3"))
        page = self.delta()
        self.assertTrue(page["assistant"]["more"])
        self.checkpoint(page)
        self.assertEqual(self.delta()["assistant"]["excerpts"], ["after page"])

    def test_id_only_totals_and_slot_are_observations_not_authorization(self):
        self.lease.update(reply_submitted_count=4, reply_strike_count=1, allow_reply=True,
                          reply_slot={"turn": "sensitive-turn", "until": time.time() + 50})
        self.save()
        checks = self.home / "acceptance.md"
        checks.write_text("- [ ] [R=2 N=1] check release\n- [ ] verify manually\n- [x] done\n")
        self.append(row("do not repeat previous excerpts on every wakeup"))
        self.checkpoint(self.snapshot("--checklist", str(checks)))
        r = self.snapshot()
        self.assertEqual(r["pending"]["counters"], [{"rejections": 2, "no_progress": 1}, None])
        self.assertIsNone(r["counts"]["delivered"])
        self.assertEqual(r["counts"]["submitted"], 4)
        self.assertEqual(r["counts"]["strikes"], 1)
        self.assertEqual(r["slot_record"], "recorded")
        self.assertNotIn("sensitive-turn", json.dumps(r))
        out = self.cli("status-block")
        self.assertIn("check release", out)
        self.assertNotIn("do not repeat", out)
        self.lease["reply_slot"]["until"] = 0
        self.save()
        self.assertEqual(self.snapshot()["slot_record"], "expired")
        self.lease.pop("reply_slot")
        self.save()
        self.assertIsNone(self.snapshot()["slot_record"])

    def test_unavailable_files_and_codex_analysis(self):
        self.append(row("begin"))
        link = self.home / "link"
        link.symlink_to(self.reg)
        fifo = self.home / "waiting"
        os.mkfifo(fifo)
        self.checkpoint(self.snapshot("--file", str(link), "--file", str(fifo)))
        self.append({"type": "event_msg", "payload": {
            "type": "agent_message", "message": "hidden", "phase": "analysis"}},
            {"type": "event_msg", "payload": {
                "type": "agent_message", "message": "only public text", "phase": "final_answer"}})
        r = self.delta()
        self.assertEqual(r["assistant"]["excerpts"], ["only public text"])
        self.assertEqual(r["changed"], [])
        self.assertTrue(all(v == {"status": "not-regular"} for v in r["files"].values()))
        self.assertIn("not-regular", self.cli("diff-since"))
        self.cli("status-block", "--checklist", str(fifo), fail=True)

    def test_claude_excludes_tools_and_sidechains(self):
        self.lease["scope"]["kind"] = "claude_session"
        self.save()
        self.log = self.home / (".claude/projects/demo/" + SID + ".jsonl")
        msg = dict(type="assistant", uuid="cursor1", sessionId=SID, message=dict(role="assistant", content=[
            {"type": "thinking", "thinking": "private"}, {"type": "tool_use", "text": "tool"},
            {"type": "text", "text": "main"}]))
        self.append(msg)
        self.checkpoint(self.snapshot())
        self.append(dict(msg, isSidechain=True), dict(msg, isMeta=True), dict(msg, sessionId=OTHER),
                    dict(msg, type="user"), dict(msg, type="api-request-blob"),
                    dict(msg, uuid="cursor2", message={"content": [{"type": "text", "text": "next"}]}))
        r = self.delta()
        self.assertEqual(r["assistant"]["excerpts"], ["next"])
        self.assertEqual(r["cursor"]["turn"], "cursor2")

    def test_agy_and_multi_target_scope(self):
        self.lease["scope"] = {"kind": "workspace", "id": "ws_a"}
        self.lease["targets"] = {"term_a": {"last_hook_turn": SID + ":turn-1"},
                                 "term_b": {"last_status": "working"}}
        self.save()
        self.log = self.home / (".gemini/antigravity-cli/brain/" + SID + "/.system_generated/logs/transcript_full.jsonl")
        self.append({"type": "USER_INPUT", "content": "question"},
                    {"type": "PLANNER_RESPONSE", "step_index": 12, "content": "checked", "thinking": "secret"})
        self.cli("status-block", fail=True)
        self.cli("status-block", "--target", "term_unknown", fail=True)
        r = self.snapshot("--target", "term_a")
        self.assertEqual((r["hook_turn"], r["cursor"]["turn"]), ("turn-1", "12"))
        self.assertEqual(r["assistant"]["excerpts"], ["checked"])
        self.assertIsNone(self.snapshot("--target", "term_b")["cursor"])
        self.checkpoint(r)
        self.cli("status-block", "--target", "term_b", fail=True)
        self.lease["targets"]["term_a"]["last_hook_turn"] = OTHER + ":turn-2"
        self.save()
        self.cli("status-block", fail=True)
        self.cli("diff-since", fail=True)


if __name__ == "__main__":
    unittest.main()
