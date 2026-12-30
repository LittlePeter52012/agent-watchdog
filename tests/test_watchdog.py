#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Isolated regression suite for agent-watchdog.

All tests run against a temporary HOME and a nonexistent CMUX_TUI_CLI so
neither live user configs nor any running cmux session can ever be touched.
"""
import importlib.util
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "watchdog" / "agent_watchdog.py"
BIN = REPO_ROOT / "bin" / "agent-watchdog"
LOCKED_CMUX = "/nonexistent/agent-watchdog-test-cmux"
LOCKED_TMUX = "/nonexistent/agent-watchdog-test-tmux"


def isolated_env(home, extra=None):
    env = {}
    for k in ("PATH", "LANG", "LC_ALL", "TERM"):
        if k in os.environ:
            env[k] = os.environ[k]
    env["HOME"] = str(home)
    env["AGENT_WATCHDOG_STATE_DIR"] = str(Path(home) / ".local/state/agent-watchdog")
    env["CMUX_TUI_CLI"] = LOCKED_CMUX
    env["AGENT_WATCHDOG_TMUX_CLI"] = LOCKED_TMUX
    env["AGENT_WATCHDOG_NO_OS_NOTIFY"] = "1"
    if extra:
        env.update(extra)
    return env


def run_cli(home, *argv, stdin_data=None, extra_env=None, timeout=15):
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), *argv],
        input=stdin_data,
        capture_output=True,
        text=True,
        env=isolated_env(home, extra_env),
        timeout=timeout,
    )


@contextmanager
def load_mod(home, extra_env=None):
    handler = signal.getsignal(signal.SIGALRM)
    saved = os.environ.copy()
    try:
        for k in list(os.environ):
            if k.startswith(("CMUX_", "ACPMUX_", "ANTIGRAVITY_", "AGENT_WATCHDOG_", "TMUX")):
                os.environ.pop(k, None)
        os.environ["HOME"] = str(home)
        os.environ["AGENT_WATCHDOG_STATE_DIR"] = str(Path(home) / ".local/state/agent-watchdog")
        os.environ["CMUX_TUI_CLI"] = LOCKED_CMUX
        os.environ["AGENT_WATCHDOG_TMUX_CLI"] = LOCKED_TMUX
        os.environ["AGENT_WATCHDOG_NO_OS_NOTIFY"] = "1"
        if extra_env:
            os.environ.update(extra_env)
        spec = importlib.util.spec_from_file_location("aw_mod_%d" % time.time_ns(), str(SCRIPT))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        yield mod
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, handler)
        os.environ.clear()
        os.environ.update(saved)


def sample_topo(mod):
    snap = {
        "agents": [],
        "workspaces": [{"id": "ws_1", "name": "work"}],
        "screens": [{"id": "scr_1", "workspace_id": "ws_1"}],
        "panes": [{"id": "pane_1", "screen_id": "scr_1"}],
        "tabs": [
            {"id": "tab_sup", "pane_id": "pane_1", "name": "sup", "content_id": "term_sup"},
            {"id": "tab_a", "pane_id": "pane_1", "name": "worker-a", "content_id": "term_a"},
            {"id": "tab_b", "pane_id": "pane_1", "name": "worker-b", "content_id": "term_b"},
        ],
        "terminals": [
            {"id": "term_sup", "tab_id": "tab_sup", "lifecycle": "running", "cwd": "/tmp/p",
             "extra": {"agent": "claude"}},
            {"id": "term_a", "tab_id": "tab_a", "lifecycle": "running", "cwd": "/tmp/p",
             "extra": {"agent": "codex"}},
            {"id": "term_b", "tab_id": "tab_b", "lifecycle": "running", "cwd": "/tmp/p",
             "extra": {"agent": "agy"}},
        ],
    }
    return mod.Topology(snap)


class TestIsolationAndCLI(unittest.TestCase):
    def test_00_cmux_is_isolated(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            rc, _, err = mod.cmux("version")
            self.assertIsNone(rc)
            self.assertIn("No such file", err)

    def test_01_version_and_bin_wrapper(self):
        with tempfile.TemporaryDirectory() as td:
            r = subprocess.run(
                [str(BIN), "version"],
                capture_output=True, text=True,
                env=isolated_env(td, {"AGENT_WATCHDOG_PYTHON": sys.executable}),
                timeout=10,
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue(r.stdout.strip().startswith("agent-watchdog "))

    def test_02_list_json_and_non_blocking_stdin(self):
        with tempfile.TemporaryDirectory() as td:
            r = run_cli(td, "list", "--json")
            self.assertEqual(r.returncode, 0)
            self.assertEqual(json.loads(r.stdout), [])
            r2 = run_cli(td, "hook", stdin_data="")
            self.assertEqual(r2.returncode, 0)
            self.assertEqual(r2.stdout.strip(), "{}")


class TestAdaptersInstallUninstall(unittest.TestCase):
    def test_core_install_idempotent_and_doctor(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            r1 = run_cli(td, "install")
            self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
            doc = run_cli(td, "doctor")
            self.assertEqual(doc.returncode, 0, doc.stdout + doc.stderr)
            self.assertIn("Claude Code", doc.stdout)
            self.assertIn("Codex", doc.stdout)
            self.assertIn("Antigravity", doc.stdout)

            paths = [
                home / ".claude/settings.json",
                home / ".codex/hooks.json",
                home / ".gemini/config/hooks.json",
            ]
            before = [p.read_bytes() for p in paths]
            r2 = run_cli(td, "install")
            self.assertEqual(r2.returncode, 0)
            after = [p.read_bytes() for p in paths]
            self.assertEqual(before, after, "second install must be byte-identical")

    def test_all_six_adapters_dry_run_install_doctor_uninstall(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            # Pre-seed unrelated hooks in Gemini CLI & Cursor to verify preservation.
            (home / ".gemini").mkdir(parents=True)
            (home / ".gemini/settings.json").write_text(json.dumps({
                "hooks": {"AfterAgent": [{"hooks": [{"type": "command", "command": "echo keep-gemini", "timeout": 10000}]}]}
            }))
            (home / ".cursor").mkdir(parents=True)
            (home / ".cursor/hooks.json").write_text(json.dumps({
                "version": 1,
                "hooks": {"stop": [{"command": "echo keep-cursor"}]},
            }))

            # Dry run must not write anything.
            dry = run_cli(td, "install", "--tools", "all", "--dry-run")
            self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
            self.assertFalse((home / ".claude/settings.json").exists())
            self.assertFalse((home / ".config/opencode/plugins/agent-watchdog.js").exists())

            # Real install of all 6 adapters.
            inst = run_cli(td, "install", "--tools", "all")
            self.assertEqual(inst.returncode, 0, inst.stdout + inst.stderr)

            doc = run_cli(td, "doctor", "--tools", "all")
            self.assertEqual(doc.returncode, 0, doc.stdout + doc.stderr)

            # Check Gemini CLI kept existing hook and added ms-timeout watchdog hook.
            gdata = json.loads((home / ".gemini/settings.json").read_text())
            self.assertEqual(len(gdata["hooks"]["AfterAgent"]), 2)
            self.assertEqual(gdata["hooks"]["AfterAgent"][0]["hooks"][0]["command"], "echo keep-gemini")
            self.assertEqual(gdata["hooks"]["AfterAgent"][1]["hooks"][0]["timeout"], 5000)

            # Check Cursor kept existing hook and added ours.
            cdata = json.loads((home / ".cursor/hooks.json").read_text())
            self.assertEqual(cdata["version"], 1)
            self.assertEqual(cdata["hooks"]["stop"][0]["command"], "echo keep-cursor")
            self.assertEqual(len(cdata["hooks"]["stop"]), 2)

            # Check OpenCode managed plugin written.
            oc_path = home / ".config/opencode/plugins/agent-watchdog.js"
            self.assertTrue(oc_path.exists())
            oc_src = oc_path.read_text()
            self.assertIn("agent-watchdog:managed-plugin", oc_src)
            self.assertIn("session.idle", oc_src)

            # Adapters JSON reflects all 6 installed.
            adap = run_cli(td, "adapters", "--json")
            self.assertEqual(adap.returncode, 0)
            rows = json.loads(adap.stdout)
            self.assertEqual(len(rows), 6)
            self.assertTrue(all(row["installed"] for row in rows))

            # Uninstall all and verify unrelated hooks remain intact.
            uninst = run_cli(td, "uninstall", "--tools", "all")
            self.assertEqual(uninst.returncode, 0, uninst.stdout + uninst.stderr)
            self.assertFalse(oc_path.exists())

            gdata2 = json.loads((home / ".gemini/settings.json").read_text())
            self.assertEqual(len(gdata2["hooks"]["AfterAgent"]), 1)
            self.assertEqual(gdata2["hooks"]["AfterAgent"][0]["hooks"][0]["command"], "echo keep-gemini")

            cdata2 = json.loads((home / ".cursor/hooks.json").read_text())
            self.assertEqual(cdata2["hooks"]["stop"], [{"command": "echo keep-cursor"}])

            doc2 = run_cli(td, "doctor", "--tools", "all")
            self.assertEqual(doc2.returncode, 1)

    def test_merge_stop_preserves_siblings_in_same_group(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            legacy_v010 = "/bin/sh -c '/usr/bin/python3 -I /opt/old/watchdog/agent_watchdog.py hook >/dev/null 2>&1 || exit 0'"
            legacy_v010_spaced = "/bin/sh -c '/usr/bin/python3 -I '/tmp/Folder With Spaces/watchdog/agent_watchdog.py' hook >/dev/null 2>&1 || exit 0'"
            unrelated_similar = "python3 /opt/ci/ci_agent_watchdog.py --mode hooks"
            data = {
                "hooks": {
                    "Stop": [
                        {"hooks": [
                            {"type": "command", "command": "echo sibling-1"},
                            {"type": "command", "command": legacy_v010},
                            {"type": "command", "command": unrelated_similar},
                        ]},
                        {"hooks": [{"type": "command", "command": legacy_v010_spaced}]},
                    ]
                }
            }
            self.assertTrue(mod.merge_stop(data))
            self.assertEqual(len(data["hooks"]["Stop"]), 2)
            self.assertEqual([h["command"] for h in data["hooks"]["Stop"][0]["hooks"]],
                             ["echo sibling-1", unrelated_similar])
            self.assertFalse(mod.merge_stop(data))

    def test_unrelated_similar_hook_preserved_across_all_adapters(self):
        """Regression for false-positive hook deletion of similarly named sibling commands."""
        similar = "python3 /opt/ci/ci_agent_watchdog.py --mode hooks"
        similar_sh = "/bin/sh -c '/usr/bin/python3 -I /opt/ci/ci_agent_watchdog.py hook >/dev/null 2>&1 || exit 0'"
        similar_args = "/bin/sh -c '/usr/bin/python3 -I /opt/ci/agent_watchdog.py --mode hooks >/dev/null 2>&1 || exit 0'"
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            # Seed Claude Code Stop, Codex Stop, Gemini CLI AfterAgent, and Cursor stop with all 3 unrelated commands.
            (home / ".claude").mkdir()
            (home / ".claude/settings.json").write_text(json.dumps({
                "hooks": {"Stop": [{"hooks": [
                    {"type": "command", "command": similar, "timeout": 5},
                    {"type": "command", "command": similar_sh, "timeout": 5},
                    {"type": "command", "command": similar_args, "timeout": 5},
                ]}]}
            }))
            (home / ".codex").mkdir()
            (home / ".codex/hooks.json").write_text(json.dumps({
                "hooks": {"Stop": [{"hooks": [{"type": "command", "command": similar, "timeout": 5}]}]}
            }))
            (home / ".gemini").mkdir()
            (home / ".gemini/settings.json").write_text(json.dumps({
                "hooks": {"AfterAgent": [{"hooks": [{"type": "command", "command": similar, "timeout": 10000}]}]}
            }))
            (home / ".cursor").mkdir()
            (home / ".cursor/hooks.json").write_text(json.dumps({
                "version": 1, "hooks": {"stop": [{"command": similar}]}
            }))

            # Run real bin/agent-watchdog install --tools auto twice (idempotent) then uninstall
            env = isolated_env(home, {"AGENT_WATCHDOG_PYTHON": sys.executable})
            for cmd_args in (["install", "--tools", "auto"], ["install", "--tools", "auto"]):
                r = subprocess.run([str(BIN), *cmd_args], capture_output=True, text=True, env=env, timeout=15)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

            # Verify all unrelated commands survived AND only 1 watchdog hook added per file
            c_data = json.loads((home / ".claude/settings.json").read_text())
            self.assertEqual(len(c_data["hooks"]["Stop"]), 2)
            self.assertEqual([h["command"] for h in c_data["hooks"]["Stop"][0]["hooks"]],
                             [similar, similar_sh, similar_args])

            x_data = json.loads((home / ".codex/hooks.json").read_text())
            self.assertEqual(len(x_data["hooks"]["Stop"]), 2)
            self.assertEqual(x_data["hooks"]["Stop"][0]["hooks"][0]["command"], similar)

            g_data = json.loads((home / ".gemini/settings.json").read_text())
            self.assertEqual(len(g_data["hooks"]["AfterAgent"]), 2)
            self.assertEqual(g_data["hooks"]["AfterAgent"][0]["hooks"][0]["command"], similar)

            cu_data = json.loads((home / ".cursor/hooks.json").read_text())
            self.assertEqual(len(cu_data["hooks"]["stop"]), 2)
            self.assertEqual(cu_data["hooks"]["stop"][0]["command"], similar)

            # Uninstall must remove ONLY our hook, keeping every unrelated similar command intact
            u = subprocess.run([str(BIN), "uninstall", "--tools", "claude,codex,gemini,cursor"],
                               capture_output=True, text=True, env=env, timeout=15)
            self.assertEqual(u.returncode, 0, u.stdout + u.stderr)

            c_after = json.loads((home / ".claude/settings.json").read_text())
            self.assertEqual(len(c_after["hooks"]["Stop"]), 1)
            self.assertEqual([h["command"] for h in c_after["hooks"]["Stop"][0]["hooks"]],
                             [similar, similar_sh, similar_args])

            x_after = json.loads((home / ".codex/hooks.json").read_text())
            self.assertEqual(len(x_after["hooks"]["Stop"]), 1)
            self.assertEqual(x_after["hooks"]["Stop"][0]["hooks"][0]["command"], similar)

            g_after = json.loads((home / ".gemini/settings.json").read_text())
            self.assertEqual(len(g_after["hooks"]["AfterAgent"]), 1)
            self.assertEqual(g_after["hooks"]["AfterAgent"][0]["hooks"][0]["command"], similar)

            cu_after = json.loads((home / ".cursor/hooks.json").read_text())
            self.assertEqual(cu_after["hooks"]["stop"], [{"command": similar}])

    def test_cursor_stop_without_transcript_and_gemini_after_agent(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            sid = "11111111-1111-4111-8111-112233445566"
            cursor = dict(conversation_id=sid, hook_event_name="stop", generation_id="generation-1",
                          cursor_version="1.0", status="completed", loop_count=0)
            gemini = dict(session_id=sid, hook_event_name="AfterAgent", prompt_response="done")
            # The parser must distinguish all three routes, even if the session IDs coincide.
            for data, harness, turn in [(dict(cursor, transcript_path=None), "cursor", "generation-1"),
                                         (dict(cursor, transcript_path="/tmp/session.log"), "cursor", "generation-1"),
                                         (gemini, "gemini", ""),
                                         (dict(conversationId=sid, hookEventName="Stop", turnId="a"), "antigravity", "a")]:
                info = mod.parse_hook_payload(data)
                self.assertEqual((info["harness"], info["session_id"], info["turn_id"]), (harness, sid, turn))
                self.assertEqual(info["is_agy"], harness == "antigravity")

    def test_opencode_missing_hook_leaves_host_running(self):
        import shutil
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js not installed")
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            missing = str(Path(td) / "missing-binary")
            mod.PYTHON_BIN = missing
            preset = REPO_ROOT / "presets/opencode-plugin/agent-watchdog.js"
            for source in (preset.read_text(), mod.opencode_plugin_source()):
                exercise = """
const plugin = await AgentWatchdogPlugin();
await plugin.event({event: {type: "session.idle"}});
await new Promise(resolve => setTimeout(resolve, 75));
console.log("host alive");
"""
                proc = subprocess.run([node, "--input-type=module"], input=source + exercise,
                                      env=isolated_env(td, {"AGENT_WATCHDOG_BIN": missing}),
                                      text=True, capture_output=True, timeout=6)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(proc.stdout.strip(), "host alive")

    def test_opencode_refuses_unmanaged_overwrite(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            oc = home / ".config/opencode/plugins/agent-watchdog.js"
            oc.parent.mkdir(parents=True)
            oc.write_text("// user custom plugin\nexport default {};\n")
            r = run_cli(td, "install", "--tools", "opencode")
            self.assertEqual(r.returncode, 1)
            self.assertIn("user custom plugin", oc.read_text())
            r2 = run_cli(td, "uninstall", "--tools", "opencode")
            self.assertEqual(r2.returncode, 1)
            self.assertTrue(oc.exists())


class TestDraftDetectionAndWakeup(unittest.TestCase):
    def test_prompt_cursor_three_tools_and_ide_badge(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:

            def check(text, row, col=2, visible=True):
                payload = json.dumps({"cursor_visible": visible, "cursor_row": row, "cursor_col": col, "text": text})
                with mock.patch.object(mod, "cmux", return_value=(0, payload, "")):
                    return mod.prompt_cursor("term_sup")

            # Claude Code empty prompt + separator
            self.assertEqual(check("❯ \n──────────────", 0, 2), 2)
            # Claude Code with IDE badge (ASCII & CJK & nested brackets)
            badge_ascii = "❯ [⧉ In app.py] "
            self.assertEqual(check(badge_ascii + "\n───────", 0, mod.display_width(badge_ascii)),
                             mod.display_width(badge_ascii))
            badge_bracket = "❯ [⧉ In [id].tsx] "
            self.assertEqual(check(badge_bracket + "\n───────", 0, mod.display_width(badge_bracket)),
                             mod.display_width(badge_bracket))
            # Pure space draft after IDE badge must be detected as non-empty
            self.assertIsNone(check(badge_ascii + " \n───────", 0, mod.display_width(badge_ascii) + 1))
            # Multiline draft separated by 15 blank lines
            self.assertIsNone(check("❯ \n" + "\n" * 15 + "draft line\n───────", 0, 2))
            # No separator below -> conservative None (modal/unknown)
            self.assertIsNone(check("❯ \nConfirm? [y/N]", 0, 2))
            # Antigravity / Gemini CLI prompt
            self.assertEqual(check("> \n═══════════", 0, 2), 2)
            self.assertIsNone(check("> \n\nunsent text\n═══════════", 0, 2))
            # Codex placeholder presence
            self.assertEqual(check("› Ask Codex anything...", 0, 2), 2)
            self.assertIsNone(check("› ", 0, 2))
            self.assertIsNone(check("› ⠋⠙⠹", 0, 2))

    def test_wake_text_languages_and_batch_merge(self):
        with tempfile.TemporaryDirectory() as td:
            q = [{"name": "worker-a", "at": 1700000000, "count": 2}]
            with load_mod(td, {"AGENT_WATCHDOG_LANG": "en"}) as mod_en:
                txt_en = mod_en.wake_text(q)
            self.assertTrue(txt_en.startswith("[Watchdog Wake] "))
            self.assertIn("worker-a", txt_en)
            self.assertIn("(2x)", txt_en)

            with load_mod(td, {"AGENT_WATCHDOG_LANG": "zh"}) as mod_zh:
                txt_zh = mod_zh.wake_text(q)
            self.assertTrue(txt_zh.startswith("【监军唤醒】"))
            self.assertIn("共 2 次", txt_zh)

    def test_clear_delivered_preserves_mid_flight_events(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            now = time.time()
            reg = {"version": 1, "leases": [{
                "id": "L1",
                "scope": {"kind": "workspace", "id": "ws_1", "name": "work"},
                "supervisor": {"terminal": "term_sup", "tab": "tab_sup", "tab_name": "sup"},
                "created_at": now, "last_activity": now, "ttl": 3600,
                "queue": [{"terminal": "term_a", "name": "worker-a", "at": now, "count": 2, "seqs": [1, 2]}],
                "last_event": {}, "seq": 2,
            }]}
            snapshot_sent = [{"terminal": "term_a", "name": "worker-a", "at": now, "count": 1, "seqs": [1]}]
            mod.clear_delivered(reg, "L1", snapshot_sent, now + 1)
            q = reg["leases"][0]["queue"]
            self.assertEqual(len(q), 1)
            self.assertEqual(q[0]["seqs"], [2])
            self.assertEqual(q[0]["count"], 1)
            self.assertEqual(reg["leases"][0]["last_delivered"]["names"], ["worker-a"])


class TestRegistryAndRouting(unittest.TestCase):
    def test_corrupt_registry_quarantined_only_under_lock(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            mod.STATE.mkdir(parents=True, exist_ok=True)
            mod.REG.write_text('{"leases": "not-a-list"}')
            # Unlocked read must not mutate disk.
            data = mod.read_registry(quarantine=False)
            self.assertEqual(data["leases"], [])
            self.assertTrue(mod.REG.exists())
            # Locked read quarantines the corrupt file.
            with mod.registry(write=True) as reg:
                self.assertEqual(reg["leases"], [])
            backups = list(mod.STATE.glob("leases.json.corrupt-*"))
            self.assertEqual(len(backups), 1)

    def test_codex_strong_conflict_never_falls_back_to_weak_match(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            now = time.time()
            snap = {
                "agents": [
                    {"terminal_id": "t1", "extra": {"agent": "codex", "agent_session_id": "sid-1"}},
                    {"terminal_id": "t2", "extra": {"agent": "codex", "agent_session_id": "sid-1"}},
                ],
                "workspaces": [{"id": "ws_1", "name": "w"}],
                "screens": [{"id": "s1", "workspace_id": "ws_1"}],
                "panes": [{"id": "p1", "screen_id": "s1"}],
                "tabs": [
                    {"id": "tb1", "pane_id": "p1", "name": "c1", "content_id": "t1"},
                    {"id": "tb2", "pane_id": "p1", "name": "c2", "content_id": "t2"},
                ],
                "terminals": [
                    {"id": "t1", "tab_id": "tb1", "cwd": "/tmp/x",
                     "extra": {"agent": "codex", "last_output": {"at_ms": int(now * 1000)}}},
                    {"id": "t2", "tab_id": "tb2", "cwd": "/tmp/other", "extra": {"agent": "codex"}},
                ],
            }
            topo = mod.Topology(snap)
            hit, reason = topo.resolve_codex("sid-1", "/tmp/x", now)
            self.assertIsNone(hit)
            self.assertIn("ambiguous", reason)

    def test_agy_session_validation_and_external_hook_filtering(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            valid_id = "12345678-1234-1234-1234-123456789abc"
            self.assertTrue(mod.is_uuid(valid_id))
            self.assertFalse(mod.is_uuid("12345678"))
            # Uppercase UUID rejected in valid_lease
            bad_lease = {
                "id": "abc", "scope": {"kind": "agy_session", "id": valid_id.upper(), "name": "x"},
                "supervisor": {"terminal": "term_sup"}, "queue": [],
            }
            self.assertFalse(mod.valid_lease(bad_lease))
            good_lease = dict(bad_lease, scope={"kind": "agy_session", "id": valid_id, "name": "x"})
            self.assertTrue(mod.valid_lease(good_lease))

            # Hook ignores Claude/Codex payloads masquerading without cmux env
            spawned = []
            with mock.patch.object(mod, "hook_spawn", side_effect=lambda a: spawned.append(a)):
                mod.STATE.mkdir(parents=True, exist_ok=True)
                mod.REG.write_text(json.dumps({"version": 1, "leases": [good_lease]}))
                with mock.patch.object(mod, "read_stdin", return_value=json.dumps({
                    "transcript_path": "/home/u/.claude/projects/x.jsonl",
                    "conversationId": valid_id,
                }).encode()):
                    mod.hook()
                self.assertEqual(spawned, [])

                with mock.patch.object(mod, "read_stdin", return_value=json.dumps({
                    "conversationId": valid_id,
                    "hookEventName": "Stop",
                }).encode()):
                    mod.hook()
                self.assertEqual(spawned, [["--agy-session", valid_id]])

    def test_conversation_supervisor_idle_and_draft_checks(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            sid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"

            def fake_cmux(*args, **kw):
                if args[:3] == ("--json", "acp", "capabilities"):
                    return 0, json.dumps({"capabilities": ["session-idle-facts-v1"]}), ""
                if args[:3] == ("--json", "agent", "ls"):
                    return 0, json.dumps({"sessions": [{
                        "sessionId": sid, "status": "idle", "hasDraft": False,
                        "queued": 0, "pendingPermissions": 0, "heldMessages": [],
                        "workingBelow": False, "queuePaused": False,
                    }]}), ""
                return 1, "", "unexpected"

            with mock.patch.object(mod, "cmux", side_effect=fake_cmux):
                st, _ = mod.conversation_state(sid)
                self.assertEqual(st, "idle")

                # Attachment draft triggers busy
                import hashlib
                folder = hashlib.sha256(sid.encode()).hexdigest()[:32]
                draft = mod.DRAFT_ATTACHMENTS / folder / "draft.json"
                draft.parent.mkdir(parents=True, exist_ok=True)
                draft.write_text("{}")
                st2, reason2 = mod.conversation_state(sid)
                self.assertEqual(st2, "busy")
                self.assertIn("attachment", reason2)

    def test_worker_three_phase_lock_no_cmux_inside_lock(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            topo = sample_topo(mod)
            now = time.time()
            with mod.registry(write=True) as reg:
                reg["leases"].append({
                    "id": "L1",
                    "scope": {"kind": "tab", "id": "tab_a", "name": "worker-a"},
                    "supervisor": {"terminal": "term_sup", "tab": "tab_sup", "tab_name": "sup",
                                   "workspace": "ws_1", "workspace_name": "work"},
                    "created_at": now, "last_activity": now, "ttl": 3600,
                    "queue": [], "last_event": {}, "seq": 0,
                })

            in_lock = {"held": False}
            cmux_in_lock = []
            sent_texts = []
            orig_registry = mod.registry

            @contextmanager
            def tracked_registry(write=False):
                with orig_registry(write=write) as reg:
                    in_lock["held"] = True
                    try:
                        yield reg
                    finally:
                        in_lock["held"] = False

            def fake_cmux(*args, **kw):
                if in_lock["held"]:
                    cmux_in_lock.append(args)
                if args[:3] == ("--json", "agent", "list"):
                    return 0, json.dumps([{"status": "idle"}]), ""
                if "screen" in args and "read" in args:
                    return 0, json.dumps({"cursor_visible": True, "cursor_row": 0, "cursor_col": 2,
                                          "text": "❯ \n──────────"}), ""
                if "keys" in args:
                    return 0, "{}", ""
                if "send" in args and "--text" in args:
                    sent_texts.append(args[args.index("--text") + 1])
                    return 0, "", ""
                return 0, "{}", ""

            ns = type("Args", (), {
                "terminal": "term_a", "agent_session": None, "agy_session": None,
                "session_name": "", "codex_session": None, "cwd": "",
            })()
            with mock.patch.object(mod, "snapshot", return_value=topo), \
                 mock.patch.object(mod, "registry", side_effect=tracked_registry), \
                 mock.patch.object(mod, "cmux", side_effect=fake_cmux):
                mod.cmd_worker(ns)

            self.assertEqual(cmux_in_lock, [], "cmux IPC must never execute while holding registry lock")
            self.assertEqual(len(sent_texts), 1)
            self.assertIn("worker-a", sent_texts[0])
            self.assertEqual(mod.read_registry()["leases"][0]["queue"], [])

    def test_tick_ttl_expiry_and_scope_closure(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            topo = sample_topo(mod)
            now = time.time()
            reg = {
                "version": 1,
                "leases": [
                    {
                        "id": "expired",
                        "scope": {"kind": "tab", "id": "tab_a", "name": "worker-a"},
                        "supervisor": {"terminal": "term_sup", "tab": "tab_sup", "tab_name": "sup"},
                        "created_at": now - 500, "last_activity": now - 500, "ttl": 60,
                        "queue": [], "last_event": {}, "seq": 0,
                    },
                    {
                        "id": "closed_tab",
                        "scope": {"kind": "tab", "id": "tab_missing", "name": "gone"},
                        "supervisor": {"terminal": "term_sup", "tab": "tab_sup", "tab_name": "sup"},
                        "created_at": now, "last_activity": now, "ttl": 3600,
                        "queue": [], "last_event": {}, "seq": 0,
                    },
                    {
                        "id": "alive",
                        "scope": {"kind": "tab", "id": "tab_b", "name": "worker-b"},
                        "supervisor": {"terminal": "term_sup", "tab": "tab_sup", "tab_name": "sup"},
                        "created_at": now, "last_activity": now, "ttl": 3600,
                        "queue": [], "last_event": {}, "seq": 0,
                    },
                ],
            }
            notices = mod.tick(reg, topo, now)
            self.assertEqual(len(notices), 2)
            self.assertEqual([x["id"] for x in reg["leases"]], ["alive"])

    def test_install_auto_detects_installed_tools_and_bare_doctor_aligns(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            (home / ".claude").mkdir()
            (home / ".cursor").mkdir()
            # Before install: bare doctor detects claude & cursor and exits 1 (must not mask missing).
            pre = run_cli(td, "doctor")
            self.assertEqual(pre.returncode, 1, pre.stdout + pre.stderr)
            self.assertIn("missing", pre.stdout)
            self.assertIn("Claude Code", pre.stdout)
            self.assertIn("Cursor", pre.stdout)
            self.assertNotIn("Codex", pre.stdout)

            # Install --tools auto -> installs only claude & cursor.
            r = run_cli(td, "install", "--tools", "auto")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertTrue((home / ".claude/settings.json").exists())
            self.assertTrue((home / ".cursor/hooks.json").exists())
            self.assertFalse((home / ".codex/hooks.json").exists())
            self.assertFalse((home / ".gemini/config/hooks.json").exists())

            # Bare doctor AND doctor --tools auto both exit 0.
            doc_bare = run_cli(td, "doctor")
            self.assertEqual(doc_bare.returncode, 0, doc_bare.stdout + doc_bare.stderr)
            doc_auto = run_cli(td, "doctor", "--tools", "auto")
            self.assertEqual(doc_auto.returncode, 0, doc_auto.stdout + doc_auto.stderr)

            # Remove cursor hook -> bare doctor MUST catch the real missing hook and exit 1.
            un = run_cli(td, "uninstall", "--tools", "cursor")
            self.assertEqual(un.returncode, 0, un.stdout + un.stderr)
            doc_missing = run_cli(td, "doctor")
            self.assertEqual(doc_missing.returncode, 1, doc_missing.stdout + doc_missing.stderr)
            self.assertIn("missing", doc_missing.stdout)
            self.assertIn("Cursor", doc_missing.stdout)

            # Explicit --tools core still requires codex & antigravity and exits 1.
            doc_core = run_cli(td, "doctor", "--tools", "core")
            self.assertEqual(doc_core.returncode, 1)

    def test_space_path_hook_execution_idempotent_install_and_uninstall(self):
        import shutil
        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "home"
            home.mkdir()
            spaced_root = Path(td) / "Folder With Spaces"
            (spaced_root / "watchdog").mkdir(parents=True)
            spaced_script = spaced_root / "watchdog" / "agent_watchdog.py"
            shutil.copy2(SCRIPT, spaced_script)

            # Seed unrelated sibling hook in Claude Code and Cursor
            (home / ".claude").mkdir()
            (home / ".claude/settings.json").write_text(json.dumps({
                "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo keep-sibling", "timeout": 5}]}]}
            }))
            (home / ".cursor").mkdir()
            (home / ".cursor/hooks.json").write_text(json.dumps({
                "version": 1, "hooks": {"stop": [{"command": "echo keep-cursor"}]}
            }))

            env = isolated_env(home, {"AGENT_WATCHDOG_PYTHON": sys.executable})
            def run_spaced(*argv):
                return subprocess.run(
                    [sys.executable, "-I", str(spaced_script), *argv],
                    capture_output=True, text=True, env=env, timeout=15,
                )

            # Install twice from space-containing path -> idempotent, no duplicates
            r1 = run_spaced("install", "--tools", "claude,cursor")
            self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
            claude_data1 = json.loads((home / ".claude/settings.json").read_text())
            self.assertEqual(len(claude_data1["hooks"]["Stop"]), 2)
            hook_cmd = claude_data1["hooks"]["Stop"][1]["hooks"][0]["command"]
            self.assertIn("Folder With Spaces", hook_cmd)

            r2 = run_spaced("install", "--tools", "claude,cursor")
            self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
            claude_data2 = json.loads((home / ".claude/settings.json").read_text())
            self.assertEqual(len(claude_data2["hooks"]["Stop"]), 2, "repeat install must not duplicate hook")

            cursor_data2 = json.loads((home / ".cursor/hooks.json").read_text())
            self.assertEqual(len(cursor_data2["hooks"]["stop"]), 2, "repeat cursor install must not duplicate")

            # Doctor passes for space-containing path
            doc = run_spaced("doctor", "--tools", "claude,cursor")
            self.assertEqual(doc.returncode, 0, doc.stdout + doc.stderr)

            # Actually execute the generated hook command via /bin/sh -c!
            # Remove `>/dev/null 2>&1` in a verification variant to prove the exact python script actually ran and printed `{}`!
            exec_normal = subprocess.run(["/bin/sh", "-c", hook_cmd], capture_output=True, text=True, env=env, timeout=10)
            self.assertEqual(exec_normal.returncode, 0)
            probe_cmd = hook_cmd.replace(" >/dev/null 2>&1 || exit 0", "")
            exec_probe = subprocess.run(["/bin/sh", "-c", probe_cmd], input="{}", capture_output=True, text=True, env=env, timeout=10)
            self.assertEqual(exec_probe.returncode, 0, exec_probe.stderr)
            self.assertEqual(exec_probe.stdout.strip(), "{}", "hook from spaced path must actually execute python script")

            # Uninstall cleanly removes ONLY our hook, keeping siblings intact
            un = run_spaced("uninstall", "--tools", "claude,cursor")
            self.assertEqual(un.returncode, 0, un.stdout + un.stderr)
            claude_after = json.loads((home / ".claude/settings.json").read_text())
            self.assertEqual(len(claude_after["hooks"]["Stop"]), 1)
            self.assertEqual(claude_after["hooks"]["Stop"][0]["hooks"][0]["command"], "echo keep-sibling")
            cursor_after = json.loads((home / ".cursor/hooks.json").read_text())
            self.assertEqual(cursor_after["hooks"]["stop"], [{"command": "echo keep-cursor"}])

    def test_adapters_report_honest_isolated_unit_verification(self):
        with tempfile.TemporaryDirectory() as td:
            r = run_cli(td, "adapters", "--json")
            self.assertEqual(r.returncode, 0, r.stderr)
            rows = json.loads(r.stdout)
            self.assertEqual(len(rows), 6)
            for row in rows:
                self.assertEqual(row["verification"], "isolated-unit")


class TestLivenessProbeAndExternalSessions(unittest.TestCase):
    def _make_lease(self, now, kind="tab", scope_id="tab_a", name="worker-a", ttl=14400, stall=1800):
        return {
            "id": "L_probe_1",
            "scope": {"kind": kind, "id": scope_id, "name": name},
            "supervisor": {
                "terminal": "term_sup", "tab": "tab_sup", "tab_name": "sup",
                "workspace": "ws_1", "workspace_name": "work",
            },
            "created_at": now, "last_activity": now, "ttl": ttl, "probe": 120, "stall": stall,
            "queue": [], "last_event": {}, "seq": 0, "targets": {},
        }

    def test_codex_stream_disconnected_overrides_stale_working_and_ignores_historical_error(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            now = time.time()
            # 1. Historical error ABOVE a new user prompt + active Compacting context -> WORKING (not error!)
            resumed_screen = {
                "cursor_visible": True, "cursor_row": 6, "cursor_col": 2,
                "text": "\n".join([
                    "■ stream disconnected before completion: Transport error: network error",
                    "› Please resume from the last checkpoint",
                    "• Resuming now...",
                    "• Compacting context (1m 46s • esc to interrupt)",
                    "",
                    "",
                    "› Ask Codex to do anything",
                ]),
            }
            cls1 = mod.classify_terminal_screen(resumed_screen)
            self.assertEqual(cls1["screen_error"], "")
            self.assertTrue(cls1["active_spinner"])
            self.assertTrue(cls1["long_grace"])

            # Spinner tick (1m 46s -> 2m 05s) must produce IDENTICAL digest (no fake progress!)
            ticked_screen = dict(resumed_screen, text=resumed_screen["text"].replace("1m 46s", "2m 05s"))
            cls2 = mod.classify_terminal_screen(ticked_screen)
            self.assertEqual(cls1["digest"], cls2["digest"])

            # 2. Live disconnect: error banner is in latest turn, spinner gone, program_status stuck on working!
            topo = sample_topo(mod)
            topo.terms["term_a"]["extra"]["program_status"] = [{"app": "codex", "state": "working"}]
            topo.terms["term_a"]["extra"]["last_output"] = {"at_ms": int((now - 60) * 1000)}
            disconnected_screen = {
                "cursor_visible": True, "cursor_row": 3, "cursor_col": 2,
                "text": "\n".join([
                    "• Edited app.js",
                    "■ stream disconnected before completion: Transport error: error decoding response body",
                    "",
                    "› Ask Codex to do anything",
                ]),
            }
            sent = []
            def fake_cmux(*args, **kw):
                if args[:4] == ("--json", "terminal", "term_a", "screen"):
                    return 0, json.dumps(disconnected_screen), ""
                if args[:4] == ("--json", "terminal", "term_sup", "screen"):
                    return 0, json.dumps({"cursor_visible": True, "cursor_row": 0, "cursor_col": 2, "text": "❯ \n──────"}), ""
                if args[:3] == ("--json", "agent", "list"):
                    return 0, json.dumps([{"status": "idle"}]), ""
                if "keys" in args:
                    return 0, "{}", ""
                if "send" in args and "--text" in args:
                    sent.append(args[args.index("--text") + 1])
                    return 0, "", ""
                return 0, "{}", ""

            lease = self._make_lease(now)
            lease["targets"]["term_a"] = {
                "baseline_digest": "old111", "last_digest": "old111",
                "last_progress": now - 120, "last_status": "working",
                "armed": True, "epoch": 1, "idle_strikes": 0, "alerted_fp": "",
            }
            with mod.registry(write=True) as reg:
                reg["leases"].append(lease)

            with mock.patch.object(mod, "cmux", side_effect=fake_cmux):
                alive1 = mod.probe_lease_once("L_probe_1", topo, now)
                alive2 = mod.probe_lease_once("L_probe_1", topo, now + 120)
            self.assertTrue(alive1 and alive2)
            # First probe wakes ONCE with Watchdog Alert; second probe dedupes via persisted fingerprint!
            self.assertEqual(len(sent), 1)
            self.assertIn("[Watchdog Alert]", sent[0])
            self.assertIn("stream disconnected", sent[0])

    def test_missed_hook_two_strikes_and_late_hook_suppression(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            now = time.time()
            lease = self._make_lease(now)
            target = {"id": "term_a", "kind": "terminal", "tab_name": "worker-a"}
            obs_work = {"status": "working", "reason": "working", "reason_key": "working", "digest": "d1", "long_grace": False}
            obs_idle = {"status": "idle", "reason": "idle prompt without hook", "reason_key": "term_idle", "digest": "d2", "long_grace": False}

            self.assertIsNone(mod.apply_target_observation(lease, target, obs_work, now, baseline_only=True))
            # 1st idle probe -> strike 1, wait
            self.assertIsNone(mod.apply_target_observation(lease, target, obs_idle, now + 120))
            # 2nd consecutive idle probe -> fires missed_hook once!
            ev = mod.apply_target_observation(lease, target, obs_idle, now + 240)
            self.assertIsNotNone(ev)
            self.assertEqual(ev[0], "missed_hook")
            # 3rd idle probe -> disarmed, no duplicate
            self.assertIsNone(mod.apply_target_observation(lease, target, obs_idle, now + 360))
            # Late Stop hook arriving 30s later -> suppressed!
            self.assertFalse(mod.record_hook_arrival(lease, "term_a", now + 270))

    def test_workspace_historical_idle_baseline_and_rolling_ttl_and_stall_grace(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            now = time.time()
            lease = self._make_lease(now, kind="workspace", scope_id="ws_1", name="work", ttl=14400, stall=1800)
            idle_tab = {"id": "term_b", "kind": "terminal", "tab_name": "old-idle"}
            obs_idle = {"status": "idle", "reason": "idle", "reason_key": "term_idle", "digest": "h0", "long_grace": False}
            # Historical idle tab at baseline -> armed=False, never fires!
            self.assertIsNone(mod.apply_target_observation(lease, idle_tab, obs_idle, now, baseline_only=True))
            self.assertFalse(lease["targets"]["term_b"]["armed"])
            self.assertIsNone(mod.apply_target_observation(lease, idle_tab, obs_idle, now + 120))
            self.assertIsNone(mod.apply_target_observation(lease, idle_tab, obs_idle, now + 240))

            # Long-running active tab: substantive progress past 4h rolls last_activity forward!
            work_tab = {"id": "term_a", "kind": "terminal", "tab_name": "worker-a"}
            obs_w1 = {"status": "working", "reason": "working", "reason_key": "working", "digest": "step1", "long_grace": False}
            obs_w2 = {"status": "working", "reason": "working", "reason_key": "working", "digest": "step2", "long_grace": False}
            self.assertIsNone(mod.apply_target_observation(lease, work_tab, obs_w1, now, baseline_only=True))
            self.assertIsNone(mod.apply_target_observation(lease, work_tab, obs_w2, now + 15000))
            self.assertEqual(lease["last_activity"], now + 15000)

            # Long-grace (Compacting/xhigh) does NOT stall at 30m (1800s), only >= 90m (5400s)
            obs_grace = {"status": "working", "reason": "working", "reason_key": "working", "digest": "step2", "long_grace": True}
            self.assertIsNone(mod.apply_target_observation(lease, work_tab, obs_grace, now + 15000 + 2000))
            ev_stall = mod.apply_target_observation(lease, work_tab, obs_grace, now + 15000 + 5500)
            self.assertIsNotNone(ev_stall)
            self.assertEqual(ev_stall[0], "stall")
            # Same stall fingerprint does not re-fire
            self.assertIsNone(mod.apply_target_observation(lease, work_tab, obs_grace, now + 15000 + 6000))

    def test_claude_ide_badge_disconnect_and_external_claude_session(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            # 1. Claude Code in cmux connected to Antigravity IDE: badge prompt + API Error fetch failed
            claude_err_screen = {
                "cursor_visible": True, "cursor_row": 3, "cursor_col": mod.display_width("❯ [⧉ In [id].tsx] "),
                "text": "\n".join([
                    "❯ fix the login bug",
                    "⎿ API Error: fetch failed (status 529 overloaded)",
                    "",
                    "❯ [⧉ In [id].tsx] ",
                    "──────────────────────────",
                ]),
            }
            cls = mod.classify_terminal_screen(claude_err_screen)
            self.assertTrue(cls["prompt_idle"])
            self.assertIn("fetch failed", cls["screen_error"])

            # 2. External Claude Code session (--claude-session, e.g. Antigravity IDE)
            sid = "11112222-3333-4444-5555-666677778888"
            proj = Path(td) / ".claude/projects/demo-proj"
            proj.mkdir(parents=True)
            jpath = proj / ("%s.jsonl" % sid)
            jpath.write_text(
                json.dumps({"type": "ai-title", "aiTitle": "IDE Bugfix"}) + "\n"
                + json.dumps({"type": "assistant", "message": {"stop_reason": "tool_use"}}) + "\n"
            )
            self.assertEqual(mod.claude_session_title(sid), "IDE Bugfix")
            st1 = mod.claude_session_state(sid)
            self.assertEqual(st1["status"], "working")

            # Append API error record -> detected as error
            with jpath.open("a") as fh:
                fh.write(json.dumps({"type": "assistant", "isApiErrorMessage": True, "error": "connection reset"}) + "\n")
                fh.write(json.dumps({"type": "cost-state"}) + "\n")
            st2 = mod.claude_session_state(sid)
            self.assertEqual(st2["status"], "error")
            self.assertIn("connection reset", st2["reason"])

            # Append clean turn completion -> detected as idle (claude_done)
            with jpath.open("a") as fh:
                fh.write(json.dumps({"type": "system", "subtype": "turn_duration"}) + "\n")
                fh.write(json.dumps({"type": "last-prompt"}) + "\n")
            st3 = mod.claude_session_state(sid)
            self.assertEqual(st3["status"], "idle")
            self.assertEqual(st3["reason_key"], "claude_done")

            # Hook fast-path spawns --claude-session ONLY when registered as claude_session
            spawned = []
            lease = self._make_lease(time.time(), kind="claude_session", scope_id=sid, name="IDE Bugfix")
            with mod.registry(write=True) as reg:
                reg["leases"].append(lease)
            with mock.patch.object(mod, "hook_spawn", side_effect=lambda a: spawned.append(a)), \
                 mock.patch.object(mod, "read_stdin", return_value=json.dumps({
                     "session_id": sid, "transcript_path": str(jpath), "hook_event_name": "Stop",
                 }).encode()):
                mod.hook()
            self.assertEqual(spawned, [["--claude-session", sid]])

    def test_agy_session_three_states_and_deregister_pending_log(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            sid = "99998888-7777-6666-5555-444433332222"
            tpath = Path(td) / ".gemini/antigravity/brain" / sid / ".system_generated/logs/transcript_full.jsonl"
            tpath.parent.mkdir(parents=True)
            tpath.write_text(json.dumps({"step_index": 3, "type": "TOOL_CALL", "status": "RUNNING"}) + "\n")
            self.assertEqual(mod.agy_session_state(sid)["status"], "working")

            with tpath.open("a") as fh:
                fh.write(json.dumps({"step_index": 4, "type": "ERROR_MESSAGE", "error": "network timeout"}) + "\n")
            self.assertEqual(mod.agy_session_state(sid)["status"], "error")

            with tpath.open("a") as fh:
                fh.write(json.dumps({"step_index": 5, "type": "PLANNER_RESPONSE", "status": "DONE"}) + "\n")
            self.assertEqual(mod.agy_session_state(sid)["status"], "idle")

            # Expiry records undelivered work in the local log without an OS notification.
            now = time.time()
            lease = self._make_lease(now)
            lease["queue"].append({"terminal": "term_a", "name": "worker-a", "at": now, "count": 1, "seqs": [1]})
            reg = {"version": 1, "leases": [lease]}
            with mock.patch.object(mod, "log") as log:
                self.assertEqual(mod.deregister(reg, lease, "expired", None), lease["id"])
            log.assert_called_once()
            self.assertIn("worker-a", log.call_args.args[0])
            self.assertIn("expired", log.call_args.args[0])
            self.assertEqual(reg["leases"], [])

    def test_codex_audit_eight_edge_cases(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            now = time.time()
            # #1: topo=None with external agy_session error must NOT crash; keeps alert queued for retry
            sid = "77776666-5555-4444-3333-222211110000"
            tpath = Path(td) / ".gemini/antigravity/brain" / sid / ".system_generated/logs/transcript_full.jsonl"
            tpath.parent.mkdir(parents=True)
            tpath.write_text(json.dumps({"step_index": 2, "type": "ERROR_MESSAGE", "error": "net drop"}) + "\n")
            lease1 = self._make_lease(now, kind="agy_session", scope_id=sid, name="ext-agy")
            with mod.registry(write=True) as reg:
                reg["leases"].append(lease1)
            self.assertTrue(mod.probe_lease_once("L_probe_1", None, now))
            q1 = mod.read_registry()["leases"][0]["queue"]
            self.assertEqual(len(q1), 1)
            self.assertEqual(q1[0]["kind"], "error")

            # #2: Armed target vanished + supervisor busy -> alert enqueued, tick defers deregistration via closing_since
            topo_gone = mod.Topology({
                "agents": [],
                "workspaces": [{"id": "ws_1", "name": "work"}],
                "screens": [{"id": "scr_1", "workspace_id": "ws_1"}],
                "panes": [{"id": "pane_1", "screen_id": "scr_1"}],
                "tabs": [{"id": "tab_sup", "pane_id": "pane_1", "name": "sup", "content_id": "term_sup"}],
                "terminals": [{"id": "term_sup", "tab_id": "tab_sup", "lifecycle": "running", "extra": {"agent": "claude"}}],
            })
            lease2 = self._make_lease(now, kind="tab", scope_id="tab_a", name="worker-a")
            lease2["id"] = "L_vanish"
            lease2["targets"]["term_a"] = {
                "baseline_digest": "d1", "last_digest": "d1", "last_progress": now - 60,
                "last_status": "working", "armed": True, "epoch": 1, "idle_strikes": 0, "alerted_fp": "",
            }
            with mod.registry(write=True) as reg:
                reg["leases"] = [lease2]
            with mock.patch.object(mod, "cmux", return_value=(0, json.dumps([{"status": "working"}]), "")):
                alive = mod.probe_lease_once("L_vanish", topo_gone, now)
            self.assertTrue(alive, "lease with undelivered vanish alert must not be dropped immediately while supervisor busy")
            cur2 = mod.read_registry()["leases"][0]
            self.assertEqual(len(cur2["queue"]), 1)
            self.assertIn("closing_since", cur2)

            # #3: Stale outside-lock observation dropped if hook updated epoch concurrently
            lease3 = self._make_lease(now, kind="tab", scope_id="tab_a", name="worker-a")
            lease3["id"] = "L_race"
            lease3["targets"]["term_a"] = {
                "baseline_digest": "d1", "last_digest": "d1", "last_progress": now - 60,
                "last_status": "working", "armed": True, "epoch": 1, "idle_strikes": 0, "alerted_fp": "",
            }
            with mod.registry(write=True) as reg:
                reg["leases"] = [lease3]
            topo_live = sample_topo(mod)
            def race_observe(topo_arg, target_arg, now_arg):
                with mod.registry(write=True) as reg_inner:
                    mod.record_hook_arrival(reg_inner["leases"][0], "term_a", now_arg)
                return {"status": "error", "reason": "stale disconnect", "reason_key": "disconnect",
                        "digest": "d1", "stream_rev": "10", "long_grace": False}
            with mock.patch.object(mod, "observe_target", side_effect=race_observe):
                mod.probe_lease_once("L_race", topo_live, now)
            self.assertEqual(mod.read_registry()["leases"][0]["queue"], [], "stale error sample must be discarded")

            # #4: Next-turn Stop hook within 180s with NEW stream_rev must NOT be suppressed
            lease4 = self._make_lease(now)
            t4 = {"id": "term_a", "kind": "terminal", "tab_name": "worker-a"}
            mod.apply_target_observation(lease4, t4, {"status": "working", "digest": "a", "stream_rev": "100", "long_grace": False}, now, baseline_only=True)
            mod.apply_target_observation(lease4, t4, {"status": "idle", "reason": "idle", "reason_key": "term_idle", "digest": "a2", "stream_rev": "105", "long_grace": False}, now + 10)
            ev4 = mod.apply_target_observation(lease4, t4, {"status": "idle", "reason": "idle", "reason_key": "term_idle", "digest": "a2", "stream_rev": "105", "long_grace": False}, now + 20)
            self.assertEqual(ev4[0], "missed_hook")
            # Same stream_rev -> suppressed (late hook for same turn)
            self.assertFalse(mod.record_hook_arrival(lease4, "term_a", now + 40, current_rev="105"))
            # Different stream_rev -> real next turn, MUST NOT suppress!
            self.assertTrue(mod.record_hook_arrival(lease4, "term_a", now + 50, current_rev="112"))

            # #5: New workspace tab discovered dynamically: first-seen working renews TTL, first-seen error alerts
            lease5 = self._make_lease(now - 14000, kind="workspace", scope_id="ws_1", name="work", ttl=14400)
            mod.apply_target_observation(lease5, {"id": "term_new_work", "kind": "terminal"}, {"status": "working", "digest": "w1", "long_grace": False}, now, baseline_only=False)
            self.assertEqual(lease5["last_activity"], now)
            ev5 = mod.apply_target_observation(lease5, {"id": "term_new_err", "kind": "terminal"}, {"status": "error", "reason": "crashed", "reason_key": "disconnect", "digest": "e1", "long_grace": False}, now, baseline_only=False)
            self.assertIsNotNone(ev5)
            self.assertEqual(ev5[0], "error")

            # #6: Vanished input box doesn't chop latest turn, AND newer disconnect beats older spinner line
            scr6 = {
                "cursor_visible": False, "cursor_row": 0, "cursor_col": 0,
                "text": "\n".join([
                    "❯ run deployment",
                    "• Working (12s • esc to interrupt)",
                    "■ stream disconnected before completion: Transport error",
                ]),
            }
            cls6 = mod.classify_terminal_screen(scr6)
            self.assertIn("stream disconnected", cls6["screen_error"])
            self.assertFalse(cls6["active_spinner"])

            # #7: Appending Claude bookkeeping cost-state does NOT alter digest
            csid = "aaaa1111-2222-3333-4444-555566667777"
            cproj = Path(td) / ".claude/projects/p2"
            cproj.mkdir(parents=True)
            cfile = cproj / ("%s.jsonl" % csid)
            cfile.write_text(json.dumps({"type": "system", "subtype": "turn_duration", "uuid": "u-1"}) + "\n")
            d_before = mod.claude_session_state(csid)["digest"]
            with cfile.open("a") as fh:
                fh.write(json.dumps({"type": "cost-state", "cost": 0.12}) + "\n")
                fh.write(json.dumps({"type": "last-prompt", "prompt": "hi"}) + "\n")
            d_after = mod.claude_session_state(csid)["digest"]
            self.assertEqual(d_before, d_after)

            # #8: External Claude non-Stop hook event must NOT spawn worker
            spawned8 = []
            l8 = self._make_lease(now, kind="claude_session", scope_id=csid, name="IDE")
            with mod.registry(write=True) as reg:
                reg["leases"] = [l8]
            with mock.patch.object(mod, "hook_spawn", side_effect=lambda a: spawned8.append(a)), \
                 mock.patch.object(mod, "read_stdin", return_value=json.dumps({
                     "session_id": csid, "transcript_path": str(cfile), "hook_event_name": "PreToolUse",
                 }).encode()):
                mod.hook()
            self.assertEqual(spawned8, [])


    def test_fast_turn_after_hook(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            now = time.time()
            target = {"id": "a"}
            lease = {}
            work = {"status": "working", "digest": "before"}
            idle = {"status": "idle", "digest": "first", "reason_key": "term_idle"}
            mod.apply_target_observation(lease, target, work, now, baseline_only=True)
            mod.record_hook_arrival(lease, "a", now + 1, current_digest="first")
            assert mod.apply_target_observation(lease, target, idle, now + 5) is None
            mod.apply_target_observation(lease, target, dict(work, digest="next"), now + 8)
            done = dict(idle, digest="second")
            assert mod.apply_target_observation(lease, target, done, now + 60) is None
            event = mod.apply_target_observation(lease, target, done, now + 180)
            assert event and event[0] == "missed_hook"
            assert mod.apply_target_observation(lease, target, done, now + 300) is None

            lease = {}
            mod.apply_target_observation(lease, target, work, now, baseline_only=True)
            mod.record_hook_arrival(lease, "a", now + 1, current_digest="first")
            for dt in (240, 360):
                assert mod.apply_target_observation(lease, target, idle, now + dt) is None
            assert mod.apply_target_observation(lease, target, done, now + 480) is None
            assert mod.apply_target_observation(lease, target, done, now + 600)[0] == "missed_hook"


    def test_first_read_and_exit(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            now = time.time()
            target = {"id": "a"}
            for initial, status, key, expected in (
                    ("unknown", "error", "claude_error", "error"),
                    ("unknown", "idle", "agy_done", "missed_hook"),
                    ("idle", "error", "exited", "error")):
                lease = {}
                mod.apply_target_observation(lease, target, {"status": initial}, now, baseline_only=True)
                result = {"status": status, "reason_key": key, "digest": "" if key == "exited" else "new"}
                event = mod.apply_target_observation(lease, target, result, now + 120)
                assert event and event[0] == expected, key
                assert mod.apply_target_observation(lease, target, result, now + 240) is None


    def test_spinner_and_prose(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            def screen(body):
                return mod.classify_terminal_screen({
                    "text": body + "\n> \n────", "cursor_row": body.count("\n") + 1,
                    "cursor_col": 2, "cursor_visible": True,
                })
            first = screen("step 1\n⡿  Working... 25s\n└ Tip: Use /help")
            second = screen("step 1\n⣷  Working... 36s\n└ Tip: Use /diff")
            assert first["active_spinner"] and second["active_spinner"]
            assert first["digest"] == second["digest"]
            assert second["digest"] != screen("step 2\n⣷  Working... 36s")["digest"]
            assert not screen("Fixed stream disconnected handling, tested API Error detection.")["screen_error"]
            assert screen("■ stream disconnected before completion")["screen_error"]


    def test_cmux_null_working_below(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            row = {"sessionId": "s", "status": "idle", "workingBelow": None,
                   "subagentsRunning": 0, "turnCount": 1, "transcriptSeq": 10}
            target = {"id": "conv:s", "session_id": "s", "kind": "conversation"}
            def read():
                return mod.observe_target(None, target, time.time())
            mod.cmux = lambda *args: (0, json.dumps({"sessions": [row]}), "")
            assert read()["status"] == "idle"
            row["subagentsRunning"] = 1
            assert read()["status"] == "working"
            row.update(subagentsRunning=0, status="working")
            before = read()
            row["transcriptSeq"] += 5
            assert before["digest"] != read()["digest"]
            row.update(status="idle", **{"lastTurn.status": "failed"})
            assert read()["status"] == "error"


    def test_external_terminal_records(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            sid = "abcdef12-3456-7890-abcd-ef1234567890"
            logs = mod.AGY_DATA_DIRS[0] / "brain" / sid / ".system_generated/logs"
            logs.mkdir(parents=True)
            path = logs / "transcript_full.jsonl"
            for status in ("CANCELED", "CANCELLED", "DONE"):
                path.write_text(json.dumps({"type": "PLANNER_RESPONSE", "status": status,
                                            "content": "x" * 140000}) + "\n")
                info = mod.agy_session_state(sid)
                assert info and info["status"] == ("idle" if status == "DONE" else "error")
            path.rename(logs / "transcript.jsonl")
            assert mod.agy_session_state(sid)["status"] == "idle"

            proj = mod.CLAUDE_PROJECTS_DIR / "ide"
            proj.mkdir(parents=True)
            log = proj / (sid + ".jsonl")
            def write(*events):
                with log.open("a") as fh:
                    for event in events:
                        fh.write(json.dumps(event) + "\n")
                return mod.claude_session_state(sid)

            canceled = write({"type": "user", "interruptedByCancel": True},
                             {"type": "agent-name"}, {"type": "cost-state"})
            assert canceled["status"] == "error"
            end = write({"type": "assistant", "uuid": "a1", "message": {"stop_reason": "end_turn"}})
            assert end["status"] == "idle"
            now = time.time()
            lease = {}
            target = {"id": "c"}
            mod.apply_target_observation(lease, target, {"status": "working", "digest": "a"}, now, baseline_only=True)
            mod.record_hook_arrival(lease, "c", now + 1, current_digest=end["digest"])
            assert mod.apply_target_observation(lease, target, end, now + 201) is None
            for entry in ({"type": "attachment"}, {"type": "system", "subtype": "stop_hook_summary"},
                          {"type": "system", "subtype": "turn_duration"}, {"type": "file-history-snapshot"},
                          {"type": "agent-name"}, {"type": "agent-setting"}, {"type": "custom-title"},
                          {"type": "continued-in"}, {"type": "system", "subtype": "local_command"},
                          {"type": "system", "subtype": "compact_boundary"},
                          {"type": "user", "isCompactSummary": True, "isVisibleInTranscriptOnly": True},
                          {"type": "system", "subtype": "informational"}):
                more = write(entry)
                assert more["status"] == "idle", entry
                assert more["digest"] == end["digest"], entry
                assert mod.apply_target_observation(lease, target, more, now + 320) is None
            next_end = write({"type": "user"}, {"type": "assistant", "uuid": "a2",
                                                "message": {"stop_reason": "end_turn"}})
            assert mod.apply_target_observation(lease, target, next_end, now + 420)[0] == "missed_hook"
            assert write({"type": "api-request"})["status"] == "working"
            assert write({"type": "user", "message": {"content": "[Request interrupted by user]"}})["status"] == "error"
            assert write({"type": "user", "message": {"content": [{"type": "text", "text": "[Request interrupted by user for tool use]"}]}})["status"] == "error"
            assert write({"type": "assistant", "isAbortedMidStream": True})["status"] == "error"
            assert write({"type": "assistant", "uuid": "a3", "message": {"stop_reason": "end_turn"}},
                         {"type": "system", "subtype": "turn_duration"},
                         {"type": "attachment", "data": "x" * 300000},
                         {"type": "user", "message": {"content": "<local-command-stdout>ok"}})["status"] == "idle"


    def test_late_stop_after_error(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            sid = "11111111-2222-3333-4444-555555555555"
            proj = mod.CLAUDE_PROJECTS_DIR / "test"
            proj.mkdir(parents=True)
            (proj / (sid + ".jsonl")).write_text(json.dumps({"type": "user", "interruptedByCancel": True}))
            lease = self._make_lease(time.time())
            lease["scope"] = {"kind": "claude_session", "id": sid, "name": "test"}
            with mod.registry(write=True) as reg:
                reg["leases"].append(lease)
            topo = sample_topo(mod)
            mod.snapshot = lambda: topo
            mod.flush_supervisor_batches = lambda *args, **kwargs: []
            args = mod.argparse.Namespace(terminal=None, claude_session=sid)
            mod.probe_lease_once(lease["id"], topo, time.time())
            mod.cmd_worker(args)
            mod.probe_lease_once(lease["id"], topo, time.time())
            queue = mod.read_registry()["leases"][0]["queue"]
            assert [(q.get("kind"), q["count"]) for q in queue] == [("error", 1)]
            target = {"id": "term_a"}
            now = time.time()
            mod.apply_target_observation(lease, target, {"status": "working", "digest": "busy"}, now)
            error = {"status": "error", "reason_key": "disconnect", "digest": "err", "stream_rev": "5"}
            assert mod.apply_target_observation(lease, target, error, now + 1)[0] == "error"
            assert not mod.record_hook_arrival(lease, "term_a", now + 5, current_rev="5")
            assert mod.record_hook_arrival(lease, "term_a", now + 10, current_rev="8")
            finished = {"status": "idle", "reason_key": "claude_done", "mtime": now + 11, "digest": "result"}
            mod.apply_target_observation(lease, target, {"status": "working", "digest": "next"}, now + 10.5)
            assert mod.apply_target_observation(lease, target, finished, now + 11.1) is None
            assert mod.record_hook_arrival(lease, "term_a", now + 11.5, current_digest="result")
            assert mod.apply_target_observation(lease, target, finished, now + 131) is None
            assert mod.apply_target_observation(lease, target, dict(finished, digest="new"), now + 251)[0] == "missed_hook"


    def test_reflow_does_not_renew_or_wake_and_same_text_new_input_still_wakes(self):
        import textwrap
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            reply = (
                "Completed verification of both live and public watchdog scripts; "
                "all checks passed cleanly with zero warnings."
            )

            def make_screen(text, width):
                wrapped = []
                for para in text.split("\n"):
                    wrapped.extend(textwrap.wrap(para, width=width, break_long_words=True, break_on_hyphens=False) or [""])
                lines = wrapped + ["", "❯ ", "─" * width]
                return {
                    "text": "\n".join(lines),
                    "cursor_row": len(wrapped) + 1,
                    "cursor_col": 2,
                    "cursor_visible": True,
                }

            c172 = mod.classify_terminal_screen(make_screen(reply, 172))
            c72 = mod.classify_terminal_screen(make_screen(reply, 72))
            self.assertTrue(c172["prompt_idle"])
            self.assertTrue(c72["prompt_idle"])
            self.assertEqual(c172["digest"], c72["digest"])

            # Multi-line output wrapping past 16 rows + CJK/URL mid-word wrap must keep identical digest.
            long_reply = "\n".join(
                "Item %02d verified: https://example.com/agent-toolkit/verify/step-%02d/report-ok-status-summary" % (i, i)
                for i in range(12)
            )
            self.assertEqual(
                mod.classify_terminal_screen(make_screen(long_reply, 172))["digest"],
                mod.classify_terminal_screen(make_screen(long_reply, 72))["digest"],
            )

            target = {"id": "term_a", "kind": "terminal"}
            for widths in ((172, 172, 172), (172, 72, 72)):
                lease = {"last_activity": 100}
                mod.apply_target_observation(lease, target, {"status": "working", "digest": "work", "input_at": 80}, 90, baseline_only=True)
                mod.record_hook_arrival(lease, "term_a", 100, current_rev="10", current_digest="")
                lease["last_activity"] = 100
                for t, w in zip((120, 240, 360), widths):
                    cls = mod.classify_terminal_screen(make_screen(reply, w))
                    obs = {"status": "idle", "reason_key": "term_idle", "digest": cls["digest"], "input_at": 80}
                    self.assertIsNone(mod.apply_target_observation(lease, target, obs, t))
                self.assertEqual(lease["last_activity"], 100)
                self.assertFalse(lease["targets"]["term_a"]["armed"])

            # Genuine new turn with the exact same reply text (new input_at after settled idle) must still wake.
            lease_same = {"last_activity": 100}
            mod.apply_target_observation(lease_same, target, {"status": "working", "digest": "work", "input_at": 80}, 90, baseline_only=True)
            mod.record_hook_arrival(lease_same, "term_a", 100, current_rev="10", current_digest="")
            lease_same["last_activity"] = 100
            d_same = c172["digest"]
            self.assertIsNone(mod.apply_target_observation(lease_same, target, {"status": "idle", "reason_key": "term_idle", "digest": d_same, "input_at": 80}, 120))
            self.assertIsNone(mod.apply_target_observation(lease_same, target, {"status": "idle", "reason_key": "term_idle", "digest": d_same, "input_at": 200}, 240))
            self.assertEqual(lease_same["last_activity"], 240)
            ev_same = mod.apply_target_observation(lease_same, target, {"status": "idle", "reason_key": "term_idle", "digest": d_same, "input_at": 200}, 360)
            self.assertIsNotNone(ev_same)
            self.assertEqual(ev_same[0], "missed_hook")
            self.assertIsNone(mod.apply_target_observation(lease_same, target, {"status": "idle", "reason_key": "term_idle", "digest": d_same, "input_at": 200}, 480))

            # Genuine new turn with different output and disconnect after idle must both still alert.
            lease_new = {"last_activity": 100}
            mod.apply_target_observation(lease_new, target, {"status": "working", "digest": "work", "input_at": 80}, 90, baseline_only=True)
            mod.record_hook_arrival(lease_new, "term_a", 100, current_rev="10", current_digest="")
            self.assertIsNone(mod.apply_target_observation(lease_new, target, {"status": "idle", "reason_key": "term_idle", "digest": d_same, "input_at": 80}, 120))
            d_new = mod.classify_terminal_screen(make_screen(reply + " Second round done.", 72))["digest"]
            self.assertIsNone(mod.apply_target_observation(lease_new, target, {"status": "idle", "reason_key": "term_idle", "digest": d_new, "input_at": 200}, 240))
            ev_new = mod.apply_target_observation(lease_new, target, {"status": "idle", "reason_key": "term_idle", "digest": d_new, "input_at": 200}, 360)
            self.assertIsNotNone(ev_new)
            self.assertEqual(ev_new[0], "missed_hook")

            err_cls = mod.classify_terminal_screen(make_screen("■ stream disconnected before completion: Transport error", 72))
            self.assertIn("stream disconnected", err_cls["screen_error"])
            ev_err = mod.apply_target_observation(lease_new, target, {"status": "error", "reason": err_cls["screen_error"], "reason_key": "disconnect", "digest": err_cls["digest"], "input_at": 200}, 480)
            self.assertIsNotNone(ev_err)
            self.assertEqual(ev_err[0], "error")

            # Finite-height viewport clipping: 14 CJK+URL lines wrapped at display width 2,
            # fixed 26-row pane keeping last 25 rows; narrowing 172->72 clips top rows out of viewport.
            import unicodedata

            def wrap_cjk(line, width):
                out, cur, w = [], [], 0
                for ch in line:
                    cw = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
                    if w + cw > width and cur:
                        out.append("".join(cur))
                        cur, w = [ch], cw
                    else:
                        cur.append(ch)
                        w += cw
                if cur:
                    out.append("".join(cur))
                return out or [""]

            def make_viewport(items, width, max_rows=25):
                wrapped = []
                for ln in items:
                    wrapped.extend(wrap_cjk(ln, width))
                footer = ["", "─" * width, "> ", "─" * width, "Context 45% used", "cwd ~/demo"]
                vis = (wrapped + footer)[-max_rows:]
                pr = next(i for i, l in enumerate(vis) if l == "> ")
                return {"text": "\n".join(vis), "cursor_row": pr, "cursor_col": 2, "cursor_visible": True}

            items14 = [
                "项目 %02d 的结果已确认，详情见 https://example.com/detail/%02d，下一项已核对。" % (i, i)
                for i in range(1, 15)
            ]
            for widths in ((172, 72, 72, 172), (72, 172, 72)):
                lv = {"last_activity": 100}
                mod.apply_target_observation(lv, target, {"status": "working", "digest": "w", "input_at": 80}, 90, baseline_only=True)
                mod.record_hook_arrival(lv, "term_a", 100, current_rev="10", current_digest="")
                lv["last_activity"] = 100
                for idx, w in enumerate(widths):
                    t = 120 + idx * 120
                    cls = mod.classify_terminal_screen(make_viewport(items14, w, 25))
                    self.assertTrue(cls["prompt_idle"])
                    obs = {"status": "idle", "reason_key": "term_idle", "digest": cls["digest"], "input_at": 80}
                    self.assertIsNone(mod.apply_target_observation(lv, target, obs, t))
                self.assertEqual(lv["last_activity"], 100)
                self.assertFalse(lv["targets"]["term_a"]["armed"])

            # Real new output appended after narrowing (or middle-line edit) must still trigger missed_hook.
            lv_real = {"last_activity": 100}
            mod.apply_target_observation(lv_real, target, {"status": "working", "digest": "w", "input_at": 80}, 90, baseline_only=True)
            mod.record_hook_arrival(lv_real, "term_a", 100, current_rev="10", current_digest="")
            lv_real["last_activity"] = 100
            c_v172 = mod.classify_terminal_screen(make_viewport(items14, 172, 25))
            c_v72 = mod.classify_terminal_screen(make_viewport(items14, 72, 25))
            self.assertIsNone(mod.apply_target_observation(lv_real, target, {"status": "idle", "reason_key": "term_idle", "digest": c_v172["digest"], "input_at": 80}, 120))
            self.assertIsNone(mod.apply_target_observation(lv_real, target, {"status": "idle", "reason_key": "term_idle", "digest": c_v72["digest"], "input_at": 80}, 240))
            self.assertEqual(lv_real["last_activity"], 100)
            items15 = items14 + ["项目 15 的结果已确认，详情见 https://example.com/detail/15，下一项已核对。"]
            c_v72_new = mod.classify_terminal_screen(make_viewport(items15, 72, 25))
            self.assertIsNone(mod.apply_target_observation(lv_real, target, {"status": "idle", "reason_key": "term_idle", "digest": c_v72_new["digest"], "input_at": 80}, 360))
            self.assertEqual(lv_real["last_activity"], 360)
            ev_vnew = mod.apply_target_observation(lv_real, target, {"status": "idle", "reason_key": "term_idle", "digest": c_v72_new["digest"], "input_at": 80}, 480)
            self.assertIsNotNone(ev_vnew)
            self.assertEqual(ev_vnew[0], "missed_hook")

            items_mid = list(items14)
            items_mid[10] = "项目 11 的结果发生变更，详情见 https://example.com/detail/11，待复核。"
            c_mid = mod.classify_terminal_screen(make_viewport(items_mid, 72, 25))
            self.assertEqual(mod._screen_digest_relation(c_v172["digest"], c_mid["digest"]), "different")


    def test_idle_resize_with_truncated_output(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            topo = sample_topo(mod)
            target = {"kind": "terminal", "id": "term_a"}
            term = topo.terms["term_a"]
            program = {"app": "antigravity", "state": "done", "updated_seq": "107", "updated_at_ms": "100000"}
            term["extra"].update(program_status=[program], last_input={"at_ms": 80000})

            def idle(now, width, result="Report saved"):
                # Resizing shortens both a tool summary and a filename.
                tool = "● Called 4 tools (read, search, inspect...)" if width == 80 else "● Called 4 tools (read, search...)"
                filename = "example.html" if width == 80 else "example.htm"
                lines = [tool, result, filename, "─" * width, ">", "─" * width]
                screen = dict(cols=width, rows=32, cursor_row=4, cursor_col=2, cursor_visible=True, text="\n".join(lines))
                term["stream_revision"] = str(now)
                term["extra"]["last_output"] = {"at_ms": (now - 10) * 1000}
                mod.cmux = lambda *args: (0, json.dumps(screen), "")
                return mod.observe_target(topo, target, now)

            lease = {"last_activity": 100}
            mod.record_hook_arrival(lease, "term_a", 100, current_rev="10")
            for now, width in [(120, 80), (240, 68), (360, 68), (480, 80), (600, 80)]:
                event = mod.apply_target_observation(lease, target, idle(now, width), now)
                assert event is None, (now, event)
                assert lease["last_activity"] == 100, (now, lease["last_activity"])
                assert not lease["targets"]["term_a"]["armed"]
                lease = json.loads(json.dumps(lease))

            # A real next turn can finish between probes, including during a resize.
            program["updated_seq"] = "109"
            assert mod.apply_target_observation(lease, target, idle(720, 68, "New report"), 720) is None
            assert lease["last_activity"] == 720
            # A resize between the two idle samples must not reset or delay the alert.
            event = mod.apply_target_observation(lease, target, idle(840, 80, "New report"), 840)
            assert event and event[0] == "missed_hook"

            # A late hook after another redraw still belongs to the same fallback.
            assert mod.apply_target_observation(lease, target, idle(870, 68, "New report"), 870) is None
            assert not mod.record_hook_arrival(lease, "term_a", 880, current_rev="870")

            # A resize with the same result must not hide a new input.
            term["extra"]["last_input"] = {"at_ms": 900000}
            assert mod.apply_target_observation(lease, target, idle(960, 80, "New report"), 960) is None
            assert lease["last_activity"] == 960
            event = mod.apply_target_observation(lease, target, idle(1080, 80, "New report"), 1080)
            assert event and event[0] == "missed_hook"

            # Preserve the screen-based fallback if cmux has no completion marker.
            term["extra"]["program_status"] = []
            assert mod.apply_target_observation(lease, target, idle(1200, 68, "Another reply"), 1200) is None
            assert lease["last_activity"] == 1200

    def test_agy_network_error_banner_and_prose_guard(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            now = time.time()
            topo = sample_topo(mod)
            topo.terms["term_a"]["extra"]["last_output"] = {"at_ms": int((now - 60) * 1000)}
            topo.terms["term_a"]["extra"]["last_input"] = {"at_ms": int((now - 90) * 1000)}
            target = {"id": "term_a", "kind": "terminal"}

            def make_scr(body):
                lines = body.split("\n") + ["", "> ", "─" * 60]
                return {"text": "\n".join(lines), "cursor_row": len(lines) - 2, "cursor_col": 2, "cursor_visible": True}

            err_scr = make_scr(
                "❯ check report\n"
                "⚠ There was a network issue connecting to the server, please try again.\n"
                "Error ID: 00000000-0000-0000-0000-000000000001"
            )
            err_scr_fe0f = make_scr(
                "❯ check report\n"
                "⚠️ There was a network issue connecting to the server, please try again.\n"
                "Error ID: 00000000-0000-0000-0000-000000000002"
            )
            err_scr_wrap40 = make_scr(
                "❯ check report\n"
                "⚠ There was a network issue connecting\n"
                "to the server, please try again.\n"
                "Error ID: 00000000-0000-0000-0000-\n"
                "000000000003"
            )
            prose_scr = make_scr(
                "❯ explain fix\n"
                "Handled quoted banner '⚠ There was a network issue connecting to the server, please try again.' cleanly."
            )
            prose_line_start = make_scr(
                "❯ status update\n"
                "There was a network issue earlier, but it is resolved.\n"
                "The upload succeeded and all checks passed."
            )
            prose_standalone_quote = make_scr(
                "❯ diagnostics\n"
                "⚠ There was a network issue connecting to the server, please try again.\n"
                "All checks passed."
            )
            prose_quote_with_id = make_scr(
                "❯ diagnostics\n"
                "⚠ There was a network issue connecting to the server, please try again.\n"
                "Error ID: 00000000-0000-0000-0000-000000000001\n"
                "Fixed and all checks passed."
            )
            resumed_scr = make_scr(
                "⚠ There was a network issue connecting to the server, please try again.\n"
                "Error ID: 00000000-0000-0000-0000-000000000001\n"
                "❯ please continue\n"
                "All checks completed cleanly."
            )

            cur_screen = [err_scr]
            mod.cmux = lambda *args: (0, json.dumps(cur_screen[0]), "")

            obs1 = mod.observe_target(topo, target, now)
            self.assertEqual(obs1["status"], "error")
            self.assertEqual(obs1["reason_key"], "disconnect")
            cur_screen[0] = err_scr_fe0f
            obs_fe0f = mod.observe_target(topo, target, now)
            self.assertEqual(obs_fe0f["status"], "error")
            cur_screen[0] = err_scr_wrap40
            obs_wrap = mod.observe_target(topo, target, now)
            self.assertEqual(obs_wrap["status"], "error")
            self.assertEqual(obs_wrap["reason_key"], "disconnect")

            lease = {"last_activity": now - 30}
            mod.apply_target_observation(lease, target, {"status": "working", "digest": "w0", "input_at": now - 90}, now - 30, baseline_only=True)
            ev1 = mod.apply_target_observation(lease, target, obs1, now)
            self.assertIsNotNone(ev1)
            self.assertEqual(ev1[0], "error")
            self.assertIsNone(mod.apply_target_observation(lease, target, obs1, now + 120))

            cur_screen[0] = resumed_scr
            topo.terms["term_a"]["extra"]["last_input"] = {"at_ms": int((now + 150) * 1000)}
            obs_next = mod.observe_target(topo, target, now + 240)
            self.assertEqual(obs_next["status"], "idle")
            self.assertIsNone(mod.apply_target_observation(lease, target, obs_next, now + 240))
            ev_next = mod.apply_target_observation(lease, target, obs_next, now + 360)
            self.assertIsNotNone(ev_next)
            self.assertEqual(ev_next[0], "missed_hook")

            for scr in (prose_scr, prose_line_start, prose_standalone_quote, prose_quote_with_id):
                cur_screen[0] = scr
                topo.terms["term_a"]["extra"]["last_input"] = {"at_ms": int((now - 90) * 1000)}
                obs_p = mod.observe_target(topo, target, now + 480)
                self.assertEqual(obs_p["status"], "idle")
                l_ok = {"last_activity": now}
                mod.apply_target_observation(l_ok, target, {"status": "working", "digest": "w0", "input_at": now - 90}, now - 30, baseline_only=True)
                mod.record_hook_arrival(l_ok, "term_a", now, current_rev="10", current_digest="")
                self.assertIsNone(mod.apply_target_observation(l_ok, target, obs_p, now + 120))


class TestMultiTerminalBackends(unittest.TestCase):
    def _sample_tmux_list(self):
        return "\n".join([
            "$1\tdev\t@1\tsup\t%0\treviewer\t0\tcodex\t/tmp/repo\t120\t36\t0\t0",
            "$1\tdev\t@2\twork\t%1\tworker-a\t0\tclaude\t/tmp/repo\t120\t36\t0\t0",
            "$1\tdev\t@2\twork\t%2\tworker-b\t0\tnode\t/tmp/repo\t120\t36\t0\t0",
        ]) + "\n"

    def test_01_legacy_cmux_lease_defaults_to_cmux_backend(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            legacy = {
                "id": "leg123456789",
                "scope": {"kind": "tab", "id": "tab_a", "name": "worker-a"},
                "supervisor": {"terminal": "term_sup", "tab": "tab_sup", "tab_name": "sup",
                               "workspace": "ws_1", "workspace_name": "work"},
                "queue": [],
            }
            self.assertTrue(mod.valid_lease(legacy))
            self.assertEqual(mod.lease_backend(legacy), "cmux")

    def test_02_tmux_multi_pane_topology_scopes_and_server_isolation(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td, {"TMUX": "/tmp/tmux-501/default,4242,0", "TMUX_PANE": "%0"}) as mod:
            with mock.patch.object(mod, "tmux", return_value=(0, self._sample_tmux_list(), "")):
                topo = mod.tmux_snapshot()
            self.assertIsNotNone(topo)
            self.assertEqual(topo.backend, "tmux")
            self.assertEqual(topo.server_id, "/tmp/tmux-501/default:4242")
            self.assertEqual(sorted(topo.tab_terms["@2"]), ["%1", "%2"])

            reg = {"version": 1, "leases": [{
                "id": "t1", "backend": "tmux",
                "scope": {"kind": "tab", "id": "@2", "name": "work"},
                "supervisor": {"terminal": "%0", "tab": "@1", "tab_name": "reviewer",
                               "workspace": "$1", "workspace_name": "dev",
                               "tmux_server": "/tmp/tmux-501/default:4242"},
                "queue": [],
            }]}
            targets = mod.scope_targets(reg, reg["leases"][0], topo)
            self.assertEqual(sorted(t["id"] for t in targets), ["%1", "%2"])
            self.assertTrue(mod.supervisor_bound(topo, reg["leases"][0]["supervisor"], "tmux"))

            # Cross-server mismatch must reject supervisor identity
            wrong_srv_sup = dict(reg["leases"][0]["supervisor"], tmux_server="/tmp/tmux-501/other:9999")
            self.assertFalse(mod.supervisor_bound(topo, wrong_srv_sup, "tmux"))

            # Single pane scope targets only that pane
            pane_lease = dict(reg["leases"][0], scope={"kind": "pane", "id": "%1", "name": "worker-a"})
            self.assertEqual([t["id"] for t in mod.scope_targets(reg, pane_lease, topo)], ["%1"])

    def test_03_hook_routes_tmux_pane_and_external_claude_uuid(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            state_dir = home / ".local/state/agent-watchdog"
            state_dir.mkdir(parents=True)
            sid = "11112222-3333-4444-5555-666677778888"
            (state_dir / "leases.json").write_text(json.dumps({
                "version": 1,
                "leases": [{
                    "id": "t2", "backend": "tmux",
                    "scope": {"kind": "pane", "id": "%1", "name": "worker-a"},
                    "supervisor": {"terminal": "%0", "tab": "@1"},
                    "queue": [],
                }],
            }))
            with load_mod(td, {"TMUX_PANE": "%1", "TMUX": "/tmp/tmux-501/default,4242,0"}) as mod:
                spawned = []
                payload = json.dumps({
                    "session_id": sid,
                    "transcript_path": "/tmp/.claude/projects/p/%s.jsonl" % sid,
                    "hook_event_name": "Stop",
                }).encode()
                # This hook runs inside the test process. Model the pane's agent, not the test launcher.
                with mock.patch.object(mod, "_walk_ancestry", return_value=["claude --session-id " + sid]), \
                        mock.patch.object(mod, "read_stdin", return_value=payload), \
                        mock.patch.object(mod, "hook_spawn", side_effect=spawned.append):
                    mod.hook()
                self.assertEqual(len(spawned), 1)
                self.assertIn("--tmux-pane", spawned[0])
                self.assertIn("%1", spawned[0])
                self.assertIn("--tmux-server", spawned[0])
                self.assertIn("--claude-session", spawned[0])
                self.assertIn(sid, spawned[0])

    def test_04_tmux_draft_copy_mode_sync_panes_and_busy_refuse_delivery(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td, {"TMUX": "/tmp/tmux-501/default,4242,0"}) as mod:
            with mock.patch.object(mod, "tmux", return_value=(0, self._sample_tmux_list(), "")):
                topo = mod.tmux_snapshot()
            lease = {
                "id": "t3", "backend": "tmux",
                "scope": {"kind": "pane", "id": "%1", "name": "worker-a"},
                "supervisor": {"terminal": "%0", "tab": "@1", "tab_name": "reviewer",
                               "tmux_server": "/tmp/tmux-501/default:4242"},
                "queue": [{"terminal": "%1", "name": "worker-a", "at": time.time(), "count": 1, "kind": "turn_end"}],
            }
            for prompt in ("› Ask Codex to do anything", "› Ask Codex anything...", "› Ask Codex anything…"):
                self.assertEqual(mod.prompt_cursor_from_screen(dict(
                    text=prompt, cursor_col=2, cursor_row=0, cursor_visible=True)), 2)
            for draft in ("› Remember to fix later", "› Ask Codex to do anything extra",
                          "› Ask Codex anything...\nsecond line", "❯ Type a message here", "> draft"):
                self.assertIsNone(mod.prompt_cursor_from_screen(dict(
                    text=draft, cursor_col=2, cursor_row=0, cursor_visible=True)))
            cases = [
                ("copy-mode", {"text": "❯ ", "cursor_col": 2, "cursor_row": 0, "cursor_visible": True, "in_mode": True, "sync_panes": False, "dead": False}),
                ("sync-panes", {"text": "❯ ", "cursor_col": 2, "cursor_row": 0, "cursor_visible": True, "in_mode": False, "sync_panes": True, "dead": False}),
                ("active-spinner", {"text": "⠋ Working (5s)\n❯ ", "cursor_col": 2, "cursor_row": 1, "cursor_visible": True, "in_mode": False, "sync_panes": False, "dead": False}),
                ("typed-draft", {"text": "❯ half typed draft", "cursor_col": 18, "cursor_row": 0, "cursor_visible": True, "in_mode": False, "sync_panes": False, "dead": False}),
            ]
            for label, screen in cases:
                with self.subTest(case=label):
                    sent_calls = []
                    with mock.patch.object(mod, "tmux_read_screen", return_value=screen), \
                            mock.patch.object(mod, "tmux", side_effect=lambda *a, **kw: sent_calls.append(a) or (0, "", "")):
                        res = mod.deliver_batch([lease], topo, wait=False)
                    self.assertEqual(res["t3"][0], "queued")
                    self.assertEqual(sent_calls, [])

    def test_05_tmux_delivery_happy_path_and_partial_enter_failure(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td, {"TMUX": "/tmp/tmux-501/default,4242,0"}) as mod:
            with mock.patch.object(mod, "tmux", return_value=(0, self._sample_tmux_list(), "")):
                topo = mod.tmux_snapshot()
            lease = {
                "id": "t4", "backend": "tmux",
                "scope": {"kind": "pane", "id": "%1", "name": "worker-a"},
                "supervisor": {"terminal": "%0", "tab": "@1", "tab_name": "reviewer",
                               "tmux_server": "/tmp/tmux-501/default:4242"},
                "queue": [{"terminal": "%1", "name": "worker-a", "at": time.time(), "count": 1, "kind": "turn_end"}],
            }
            idle_screen = {"text": "Done.\n❯ \n────────", "cursor_col": 2, "cursor_row": 1,
                           "cursor_visible": True, "in_mode": False, "sync_panes": False, "dead": False}

            # Happy path: literal text + Enter
            calls = []
            with mock.patch.object(mod, "tmux_read_screen", return_value=idle_screen), \
                    mock.patch.object(mod, "tmux", side_effect=lambda *a, **kw: calls.append(a) or (0, "", "")):
                res = mod.deliver_batch([lease], topo, wait=False)
            self.assertEqual(res["t4"][0], "sent")
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[0][:4], ("send-keys", "-t", "%0", "-l"))
            self.assertEqual(calls[1], ("send-keys", "-t", "%0", "Enter"))

            # Text send fails -> queued for safe retry
            with mock.patch.object(mod, "tmux_read_screen", return_value=idle_screen), \
                    mock.patch.object(mod, "tmux", return_value=(1, "", "pane busy")):
                res_fail = mod.deliver_batch([lease], topo, wait=False)
            self.assertEqual(res_fail["t4"][0], "queued")

            # Text succeeds, Enter fails -> marked sent to avoid duplicate prompt paste
            seq = iter([(0, "", ""), (1, "", "transient enter error")])
            with mock.patch.object(mod, "tmux_read_screen", return_value=idle_screen), \
                    mock.patch.object(mod, "tmux", side_effect=lambda *a, **kw: next(seq)):
                res_partial = mod.deliver_batch([lease], topo, wait=False)
            self.assertEqual(res_partial["t4"][0], "sent")

    def test_inbox_wait_in_order_same_timestamp_and_replay(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            sid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
            try:
                self.assertEqual(run_cli(td, "add", "--backend", "inbox", "--codex-session", sid).returncode, 0)
                lease = mod.read_registry()["leases"][0]
                lid, sup = lease["id"], lease["supervisor"]["terminal"]
                with mod.registry(write=True) as reg:
                    reg["leases"][0]["inbox_acked_at"] = 100
                for at, text in [(99, "old"), (101, "error"), (101, "done")]:
                    self.assertTrue(mod.append_inbox_event(sup, dict(at=at, text=text, leases=[lid])))
                cmd = ["wait", "--id", lid, "--timeout", "1", "--json"]
                for flags, expected in [([], "error"), (["--ack"], "error"), (["--ack"], "done")]:
                    out = run_cli(td, *cmd, *flags)
                    self.assertEqual(out.returncode, 0, out.stderr)
                    self.assertEqual(json.loads(out.stdout)["text"], expected)
                self.assertEqual(run_cli(td, *cmd).returncode, 2)
                for flags in [["--id", lid], ["--all"]]:
                    self.assertTrue(mod.append_inbox_event(sup, dict(at=102, text="skip", leases=[lid])))
                    self.assertEqual(run_cli(td, "ack", *flags).returncode, 0)
                    self.assertTrue(mod.append_inbox_event(sup, dict(at=102, text="new", leases=[lid])))
                    self.assertEqual(json.loads(run_cli(td, *cmd, "--ack").stdout)["text"], "new")
            finally:
                run_cli(td, "stop", "--all")

    def test_inbox_concurrent_ack_and_partial_tail(self):
        from concurrent.futures import ThreadPoolExecutor
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            sid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
            try:
                self.assertEqual(run_cli(td, "add", "--backend", "inbox", "--codex-session", sid).returncode, 0)
                lease = mod.read_registry()["leases"][0]
                lid, sup = lease["id"], lease["supervisor"]["terminal"]
                for text in ["first", "second"]:
                    self.assertTrue(mod.append_inbox_event(sup, dict(at=101, text=text, leases=[lid])))
                cmd = ["wait", "--id", lid, "--timeout", "2", "--ack"]
                with ThreadPoolExecutor(2) as pool:
                    results = list(pool.map(lambda _: run_cli(td, *cmd), range(2)))
                self.assertCountEqual([r.stdout.strip() for r in results], ["first", "second"])
                p = mod.inbox_path(sup)
                with p.open("a") as fh:
                    fh.write("bad line\n" + json.dumps(dict(at=101, text="unrelated", leases=["other"])) + "\n")
                start = p.stat().st_size
                with p.open("a") as fh:
                    fh.write(json.dumps(dict(at=101, text="later", leases=[lid])))
                self.assertEqual(mod._scan_next_inbox_event(sup, lid, start, None), (None, start))
                with p.open("a") as fh:
                    fh.write("\n")
                self.assertEqual(run_cli(td, *cmd).stdout.strip(), "later")
            finally:
                run_cli(td, "stop", "--all")

    def test_06_inbox_backend_end_to_end_add_worker_wait_ack_and_ttl(self):
        sid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        with tempfile.TemporaryDirectory() as td:
            # Register inbox lease with no cmux and no tmux installed
            r_add = run_cli(td, "add", "--backend", "inbox", "--claude-session", sid, "--name", "plain-claude", "--ttl", "300")
            self.assertEqual(r_add.returncode, 0, r_add.stdout + r_add.stderr)
            self.assertIn("[inbox]", r_add.stdout)

            r_list = run_cli(td, "list", "--json")
            leases = json.loads(r_list.stdout)
            self.assertEqual(len(leases), 1)
            lid = leases[0]["id"]
            self.assertEqual(leases[0]["backend"], "inbox")

            # Simulate worker wake from Claude Stop hook (no cmux/tmux required)
            r_worker = run_cli(td, "worker", "--claude-session", sid)
            self.assertEqual(r_worker.returncode, 0, r_worker.stdout + r_worker.stderr)

            # Wait returns the inbox event immediately and acknowledges it
            r_wait = run_cli(td, "wait", "--id", lid, "--timeout", "3", "--ack", "--json")
            self.assertEqual(r_wait.returncode, 0, r_wait.stdout + r_wait.stderr)
            ev = json.loads(r_wait.stdout)
            self.assertIn("plain-claude", ev["text"])
            self.assertIn(lid, ev["leases"])

            # Subsequent wait times out cleanly (rc=2) since event was acked
            r_wait2 = run_cli(td, "wait", "--id", lid, "--timeout", "1")
            self.assertEqual(r_wait2.returncode, 2)

            # Stop cleans up lease
            r_stop = run_cli(td, "stop", "--id", lid)
            self.assertEqual(r_stop.returncode, 0)
            self.assertEqual(json.loads(run_cli(td, "list", "--json").stdout), [])

    def test_07_doctor_reports_all_backends_and_exit_code_depends_only_on_hooks(self):
        with tempfile.TemporaryDirectory() as td:
            # Missing hooks -> exit 1
            r_missing = run_cli(td, "doctor")
            self.assertEqual(r_missing.returncode, 1)
            self.assertIn("cmux", r_missing.stdout)
            self.assertIn("tmux", r_missing.stdout)
            self.assertIn("inbox", r_missing.stdout)

            # Installed hooks with neither cmux nor tmux available -> exit 0
            self.assertEqual(run_cli(td, "install").returncode, 0)
            r_ok = run_cli(td, "doctor")
            self.assertEqual(r_ok.returncode, 0, r_ok.stdout + r_ok.stderr)
            self.assertIn("unavailable (optional", r_ok.stdout)
            self.assertIn("not installed (optional", r_ok.stdout)
            self.assertIn("inbox    ok", r_ok.stdout)


class TestReliabilityAndSubtaskHardening(unittest.TestCase):
    def _make_lease(self, now, lease_id="L_hard_1", kind="tab", scope_id="tab_a", name="worker-a", backend="cmux"):
        sup = {"terminal": "term_sup", "tab": "tab_sup", "tab_name": "sup",
               "workspace": "ws_1", "workspace_name": "work"}
        if backend == "inbox":
            sup = {"terminal": "inbox:default", "tab": None, "tab_name": "inbox:default",
                   "workspace": None, "workspace_name": ""}
        return {
            "id": lease_id,
            "backend": backend,
            "scope": {"kind": kind, "id": scope_id, "name": name},
            "supervisor": sup,
            "created_at": now, "last_activity": now, "ttl": 14400, "probe": 120, "stall": 1800,
            "queue": [], "last_event": {}, "seq": 0, "targets": {},
        }

    def test_inbox_and_expiry_never_call_a_desktop_notifier(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            now = time.time()
            lease = self._make_lease(now, backend="inbox")
            lease["queue"] = [dict(terminal="task", name="task", at=now, count=1, kind="turn_end")]
            reg = {"leases": [lease]}
            with mock.patch.dict(os.environ, {"AGENT_WATCHDOG_NO_OS_NOTIFY": ""}), \
                    mock.patch.object(mod, "cmux") as cmux, mock.patch.object(mod.subprocess, "run") as external:
                result = mod.deliver_batch([lease], None)
                self.assertEqual(result[lease["id"]][0], "sent")
                self.assertEqual(len(mod.read_inbox_events(lease["supervisor"]["terminal"])), 1)
                mod.tick(reg, None, now + lease["ttl"] + 1)
                self.assertEqual(reg["leases"], [])
                cmux.assert_not_called()
                external.assert_not_called()

    def test_01_completion_line_nfc_non_checkbox_and_long_grace_reset(self):
        import unicodedata
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            def cls_of(body):
                lines = body.split("\n") + ["", "❯ ", "─" * 40]
                return mod.classify_terminal_screen({
                    "text": "\n".join(lines),
                    "cursor_row": len(lines) - 2,
                    "cursor_col": 2,
                    "cursor_visible": True,
                })

            # Completed spinner lines (including NFC-normalized decomposed text & up to 6 words & ·done)
            nfd_done = unicodedata.normalize("NFD", "✻ Café résumé cogitated for 33s · done 1:37 AM")
            for done_line in (
                "✻ Cogitated for 33s · done 1:37 AM",
                "─ Worked on three subtle fixes for 2m 10s",
                "Worked for < 1s",
                "✻ Planning · done",
                nfd_done,
            ):
                with self.subTest(done=done_line):
                    res = cls_of("❯ task\n✻ Philosophizing… (2m 10s)\n" + done_line)
                    self.assertFalse(res["active_spinner"])

            # Non-checkbox & prose guards must NOT trigger active_spinner
            for inactive in (
                "  ✓ Working (12s · esc to interrupt)",
                "✔ Working (12s)",
                "• Working on a fix.",
                "✻  double-spaced item",
                "✻ [x] completed checklist item",
            ):
                with self.subTest(inactive=inactive):
                    self.assertFalse(cls_of("❯ task\n" + inactive)["active_spinner"])

            # Active spinners including Running tests & • Working MUST trigger active_spinner
            for active in (
                "⠋ Running tests",
                "• Working",
                "◦ Working (3s)",
                "Running tests (12s · esc to interrupt)",
                "⡿  Working... 25s",
            ):
                with self.subTest(active=active):
                    self.assertTrue(cls_of("❯ task\n" + active)["active_spinner"])

            # Error BEFORE active spinner followed by completion line must NOT resurrect old error
            recovered = cls_of(
                "❯ task\n"
                "■ stream disconnected before completion: Transport error\n"
                "✻ Running bash… (5s · esc to interrupt)\n"
                "✻ Cogitated for 12s · done 1:37 AM"
            )
            self.assertEqual(recovered["screen_error"], "")
            self.assertFalse(recovered["active_spinner"])

            # Long command BEFORE a completion line must NOT grant 90m long_grace
            finished_cmd = cls_of(
                "❯ build\n"
                "● Bash(latexmk -xelatex main.tex)\n"
                "running 42 tests\n"
                "✻ Cogitated for 33s · done 1:37 AM\n"
                "• Working"
            )
            self.assertFalse(finished_cmd["long_grace"])

            # Active long command AFTER completion line MUST grant long_grace
            active_cmd = cls_of(
                "❯ build\n"
                "✻ Cogitated for 33s · done 1:37 AM\n"
                "● Bash(pytest -q)\n"
                "running 42 tests"
            )
            self.assertTrue(active_cmd["long_grace"])

    def test_defer_early_background_hook_until_actual_completion(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            topo = sample_topo(mod)
            import argparse
            sid = "a1000000-2222-4111-8111-000000000001"
            now = time.time()
            topo.terms["term_a"]["extra"] = dict(agent="antigravity", agent_session_id=sid,
                                                 last_output={"at_ms": int((now - 6) * 1000)})
            screen = dict(cursor_row=2, cursor_col=2, cursor_visible=True, rows=30, cols=105)
            target = dict(kind="terminal", id="term_a", tab_name="test")

            def show(*footer):
                screen["text"] = "\n".join(["Done.", "─" * 80, ">", "─" * 80, *footer, "cwd demo │ id " + sid])

            mod.cmux = lambda *a, **kw: (0, json.dumps(screen), "")
            mod.snapshot = lambda: topo
            mod.supervisor_state = lambda *a, **kw: ("busy", "working")
            done = "  ● Swarm(task)  Done · 46 posts · alt+s board · alt+x dismiss"
            worker = "  ● Agent(worker: Swarm Worker (one))  Editing files · 11m43s"
            for live in (worker, "  ● [20:24:49] git status... running", "CLI │ 运行 · 后台1"):
                show(done, live)
                self.assertEqual(mod.observe_target(topo, target, now)["status"], "working")
            show(done)
            self.assertEqual(mod.observe_target(topo, target, now)["status"], "idle")
            self.assertFalse(mod.background_active([worker, ">", "──────", done], 1))
            wait = "Waiting for a message that calls on you by name, or on @all posted after #7."
            self.assertTrue(mod.agy_waiting(dict(type="GENERIC", content="Created At: t\nCompleted At: t\n" + wait)))
            self.assertFalse(mod.agy_waiting(dict(type="PLANNER_RESPONSE", content=wait)))
            lease = self._make_lease(now)
            exact = self._make_lease(now, "L_external", "agy_session", sid, backend="inbox")
            with mod.registry(write=True) as reg:
                reg["leases"] = [lease, exact]
            args = argparse.Namespace(terminal="term_a", hook_harness="antigravity",
                                      hook_session=sid, hook_turn="turn1", cwd="")

            def emit():
                try:
                    mod.cmd_worker(args)
                finally:
                    signal.alarm(0)
                return [x["seq"] for x in mod.read_registry()["leases"]]

            show(done, worker)
            self.assertEqual(emit(), [0, 0])
            args.hook_turn = "another-early"
            self.assertEqual(emit(), [0, 0])
            args.hook_turn = "turn1"
            state = mod.read_registry()["leases"][0]
            self.assertTrue(state["targets"]["term_a"]["armed"])
            show(done, worker.replace("11m43s", "42m19s"))
            busy = mod.observe_target(topo, target, now + 3600)
            self.assertEqual(mod.apply_target_observation(state, target, busy, now + 3600)[0], "stall")
            show(done)
            idle = mod.observe_target(topo, target, now + 3610)
            self.assertIsNone(mod.apply_target_observation(state, target, idle, now + 3610))
            self.assertEqual(mod.apply_target_observation(state, target, idle, now + 3620)[0], "missed_hook")
            self.assertIsNone(mod.apply_target_observation(state, target, idle, now + 3630))
            self.assertEqual(emit(), [1, 1])
            self.assertEqual(emit(), [1, 1])
            args.hook_turn = "another-early"
            self.assertEqual(emit(), [1, 1])
            args.hook_turn = "next"
            self.assertEqual(emit(), [2, 2])

    def test_02_stall_fingerprint_dedupes_wider_viewport_and_preserves_screen_size(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            now = 1000.0
            lease = self._make_lease(now)
            target = {"id": "term_a", "kind": "terminal", "tab_name": "worker-a"}

            narrow_text = "x" * 200
            wide_text = "y" * 64 + narrow_text
            d_narrow = mod._encode_screen_digest(narrow_text, top_clipped=True)
            d_wide = mod._encode_screen_digest(wide_text, top_clipped=True)
            self.assertEqual(mod._screen_digest_relation(d_narrow, d_wide), "wider")

            mod.apply_target_observation(
                lease, target,
                {"status": "working", "digest": d_narrow, "screen_size": "80x24", "long_grace": False},
                now, baseline_only=True,
            )
            self.assertEqual(lease["targets"]["term_a"]["screen_size"], "80x24")

            # First stall fires with epoch-only fingerprint "1:stall"
            ev1 = mod.apply_target_observation(
                lease, target,
                {"status": "working", "digest": d_narrow, "screen_size": "80x24", "long_grace": False},
                now + 1900,
            )
            self.assertIsNotNone(ev1)
            self.assertEqual(ev1[0], "stall")
            self.assertEqual(ev1[2], "1:stall")

            # Widening terminal updates last_digest & screen_size, but MUST NOT re-fire stall in same epoch
            ev_wider = mod.apply_target_observation(
                lease, target,
                {"status": "working", "digest": d_wide, "screen_size": "160x40", "long_grace": False},
                now + 2100,
            )
            self.assertIsNone(ev_wider)
            self.assertEqual(lease["targets"]["term_a"]["screen_size"], "160x40")

            # Real substantive progress advances epoch; subsequent stall fires "2:stall"
            d_new = mod._encode_screen_digest("completely new progress output " * 10, top_clipped=False)
            self.assertIsNone(mod.apply_target_observation(
                lease, target,
                {"status": "working", "digest": d_new, "screen_size": "160x40", "long_grace": False},
                now + 2200,
            ))
            ev2 = mod.apply_target_observation(
                lease, target,
                {"status": "working", "digest": d_new, "screen_size": "160x40", "long_grace": False},
                now + 4100,
            )
            self.assertIsNotNone(ev2)
            self.assertEqual(ev2[0], "stall")
            self.assertEqual(ev2[2], "2:stall")

    def test_03_subagent_payload_and_ancestry_call_chain_filtering(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            # Payload subagent filters
            for payload in (
                {"hook_event_name": "SubagentStop", "session_id": "11112222-3333-4444-5555-666677778888",
                 "transcript_path": "/tmp/.claude/projects/x.jsonl"},
                {"hook_event_name": "Stop", "agent_id": "sub-1", "session_id": "11112222-3333-4444-5555-666677778888",
                 "transcript_path": "/tmp/.claude/projects/x.jsonl"},
                {"hook_event_name": "Stop", "parent_thread_id": "parent-1",
                 "session_id": "11112222-3333-4444-5555-666677778888",
                 "transcript_path": "/tmp/.codex/sessions/2026/12/29/rollout.jsonl"},
                {"hookEventName": "Stop",
                 "conversationId": "11112222-3333-4444-5555-666677778888",
                 "rootConversationId": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"},
            ):
                self.assertTrue(mod.parse_hook_payload(payload)["is_subagent"], payload)

            # Generic ancestry chain classification (no hardcoded private wrappers)
            self.assertEqual(mod.classify_call_chain(["claude -p 'summarize'"]), "non-interactive:claude")
            self.assertEqual(mod.classify_call_chain(["codex --model demo-model exec 'run tests'"]), "non-interactive:codex")
            self.assertEqual(mod.classify_call_chain(["agy --print 'check'"]), "non-interactive:antigravity")
            self.assertEqual(mod.classify_call_chain(["gemini -p 'check'"]), "non-interactive:gemini")
            self.assertEqual(mod.classify_call_chain(["codex", "claude"]), "nested-agent")
            # Interactive single agent & ignored daemons pass cleanly
            self.assertEqual(mod.classify_call_chain([
                "/bin/sh -c '/usr/bin/python3 -I /opt/agent_watchdog.py hook'",
                "codex app-server",
                "claude",
            ]), "")
            self.assertEqual(mod.classify_call_chain(["agy remote-control", "agy"]), "")
            # claude daemon 托管链：版本路径 --session-id → claude --bg-pty-host … -- UUID →
            # claude daemon run → 启动 claude，同属一个会话，不应判为 nested-agent
            self.assertEqual(mod.classify_call_chain([
                "/Users/x/.local/share/claude/versions/2.1.358 --session-id 11112222-3333-4444-5555-666677778888",
                "/Users/x/.local/bin/claude --bg-pty-host -- 11112222-3333-4444-5555-666677778888",
                "/Users/x/.local/bin/claude daemon run",
                "/Users/x/.local/bin/claude",
            ]), "", "claude daemon 托管链不应判为 nested-agent")
            # daemon 链混入 codex 仍判嵌套
            self.assertEqual(mod.classify_call_chain([
                "/Users/x/.local/share/claude/versions/2.1.358 --session-id 11112222-3333-4444-5555-666677778888",
                "/Users/x/.local/bin/claude --bg-pty-host -- 11112222-3333-4444-5555-666677778888",
                "/opt/homebrew/bin/codex -m gpt-6.3-astra",
                "/Users/x/.local/bin/claude",
            ]), "nested-agent", "daemon 链混入 codex 应判为 nested-agent")

            sid_a = "11111111-1111-4111-8111-111111111111"
            sid_b = "22222222-2222-4222-8222-222222222222"
            leaf = "/opt/demo/.local/share/claude/versions/2.1.358 --session-id " + sid_a
            host = "claude --bg-pty-host demo.sock 1 2 -- " + leaf
            daemon = "claude daemon run --origin cli"
            chain = [leaf, host, daemon]
            for main in (chain, chain + ["claude --settings config.json"],
                         [cmd.replace("--session-id ", "--session-id=") for cmd in chain]):
                self.assertEqual(mod.classify_call_chain(main), "", str(main))
            self.assertEqual(mod.classify_call_chain(chain, sid_b), "nested-agent", "Stop UUID")
            for nested in (
                ["claude --session-id " + sid_b, "zsh"] + chain,
                ["claude", "zsh"] + chain,
                ["claude --session-id " + sid_a] + chain,
                [leaf.replace(sid_a, sid_b), host, daemon],
                [leaf, host.replace(sid_a, sid_b), daemon],
                ["claude", 'sh -c "echo bg-pty-host"', "claude"],
                ["claude", "claude daemon status"],
                [leaf, "claude --bg-pty-host -- echo --session-id " + sid_a, daemon],
                [leaf, "claude --bg-pty-host -- claude", daemon],
                [leaf, host, "claude daemon status"],
                [leaf, host, daemon, "zsh", "claude"],
                [leaf, host, daemon, "claude --session-id " + sid_b],
                [leaf, host, daemon, "claude -p task"],
                [leaf, host, daemon, "agy"],
                [leaf + " --session-id " + sid_b, host, daemon],
                [leaf, host, "zsh", daemon],
            ):
                self.assertEqual(mod.classify_call_chain(nested), "nested-agent", str(nested))
            self.assertEqual(mod.classify_call_chain([leaf + " -p task", host, daemon]),
                   "non-interactive:claude", "claude -p")

            # Generic env override AGENT_WATCHDOG_SUBTASK=1 strips inherited CMUX_TUI_TERMINAL_ID
            sid = "11112222-3333-4444-5555-666677778888"
            other_sid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
            now = time.time()
            with mod.registry(write=True) as reg:
                reg["leases"] = [
                    self._make_lease(now, lease_id="L_tab", kind="tab", scope_id="tab_a"),
                    self._make_lease(now, lease_id="L_codex", kind="codex_session", scope_id=sid, backend="inbox"),
                ]
            spawned = []
            for event_sid, ancestry, expected in (
                (sid_a, chain, 1), (sid_b, chain, 0), (sid_a, ["claude", "zsh"] + chain, 0),
            ):
                payload = {"hook_event_name": "Stop", "session_id": event_sid,
                           "transcript_path": "/tmp/.claude/projects/p/%s.jsonl" % event_sid}
                with mock.patch.dict(os.environ, {"CMUX_TUI_TERMINAL_ID": "term_a"}), \
                     mock.patch.object(mod, "_walk_ancestry", return_value=ancestry), \
                     mock.patch.object(mod, "read_stdin", return_value=json.dumps(payload).encode()), \
                     mock.patch.object(mod, "hook_spawn") as worker:
                    mod.hook()
                    self.assertEqual(worker.call_count, expected)
                    if expected:
                        self.assertEqual(worker.call_args.args[0][:2], ["--terminal", "term_a"])

            with mock.patch.dict(os.environ, {"CMUX_TUI_TERMINAL_ID": "term_a", "AGENT_WATCHDOG_SUBTASK": "1"}), \
                 mock.patch.object(mod, "hook_spawn", side_effect=spawned.append):
                # Unleased subtask codex exec must NOT inherit term_a
                with mock.patch.object(mod, "read_stdin", return_value=json.dumps({
                    "session_id": other_sid, "turn_id": "t1",
                    "transcript_path": "/tmp/.codex/sessions/2026/12/29/rollout-1-%s.jsonl" % other_sid,
                    "cwd": "/tmp/p",
                }).encode()):
                    mod.hook()
                self.assertEqual(spawned, [])

                # Explicitly leased external codex_session UUID MUST still route with --exact-session-only
                with mock.patch.object(mod, "read_stdin", return_value=json.dumps({
                    "session_id": sid, "turn_id": "t2",
                    "transcript_path": "/tmp/.codex/sessions/2026/12/29/rollout-1-%s.jsonl" % sid,
                    "cwd": "/tmp/p",
                }).encode()):
                    mod.hook()
                self.assertEqual(len(spawned), 1)
                self.assertEqual(spawned[0][:2], ["--codex-session", sid])
                self.assertIn("--exact-session-only", spawned[0])
                self.assertIn("--hook-turn", spawned[0])

    def test_04_bounded_turn_dedupe_fast_new_turn_and_strong_digest_priority(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            now = 2000.0
            lease = self._make_lease(now)
            sid = "11112222-3333-4444-5555-666677778888"

            # 1) Turn ID dedupe: duplicate & out-of-order replay suppressed, fast new turn (<2s) NOT swallowed
            self.assertTrue(mod.record_hook_arrival(lease, "term_a", now, hook_session=sid, hook_turn="turn-1"))
            self.assertTrue(mod.enqueue(None, lease, {"id": "term_a", "tab_name": "w"}, now))
            self.assertFalse(mod.record_hook_arrival(lease, "term_a", now + 0.5, hook_session=sid, hook_turn="turn-1"))
            # Fast consecutive turn 0.8s later clears 2s last_event window and enqueues!
            self.assertTrue(mod.record_hook_arrival(lease, "term_a", now + 0.8, hook_session=sid, hook_turn="turn-2"))
            self.assertTrue(mod.enqueue(None, lease, {"id": "term_a", "tab_name": "w"}, now + 0.8))
            # Out-of-order replay of turn-1 still suppressed
            self.assertFalse(mod.record_hook_arrival(lease, "term_a", now + 1.5, hook_session=sid, hook_turn="turn-1"))

            # 2) Bounded ring buffer capped at MAX_RECENT_TURNS = 16
            for i in range(3, 25):
                self.assertTrue(mod.record_hook_arrival(lease, "term_a", now + i, hook_session=sid, hook_turn="turn-%d" % i))
            recent = lease["targets"]["term_a"]["recent_hook_turns"]
            self.assertEqual(len(recent), mod.MAX_RECENT_TURNS)
            self.assertTrue(mod.valid_target_state(lease["targets"]["term_a"]))

            # 3) Without turn ID: strong finished-step digest overrides stream_rev jitter
            lease2 = self._make_lease(now)
            self.assertTrue(mod.record_hook_arrival(
                lease2, "term_a", now, current_rev="10", hook_session=sid, hook_digest="step-abc"))
            # Same digest even with newer stream_rev -> suppressed!
            self.assertFalse(mod.record_hook_arrival(
                lease2, "term_a", now + 5, current_rev="11", hook_session=sid, hook_digest="step-abc"))
            # Changed digest -> confirmed new turn, allowed even within 2s!
            self.assertTrue(mod.record_hook_arrival(
                lease2, "term_a", now + 5.5, current_rev="11", hook_session=sid, hook_digest="step-def"))

            # 4) Terminal identity mismatch & resolve_codex Tier 3 skips known other-session terminals
            topo = sample_topo(mod)
            topo.agents = [{"terminal_id": "term_a", "extra": {"agent": "codex", "agent_session_id": sid}}]
            topo.terms["term_a"]["extra"]["last_output"] = {"at_ms": int(now * 1000)}
            other = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
            hit, _ = topo.resolve_codex(other, "/tmp/p", now)
            self.assertIsNone(hit)

    def test_05_reused_agy_terminal_stale_registration_guard(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            old_sid = "11111111-1111-1111-1111-111111111111"
            new_sid = "22222222-2222-2222-2222-222222222222"
            now = time.time()
            topo = sample_topo(mod)
            topo.terms["term_b"]["extra"] = {
                "agent": "antigravity",
                "activity": {"since_ms": 200000},
                "program_status": [{"app": "antigravity", "state": "done", "updated_at_ms": 205000}],
            }
            topo.agents = [{
                "terminal_id": "term_b",
                "updated_at_ms": 100000,
                "extra": {"agent": "antigravity", "agent_session_id": old_sid},
            }]
            full_bar = "\n".join([
                "Done.",
                "model │ ctx ██░░ 25%",
                "cwd ~/demo │ branch main │ id %s" % new_sid,
            ])
            with mock.patch.object(mod, "cmux", return_value=(0, json.dumps({"text": full_bar}), "")):
                self.assertEqual(mod.reused_agy_session(topo, "term_b", {old_sid}), new_sid)

            # Narrow 8-char prefix resolves uniquely via ~/.gemini/antigravity-cli/brain
            (mod.AGY_CLI_DIR / "brain" / new_sid).mkdir(parents=True)
            narrow_bar = "\n".join([
                "Done.",
                "model │ ctx ██░░ 25%",
                "cwd ~/demo │ branch main │ id %s…" % new_sid[:8],
            ])
            with mock.patch.object(mod, "cmux", return_value=(0, json.dumps({"text": narrow_bar}), "")):
                self.assertEqual(mod.reused_agy_session(topo, "term_b", {old_sid}), new_sid)

            # End-to-end cmd_worker: new session accepted via status bar, stale old session rejected
            lease = self._make_lease(now, lease_id="L_reused", kind="tab", scope_id="tab_b", name="worker-b")
            with mod.registry(write=True) as reg:
                reg["leases"] = [lease]
            with mock.patch.object(mod, "snapshot", return_value=topo), \
                 mock.patch.object(mod, "cmux", return_value=(0, json.dumps({"text": full_bar}), "")), \
                 mock.patch.object(mod, "flush_supervisor_batches", return_value=[]):
                # Stale old session hook must be rejected
                mod.cmd_worker(mod.argparse.Namespace(
                    terminal="term_b", hook_harness="antigravity", hook_session=old_sid, hook_turn="1",
                    agent_session=None, agy_session=None, claude_session=None, codex_session=None,
                    tmux_pane=None, tmux_server="", session_name="", cwd="", exact_session_only=False,
                ))
                self.assertEqual(mod.read_registry()["leases"][0]["queue"], [])

                # New live session hook must be accepted and queued
                mod.cmd_worker(mod.argparse.Namespace(
                    terminal="term_b", hook_harness="antigravity", hook_session=new_sid, hook_turn="2",
                    agent_session=None, agy_session=None, claude_session=None, codex_session=None,
                    tmux_pane=None, tmux_server="", session_name="", cwd="", exact_session_only=False,
                ))
                self.assertEqual(len(mod.read_registry()["leases"][0]["queue"]), 1)

    def test_06_codex_idle_recap_ignored_without_false_missed_hook(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            def make_codex_screen(body):
                lines = body.split("\n") + ["", "› Ask Codex to do anything"]
                return {
                    "text": "\n".join(lines),
                    "cursor_row": len(lines) - 1,
                    "cursor_col": 2,
                    "cursor_visible": True,
                }

            base = "› fix parser\n• Updated parser.py and all tests pass."
            with_recap = base + "\n↳ Recap: Updated parser.py; fixed stream disconnected and ran pytest."
            with_wrapped_recap = (
                base
                + "\n↳ Recap: Updated parser.py and verified\n"
                + "  all regression tests pass cleanly after idle."
            )
            c_base = mod.classify_terminal_screen(make_codex_screen(base))
            c_recap = mod.classify_terminal_screen(make_codex_screen(with_recap))
            c_wrap = mod.classify_terminal_screen(make_codex_screen(with_wrapped_recap))
            self.assertEqual(c_base["digest"], c_recap["digest"])
            self.assertEqual(c_base["digest"], c_wrap["digest"])
            self.assertEqual(c_recap["screen_error"], "")
            self.assertFalse(c_recap["long_grace"])

            # Idle Codex screen after Stop hook getting ↳ Recap: appended must NOT renew TTL or wake missed_hook
            target = {"id": "term_a", "kind": "terminal"}
            lease = {"last_activity": 100.0}
            mod.apply_target_observation(lease, target, {"status": "working", "digest": "w0", "input_at": 80}, 90, baseline_only=True)
            mod.record_hook_arrival(lease, "term_a", 100, current_rev="10", current_digest=c_base["digest"])
            lease["last_activity"] = 100.0
            for t, cls in ((220, c_recap), (340, c_wrap)):
                ev = mod.apply_target_observation(
                    lease, target,
                    {"status": "idle", "reason_key": "term_idle", "digest": cls["digest"], "input_at": 80}, t,
                )
                self.assertIsNone(ev)
            self.assertEqual(lease["last_activity"], 100.0)
            self.assertFalse(lease["targets"]["term_a"]["armed"])

            # Genuine new assistant output after Recap IS preserved and changes digest
            c_real = mod.classify_terminal_screen(make_codex_screen(with_recap + "\n• Applied second follow-up fix."))
            self.assertNotEqual(c_base["digest"], c_real["digest"])

            # Direct boundary checks: sibling indent, nested ↳ output, status bar reset, fullwidth colon
            self.assertEqual(
                mod._strip_codex_recap_lines(["• Done.", "  ↳ Recap: Idle summary line.", "  Sibling indented body line."]),
                ["• Done.", "  Sibling indented body line."],
            )
            self.assertEqual(
                mod._strip_codex_recap_lines(["• Done.", "  ↳ Recap: Idle summary line.", "  ↳ Follow-up tool output."]),
                ["• Done.", "  ↳ Follow-up tool output."],
            )
            self.assertEqual(
                mod._strip_codex_recap_lines([
                    "• Done.", "↳ Recap: Idle summary", "  2 warnings", "  Real indented output after status",
                ]),
                ["• Done.", "  2 warnings", "  Real indented output after status"],
            )
            self.assertEqual(
                mod._strip_codex_recap_lines(["• Done.", "  ↳ Recap：中文摘要", "    中文折行"]),
                ["• Done."],
            )

    def test_preserve_fake_wait_files_and_nonregular_locks(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            root = mod.STATE
            root.mkdir(parents=True, exist_ok=True)
            regular = root / "wait-fade00000001.fifo"
            regular.write_text("keep")
            (root / "wait-fade00000001.lock").touch()
            target = root / "control"
            os.mkfifo(target)
            link = root / "wait-fade00000002.fifo"
            link.symlink_to(target)
            (root / "wait-fade00000002.lock").touch()
            fake_lock = root / "wait-fade00000003.lock"
            os.mkfifo(fake_lock)
            paired = root / "wait-fade00000003.fifo"
            os.mkfifo(paired)
            solo = root / "wait-fade00000004.fifo"
            solo.symlink_to(target)
            mod.cleanup_orphan_wait_files({'leases': []})
            self.assertEqual(regular.read_text(), "keep")
            self.assertTrue(link.is_symlink() and solo.is_symlink() and target.is_fifo())
            self.assertTrue(fake_lock.is_fifo() and paired.is_fifo())

    def test_07_orphan_wait_fifo_and_lock_cleanup_preserves_active_and_locked(self):
        import fcntl
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            mod.STATE.mkdir(parents=True, exist_ok=True)
            now = time.time()
            active_lease = self._make_lease(now, lease_id="active000001", backend="inbox",
                                            kind="claude_session", scope_id="11112222-3333-4444-5555-666677778888")

            # Create active, orphan-free, orphan-locked, and deliver lock files
            active_fifo = mod.STATE / "wait-active000001.fifo"
            active_lock = mod.STATE / "wait-active000001.lock"
            orphan_fifo = mod.STATE / "wait-dead00000002.fifo"
            orphan_lock = mod.STATE / "wait-dead00000002.lock"
            held_fifo = mod.STATE / "wait-held00000003.fifo"
            held_lock = mod.STATE / "wait-held00000003.lock"
            deliver_lock = mod.STATE / "deliver-term_sup.lock"
            sym_target = Path(td) / "keep-outside.txt"
            sym_target.write_text("do not delete")
            sym_lock = mod.STATE / "wait-symlink00004.lock"
            sym_fifo = mod.STATE / "wait-symlink00004.fifo"
            reg_not_fifo = mod.STATE / "wait-notfifo0005.fifo"

            for fp in (active_fifo, orphan_fifo, held_fifo):
                os.mkfifo(fp, 0o600)
            for lp in (active_lock, orphan_lock, held_lock, deliver_lock):
                lp.write_text("")
            os.symlink(sym_target, sym_lock)
            os.symlink(sym_target, sym_fifo)
            reg_not_fifo.write_text("regular file, not a fifo")

            reg = {"version": 1, "leases": [active_lease]}
            with held_lock.open("rb") as held_fh:
                fcntl.flock(held_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                mod.tick(reg, None, now)
                # Orphan unlocked files removed
                self.assertFalse(orphan_fifo.exists())
                self.assertFalse(orphan_lock.exists())
                # Active lease, currently-locked wait files, deliver-*.lock, symlinks & non-FIFO files MUST remain
                self.assertTrue(active_fifo.exists())
                self.assertTrue(active_lock.exists())
                self.assertTrue(held_fifo.exists())
                self.assertTrue(held_lock.exists())
                self.assertTrue(deliver_lock.exists())
                self.assertTrue(sym_lock.is_symlink())
                self.assertTrue(sym_fifo.is_symlink())
                self.assertTrue(sym_target.exists())
                self.assertEqual(sym_target.read_text(), "do not delete")
                self.assertTrue(reg_not_fifo.exists())

            # Once lock is released, next tick cleans held orphan files too
            mod.tick(reg, None, now + 1)
            self.assertFalse(held_fifo.exists())
            self.assertFalse(held_lock.exists())

            # cmd_stop removes lease and cleans its wait files
            with mod.registry(write=True) as wreg:
                wreg["leases"] = [active_lease]
            with mock.patch.object(sys, "stdout", io.StringIO()):
                mod.cmd_stop(mod.argparse.Namespace(all=False, id="active000001", supervisor=None))
            self.assertFalse(active_fifo.exists())
            self.assertFalse(active_lock.exists())

    def test_08_timer_disk_script_mtime_staleness_reported_in_list_doctor_and_log(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            now = time.time()
            cur_mtime = mod.script_mtime()
            lease = self._make_lease(now, lease_id="stale0000001", backend="inbox",
                                     kind="claude_session", scope_id="11112222-3333-4444-5555-666677778888")
            lease["timer_pid"] = 99999
            lease["timer_script_mtime"] = cur_mtime - 60.0
            with mod.registry(write=True) as reg:
                reg["leases"] = [lease]

            with mock.patch.object(mod, "timer_alive", return_value=True):
                self.assertTrue(mod.timer_is_stale(lease, cur_mtime))
                # Pre-upgrade lease lacking timer_script_mtime falls back to created_at (both stale and fresh)
                legacy_stale = self._make_lease(cur_mtime - 120.0, lease_id="legacy000001", backend="inbox",
                                                kind="claude_session", scope_id="11112222-3333-4444-5555-666677778888")
                legacy_stale["timer_pid"] = 99998
                self.assertTrue(mod.timer_is_stale(legacy_stale, cur_mtime))
                legacy_fresh = self._make_lease(cur_mtime + 10.0, lease_id="legacy000002", backend="inbox",
                                                kind="claude_session", scope_id="11112222-3333-4444-5555-666677778888")
                legacy_fresh["timer_pid"] = 99997
                self.assertFalse(mod.timer_is_stale(legacy_fresh, cur_mtime))
                buf = io.StringIO()
                with mock.patch.object(sys, "stdout", buf):
                    mod.cmd_list(mod.argparse.Namespace(json=True))
                listed = json.loads(buf.getvalue())
                self.assertTrue(listed[0]["timer_stale"])
                self.assertEqual(listed[0]["disk_script_mtime"], cur_mtime)

                buf_doc = io.StringIO()
                with mock.patch.object(sys, "stdout", buf_doc), \
                     mock.patch.object(mod, "adapter_installed", return_value=True):
                    with self.assertRaises(SystemExit) as cm:
                        mod.cmd_doctor(mod.argparse.Namespace(tools="core"))
                    self.assertEqual(cm.exception.code, 0)
                self.assertIn("timers   stale", buf_doc.getvalue())
                self.assertIn("stale0000001", buf_doc.getvalue())

            # cmd_timer logs a one-time staleness notice when disk script mtime advances
            mtimes = iter([1000.0, 1060.0])
            with mock.patch.object(mod, "script_mtime", side_effect=lambda: next(mtimes, 1060.0)), \
                 mock.patch.object(mod, "probe_lease_once", return_value=False):
                mod.cmd_timer(mod.argparse.Namespace(id="stale0000001"))
            self.assertTrue(mod.LOG.exists())
            log_text = mod.LOG.read_text()
            self.assertIn("predates script on disk", log_text)

    def test_09_external_codex_session_state_and_inbox_roundtrip(self):
        sid = "33334444-5555-6666-7777-88889999aaaa"
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            rollout = home / ".codex/sessions/2026/12/29" / ("rollout-20261229-%s.jsonl" % sid)
            rollout.parent.mkdir(parents=True)
            rollout.write_text(
                json.dumps({"type": "event_msg", "payload": {"type": "agent_message", "text": "working"}}) + "\n"
                + json.dumps({"type": "event_msg", "payload": {"type": "token_count", "total": 100}}) + "\n"
            )
            with load_mod(td) as mod:
                self.assertEqual(mod.codex_session_state(sid)["status"], "working")
                with rollout.open("a") as fh:
                    fh.write(json.dumps({"type": "event_msg", "payload": {"type": "turn_aborted"}}) + "\n")
                self.assertEqual(mod.codex_session_state(sid)["status"], "error")
                with rollout.open("a") as fh:
                    fh.write(json.dumps({"type": "event_msg", "payload": {"type": "task_complete"}}) + "\n")
                    fh.write(json.dumps({"type": "event_msg", "payload": {"type": "hook_completed"}}) + "\n")
                st_done = mod.codex_session_state(sid)
                self.assertEqual(st_done["status"], "idle")
                self.assertEqual(st_done["reason_key"], "codex_done")

            # End-to-end CLI: add --backend inbox --codex-session -> worker -> wait --ack -> stop
            r_add = run_cli(td, "add", "--backend", "inbox", "--codex-session", sid, "--name", "ext-codex", "--ttl", "300")
            self.assertEqual(r_add.returncode, 0, r_add.stdout + r_add.stderr)
            self.assertIn("codex-session", r_add.stdout)
            self.assertIn("already finished", r_add.stdout)

            leases = json.loads(run_cli(td, "list", "--json").stdout)
            self.assertEqual(len(leases), 1)
            lid = leases[0]["id"]
            self.assertEqual(leases[0]["scope"]["kind"], "codex_session")

            r_worker = run_cli(td, "worker", "--codex-session", sid, "--hook-turn", "t-99")
            self.assertEqual(r_worker.returncode, 0, r_worker.stdout + r_worker.stderr)

            r_wait = run_cli(td, "wait", "--id", lid, "--timeout", "3", "--ack", "--json")
            self.assertEqual(r_wait.returncode, 0, r_wait.stdout + r_wait.stderr)
            ev = json.loads(r_wait.stdout)
            self.assertIn("ext-codex", ev["text"])

            self.assertEqual(run_cli(td, "stop", "--id", lid).returncode, 0)

    def test_10_hook_cmux_env_exact_external_uuid_inbox_roundtrip(self):
        codex_sid = "44445555-6666-7777-8888-99990000bbbb"
        claude_sid = "55556666-7777-8888-9999-00001111cccc"
        agy_sid = "66667777-8888-9999-0000-11112222dddd"
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            codex_rollout = home / ".codex/sessions/2026/12/29" / ("rollout-20261229-%s.jsonl" % codex_sid)
            codex_rollout.parent.mkdir(parents=True)
            codex_rollout.write_text(json.dumps({"type": "event_msg", "payload": {"type": "task_complete"}}) + "\n")

            claude_log = home / ".claude/projects/demo" / ("%s.jsonl" % claude_sid)
            claude_log.parent.mkdir(parents=True)
            claude_log.write_text(json.dumps({"type": "system", "subtype": "turn_duration", "uuid": "u-1"}) + "\n")

            agy_log = home / ".gemini/antigravity/brain" / agy_sid / ".system_generated/logs/transcript_full.jsonl"
            agy_log.parent.mkdir(parents=True)
            agy_log.write_text(json.dumps({"step_index": 1, "type": "MODEL_RESPONSE", "status": "DONE"}) + "\n")

            # 1) Codex inbox lease under CMUX_TUI_TERMINAL_ID via real `hook` entry + control without env
            r_add = run_cli(td, "add", "--backend", "inbox", "--codex-session", codex_sid, "--name", "cmux-codex", "--ttl", "300")
            self.assertEqual(r_add.returncode, 0, r_add.stdout + r_add.stderr)
            lid_codex = json.loads(run_cli(td, "list", "--json").stdout)[0]["id"]

            codex_payload_t1 = json.dumps({
                "session_id": codex_sid,
                "turn_id": "turn-cmux-1",
                "transcript_path": str(codex_rollout),
                "cwd": "/tmp/demo",
            })
            r_hook = run_cli(td, "hook", stdin_data=codex_payload_t1, extra_env={"CMUX_TUI_TERMINAL_ID": "term_cmux_1"})
            self.assertEqual(r_hook.returncode, 0, r_hook.stdout + r_hook.stderr)
            r_wait = run_cli(td, "wait", "--id", lid_codex, "--ack", "--timeout", "2", "--json")
            self.assertEqual(r_wait.returncode, 0, r_wait.stdout + r_wait.stderr)
            self.assertIn("cmux-codex", json.loads(r_wait.stdout)["text"])

            # Duplicate same (session, turn) must be suppressed
            r_dup = run_cli(td, "hook", stdin_data=codex_payload_t1, extra_env={"CMUX_TUI_TERMINAL_ID": "term_cmux_1"})
            self.assertEqual(r_dup.returncode, 0, r_dup.stdout + r_dup.stderr)
            self.assertEqual(run_cli(td, "wait", "--id", lid_codex, "--ack", "--timeout", "1", "--json").returncode, 2)

            # Control without CMUX_TUI_TERMINAL_ID on new turn also delivers and dedupes
            codex_payload_t2 = json.dumps({
                "session_id": codex_sid,
                "turn_id": "turn-plain-2",
                "transcript_path": str(codex_rollout),
                "cwd": "/tmp/demo",
            })
            self.assertEqual(run_cli(td, "hook", stdin_data=codex_payload_t2).returncode, 0)
            r_wait2 = run_cli(td, "wait", "--id", lid_codex, "--ack", "--timeout", "2", "--json")
            self.assertEqual(r_wait2.returncode, 0, r_wait2.stdout + r_wait2.stderr)
            self.assertIn("cmux-codex", json.loads(r_wait2.stdout)["text"])
            self.assertEqual(run_cli(td, "hook", stdin_data=codex_payload_t2).returncode, 0)
            self.assertEqual(run_cli(td, "wait", "--id", lid_codex, "--ack", "--timeout", "1", "--json").returncode, 2)
            self.assertEqual(run_cli(td, "stop", "--id", lid_codex).returncode, 0)

            # 2) Claude Stop under CMUX_TUI_TERMINAL_ID delivers; non-Stop event is ignored
            self.assertEqual(
                run_cli(td, "add", "--backend", "inbox", "--claude-session", claude_sid, "--name", "cmux-claude", "--ttl", "300").returncode,
                0,
            )
            lid_claude = json.loads(run_cli(td, "list", "--json").stdout)[0]["id"]
            claude_pre = json.dumps({
                "session_id": claude_sid,
                "prompt_id": "p-pre",
                "transcript_path": str(claude_log),
                "hook_event_name": "PreToolUse",
            })
            self.assertEqual(run_cli(td, "hook", stdin_data=claude_pre, extra_env={"CMUX_TUI_TERMINAL_ID": "term_cmux_1"}).returncode, 0)
            self.assertEqual(run_cli(td, "wait", "--id", lid_claude, "--ack", "--timeout", "1", "--json").returncode, 2)

            claude_stop = json.dumps({
                "session_id": claude_sid,
                "prompt_id": "p-1",
                "transcript_path": str(claude_log),
                "hook_event_name": "Stop",
            })
            self.assertEqual(run_cli(td, "hook", stdin_data=claude_stop, extra_env={"CMUX_TUI_TERMINAL_ID": "term_cmux_1"}).returncode, 0)
            r_wait_cl = run_cli(td, "wait", "--id", lid_claude, "--ack", "--timeout", "2", "--json")
            self.assertEqual(r_wait_cl.returncode, 0, r_wait_cl.stdout + r_wait_cl.stderr)
            self.assertIn("cmux-claude", json.loads(r_wait_cl.stdout)["text"])
            self.assertEqual(run_cli(td, "hook", stdin_data=claude_stop, extra_env={"CMUX_TUI_TERMINAL_ID": "term_cmux_1"}).returncode, 0)
            self.assertEqual(run_cli(td, "wait", "--id", lid_claude, "--ack", "--timeout", "1", "--json").returncode, 2)
            self.assertEqual(run_cli(td, "stop", "--id", lid_claude).returncode, 0)

            # 3) Antigravity Stop under CMUX_TUI_TERMINAL_ID delivers; non-is_agy payload is ignored
            self.assertEqual(
                run_cli(td, "add", "--backend", "inbox", "--agy-session", agy_sid, "--name", "cmux-agy", "--ttl", "300").returncode,
                0,
            )
            lid_agy = json.loads(run_cli(td, "list", "--json").stdout)[0]["id"]
            non_agy = json.dumps({
                "conversation_id": agy_sid,
                "hook_event_name": "stop",
            })
            self.assertEqual(run_cli(td, "hook", stdin_data=non_agy, extra_env={"CMUX_TUI_TERMINAL_ID": "term_cmux_1"}).returncode, 0)
            self.assertEqual(run_cli(td, "wait", "--id", lid_agy, "--ack", "--timeout", "1", "--json").returncode, 2)

            agy_stop = json.dumps({
                "conversationId": agy_sid,
                "turnId": "a-1",
                "hookEventName": "Stop",
                "transcriptPath": str(agy_log),
            })
            self.assertEqual(run_cli(td, "hook", stdin_data=agy_stop, extra_env={"CMUX_TUI_TERMINAL_ID": "term_cmux_1"}).returncode, 0)
            r_wait_ag = run_cli(td, "wait", "--id", lid_agy, "--ack", "--timeout", "2", "--json")
            self.assertEqual(r_wait_ag.returncode, 0, r_wait_ag.stdout + r_wait_ag.stderr)
            self.assertIn("cmux-agy", json.loads(r_wait_ag.stdout)["text"])
            self.assertEqual(run_cli(td, "hook", stdin_data=agy_stop, extra_env={"CMUX_TUI_TERMINAL_ID": "term_cmux_1"}).returncode, 0)
            self.assertEqual(run_cli(td, "wait", "--id", lid_agy, "--ack", "--timeout", "1", "--json").returncode, 2)
            self.assertEqual(run_cli(td, "stop", "--id", lid_agy).returncode, 0)

    def test_foreground_codex_session(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            sid = "11111111-2222-4333-8444-555555555555"
            other = "99999999-2222-4333-8444-555555555555"
            path = mod.CODEX_HOOKS.parent / "sessions/2026/01/02" / ("rollout-2026-01-02T00-00-00-" + sid + ".jsonl")
            process = {"pid": 50, "foreground_executable": "/opt/bin/codex"}
            files = "p77\nccodex\nf4\nau\nn%s\n" % path
            with mock.patch.object(mod, "cmux", return_value=(0, json.dumps(process), "")) as cmux, \
                 mock.patch.object(mod.subprocess, "check_output") as read:
                for listing, expected in (
                    (files, sid),
                    (files + "f9\nar\nn%s\n" % str(path).replace(sid, other), sid),
                    (files + "f9\naw\nn%s\n" % str(path).replace(sid, other), ""),
                    (files.replace("au\n", "ar\n"), ""),
                    (files.replace("ccodex", "cother"), ""),
                    (files.replace(".codex", ".other"), ""),
                    (files.replace("p77", "p123"), ""),
                ):
                    read.side_effect = ["77\n", listing, "77\n"]
                    self.assertEqual(mod._foreground_codex_session("term_a"), expected, "foreground rollout")
                read.side_effect = ["77\n", files, "78\n"]
                self.assertEqual(mod._foreground_codex_session("term_a"), "", "foreground changed")
                read.side_effect = FileNotFoundError()
                self.assertEqual(mod._foreground_codex_session("term_a"), "", "no lsof")
                read.reset_mock()
                cmux.return_value = (0, json.dumps(dict(process, foreground_executable="/bin/sh")), "")
                self.assertEqual(mod._foreground_codex_session("term_a"), "", "wrong foreground")
                read.assert_not_called()

    def test_11_cmux_tab_and_exact_uuid_coexistence_and_isolation(self):
        with tempfile.TemporaryDirectory() as td, load_mod(td) as mod:
            now = time.time()
            codex_sid = "11111111-aaaa-bbbb-cccc-000000000001"
            claude_sid = "22222222-aaaa-bbbb-cccc-000000000002"
            agy_sid = "33333333-aaaa-bbbb-cccc-000000000003"
            other_sid = "99999999-aaaa-bbbb-cccc-000000000099"

            def build_topo():
                snap = {
                    "agents": [
                        {"terminal_id": "term_a", "updated_at_ms": 100000,
                         "extra": {"agent": "codex", "agent_session_id": codex_sid}},
                        {"terminal_id": "term_c", "updated_at_ms": 100000,
                         "extra": {"agent": "claude", "agent_session_id": claude_sid}},
                        {"terminal_id": "term_b", "updated_at_ms": 100000,
                         "extra": {"agent": "antigravity", "agent_session_id": agy_sid}},
                    ],
                    "workspaces": [{"id": "ws_1", "name": "work"}],
                    "screens": [{"id": "scr_1", "workspace_id": "ws_1"}],
                    "panes": [{"id": "pane_1", "screen_id": "scr_1"}],
                    "tabs": [
                        {"id": "tab_sup", "pane_id": "pane_1", "name": "sup", "content_id": "term_sup"},
                        {"id": "tab_a", "pane_id": "pane_1", "name": "worker-codex", "content_id": "term_a"},
                        {"id": "tab_c", "pane_id": "pane_1", "name": "worker-claude", "content_id": "term_c"},
                        {"id": "tab_b", "pane_id": "pane_1", "name": "worker-agy", "content_id": "term_b"},
                    ],
                    "terminals": [
                        {"id": "term_sup", "tab_id": "tab_sup", "lifecycle": "running", "cwd": "/tmp/p",
                         "extra": {"agent": "claude"}},
                        {"id": "term_a", "tab_id": "tab_a", "lifecycle": "running", "cwd": "/tmp/p",
                         "extra": {"agent": "codex", "agent_session_id": codex_sid}},
                        {"id": "term_c", "tab_id": "tab_c", "lifecycle": "running", "cwd": "/tmp/p",
                         "extra": {"agent": "claude", "agent_session_id": claude_sid}},
                        {"id": "term_b", "tab_id": "tab_b", "lifecycle": "running", "cwd": "/tmp/p",
                         "extra": {"agent": "antigravity", "agent_session_id": agy_sid}},
                    ],
                }
                return mod.Topology(snap)

            def wargs(terminal, harness, sid, turn, **kw):
                base = dict(
                    terminal=terminal, hook_harness=harness, hook_session=sid, hook_turn=turn,
                    agent_session=None, agy_session=None, claude_session=None, codex_session=None,
                    tmux_pane=None, tmux_server="", session_name="", cwd="", exact_session_only=False,
                )
                base.update(kw)
                return mod.argparse.Namespace(**base)

            cases = [
                ("codex", "term_a", "tab_a", "codex_session", codex_sid, "t-1"),
                ("claude", "term_c", "tab_c", "claude_session", claude_sid, "p-1"),
                ("antigravity", "term_b", "tab_b", "agy_session", agy_sid, "a-1"),
            ]
            for harness, term, tab_id, ext_kind, sid, turn_id in cases:
                with self.subTest(harness=harness):
                    topo = build_topo()
                    l_tab = self._make_lease(now, lease_id="L_tab_" + harness, kind="tab", scope_id=tab_id, name=harness + "-tab")
                    l_ext = self._make_lease(now, lease_id="L_ext_" + harness, backend="inbox", kind=ext_kind, scope_id=sid, name=harness + "-ext")
                    with mod.registry(write=True) as reg:
                        reg["leases"] = [l_tab, l_ext]

                    with mock.patch.object(mod, "snapshot", return_value=topo), \
                         mock.patch.object(mod, "flush_supervisor_batches", return_value=[]):
                        # Matching hook wakes BOTH tab lease and exact UUID inbox lease once each
                        mod.cmd_worker(wargs(term, harness, sid, turn_id))
                        by_id = {x["id"]: x for x in mod.read_registry()["leases"]}
                        self.assertEqual(len(by_id["L_tab_" + harness]["queue"]), 1)
                        self.assertEqual(len(by_id["L_ext_" + harness]["queue"]), 1)

                        # Same (session, turn) duplicate is suppressed for BOTH leases
                        mod.cmd_worker(wargs(term, harness, sid, turn_id))
                        by_id = {x["id"]: x for x in mod.read_registry()["leases"]}
                        self.assertEqual(len(by_id["L_tab_" + harness]["queue"]), 1)
                        self.assertEqual(len(by_id["L_ext_" + harness]["queue"]), 1)

                        # Cross-session different UUID hook must NOT wake either lease
                        mod.cmd_worker(wargs(term, harness, other_sid, "t-other"))
                        by_id = {x["id"]: x for x in mod.read_registry()["leases"]}
                        self.assertEqual(len(by_id["L_tab_" + harness]["queue"]), 1)
                        self.assertEqual(len(by_id["L_ext_" + harness]["queue"]), 1)

            # A reused Codex terminal may still be registered to the previous agent.
            topo = build_topo()
            topo.terms["term_a"]["extra"].update(agent="antigravity", agent_session_id=agy_sid,
                                                  program_status=[{"app": "codex", "state": "done"}])
            topo.agents[0]["extra"].update(agent="antigravity", agent_session_id=agy_sid)
            with mod.registry(write=True) as reg:
                reg["leases"] = [
                    self._make_lease(now, lease_id="L_tab", kind="tab", scope_id="tab_a"),
                    self._make_lease(now, lease_id="L_ext", backend="inbox", kind="codex_session", scope_id=codex_sid),
                ]
            with mock.patch.object(mod, "snapshot", return_value=topo), \
                 mock.patch.object(mod, "flush_supervisor_batches", return_value=[]), \
                 mock.patch.object(mod, "_foreground_codex_session", return_value=codex_sid) as foreground:
                for sid, turn in ((codex_sid, "main"), (codex_sid, "main"), (other_sid, "wrong")):
                    mod.cmd_worker(wargs("term_a", "codex", sid, turn))
                self.assertEqual({x["id"]: x["seq"] for x in mod.read_registry()["leases"]}, {"L_tab": 1, "L_ext": 1})
                foreground.return_value = ""
                mod.cmd_worker(wargs("term_a", "codex", codex_sid, "no-proof"))
                self.assertEqual({x["id"]: x["seq"] for x in mod.read_registry()["leases"]}, {"L_tab": 1, "L_ext": 2})

            # Subtask isolation: AGENT_WATCHDOG_SUBTASK=1 strips CMUX_TUI_TERMINAL_ID and only exact UUID lease wakes
            topo = build_topo()
            l_tab = self._make_lease(now, lease_id="L_tab_sub", kind="tab", scope_id="tab_a", name="codex-tab")
            l_ext = self._make_lease(now, lease_id="L_ext_sub", backend="inbox", kind="codex_session", scope_id=codex_sid, name="codex-ext")
            with mod.registry(write=True) as reg:
                reg["leases"] = [l_tab, l_ext]
            with mock.patch.object(mod, "snapshot", return_value=topo), \
                 mock.patch.object(mod, "flush_supervisor_batches", return_value=[]):
                mod.cmd_worker(wargs(None, "", "", "t-sub", codex_session=codex_sid, exact_session_only=True))
                by_id = {x["id"]: x for x in mod.read_registry()["leases"]}
                self.assertEqual(len(by_id["L_tab_sub"]["queue"]), 0)
                self.assertEqual(len(by_id["L_ext_sub"]["queue"]), 1)

            # Reused AGY terminal coexistence: live status-bar session wakes BOTH tab lease and exact UUID inbox lease,
            # while stale registered old_sid wakes NEITHER.
            old_sid = agy_sid
            new_sid = "44444444-aaaa-bbbb-cccc-000000000004"
            topo_agy = build_topo()
            topo_agy.terms["term_b"]["extra"] = {
                "agent": "antigravity",
                "activity": {"since_ms": 200000},
                "program_status": [{"app": "antigravity", "state": "done", "updated_at_ms": 205000}],
            }
            full_bar = "\n".join([
                "Done.",
                "model │ ctx ██░░ 25%",
                "cwd ~/demo │ branch main │ id %s" % new_sid,
            ])
            l_tab_agy = self._make_lease(now, lease_id="L_tab_reused", kind="tab", scope_id="tab_b", name="agy-tab")
            l_ext_agy = self._make_lease(now, lease_id="L_ext_reused", backend="inbox", kind="agy_session", scope_id=new_sid, name="agy-ext")
            with mod.registry(write=True) as reg:
                reg["leases"] = [l_tab_agy, l_ext_agy]
            with mock.patch.object(mod, "snapshot", return_value=topo_agy), \
                 mock.patch.object(mod, "cmux", return_value=(0, json.dumps({"text": full_bar}), "")), \
                 mock.patch.object(mod, "flush_supervisor_batches", return_value=[]):
                # Stale old_sid wakes neither
                mod.cmd_worker(wargs("term_b", "antigravity", old_sid, "a-old"))
                by_id = {x["id"]: x for x in mod.read_registry()["leases"]}
                self.assertEqual(len(by_id["L_tab_reused"]["queue"]), 0)
                self.assertEqual(len(by_id["L_ext_reused"]["queue"]), 0)

                # Live new_sid wakes BOTH tab lease and exact UUID inbox lease
                mod.cmd_worker(wargs("term_b", "antigravity", new_sid, "a-new"))
                by_id = {x["id"]: x for x in mod.read_registry()["leases"]}
                self.assertEqual(len(by_id["L_tab_reused"]["queue"]), 1)
                self.assertEqual(len(by_id["L_ext_reused"]["queue"]), 1)

            # Supervisor turn-end flush delivers queued items without self-wakeup
            flushed = []
            l_sup = self._make_lease(now, lease_id="L_sup_flush", kind="tab", scope_id="tab_a", name="codex-tab")
            l_sup["queue"] = [{"terminal": "term_a", "name": "codex-tab", "at": now, "count": 1, "kind": "turn_end"}]
            with mod.registry(write=True) as reg:
                reg["leases"] = [l_sup]
            with mock.patch.object(mod, "snapshot", return_value=build_topo()), \
                 mock.patch.object(mod, "flush_supervisor_batches", side_effect=lambda b, *a, **kw: (flushed.append((b, kw)), [])[1]):
                mod.cmd_worker(wargs("term_sup", "claude", other_sid, "sup-1"))
            self.assertEqual(len(flushed), 1)
            self.assertIn("term_sup", flushed[0][0])
            self.assertEqual(flushed[0][1].get("wait_term"), "term_sup")
            self.assertEqual(len(mod.read_registry()["leases"][0]["queue"]), 1)

            # Hook boundary under Codex primary terminal: missing-event Claude & non-is_agy payloads
            # MUST preserve --hook-harness/--hook-session and add --no-external-exact so cmd_worker
            # rejects both the Codex tab lease (via mismatch_reason) and exact external UUID leases.
            l_tab_guard = self._make_lease(now, lease_id="L_tab_guard", kind="tab", scope_id="tab_a", name="codex-tab")
            l_ext_cl = self._make_lease(now, lease_id="L_ext_cl", backend="inbox", kind="claude_session", scope_id=claude_sid, name="claude-ext")
            l_ext_ag = self._make_lease(now, lease_id="L_ext_ag", backend="inbox", kind="agy_session", scope_id=agy_sid, name="agy-ext")
            with mod.registry(write=True) as reg:
                reg["leases"] = [l_tab_guard, l_ext_cl, l_ext_ag]

            guard_cases = [
                (
                    "claude-missing-event",
                    {"session_id": claude_sid, "transcript_path": "/tmp/.claude/projects/p/%s.jsonl" % claude_sid},
                    "claude", claude_sid,
                ),
                (
                    "agy-non-is-agy",
                    {"conversation_id": agy_sid, "hook_event_name": "stop"},
                    "antigravity", agy_sid,
                ),
            ]
            for label, payload, exp_harness, exp_sid in guard_cases:
                with self.subTest(guard=label):
                    spawned = []
                    agent = "claude" if exp_harness == "claude" else "agy"
                    with mock.patch.dict(os.environ, {"CMUX_TUI_TERMINAL_ID": "term_a"}), \
                         mock.patch.object(mod, "_walk_ancestry", return_value=[agent]), \
                         mock.patch.object(mod, "read_stdin", return_value=json.dumps(payload).encode()), \
                         mock.patch.object(mod, "hook_spawn", side_effect=spawned.append):
                        mod.hook()
                    self.assertEqual(len(spawned), 1)
                    argv = spawned[0]
                    self.assertIn("--hook-harness", argv)
                    self.assertEqual(argv[argv.index("--hook-harness") + 1], exp_harness)
                    self.assertIn("--hook-session", argv)
                    self.assertEqual(argv[argv.index("--hook-session") + 1], exp_sid)
                    self.assertIn("--no-external-exact", argv)

                    with mock.patch.object(mod, "snapshot", return_value=build_topo()), \
                         mock.patch.object(mod, "flush_supervisor_batches", return_value=[]):
                        mod.cmd_worker(wargs(
                            "term_a", exp_harness, exp_sid, "t-guard", no_external_exact=True,
                        ))
                    by_id = {x["id"]: x for x in mod.read_registry()["leases"]}
                    self.assertEqual(len(by_id["L_tab_guard"]["queue"]), 0)
                    self.assertEqual(len(by_id["L_ext_cl"]["queue"]), 0)
                    self.assertEqual(len(by_id["L_ext_ag"]["queue"]), 0)


class TestPublicPrivacyHygiene(unittest.TestCase):
    def test_no_machine_paths_or_secret_tokens(self):
        forbidden = [
            "/Users/",
            "BEGIN PRIVATE KEY",
            "ghp_",
            "github_pat_",
        ]
        for path in REPO_ROOT.rglob("*"):
            if not path.is_file() or ".git" in path.parts or "__pycache__" in path.parts:
                continue
            if path == Path(__file__).resolve():
                continue
            if path.suffix in (".png", ".jpg", ".jpeg", ".webp", ".ico"):
                continue
            text = path.read_text(errors="ignore")
            for token in forbidden:
                self.assertNotIn(token, text, "forbidden token %r found in %s" % (token, path))


if __name__ == "__main__":
    unittest.main(verbosity=2)
