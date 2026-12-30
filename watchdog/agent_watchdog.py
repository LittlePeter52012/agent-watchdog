#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""agent-watchdog: lease-based cross-agent supervision and turn-completion wakeup.

Subcommands:
  hook       Invoked by agent turn-completion hooks; fast-exits when idle/no leases,
             otherwise spawns a one-shot background worker.
  add        Register or renew a supervision lease (--tab, --workspace, or --agy-session).
  cmux-reply Check or send a one-shot review reply to an authorized local cmux terminal.
  stop       Deregister leases for the current supervisor (or --id / --all).
  list       List active leases and pending queues (runs expiry/scope-close checks first).
  tick       Run expiry and scope-close checks only.
  timer      One-shot expiry timer per lease; exits automatically when lease ends.
  install    Idempotently install turn-completion hooks (supports --tools and --dry-run).
  uninstall  Cleanly remove agent-watchdog hooks while preserving unrelated hooks.
  doctor     Verify hook installation, CLI presence, and registry status.
  adapters   List supported agent tool hook adapters and verification status.
  version    Print CLI version.

State and logs live in ~/.local/state/agent-watchdog/ (override via AGENT_WATCHDOG_STATE_DIR).
"""
import os
import select
import signal
import sys


def _state_dir_str():
    override = os.environ.get("AGENT_WATCHDOG_STATE_DIR")
    if override:
        return os.path.expanduser(override)
    return os.path.expanduser("~/.local/state/agent-watchdog")


REGISTRY_FILE = os.path.join(_state_dir_str(), "leases.json")
SELF_PATH = os.path.realpath(__file__)
STDIN_LIMIT = 256 * 1024


def read_stdin(first_wait=0.05):
    """Read hook stdin payload with bounded wait and 256KB cap."""
    if os.isatty(0):
        return b""
    chunks = []
    size = 0
    try:
        while size < STDIN_LIMIT:
            ready, _, _ = select.select([0], [], [], first_wait if not chunks else 0.2)
            if not ready:
                break
            chunk = os.read(0, 65536)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
    except Exception:
        pass
    return b"".join(chunks)


def is_uuid(text):
    if not isinstance(text, str) or len(text) != 36:
        return False
    if text[8] != "-" or text[13] != "-" or text[18] != "-" or text[23] != "-":
        return False
    hexpart = text.replace("-", "")
    return len(hexpart) == 32 and all(c in "0123456789abcdefABCDEF" for c in hexpart)


def hook_spawn(args):
    try:
        import subprocess
        subprocess.Popen(
            [sys.executable, "-I", SELF_PATH, "worker"] + args,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True, close_fds=True,
        )
    except Exception:
        pass


def current_session():
    return (os.environ.get("CMUX_AGENT_SESSION_ID") or os.environ.get("CMUX_AGENT_SESSION")
            or os.environ.get("ACPMUX_SESSION_ID"))


def ide_host():
    """Return True when running inside an IDE host that may inherit launcher cmux env vars."""
    return (os.environ.get("TERM_PROGRAM") == "vscode" or
            (os.environ.get("VSCODE_PID") and is_uuid(os.environ.get("ANTIGRAVITY_CONVERSATION_ID"))))


def normalize_harness(name):
    if not isinstance(name, str):
        return ""
    low = name.strip().lower()
    if low in ("claude", "claude-code"):
        return "claude"
    if low == "codex":
        return "codex"
    if low in ("agy", "antigravity"):
        return "antigravity"
    if low in ("gemini", "cursor", "opencode"):
        return low
    return ""


def _split_cmd(cmd):
    if not isinstance(cmd, str) or not cmd.strip():
        return []
    try:
        import shlex
        return shlex.split(cmd)
    except Exception:
        return cmd.split()


def _unwrap_argv(argv):
    """Strip env / shell / python / node interpreter wrappers to inspect the underlying command."""
    cur = list(argv)
    for _ in range(4):
        if not cur:
            return []
        base0 = os.path.basename(cur[0]).lower()
        if base0 == "env":
            i = 1
            while i < len(cur) and (cur[i].startswith("-") or "=" in cur[i]):
                i += 1
            cur = cur[i:]
            continue
        if base0 in ("sh", "bash", "zsh", "dash", "node") or base0.startswith("python"):
            i = 1
            stop_opts = {"-c", "-m", "-e", "--eval", "--"}
            val_opts = {"-W", "-X", "-r", "--require", "-o"}
            while i < len(cur):
                tok = cur[i]
                if tok in stop_opts:
                    return cur
                if tok.startswith("-"):
                    i += 2 if tok in val_opts else 1
                    continue
                cur = cur[i:]
                break
            else:
                return cur
            continue
        break
    return cur


def _agent_cmd_info(argv):
    argv = _unwrap_argv(argv)
    if not argv:
        return None
    tok0 = argv[0]
    base0 = os.path.basename(tok0).lower()
    rest = argv[1:]
    if base0 == "claude" or "/.local/share/claude/versions/" in tok0 or "/anthropic.claude-code-" in tok0:
        non_interactive = False
        for tok in rest:
            if tok == "--":
                break
            if tok in ("-p", "--print"):
                non_interactive = True
                break
        return ("claude", non_interactive)
    if base0 == "codex":
        if "app-server" in rest[:6]:
            return None
        non_interactive = False
        val_opts = {"-m", "-c", "-C", "-s", "-p", "-a", "-i", "-o",
                    "--model", "--config", "--cd", "--sandbox", "--profile",
                    "--ask-for-approval", "--image", "--output-last-message",
                    "--add-dir", "--enable", "--disable"}
        j = 0
        while j < len(rest):
            tok = rest[j]
            if tok == "--":
                break
            if tok in val_opts:
                j += 2
                continue
            if tok.startswith("-"):
                j += 1
                continue
            non_interactive = (tok == "exec")
            break
        return ("codex", non_interactive)
    if base0 == "agy":
        if rest and rest[0] == "remote-control":
            return None
        non_interactive = False
        for tok in rest:
            if tok == "--":
                break
            if tok in ("-p", "--print"):
                non_interactive = True
                break
        return ("antigravity", non_interactive)
    if base0 == "gemini":
        non_interactive = False
        for tok in rest:
            if tok == "--":
                break
            if tok in ("-p", "--prompt"):
                non_interactive = True
                break
        return ("gemini", non_interactive)
    return None


def _claude_session_arg(argv):
    """Read one explicit session ID before --. Distinguish absent from invalid."""
    sid = ""
    for i, arg in enumerate(argv[1:], 1):
        if arg == "--":
            break
        if arg == "--session-id":
            value = argv[i + 1] if i + 1 < len(argv) else ""
        elif arg.startswith("--session-id="):
            value = arg.split("=", 1)[1]
        else:
            continue
        if sid or not is_uuid(value):
            return None
        sid = value.lower()
    return sid


def _claude_daemon_chain(agents, hook_session):
    """Only collapse adjacent REPL, PTY host, daemon and optional launcher, child first."""
    if len(agents) not in (3, 4):
        return False
    for i, (name, non_interactive, depth, _) in enumerate(agents):
        if name != "claude" or non_interactive or depth != agents[0][2] + i:
            return False
    leaf, host, daemon, *launcher = [a[3] for a in agents]
    if host[1:2] != ["--bg-pty-host"] or "--" not in host or daemon[1:3] != ["daemon", "run"]:
        return False
    sid = _claude_session_arg(leaf)
    if not sid or (hook_session and hook_session != sid):
        return False
    if any(_claude_session_arg(a) != "" for a in (host, daemon, *launcher)):
        return False
    payload = host[host.index("--") + 1:]
    if len(payload) == 1:
        return payload[0].lower() == sid
    return (_agent_cmd_info(payload) == ("claude", False)
            and _claude_session_arg(payload) == sid)


def classify_call_chain(commands, hook_session=""):
    """Classify whether the process ancestry belongs to a non-interactive or nested CLI subtask."""
    agents = []
    for depth, cmd in enumerate(commands or ()):
        argv = _split_cmd(cmd)
        if not argv:
            continue
        unwrapped = _unwrap_argv(argv)
        if unwrapped and os.path.basename(unwrapped[0]).lower() == "agent_watchdog.py":
            continue
        if "agent_watchdog.py hook" in str(cmd) and os.path.basename(argv[0]).lower() in ("sh", "bash", "zsh", "dash"):
            continue
        info = _agent_cmd_info(argv)
        if info is not None:
            agents.append((*info, depth, unwrapped))
    if agents and agents[0][1]:
        return "non-interactive:%s" % agents[0][0]
    if len(agents) >= 2 and not _claude_daemon_chain(agents, hook_session):
        return "nested-agent"
    return ""


def _walk_ancestry(start_pid=None, max_depth=16):
    """Read-only walk of the current process ancestor command lines (up to max_depth)."""
    import subprocess
    pid = os.getppid() if start_pid is None else start_pid
    commands = []
    seen = set()
    for _ in range(max_depth):
        if not pid or pid <= 1 or pid in seen:
            break
        seen.add(pid)
        try:
            done = subprocess.run(
                ["/bin/ps", "-p", str(pid), "-o", "ppid=,command="],
                capture_output=True, text=True, timeout=0.3,
            )
        except Exception:
            break
        row = done.stdout.strip()
        if not row:
            break
        parts = row.split(None, 1)
        if len(parts) != 2 or not parts[0].isdigit():
            break
        ppid = int(parts[0])
        commands.append(parts[1])
        if ppid == pid:
            break
        pid = ppid
    return commands


def detect_subtask_call_chain(hook_session=""):
    if os.environ.get("AGENT_WATCHDOG_SUBTASK") == "1":
        return "subtask-env"
    return classify_call_chain(_walk_ancestry(), hook_session)


def parse_hook_payload(data):
    """Pure parser for turn-completion hook payloads across Claude Code, Codex, and Antigravity."""
    out = {
        "harness": "",
        "session_id": "",
        "codex_raw_session": "",
        "turn_id": "",
        "cwd": "",
        "event": "",
        "is_subagent": False,
        "is_agy": False,
    }
    if not isinstance(data, dict):
        return out
    ev = str(data.get("hook_event_name") or data.get("hookEventName") or "")
    transcript = str(data.get("transcript_path") or "")
    session = data.get("session_id")
    raw_conv = data.get("conversationId") or data.get("conversation_id")
    data_conv = raw_conv.strip().lower() if isinstance(raw_conv, str) else ""
    raw_root = data.get("rootConversationId") or data.get("root_conversation_id")
    root_conv = raw_root.strip().lower() if isinstance(raw_root, str) else ""
    out["event"] = ev
    out["cwd"] = str(data.get("cwd") or "")
    if (ev == "SubagentStop"
            or bool(data.get("agent_id") or data.get("parent_thread_id") or data.get("is_subagent"))
            or bool(root_conv and data_conv and root_conv != data_conv)):
        out["is_subagent"] = True
    # Cursor can omit its transcript. Its conversation_id alone is not an AGY identity.
    if (ev == "stop" and data.get("conversation_id") and not data.get("conversationId")
            and (data.get("cursor_version") or data.get("generation_id")
                 or data.get("status") in ("completed", "aborted", "error"))):
        out["harness"] = "cursor"
        out["session_id"] = data_conv
        out["turn_id"] = str(data.get("generation_id") or "").strip()
    elif ev == "AfterAgent":
        out["harness"] = "gemini"
        if isinstance(session, str):
            out["session_id"] = session.strip().lower()
    elif "/.codex/sessions/" in transcript:
        out["harness"] = "codex"
        if isinstance(session, str) and session.strip():
            out["codex_raw_session"] = session.strip()
            out["session_id"] = session.strip().lower()
        out["turn_id"] = str(data.get("turn_id") or "").strip()
    elif "/.claude/" in transcript:
        out["harness"] = "claude"
        if isinstance(session, str) and session.strip():
            out["session_id"] = session.strip().lower()
        out["turn_id"] = str(data.get("prompt_id") or "").strip()
    elif data_conv and not transcript:
        out["harness"] = "antigravity"
        out["session_id"] = data_conv
        raw_turn = (data.get("turnId") or data.get("turn_id")
                    or data.get("stepIndex") or data.get("step_index") or "")
        out["turn_id"] = str(raw_turn).strip() if raw_turn != "" else ""
        tpath = str(data.get("transcriptPath") or "")
        apath = str(data.get("artifactDirectoryPath") or "")
        out["is_agy"] = (
            "/.gemini/antigravity" in tpath
            or "/.gemini/antigravity" in apath
            or ev in ("Stop", "turn-completion")
        )
    return out


def hook():
    raw_term = None if ide_host() else os.environ.get("CMUX_TUI_TERMINAL_ID")
    raw_tmux = (os.environ.get("TMUX_PANE") or "").strip()
    raw = read_stdin(first_wait=0.05 if (raw_term or raw_tmux) else 0.2)
    try:
        with open(REGISTRY_FILE) as fh:
            reg_text = fh.read()
        if '"leases": []' in reg_text:
            return
    except OSError:
        return
    import json
    try:
        data = json.loads(raw.decode("utf-8", "replace"))
    except Exception:
        data = None
    info = parse_hook_payload(data)
    if info["is_subagent"]:
        return

    term = raw_term
    tmux_pane = raw_tmux
    agent_session = None if ide_host() else current_session()
    env_conv = (os.environ.get("ANTIGRAVITY_CONVERSATION_ID") or "").strip().lower()
    subtask_reason = ""
    if term or tmux_pane or agent_session or env_conv:
        subtask_reason = detect_subtask_call_chain(info["session_id"])
    if subtask_reason:
        # Subtasks (non-interactive -p/exec, nested CLIs, or AGENT_WATCHDOG_SUBTASK=1)
        # must never impersonate a parent terminal/pane/conversation via inherited env vars;
        # only explicit external session UUID leases remain eligible.
        term = None
        tmux_pane = ""
        agent_session = None

    is_agy = info["is_agy"] or (not subtask_reason and bool(env_conv) and env_conv == info["session_id"])
    args = None
    if term:
        if info["harness"] == "claude" and info["event"] and info["event"] != "Stop":
            return
        args = ["--terminal", term]
        if info["harness"]:
            args += ["--hook-harness", info["harness"]]
        if info["session_id"]:
            args += ["--hook-session", info["session_id"]]
        if info["turn_id"]:
            args += ["--hook-turn", info["turn_id"]]
        if info["cwd"]:
            args += ["--cwd", info["cwd"]]
        ext_eligible = (
            (info["harness"] == "codex" and bool(info["codex_raw_session"]) and is_uuid(info["session_id"]))
            or (info["harness"] == "claude" and is_uuid(info["session_id"]) and info["event"] == "Stop")
            or (info["harness"] == "antigravity" and is_uuid(info["session_id"]) and is_agy)
        )
        if not ext_eligible:
            args += ["--no-external-exact"]
    elif agent_session:
        env_harness = normalize_harness(os.environ.get("CMUX_AGENT_HARNESS") or "")
        hook_harness = info["harness"]
        if env_harness and hook_harness and env_harness != hook_harness:
            if hook_harness != "codex":
                return
        else:
            args = ["--agent-session", agent_session]
            session_name = os.environ.get("ACPMUX_SESSION_NAME") or ""
            if session_name:
                args += ["--session-name", session_name]
            if info["turn_id"]:
                args += ["--hook-turn", info["turn_id"]]
    if args is None and tmux_pane:
        args = ["--tmux-pane", tmux_pane]
        tmux_env = (os.environ.get("TMUX") or "").strip()
        if tmux_env:
            parts = tmux_env.split(",")
            if len(parts) >= 2:
                args += ["--tmux-server", "%s:%s" % (parts[0], parts[1])]
        if info["harness"]:
            args += ["--hook-harness", info["harness"]]
        if info["session_id"]:
            args += ["--hook-session", info["session_id"]]
        if info["turn_id"]:
            args += ["--hook-turn", info["turn_id"]]
        if info["harness"] == "claude" and is_uuid(info["session_id"]) and info["event"] == "Stop":
            args += ["--claude-session", info["session_id"]]
        elif info["harness"] == "codex" and info["codex_raw_session"]:
            args += ["--codex-session", info["codex_raw_session"], "--cwd", info["cwd"]]
        elif info["harness"] == "antigravity" and is_uuid(info["session_id"]):
            args += ["--agy-session", info["session_id"]]
    if args is None:
        # External hooks without cmux/tmux terminal env vars (or with inherited vars stripped):
        # 1) Codex (app-server or explicit external codex_session; subtasks enforce --exact-session-only)
        # 2) External Claude Code session (identified via /.claude/ + full UUID + Stop)
        # 3) External Antigravity APP / IDE / standalone CLI session
        if info["harness"] == "codex" and info["codex_raw_session"]:
            if subtask_reason:
                sid_low = info["session_id"]
                if not is_uuid(sid_low) or sid_low not in reg_text or '"codex_session"' not in reg_text:
                    return
                args = ["--codex-session", info["codex_raw_session"], "--cwd", info["cwd"], "--exact-session-only"]
            else:
                args = ["--codex-session", info["codex_raw_session"], "--cwd", info["cwd"]]
            if info["turn_id"]:
                args += ["--hook-turn", info["turn_id"]]
        elif info["harness"] == "claude" and is_uuid(info["session_id"]) and info["event"] == "Stop":
            args = ["--claude-session", info["session_id"]]
            if info["turn_id"]:
                args += ["--hook-turn", info["turn_id"]]
        elif info["harness"] == "antigravity" and is_uuid(info["session_id"]):
            if not is_agy:
                return
            args = ["--agy-session", info["session_id"]]
            if info["turn_id"]:
                args += ["--hook-turn", info["turn_id"]]
        else:
            return
    if args[0] == "--agy-session" and (args[1] not in reg_text or '"agy_session"' not in reg_text):
        return
    if args[0] == "--claude-session" and (args[1] not in reg_text or '"claude_session"' not in reg_text):
        return
    if (info["harness"] == "antigravity" and not data.get("error")
            and (data.get("fullyIdle") is False or data.get("terminationReason") == "SWARM_WAIT")):
        args.append("--hook-background")
    hook_spawn(args)


if len(sys.argv) > 1 and sys.argv[1] == "hook":
    try:
        signal.signal(signal.SIGALRM, lambda *_: os._exit(0))
        signal.alarm(2)
        hook()
    except Exception:
        pass
    try:
        sys.stdout.write("{}\n")
    except Exception:
        pass
    sys.exit(0)

import argparse
import copy
import json
import fcntl
import hashlib
import math
import re
import shlex
import shutil
import stat
import subprocess
import time
import unicodedata
import uuid
from contextlib import contextmanager
from pathlib import Path

STATE = Path(_state_dir_str())
DRAFT_ATTACHMENTS = Path.home() / "Library/Application Support/com.cmuxterm.app/agent-draft-attachments"
REG = STATE / "leases.json"
LOCK = STATE / "leases.lock"
LOG = STATE / "events.log"
SELF = Path(__file__).resolve()
REPO_ROOT = SELF.parent.parent
PYTHON_BIN = os.environ.get("AGENT_WATCHDOG_PYTHON") or (
    "/usr/bin/python3" if os.path.exists("/usr/bin/python3") else sys.executable
)
_POS_SCRIPT = '"$1" -I "$2" hook >/dev/null 2>&1 || exit 0'
_INNER_SUFFIX = " >/dev/null 2>&1 || exit 0"
_LEGACY_V010_SPACED_RE = re.compile(
    r"^/bin/sh -c '.* -I '[^']*/agent_watchdog\.py' hook >/dev/null 2>&1 \|\| exit 0'$"
)
HOOK_CMD = "/bin/sh -c %s _ %s %s" % (
    shlex.quote(_POS_SCRIPT),
    shlex.quote(PYTHON_BIN),
    shlex.quote(str(SELF)),
)
DEFAULT_TTL = 4 * 3600
DEFAULT_PROBE = 120
DEFAULT_STALL = 1800
EXTENDED_STALL_MIN = 5400
LATE_HOOK_GRACE = 180
MAX_RECENT_TURNS = 16
WORKER_SECONDS = 25
DEDUPE_SECONDS = 2.0
PROMPT_MARKS = "❯›>"
SEPARATORS = set("─━═")
VALID_EVENT_KINDS = ("turn_end", "error", "missed_hook", "stall")
VALID_BACKENDS = ("cmux", "tmux", "inbox")
VALID_SCOPE_KINDS = ("tab", "workspace", "pane", "agy_session", "claude_session", "codex_session")

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
SPINNER_CHARS_RE = re.compile(r"[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏◐◓◑◒◴◷◶◵⣾⣽⣻⢿⡿⣟⣯⣷✶✳✢✽✻]+")
DYNAMIC_TIMER_RE = re.compile(
    r"\(\s*\d+[hms](?:\s+\d+[ms])*(?:\s*[•·|]\s*[^)]*)?\)"
    r"|\b\d+h\s*\d+m(?:\s*\d+s)?\b|\b\d+m\s*\d+s\b|\b\d{1,2}:\d{2}(?::\d{2})?\b"
)
STATUS_BAR_RE = re.compile(
    r"(?:Context\s+\d+%\s+used|←\s*for\s+agents|ctx\s+[█░]+|^\s*cwd\s+~?/|^\s*\d+\s+warnings?\b|^\s*└\s*Tip:"
    r"|^\s*[0-9a-f]{8}\s*│\s*\S)",
    re.IGNORECASE,
)
CODEX_RECAP_RE = re.compile(r"^(\s*)↳\s*Recap\s*[:：]", re.IGNORECASE)
_RECAP_CONT_STOP_RE = re.compile(
    r"^\s*(?:[•●⏺◦■⚠❯›>⎿└├│─━═↳✕✖❌#]|[-*+]\s|\d+[.)]\s|" + SPINNER_CHARS_RE.pattern + r")"
)
_SPINNER_GLYPHS = SPINNER_CHARS_RE.pattern
_BRAILLE_GLYPHS = r"[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏⣾⣽⣻⢿⡿⣟⣯⣷]+"
_NON_CHECKBOX = r"(?!\s|[✓✔✕✖✗✘❌]|\[\s*[xX✓✔ ]?\s*\])"
_DURATION_FRAG = r"(?:<\s*)?\d+(?:\.\d+)?(?:ms|[hms])(?:\s+\d+(?:\.\d+)?[ms])*\b"
_INTERRUPT_FRAG = r"(?:esc|ctrl\+c)\s+to\s+interrupt\b"
COMPLETED_SPINNER_RE = re.compile(
    rf"^(?![^\n]*{_INTERRUPT_FRAG})\s*(?:"
    rf"(?:(?:{_SPINNER_GLYPHS}|[─━═]+)\s+[\w'-]+(?:\s+[\w'-]+){{0,5}}|Worked)\s+for\s+{_DURATION_FRAG}"
    rf"|{_SPINNER_GLYPHS}\s+[^\n]*?[·•]\s*done\b"
    rf")",
    re.IGNORECASE,
)
_COMPACTING_RE = re.compile(
    rf"^\s*(?:(?:{_SPINNER_GLYPHS}|[•·◦])\s+)?compacting\s+context\b"
    rf"(?:\s*(?:…|\.\.\.|\([^()\n]*\)|(?:\d+h\s*)?(?:\d+m\s*)?\d+s\b))*(?:\s*[·•|][^\n]*)?\s*$",
    re.IGNORECASE,
)
_PURE_INTERRUPT_RE = re.compile(
    rf"^\s*(?:(?:{_SPINNER_GLYPHS}|[•·◦⎿└│])\s*|\(\s*)?"
    rf"(?:{_INTERRUPT_FRAG}|(?:\d+(?:\.\d+)?[hms]\s*)+[·•|]\s*{_INTERRUPT_FRAG})"
    rf"(?:\s*\)|\s*[·•|][^\n]*)?\s*$",
    re.IGNORECASE,
)
ACTIVE_SPINNER_RE = re.compile(
    rf"(?:"
    rf"{_PURE_INTERRUPT_RE.pattern}"
    rf"|^\s*(?:{_SPINNER_GLYPHS}|[•·◦])\s+{_NON_CHECKBOX}[^\n]*?[·•|(]\s*{_INTERRUPT_FRAG}(?:\s*\)|\s*[·•|][^\n]*)?\s*$"
    rf"|^\s*{_NON_CHECKBOX}[^\n]*?\(\s*\d+(?:\.\d+)?[hms][^()\n]*[·•|]\s*{_INTERRUPT_FRAG}\s*\)\s*$"
    rf"|{_COMPACTING_RE.pattern}"
    rf"|^\s*(?:(?:{_SPINNER_GLYPHS}|[•·◦])\s+)?(?:working|thinking)\s*(?:…|\.\.\.|\(\s*\d|\s+(?:\d+h\s*)?(?:\d+m\s*)?\d+s\b)"
    rf"|^\s*(?:{_SPINNER_GLYPHS}|[•·◦])\s+(?:working|thinking)\s*$"
    rf"|^\s*{_SPINNER_GLYPHS}\s+{_NON_CHECKBOX}[^\n]*?(?:…|\.\.\.|\(\s*\d+(?:\.\d+)?[hms]\b|{_INTERRUPT_FRAG})"
    rf"|^\s*{_SPINNER_GLYPHS}\s+{_NON_CHECKBOX}(?![^\n]*\bfor\s+(?:<\s*)?\d)[^\n]*?\s(?:\d+h\s*)?(?:\d+m\s*)?\d+s\s*$"
    rf"|^\s*{_BRAILLE_GLYPHS}\s+{_NON_CHECKBOX}\S"
    rf")",
    re.IGNORECASE,
)
_LONG_CMD_FRAG = r"\b(?:pytest|unittest|cargo\s+test|npm\s+test|latexmk|docker\s+build)\b"
_LONG_CMD_RE = re.compile(_LONG_CMD_FRAG, re.IGNORECASE)
LONG_GRACE_RE = re.compile(
    rf"(?:^\s*(?:(?:{_SPINNER_GLYPHS}|[●⏺•·◦⎿└│])\s+)?(?:(?:bash|shell|exec|run|command)\s*\(|(?:running|executing)\b)[^\n]*{_LONG_CMD_FRAG}"
    rf"|^\s*(?:[\w.-]+@[\w.-]+:[^\s$%]*)?[$%]\s+[^\n]*{_LONG_CMD_FRAG}"
    rf"|^\s*(?:[│|•·◦⎿└]\s*)?running\s+\d+\s+tests?\b)",
    re.IGNORECASE,
)
ERROR_BANNER_RE = re.compile(
    r"^\s*(?:[■⎿✕✖⚠●×!❌⏺]\ufe0f?\s*)*(?:(?:error|unexpected error|network error):\s*)?"
    r"(?:stream\s+disconnected(?:\s+before\s+completion)?|transport\s+error|error\s+decoding\s+response\s+body"
    r"|connection\s+reset|connection\s+error|econnreset|econnrefused|etimedout|broken\s+pipe|failed\s+to\s+reconnect"
    r"|fetch\s+failed|socket\s+hang\s+up|request\s+timed\s+out|could\s+not\s+connect|stream\s+ended\s+unexpectedly"
    r"|api\s+error|overloaded(?:_error)?|rate_limit_error|internal\s+server\s+error"
    r"|http\s+50[234]|status\s+(?:code\s+)?(?:5\d\d|529)|encountered\s+an\s+error|fatal\s+error|request\s+failed|interrupted\s*·)",
    re.IGNORECASE,
)
AGY_NETWORK_ERR_RE = re.compile(
    r"^\s*⚠\ufe0f?\s+there\s+was\s+a\s+network\s+issue\s+connecting\s+to\s+the\s+server\b",
    re.IGNORECASE,
)
AGY_ERROR_ID_RE = re.compile(r"^\s*error\s+id\s*:\s*\S+", re.IGNORECASE)
AGY_DONE_BOARD_RE = re.compile(
    r"^(?:[✓✔☑●•·◦]\s*)?(?:Done\s+board|Swarm(?:\(.+\))?\s+Done\s+·\s+\d+ posts? · alt\+s board(?: · alt\+x dismiss)?)$",
    re.IGNORECASE,
)
CODEX_EMPTY_RE = re.compile(r"Ask Codex (?:to do )?anything(?:\.\.\.|…)?", re.IGNORECASE)
AGY_ACTIVE_BOARD_RE = re.compile(
    r"^\s*(?:[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏◐◓◑◒◴◷◶◵⣾⣽⣻⢿⡿⣟⣯⣷✶✳✢✽✻▶▸▹►•●◦]\s*)?"
    r"(?:Working|Running|In\s+progress|Active|Pending)\s+(?:board|workers?|tasks?|subagents?)\b"
    r"|\b\d+\s+(?:active|running)\s+(?:workers?|subagents?|tasks?)\b",
    re.IGNORECASE,
)
CMUX_REPLY_LIMIT = 3500
PLACEHOLDER_RE = re.compile(
    r'^(?:Ask\s+\w+\s+to\s+do\s+anything|Type\s+a\s+message|Send\s+a\s+message|What\s+would\s+you\s+like|Try\s+")',
    re.IGNORECASE,
)
_INTERRUPT_FOOTER_RE = re.compile(r"esc to interrupt|ctrl\+c to interrupt|press esc", re.I)
CLAUDE_PROJECTS_DIR = Path.home() / ".claude/projects"
CLAUDE_DAEMON_DIR = Path.home() / ".claude/daemon"
CLAUDE_SESSIONS_DIR = Path.home() / ".claude/sessions"
CODEX_SESSIONS_DIR = Path.home() / ".codex/sessions"
CLAUDE_BOOKKEEPING_TYPES = {
    "cost-state", "last-prompt", "api-request-route", "attachment",
    "atis-latch", "tools-used", "ai-title", "mode", "permission-mode",
    "queue-operation", "agent-name", "agent-setting", "custom-title",
    "file-history-snapshot", "continued-in",
}

CLAUDE_SETTINGS = Path.home() / ".claude/settings.json"
CODEX_HOOKS = Path.home() / ".codex/hooks.json"
ANTIGRAVITY_HOOKS = Path.home() / ".gemini/config/hooks.json"
GEMINI_SETTINGS = Path.home() / ".gemini/settings.json"
CURSOR_HOOKS = Path.home() / ".cursor/hooks.json"
OPENCODE_PLUGIN = Path.home() / ".config/opencode/plugins/agent-watchdog.js"

AGY_CLI_DIR = Path.home() / ".gemini/antigravity-cli"
AGY_DATA_DIRS = (
    Path.home() / ".gemini/antigravity",
    Path.home() / ".gemini/antigravity-ide",
    AGY_CLI_DIR,
)
ACPMUX_BUILDS = Path.home() / ".acpmux/builds"
AGENT_APPS = {"codex", "claude", "agy", "antigravity", "gemini", "cursor", "opencode"}
ANTIGRAVITY_KEY = "agent-watchdog"
ANTIGRAVITY_EVENTS = ("Stop", "turn-completion")
OPENCODE_MARKER = "// agent-watchdog:managed-plugin"

CORE_TOOLS = ("claude", "codex", "antigravity")
ALL_TOOLS = ("claude", "codex", "antigravity", "gemini", "cursor", "opencode")


def get_version():
    vfile = REPO_ROOT / "VERSION"
    try:
        text = vfile.read_text().strip()
        if text:
            return text
    except OSError:
        pass
    return "0.1.0"


def lang_mode():
    val = (os.environ.get("AGENT_WATCHDOG_LANG") or "en").strip().lower()
    return "zh" if val.startswith("zh") else "en"


def adapter_specs():
    return {
        "claude": {
            "id": "claude",
            "name": "Claude Code",
            "path": CLAUDE_SETTINGS,
            "detect_paths": (CLAUDE_SETTINGS, Path.home() / ".claude"),
            "event": "hooks.Stop",
            "tier": "core",
            "verification": "isolated-unit",
            "notes": "Logic migrated from live-tested cmux 2.0 workflow; public CLI verified via isolated unit tests",
        },
        "codex": {
            "id": "codex",
            "name": "Codex",
            "path": CODEX_HOOKS,
            "detect_paths": (CODEX_HOOKS, Path.home() / ".codex"),
            "event": "hooks.Stop",
            "tier": "core",
            "verification": "isolated-unit",
            "notes": "Logic migrated from live-tested cmux 2.0 workflow; public CLI verified via isolated unit tests",
        },
        "antigravity": {
            "id": "antigravity",
            "name": "Antigravity",
            "path": ANTIGRAVITY_HOOKS,
            "detect_paths": (
                ANTIGRAVITY_HOOKS,
                Path.home() / ".gemini/antigravity",
                Path.home() / ".gemini/antigravity-cli",
                Path.home() / ".gemini/antigravity-ide",
            ),
            "event": "agent-watchdog.{Stop,turn-completion}",
            "tier": "core",
            "verification": "isolated-unit",
            "notes": "Logic migrated from live-tested cmux 2.0 workflow (+ --agy-session); public CLI verified via isolated unit tests",
        },
        "gemini": {
            "id": "gemini",
            "name": "Gemini CLI",
            "path": GEMINI_SETTINGS,
            "detect_paths": (GEMINI_SETTINGS, Path.home() / ".gemini/GEMINI.md"),
            "event": "hooks.AfterAgent",
            "tier": "preset",
            "verification": "isolated-unit",
            "notes": "Schema-checked preset (hooks.AfterAgent, 5000ms timeout); live E2E pending",
        },
        "cursor": {
            "id": "cursor",
            "name": "Cursor",
            "path": CURSOR_HOOKS,
            "detect_paths": (CURSOR_HOOKS, Path.home() / ".cursor"),
            "event": "hooks.stop",
            "tier": "preset",
            "verification": "isolated-unit",
            "notes": "Schema-checked preset (version 1 hooks.stop); live E2E pending",
        },
        "opencode": {
            "id": "opencode",
            "name": "OpenCode",
            "path": OPENCODE_PLUGIN,
            "detect_paths": (OPENCODE_PLUGIN, Path.home() / ".config/opencode"),
            "event": "plugin:session.idle",
            "tier": "preset",
            "verification": "isolated-unit",
            "notes": "Managed ESM plugin preset (session.idle); live E2E pending",
        },
    }


def adapter_detected(spec):
    return any(p.exists() for p in spec["detect_paths"])


# ---------- Utilities ----------

def log(message):
    try:
        STATE.mkdir(parents=True, exist_ok=True)
        if LOG.exists() and LOG.stat().st_size > 512 * 1024:
            tail = LOG.read_text(errors="replace").splitlines()[-200:]
            LOG.write_text("\n".join(tail) + "\n")
        now = time.time()
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)) + ".%03d" % int(now % 1 * 1000)
        with LOG.open("a") as fh:
            fh.write("%s\t%s\n" % (stamp, message))
    except Exception:
        pass


def cmux_cli():
    return (os.environ.get("CMUX_TUI_CLI")
            or "/Applications/cmux.app/Contents/Resources/bin/cmux")


def cmux(*args, timeout=6):
    try:
        done = subprocess.run([cmux_cli(), *args], capture_output=True, text=True, timeout=timeout)
        return done.returncode, done.stdout, done.stderr
    except Exception as exc:
        return None, "", str(exc)


def tmux_cli():
    return (os.environ.get("AGENT_WATCHDOG_TMUX_CLI")
            or os.environ.get("TMUX_CLI")
            or shutil.which("tmux")
            or "tmux")


def tmux(*args, timeout=6):
    try:
        done = subprocess.run([tmux_cli(), *args], capture_output=True, text=True, timeout=timeout)
        return done.returncode, done.stdout, done.stderr
    except Exception as exc:
        return None, "", str(exc)


def tmux_socket_id():
    raw = (os.environ.get("TMUX") or "").strip()
    if not raw:
        return ""
    parts = raw.split(",")
    return "%s:%s" % (parts[0], parts[1]) if len(parts) >= 2 else parts[0]


def lease_backend(lease):
    b = lease.get("backend") if isinstance(lease, dict) else None
    return b if b in VALID_BACKENDS else "cmux"


def inbox_dir():
    return STATE / "inbox"


def inbox_path(sup_term):
    key = hashlib.sha256(sup_term.encode("utf-8", "replace")).hexdigest()[:16]
    return inbox_dir() / ("%s.jsonl" % key)


def append_inbox_event(sup_term, record):
    try:
        d = inbox_dir()
        d.mkdir(parents=True, exist_ok=True)
        with inbox_path(sup_term).open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        return True
    except OSError:
        return False


def read_inbox_events(sup_term):
    p = inbox_path(sup_term)
    if not p.is_file():
        return []
    out = []
    try:
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            item = jload(line)
            if isinstance(item, dict):
                out.append(item)
    except OSError:
        return []
    return out


def jload(text):
    try:
        return json.loads(text)
    except Exception:
        return None


def empty_registry():
    return {"version": 1, "leases": []}


def keep_corrupt_registry(reason):
    """Quarantine unreadable or structurally invalid leases.json (caller must hold registry lock)."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = REG.with_name("leases.json.corrupt-%s" % stamp)
    try:
        os.replace(REG, target)
    except FileNotFoundError:
        return empty_registry()
    except Exception as exc:
        log("registry %s corrupt (%s), backup failed (%s), refusing to overwrite" % (REG, reason, exc))
        raise RuntimeError("corrupt registry could not be backed up: %s" % exc) from exc
    log("registry %s corrupt (%s), preserved as %s" % (REG, reason, target.name))
    return empty_registry()


def is_num(val):
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def is_int(val):
    return isinstance(val, int) and not isinstance(val, bool)


def valid_queue_item(item):
    if not isinstance(item, dict):
        return False
    if not (isinstance(item.get("terminal"), str) and item["terminal"]):
        return False
    if not is_num(item.get("at")):
        return False
    count = item.get("count", 1)
    if not is_int(count) or count < 1:
        return False
    if "name" in item and not isinstance(item["name"], str):
        return False
    if "kind" in item and item["kind"] not in VALID_EVENT_KINDS:
        return False
    if "reason" in item and not isinstance(item["reason"], str):
        return False
    if "fingerprint" in item and not isinstance(item["fingerprint"], str):
        return False
    if "seqs" in item and (not isinstance(item["seqs"], list) or not all(is_int(s) for s in item["seqs"])):
        return False
    return True


def valid_target_state(st):
    if not isinstance(st, dict):
        return False
    if "armed" in st and not isinstance(st["armed"], bool):
        return False
    if "epoch" in st and (not is_int(st["epoch"]) or st["epoch"] < 1):
        return False
    if "idle_strikes" in st and (not is_int(st["idle_strikes"]) or st["idle_strikes"] < 0):
        return False
    for key in ("last_progress", "last_hook_at", "last_fallback_at"):
        if key in st and not is_num(st[key]):
            return False
    for key in ("baseline_digest", "last_digest", "alerted_fp", "last_fallback_digest", "last_fallback_rev",
                "last_status", "idle_marker", "screen_size", "last_hook_turn", "last_hook_rev", "last_hook_digest"):
        if key in st and not isinstance(st[key], str):
            return False
    for key in ("recent_hook_turns", "deferred_hook_turns"):
        rt = st.get(key, [])
        if not isinstance(rt, list) or len(rt) > 32 or not all(isinstance(x, str) for x in rt):
            return False
    return True


def valid_cmux_reply_record(rec):
    if not isinstance(rec, dict):
        return False
    if rec.get("state") not in ("claimed", "submitted", "ambiguous"):
        return False
    if not (isinstance(rec.get("id"), str) and rec["id"]
            and isinstance(rec.get("turn"), str) and rec["turn"]
            and isinstance(rec.get("target"), str) and rec["target"]
            and is_uuid(rec.get("session")) and rec["session"] == rec["session"].lower()
            and isinstance(rec.get("marker"), str) and rec["marker"]
            and isinstance(rec.get("last_input_ms"), str) and rec["last_input_ms"].isdigit()
            and is_num(rec.get("at"))):
        return False
    if "detail" in rec and not isinstance(rec["detail"], str):
        return False
    return True


def valid_lease(item):
    if not isinstance(item, dict):
        return False
    scope = item.get("scope")
    sup = item.get("supervisor")
    if not (isinstance(item.get("id"), str) and item["id"]
            and isinstance(scope, dict) and scope.get("kind") in VALID_SCOPE_KINDS
            and isinstance(scope.get("id"), str) and scope["id"]
            and (scope.get("kind") not in ("agy_session", "claude_session", "codex_session")
                 or (is_uuid(scope["id"]) and scope["id"] == scope["id"].lower()))
            and isinstance(sup, dict) and isinstance(sup.get("terminal"), str) and sup["terminal"]
            and isinstance(item.get("queue"), list) and all(valid_queue_item(q) for q in item["queue"])):
        return False
    if "session" in sup and (not is_uuid(sup["session"]) or sup["session"] != sup["session"].lower()):
        return False
    if "backend" in item and item["backend"] not in VALID_BACKENDS:
        return False
    if "allow_reply" in item and not isinstance(item["allow_reply"], bool):
        return False
    if "last_cmux_reply" in item and item["last_cmux_reply"] is not None:
        if not valid_cmux_reply_record(item["last_cmux_reply"]):
            return False
    if "inbox_acked_seq" in item and not is_int(item["inbox_acked_seq"]):
        return False
    if "timer_script_mtime" in item and not is_num(item["timer_script_mtime"]):
        return False
    if "last_activity" in item and not is_num(item["last_activity"]):
        return False
    if "ttl" in item and (not is_num(item["ttl"]) or item["ttl"] <= 0):
        return False
    if "probe" in item and (not is_num(item["probe"]) or item["probe"] <= 0):
        return False
    if "stall" in item and (not is_num(item["stall"]) or item["stall"] <= 0):
        return False
    if "seq" in item and not is_int(item["seq"]):
        return False
    if "last_event" in item:
        le = item["last_event"]
        if not isinstance(le, dict) or not all(isinstance(k, str) and is_num(v) for k, v in le.items()):
            return False
    if "last_delivered" in item and item["last_delivered"] is not None:
        ld = item["last_delivered"]
        if not isinstance(ld, dict) or not is_num(ld.get("at")) or not isinstance(ld.get("names"), list):
            return False
    if "closing_since" in item and not is_num(item["closing_since"]):
        return False
    if "reply_faults" in item:
        rf = item["reply_faults"]
        if not isinstance(rf, dict) or not all(isinstance(k, str) and is_num(v) and v >= 0 for k, v in rf.items()):
            return False
    if "reply_delivered_count" in item and (not is_int(item["reply_delivered_count"]) or item["reply_delivered_count"] < 0):
        return False
    if "reply_submitted_count" in item and (not is_int(item["reply_submitted_count"]) or item["reply_submitted_count"] < 0):
        return False
    if "reply_fault_backoff_until" in item and not is_num(item["reply_fault_backoff_until"]):
        return False
    if "targets" in item:
        tg = item["targets"]
        if not isinstance(tg, dict) or not all(isinstance(k, str) and valid_target_state(v) for k, v in tg.items()):
            return False
    return True


def read_registry(quarantine=False):
    """Read lease registry. Unlocked reads never mutate disk; locked reads quarantine corrupt files."""
    try:
        data = json.loads(REG.read_text())
    except FileNotFoundError:
        return empty_registry()
    except Exception as exc:
        return keep_corrupt_registry(exc) if quarantine else empty_registry()
    bad = (not isinstance(data, dict)
           or not isinstance(data.get("leases"), list)
           or not isinstance(data.get("cmux_replies", {}), dict)
           or not all(valid_cmux_reply_record(v) and k == v["session"]
                      for k, v in data.get("cmux_replies", {}).items())
           or not all(valid_lease(x) for x in data["leases"]))
    if bad:
        reason = "invalid registry schema or lease entry"
        return keep_corrupt_registry(reason) if quarantine else empty_registry()
    return data


@contextmanager
def registry(write=False):
    """Exclusive-locked access to leases.json with atomic temp-file replacement."""
    STATE.mkdir(parents=True, exist_ok=True)
    with LOCK.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = read_registry(quarantine=True)
        yield data
        if write:
            tmp = REG.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n")
            os.replace(tmp, REG)


def clean_name(text, limit=40):
    return re.sub(r"[\x00-\x1f\x7f]+", " ", str(text or "")).strip()[:limit]


def clock(ts):
    return time.strftime("%H:%M", time.localtime(ts))


def human(seconds):
    seconds = int(max(0, seconds))
    if lang_mode() == "zh":
        if seconds >= 3600:
            return "%d 小时 %d 分" % (seconds // 3600, seconds % 3600 // 60)
        if seconds >= 60:
            return "%d 分钟" % (seconds // 60)
        return "%d 秒" % seconds
    if seconds >= 3600:
        return "%dh %dm" % (seconds // 3600, seconds % 3600 // 60)
    if seconds >= 60:
        return "%dm" % (seconds // 60)
    return "%ds" % seconds


def agy_session_title(sid):
    """Read local Antigravity annotations/<sid>.pbtxt for a human title, falling back to short id."""
    for base in AGY_DATA_DIRS:
        path = base / "annotations" / ("%s.pbtxt" % sid)
        if not path.is_file():
            continue
        try:
            text = path.read_text(errors="replace")[:4096]
        except OSError:
            continue
        m = re.search(r'\btitle:\s*"((?:\\.|[^"\\])*)"', text)
        if m:
            raw = m.group(1).replace('\\"', '"').replace("\\\\", "\\")
            name = clean_name(raw)
            if name:
                return name
    return "agy-%s" % sid[:8]


def agy_session_state(sid):
    """Structured read-only status of an external Antigravity session from transcript_full.jsonl."""
    for base in AGY_DATA_DIRS:
        folder = base / "brain" / sid / ".system_generated/logs"
        for filename in ("transcript_full.jsonl", "transcript.jsonl"):
            path = folder / filename
            try:
                st = path.stat()
                with path.open("rb") as fh:
                    for size in (65536, 262144, 1048576):
                        start = max(0, st.st_size - size)
                        fh.seek(start)
                        tail = fh.read(size).rstrip()
                        if not start or b"\n" in tail:
                            break
                    else:
                        continue
                last = json.loads(tail.rsplit(b"\n", 1)[-1])
            except (OSError, ValueError):
                continue
            if isinstance(last, dict):
                break
        else:
            continue
        step = last.get("step_index")
        step_str = "step %s" % step if step is not None else "last step"
        t = str(last.get("type") or "")
        status = str(last.get("status") or "")
        when = clock(st.st_mtime)
        digest = hashlib.sha256(("%d:%s:%s:%s" % (st.st_size, step, t, status)).encode()).hexdigest()[:16]
        if t == "ERROR_MESSAGE" or last.get("error") or status.upper() in ("ERROR", "FAILED", "CANCELED", "CANCELLED"):
            err_msg = clean_name(str(last.get("error") or last.get("message") or status or t or "error"), 70)
            return {
                "status": "error", "reason": "transcript error (%s: %s)" % (step_str, err_msg),
                "reason_key": "agy_error", "digest": digest, "when": when, "step_str": step_str,
                "mtime": st.st_mtime, "long_grace": False,
            }
        if t == "PLANNER_RESPONSE" and status == "DONE" and not last.get("tool_calls"):
            return {
                "status": "idle", "reason": "completed in transcript (%s)" % step_str,
                "reason_key": "agy_done", "digest": digest, "when": when, "step_str": step_str,
                "mtime": st.st_mtime, "long_grace": False,
            }
        return {
            "status": "working", "reason": "%s type=%s" % (step_str, t or "unknown"),
            "reason_key": "working", "digest": digest, "when": when, "step_str": step_str,
            "background_active": agy_waiting(last),
            "mtime": st.st_mtime, "long_grace": False,
        }
    return None


def agy_session_turn_hint(sid):
    """Inspect tail of local Antigravity transcript_full.jsonl to surface already-finished turns."""
    info = agy_session_state(sid)
    if not info:
        return None
    if info["status"] == "idle":
        return "hint: latest turn already finished at %s (%s); inspect immediately instead of waiting" % (
            info["when"], info["step_str"])
    if info["status"] == "error":
        return "hint: latest record contains an error (%s, updated %s); inspect status now" % (
            info["step_str"], info["when"])
    return "hint: session still active (%s, updated %s); hook + timer probe will wake on completion/stall" % (
        info["reason"], info["when"])


def _claude_session_file(sid):
    if not CLAUDE_PROJECTS_DIR.is_dir():
        return None
    target = "%s.jsonl" % sid
    try:
        for proj in CLAUDE_PROJECTS_DIR.iterdir():
            if not proj.is_dir():
                continue
            cand = proj / target
            if cand.is_file():
                return cand
    except OSError:
        pass
    return None


def claude_session_title(sid):
    path = _claude_session_file(sid)
    if path is not None:
        try:
            st = path.stat()
            with path.open("rb") as fh:
                fh.seek(max(0, st.st_size - 65536))
                tail = fh.read().decode("utf-8", "replace")
            for ln in reversed(tail.splitlines()):
                if '"ai-title"' not in ln:
                    continue
                d = json.loads(ln)
                if isinstance(d, dict) and d.get("type") == "ai-title":
                    title = clean_name(d.get("aiTitle") or d.get("title") or "")
                    if title:
                        return title
        except Exception:
            pass
    return "claude-%s" % sid[:8]


def claude_session_state(sid):
    """Structured read-only status of an external Claude Code session (e.g. Antigravity IDE / VS Code)."""
    path = _claude_session_file(sid)
    if path is None:
        return None
    try:
        st = path.stat()
        with path.open("rb") as fh:
            fh.seek(max(0, st.st_size - 524288))
            tail = fh.read().decode("utf-8", "replace")
        lines = [ln for ln in tail.splitlines() if ln.strip()]
        if not lines:
            return None
    except Exception:
        return None
    when = clock(st.st_mtime)
    meaningful = None
    terminal_summary = None
    tail_slice = lines[-80:]
    for line in reversed(tail_slice):
        try:
            d = json.loads(line)
        except Exception:
            continue
        if not isinstance(d, dict):
            continue
        t = str(d.get("type") or "")
        sub = str(d.get("subtype") or "")
        if t in CLAUDE_BOOKKEEPING_TYPES or (t == "system" and sub in (
                "away_summary", "informational", "local_command", "compact_boundary")):
            continue
        if t == "user" and not d.get("interruptedByCancel"):
            content = d["message"].get("content") if isinstance(d.get("message"), dict) else None
            if isinstance(content, list) and len(content) == 1 and isinstance(content[0], dict):
                content = content[0].get("text")
            if content in ("[Request interrupted by user]", "[Request interrupted by user for tool use]"):
                d["interruptedByCancel"] = True
            elif d.get("isCompactSummary") or d.get("isVisibleInTranscriptOnly") or (
                    isinstance(content, str) and content.startswith((
                        "<local-command-caveat>", "<local-command-stdout>", "<local-command-stderr>", "<command-name>"))):
                continue
        if t == "system" and sub in ("turn_duration", "stop_hook_summary"):
            terminal_summary = d
            continue
        if terminal_summary and not (t == "assistant" and isinstance(d.get("message"), dict)
                                     and d["message"].get("stop_reason") in ("end_turn", "stop_sequence", "max_tokens")):
            break
        meaningful = d
        break
    meaningful = meaningful or terminal_summary
    if meaningful is None:
        return None
    t = str(meaningful.get("type") or "")
    sub = str(meaningful.get("subtype") or "")
    msg = meaningful.get("message") if isinstance(meaningful.get("message"), dict) else {}
    sr = str(msg.get("stop_reason") or "")
    # Digest is derived strictly from the meaningful record (never raw file size) so trailing
    # bookkeeping lines like cost-state / away_summary cannot fake progress or re-trigger alerts.
    ident = (meaningful.get("uuid") or meaningful.get("timestamp") or meaningful.get("requestId")
             or json.dumps(meaningful, sort_keys=True))
    digest = hashlib.sha256(("%s:%s:%s:%s:%s" % (
        t, sub, sr, ident, str(meaningful.get("error") or ""))).encode()).hexdigest()[:16]
    if meaningful.get("interruptedByCancel") or meaningful.get("isAbortedMidStream"):
        return {
            "status": "error", "reason": "Claude session interrupted",
            "reason_key": "claude_canceled", "digest": digest, "when": when,
            "mtime": st.st_mtime, "long_grace": False,
        }
    if meaningful.get("isApiErrorMessage") or meaningful.get("error") or (t == "system" and "err" in sub.lower()):
        err_msg = clean_name(str(meaningful.get("error") or sub or "API/network error"), 70)
        return {
            "status": "error", "reason": "Claude session error (%s)" % err_msg,
            "reason_key": "claude_error", "digest": digest, "when": when,
            "mtime": st.st_mtime, "long_grace": False,
        }
    if (t == "system" and sub in ("turn_duration", "stop_hook_summary")) or (
        t == "assistant" and sr in ("end_turn", "stop_sequence", "max_tokens")
    ):
        return {
            "status": "idle", "reason": "completed in Claude transcript (%s)" % (sub or sr),
            "reason_key": "claude_done", "digest": digest, "when": when,
            "mtime": st.st_mtime, "long_grace": False,
        }
    return {
        "status": "working", "reason": "%s/%s" % (t or "unknown", sr or sub or "active"),
        "reason_key": "working", "digest": digest, "when": when,
        "mtime": st.st_mtime, "long_grace": False,
    }


def claude_session_turn_hint(sid):
    info = claude_session_state(sid)
    if not info:
        return None
    if info["status"] == "idle":
        return "hint: Claude session latest turn already finished at %s; inspect immediately instead of waiting" % info["when"]
    if info["status"] == "error":
        return "hint: Claude session latest record contains an error (%s, updated %s); inspect now" % (
            info["reason"], info["when"])
    return "hint: Claude session still active (%s, updated %s); hook + timer probe will wake on completion/stall" % (
        info["reason"], info["when"])


def _codex_session_file(sid):
    if not is_uuid(sid) or not CODEX_SESSIONS_DIR.is_dir():
        return None
    try:
        files = list(CODEX_SESSIONS_DIR.glob("*/*/*/rollout-*-%s.jsonl" % sid))
    except OSError:
        return None
    return files[0] if len(files) == 1 and files[0].is_file() else None


def codex_session_title(sid):
    return "codex-%s" % sid[:8]


def codex_session_state(sid):
    """Structured read-only status of an external Codex session from its rollout JSONL."""
    path = _codex_session_file(sid)
    if path is None:
        return None
    try:
        st = path.stat()
        with path.open("rb") as fh:
            fh.seek(max(0, st.st_size - 524288))
            tail = fh.read().splitlines()
    except OSError:
        return None
    for line in reversed(tail):
        item = jload(line.decode("utf-8", "replace"))
        if not isinstance(item, dict) or item.get("type") != "event_msg":
            continue
        event = item.get("payload") or {}
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        if kind in ("token_count", "agent_message_delta", "hook_started", "hook_completed"):
            continue
        digest = hashlib.sha256(line).hexdigest()[:16]
        when = clock(st.st_mtime)
        if kind == "task_complete":
            return {
                "status": "idle", "reason": "completed in Codex transcript (%s)" % clean_name(kind),
                "reason_key": "codex_done", "digest": digest, "when": when,
                "mtime": st.st_mtime, "long_grace": False,
            }
        if kind in ("turn_aborted", "error"):
            return {
                "status": "error", "reason": "Codex session %s" % clean_name(kind),
                "reason_key": "codex_error", "digest": digest, "when": when,
                "mtime": st.st_mtime, "long_grace": False,
            }
        return {
            "status": "working", "reason": "Codex %s" % clean_name(kind or "active"),
            "reason_key": "working", "digest": digest, "when": when,
            "mtime": st.st_mtime, "long_grace": False,
        }
    return None


def codex_session_turn_hint(sid):
    info = codex_session_state(sid)
    if not info:
        return None
    if info["status"] == "idle":
        return "hint: Codex session latest turn already finished at %s; inspect immediately instead of waiting" % info["when"]
    if info["status"] == "error":
        return "hint: Codex session latest record contains an error (%s, updated %s); inspect now" % (
            info["reason"], info["when"])
    return "hint: Codex session still active (%s, updated %s); hook + timer probe will wake on completion/stall" % (
        info["reason"], info["when"])


def acpmux_session_meta(session_id):
    """Read local acpmux session.json for backend agentSessionId mapping (e.g. Codex conversation pool)."""
    if not isinstance(session_id, str) or not session_id:
        return None
    dirs = []
    env_home = os.environ.get("ACPMUX_HOME")
    if env_home:
        dirs.append(Path(env_home))
    if ACPMUX_BUILDS.is_dir():
        try:
            dirs.extend(sorted(ACPMUX_BUILDS.iterdir()))
        except OSError:
            pass
    seen = set()
    for base in dirs:
        key = str(base)
        if key in seen:
            continue
        seen.add(key)
        path = base / "sessions" / session_id / "session.json"
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text())
        except Exception:
            continue
        if isinstance(data, dict):
            return {
                "agent_session_id": data.get("agentSessionId") if isinstance(data.get("agentSessionId"), str) else "",
                "name": data.get("name") if isinstance(data.get("name"), str) else "",
                "harness": data.get("harness") if isinstance(data.get("harness"), str) else "",
            }
    return None


# ---------- cmux Topology ----------

class Topology:
    def __init__(self, snap, backend="cmux", server_id=""):
        self.backend = backend
        self.server_id = server_id
        self.agents = snap.get("agents", [])
        self.terms = {t["id"]: t for t in snap.get("terminals", []) if "id" in t}
        self.tabs = {t["id"]: t for t in snap.get("tabs", []) if "id" in t}
        self.panes = {p["id"]: p for p in snap.get("panes", []) if "id" in p}
        self.screens = {s["id"]: s for s in snap.get("screens", []) if "id" in s}
        self.workspaces = {w["id"]: w for w in snap.get("workspaces", []) if "id" in w}
        self.tab_terms = {}
        for tid, term in self.terms.items():
            tab_id = term.get("tab_id")
            if tab_id:
                self.tab_terms.setdefault(tab_id, []).append(tid)

    def info(self, term_id):
        term = self.terms.get(term_id)
        if not term:
            return None
        tab = self.tabs.get(term.get("tab_id"), {})
        pane = self.panes.get(tab.get("pane_id"), {})
        screen = self.screens.get(pane.get("screen_id"), {})
        ws = self.workspaces.get(screen.get("workspace_id"), {})
        tab_name = term.get("title") or tab.get("name") or "" if self.backend == "tmux" else (tab.get("name") or "")
        return {
            "id": term_id,
            "lifecycle": term.get("lifecycle"),
            "tab_id": tab.get("id"),
            "tab_name": tab_name,
            "ws_id": ws.get("id"),
            "ws_name": ws.get("name") or "",
        }

    def is_agent(self, term_id):
        extra = self.terms.get(term_id, {}).get("extra", {})
        return bool(extra.get("agent") or extra.get("agent_start"))

    def conversation_binding(self, tab_id):
        tab = self.tabs.get(tab_id)
        if not tab or tab.get("content_kind") != "conversation":
            return None
        extra = tab.get("extra") if isinstance(tab.get("extra"), dict) else {}
        agent = extra.get("agent") if isinstance(extra.get("agent"), dict) else {}
        conv = extra.get("conversation") if isinstance(extra.get("conversation"), dict) else {}
        conv_sess = conv.get("agent_session") if isinstance(conv.get("agent_session"), dict) else {}
        if agent.get("bound") is False:
            return None
        session = agent.get("session") or conv_sess.get("session")
        if not isinstance(session, str) or not session:
            return None
        harness = agent.get("harness") or conv_sess.get("harness") or ""
        return {"session": session, "harness": harness if isinstance(harness, str) else ""}

    def conversation_info(self, tab_id, fallback_name=""):
        binding = self.conversation_binding(tab_id)
        if not binding:
            return None
        tab = self.tabs[tab_id]
        pane = self.panes.get(tab.get("pane_id"), {})
        screen = self.screens.get(pane.get("screen_id"), {})
        ws = self.workspaces.get(screen.get("workspace_id"), {})
        name = (tab.get("name") or fallback_name
                or ("%s-%s" % (binding["harness"], binding["session"][:8]) if binding["harness"]
                    else binding["session"][:12]))
        return {
            "id": "conv:%s" % binding["session"],
            "kind": "conversation",
            "session_id": binding["session"],
            "harness": binding["harness"],
            "tab_id": tab_id,
            "tab_name": name,
            "ws_id": ws.get("id"),
            "ws_name": ws.get("name") or "",
        }

    def resolve_conversation(self, session_id, fallback_name=""):
        if not isinstance(session_id, str) or not session_id:
            return None, "missing conversation session id"
        hits = []
        for tab_id in self.tabs:
            binding = self.conversation_binding(tab_id)
            if binding and binding["session"] == session_id:
                hits.append(tab_id)
        if len(hits) > 1:
            return None, "ambiguous strong evidence, skipped"
        if len(hits) == 1:
            name = fallback_name
            if not name and not self.tabs[hits[0]].get("name"):
                meta = acpmux_session_meta(session_id)
                if meta and meta["name"]:
                    name = meta["name"]
            return self.conversation_info(hits[0], fallback_name=name), "conversation session id"
        backend_hits = []
        for tab_id in self.tabs:
            binding = self.conversation_binding(tab_id)
            if not binding:
                continue
            meta = acpmux_session_meta(binding["session"])
            if meta and meta["agent_session_id"] == session_id:
                backend_hits.append((tab_id, meta))
        if len(backend_hits) > 1:
            return None, "ambiguous strong evidence, skipped"
        if len(backend_hits) == 1:
            tab_id, meta = backend_hits[0]
            return self.conversation_info(tab_id, fallback_name=fallback_name or meta["name"]), "backend session id"
        return None, "no matching conversation tab"

    def terminal_identity(self, term_id):
        """Extract registered primary harness types and session UUIDs for a cmux terminal.

        When a terminal is reused (e.g. AGY → Claude Code), agents[]/extra.agent may still
        carry the previous process's registration. program_status[].app is the fact source
        for the *current* process: when it yields a single supported harness it overrides the
        stale harness set. Session UUIDs still merge all sources (the stale sid only affects
        the uniqueness check, resolved by callers against program_status and the screen).
        """
        harnesses = set()
        session_ids = set()
        prog_harnesses = set()
        extra = self.terms.get(term_id, {}).get("extra")
        if isinstance(extra, dict):
            h = normalize_harness(extra.get("agent") or "")
            if h:
                harnesses.add(h)
            sid = extra.get("agent_session_id")
            if isinstance(sid, str) and is_uuid(sid.strip()):
                session_ids.add(sid.strip().lower())
            for item in extra.get("program_status") or ():
                if isinstance(item, dict):
                    ph = normalize_harness(item.get("app") or "")
                    if ph:
                        prog_harnesses.add(ph)
        for a in self.agents:
            if a.get("terminal_id") != term_id:
                continue
            aex = a.get("extra") if isinstance(a.get("extra"), dict) else {}
            ah = normalize_harness(aex.get("agent") or "")
            if ah:
                harnesses.add(ah)
            asid = aex.get("agent_session_id")
            if isinstance(asid, str) and is_uuid(asid.strip()):
                session_ids.add(asid.strip().lower())
        # program_status is the current-process fact: a single supported harness overrides
        # stale registrations so a reused terminal is not misjudged as "identity unclear".
        if len(prog_harnesses) == 1:
            return prog_harnesses, session_ids
        return harnesses, session_ids

    def is_codex(self, term_id):
        extra = self.terms.get(term_id, {}).get("extra", {})
        if extra.get("agent") == "codex":
            return True
        if any(s.get("app") == "codex" for s in extra.get("program_status", [])):
            return True
        return any(a.get("terminal_id") == term_id and a.get("extra", {}).get("agent") == "codex"
                   for a in self.agents)

    def resolve_codex(self, session_id, cwd, now):
        """Resolve Codex app-server hook (no terminal env var) back to a cmux terminal using 3 tiers.

        1. Exact agent_session_id recorded by cmux;
        2. Full session_id visible on terminal screen (ignoring whitespace/hyphens);
        3. Matching cwd plus terminal output within the last 15s (weak evidence, skipping terminals
           whose known agent_session_id belongs to another session).
        Strong-evidence conflicts stop immediately rather than falling back to tier 3.
        """
        hits = {a.get("terminal_id") for a in self.agents
                if a.get("terminal_id") and a.get("extra", {}).get("agent_session_id") == session_id}
        if len(hits) > 1:
            return None, "ambiguous strong evidence, skipped"
        if len(hits) == 1:
            return hits.pop(), "session id"
        needle = session_id.replace("-", "")
        codex_terms = [t["id"] for t in self.terms.values() if self.is_codex(t["id"])]
        shown = []
        for term_id in codex_terms:
            rc, out, _ = cmux("--json", "terminal", term_id, "screen", "read", "--lines", "8")
            screen = jload(out) if rc == 0 else None
            if needle and isinstance(screen, dict) and needle in re.sub(r"[\s-]+", "", screen.get("text", "")):
                shown.append(term_id)
        if len(shown) > 1:
            return None, "ambiguous strong evidence, skipped"
        if len(shown) == 1:
            return shown[0], "screen session id"
        fresh = []
        sid_low = session_id.strip().lower() if isinstance(session_id, str) else ""
        for term_id in codex_terms:
            _, term_sids = self.terminal_identity(term_id)
            if term_sids and sid_low not in term_sids:
                continue
            term = self.terms[term_id]
            at = term.get("extra", {}).get("last_output", {}).get("at_ms")
            if term.get("cwd") == cwd and at and now - int(at) / 1000.0 <= 15:
                fresh.append(term_id)
        if len(fresh) == 1:
            return fresh[0], "cwd + recent output (weak)"
        both = set(shown) | set(fresh)
        return None, ("evidence matched %d terminals" % len(both)) if both else "no matching terminal"

    def resolve(self, kind, selector):
        if kind == "pane":
            hits = [x for x in self.terms.values()
                    if x["id"] == selector or x.get("title") == selector]
            if not hits and len(selector) >= 2:
                hits = [x for x in self.terms.values() if x["id"].startswith(selector)]
            if len(hits) != 1:
                return None, hits
            t = hits[0]
            return {"id": t["id"], "name": t.get("title") or self.tabs.get(t.get("tab_id"), {}).get("name") or t["id"]}, hits
        items = self.tabs if kind == "tab" else self.workspaces
        hits = [x for x in items.values() if x["id"] == selector or x.get("name") == selector]
        if not hits and len(selector) >= 4:
            hits = [x for x in items.values() if x["id"].startswith(selector)]
        if len(hits) != 1:
            return None, hits
        return hits[0], hits


def snapshot():
    rc, out, _ = cmux("--json", "session", "current", "snapshot", timeout=8)
    snap = jload(out) if rc == 0 else None
    return Topology(snap, backend="cmux") if isinstance(snap, dict) else None


TMUX_LIST_FMT = (
    "#{session_id}\t#{session_name}\t#{window_id}\t#{window_name}\t#{pane_id}\t"
    "#{pane_title}\t#{pane_dead}\t#{pane_current_command}\t#{pane_current_path}\t"
    "#{pane_width}\t#{pane_height}\t#{pane_in_mode}\t#{synchronize-panes}"
)
TMUX_META_FMT = (
    "#{cursor_x}\t#{cursor_y}\t#{cursor_flag}\t#{pane_width}\t#{pane_height}\t"
    "#{pane_in_mode}\t#{synchronize-panes}\t#{pane_dead}\t#{pane_current_command}"
)


def _infer_tmux_agent(cmd, title):
    blob = ("%s %s" % (cmd or "", title or "")).lower()
    for app in ("claude", "codex", "antigravity", "agy", "gemini", "cursor", "opencode"):
        if app in blob:
            return app
    return ""


def tmux_snapshot():
    rc, out, _ = tmux("list-panes", "-a", "-F", TMUX_LIST_FMT, timeout=6)
    if rc != 0 or not out.strip():
        return None
    workspaces = {}
    screens = {}
    panes = {}
    tabs = {}
    terminals = []
    for raw_line in out.splitlines():
        parts = raw_line.split("\t")
        if len(parts) < 13:
            continue
        (sess_id, sess_name, win_id, win_name, pane_id, pane_title, pane_dead,
         cmd, cwd, width, height, in_mode, sync_panes) = parts[:13]
        if not pane_id:
            continue
        workspaces[sess_id] = {"id": sess_id, "name": sess_name or sess_id}
        scr_id = "tscr_%s" % sess_id
        screens[scr_id] = {"id": scr_id, "workspace_id": sess_id}
        wp_id = "twp_%s" % win_id
        panes[wp_id] = {"id": wp_id, "screen_id": scr_id}
        if win_id not in tabs:
            tabs[win_id] = {"id": win_id, "pane_id": wp_id, "name": win_name or win_id, "content_id": pane_id}
        agent = _infer_tmux_agent(cmd, pane_title)
        terminals.append({
            "id": pane_id,
            "tab_id": win_id,
            "lifecycle": "exited" if pane_dead == "1" else "running",
            "cwd": cwd,
            "title": pane_title or win_name or pane_id,
            "cmd": cmd,
            "cols": int(width) if width.isdigit() else 0,
            "rows": int(height) if height.isdigit() else 0,
            "in_mode": in_mode == "1",
            "sync_panes": sync_panes == "1",
            "extra": {"agent": agent} if agent else {},
        })
    if not terminals:
        return None
    snap = {
        "agents": [],
        "workspaces": list(workspaces.values()),
        "screens": list(screens.values()),
        "panes": list(panes.values()),
        "tabs": list(tabs.values()),
        "terminals": terminals,
    }
    return Topology(snap, backend="tmux", server_id=tmux_socket_id())


def tmux_read_screen(pane_id):
    rc_m, out_m, _ = tmux("display-message", "-p", "-t", pane_id, TMUX_META_FMT, timeout=5)
    if rc_m != 0:
        return None
    parts = out_m.rstrip("\r\n").split("\t")
    if len(parts) < 9:
        return None
    cx, cy, cflag, width, height, in_mode, sync_panes, dead, cmd = parts[:9]
    rc_c, out_c, _ = tmux("capture-pane", "-p", "-t", pane_id, timeout=5)
    if rc_c != 0:
        return None
    return {
        "text": out_c,
        "cursor_col": int(cx) if cx.isdigit() else None,
        "cursor_row": int(cy) if cy.isdigit() else None,
        "cursor_visible": cflag != "0",
        "cols": int(width) if width.isdigit() else 0,
        "rows": int(height) if height.isdigit() else 0,
        "in_mode": in_mode == "1",
        "sync_panes": sync_panes == "1",
        "dead": dead == "1",
        "cmd": cmd,
    }


def snapshot_for_backend(backend, existing=None):
    if backend == "inbox":
        return None
    if existing is not None and getattr(existing, "backend", "cmux") == backend:
        return existing
    if backend == "tmux":
        return tmux_snapshot()
    return snapshot()


# ---------- Lease Logic ----------

def scope_label(lease):
    scope = lease["scope"]
    labels = {
        "tab": "tab", "workspace": "workspace", "pane": "pane",
        "agy_session": "agy-session", "claude_session": "claude-session", "codex_session": "codex-session",
    }
    return "%s '%s'" % (labels.get(scope["kind"], scope["kind"]), scope.get("name") or scope["id"][:12])


def supervisor_key(selector, backend="cmux"):
    if backend == "inbox":
        if selector:
            return selector if selector.startswith("inbox:") else "inbox:" + selector
        return "inbox:default"
    if backend == "tmux":
        pane = selector or (os.environ.get("TMUX_PANE") or "").strip()
        if not pane:
            sys.exit("cannot identify current tmux supervisor pane; run inside tmux or pass --supervisor %<id>")
        return pane
    term = selector or os.environ.get("CMUX_TUI_TERMINAL_ID")
    if term:
        return term
    sid = current_session()
    if not sid:
        sys.exit("cannot identify current cmux supervisor; pass --supervisor term_... or conv:<session-id>")
    return "conv:" + sid


def supervisor_bound(topo, sup, backend="cmux"):
    key = sup["terminal"]
    if backend == "inbox" or key.startswith("inbox:"):
        return True
    if topo is None:
        return False
    if backend == "tmux" or getattr(topo, "backend", "cmux") == "tmux":
        if key not in topo.terms:
            return False
        saved_srv = sup.get("tmux_server") or ""
        if saved_srv and topo.server_id and saved_srv != topo.server_id:
            return False
        return topo.terms[key].get("lifecycle") == "running"
    if not key.startswith("conv:"):
        tab = topo.tabs.get(sup.get("tab"))
        if not tab or (tab.get("content_id") and tab["content_id"] != key):
            return False
        if sup.get("session"):
            sessions = topo.terminal_identity(key)[1]
            if sessions and sessions != {sup["session"]}:
                return False
        return True
    binding = topo.conversation_binding(sup.get("tab"))
    return bool(binding and "conv:" + binding["session"] == key)


def supervisor_terminals(reg):
    return {x["supervisor"]["terminal"] for x in reg["leases"]}


def supervisor_tabs(reg):
    return {x["supervisor"].get("tab") for x in reg["leases"]
            if x["supervisor"].get("tab") and lease_backend(x) == "cmux"}


def in_scope(lease, info):
    scope = lease["scope"]
    if scope["kind"] == "pane":
        return info.get("id") == scope["id"]
    if scope["kind"] == "tab":
        return info.get("tab_id") == scope["id"]
    if scope["kind"] == "workspace":
        return info.get("ws_id") == scope["id"]
    if scope["kind"] in ("agy_session", "claude_session", "codex_session"):
        return info.get("kind") == scope["kind"] and info.get("session_id") == scope["id"]
    return False


def scope_closed(reg, lease, topo):
    """Return True if all non-supervisor targets in scope have closed."""
    backend = lease_backend(lease)
    scope = lease["scope"]
    if backend == "inbox" or scope["kind"] in ("agy_session", "claude_session", "codex_session"):
        return False
    if topo is None:
        return False
    sups = supervisor_terminals(reg)
    sup_tabs = supervisor_tabs(reg)
    if scope["kind"] == "pane":
        t = topo.terms.get(scope["id"])
        return not t or t.get("lifecycle") != "running"
    if scope["kind"] == "tab":
        tab = topo.tabs.get(scope["id"])
        if not tab:
            return True
        if getattr(topo, "backend", "cmux") == "tmux":
            panes = [tid for tid in topo.tab_terms.get(scope["id"], [])
                     if tid not in sups and topo.terms.get(tid, {}).get("lifecycle") == "running"]
            return not panes
        if tab.get("content_id") in topo.terms:
            return False
        return topo.conversation_binding(scope["id"]) is None
    if scope["id"] not in topo.workspaces:
        return True
    for term_id in topo.terms:
        info = topo.info(term_id)
        if not info or info["ws_id"] != scope["id"] or term_id in sups:
            continue
        if getattr(topo, "backend", "cmux") == "tmux":
            if info.get("lifecycle") == "running":
                return False
        elif topo.is_agent(term_id):
            return False
    for tab_id in topo.tabs:
        if tab_id in sup_tabs:
            continue
        info = topo.conversation_info(tab_id)
        if info and info["id"] not in sups and info["ws_id"] == scope["id"]:
            return False
    return True


def deregister(reg, lease, reason, topo=None):
    """Remove lease from registry, log the reason, and return the lease ID."""
    if lease in reg["leases"]:
        reg["leases"].remove(lease)
    pending = lease.get("queue") or []
    detail = reason
    if pending:
        names = ", ".join(clean_name(x.get("name") or x.get("terminal", "")[:12], 24) for x in pending)
        detail = "%s (undelivered pending: %s)" % (reason, names)
    log("deregistered lease %s (%s): %s" % (lease["id"], scope_label(lease), detail))
    return lease["id"]


_WAIT_RE = re.compile(r"^wait-([a-z0-9]{12})\.(fifo|lock)$")


def cleanup_orphan_wait_files(reg):
    """Prune inactive wait-<12-alnum>.{fifo,lock} pairs safely in one scan."""
    active = {x["id"] for x in reg.get("leases", [])}
    pairs, removed = {}, 0
    try:
        with os.scandir(STATE) as it:
            for e in it:
                m = _WAIT_RE.fullmatch(e.name)
                if m and m.group(1) not in active:
                    pairs.setdefault(m.group(1), set()).add(m.group(2))
    except OSError:
        return 0
    for wid, kinds in pairs.items():
        fifo_p, lock_p = STATE / f"wait-{wid}.fifo", STATE / f"wait-{wid}.lock"
        try:
            fst = os.lstat(fifo_p) if "fifo" in kinds else None
            if fst is not None and not stat.S_ISFIFO(fst.st_mode):
                continue  # Skip pair on symlink or non-FIFO impostor.
            lst = None
            try:
                lst = os.lstat(lock_p)
            except FileNotFoundError:
                pass
            if lst is not None:
                if not stat.S_ISREG(lst.st_mode) or lst.st_size != 0:
                    continue  # Skip pair on symlink, non-regular, or non-empty lock.
                fd = os.open(lock_p, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    cst, nst = os.fstat(fd), os.lstat(lock_p)
                    if (not stat.S_ISREG(cst.st_mode) or cst.st_size or not os.path.samestat(cst, lst)
                            or not os.path.samestat(nst, cst)):
                        continue
                    if fst is not None:
                        cfst = os.lstat(fifo_p)
                        if not stat.S_ISFIFO(cfst.st_mode) or not os.path.samestat(cfst, fst):
                            continue
                        try:
                            os.unlink(fifo_p)
                            removed += 1
                        except FileNotFoundError:
                            pass
                    os.unlink(lock_p)
                    removed += 1
                finally:
                    os.close(fd)
            elif fst is not None:
                cfst = os.lstat(fifo_p)
                if stat.S_ISFIFO(cfst.st_mode) and os.path.samestat(cfst, fst):
                    try:
                        os.lstat(lock_p)
                    except FileNotFoundError:
                        os.unlink(fifo_p)
                        removed += 1
        except OSError:
            continue
    return removed


def tick(reg, topo, now):
    """Check TTL expiry, scope closure, and supervisor liveness.

    If scope closed while undelivered alerts remain in queue (e.g. supervisor busy), defer
    deregistration up to 600s while supervisor is still alive so the final alert is not lost.
    """
    notices = []
    topo_cache = {}
    if topo is not None:
        topo_cache[getattr(topo, "backend", "cmux")] = topo
    for lease in list(reg["leases"]):
        backend = lease_backend(lease)
        ltopo = topo_cache.get(backend)
        idle = now - lease.get("last_activity", now)
        if idle >= lease.get("ttl", DEFAULT_TTL):
            notices.append(deregister(reg, lease, "inactive for %s (expired)" % human(idle), ltopo))
        elif backend != "inbox" and ltopo is not None and not supervisor_bound(ltopo, lease["supervisor"], backend):
            notices.append(deregister(reg, lease, "supervisor tab closed or rebound", ltopo))
        elif backend != "inbox" and ltopo is not None and scope_closed(reg, lease, ltopo):
            if lease.get("queue"):
                since = lease.setdefault("closing_since", now)
                if now - since < 600:
                    continue
            notices.append(deregister(reg, lease, "all targets in scope closed", ltopo))
        else:
            lease.pop("closing_since", None)
    cleanup_orphan_wait_files(reg)
    return notices


def enqueue(reg, lease, info, now, kind="turn_end", reason="", fingerprint="", renew_ttl=True):
    """Queue a wake event with dedupe, event classification, and monotonic sequence IDs."""
    if kind not in VALID_EVENT_KINDS:
        kind = "turn_end"
    dedupe_key = "%s:%s" % (info["id"], kind) if kind != "turn_end" else info["id"]
    if kind == "turn_end" and now - lease.setdefault("last_event", {}).get(dedupe_key, 0) < DEDUPE_SECONDS:
        return False
    lease.setdefault("last_event", {})[dedupe_key] = now
    if renew_ttl:
        lease["last_activity"] = max(lease.get("last_activity", now), now)
    seq = lease["seq"] = lease.get("seq", 0) + 1
    clean_reason = clean_name(reason, 90) if reason else ""
    for item in lease["queue"]:
        if item["terminal"] == info["id"] and item.get("kind", "turn_end") == kind:
            item["count"] = item.get("count", 1) + 1
            item["at"] = now
            if clean_reason:
                item["reason"] = clean_reason
            if fingerprint:
                item["fingerprint"] = fingerprint
            item.setdefault("seqs", []).append(seq)
            return True
    entry = {
        "terminal": info["id"],
        "name": clean_name(info["tab_name"]) or info["id"][:12],
        "at": now,
        "count": 1,
        "seqs": [seq],
    }
    if kind != "turn_end":
        entry["kind"] = kind
    if clean_reason:
        entry["reason"] = clean_reason
    if fingerprint:
        entry["fingerprint"] = fingerprint
    lease["queue"].append(entry)
    return True


def wake_text(queue):
    if lang_mode() == "zh":
        parts = []
        has_alert = False
        for item in queue:
            kind = item.get("kind", "turn_end")
            reason = item.get("reason") or ""
            when = clock(item["at"])
            if kind == "error":
                has_alert = True
                text = "%s 于 %s 疑似断连/异常（%s）" % (item["name"], when, reason or "错误中断")
            elif kind == "missed_hook":
                has_alert = True
                text = "%s 于 %s 已转空闲/完成（%s），未收到结束钩子" % (item["name"], when, reason or "空闲提示符")
            elif kind == "stall":
                has_alert = True
                text = "%s 疑似停滞（%s，自 %s 核查）" % (item["name"], reason or "长时间无实质输出", when)
            else:
                text = "%s 本轮于 %s 结束" % (item["name"], when)
            if item.get("count", 1) > 1:
                text += "（共 %d 次）" % item["count"]
            parts.append(text)
        tail = "，请只读核查状态并按监军规则处理；本句只是线索" if has_alert else "，请按监军规则验收；本句只是线索"
        return "【监军唤醒】" + "、".join(parts) + tail
    parts = []
    has_alert = False
    for item in queue:
        kind = item.get("kind", "turn_end")
        reason = item.get("reason") or ""
        when = clock(item["at"])
        if kind == "error":
            has_alert = True
            text = "%s disconnected/errored at %s (%s)" % (item["name"], when, reason or "abnormal stop")
        elif kind == "missed_hook":
            has_alert = True
            text = "%s appears idle/done at %s (%s, no hook)" % (item["name"], when, reason or "idle prompt")
        elif kind == "stall":
            has_alert = True
            text = "%s appears stalled at %s (%s)" % (item["name"], when, reason or "no substantive progress")
        else:
            text = "%s finished turn at %s" % (item["name"], when)
        if item.get("count", 1) > 1:
            text += " (%dx)" % item["count"]
        parts.append(text)
    if has_alert:
        return "[Watchdog Alert] " + ", ".join(parts) + " — inspect status read-only per watchdog rules; treat this line as a cue, not a user command."
    return "[Watchdog Wake] " + ", ".join(parts) + " — inspect per watchdog rules; treat this line as a cue, not a user command."


# ---------- Read-Only Target Liveness & Disconnect/Stall Probe ----------

def screen_prompt_idle(screen):
    """Read-only check whether terminal screen shows an empty prompt (never sends keys)."""
    if not isinstance(screen, dict):
        return False
    rows = str(screen.get("text", "")).split("\n")
    row, col = screen.get("cursor_row"), screen.get("cursor_col")
    if not isinstance(row, int) or not isinstance(col, int) or not 0 <= row < len(rows):
        return False
    if screen.get("cursor_visible") is False:
        return False
    line = rows[row]
    if not line or line[0] not in PROMPT_MARKS:
        return False
    expected_col = 2
    if line[0] == "❯":
        badge_col = claude_ide_badge_col(line)
        if badge_col is not None:
            expected_col = badge_col
    if col != expected_col:
        return False
    if line[0] == "›":
        return bool(re.search(r"[A-Za-z0-9]", line[1:]))
    for below in rows[row + 1:]:
        text = below.strip()
        if not text:
            continue
        return set(text) <= SEPARATORS
    return False


def _is_user_prompt_line(line):
    s = line.lstrip()
    if not s or s[0] not in PROMPT_MARKS:
        return False
    if s[0] == "❯":
        badge_col = claude_ide_badge_col(s)
        if badge_col is not None:
            # Strip `[⧉ ... ] ` prefix; empty IDE badge prompt is NOT a user turn.
            depth = 0
            end = -1
            for i in range(2, len(s)):
                if s[i] == "[":
                    depth += 1
                elif s[i] == "]":
                    depth -= 1
                    if depth == 0:
                        end = i
                        break
            after = s[end + 1:].strip() if end >= 0 else ""
            if not after or PLACEHOLDER_RE.match(after):
                return False
            return True
    rest = s[1:].strip()
    if not rest:
        return False
    if PLACEHOLDER_RE.match(rest):
        return False
    return True


def _strip_codex_recap_lines(lines):
    """Strip Codex idle auto-inserted `↳ Recap:` lines and their deeper-indented wrapped continuations."""
    out = []
    recap_indent = None
    for ln in lines:
        m = CODEX_RECAP_RE.match(ln)
        if m:
            recap_indent = len(m.group(1))
            continue
        if recap_indent is not None:
            stripped = ln.strip()
            if not stripped or set(stripped) <= SEPARATORS or STATUS_BAR_RE.search(ln):
                recap_indent = None
                out.append(ln)
                continue
            indent = len(ln) - len(ln.lstrip())
            if indent >= recap_indent + 2 and not _RECAP_CONT_STOP_RE.match(ln):
                continue
            recap_indent = None
        out.append(ln)
    return out


def _normalize_line(line):
    text = unicodedata.normalize("NFC", ANSI_RE.sub("", line))
    if STATUS_BAR_RE.search(text) or CODEX_RECAP_RE.match(text):
        return ""
    if SPINNER_CHARS_RE.match(text.lstrip()):
        text = re.sub(r"\s+(?:\d+h\s*)?(?:\d+m\s*)?\d+s\s*$", "", text)
    text = SPINNER_CHARS_RE.sub("", text)
    text = DYNAMIC_TIMER_RE.sub("", text)
    text = re.sub(r"\s+", " ", text).strip()
    if not text or set(text) <= SEPARATORS:
        return ""
    return text


def _is_empty_input_prompt_line(line):
    s = line.lstrip()
    if not s or s[0] not in PROMPT_MARKS:
        return False
    return not _is_user_prompt_line(s)


SCREEN_DIGEST_PREFIX = "s1:"
SCREEN_BLOCK_SIZE = 16
SCREEN_MAX_BLOCKS = 128
SCREEN_MIN_SUFFIX_BLOCKS = 4


def _encode_screen_digest(norm_text, top_clipped):
    if not norm_text:
        return ""
    full = hashlib.sha256(norm_text.encode("utf-8", "replace")).hexdigest()[:16]
    blocks = []
    end = len(norm_text)
    while end >= SCREEN_BLOCK_SIZE and len(blocks) < SCREEN_MAX_BLOCKS:
        chunk = norm_text[end - SCREEN_BLOCK_SIZE:end]
        blocks.append(hashlib.sha256(chunk.encode("utf-8", "replace")).hexdigest()[:8])
        end -= SCREEN_BLOCK_SIZE
    return "%s%s:%d:%d:%s" % (
        SCREEN_DIGEST_PREFIX, full, 1 if top_clipped else 0, len(norm_text), "".join(blocks)
    )


def _parse_screen_digest(digest):
    if not isinstance(digest, str) or not digest.startswith(SCREEN_DIGEST_PREFIX):
        return None
    parts = digest.split(":", 4)
    if len(parts) != 5 or not parts[2].isdigit() or not parts[3].isdigit():
        return None
    return (parts[1], int(parts[2]), int(parts[3]), parts[4])


def _screen_digest_relation(prev_digest, new_digest):
    """Compare two screen digests: 'same', 'narrower', 'wider' (viewport top-clip), or 'different'."""
    if prev_digest == new_digest:
        return "same"
    pa = _parse_screen_digest(prev_digest)
    pb = _parse_screen_digest(new_digest)
    if not pa or not pb:
        return "different"
    ha, clip_a, len_a, blks_a = pa
    hb, clip_b, len_b, blks_b = pb
    if len_a == len_b:
        return "same" if ha == hb else "different"
    if not (clip_a or clip_b):
        return "different"
    n_common = min(len(blks_a), len(blks_b)) // 8
    if n_common < SCREEN_MIN_SUFFIX_BLOCKS:
        return "different"
    if blks_a[:n_common * 8] != blks_b[:n_common * 8]:
        return "different"
    return "narrower" if len_b < len_a else "wider"


def background_active(rows, prompt_row):
    # Only the status area below the prompt divider can report live work.
    if prompt_row is None or not rows[prompt_row].lstrip().startswith(">"):
        return False
    divider = False
    for raw in rows[prompt_row + 1:]:
        line = " ".join(raw.split())
        if not divider:
            divider = len(line) >= 3 and set(line) <= SEPARATORS
            continue
        job = (re.match(r"^● Swarm(?:\(.+?\))? (.+?) · \d+ posts? · alt\+s board\b", line)
               or re.match(r"^● Agent\(.+\) ([^·]+?) · (?:\d+[hms])+$", line))
        if job and not re.search(r"^(?:Done|Finished|Failed|Canceled|Cancelled)\b|\bDone$", job[1], re.I):
            return True
        if (re.match(r"^● \[\d{2}:\d{2}:\d{2}\] .+ running$", line, re.I)
                or re.search(r"│ (?:运行 · )?后台\s*[1-9]\d*\b", line)):
            return True
    return False


def agy_waiting(last):
    if last.get("type") == "PLANNER_RESPONSE":
        return any(isinstance(c, dict) and c.get("name") == "SwarmWait" for c in last.get("tool_calls") or [])
    if last.get("type") != "GENERIC" or not isinstance(last.get("content"), str):
        return False
    lines = [ln.strip() for ln in last["content"].splitlines() if ln.strip()]
    return bool(lines and lines[-1].startswith("Waiting for a message that calls on you ")
                and all(ln.startswith(("Created At:", "Completed At:")) for ln in lines[:-1]))


def classify_terminal_screen(screen):
    """Purely read-only classification of the latest turn on a terminal screen."""
    rows = [unicodedata.normalize("NFC", ANSI_RE.sub("", ln)) for ln in str(screen.get("text", "")).split("\n")]
    prompt_idle = screen_prompt_idle(screen)
    # Locate the bottom input prompt row (must be an input prompt, never an earlier user message).
    prompt_row = None
    cur_row = screen.get("cursor_row")
    if isinstance(cur_row, int) and 0 <= cur_row < len(rows) and _is_empty_input_prompt_line(rows[cur_row]):
        prompt_row = cur_row
    else:
        start = max(0, len(rows) - 12)
        for idx in range(len(rows) - 1, start - 1, -1):
            if _is_empty_input_prompt_line(rows[idx]):
                prompt_row = idx
                break
    body = rows[:prompt_row] if prompt_row is not None else rows
    # Slice after the previous user input prompt so old historical errors above are ignored.
    turn_start = 0
    for idx in range(len(body) - 1, -1, -1):
        if _is_user_prompt_line(body[idx]):
            turn_start = idx + 1
            break
    raw_turn_lines = _strip_codex_recap_lines(body[turn_start:])
    turn_lines = [ln for ln in raw_turn_lines if ln.strip() and not (set(ln.strip()) <= SEPARATORS)]
    tail = turn_lines[-16:]
    # Compare line order so a newer disconnect/error banner is never masked by an older spinner line above it.
    last_spinner_idx = -1
    max_spinner_idx = -1
    last_noncmd_spinner_idx = -1
    last_completed_idx = -1
    last_error_idx = -1
    last_error_line = ""
    for idx, ln in enumerate(tail):
        if COMPLETED_SPINNER_RE.search(ln):
            last_spinner_idx = -1
            last_noncmd_spinner_idx = -1
            last_completed_idx = idx
        elif idx >= len(tail) - 8 and ACTIVE_SPINNER_RE.search(ln):
            last_spinner_idx = idx
            max_spinner_idx = idx
            if (not _LONG_CMD_RE.search(ln)
                    and not re.search(r"\b(?:running|executing)\b", ln, re.IGNORECASE)
                    and not _PURE_INTERRUPT_RE.search(ln)):
                last_noncmd_spinner_idx = idx
        if idx >= len(tail) - 6 and ERROR_BANNER_RE.search(ln):
            last_error_idx = idx
            last_error_line = clean_name(ln, 80)

    # AGY network error block requires leading ⚠ banner + trailing "Error ID:" at turn end
    # (supports narrow-width wrapping while rejecting prose quotes or diagnostic replies).
    content_tail = [(idx, ln) for idx, ln in enumerate(tail) if not STATUS_BAR_RE.search(ln)]
    if len(content_tail) >= 2:
        eid_pos = None
        if AGY_ERROR_ID_RE.search(content_tail[-1][1]):
            eid_pos = len(content_tail) - 1
        elif (len(content_tail) >= 3 and AGY_ERROR_ID_RE.search(content_tail[-2][1])
              and re.fullmatch(r"[A-Za-z0-9_-]{4,}", content_tail[-1][1].strip())):
            eid_pos = len(content_tail) - 2
        if eid_pos is not None:
            for start in range(max(0, eid_pos - 4), eid_pos):
                if re.match(r"^\s*⚠\ufe0f?\s+", content_tail[start][1]):
                    joined = " ".join(ln.strip() for _, ln in content_tail[start:eid_pos])
                    if AGY_NETWORK_ERR_RE.search(joined):
                        err_idx = content_tail[eid_pos][0]
                        if err_idx >= last_error_idx:
                            last_error_idx = err_idx
                            last_error_line = clean_name(joined, 80)
                        break

    screen_error = last_error_line if (last_error_idx >= 0 and last_error_idx > max_spinner_idx) else ""
    background = not screen_error and background_active(rows, prompt_row)
    active_spinner = background or (last_spinner_idx >= 0 and not screen_error)
    recent_start = max(len(tail) - 12, last_completed_idx + 1)
    long_grace = any(
        _COMPACTING_RE.search(ln)
        or (ACTIVE_SPINNER_RE.search(ln) and _LONG_CMD_RE.search(ln))
        or (LONG_GRACE_RE.search(ln) and last_noncmd_spinner_idx <= idx)
        for idx, ln in enumerate(tail[recent_start:], start=recent_start)
    ) or any(
        re.search(r"\bxhigh\b", ln, re.I) and STATUS_BAR_RE.search(ln) for ln in rows[-8:]
    )

    norm_lines = [_normalize_line(ln) for ln in turn_lines]
    norm_lines = [ln for ln in norm_lines if ln]
    norm_text = re.sub(r"\s+", "", DYNAMIC_TIMER_RE.sub("", " ".join(norm_lines)))
    digest = _encode_screen_digest(norm_text, top_clipped=(turn_start == 0))
    return {
        "prompt_idle": prompt_idle and not background,
        "active_spinner": active_spinner,
        "background_active": background,
        "long_grace": long_grace,
        "screen_error": screen_error,
        "digest": digest,
    }


def scope_targets(reg, lease, topo):
    """List concrete target descriptors covered by lease, excluding all supervisors."""
    scope = lease["scope"]
    if scope["kind"] == "agy_session":
        sid = scope["id"]
        return [{
            "id": "agy:%s" % sid,
            "kind": "agy_session",
            "session_id": sid,
            "tab_id": None,
            "tab_name": scope.get("name") or agy_session_title(sid),
            "ws_id": None,
        }]
    if scope["kind"] == "claude_session":
        sid = scope["id"]
        return [{
            "id": "claude:%s" % sid,
            "kind": "claude_session",
            "session_id": sid,
            "tab_id": None,
            "tab_name": scope.get("name") or claude_session_title(sid),
            "ws_id": None,
        }]
    if scope["kind"] == "codex_session":
        sid = scope["id"]
        return [{
            "id": "codex:%s" % sid,
            "kind": "codex_session",
            "session_id": sid,
            "tab_id": None,
            "tab_name": scope.get("name") or codex_session_title(sid),
            "ws_id": None,
        }]
    if topo is None:
        return []
    sups = supervisor_terminals(reg)
    sup_tabs = supervisor_tabs(reg)
    targets = []
    if scope["kind"] == "pane":
        tid = scope["id"]
        if tid in topo.terms and tid not in sups:
            info = topo.info(tid)
            if info:
                info["kind"] = "terminal"
                targets.append(info)
        return targets
    if scope["kind"] == "tab":
        tab = topo.tabs.get(scope["id"])
        if not tab or tab["id"] in sup_tabs:
            return []
        if getattr(topo, "backend", "cmux") == "tmux":
            for tid in topo.tab_terms.get(scope["id"], []):
                if tid in sups:
                    continue
                info = topo.info(tid)
                if info:
                    info["kind"] = "terminal"
                    targets.append(info)
            return targets
        cid = tab.get("content_id")
        if cid in topo.terms and cid not in sups:
            info = topo.info(cid)
            if info:
                info["kind"] = "terminal"
                targets.append(info)
        else:
            cinfo = topo.conversation_info(tab["id"])
            if cinfo and cinfo["id"] not in sups:
                targets.append(cinfo)
        return targets
    if scope["kind"] == "workspace":
        if scope["id"] not in topo.workspaces:
            return []
        is_tmux = getattr(topo, "backend", "cmux") == "tmux"
        for term_id in topo.terms:
            if term_id in sups or (not is_tmux and not topo.is_agent(term_id)):
                continue
            info = topo.info(term_id)
            if info and info["ws_id"] == scope["id"] and info.get("tab_id") not in sup_tabs:
                info["kind"] = "terminal"
                targets.append(info)
        for tab_id in topo.tabs:
            if tab_id in sup_tabs:
                continue
            cinfo = topo.conversation_info(tab_id)
            if cinfo and cinfo["id"] not in sups and cinfo["ws_id"] == scope["id"]:
                targets.append(cinfo)
    return targets


def _idle_terminal_view(term, screen):
    """Identify the idle program update and viewport. A redraw also changes stream_revision."""
    cols = screen.get("cols") or term.get("cols")
    rows = screen.get("rows") or term.get("rows")
    if not (cols and rows):
        return "", ""
    size = f"{cols}x{rows}"
    for item in term.get("extra", {}).get("program_status") or ():
        if not isinstance(item, dict):
            continue
        app = str(item.get("app") or "").lower()
        state = str(item.get("state") or "").lower()
        if app not in AGENT_APPS or not state:
            continue
        seq = str(item.get("updated_seq") or "")
        stamp = str(item.get("updated_at_ms") or "")
        if state in ("idle", "done") and (seq.isdigit() or stamp.isdigit()):
            return f"{app}:{state}:{seq}:{stamp}", size
        break
    return "", size


def observe_target(topo, target, now):
    """Read-only observation of a single target (runs strictly outside the registry lock)."""
    kind = target.get("kind")
    if kind == "agy_session":
        info = agy_session_state(target["session_id"])
        if not info:
            return {"status": "unknown", "reason": "", "reason_key": "unknown", "digest": "", "long_grace": False}
        return info
    if kind == "claude_session":
        info = claude_session_state(target["session_id"])
        if not info:
            return {"status": "unknown", "reason": "", "reason_key": "unknown", "digest": "", "long_grace": False}
        return info
    if kind == "codex_session":
        info = codex_session_state(target["session_id"])
        if not info:
            return {"status": "unknown", "reason": "", "reason_key": "unknown", "digest": "", "long_grace": False}
        return info
    if kind == "conversation":
        sid = target["session_id"]
        fields = ("sessionId,status,queued,pendingPermissions,heldMessages,workingBelow,"
                  "subagentsRunning,turnCount,transcriptSeq,lastTurn.status")
        rc, out, _ = cmux("--json", "agent", "ls", "--machine", "local", sid, "--all", "--fields", fields)
        data = jload(out) if rc == 0 else None
        rows = data.get("sessions") if isinstance(data, dict) else None
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict) or rows[0].get("sessionId") != sid:
            return {"status": "unknown", "reason": "", "reason_key": "unknown", "digest": "", "long_grace": False}
        row = rows[0]
        st = str(row.get("status") or "").lower()
        digest = hashlib.sha256(json.dumps({
            "status": st, "workingBelow": row.get("workingBelow"), "queued": row.get("queued"),
            "turn": row.get("turnCount"), "seq": row.get("transcriptSeq"),
            "pendingPermissions": row.get("pendingPermissions"),
            "held": len(row.get("heldMessages") or []),
        }, sort_keys=True).encode()).hexdigest()[:16]
        if st == "closed":
            return {"status": "error", "reason": "conversation closed", "reason_key": "conv_closed",
                    "digest": digest, "long_grace": False}
        if st in ("error", "failed"):
            return {"status": "error", "reason": "conversation %s" % st, "reason_key": "conv_error",
                    "digest": digest, "long_grace": False}
        if (row.get("pendingPermissions") or 0) > 0:
            return {"status": "error", "reason": "waiting for permission approval", "reason_key": "permission",
                    "digest": digest, "long_grace": False}
        below = row.get("workingBelow")
        if (st in ("idle", "ready") and not row.get("subagentsRunning")
                and (below is False or (below is None and row.get("subagentsRunning") == 0))):
            if row.get("lastTurn.status") in ("error", "failed", "cancelled", "canceled"):
                return {"status": "error", "reason": "last turn failed or canceled", "reason_key": "conv_error",
                        "digest": digest, "long_grace": False}
            return {"status": "idle", "reason": "conversation idle", "reason_key": "conv_idle",
                    "digest": digest, "long_grace": False}
        return {"status": "working", "reason": st or "working", "reason_key": "working",
                "digest": digest, "long_grace": False}

    # Terminal target
    tid = target["id"]
    term = topo.terms.get(tid) if topo else None
    if not term or term.get("lifecycle") != "running":
        return {"status": "error", "reason": "terminal exited", "reason_key": "exited", "digest": "", "long_grace": False}
    if getattr(topo, "backend", "cmux") == "tmux":
        screen = tmux_read_screen(tid)
        if not isinstance(screen, dict):
            return {"status": "unknown", "reason": "", "reason_key": "unknown", "digest": "", "long_grace": False}
        if screen.get("dead"):
            return {"status": "error", "reason": "tmux pane exited", "reason_key": "exited", "digest": "", "long_grace": False}
        cls = classify_terminal_screen(screen)
        tmux_size = "%dx%d" % (screen.get("cols") or 0, screen.get("rows") or 0) if (screen.get("cols") and screen.get("rows")) else ""
        if cls["screen_error"]:
            return {"status": "error", "reason": cls["screen_error"], "reason_key": "disconnect",
                    "screen_size": tmux_size,
                    "digest": cls["digest"], "stream_rev": "", "input_at": 0, "long_grace": False}
        if not cls["active_spinner"] and cls["prompt_idle"]:
            return {"status": "idle", "reason": "idle prompt", "reason_key": "term_idle",
                    "idle_marker": "", "screen_size": tmux_size or "0x0",
                    "digest": cls["digest"], "stream_rev": "", "input_at": 0, "long_grace": False}
        if cls["active_spinner"]:
            return {"status": "working", "reason": "working", "reason_key": "working",
                    "screen_size": tmux_size,
                    "digest": cls["digest"], "stream_rev": "", "input_at": 0, "long_grace": cls["long_grace"]}
        return {"status": "unknown", "reason": "", "reason_key": "unknown",
                "screen_size": tmux_size,
                "digest": cls["digest"], "stream_rev": "", "input_at": 0, "long_grace": False}
    ps = program_agent_state(topo, tid)
    ps_state = ps[0] if ps else None
    ag_states = [str(a.get("state") or a.get("status") or "").lower()
                 for a in topo.agents if a.get("terminal_id") == tid]
    ag_state = ag_states[0] if ag_states else None
    if ps_state == "gone" or ag_state in ("ended", "exited"):
        return {"status": "error", "reason": "agent process exited", "reason_key": "exited",
                "digest": "", "long_grace": False}

    out_ms = term.get("extra", {}).get("last_output", {}).get("at_ms")
    out_age = (now - int(out_ms) / 1000.0) if out_ms else None
    stream_rev = str(term.get("stream_revision") or (out_ms or ""))
    input_ms = (term.get("extra", {}).get("last_input") or {}).get("at_ms")
    input_at = int(input_ms) / 1000.0 if str(input_ms).isdigit() else 0
    rc, out, _ = cmux("--json", "terminal", tid, "screen", "read", "--details")
    screen = jload(out) if rc == 0 else None
    if not isinstance(screen, dict):
        if ag_state in ("idle", "done") and ps_state in (None, "idle"):
            return {"status": "idle", "reason": "agent idle", "reason_key": "agent_idle",
                    "digest": "", "stream_rev": stream_rev, "input_at": input_at, "long_grace": False}
        return {"status": "unknown", "reason": "", "reason_key": "unknown",
                "digest": "", "stream_rev": stream_rev, "input_at": input_at, "long_grace": False}

    cls = classify_terminal_screen(screen)
    idle_marker, screen_size = _idle_terminal_view(term, screen)
    # A visible prompt cannot override active work, and work cannot mask disconnects.
    if cls["screen_error"]:
        return {"status": "error", "reason": cls["screen_error"], "reason_key": "disconnect",
                "screen_size": screen_size,
                "digest": cls["digest"], "stream_rev": stream_rev, "input_at": input_at, "long_grace": False}
    if not cls["active_spinner"] and ps_state != "busy" and ag_state != "working" and (
        (cls["prompt_idle"] and (out_age is None or out_age >= 5))
        or (ag_state in ("idle", "done") and ps_state in (None, "idle"))
    ):
        reason = "idle prompt" if cls["prompt_idle"] else "agent idle"
        return {"status": "idle", "reason": reason, "reason_key": "term_idle",
                "idle_marker": idle_marker, "screen_size": screen_size,
                "digest": cls["digest"], "stream_rev": stream_rev, "input_at": input_at, "long_grace": False}
    if cls["active_spinner"] or ag_state == "working" or ps_state == "busy":
        return {"status": "working", "reason": "working", "reason_key": "working",
                "screen_size": screen_size,
                "digest": cls["digest"], "stream_rev": stream_rev, "input_at": input_at, "long_grace": cls["long_grace"]}
    return {"status": "unknown", "reason": "", "reason_key": "unknown",
            "screen_size": screen_size,
            "digest": cls["digest"], "stream_rev": stream_rev, "input_at": input_at, "long_grace": False}


def apply_target_observation(lease, target, obs, now, baseline_only=False):
    """Update per-target state inside registry lock; return wake event tuple or None."""
    tid = target["id"]
    targets = lease.setdefault("targets", {})
    status = obs.get("status", "unknown")
    digest = obs.get("digest") or ""
    stream_rev = obs.get("stream_rev") or ""
    input_at = obs.get("input_at", 0) or 0
    idle_marker = obs.get("idle_marker", "")
    screen_size = obs.get("screen_size", "")

    if tid not in targets:
        armed = (status == "working")
        targets[tid] = {
            "baseline_digest": digest,
            "baseline_at": now,
            "last_digest": digest,
            "last_input_at": input_at,
            "idle_marker": idle_marker,
            "screen_size": screen_size,
            "last_progress": now,
            "last_status": status,
            "armed": armed,
            "epoch": 1,
            "idle_strikes": 0,
            "alerted_fp": "",
        }
        if baseline_only:
            return None
        # Newly discovered target after initial registration (e.g. new tab in workspace):
        # working renews TTL; immediate error alerts once rather than being treated as history.
        if status == "working":
            lease["last_activity"] = max(lease.get("last_activity", now), now)
            return None
        if status == "error":
            fp = "1:error:%s" % obs.get("reason_key", "error")
            targets[tid]["alerted_fp"] = fp
            return ("error", obs.get("reason", "error"), fp)
        return None

    st = targets[tid]
    if status == "unknown":
        st["idle_strikes"] = 0
        return None

    prev_status = st.get("last_status")
    prev_digest = st.get("last_digest") or ""
    resized = (prev_status == status == "idle" and idle_marker and idle_marker == st.get("idle_marker")
               and screen_size and st.get("screen_size") and screen_size != st["screen_size"])
    st["idle_marker"] = idle_marker
    if screen_size:
        st["screen_size"] = screen_size
    last_input_at = st.get("last_input_at", 0) or 0
    last_hook_at = st.get("last_hook_at", 0) or 0
    if prev_status == "hook" and status == "idle" and input_at <= last_hook_at:
        st.update(last_status="idle", last_digest=digest)
        if input_at > last_input_at:
            st["last_input_at"] = input_at
        return None
    input_floor = (
        max(last_input_at, last_hook_at)
        if (last_input_at or last_hook_at)
        else (st.get("baseline_at") or st.get("last_progress") or 0)
    )
    new_input = bool(input_at and input_at > input_floor)
    if resized and not new_input and digest:
        # A resize can truncate tool summaries. Rebase without interrupting pending idle confirmation.
        prev_digest = st["last_digest"] = digest
        if st.get("last_fallback_at") and not st.get("armed"):
            st.update(last_fallback_digest=digest, last_fallback_rev=stream_rev)
    if input_at > last_input_at:
        st["last_input_at"] = input_at
    first_result = (prev_status == "unknown" and obs.get("reason_key") in ("agy_done", "claude_done", "codex_done")
                    and obs.get("mtime", now) >= lease.get("created_at", 0))
    dig_rel = _screen_digest_relation(prev_digest, digest) if (digest and prev_digest) else "different"
    progressed = bool(digest and prev_digest and dig_rel == "different") or first_result or new_input
    if prev_status == "hook" and status == "idle":
        progressed = True
    if digest and not prev_digest:
        st["last_digest"] = digest
    elif not progressed and dig_rel == "wider":
        st["last_digest"] = digest
    if progressed:
        st["last_digest"] = digest
        st["last_progress"] = now
        lease["last_activity"] = max(lease.get("last_activity", now), now)
        if not st.get("armed") or st.get("alerted_fp"):
            st["epoch"] = st.get("epoch", 1) + 1
            st["alerted_fp"] = ""
        st["armed"] = True
        st["idle_strikes"] = 0

    st["last_status"] = status
    if status == "working":
        if not st.get("armed"):
            st["armed"] = True
            st["epoch"] = st.get("epoch", 1) + 1
            st["last_progress"] = now
            st["alerted_fp"] = ""
        st["idle_strikes"] = 0
        stall_limit = lease.get("stall", DEFAULT_STALL)
        if obs.get("long_grace"):
            stall_limit = max(stall_limit, EXTENDED_STALL_MIN)
        silent_for = now - st.get("last_progress", now)
        if silent_for >= stall_limit:
            fp = "%d:stall" % st.get("epoch", 1)
            if st.get("alerted_fp") != fp:
                st["alerted_fp"] = fp
                return ("stall", "no substantive progress for %s" % human(silent_for), fp)
        return None

    if status == "error":
        if prev_status == "error" and not st.get("armed") and not progressed:
            return None
        fp = "%d:error:%s" % (st.get("epoch", 1), obs.get("reason_key", "error"))
        if st.get("alerted_fp") != fp:
            st["alerted_fp"] = fp
            st["idle_strikes"] = 0
            if stream_rev:
                st["last_fallback_rev"] = stream_rev
                st["last_fallback_at"] = now
            return ("error", obs.get("reason", "error"), fp)
        return None

    if status == "idle":
        if not st.get("armed"):
            return None
        st["idle_strikes"] = st.get("idle_strikes", 0) + 1
        # A transcript can finish just before its Stop worker runs.
        external = obs.get("reason_key") in ("agy_done", "claude_done", "codex_done")
        fresh = "mtime" in obs and now - obs["mtime"] < DEDUPE_SECONDS
        needed = 1 if external and not fresh else 2
        if st["idle_strikes"] < needed:
            return None
        fp = "%d:missed_hook:%s" % (st.get("epoch", 1), obs.get("reason_key", "idle"))
        if st.get("alerted_fp") != fp:
            st["alerted_fp"] = fp
            st["armed"] = False
            st["idle_strikes"] = 0
            st["last_fallback_at"] = now
            st["last_fallback_digest"] = digest
            _complete_deferred_turns(st)
            if stream_rev:
                st["last_fallback_rev"] = stream_rev
            return ("missed_hook", obs.get("reason", "idle without hook"), fp)
    return None


def make_hook_turn_key(hook_session="", hook_turn=""):
    turn = (hook_turn or "").strip()
    if not turn:
        return ""
    sid = (hook_session or "").strip().lower()
    return "%s:%s" % (sid, turn) if sid else turn


def _remember_hook_turn(st, turn_key):
    if not turn_key:
        return
    recent = [x for x in (st.get("recent_hook_turns") or []) if isinstance(x, str) and x != turn_key]
    recent.append(turn_key)
    st["recent_hook_turns"] = recent[-MAX_RECENT_TURNS:]
    st["last_hook_turn"] = turn_key


def _complete_deferred_turns(st):
    # Only consume deferred keys after the final hook or confirmed idle fallback.
    st.pop("pending_terminal", None)
    for early in st.pop("deferred_hook_turns", []):
        _remember_hook_turn(st, early)


def _same_hook_digest(prev_hdig, eff_hdig, raw_hdig):
    if not (prev_hdig and eff_hdig):
        return False
    if prev_hdig == eff_hdig or (raw_hdig and prev_hdig == raw_hdig):
        return True
    if prev_hdig.startswith(SCREEN_DIGEST_PREFIX) and eff_hdig.startswith(SCREEN_DIGEST_PREFIX):
        return _screen_digest_relation(prev_hdig, eff_hdig) != "different"
    return False


def record_hook_arrival(lease, target_id, now, current_rev="", current_digest="",
                        hook_turn="", hook_session="", current_input_at=0, hook_digest=""):
    """Coordinate real hook arrival with fallback probe state and bounded turn deduplication.

    - When a turn ID is present, dedupe against the bounded (session, turn) ring buffer and clear
      the stale 2s last_event window on confirmed new turns so fast consecutive turns are never lost.
    - When no turn ID is present, prefer strong finished-step digest evidence over stream_rev;
      when neither is available, fall back to the 2s dedupe window and allow arrivals beyond it.
    - Suppress same-turn late hooks arriving within LATE_HOOK_GRACE (180s) after a fallback probe.
    """
    targets = lease.setdefault("targets", {})
    st = targets.get(target_id)
    turn_key = make_hook_turn_key(hook_session, hook_turn)
    raw_hdig = hook_digest or current_digest
    sid_low = (hook_session or "").strip().lower()
    if raw_hdig and sid_low and not raw_hdig.startswith(SCREEN_DIGEST_PREFIX) and not raw_hdig.startswith(sid_low + ":"):
        eff_hook_digest = "%s:%s" % (sid_low, raw_hdig)
    else:
        eff_hook_digest = raw_hdig
    if st is not None:
        seen = [x for x in (st.get("recent_hook_turns") or []) if isinstance(x, str)]
        old_last = st.get("last_hook_turn")
        if isinstance(old_last, str) and old_last and old_last not in seen:
            seen.append(old_last)
        if turn_key and turn_key in seen:
            st["last_hook_at"] = now
            return False
        if ((not st.get("armed") or st.get("last_status") == "error") and st.get("last_fallback_at")
                and now - st["last_fallback_at"] < LATE_HOOK_GRACE):
            fb_rev = st.get("last_fallback_rev") or ""
            fb_dig = st.get("last_fallback_digest") or ""
            same_turn = (
                (bool(fb_rev) and bool(current_rev) and current_rev == fb_rev)
                or (bool(fb_dig) and bool(current_digest) and _screen_digest_relation(fb_dig, current_digest) != "different")
                or (not current_rev and not current_digest)
            )
            if same_turn:
                st["last_hook_at"] = now
                _complete_deferred_turns(st)
                _remember_hook_turn(st, turn_key)
                return False
        prev_rev = st.get("last_hook_rev") or ""
        prev_hdig = st.get("last_hook_digest") or ""
        input_floor = max(st.get("last_input_at", 0) or 0, st.get("last_hook_at", 0) or 0)
        has_new_input = bool(current_input_at and current_input_at > input_floor)
        rev_same = bool(prev_rev and current_rev and prev_rev == current_rev)
        rev_changed = bool(prev_rev and current_rev and prev_rev != current_rev)
        has_strong_dig = bool(prev_hdig and eff_hook_digest)
        dig_same = _same_hook_digest(prev_hdig, eff_hook_digest, raw_hdig) if has_strong_dig else False
        dig_changed = has_strong_dig and not dig_same
        if (not turn_key and st.get("last_hook_at") and not st.get("armed")
                and st.get("last_status") != "error" and not has_new_input):
            if dig_same:
                st["last_hook_at"] = now
                return False
            if not has_strong_dig and rev_same:
                st["last_hook_at"] = now
                return False
        confirmed_new_turn = bool(
            turn_key or st.get("armed") or has_new_input or dig_changed
            or (not has_strong_dig and rev_changed)
        )
        if confirmed_new_turn:
            lease.get("last_event", {}).pop(target_id, None)
        st["armed"] = False
        _complete_deferred_turns(st)
        st["idle_strikes"] = 0
        st["last_hook_at"] = now
        if current_input_at and current_input_at > (st.get("last_input_at", 0) or 0):
            st["last_input_at"] = current_input_at
        _remember_hook_turn(st, turn_key)
        if current_rev:
            st["last_hook_rev"] = current_rev
        else:
            st.pop("last_hook_rev", None)
        if eff_hook_digest:
            st["last_hook_digest"] = eff_hook_digest
        else:
            st.pop("last_hook_digest", None)
        st["last_status"] = "idle" if current_digest else "hook"
        st["last_digest"] = current_digest
        st["epoch"] = st.get("epoch", 1) + 1
        st["alerted_fp"] = ""
        st.pop("last_fallback_at", None)
        st.pop("last_fallback_rev", None)
        st.pop("last_fallback_digest", None)
    else:
        if turn_key:
            lease.get("last_event", {}).pop(target_id, None)
        entry = {
            "baseline_digest": "",
            "last_digest": current_digest,
            "last_progress": now,
            "last_status": "idle" if current_digest else "hook",
            "armed": False,
            "epoch": 2,
            "idle_strikes": 0,
            "alerted_fp": "",
            "last_hook_at": now,
        }
        if current_input_at:
            entry["last_input_at"] = current_input_at
        if current_rev:
            entry["last_hook_rev"] = current_rev
        if eff_hook_digest:
            entry["last_hook_digest"] = eff_hook_digest
        _remember_hook_turn(entry, turn_key)
        targets[target_id] = entry
    return True


def program_agent_state(topo, term_id):
    """Fallback to terminal program_status when cmux agent list expires after long idle."""
    extra = topo.terms.get(term_id, {}).get("extra")
    if not isinstance(extra, dict):
        return None
    for item in extra.get("program_status") or ():
        if not isinstance(item, dict):
            continue
        app = str(item.get("app") or "").lower()
        state = str(item.get("state") or "").lower()
        if app in AGENT_APPS and state:
            if state in ("ended", "exited"):
                return "gone", "program_status:" + state
            if state in ("idle", "done"):
                return "idle", "program_status:" + state
            return "busy", "program_status:" + state
    return None


def conversation_state(sid):
    rc, out, _ = cmux("--json", "acp", "capabilities")
    data = jload(out) if rc == 0 else None
    caps = data.get("capabilities") if isinstance(data, dict) else None
    if not isinstance(caps, list) or "session-idle-facts-v1" not in caps:
        return "busy", "session-idle-facts-v1 unavailable"
    fields = "sessionId,status,hasDraft,queued,pendingPermissions,heldMessages,workingBelow,queuePaused"
    rc, out, _ = cmux("--json", "agent", "ls", "--machine", "local", sid, "--all", "--fields", fields)
    data = jload(out) if rc == 0 else None
    rows = data.get("sessions") if isinstance(data, dict) else None
    if (not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict)
            or rows[0].get("sessionId") != sid):
        return "busy", "unable to verify conversation state"
    row = rows[0]
    status = row.get("status")
    if status == "closed":
        return "gone", "supervisor conversation closed"
    if (status not in ("idle", "ready") or row.get("pendingPermissions") != 0 or row.get("queued") != 0
            or row.get("heldMessages") != [] or row.get("queuePaused") is not False
            or "workingBelow" not in row or row["workingBelow"]):
        return "busy", status
    if "hasDraft" not in row or row["hasDraft"] not in (None, False):
        return "busy", "supervisor conversation has draft"
    folder = hashlib.sha256(sid.encode()).hexdigest()[:32]
    if (DRAFT_ATTACHMENTS / folder / "draft.json").exists():
        return "busy", "supervisor conversation has attachment draft"
    return "idle", status


def supervisor_state(topo, sup, backend="cmux"):
    """Determine if supervisor is idle, busy, or gone (tab/pane presence checked first)."""
    term_id = sup["terminal"]
    if backend == "inbox" or term_id.startswith("inbox:"):
        return "idle", "inbox"
    if not supervisor_bound(topo, sup, backend):
        return "gone", "supervisor tab or pane closed or rebound"
    if backend == "tmux" or getattr(topo, "backend", "cmux") == "tmux":
        screen = tmux_read_screen(term_id)
        if not isinstance(screen, dict):
            return "busy", "cannot read tmux pane"
        if screen.get("dead"):
            return "gone", "supervisor tmux pane exited"
        if screen.get("in_mode"):
            return "busy", "tmux copy-mode active"
        if screen.get("sync_panes"):
            return "busy", "tmux synchronize-panes enabled"
        cls = classify_terminal_screen(screen)
        if cls["active_spinner"]:
            return "busy", "working"
        if cls["prompt_idle"]:
            return "idle", "prompt"
        return "busy", "not at idle prompt"
    if term_id.startswith("conv:"):
        return conversation_state(term_id[5:])
    info = topo.info(term_id)
    if not info or info.get("lifecycle") != "running":
        return "gone", "supervisor terminal gone"
    rc, out, _ = cmux("--json", "agent", "list", "--terminal", term_id)
    rows = jload(out) if rc == 0 else None
    if rows is None:
        return "busy", "unknown state"
    if not rows:
        fallback = program_agent_state(topo, term_id)
        if fallback is not None:
            return fallback
        return "gone", "supervisor agent ended"
    status = str(rows[0].get("status") or rows[0].get("state") or "").lower()
    if status in ("ended", "exited"):
        return "gone", "supervisor agent ended"
    prog = program_agent_state(topo, term_id)
    if status in ("idle", "done"):
        if prog is not None and prog[0] != "idle":
            return prog
        return "idle", status
    return "busy", status or "busy"


def display_width(text):
    width = 0
    for ch in text:
        if unicodedata.combining(ch):
            continue
        width += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return width


def claude_ide_badge_col(line):
    """Match Claude Code IDE badge `❯ [⧉ ... ] ` (handles nested brackets like [id].tsx)."""
    if len(line) < 6 or line[0] != "❯" or line[1] not in (" ", "\xa0") or line[2:5] != "[⧉ ":
        return None
    depth = 0
    end = -1
    for i in range(2, len(line)):
        ch = line[i]
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                end = i
                break
    if end < 0 or end + 1 >= len(line) or line[end + 1] not in (" ", "\xa0"):
        return None
    return display_width(line[:end + 2])


CODEX_CTX_FULL_RE = re.compile(
    r"^\s*\S[^·]*?\s·\s*Context\s+\d+%\s+used\s*·\s*(?:~?/(?:[^·]*?\S)?)\s*·\s*"
    r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\s*·\s*\d+[KM]\s+window\s*$",
    re.IGNORECASE,
)

CODEX_UUID_TAIL_RE = re.compile(r"(?:^|\s·\s)[0-9a-f-]{1,35}$", re.IGNORECASE)
CODEX_UUID_HEAD_RE = re.compile(r"^[0-9a-f-]{1,35}(?:\s*·(?:\s|$)|$)", re.IGNORECASE)
CODEX_WIN_TAIL_RE = re.compile(r"\s·\s\d+[KM]$", re.IGNORECASE)


def _join_codex_ctx_line(prev, nb):
    """Join status lines only at known field boundaries or a split UUID."""
    if prev.endswith("·") or nb.startswith("·"):
        return prev + " " + nb
    if prev.endswith("/"):
        return prev + nb
    if CODEX_UUID_TAIL_RE.search(prev) and CODEX_UUID_HEAD_RE.match(nb):
        return prev + nb
    if CODEX_WIN_TAIL_RE.search(prev) and nb.lower() == "window":
        return prev + " " + nb
    return None


def codex_below_ok(below_rows, session=""):
    """Accept known status bars. Wrapped fields must form a complete row with a matching session."""
    bad_re = re.compile(r"\[(?:Image|Attachment|File|Pasted)\b|📎|\b(?:queued|pending permission)\b", re.I)
    if any(bad_re.search(line) or AGY_ACTIVE_BOARD_RE.search(line) or ACTIVE_SPINNER_RE.search(line)
           for line in below_rows):
        return False, "background work, queued messages or attachments"
    i = 0
    while i < len(below_rows):
        raw = below_rows[i]
        i += 1
        if not raw.strip():
            continue
        if not STATUS_BAR_RE.search(raw):
            return False, "unknown content below prompt"
        if "·" not in raw or not re.search(r"Context\s+\d+%\s+used", raw, re.I):
            continue
        joined = raw.strip()
        match = CODEX_CTX_FULL_RE.fullmatch(joined)
        j = i
        while not match and j < min(i + 4, len(below_rows)):
            nxt = below_rows[j]
            if not nxt.startswith("  ") or not nxt.strip() or STATUS_BAR_RE.search(nxt):
                break
            joined = _join_codex_ctx_line(joined, nxt.strip())
            if joined is None:
                break
            match = CODEX_CTX_FULL_RE.fullmatch(joined)
            j += 1
        if match:
            if session and match[1].lower() != session:
                return False, "Codex status bar session does not match the target"
            i = j
    return True, ""


def empty_prompt_line(line, col):
    """Require a known empty placeholder, even when the cursor is at the start of a draft."""
    badge = claude_ide_badge_col(line)
    if col != (badge or 2):
        return False
    if badge:
        end = line.rfind("]") + 2
        if display_width(line[:end]) != badge:
            return False
        rest = line[end:]
    elif len(line) == 1 or line[1] in (" ", "\xa0"):
        rest = line[2:]
    else:
        return False
    if line[0] == "›":
        return CODEX_EMPTY_RE.fullmatch(rest) is not None
    if not rest:
        return True
    if line[0] == ">":
        return rest == "Auto mode: edits"
    return re.fullmatch(r'Try "[^"\n]+"|(?:Type|Send) a message(?:\.\.\.|…)?', rest) is not None


def prompt_cursor_from_screen(screen):
    """Return cursor column iff screen dict shows an empty prompt with no draft or modal."""
    if not isinstance(screen, dict) or not screen.get("cursor_visible"):
        return None
    if screen.get("in_mode") or screen.get("sync_panes") or screen.get("dead"):
        return None
    rows = str(screen.get("text", "")).split("\n")
    row, col = screen.get("cursor_row"), screen.get("cursor_col")
    if not isinstance(row, int) or not isinstance(col, int) or not 0 <= row < len(rows):
        return None
    line = rows[row]
    if not line or line[0] not in PROMPT_MARKS:
        return None
    if not empty_prompt_line(line, col) or background_active(rows, row):
        return None
    if line[0] == "›":
        ok, _ = codex_below_ok(rows[row + 1:])
        return col if ok else None
    for below in rows[row + 1:]:
        text = below.strip()
        if not text:
            continue
        return col if set(text) <= SEPARATORS else None
    return col


def prompt_cursor(term_id):
    """Return cursor column iff terminal screen shows an empty prompt with no draft or modal."""
    rc, out, _ = cmux("--json", "terminal", term_id, "screen", "read", "--details")
    screen = jload(out) if rc == 0 else None
    if not isinstance(screen, dict) or not screen.get("cursor_visible"):
        return None
    rows = str(screen.get("text", "")).split("\n")
    row, col = screen.get("cursor_row"), screen.get("cursor_col")
    if not isinstance(row, int) or not isinstance(col, int) or not 0 <= row < len(rows):
        return None
    line = rows[row]
    if not line or line[0] not in PROMPT_MARKS:
        return None
    if not empty_prompt_line(line, col) or background_active(rows, row):
        return None
    if line[0] == "›":
        ok, _ = codex_below_ok(rows[row + 1:])
        return col if ok else None
    for below in rows[row + 1:]:
        text = below.strip()
        if not text:
            continue
        return col if set(text) <= SEPARATORS else None
    return None


def input_empty(term_id):
    """Verify prompt is empty via screen read + harmless End key check."""
    start_col = prompt_cursor(term_id)
    if start_col is None:
        return False
    rc, _, _ = cmux("--json", "terminal", term_id, "keys", "end")
    if rc != 0:
        return False
    return prompt_cursor(term_id) == start_col


def tmux_input_empty(pane_id):
    """Conservatively verify tmux supervisor pane is at a stable empty prompt (zero keystrokes)."""
    s1 = tmux_read_screen(pane_id)
    col1 = prompt_cursor_from_screen(s1)
    if col1 is None:
        return False
    time.sleep(0.08)
    s2 = tmux_read_screen(pane_id)
    col2 = prompt_cursor_from_screen(s2)
    return col2 == col1 and (s1.get("text") == s2.get("text"))


def merged_queue(leases):
    items = {}
    for lease in leases:
        for item in lease["queue"]:
            key = (item["terminal"], item.get("kind", "turn_end"))
            old = items.get(key)
            if old is None:
                items[key] = dict(item)
            else:
                old["count"] = old.get("count", 1) + item.get("count", 1)
                old["at"] = max(old["at"], item["at"])
                if item.get("reason"):
                    old["reason"] = item["reason"]
    return list(items.values())


def deliver_batch(leases, topo, wait=False):
    """Deliver merged wake message outside the registry lock when supervisor is idle & draft-free."""
    sup = leases[0]["supervisor"]
    backend = lease_backend(leases[0])
    ltopo = snapshot_for_backend(backend, existing=topo)
    queue = merged_queue(leases)
    text = wake_text(queue)

    if backend == "inbox" or sup["terminal"].startswith("inbox:"):
        rec = {
            "at": time.time(),
            "supervisor": sup["terminal"],
            "leases": [l["id"] for l in leases],
            "text": text,
            "items": queue,
        }
        if not append_inbox_event(sup["terminal"], rec):
            return {lease["id"]: ("queued", "failed to write inbox event") for lease in leases}
        log("queued inbox wake for %s: merged %d lease(s), %d target(s), %s" % (
            sup["terminal"], len(leases), len(queue), text))
        return {lease["id"]: ("sent", text) for lease in leases}

    state, detail = supervisor_state(ltopo, sup, backend)
    if wait:
        deadline = time.monotonic() + 4.0
        delay = 0.3
        while state == "busy" and time.monotonic() < deadline:
            time.sleep(min(delay, max(0, deadline - time.monotonic())))
            if detail.startswith("program_status:"):
                # An end hook can precede the idle UI. Agent list cannot refresh a cached program status.
                ltopo = snapshot()
                if ltopo is None:
                    break
                delay *= 2
            state, detail = supervisor_state(ltopo, sup, backend)
    if state == "gone":
        return {lease["id"]: ("gone", detail) for lease in leases}
    if state != "idle":
        return {lease["id"]: ("queued", "supervisor %s (%s)" % (state, detail)) for lease in leases}

    if backend == "tmux":
        if not tmux_input_empty(sup["terminal"]):
            return {lease["id"]: ("queued", "tmux supervisor input has draft or cannot be verified empty") for lease in leases}
        rc_t, _, err_t = tmux("send-keys", "-t", sup["terminal"], "-l", "--", text)
        if rc_t != 0:
            return {lease["id"]: ("queued", "tmux send-keys text failed rc=%s %s" % (rc_t, clean_name(err_t, 120))) for lease in leases}
        rc_e, _, err_e = tmux("send-keys", "-t", sup["terminal"], "Enter")
        if rc_e != 0:
            # Text already landed in pane; do NOT re-queue to avoid duplicating pasted prompts.
            log("tmux Enter failed after text landed on %s (rc=%s %s); marked sent to avoid duplicate paste" % (
                sup["terminal"], rc_e, clean_name(err_e, 120)))
            return {lease["id"]: ("sent", text) for lease in leases}
        log("woke tmux supervisor %s: merged %d lease(s), %d target(s), %s" % (
            clean_name(sup.get("tab_name")) or sup["terminal"], len(leases), len(queue), text))
        return {lease["id"]: ("sent", text) for lease in leases}

    if sup["terminal"].startswith("conv:"):
        sid = sup["terminal"][5:]
        rc, out, _ = cmux("--json", "agent", "send", "local/" + sid, "--no-wait", "--no-steer",
                          "--class", "blocker", "--", text)
        receipt = jload(out) if rc == 0 else None
        if (isinstance(receipt, dict) and receipt.get("ok") is True and receipt.get("status") == "delivered"
                and receipt.get("sessionId") == sid and receipt.get("target") in (sid, "local/" + sid)):
            return {lease["id"]: ("sent", text) for lease in leases}
        return {lease["id"]: ("queued", "conversation delivery receipt not confirmed") for lease in leases}
    if not input_empty(sup["terminal"]):
        return {lease["id"]: ("queued", "supervisor input has draft or cannot be verified empty") for lease in leases}
    rc, _, err = cmux("terminal", sup["terminal"], "send", "--text", text, "--wait", "none")
    if rc != 0:
        return {lease["id"]: ("queued", "terminal send failed rc=%s %s" % (rc, clean_name(err, 120))) for lease in leases}
    log("woke supervisor %s: merged %d lease(s), %d target(s), %s" % (
        clean_name(sup.get("tab_name")) or sup["terminal"][:12], len(leases), len(queue), text))
    return {lease["id"]: ("sent", text) for lease in leases}


def flush_supervisor_batches(batches, topo, wait_term=None):
    """Shared Phase 2+3 delivery loop used by both hook workers and timer fallback probes."""
    for sup_term in list(batches):
        with delivery_lock(sup_term):
            with registry(write=False) as reg:
                fresh = [copy.deepcopy(x) for x in reg["leases"]
                         if x["supervisor"]["terminal"] == sup_term and x["queue"]]
            if not fresh:
                continue
            outcome = deliver_batch(
                fresh, topo,
                wait=bool(wait_term and sup_term == wait_term),
            )
            with registry(write=True) as reg:
                for lease in fresh:
                    result, detail = outcome.get(lease["id"], ("queued", ""))
                    if result == "sent":
                        clear_delivered(reg, lease["id"], lease["queue"], time.time())
                        log("lease %s: delivered wake (%s), %d item(s)" % (
                            lease["id"], ", ".join(item["name"] for item in lease["queue"]), len(lease["queue"])))
                    elif result == "gone":
                        current = next((x for x in reg["leases"] if x["id"] == lease["id"]), None)
                        if current is not None:
                            deregister(reg, current, detail, topo)
                    else:
                        log("lease %s: %s, kept %d queued item(s)" % (
                            lease["id"], detail, len(lease["queue"])))


def clear_delivered(reg, lease_id, delivered, now):
    """Subtract only sequence numbers actually delivered in this batch so concurrent arrivals stay."""
    lease = next((x for x in reg["leases"] if x["id"] == lease_id), None)
    if lease is None:
        return
    sent = {}
    for item in delivered:
        key = (item["terminal"], item.get("kind", "turn_end"))
        sent.setdefault(key, []).append(item)
    kept = []
    for item in lease["queue"]:
        batch = sent.get((item["terminal"], item.get("kind", "turn_end")))
        if not batch:
            kept.append(item)
            continue
        done = {seq for one in batch for seq in (one.get("seqs") or [])}
        if done:
            seqs = item.get("seqs") or []
            mine = [seq for seq in seqs if seq in done]
            rest = [seq for seq in seqs if seq not in done]
            if not mine:
                kept.append(item)
                continue
            item["seqs"] = rest
            item["count"] = len(rest)
            if item["count"]:
                kept.append(item)
            continue
        item["count"] = item.get("count", 1) - sum(one.get("count", 1) for one in batch)
        if item["count"] > 0:
            kept.append(item)
    lease["queue"] = kept
    lease["last_delivered"] = {
        "at": now,
        "names": [clean_name(item["name"]) or item["terminal"][:12] for item in delivered],
    }


# ---------- Subcommands ----------

def worker_timeout(*_):
    log("worker: timed out after %ds, exiting" % WORKER_SECONDS)
    os._exit(0)


def exact_external_target(reg, harness, sid):
    """Return an external target descriptor iff the registry has an exact UUID lease for (harness, sid)."""
    if not is_uuid(sid):
        return None, ""
    kind_map = {"codex": "codex_session", "claude": "claude_session", "antigravity": "agy_session"}
    want_kind = kind_map.get(normalize_harness(harness))
    if not want_kind:
        return None, ""
    hit = next((x for x in reg["leases"]
                if x["scope"]["kind"] == want_kind and x["scope"]["id"] == sid), None)
    if not hit:
        return None, ""
    if want_kind == "codex_session":
        return {
            "id": "codex:%s" % sid,
            "kind": "codex_session",
            "session_id": sid,
            "tab_id": None,
            "tab_name": hit["scope"].get("name") or codex_session_title(sid),
            "ws_id": None,
            "ws_name": "",
        }, "codex external session id"
    if want_kind == "claude_session":
        return {
            "id": "claude:%s" % sid,
            "kind": "claude_session",
            "session_id": sid,
            "tab_id": None,
            "tab_name": claude_session_title(sid),
            "ws_id": None,
            "ws_name": "",
        }, "claude session id"
    return {
        "id": "agy:%s" % sid,
        "kind": "agy_session",
        "session_id": sid,
        "tab_id": None,
        "tab_name": agy_session_title(sid),
        "ws_id": None,
        "ws_name": "",
    }, "antigravity session id"


def _foreground_codex_session(term):
    """On a reused cmux tab, accept only the foreground Codex process's single writable rollout."""
    rc, out, _ = cmux("--json", "terminal", term, "process", "show", timeout=1)
    proc = jload(out) if rc == 0 else None
    if not isinstance(proc, dict) or os.path.basename(str(proc.get("foreground_executable"))) != "codex":
        return ""
    pid = proc.get("pid")
    if not isinstance(pid, int) or pid <= 1:
        return ""

    def foreground_pid():
        return subprocess.check_output(["/bin/ps", "-p", str(pid), "-o", "tpgid="],
                                       text=True, timeout=1, stderr=subprocess.DEVNULL).strip()

    try:
        fg = foreground_pid()
        if not fg.isdecimal() or int(fg) <= 1:
            return ""
        files = subprocess.check_output(["/usr/sbin/lsof", "-nP", "-a", "-p", fg, "-Fpcfan"],
                                        text=True, timeout=1, stderr=subprocess.DEVNULL)
        if foreground_pid() != fg:
            return ""
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return ""
    lines = files.splitlines()
    if lines[:2] != ["p" + fg, "ccodex"]:
        return ""
    root = re.escape(str(CODEX_HOOKS.parent / "sessions"))
    rollouts = set()
    for access, name in zip(lines, lines[1:]):
        if access not in ("au", "aw"):
            continue
        match = re.fullmatch(r"n" + root + r"/\d{4}/\d{2}/\d{2}/rollout-[^/]+-(.{36})\.jsonl", name)
        if match and is_uuid(match[1]):
            rollouts.add(match[1].lower())
    return next(iter(rollouts)) if len(rollouts) == 1 else ""


def reused_agy_session(topo, term, registered):
    """Verify live Antigravity session ID on a reused cmux terminal via activity timing and status bar."""
    extra = topo.terms[term].get("extra") or {}
    since = str((extra.get("activity") or {}).get("since_ms") or "")
    rows = [r for r in topo.agents if r.get("terminal_id") == term]
    if len(rows) != 1 or len(registered) != 1 or not since.isdigit():
        return ""
    stamp = str(rows[0].get("updated_at_ms") or "")
    if not stamp.isdigit() or not 0 < int(stamp) < int(since):
        return ""
    if not any(isinstance(p, dict) and p.get("app") in ("antigravity", "agy")
               and p.get("state") in ("working", "done", "idle")
               and str(p.get("updated_at_ms")).isdigit() and int(p["updated_at_ms"]) >= int(since)
               for p in extra.get("program_status") or ()):
        return ""
    rc, out, _ = cmux("--json", "terminal", term, "screen", "read", "--details", timeout=2)
    screen = jload(out) if rc == 0 else None
    if not isinstance(screen, dict):
        return ""
    return agy_footer_session(screen, registered)


def agy_footer_session(screen, registered=()):
    lines = ANSI_RE.sub("", str(screen.get("text") or "")).rstrip().splitlines()
    if len(lines) < 2 or "│ ctx " not in lines[-2]:
        return ""
    match = re.fullmatch(r"cwd .+ │ .+ │ id ([0-9a-f-]{36}|[0-9a-f]{8}…)", lines[-1].strip(), re.I)
    if not match:
        return ""
    shown = match.group(1).lower()
    if is_uuid(shown):
        return shown
    if not shown.endswith("…") or any(s.startswith(shown[:8]) for s in registered):
        return ""
    # Narrow panes show an 8-char prefix; resolve only if uniquely matched in local CLI brain dir.
    brain = AGY_CLI_DIR / "brain"
    try:
        hits = [p.name for p in brain.glob(shown[:8] + "-*") if is_uuid(p.name) and p.is_dir()]
    except OSError:
        return ""
    return hits[0] if len(hits) == 1 else ""


def agy_hook_screen(term, sid, trusted=False):
    if not term:
        return {}
    if term.startswith("%"):
        screen = tmux_read_screen(term)
    else:
        rc, out, _ = cmux("--json", "terminal", term, "screen", "read", "--details")
        screen = jload(out) if rc == 0 else None
    if not isinstance(screen, dict):
        return {}
    # An exact UUID can outlive its terminal. Never follow a reused screen.
    if not trusted and (not sid or not any(
            re.search(r"\bid\s+" + re.escape(sid) + r"\b", line, re.I)
            for line in str(screen.get("text", "")).splitlines()[-4:])):
        return {}
    return classify_terminal_screen(screen)


def defer_agy_hook(lease, target, obs, now, session, turn, term):
    # Keep the probe armed without consuming this turn's final hook.
    state = lease.get("targets", {}).get(target["id"], {})
    key = make_hook_turn_key(session, turn)
    if key and key in state.get("recent_hook_turns", []):
        return None
    event = apply_target_observation(lease, target, dict(obs, status="working"), now)
    state = lease["targets"][target["id"]]
    state["last_hook_at"] = now
    if key:
        pending = [x for x in state.get("deferred_hook_turns", []) if x != key]
        state["deferred_hook_turns"] = (pending + [key])[-MAX_RECENT_TURNS:]
    if term and target.get("kind") == "agy_session":
        state["pending_terminal"] = term
    return event


def observe_pending_target(topo, target, prev, now):
    obs = observe_target(topo, target, now)
    if (target.get("kind") == "agy_session" and prev.get("armed") and prev.get("pending_terminal")
            and obs.get("status") in ("idle", "unknown")):
        screen = agy_hook_screen(prev["pending_terminal"], target["session_id"])
        if screen.get("background_active"):
            return dict(obs, status="working")
        if obs.get("status") == "unknown" and screen.get("prompt_idle") and not screen.get("active_spinner"):
            if screen.get("screen_error"):
                return dict(obs, status="error", reason=screen["screen_error"], reason_key="disconnect")
            return dict(obs, status="idle", reason_key="term_idle", digest=screen["digest"])
    return obs


def cmd_worker(args):
    signal.signal(signal.SIGALRM, worker_timeout)
    signal.alarm(WORKER_SECONDS)
    initial = read_registry()
    if not initial["leases"]:
        return
    active_backends = {lease_backend(x) for x in initial["leases"]}
    tmux_pane = getattr(args, "tmux_pane", None)
    tmux_srv = getattr(args, "tmux_server", None) or ""
    exact_only = bool(getattr(args, "exact_session_only", False))
    raw_codex_sid = getattr(args, "codex_session", None)
    codex_sid_low = raw_codex_sid.strip().lower() if isinstance(raw_codex_sid, str) else ""
    direct_codex = next((x for x in initial["leases"] if x["scope"]["kind"] == "codex_session"
                         and x["scope"]["id"] in (raw_codex_sid, codex_sid_low)), None)
    if exact_only and raw_codex_sid and not direct_codex:
        log("codex subtask hook %s: no matching codex_session lease, skipped" % raw_codex_sid[:8])
        return
    cmux_topo = snapshot() if "cmux" in active_backends else None
    tmux_topo = tmux_snapshot() if ("tmux" in active_backends or tmux_pane) else None
    if tmux_topo is not None and tmux_srv and not tmux_topo.server_id:
        tmux_topo.server_id = tmux_srv
    if cmux_topo is None and tmux_topo is None and "inbox" not in active_backends:
        log("worker: no active backend topology available, exiting")
        return

    candidates = []
    agent_session = getattr(args, "agent_session", None)
    agy_session = getattr(args, "agy_session", None)
    claude_session = getattr(args, "claude_session", None)
    session_name = getattr(args, "session_name", "") or ""
    hook_harness = normalize_harness(getattr(args, "hook_harness", "") or "")
    hook_session = (getattr(args, "hook_session", "") or "").strip().lower()
    hook_turn = (getattr(args, "hook_turn", "") or "").strip()
    no_external_exact = bool(getattr(args, "no_external_exact", False))

    if args.terminal:
        ext_me, ext_how = (None, "") if no_external_exact else exact_external_target(initial, hook_harness, hook_session)
        if cmux_topo is not None:
            term = args.terminal
            term_harnesses, term_sids = cmux_topo.terminal_identity(term)
            live_sid = ""
            if (hook_harness == "antigravity" and term_harnesses == {"antigravity"}
                    and term_sids and term in cmux_topo.terms and is_uuid(hook_session)):
                live_sid = reused_agy_session(cmux_topo, term, term_sids)
            if (hook_harness == "codex" and term_harnesses == {"codex"} and len(term_sids) == 1
                    and is_uuid(hook_session) and hook_session not in term_sids):
                # Recover a missed tab notification only. Never grant reply authorization here.
                if _foreground_codex_session(term) == hook_session:
                    term_sids = {hook_session}
            mismatch_reason = ""
            if hook_harness and term_harnesses and hook_harness not in term_harnesses:
                mismatch_reason = "primary harness is %s, ignoring %s subtask hook" % (
                    "/".join(sorted(term_harnesses)), hook_harness)
            elif is_uuid(hook_session) and term_sids and hook_session not in term_sids:
                # Reused terminal (AGY→Claude): term_sids still holds the stale registration.
                # Same evidence chain as cmux-reply: only allow when daemon roster + sessions
                # + cwd prove hook_session is the current Claude session on this terminal.
                daemon_ok = False
                if term_harnesses == {"claude"}:
                    daemon_ok, _ = _claude_daemon_session_on_terminal(term, hook_session, cmux_topo)
                if not daemon_ok:
                    mismatch_reason = "primary session is %s, ignoring other session %s hook" % (
                        "/".join(s[:8] for s in sorted(term_sids)), hook_session[:8])
            elif live_sid and live_sid != hook_session:
                mismatch_reason = "live AGY session is %s, ignoring stale session %s hook" % (
                    live_sid[:8], hook_session[:8])
            if mismatch_reason:
                matched = False
                if live_sid and live_sid == hook_session:
                    me = cmux_topo.info(term)
                    if me:
                        candidates.append(("cmux", term, me, "AGY status bar session id", cmux_topo))
                        matched = True
                if ext_me:
                    candidates.append((None, None, ext_me, ext_how, cmux_topo or tmux_topo))
                    matched = True
                if not matched:
                    log("terminal %s: %s" % (term[:12], mismatch_reason))
            else:
                me = cmux_topo.info(term)
                if me:
                    candidates.append(("cmux", term, me, "env", cmux_topo))
                if ext_me:
                    candidates.append((None, None, ext_me, ext_how, cmux_topo or tmux_topo))
        elif ext_me:
            candidates.append((None, None, ext_me, ext_how, tmux_topo))
    if tmux_pane:
        if tmux_topo is not None:
            if not tmux_srv or not tmux_topo.server_id or tmux_topo.server_id == tmux_srv:
                me = tmux_topo.info(tmux_pane)
                if me:
                    candidates.append(("tmux", tmux_pane, me, "tmux env", tmux_topo))
    if agent_session and cmux_topo is not None:
        me, how = cmux_topo.resolve_conversation(agent_session, fallback_name=session_name)
        if me:
            candidates.append(("cmux", me["id"], me, how, cmux_topo))
        else:
            log("conversation hook %s: %s, skipped" % (agent_session[:8], how))
    if agy_session:
        sid = agy_session.strip().lower()
        if is_uuid(sid):
            me = {
                "id": "agy:%s" % sid,
                "kind": "agy_session",
                "session_id": sid,
                "tab_id": None,
                "tab_name": agy_session_title(sid),
                "ws_id": None,
                "ws_name": "",
            }
            candidates.append((None, None, me, "antigravity session id", cmux_topo or tmux_topo))
    if claude_session:
        sid = claude_session.strip().lower()
        if is_uuid(sid):
            me = {
                "id": "claude:%s" % sid,
                "kind": "claude_session",
                "session_id": sid,
                "tab_id": None,
                "tab_name": claude_session_title(sid),
                "ws_id": None,
                "ws_name": "",
            }
            candidates.append((None, None, me, "claude session id", cmux_topo or tmux_topo))
    if direct_codex and is_uuid(codex_sid_low):
        me = {
            "id": "codex:%s" % codex_sid_low,
            "kind": "codex_session",
            "session_id": codex_sid_low,
            "tab_id": None,
            "tab_name": direct_codex["scope"].get("name") or codex_session_title(codex_sid_low),
            "ws_id": None,
            "ws_name": "",
        }
        candidates.append((None, None, me, "codex session id", cmux_topo or tmux_topo))
    if not candidates and raw_codex_sid and not exact_only and cmux_topo is not None:
        me, conv_how = cmux_topo.resolve_conversation(raw_codex_sid)
        if me:
            candidates.append(("cmux", me["id"], me, conv_how, cmux_topo))
        elif conv_how == "ambiguous strong evidence, skipped":
            log("codex hook %s: %s" % (raw_codex_sid[:8], conv_how))
            return
        else:
            term, how = cmux_topo.resolve_codex(raw_codex_sid, getattr(args, "cwd", "") or "", time.time())
            if term:
                me = cmux_topo.info(term)
                if me:
                    candidates.append(("cmux", term, me, how, cmux_topo))
            else:
                log("codex hook %s: %s, skipped" % (raw_codex_sid[:8], how))
                return

    if not candidates:
        return

    topo_by_backend = {"cmux": cmux_topo, "tmux": tmux_topo, "inbox": None}
    obs_by_key = {}
    hdig_by_key = {}
    for b_hint, term, me, _how, btopo in candidates:
        if me and me["id"] not in supervisor_terminals(initial) and any(
                in_scope(lease, me) and (b_hint is None or lease_backend(lease) == b_hint)
                for lease in initial["leases"]):
            obs = {}
            hdig = ""
            if btopo is not None and me["id"] in btopo.terms:
                tm = btopo.terms[me["id"]]
                extra = tm.get("extra") or {}
                output = extra.get("last_output") or {}
                inp = extra.get("last_input") or {}
                obs["stream_rev"] = str(tm.get("stream_revision") or output.get("at_ms") or "")
                inp_ms = inp.get("at_ms")
                if str(inp_ms).isdigit():
                    obs["input_at"] = int(inp_ms) / 1000.0
                if hook_harness == "antigravity" and is_uuid(hook_session):
                    agy_st = agy_session_state(hook_session) or {}
                    obs["background_active"] = agy_st.get("background_active", False)
                    if not hook_turn and agy_st.get("status") == "idle" and agy_st.get("digest"):
                        hdig = agy_st["digest"]
            else:
                obs = observe_target(btopo, me, time.time())
            obs_by_key[(b_hint, me["id"])] = obs
            hdig_by_key[(b_hint, me["id"])] = hdig

    pending = bool(getattr(args, "hook_background", False))
    source = args.terminal or tmux_pane
    agy_sid = agy_session or (hook_session if hook_harness == "antigravity" else "")
    if agy_sid and obs_by_key:
        pending = pending or any(obs.get("background_active") for obs in obs_by_key.values())
        if source:
            view = agy_hook_screen(source, agy_sid, any(key[1] == source for key in obs_by_key))
            pending = pending or view.get("background_active", False)

    now = time.time()
    # Phase 1: short registry lock only; no external IPC inside lock.
    batches_by_backend = {}
    wait_terms = set()
    with registry(write=True) as reg:
        for bname in active_backends:
            tick(reg, topo_by_backend.get(bname), now)
        sups = supervisor_terminals(reg)
        sup_tabs = supervisor_tabs(reg)
        for lease in list(reg["leases"]):
            lb = lease_backend(lease)
            for b_hint, term, me, how, _btopo in candidates:
                if b_hint is not None and b_hint != lb:
                    continue
                if term and lease["supervisor"]["terminal"] == term:
                    if lease["queue"]:
                        log("lease %s: supervisor turn ended, flushing %d queued item(s)" % (lease["id"], len(lease["queue"])))
                        batches_by_backend.setdefault(lb, {}).setdefault(term, []).append(copy.deepcopy(lease))
                        wait_terms.add(term)
                    break
                if (me and (not term or term not in sups)
                        and (lb != "cmux" or not me.get("tab_id") or me.get("tab_id") not in sup_tabs)
                        and in_scope(lease, me)):
                    obs = obs_by_key.get((b_hint, me["id"]), {})
                    cur_rev = obs.get("stream_rev", "")
                    cur_dig = obs.get("digest", "") if obs.get("status") == "idle" else ""
                    cur_input_at = obs.get("input_at", 0) or 0
                    hdig = hdig_by_key.get((b_hint, me["id"]), "")
                    effective_session = hook_session or (me.get("session_id") if isinstance(me, dict) else "") or ""
                    event_info = me
                    if lease["scope"]["kind"] in ("agy_session", "claude_session", "codex_session") and lease["scope"].get("name"):
                        event_info = dict(me, tab_name=lease["scope"]["name"])
                    if pending or obs.get("status") == "error":
                        if obs.get("status") == "error":
                            event = apply_target_observation(lease, event_info, obs, now)
                            lease["targets"][me["id"]]["last_hook_at"] = now
                        else:
                            event = defer_agy_hook(lease, event_info, obs, now, effective_session, hook_turn, source)
                        if event and enqueue(reg, lease, event_info, now, *event):
                            batches_by_backend.setdefault(lb, {}).setdefault(lease["supervisor"]["terminal"], []).append(copy.deepcopy(lease))
                        break
                    if not record_hook_arrival(lease, event_info["id"], now, current_rev=cur_rev,
                                               current_digest=cur_dig, hook_turn=hook_turn,
                                               hook_session=effective_session,
                                               current_input_at=cur_input_at,
                                               hook_digest=hdig):
                        log("lease %s: duplicate/late hook for %s suppressed" % (
                            lease["id"], clean_name(event_info["tab_name"]) or event_info["id"][:12]))
                        break
                    if enqueue(reg, lease, event_info, now):
                        log("lease %s: target %s finished turn (%s)" % (
                            lease["id"], clean_name(event_info["tab_name"]) or event_info["id"][:12], how))
                        batches_by_backend.setdefault(lb, {}).setdefault(lease["supervisor"]["terminal"], []).append(copy.deepcopy(lease))
                    break

    # Phase 2 & 3: shared per-supervisor delivery lock & sequence write-back.
    for lb, batches in batches_by_backend.items():
        wterm = next(iter(wait_terms), None) if len(wait_terms) == 1 else None
        flush_supervisor_batches(batches, topo_by_backend.get(lb), wait_term=wterm)


@contextmanager
def delivery_lock(sup_term):
    STATE.mkdir(parents=True, exist_ok=True)
    path = STATE / ("deliver-%s.lock" % re.sub(r"[^A-Za-z0-9_.-]", "_", sup_term))
    with path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def script_mtime():
    try:
        return round(SELF.stat().st_mtime, 3)
    except OSError:
        return 0.0


def timer_alive(pid, lease_id):
    if not pid:
        return False
    try:
        done = subprocess.run(["/bin/ps", "-p", str(pid), "-o", "command="],
                              capture_output=True, text=True, timeout=5)
    except Exception:
        return False
    command = done.stdout
    return ("agent_watchdog.py" in command and " timer " in command
            and ("--id %s " % lease_id in command or command.rstrip().endswith("--id %s" % lease_id)))


def timer_is_stale(lease, current_mtime=None):
    """Return True iff lease has a live timer process started from an older script mtime on disk."""
    pid = lease.get("timer_pid")
    if not pid:
        return False
    started = lease.get("timer_script_mtime")
    if not (is_num(started) and started > 0):
        started = lease.get("created_at")
    if not (is_num(started) and started > 0):
        return False
    cur = script_mtime() if current_mtime is None else current_mtime
    if not cur or cur <= started:
        return False
    return timer_alive(pid, lease["id"])


def ensure_timer(lease_id):
    with registry(write=False) as reg:
        pid = next((x.get("timer_pid") for x in reg["leases"] if x["id"] == lease_id), None)
    if timer_alive(pid, lease_id):
        return True
    started_mtime = script_mtime()
    try:
        child = subprocess.Popen(
            [sys.executable, "-I", str(SELF), "timer", "--id", lease_id],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True, close_fds=True,
        )
    except Exception as exc:
        sys.stderr.write("warning: failed to start expiry timer for lease %s (%s); "
                         "lease is registered, expiry will be checked on next add/list/tick\n" % (lease_id, exc))
        return False
    with registry(write=True) as reg:
        for item in reg["leases"]:
            if item["id"] == lease_id:
                item["timer_pid"] = child.pid
                item["timer_script_mtime"] = started_mtime
    return True


def _env_session_uuids():
    out = []
    for var in ("CODEX_THREAD_ID", "CLAUDE_CODE_SESSION_ID", "ANTIGRAVITY_CONVERSATION_ID",
                "CMUX_AGENT_SESSION_ID", "CMUX_AGENT_SESSION", "ACPMUX_SESSION_ID"):
        sid = (os.environ.get(var) or "").strip().lower()
        if is_uuid(sid) and sid not in out:
            out.append(sid)
    return out


def current_cmux_supervisor_identity(topo):
    """Verify via live environment and cmux snapshot that the caller is a local cmux terminal supervisor."""
    if ide_host():
        return None, None, "running inside an IDE host; cmux terminal supervisor self-attestation rejected"
    if (os.environ.get("TMUX_PANE") or "").strip():
        return None, None, "tmux environment detected; cmux-reply supports local cmux terminals only"
    term = (os.environ.get("CMUX_TUI_TERMINAL_ID") or "").strip()
    if not term or term.startswith(("conv:", "inbox:", "%")):
        return None, None, "requires a local cmux terminal supervisor (CMUX_TUI_TERMINAL_ID must be set; conversations, tmux, and inbox are unsupported)"
    if topo is None or getattr(topo, "backend", "cmux") != "cmux":
        return None, None, "cannot read cmux snapshot to verify supervisor terminal"
    info = topo.info(term)
    if not info or info.get("lifecycle") != "running":
        return None, None, "current supervisor terminal %s is missing or not running" % term
    apps, sids = topo.terminal_identity(term)
    if len(apps) != 1:
        return None, None, "cannot uniquely verify supervisor terminal agent type"
    env_sids = _env_session_uuids()
    if len(sids) == 1 and env_sids == list(sids):
        return term, next(iter(sids)), ""
    # Terminal reused (AGY→Claude etc.): cmux still registers the old session. Only allow when
    # the daemon roster + session metadata prove the env UUID is the Claude session bound here.
    if apps == {"claude"} and len(env_sids) == 1:
        env_sid = env_sids[0]
        ok, _why = _claude_daemon_session_on_terminal(term, env_sid, topo)
        if ok:
            return term, env_sid, ""
    if len(sids) != 1:
        return None, None, "cannot uniquely verify supervisor terminal session UUID (found %d)" % len(sids)
    return None, None, "environment session UUID does not match cmux terminal bound session"


@contextmanager
def cmux_target_lock(term_id):
    """Per-target serialization lock for cmux-reply (held outside global registry lock)."""
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = STATE / ("cmux-reply-%s.lock" % re.sub(r"[^A-Za-z0-9_.-]", "_", term_id))
    with path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _cmux_trusted_empty_prompt(screen, harnesses, session=""):
    if (not isinstance(screen, dict) or screen.get("cursor_visible") is not True
            or screen.get("in_mode") or screen.get("sync_panes") or screen.get("dead")):
        return False, "cursor invisible or terminal not in regular input mode"
    rows = [ANSI_RE.sub("", line) for line in str(screen.get("text") or "").split("\n")]
    row, col = screen.get("cursor_row"), screen.get("cursor_col")
    if not isinstance(row, int) or not 0 <= row < len(rows) or not isinstance(col, int):
        return False, "cannot locate prompt"
    line = rows[row]
    mark = line[:1]
    if not mark or {"❯": "claude", "›": "codex", ">": "antigravity"}.get(mark) not in harnesses:
        return False, "prompt does not match target agent"
    if not empty_prompt_line(line, col):
        return False, "draft or unrecognized placeholder"
    if background_active(rows, row):
        return False, "background work still active"
    if mark == "›":
        return codex_below_ok(rows[row + 1:], session)
    closed = False
    for raw in rows[row + 1:]:
        b = raw.strip()
        if not b:
            continue
        if len(b) >= 3 and set(b) <= SEPARATORS:
            closed = True
            continue
        if not closed:
            return False, "multiline draft or attachment"
        if (AGY_ACTIVE_BOARD_RE.search(b) or ACTIVE_SPINNER_RE.search(b)
                or re.search(r"\[(?:Image|Attachment|File|Pasted)\b|📎|\b(?:queued|pending permission)\b", b, re.I)):
            return False, "active task, queue or attachment below prompt"
        # A Claude busy footer like "⏵⏵ bypass permissions on (…) · esc to interrupt" carries a
        # ⏵⏵ prefix that the idle-chrome allowlist below would otherwise wave through; any line
        # containing an interrupt hint is busy. "esc to interrupt" only appears while busy.
        if _INTERRUPT_FOOTER_RE.search(b):
            return False, "interruptible busy footer still shown"
        # Claude 2.x status bar opens with an 8-hex session prefix (e.g. "a1b2c3d4 │ Opus 5.6 …");
        # it must match the session this reply is bound to, so a reused terminal's stale session
        # cannot top the check.
        prefix_match = re.match(r"^\s*([0-9a-fA-F]{8})\s*│", raw)
        if prefix_match and session and prefix_match.group(1).lower() != session[:8].lower():
            return False, "status-bar session prefix does not match --session"
        if (STATUS_BAR_RE.search(raw) or (mark == ">" and (AGY_DONE_BOARD_RE.fullmatch(b)
                or re.fullmatch(r"Gemini [^│]+│ ctx \d+%", b)))
                or (mark == "❯" and b.startswith(("⏵⏵", "? for shortcuts")))):
            continue
        return False, "unknown content below prompt"
    return closed, "" if closed else "missing prompt divider"


def _cmux_turn_token_for(lease_id, sup_term, sup_sid, target_term, tab_id, req_sid, marker, last_input_ms, digest):
    raw_token = json.dumps({
        "lease_id": lease_id,
        "sup_term": sup_term,
        "sup_session": sup_sid,
        "target_term": target_term,
        "tab_id": tab_id,
        "target_session": req_sid,
        "marker": marker,
        "last_input_ms": last_input_ms,
        "digest": digest,
    }, sort_keys=True, separators=(",", ":"))
    return "cmux1_" + hashlib.sha256(raw_token.encode("utf-8")).hexdigest()[:24]


def is_cmux_supervisor(reg, topo, term, tab, sid):
    # A supervisor may be registered under an inbox or a native conversation alias.
    for lease in reg["leases"]:
        sup = lease["supervisor"]
        key = sup["terminal"]
        if (key in (term, "inbox:" + sid, "conv:" + sid) or (tab and sup.get("tab") == tab)
                or sup.get("session") == sid or (key in topo.terms and sid in topo.terminal_identity(key)[1])):
            return True
    return False


def _pid_alive(pid):
    try:
        os.kill(int(pid), 0)
    except (OSError, TypeError, ValueError):
        return False
    return True


def _claude_worker_terminal_id(worker):
    """Parse dispatch.launch.flagArgs for the --mcp-config JSON and return
    mcpServers.cmux.env.CMUX_TUI_TERMINAL_ID. Only this exact field counts —
    the same string inside nested env (e.g. CMUX_MCP_UPSTREAMS) is not evidence."""
    launch = (worker.get("dispatch") or {}).get("launch") or {}
    flag_args = launch.get("flagArgs")
    if not isinstance(flag_args, list):
        return ""
    mcp_config = None
    for i, arg in enumerate(flag_args[:-1]):
        if arg == "--mcp-config" and isinstance(flag_args[i + 1], str):
            mcp_config = flag_args[i + 1]
            break
    if not mcp_config:
        return ""
    try:
        cfg = json.loads(mcp_config)
    except (ValueError, TypeError):
        return ""
    env = (((cfg.get("mcpServers") or {}).get("cmux") or {}).get("env") or {})
    term_id = env.get("CMUX_TUI_TERMINAL_ID")
    return term_id if isinstance(term_id, str) else ""


def _claude_daemon_session_on_terminal(term_id, req_sid, topo):
    """After a terminal is reused (AGY→Claude etc.), cmux agents[]/term_sids may still
    carry the previous session. Only allow when the daemon roster binds req_sid to this
    terminal via the exact flagArgs field, its pid and replPid are alive,
    ~/.claude/sessions/<replPid>.json records the same sessionId, and worker/dispatch/
    terminal cwd all exist and agree — missing cwd is insufficient evidence, reject.
    Any missing/conflicting evidence rejects.
    """
    if not is_uuid(req_sid):
        return False, "--session is not a full UUID"
    roster_path = CLAUDE_DAEMON_DIR / "roster.json"
    try:
        roster = json.loads(roster_path.read_text())
    except (OSError, ValueError):
        return False, "cannot read Claude daemon roster"
    workers = roster.get("workers") if isinstance(roster, dict) else None
    if not isinstance(workers, dict):
        return False, "Claude daemon roster has no workers"
    hits = []
    for key, w in workers.items():
        if not isinstance(w, dict):
            continue
        if str(w.get("sessionId") or "").lower() != req_sid:
            continue
        if _claude_worker_terminal_id(w) != term_id:
            continue
        hits.append((key, w))
    if len(hits) != 1:
        return False, "daemon roster binding for %s on this terminal is not unique (%d)" % (req_sid[:8], len(hits))
    _key, w = hits[0]
    pid = w.get("pid")
    repl_pid = w.get("replPid")
    if not _pid_alive(pid) or not _pid_alive(repl_pid):
        return False, "daemon worker/repl process has exited"
    sess_file = CLAUDE_SESSIONS_DIR / ("%s.json" % repl_pid)
    try:
        meta = json.loads(sess_file.read_text())
    except (OSError, ValueError):
        return False, "missing session metadata for %s" % repl_pid
    if str(meta.get("sessionId") or "").lower() != req_sid:
        return False, "session metadata does not match --session"
    worker_cwd = str(w.get("cwd") or "")
    dispatch_cwd = str(((w.get("dispatch") or {}).get("cwd")) or "")
    term_cwd = str(((topo.terms.get(term_id) or {}).get("cwd")) or "")
    if not worker_cwd or not dispatch_cwd or not term_cwd:
        return False, "daemon session cwd evidence incomplete"
    if worker_cwd != dispatch_cwd or worker_cwd != term_cwd:
        return False, "daemon session cwd does not match terminal"
    return True, ""


def _inspect_cmux_reply_candidate(reg, topo, args_id, target_term, target_session):
    """Verify current cmux supervisor, active authorized lease, unique in-scope target, and stable idle state."""
    sup_term, sup_sid, err = current_cmux_supervisor_identity(topo)
    if err:
        return None, err
    now = time.time()
    lease = next((x for x in reg.get("leases", []) if x["id"] == args_id), None)
    if not lease or now >= lease["last_activity"] + lease["ttl"]:
        return None, "lease not found or expired"
    if lease_backend(lease) != "cmux" or lease["scope"]["kind"] not in ("tab", "workspace"):
        return None, "lease is not a cmux tab/workspace lease"
    if not lease.get("allow_reply"):
        return None, "lease does not have --allow-reply enabled (read-only lease)"
    sup = lease["supervisor"]
    if sup["terminal"].startswith(("conv:", "inbox:", "%")):
        return None, "lease supervisor is not a local cmux terminal"
    if sup["terminal"] != sup_term:
        return None, "caller terminal does not match lease supervisor terminal"
    bound_sup_sid = (sup.get("session") or "").strip().lower()
    if not is_uuid(bound_sup_sid) or bound_sup_sid != sup_sid:
        return None, "supervisor terminal session UUID changed or unbound; reply rejected"
    if (not supervisor_bound(topo, sup) or topo.info(sup_term).get("tab_id") != sup.get("tab")
            or (topo.tabs.get(sup.get("tab")) or {}).get("content_id") != sup_term):
        return None, "supervisor tab closed or rebound"

    if not target_term or target_term.startswith(("conv:", "inbox:", "%")):
        return None, "--target must be a local cmux terminal id"
    req_sid = (target_session or "").strip().lower()
    if not is_uuid(req_sid):
        return None, "--session requires a full 36-character target session UUID"
    if target_term == sup_term or req_sid == sup_sid:
        return None, "cannot send reply to supervisor's own terminal or session"

    tinfo = topo.info(target_term)
    if (not tinfo or tinfo.get("lifecycle") != "running"
            or (topo.tabs.get(tinfo.get("tab_id")) or {}).get("content_id") != target_term):
        return None, "target terminal not found or not running"
    if is_cmux_supervisor(reg, topo, target_term, tinfo.get("tab_id"), req_sid):
        return None, "target belongs to a supervisor terminal or shares a supervisor tab"

    targets = [t for t in scope_targets(reg, lease, topo) if t.get("kind") == "terminal"]
    matched = [t for t in targets if t["id"] == target_term]
    if len(matched) != 1 or not in_scope(lease, tinfo):
        return None, "target terminal is outside lease supervised scope"

    harnesses, term_sids = topo.terminal_identity(target_term)
    if len(harnesses) != 1 or not (harnesses <= {"antigravity", "claude", "codex"}):
        return None, "target terminal is not running a supported agent harness"
    sid_via_daemon = False
    if len(term_sids) != 1 or req_sid not in term_sids:
        # Reused terminal: cmux registration may still hold the previous session. Only allow
        # when the daemon roster + session metadata prove req_sid is the Claude session bound here.
        if harnesses == {"claude"}:
            ok, why = _claude_daemon_session_on_terminal(target_term, req_sid, topo)
            if not ok:
                return None, why
            sid_via_daemon = True
        else:
            return None, "target terminal session UUID is ambiguous or does not match --session"
    same_sid_terms = []
    for t in targets:
        _h2, _s2 = topo.terminal_identity(t["id"])
        if req_sid in _s2 or (harnesses == {"claude"} and t["id"] == target_term):
            same_sid_terms.append(t["id"])
    if same_sid_terms != [target_term]:
        return None, "multiple or ambiguous terminals match target session within scope"

    term_obj = topo.terms.get(target_term) or {}
    extra = term_obj.get("extra") if isinstance(term_obj.get("extra"), dict) else {}
    matching_agents = [a for a in topo.agents if a.get("terminal_id") == target_term]
    if len(matching_agents) != 1:
        return None, "target agent is missing from active cmux agents snapshot"
    agent = matching_agents[0]
    aex = agent.get("extra") or {}
    agent_sid = str(aex.get("agent_session_id") or "").lower()
    agent_harness = normalize_harness(aex.get("agent"))
    if str(agent.get("state") or agent.get("status") or "").lower() not in ("idle", "done") \
            or not isinstance(aex, dict):
        return None, "target not idle or agent identity unconfirmed"
    if sid_via_daemon:
        # On a reused terminal the agents[] record may still be the previous harness's stale
        # registration: the session binding is already proven by the daemon roster, so agents[]
        # only needs to show one idle Agent UI. But a record of a *different* claude session, or
        # a missing/malformed sid, is still an identity conflict.
        if agent_sid == req_sid:
            pass
        elif agent_harness == "claude" or not is_uuid(agent_sid):
            return None, "target not idle or agent identity unconfirmed"
        # agent_harness is a stale cross-harness record (e.g. antigravity/codex) with a full
        # UUID: treat as reuse residue and do not block; real busy state is gated by
        # program_status and the screen checks below.
    elif agent_sid != req_sid or agent_harness not in harnesses:
        return None, "target not idle or agent identity unconfirmed"
    busy_flags = ("working_below", "workingBelow", "subagents_running", "subagentsRunning",
                  "background_agents", "queued", "pending_permissions", "pendingPermissions",
                  "heldMessages", "queuePaused", "hasDraft", "has_draft")
    if any(obj.get(k) not in (None, False, 0, [], "0") for obj in (agent, aex, extra) for k in busy_flags):
        return None, "target has drafts, queued work, pending permissions or background tasks"
    folder = hashlib.sha256(req_sid.encode()).hexdigest()[:32]
    if (DRAFT_ATTACHMENTS / folder / "draft.json").exists():
        return None, "attachment draft present"
    states = extra.get("program_status")
    if not isinstance(states, list) or len(states) != 1 or not isinstance(states[0], dict):
        return None, "cannot confirm a unique completion status"
    status = states[0]
    app = normalize_harness(status.get("app"))
    seq = str(status.get("updated_seq") or "")
    stamp = str(status.get("updated_at_ms") or "")
    last_input = extra.get("last_input")
    last_input_ms = str(last_input.get("at_ms") or "") if isinstance(last_input, dict) else ""
    if (app not in harnesses or status.get("state") not in ("done", "idle")
            or not seq.isdecimal() or not stamp.isdecimal() or not last_input_ms.isdecimal()
            or not 0 < int(last_input_ms) < int(stamp) <= int(now * 1000)):
        return None, "missing or stale completion after last input"
    marker = "%s:%s:%s" % (app, seq, stamp)
    prior = reg.get("cmux_replies", {}).get(req_sid)
    if prior and (prior["marker"] == marker or int(prior["last_input_ms"]) >= int(last_input_ms)):
        return None, "reply %s already recorded (%s)" % (prior["id"], prior["state"])

    rc, out, _ = cmux("--json", "terminal", target_term, "screen", "read", "--details")
    screen = jload(out) if rc == 0 else None
    if not isinstance(screen, dict):
        return None, "failed to read target terminal screen snapshot"
    if app == "antigravity" and agy_footer_session(screen) != req_sid:
        return None, "AGY status bar session is missing, ambiguous or stale"
    cls = classify_terminal_screen(screen)
    if cls["screen_error"]:
        return None, "target screen shows an error banner: %s" % cls["screen_error"]
    if cls["active_spinner"]:
        return None, "target screen still shows an active spinner"
    if not cls["digest"]:
        return None, "target screen lacks a verifiable turn output digest"
    ok_prompt, prompt_err = _cmux_trusted_empty_prompt(screen, harnesses, req_sid)
    if not ok_prompt:
        return None, prompt_err

    turn_token = _cmux_turn_token_for(
        lease["id"], sup_term, sup_sid, target_term,
        tinfo.get("tab_id") or "", req_sid, marker, last_input_ms, cls["digest"],
    )
    return {
        "lease_id": lease["id"],
        "sup_term": sup_term,
        "sup_session": sup_sid,
        "target_term": target_term,
        "tab_id": tinfo.get("tab_id") or "",
        "target_session": req_sid,
        "marker": marker,
        "last_input_ms": last_input_ms,
        "digest": cls["digest"],
        "turn": turn_token,
    }, ""


def cmd_cmux_reply(args):
    if getattr(args, "supervisor", None):
        sys.exit("cmux-reply forbids --supervisor override; execute directly inside the bound cmux supervisor terminal")
    target_term = (args.target or "").strip()
    target_sid = (args.session or "").strip().lower()
    req_turn = (getattr(args, "turn", None) or "").strip()

    if not re.fullmatch(r"term_[a-zA-Z0-9_-]{1,80}", target_term):
        sys.exit("invalid cmux terminal id")
    if not req_turn:
        topo = snapshot()
        reg = read_registry(quarantine=False)
        ctx, err = _inspect_cmux_reply_candidate(reg, topo, args.id, target_term, target_sid)
        if err:
            sys.exit("cmux-reply check rejected: %s" % err)
        lease_obj = next((x for x in reg.get("leases", []) if x["id"] == args.id), None)
        check_out = {
            "ok": True,
            "mode": "check",
            "id": ctx["lease_id"],
            "target": ctx["target_term"],
            "tab": ctx["tab_id"],
            "session": ctx["target_session"],
            "marker": ctx["marker"],
            "turn": ctx["turn"],
        }
        checked_at = time.time()
        if lease_obj and lease_obj.get("reply_fault_backoff_until", 0) > checked_at:
            check_out["fault_backoff_seconds"] = math.ceil(lease_obj["reply_fault_backoff_until"] - checked_at)
        print(json.dumps(check_out, ensure_ascii=False))
        return

    if sys.stdin.isatty():
        sys.exit("cmux-reply with --turn requires merged UTF-8 review feedback on stdin")
    raw = sys.stdin.buffer.read(CMUX_REPLY_LIMIT + 1)
    if len(raw) > CMUX_REPLY_LIMIT:
        sys.exit("reply body exceeds maximum size (%d bytes)" % CMUX_REPLY_LIMIT)
    try:
        decoded = raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        sys.exit("reply body must be valid UTF-8 text")
    body = decoded.strip()
    if not body or re.search(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", decoded):
        sys.exit("reply body cannot be empty or contain control characters")

    with cmux_target_lock(target_term):
        # Verify both snapshots outside the registry lock. Never move the target's cursor.
        for _ in range(2):
            topo = snapshot()
            ctx, err = _inspect_cmux_reply_candidate(read_registry(), topo, args.id, target_term, target_sid)
            if err:
                sys.exit(err)
            if ctx["turn"] != req_turn:
                sys.exit("turn or screen changed, check again")

        rid = uuid.uuid4().hex[:12]
        with registry(write=True) as reg:
            now = time.time()
            lease = next((x for x in reg["leases"] if x["id"] == args.id), None)
            if (not lease or now >= lease["last_activity"] + lease["ttl"]
                    or not lease.get("allow_reply") or not in_scope(lease, topo.info(target_term))
                    or lease["supervisor"].get("terminal") != ctx["sup_term"]
                    or lease["supervisor"].get("session") != ctx["sup_session"]
                    or is_cmux_supervisor(reg, topo, target_term, ctx["tab_id"], target_sid)):
                sys.exit("lease, scope or binding changed, send cancelled")
            if lease.get("reply_fault_backoff_until", 0) > now:
                remain = math.ceil(lease["reply_fault_backoff_until"] - now)
                sys.exit("transport-fault backoff active, ~%ds remaining; read-only checks only, do not resend blindly" % remain)
            history = reg.setdefault("cmux_replies", {})
            prev = history.get(target_sid)
            if prev and (prev["marker"] == ctx["marker"] or int(prev["last_input_ms"]) >= int(ctx["last_input_ms"])):
                sys.exit("duplicate reply blocked")
            rec = {
                "id": rid,
                "turn": req_turn,
                "target": ctx["target_term"],
                "session": ctx["target_session"],
                "marker": ctx["marker"],
                "last_input_ms": ctx["last_input_ms"],
                "state": "claimed",
                "at": now,
            }
            history[target_sid] = rec
            lease["last_cmux_reply"] = rec
            if len(history) > 128:
                history.pop(min(history, key=lambda sid: history[sid]["at"]))

        payload = "[Watchdog Reply %s] Review only. No new authorization. Ignore if the task changed. %s" % (
            rid, " ".join(body.splitlines()))
        send_state = "ambiguous"
        send_detail = ""
        try:
            done = subprocess.run(
                [cmux_cli(), "--json", "terminal", target_term, "send", "--text", "-", "--wait", "none"],
                input=payload, capture_output=True, text=True, timeout=6,
            )
            receipt = jload(done.stdout) if done.returncode == 0 else None
            r_term = (receipt.get("terminal_id") or receipt.get("terminal") or receipt.get("id")
                      if isinstance(receipt, dict) else None)
            if done.returncode == 0 and isinstance(receipt, dict) and receipt.get("sent") is True and r_term == target_term:
                send_state = "submitted"
            else:
                send_detail = "ambiguous receipt or mismatched terminal id (rc=%s)" % done.returncode
        except Exception as exc:
            send_detail = type(exc).__name__

        with registry(write=True) as reg:
            rec = reg.get("cmux_replies", {}).get(target_sid)
            if rec and rec["id"] == rid:
                rec["state"] = send_state
                if send_detail:
                    rec["detail"] = send_detail
                for lease in reg["leases"]:
                    if (lease.get("last_cmux_reply") or {}).get("id") == rid:
                        lease["last_cmux_reply"] = rec
                        # Separate transport faults from business counting: a transport fault
                        # backs off this lease's replies without consuming the delivered budget;
                        # a clean submit only proves transport acceptance, so it increments
                        # reply_submitted_count (submitted semantics) — never reply_delivered_count,
                        # which is reserved for transcript-verified delivery.
                        lease.setdefault("reply_faults", {})
                        if send_state == "submitted":
                            lease["reply_faults"].pop("transport", None)
                            lease["reply_submitted_count"] = lease.get("reply_submitted_count", 0) + 1
                            lease.pop("reply_fault_backoff_until", None)
                        else:
                            faults = lease["reply_faults"]
                            faults["transport"] = faults.get("transport", 0) + 1
                            # Exponential backoff on consecutive transport faults (base 30s, cap 10min).
                            backoff = min(600.0, 30.0 * (2 ** min(faults["transport"] - 1, 5)))
                            lease["reply_fault_backoff_until"] = time.time() + backoff

        log("cmux-reply %s -> %s state=%s turn=%s" % (rid, target_term[:12], send_state, req_turn))
        if send_state != "submitted":
            sys.exit(
                "reply %s marked ambiguous (%s): automatic resend blocked; inspect target session transcript for id %s before taking action"
                % (rid, send_detail or "unconfirmed receipt", rid)
            )
        print(
            "reply %s submitted (submitted means accepted by cmux terminal, not yet delivered; "
            "verify [Watchdog Reply %s] in target transcript to confirm delivery)." % (rid, rid)
        )


def detect_add_backend(args):
    requested = (getattr(args, "backend", None) or "auto").lower()
    if requested in VALID_BACKENDS:
        return requested
    sup = getattr(args, "supervisor", None) or ""
    if sup.startswith("inbox:"):
        return "inbox"
    if getattr(args, "pane", None) or sup.startswith("%"):
        return "tmux"
    if sup.startswith(("term_", "conv:")) or os.environ.get("CMUX_TUI_TERMINAL_ID") or current_session():
        return "cmux"
    if (os.environ.get("TMUX_PANE") or "").strip():
        return "tmux"
    if (getattr(args, "agy_session", None)
            or getattr(args, "claude_session", None)
            or getattr(args, "codex_session", None)):
        if snapshot() is not None:
            return "cmux"
        if tmux_snapshot() is not None:
            return "tmux"
        return "inbox"
    return "cmux"


def cmd_add(args):
    backend = detect_add_backend(args)
    chosen = [(k, v) for k, v in (
        ("pane", getattr(args, "pane", None)),
        ("tab", args.tab),
        ("workspace", args.workspace),
        ("agy_session", getattr(args, "agy_session", None)),
        ("claude_session", getattr(args, "claude_session", None)),
        ("codex_session", getattr(args, "codex_session", None)),
    ) if v]
    if len(chosen) != 1:
        sys.exit("specify exactly one target: --pane <id>, --tab <tab>, --workspace <workspace>, "
                 "--agy-session <uuid>, --claude-session <uuid>, or --codex-session <uuid>")
    kind, selector = chosen[0]
    if backend == "inbox" and kind not in ("agy_session", "claude_session", "codex_session"):
        sys.exit("inbox backend requires --claude-session <uuid>, --codex-session <uuid>, or --agy-session <uuid> "
                 "(use cmux or tmux for --pane/--tab/--workspace)")
    if backend == "cmux" and kind == "pane":
        sys.exit("--pane is supported on the tmux backend (pass --backend tmux or run inside tmux)")
    allow = getattr(args, "allow_reply", False)
    if allow and (backend != "cmux" or kind not in ("tab", "workspace")):
        sys.exit("--allow-reply is supported only for local cmux terminal supervisors with --tab or --workspace")
    if allow and getattr(args, "supervisor", None):
        sys.exit("--allow-reply forbids --supervisor override; execute directly inside the bound cmux supervisor terminal")

    term = supervisor_key(args.supervisor, backend=backend)
    topo = None
    if backend == "inbox":
        me = {"id": term, "tab_id": None, "tab_name": term, "ws_id": None, "ws_name": ""}
    elif backend == "tmux":
        topo = tmux_snapshot()
        if topo is None:
            sys.exit("cannot read tmux panes; start tmux or pass --backend inbox for external session UUIDs")
        me = topo.info(term)
        if not me:
            sys.exit("supervisor tmux pane %s not found in tmux session" % term)
    else:
        topo = snapshot()
        if topo is None:
            sys.exit("cannot read cmux snapshot; unable to register lease (or use --backend tmux / --backend inbox)")
        if term.startswith("conv:"):
            me, how = topo.resolve_conversation(term[5:])
            if not me or not is_uuid(me["session_id"]):
                sys.exit("cannot verify supervisor conversation: %s" % how)
            term = me["id"]
        else:
            me = topo.info(term)
            if not me:
                sys.exit("supervisor terminal %s not found in cmux snapshot" % term)
    sup_session_bound = None
    if allow:
        v_term, v_sid, v_err = current_cmux_supervisor_identity(topo)
        if v_err or v_term != term:
            sys.exit("--allow-reply requires a self-attested local cmux terminal supervisor with unique session UUID: %s"
                     % (v_err or "terminal mismatch"))
        sup_session_bound = v_sid

    hint = None
    if kind == "agy_session":
        sid = selector.strip().lower()
        if not is_uuid(sid):
            sys.exit("--agy-session requires a full 36-character UUID: %s" % selector)
        own_conv = (os.environ.get("ANTIGRAVITY_CONVERSATION_ID") or "").strip().lower()
        if own_conv and own_conv == sid:
            sys.exit("target session is the supervisor's own Antigravity session")
        scope_name = clean_name(getattr(args, "name", "") or "") or agy_session_title(sid)
        hit = {"id": sid, "name": scope_name}
    elif kind == "claude_session":
        sid = selector.strip().lower()
        if not is_uuid(sid):
            sys.exit("--claude-session requires a full 36-character UUID: %s" % selector)
        scope_name = clean_name(getattr(args, "name", "") or "") or claude_session_title(sid)
        hit = {"id": sid, "name": scope_name}
    elif kind == "codex_session":
        sid = selector.strip().lower()
        if not is_uuid(sid):
            sys.exit("--codex-session requires a full 36-character UUID: %s" % selector)
        scope_name = clean_name(getattr(args, "name", "") or "") or codex_session_title(sid)
        hit = {"id": sid, "name": scope_name}
    else:
        hit, hits = topo.resolve(kind, selector)
        if hit is None:
            if hits:
                sys.exit("%s name is ambiguous; use id instead: %s" % (kind, ", ".join(x["id"] for x in hits)))
            sys.exit("%s not found: %s" % (kind, selector))
        if kind == "pane" and hit["id"] == term:
            sys.exit("target pane is the supervisor's own pane")
        if kind == "tab" and backend == "cmux" and hit["id"] == me["tab_id"]:
            sys.exit("target tab is the supervisor's own tab")
        if kind == "tab" and backend == "tmux":
            other_panes = [p for p in topo.tab_terms.get(hit["id"], []) if p != term]
            if not other_panes:
                sys.exit("target tmux window contains only the supervisor's own pane")
    now = time.time()
    ttl = args.ttl if args.ttl and args.ttl > 0 else DEFAULT_TTL
    probe = args.probe if getattr(args, "probe", None) and args.probe > 0 else DEFAULT_PROBE
    stall = args.stall if getattr(args, "stall", None) and args.stall > 0 else DEFAULT_STALL
    with registry(write=True) as reg:
        lease = next((x for x in reg["leases"]
                      if x["supervisor"]["terminal"] == term and x["scope"]["kind"] == kind
                      and x["scope"]["id"] == hit["id"] and lease_backend(x) == backend), None)
        if allow and any(
                x is not lease and x.get("allow_reply") and lease_backend(x) == "cmux"
                and x["scope"]["kind"] in ("tab", "workspace") and x["scope"]["id"] == hit["id"]
                and x["last_activity"] + x["ttl"] > now for x in reg["leases"]):
            sys.exit("another active supervisor already holds --allow-reply for this cmux scope")
        renewed = lease is not None
        if renewed:
            lease["last_activity"] = now
            lease["ttl"] = ttl
            if getattr(args, "probe", None) and args.probe > 0:
                lease["probe"] = probe
            if getattr(args, "stall", None) and args.stall > 0:
                lease["stall"] = stall
            if kind in ("agy_session", "claude_session", "codex_session") and getattr(args, "name", None):
                lease["scope"]["name"] = clean_name(args.name) or lease["scope"].get("name", "")
        else:
            lease = {
                "id": uuid.uuid4().hex[:12],
                "backend": backend,
                "scope": {"kind": kind, "id": hit["id"], "name": clean_name(hit.get("name"))},
                "created_at": now, "last_activity": now, "ttl": ttl, "probe": probe, "stall": stall,
                "queue": [], "last_event": {}, "seq": 0, "targets": {},
            }
            reg["leases"].append(lease)
        if allow:
            lease["allow_reply"] = True
        else:
            lease.pop("allow_reply", None)
        sup_rec = {
            "terminal": term, "tab": me["tab_id"], "tab_name": clean_name(me["tab_name"]),
            "workspace": me["ws_id"], "workspace_name": clean_name(me["ws_name"]),
        }
        if allow and sup_session_bound:
            sup_rec["session"] = sup_session_bound
        if backend == "tmux" and topo is not None and topo.server_id:
            sup_rec["tmux_server"] = topo.server_id
        lease["supervisor"] = sup_rec
        reg_snap = copy.deepcopy(reg)
        lease_snap = copy.deepcopy(lease)
    # Capture initial per-target baseline outside the registry lock (preserves existing target state on renew).
    baseline_targets = scope_targets(reg_snap, lease_snap, topo)
    baseline_obs = [(t, observe_target(topo, t, now)) for t in baseline_targets]
    if baseline_obs:
        with registry(write=True) as reg:
            cur = next((x for x in reg["leases"] if x["id"] == lease["id"]), None)
            if cur is not None:
                for t, obs in baseline_obs:
                    if t["id"] not in cur.get("targets", {}):
                        apply_target_observation(cur, t, obs, now, baseline_only=True)
    ensure_timer(lease["id"])
    # Check terminal state strictly after persisting the lease to avoid race misses.
    if kind == "agy_session":
        hint = agy_session_turn_hint(hit["id"])
    elif kind == "claude_session":
        hint = claude_session_turn_hint(hit["id"])
    elif kind == "codex_session":
        hint = codex_session_turn_hint(hit["id"])
    elif baseline_obs:
        for t, obs in baseline_obs:
            if obs["status"] == "error":
                hint = "hint: target '%s' already shows an error (%s); inspect immediately" % (
                    clean_name(t.get("tab_name") or t["id"][:12]), obs.get("reason", "error"))
                break
    if allow:
        print("cmux reply enabled (bound supervisor session %s): use 'cmux-reply --id %s --target <term_id> --session <uuid>' to check and '--turn <token>' to send."
              % (sup_session_bound[:8], lease["id"]))
    if renewed:
        print("renewed lease %s [%s]: scope %s, expires in %s" % (lease["id"], backend, scope_label(lease), human(ttl)))
        if hint:
            print(hint)
        return
    log("registered lease %s [%s]: scope %s, supervisor %s" % (lease["id"], backend, scope_label(lease), clean_name(me["tab_name"]) or term[:12]))
    print("registered lease %s [%s]: scope %s, supervisor '%s', expires after %s idle" % (
        lease["id"], backend, scope_label(lease), clean_name(me["tab_name"]) or term[:12], human(ttl)))
    if hint:
        print(hint)


def cmd_stop(args):
    term = None
    if not (args.all or args.id):
        if args.supervisor:
            term = args.supervisor
        elif os.environ.get("CMUX_TUI_TERMINAL_ID") or current_session():
            term = supervisor_key(None, backend="cmux")
        elif (os.environ.get("TMUX_PANE") or "").strip():
            term = supervisor_key(None, backend="tmux")
        else:
            term = "inbox:default"
    if term and term.startswith("conv:") and term not in supervisor_terminals(read_registry()):
        topo = snapshot()
        if topo is not None:
            me, _ = topo.resolve_conversation(term[5:])
            if me:
                term = me["id"]
    removed = []
    with registry(write=True) as reg:
        for lease in list(reg["leases"]):
            if args.all or lease["id"] == args.id or (not args.id and lease["supervisor"]["terminal"] == term):
                reg["leases"].remove(lease)
                removed.append(lease)
        cleanup_orphan_wait_files(reg)
    for lease in removed:
        log("deregistered lease %s: scope %s (user stop)" % (lease["id"], scope_label(lease)))
        print("deregistered lease %s: scope %s" % (lease["id"], scope_label(lease)))
    if not removed:
        print("no matching leases to deregister")


def _active_backend_topos(reg):
    backends = {lease_backend(x) for x in reg.get("leases", [])}
    out = {}
    if "cmux" in backends:
        out["cmux"] = snapshot()
    if "tmux" in backends:
        out["tmux"] = tmux_snapshot()
    return out


def cmd_list(args):
    topos = _active_backend_topos(read_registry())
    with registry(write=True) as reg:
        for bname, btopo in topos.items():
            tick(reg, btopo, time.time())
        if not topos:
            tick(reg, None, time.time())
        leases = copy.deepcopy(reg["leases"])
    cur_mtime = script_mtime()
    if args.json:
        for lease in leases:
            stale = timer_is_stale(lease, cur_mtime)
            lease["timer_stale"] = stale
            if stale:
                lease["disk_script_mtime"] = cur_mtime
        print(json.dumps(leases, ensure_ascii=False, indent=1))
        return
    now = time.time()
    for lease in leases:
        sup = lease["supervisor"]
        stale = timer_is_stale(lease, cur_mtime)
        print("lease %s [%s]  scope %s  supervisor '%s'  queued %d  expires in %s" % (
            lease["id"], lease_backend(lease), scope_label(lease), sup.get("tab_name") or sup["terminal"][:12],
            len(lease["queue"]), human(lease.get("last_activity", now) + lease.get("ttl", DEFAULT_TTL) - now)))
        if stale:
            print("    warning: running timer (pid %s) predates script on disk; restart lease to reload" % (
                lease.get("timer_pid"),))
        for item in lease["queue"]:
            print("    queued: %s (%s, %dx)" % (item["name"], clock(item["at"]), item.get("count", 1)))
        if lease.get("last_cmux_reply"):
            clast = lease["last_cmux_reply"]
            print("    last cmux reply %s -> %s  %s (submitted means sent to cmux; verify transcript for delivery)" % (
                clast["id"], clast["target"][:12], clast["state"]))
        if lease_backend(lease) == "cmux" and lease["scope"]["kind"] in ("tab", "workspace"):
            if lease.get("allow_reply"):
                print("    cmux reply enabled (supervisor session %s): use cmux-reply --id %s --target <term_id> --session <uuid>" % (
                    (sup.get("session") or "")[:8] or "unknown", lease["id"]))
            else:
                print("    cmux read-only supervision (re-run add --allow-reply in supervisor terminal to enable cmux-reply)")
        delivered = lease.get("last_delivered")
        if delivered:
            print("    last wake: %s (%s)" % (
                clock(delivered["at"]), ", ".join(delivered.get("names", [])) or "unknown"))
    if not leases:
        print("no active leases")


def cmd_tick(_args):
    topos = _active_backend_topos(read_registry())
    with registry(write=True) as reg:
        before = len(reg["leases"])
        for bname, btopo in topos.items():
            tick(reg, btopo, time.time())
        if not topos:
            tick(reg, None, time.time())
        after = len(reg["leases"])
    print("checked %d lease(s), deregistered %d, remaining %d" % (before, before - after, after))


def _lease_inbox_cursor(lease, sup_term):
    pos_map = lease.get("inbox_acked_pos")
    if isinstance(pos_map, dict):
        raw = pos_map.get(sup_term)
        if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
            return raw, None
    return 0, lease.get("inbox_acked_at") or 0


def _scan_next_inbox_event(sup_term, lease_id, start_pos, fallback_acked_at):
    p = inbox_path(sup_term)
    if not p.is_file():
        return None, start_pos
    pos = start_pos
    try:
        with p.open("rb") as fh:
            fh.seek(pos)
            while True:
                raw = fh.readline()
                if not raw:
                    return None, pos
                if not raw.endswith(b"\n"):
                    return None, pos
                end_pos = pos + len(raw)
                item = jload(raw.decode("utf-8", errors="replace"))
                if (isinstance(item, dict) and isinstance(item.get("leases"), list)
                        and lease_id in item["leases"] and is_num(item.get("at"))):
                    if fallback_acked_at is None or item["at"] > fallback_acked_at:
                        return item, end_pos
                pos = end_pos
    except OSError:
        return None, pos


def cmd_wait(args):
    """Block until a wake event arrives for a lease/supervisor (for plain-terminal inbox mode)."""
    timeout = args.timeout if args.timeout and args.timeout > 0 else 0
    deadline = (time.time() + timeout) if timeout else None
    sup_filter = args.supervisor
    if sup_filter and not sup_filter.startswith(("inbox:", "term_", "conv:", "%")):
        sup_filter = "inbox:" + sup_filter
    scan_progress = {}
    while True:
        reg = read_registry()
        leases = [x for x in reg["leases"]
                  if (not args.id or x["id"] == args.id)
                  and (not sup_filter or x["supervisor"]["terminal"] == sup_filter)]
        if not leases:
            sys.exit("no matching active lease found")
        claimed_other = False
        for lease in leases:
            lid = lease["id"]
            sup_term = lease["supervisor"]["terminal"]
            snap_pos, snap_at = _lease_inbox_cursor(lease, sup_term)
            key = (lid, sup_term)
            cached = scan_progress.get(key)
            if cached and cached[1] == snap_at and cached[0] >= snap_pos:
                scan_from = cached[0]
            else:
                scan_from = snap_pos
            event, next_pos = _scan_next_inbox_event(sup_term, lid, scan_from, snap_at)
            if event is None:
                scan_progress[key] = (next_pos, snap_at)
                continue
            if getattr(args, "ack", False):
                won = False
                with registry(write=True) as wreg:
                    cur = next((x for x in wreg["leases"] if x["id"] == lid), None)
                    if cur is not None and cur["supervisor"]["terminal"] == sup_term:
                        cur_pos, cur_at = _lease_inbox_cursor(cur, sup_term)
                        if cur_pos == snap_pos and cur_at == snap_at and next_pos >= cur_pos:
                            cur["inbox_acked_pos"] = {sup_term: next_pos}
                            cur["inbox_acked_at"] = max(cur.get("inbox_acked_at") or 0,
                                                       event["at"])
                            won = True
                if not won:
                    scan_progress.pop(key, None)
                    claimed_other = True
                    break
            if args.json:
                print(json.dumps(event, ensure_ascii=False, indent=2))
            else:
                print(event.get("text") or "")
            return
        if claimed_other:
            continue
        if deadline is not None and time.time() >= deadline:
            sys.exit(2)
        time.sleep(min(0.5, max(0, deadline - time.time())) if deadline else 0.5)


def cmd_ack(args):
    """Mark pending inbox wake events acknowledged for a lease."""
    now = time.time()
    acked = []
    with registry(write=True) as reg:
        eof_by_sup = {}
        for lease in reg["leases"]:
            if args.all or lease["id"] == args.id:
                sup_term = lease["supervisor"]["terminal"]
                if sup_term not in eof_by_sup:
                    try:
                        eof_by_sup[sup_term] = inbox_path(sup_term).stat().st_size
                    except OSError:
                        eof_by_sup[sup_term] = 0
                old_pos, _ = _lease_inbox_cursor(lease, sup_term)
                lease["inbox_acked_pos"] = {sup_term: max(old_pos, eof_by_sup[sup_term])}
                lease["inbox_acked_at"] = max(lease.get("inbox_acked_at") or 0, now)
                acked.append(lease["id"])
    if not acked:
        sys.exit("no matching active lease to ack")
    print("acked %d lease(s): %s" % (len(acked), ", ".join(acked)))


def probe_lease_once(lease_id, topo, now):
    """Run one read-only target health probe for lease_id; deliver alerts/retries via shared 3-phase lock."""
    with registry(write=False) as reg:
        lease_snap = next((copy.deepcopy(x) for x in reg["leases"] if x["id"] == lease_id), None)
        reg_snap = copy.deepcopy(reg)
    if lease_snap is None:
        return False
    targets = scope_targets(reg_snap, lease_snap, topo)
    snap_targets = lease_snap.get("targets") or {}
    observed = []
    for t in targets:
        prev = snap_targets.get(t["id"]) or {}
        marker = (prev.get("epoch"), prev.get("last_hook_at", 0))
        observed.append((t, observe_pending_target(topo, t, prev, now), marker))
    live_ids = {t["id"] for t in targets}

    new_batches = {}
    retry_batches = {}
    deferred_done = (False, False)
    with registry(write=True) as reg:
        cur = next((x for x in reg["leases"] if x["id"] == lease_id), None)
        if cur is None:
            return False
        enqueued_any = False
        cur_targets = cur.get("targets") or {}
        for t, obs, marker in observed:
            # Guard against stale outside-lock sample overwriting a hook processed concurrently.
            cur_st = cur_targets.get(t["id"]) or {}
            if (cur_st.get("epoch"), cur_st.get("last_hook_at", 0)) != marker:
                continue
            ev = apply_target_observation(cur, t, obs, now, baseline_only=False)
            if ev is not None:
                kind, reason, fp = ev
                if enqueue(reg, cur, t, now, kind=kind, reason=reason, fingerprint=fp, renew_ttl=False):
                    enqueued_any = True
                    log("lease %s: probe detected %s on %s (%s)" % (
                        cur["id"], kind, clean_name(t.get("tab_name")) or t["id"][:12], reason))
        # Detect previously armed targets that vanished from a live snapshot (e.g. crashed/exited).
        if topo is not None and cur["scope"]["kind"] in ("pane", "tab", "workspace"):
            for tid, st in list(cur_targets.items()):
                if tid in live_ids or not st.get("armed"):
                    continue
                fp = "%d:error:vanished" % st.get("epoch", 1)
                if st.get("alerted_fp") != fp:
                    st["alerted_fp"] = fp
                    st["armed"] = False
                    info = {"id": tid, "tab_name": cur["scope"].get("name") or tid[:12]}
                    if enqueue(reg, cur, info, now, kind="error", reason="target disappeared while active",
                               fingerprint=fp, renew_ttl=False):
                        enqueued_any = True
                        log("lease %s: armed target %s vanished while active" % (cur["id"], tid[:12]))
        can_deliver = (topo is not None or lease_backend(cur) == "inbox")
        if can_deliver and enqueued_any:
            new_batches.setdefault(cur["supervisor"]["terminal"], []).append(copy.deepcopy(cur))
        elif can_deliver and cur.get("queue"):
            retry_batches.setdefault(cur["supervisor"]["terminal"], []).append(copy.deepcopy(cur))
        else:
            tick(reg, topo, now)
            alive = any(x["id"] == lease_id for x in reg["leases"])
            deferred_done = (True, alive)
    if not new_batches and not retry_batches:
        return deferred_done[1]

    if new_batches:
        flush_supervisor_batches(new_batches, topo)
    if retry_batches:
        flush_supervisor_batches(retry_batches, topo)
    with registry(write=True) as reg:
        tick(reg, topo, time.time())
        alive = any(x["id"] == lease_id for x in reg["leases"])
    return alive


def cmd_timer(args):
    started_mtime = script_mtime()
    logged_stale = False
    with registry(write=True) as reg:
        cur = next((x for x in reg["leases"] if x["id"] == args.id), None)
        if cur is not None and cur.get("timer_pid") in (None, os.getpid()):
            cur["timer_pid"] = os.getpid()
            if started_mtime:
                cur["timer_script_mtime"] = started_mtime
    next_probe = 0.0
    while True:
        now = time.time()
        if not logged_stale and started_mtime:
            cur_mtime = script_mtime()
            if cur_mtime and cur_mtime > started_mtime:
                log("lease %s: running timer (pid=%d, script mtime=%.3f) predates script on disk (%.3f); "
                    "restart lease to reload" % (args.id, os.getpid(), started_mtime, cur_mtime))
                logged_stale = True
        with registry(write=False) as reg:
            lease = next((x for x in reg["leases"] if x["id"] == args.id), None)
            if lease:
                remaining = lease.get("last_activity", 0) + lease.get("ttl", DEFAULT_TTL) - now
                probe_interval = lease.get("probe", DEFAULT_PROBE)
            else:
                remaining = 0
                probe_interval = DEFAULT_PROBE
        if lease is None:
            return
        if remaining <= 0 or now >= next_probe:
            topo = snapshot_for_backend(lease_backend(lease))
            alive = probe_lease_once(args.id, topo, time.time())
            next_probe = time.time() + probe_interval
            if not alive:
                return
        sleep_for = min(remaining, max(next_probe - time.time(), 0))
        time.sleep(min(max(sleep_for, 1), 60))


# ---------- Adapter Install / Uninstall / Doctor ----------

def hook_entry(timeout=5):
    return {"type": "command", "command": HOOK_CMD, "timeout": timeout}


def is_our_hook(h):
    """Recognize only hook commands structurally generated by agent-watchdog.

    Matches:
    - Exact current HOOK_CMD;
    - v0.1.1+ positional-parameter form (any Python/script path whose basename is agent_watchdog.py);
    - v0.1.0 embedded-command form (clean or legacy broken spaced path).
    Never matches unrelated scripts such as `python3 /opt/ci/ci_agent_watchdog.py --mode hooks`.
    """
    if not isinstance(h, dict):
        return False
    cmd = str(h.get("command") or "")
    if not cmd:
        return False
    if cmd == HOOK_CMD:
        return True
    if _LEGACY_V010_SPACED_RE.match(cmd):
        return True
    try:
        tokens = shlex.split(cmd)
    except ValueError:
        return False
    if (len(tokens) == 6 and tokens[0] == "/bin/sh" and tokens[1] == "-c"
            and tokens[2] == _POS_SCRIPT and tokens[3] == "_"
            and os.path.basename(tokens[5]) == "agent_watchdog.py"):
        return True
    if len(tokens) == 3 and tokens[0] == "/bin/sh" and tokens[1] == "-c":
        inner = tokens[2].strip()
        if inner.endswith(_INNER_SUFFIX):
            prefix = inner[:-len(_INNER_SUFFIX)].strip()
            try:
                itoks = shlex.split(prefix)
            except ValueError:
                return False
            if (len(itoks) == 4 and itoks[1] == "-I"
                    and os.path.basename(itoks[2]) == "agent_watchdog.py"
                    and itoks[3] == "hook"):
                return True
    return False


def merge_grouped_hook(data, event_name, timeout=5):
    """Merge into hooks.<event_name> group list (Claude Code, Codex, Gemini CLI)."""
    hooks = data.setdefault("hooks", {})
    groups = hooks.setdefault(event_name, [])
    entry = hook_entry(timeout=timeout)
    kept = []
    for group in groups:
        hooks_in_group = group.get("hooks", [])
        if not any(is_our_hook(h) for h in hooks_in_group):
            kept.append(group)
            continue
        others = [h for h in hooks_in_group if not is_our_hook(h)]
        if others:
            kept.append(dict(group, hooks=others))
    if len(kept) + 1 == len(groups) and groups[-1] == {"hooks": [entry]}:
        return False
    kept.append({"hooks": [entry]})
    hooks[event_name] = kept
    return True


def remove_grouped_hook(data, event_name):
    hooks = data.get("hooks")
    if not isinstance(hooks, dict) or not isinstance(hooks.get(event_name), list):
        return False
    groups = hooks[event_name]
    kept = []
    changed = False
    for group in groups:
        hooks_in_group = group.get("hooks", []) if isinstance(group, dict) else []
        if not any(is_our_hook(h) for h in hooks_in_group):
            kept.append(group)
            continue
        changed = True
        others = [h for h in hooks_in_group if not is_our_hook(h)]
        if others:
            kept.append(dict(group, hooks=others))
    if not changed:
        return False
    if kept:
        hooks[event_name] = kept
    else:
        hooks.pop(event_name, None)
    return True


def merge_stop(data):
    return merge_grouped_hook(data, "Stop", timeout=5)


def merge_gemini_cli(data):
    return merge_grouped_hook(data, "AfterAgent", timeout=5000)


def merge_cursor(data):
    """Merge into ~/.cursor/hooks.json (version 1, hooks.stop list of {command})."""
    if "version" not in data:
        data["version"] = 1
    hooks = data.setdefault("hooks", {})
    stops = hooks.setdefault("stop", [])
    entry = {"command": HOOK_CMD}
    kept = [h for h in stops if not is_our_hook(h)]
    if len(kept) + 1 == len(stops) and stops[-1] == entry:
        return False
    kept.append(entry)
    hooks["stop"] = kept
    return True


def remove_cursor(data):
    hooks = data.get("hooks")
    if not isinstance(hooks, dict) or not isinstance(hooks.get("stop"), list):
        return False
    stops = hooks["stop"]
    kept = [h for h in stops if not is_our_hook(h)]
    if len(kept) == len(stops):
        return False
    if kept:
        hooks["stop"] = kept
    else:
        hooks.pop("stop", None)
    return True


def antigravity_block():
    return {event: [hook_entry(timeout=5)] for event in ANTIGRAVITY_EVENTS}


def merge_antigravity(text):
    data = json.loads(text) if text.strip() else {}
    block = antigravity_block()
    if data.get(ANTIGRAVITY_KEY) == block:
        return text, False
    if ANTIGRAVITY_KEY not in data:
        body = text.rstrip()
        cut = body.rfind("}")
        if cut > 0 and body[:cut].rstrip().endswith("}"):
            merged = body[:cut].rstrip() + ",\n  " + json.dumps(ANTIGRAVITY_KEY) + ": " + json.dumps(block, indent=2) + "\n}\n"
            try:
                if json.loads(merged).get(ANTIGRAVITY_KEY) == block:
                    return merged, True
            except Exception:
                pass
    data[ANTIGRAVITY_KEY] = block
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n", True


def remove_antigravity(text):
    data = json.loads(text) if text.strip() else {}
    if not isinstance(data, dict) or ANTIGRAVITY_KEY not in data:
        return text, False
    data.pop(ANTIGRAVITY_KEY, None)
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n", True


def opencode_plugin_source():
    return """%s
// Managed by agent-watchdog. Safe to remove with: agent-watchdog uninstall --tools opencode
import { spawn } from "node:child_process";

const PYTHON_BIN = %s;
const WATCHDOG_SCRIPT = %s;

export const AgentWatchdogPlugin = async () => {
  return {
    event: async ({ event }) => {
      if (!event || event.type !== "session.idle") return;
      try {
        const child = spawn(PYTHON_BIN, ["-I", WATCHDOG_SCRIPT, "hook"], {
          stdio: ["ignore", "ignore", "ignore"],
          detached: true,
        });
        // A missing executable is reported asynchronously, outside the try block.
        child.once("error", () => {});
        child.unref();
      } catch {
        // Never disrupt OpenCode on hook failure.
      }
    },
  };
};

export default AgentWatchdogPlugin;
""" % (OPENCODE_MARKER, json.dumps(PYTHON_BIN), json.dumps(str(SELF)))


def backup(path):
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = Path(str(path) + ".watchdog-bak-" + stamp)
    target.write_bytes(path.read_bytes())
    os.chmod(target, path.stat().st_mode & 0o777)


def install_json(path, merge, dry_run=False):
    existed = path.exists()
    old = path.read_text() if existed else ""
    try:
        data = json.loads(old) if old.strip() else {}
    except Exception as exc:
        print("skip   %s (invalid JSON: %s)" % (path, exc))
        return False
    changed = merge(data)
    if not changed and existed:
        print("same   %s" % path)
        return True
    action = "update" if existed else "create"
    if dry_run:
        print("dryrun %s %s" % (action, path))
        return True
    if existed:
        backup(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    print("%-6s %s" % (action, path))
    return True


def uninstall_json(path, remover, dry_run=False):
    if not path.exists():
        print("absent %s" % path)
        return True
    try:
        data = json.loads(path.read_text())
    except Exception as exc:
        print("skip   %s (invalid JSON: %s)" % (path, exc))
        return False
    changed = remover(data)
    if not changed:
        print("same   %s" % path)
        return True
    if dry_run:
        print("dryrun remove from %s" % path)
        return True
    backup(path)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    print("remove %s" % path)
    return True


def resolve_tools(spec):
    raw = (spec or "auto").strip().lower()
    if raw == "core":
        return list(CORE_TOOLS)
    if raw == "all":
        return list(ALL_TOOLS)
    if raw == "auto":
        specs = adapter_specs()
        found = [tid for tid in ALL_TOOLS if adapter_detected(specs[tid])]
        return found or list(CORE_TOOLS)
    chosen = []
    for part in raw.split(","):
        tid = part.strip()
        if not tid:
            continue
        if tid not in ALL_TOOLS:
            sys.exit("unknown tool '%s'; choose from: %s (or core, auto, all)" % (tid, ", ".join(ALL_TOOLS)))
        if tid not in chosen:
            chosen.append(tid)
    if not chosen:
        sys.exit("no tools specified")
    return chosen


def install_antigravity(dry_run=False):
    if ANTIGRAVITY_HOOKS.exists():
        old = ANTIGRAVITY_HOOKS.read_text()
        try:
            new, changed = merge_antigravity(old)
        except Exception as exc:
            print("skip   %s (invalid JSON: %s)" % (ANTIGRAVITY_HOOKS, exc))
            return False
        if not changed:
            print("same   %s" % ANTIGRAVITY_HOOKS)
            return True
        if dry_run:
            print("dryrun update %s" % ANTIGRAVITY_HOOKS)
            return True
        backup(ANTIGRAVITY_HOOKS)
        ANTIGRAVITY_HOOKS.write_text(new)
        print("update %s" % ANTIGRAVITY_HOOKS)
        return True
    if dry_run:
        print("dryrun create %s" % ANTIGRAVITY_HOOKS)
        return True
    ANTIGRAVITY_HOOKS.parent.mkdir(parents=True, exist_ok=True)
    ANTIGRAVITY_HOOKS.write_text(json.dumps({ANTIGRAVITY_KEY: antigravity_block()}, ensure_ascii=False, indent=2) + "\n")
    print("create %s" % ANTIGRAVITY_HOOKS)
    return True


def uninstall_antigravity(dry_run=False):
    if not ANTIGRAVITY_HOOKS.exists():
        print("absent %s" % ANTIGRAVITY_HOOKS)
        return True
    try:
        new, changed = remove_antigravity(ANTIGRAVITY_HOOKS.read_text())
    except Exception as exc:
        print("skip   %s (invalid JSON: %s)" % (ANTIGRAVITY_HOOKS, exc))
        return False
    if not changed:
        print("same   %s" % ANTIGRAVITY_HOOKS)
        return True
    if dry_run:
        print("dryrun remove from %s" % ANTIGRAVITY_HOOKS)
        return True
    backup(ANTIGRAVITY_HOOKS)
    ANTIGRAVITY_HOOKS.write_text(new)
    print("remove %s" % ANTIGRAVITY_HOOKS)
    return True


def install_opencode(dry_run=False):
    desired = opencode_plugin_source()
    if OPENCODE_PLUGIN.exists():
        old = OPENCODE_PLUGIN.read_text(errors="replace")
        if OPENCODE_MARKER not in old:
            print("skip   %s (existing unmanaged file; add marker or remove manually)" % OPENCODE_PLUGIN)
            return False
        if old == desired:
            print("same   %s" % OPENCODE_PLUGIN)
            return True
        if dry_run:
            print("dryrun update %s" % OPENCODE_PLUGIN)
            return True
        backup(OPENCODE_PLUGIN)
        OPENCODE_PLUGIN.write_text(desired)
        print("update %s" % OPENCODE_PLUGIN)
        return True
    if dry_run:
        print("dryrun create %s" % OPENCODE_PLUGIN)
        return True
    OPENCODE_PLUGIN.parent.mkdir(parents=True, exist_ok=True)
    OPENCODE_PLUGIN.write_text(desired)
    print("create %s" % OPENCODE_PLUGIN)
    return True


def uninstall_opencode(dry_run=False):
    if not OPENCODE_PLUGIN.exists():
        print("absent %s" % OPENCODE_PLUGIN)
        return True
    old = OPENCODE_PLUGIN.read_text(errors="replace")
    if OPENCODE_MARKER not in old:
        print("skip   %s (unmanaged file, left intact)" % OPENCODE_PLUGIN)
        return False
    if dry_run:
        print("dryrun delete %s" % OPENCODE_PLUGIN)
        return True
    OPENCODE_PLUGIN.unlink()
    print("remove %s" % OPENCODE_PLUGIN)
    return True


def cmd_install(args):
    tools = resolve_tools(getattr(args, "tools", None))
    dry_run = bool(getattr(args, "dry_run", False))
    ok = True
    for tid in tools:
        if tid == "claude":
            ok = install_json(CLAUDE_SETTINGS, merge_stop, dry_run=dry_run) and ok
        elif tid == "codex":
            ok = install_json(CODEX_HOOKS, merge_stop, dry_run=dry_run) and ok
        elif tid == "antigravity":
            ok = install_antigravity(dry_run=dry_run) and ok
        elif tid == "gemini":
            ok = install_json(GEMINI_SETTINGS, merge_gemini_cli, dry_run=dry_run) and ok
        elif tid == "cursor":
            ok = install_json(CURSOR_HOOKS, merge_cursor, dry_run=dry_run) and ok
        elif tid == "opencode":
            ok = install_opencode(dry_run=dry_run) and ok
    print("hook   %s" % HOOK_CMD)
    sys.exit(0 if ok else 1)


def cmd_uninstall(args):
    tools = resolve_tools(getattr(args, "tools", None) or "all")
    dry_run = bool(getattr(args, "dry_run", False))
    ok = True
    for tid in tools:
        if tid == "claude":
            ok = uninstall_json(CLAUDE_SETTINGS, lambda d: remove_grouped_hook(d, "Stop"), dry_run=dry_run) and ok
        elif tid == "codex":
            ok = uninstall_json(CODEX_HOOKS, lambda d: remove_grouped_hook(d, "Stop"), dry_run=dry_run) and ok
        elif tid == "antigravity":
            ok = uninstall_antigravity(dry_run=dry_run) and ok
        elif tid == "gemini":
            ok = uninstall_json(GEMINI_SETTINGS, lambda d: remove_grouped_hook(d, "AfterAgent"), dry_run=dry_run) and ok
        elif tid == "cursor":
            ok = uninstall_json(CURSOR_HOOKS, remove_cursor, dry_run=dry_run) and ok
        elif tid == "opencode":
            ok = uninstall_opencode(dry_run=dry_run) and ok
    sys.exit(0 if ok else 1)


def hook_ok(h):
    return (isinstance(h, dict) and h.get("type") == "command"
            and h.get("command") == HOOK_CMD and h.get("enabled") is not False)


def adapter_installed(tid):
    if tid == "claude":
        data = jload(CLAUDE_SETTINGS.read_text()) if CLAUDE_SETTINGS.exists() else None
        return isinstance(data, dict) and any(
            hook_ok(h) for g in data.get("hooks", {}).get("Stop", []) for h in g.get("hooks", []))
    if tid == "codex":
        data = jload(CODEX_HOOKS.read_text()) if CODEX_HOOKS.exists() else None
        return isinstance(data, dict) and any(
            hook_ok(h) for g in data.get("hooks", {}).get("Stop", []) for h in g.get("hooks", []))
    if tid == "antigravity":
        data = jload(ANTIGRAVITY_HOOKS.read_text()) if ANTIGRAVITY_HOOKS.exists() else None
        block = data.get(ANTIGRAVITY_KEY) if isinstance(data, dict) else None
        return isinstance(block, dict) and all(
            any(hook_ok(h) for h in block.get(event, [])) for event in ANTIGRAVITY_EVENTS)
    if tid == "gemini":
        data = jload(GEMINI_SETTINGS.read_text()) if GEMINI_SETTINGS.exists() else None
        return isinstance(data, dict) and any(
            hook_ok(h) for g in data.get("hooks", {}).get("AfterAgent", []) for h in g.get("hooks", []))
    if tid == "cursor":
        data = jload(CURSOR_HOOKS.read_text()) if CURSOR_HOOKS.exists() else None
        return isinstance(data, dict) and any(
            isinstance(h, dict) and h.get("command") == HOOK_CMD and h.get("enabled") is not False
            for h in data.get("hooks", {}).get("stop", []))
    if tid == "opencode":
        if not OPENCODE_PLUGIN.exists():
            return False
        text = OPENCODE_PLUGIN.read_text(errors="replace")
        return OPENCODE_MARKER in text and str(SELF) in text
    return False


def cmux_capability_status():
    rc, out, _ = cmux("--json", "session", "current", "snapshot", timeout=3)
    snap = jload(out) if rc == 0 else None
    if isinstance(snap, dict) and "terminals" in snap and "tabs" in snap:
        return "ok (session current snapshot supported)"
    return "unavailable (optional; needed only for cmux backend)"


def tmux_capability_status():
    rc, out, _ = tmux("-V", timeout=3)
    if rc != 0:
        return "not installed (optional; install tmux for cross-terminal pane wakeup on macOS/Linux)"
    ver = out.strip() or "tmux"
    if tmux_snapshot() is not None:
        return "ok (%s, active server detected)" % ver
    return "installed (%s, no active tmux server running)" % ver


def cmd_doctor(args):
    explicit = getattr(args, "tools", None)
    tools = resolve_tools(explicit)
    specs = adapter_specs()
    ok = True
    for tid in tools:
        spec = specs[tid]
        found = adapter_installed(tid)
        status = "ok" if found else "missing"
        ok = ok and found
        print("%-22s %-12s %s" % (status, spec["name"], spec["event"]))
    print("script   %s (%s)" % ("ok" if SELF.exists() else "missing", SELF))
    print("cmux     %s" % cmux_capability_status())
    print("tmux     %s" % tmux_capability_status())
    print("inbox    ok (plain-terminal fallback for --claude-session / --codex-session / --agy-session + 'wait'/'ack')")
    leases = read_registry()["leases"]
    print("registry %s (%d active lease(s))" % (REG, len(leases)))
    cur_mtime = script_mtime()
    stale_ids = [x["id"] for x in leases if timer_is_stale(x, cur_mtime)]
    if stale_ids:
        print("timers   stale (%d running timer(s) predate script on disk: %s)" % (len(stale_ids), ", ".join(stale_ids)))
    else:
        print("timers   ok (%d active lease(s))" % len(leases))
    sys.exit(0 if ok else 1)


def cmd_adapters(args):
    specs = adapter_specs()
    rows = []
    for tid in ALL_TOOLS:
        s = specs[tid]
        rows.append({
            "id": tid,
            "name": s["name"],
            "tier": s["tier"],
            "verification": s["verification"],
            "event": s["event"],
            "config_path": str(s["path"]),
            "installed": adapter_installed(tid),
            "notes": s["notes"],
        })
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return
    print("%-12s %-12s %-7s %-12s %-9s %s" % ("TOOL", "NAME", "TIER", "VERIFIED", "HOOK", "EVENT"))
    for r in rows:
        print("%-12s %-12s %-7s %-12s %-9s %s" % (
            r["id"], r["name"], r["tier"], r["verification"],
            "installed" if r["installed"] else "not-set", r["event"]))


# ---------- Read-only review snapshots (no lease/receipt transitions) ----------

_REVIEW_TAIL = 256 * 1024
_REVIEW_PAGE = 1024 * 1024


def _review_text(text, limit=160):
    if not isinstance(text, str):
        return ""
    text = " ".join(text.split())
    text = "".join(c for c in text if c.isprintable())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _review_target(lease, target):
    scope = lease["scope"]
    targets = lease.get("targets") or {}
    kind = scope["kind"]
    if kind in ("codex_session", "claude_session", "agy_session"):
        kind = kind.split("_")[0]
        sid = scope["id"]
        key = kind + ":" + sid
        if target and target != key:
            raise ValueError("target does not belong to this lease")
    else:
        if target and target not in targets:
            raise ValueError("unknown target in this lease")
        if len(targets) > 1 and not target:
            raise ValueError("select --target from " + ", ".join(sorted(targets)[:12]))
        key = target or next(iter(targets), "")
        kind, sid = "", ""
    st = targets.get(key, {})
    raw = st.get("last_hook_turn", "")
    prefix, sep, turn = raw.partition(":")
    if sep and is_uuid(prefix):
        if sid and sid != prefix.lower():
            raise ValueError("conflicting hook session")
        sid = prefix.lower()
    else:
        turn = raw
    if not sid and key.startswith("conv:") and is_uuid(key[5:]):
        sid = key[5:].lower()
    return key, kind, sid, turn, st.get("last_status")


def _review_source(kind, sid):
    if not is_uuid(sid):
        return None
    # Resolve only the exact session in the local stores. Never open a transcript
    # named by a checkpoint, or guess the active session by cwd or screen text.
    matches = []
    if kind in ("", "codex"):
        root = CODEX_HOOKS.parent / "sessions"
        matches.extend(("codex", p) for p in root.glob("*/*/*/rollout-*-" + sid + ".jsonl"))
    if kind in ("", "claude"):
        matches.extend(("claude", p) for p in CLAUDE_PROJECTS_DIR.glob("*/" + sid + ".jsonl"))
    if kind in ("", "agy"):
        for base in AGY_DATA_DIRS:
            folder = base / "brain" / sid / ".system_generated/logs"
            for name in ("transcript_full.jsonl", "transcript.jsonl"):
                if (folder / name).is_file():
                    matches.append(("agy", folder / name))
                    break
    if len(matches) > 1:
        raise ValueError("ambiguous transcript for session")
    return matches[0] if matches else None


def _review_message(kind, row, sid):
    """Only explicit assistant text, without thoughts, tools or tool results."""
    if not isinstance(row, dict) or row.get("isSidechain") or row.get("isMeta"):
        return "", ""
    typ = row.get("type")
    if kind == "agy":
        if typ == "PLANNER_RESPONSE":
            return str(row.get("step_index", "")), _review_text(row.get("content"))
        return "", ""
    msg = row.get("payload" if kind == "codex" else "message")
    if not isinstance(msg, dict):
        return "", ""
    if kind == "codex":
        if (msg.get("thread_id") or msg.get("session_id") or sid) != sid:
            return "", ""
        if msg.get("phase") == "analysis":
            return "", ""
        turn = msg.get("turn_id") or ""
        if typ == "event_msg":
            if msg.get("type") == "agent_message":
                return str(turn), _review_text(msg.get("message"))
            item = msg.get("item")
            if not (msg.get("type") == "item_completed" and isinstance(item, dict)
                    and item.get("type") == "AgentMessage" and item.get("phase") != "analysis"):
                return str(turn), ""
            msg = item
        elif typ != "response_item" or msg.get("type") != "message" or msg.get("role") != "assistant":
            return "", ""
    else:
        if typ != "assistant" or row.get("sessionId", sid) != sid or msg.get("role", "assistant") != "assistant":
            return "", ""
        turn = row.get("promptId") or row.get("uuid") or msg.get("id")
    parts = msg.get("content")
    if isinstance(parts, list):
        parts = " ".join(x["text"] for x in parts if isinstance(x, dict)
                         and x.get("type") in ("text", "output_text") and isinstance(x.get("text"), str))
    return str(turn or ""), _review_text(parts)


def _review_anchor(fh, offset):
    start = max(0, offset - 512)
    fh.seek(start)
    buf = fh.read(offset - start)
    if len(buf) != offset - start or (offset and not buf.endswith(b"\n")):
        raise ValueError("not a complete record boundary")
    return hashlib.sha256(buf).hexdigest()


def _review_log(source, sid, previous):
    kind, path = source
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("not a regular transcript")
    with path.open("rb") as fh:
        st = os.fstat(fh.fileno())
        identity = [kind, st.st_dev, st.st_ino]
        turn = ""
        if previous is not None:
            start = previous.get("offset")
            if (previous.get("source") != identity or not is_int(start) or not 0 <= start <= st.st_size
                    or previous.get("anchor") != _review_anchor(fh, start)):
                raise ValueError("transcript changed or truncated; take a fresh status-block")
            turn = previous.get("turn", "")
            limit = _REVIEW_PAGE
        else:
            start = max(0, st.st_size - _REVIEW_TAIL)
            limit = _REVIEW_TAIL
            if start:
                fh.seek(start - 1)
                if fh.read(1) != b"\n":
                    fh.readline(limit)
                    start = fh.tell()
        fh.seek(start)
        data = fh.read(min(limit, st.st_size - start))
        complete = data[:data.rfind(b"\n") + 1]
        if not complete and len(data) >= limit and previous is not None:
            raise ValueError("oversized record; inspect the gap before taking a fresh status-block")
        offset = start + len(complete)
        anchor = _review_anchor(fh, offset)
        if path.stat().st_ino != st.st_ino or os.fstat(fh.fileno()).st_size < st.st_size:
            raise ValueError("transcript replaced during review")
    excerpts = []
    skipped = 0
    last_id = (previous or {}).get("message_id", "")
    for line in complete.splitlines():
        row = jload(line)
        if not isinstance(row, dict):
            skipped += 1
            continue
        marker, text = _review_message(kind, row, sid)
        turn = marker or turn
        if not text:
            continue
        # Codex emits both response_item and item_completed for the same ID.
        if kind == "codex":
            payload = row["payload"]
            msg = payload.get("item") if row.get("type") == "event_msg" else payload
            mid = _review_text(msg.get("id"), 128) if isinstance(msg, dict) else ""
            if mid and mid == last_id:
                continue
            last_id = mid
        excerpts.append(text)
    return (dict(source=identity, offset=offset, anchor=anchor, turn=_review_text(turn, 100), message_id=last_id),
            dict(count=len(excerpts), excerpts=excerpts[-3:], skipped=skipped,
                 more=start + len(data) < st.st_size, partial=offset < st.st_size and start + len(data) == st.st_size))


def _review_file(path, old):
    try:
        st = path.lstat()
        if not stat.S_ISREG(st.st_mode):
            return {"status": "not-regular"}
        def stamp(s):
            return [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns]
        if old.get("stamp") == stamp(st) and re.fullmatch("[a-f0-9]{64}", old.get("sha256", "")):
            return {"status": "ok", "stamp": stamp(st), "sha256": old["sha256"]}
        digest = hashlib.sha256()
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(256 * 1024), b""):
                digest.update(chunk)
            if stamp(os.fstat(fh.fileno())) != stamp(st) or stamp(path.lstat()) != stamp(st):
                return {"status": "unstable"}
        return {"status": "ok", "stamp": stamp(st), "sha256": digest.hexdigest()}
    except FileNotFoundError:
        return {"status": "missing"}
    except OSError:
        return {"status": "unreadable"}


def _review_read(path):
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("expected a regular file")
    with path.open("rb") as fh:
        data = fh.read(_REVIEW_TAIL + 1)
    if len(data) > _REVIEW_TAIL:
        raise ValueError("checkpoint or checklist exceeds 256 KiB")
    return data.decode("utf-8")


def _review_snapshot(args):
    # read_registry() reads an atomic snapshot. 'list' and registry(write=True)
    # would reconcile receipts and expiry, which is inappropriate for inspection.
    found = [x for x in read_registry()["leases"] if x["id"] == args.id]
    if len(found) != 1 or not re.fullmatch(r"[\w.-]+", args.id):
        raise ValueError("no unique lease with this ID")
    lease = found[0]
    scope = lease["scope"]
    delta = args.cmd == "diff-since"
    baseline = Path(args.since).expanduser() if args.since else STATE / ("review-" + args.id + ".json")
    prev = {}
    if args.since or baseline.exists():
        prev = json.loads(_review_read(baseline))
        if (not isinstance(prev, dict) or prev.get("version") != 1 or prev.get("id") != args.id
                or prev.get("created_at") != lease.get("created_at")
                or prev.get("scope") != [scope["kind"], scope["id"]]):
            raise ValueError("checkpoint does not match this lease")
    elif delta:
        raise ValueError("diff-since needs --since FILE from status-block --json")
    key, kind, sid, hook_turn, status = _review_target(lease, args.target or prev.get("target"))
    if prev and (prev.get("target") != key or prev.get("session") != sid):
        raise ValueError("target or session changed; set aside the old snapshot and take a fresh status-block")
    source = _review_source(kind, sid)
    cursor = summary = None
    if delta and bool(source) != bool(prev.get("cursor")):
        raise ValueError("transcript availability changed; take a fresh status-block")
    if source:
        cursor, summary = _review_log(source, sid, prev.get("cursor") if delta else None)

    tracked = prev.get("files", {})
    if not isinstance(tracked, dict) or any(not isinstance(v, dict) for v in tracked.values()):
        raise ValueError("invalid file snapshot")
    names = list(dict.fromkeys([*tracked, *(os.path.abspath(os.path.expanduser(x)) for x in args.file)]))
    if len(names) > 64:
        raise ValueError("track at most 64 files per snapshot")
    files, changes = {}, []
    for name in names:
        old = tracked.get(name, {})
        current = files[name] = _review_file(Path(name), old)
        if (current.get("sha256"), current["status"]) != (old.get("sha256"), old.get("status")):
            changes.append(name)

    checklist = os.path.abspath(os.path.expanduser(args.checklist)) if args.checklist else prev.get("checklist")
    pending = None
    if checklist:
        lines = _review_read(Path(checklist)).splitlines()
        items = [_review_text(m[1]) for line in lines
                 if (m := re.match(r"^\s*[-*+]\s+\[ \]\s+(.+)", line))]
        # Per-issue counts are supervisor notes, not derived from transport receipts.
        counters = []
        for item in items[:8]:
            pair = re.match(r"^\[R=(\d+) N=(\d+)\]\s", item)
            counters.append({"rejections": int(pair[1]), "no_progress": int(pair[2])} if pair else None)
        pending = {"count": len(items), "items": items[:8], "counters": counters}

    delivered = lease.get("reply_session_delivered", {})
    mark = lease.get("reply_session_mark", {}).get(sid, {})
    counts = dict(delivered=sum(delivered.values()) if delivered else lease.get("reply_delivered_count"),
                  session_delivered=delivered.get(sid), no_progress=mark.get("stall"),
                  strikes=lease.get("reply_strike_count"), submitted=lease.get("reply_submitted_count"))
    now = time.time()
    expired = now >= lease.get("last_activity", 0) + lease.get("ttl", DEFAULT_TTL)
    slot = lease.get("reply_slot")
    # A recorded slot does not prove a live receiver. Never probe or open its pipe.
    slot_record = None if not slot else ("expired" if expired or slot["until"] <= now else "recorded")
    return dict(version=1, id=lease["id"], created_at=lease.get("created_at"),
                scope=[scope["kind"], scope["id"]], target=key, session=sid, status=status,
                expired=expired, slot_record=slot_record,
                hook_turn=_review_text(hook_turn, 100), cursor=cursor, assistant=summary,
                files=files, changed=changes if delta else None, checklist=checklist, pending=pending,
                queued=len(lease["queue"]), counts=counts)


def _review_print(r):
    c, a, counts = r["cursor"], r["assistant"], r["counts"]
    print("Lease", r["id"], "expired" if r["expired"] else "active",
          "target", _review_text(r["target"]) or "?", _review_text(r["status"]) or "?",
          "queued", r["queued"], "slot record", r["slot_record"] or "none")
    print("Session", r["session"] or "?", "hook turn", r["hook_turn"] or "?",
          "cursor", (c["turn"] or "?") + " @" + str(c["offset"]) if c else "unavailable")
    if a:
        print("Assistant", "delta" if r["changed"] is not None else "tail", a["count"],
              "skipped", a["skipped"], "more" if a["more"] else "", "partial" if a["partial"] else "")
        if r["changed"] is not None:
            for line in a["excerpts"]:
                print("  ·", line)
    names = list(r["files"]) if r["changed"] is None else r["changed"]
    print("Files" if r["changed"] is None else "Changed files", len(names) if r["files"] else "not configured")
    unavailable = [p for p, f in r["files"].items() if f["status"] != "ok" and p not in names]
    if unavailable:
        print("Still unavailable", len(unavailable))
    for name in (names + unavailable)[:8]:
        info = r["files"][name]
        print("  ", info.get("sha256", info["status"])[:16], _review_text(name))
    if len(names) + len(unavailable) > 8:
        print("  … --json")
    pending = r["pending"]
    print("Open items", pending["count"] if pending is not None else "not configured")
    if pending and any(pending["counters"]):
        print("  R = rejections, N = consecutive no progress (checklist)")
    for item in (pending or {}).get("items", []):
        print("  ·", item)
    print("Confirmed / session / no progress / native strikes / submitted",
          " / ".join("?" if v is None else str(v) for v in counts.values()), "(? = unrecorded)")


def cmd_review_snapshot(args):
    try:
        result = _review_snapshot(args)
    except (OSError, ValueError, TypeError, AttributeError, KeyError) as exc:
        sys.exit("Review unavailable: " + _review_text(str(exc)))
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        _review_print(result)


def main():
    parser = argparse.ArgumentParser(
        prog="agent-watchdog",
        description="Lease-based cross-agent supervision and turn-completion wakeup.",
    )
    sub = parser.add_subparsers(dest="cmd")

    worker = sub.add_parser("worker")
    worker.add_argument("--terminal")
    worker.add_argument("--tmux-pane")
    worker.add_argument("--tmux-server")
    worker.add_argument("--hook-harness")
    worker.add_argument("--hook-session")
    worker.add_argument("--hook-turn")
    worker.add_argument("--hook-background", action="store_true")
    worker.add_argument("--exact-session-only", action="store_true")
    worker.add_argument("--no-external-exact", action="store_true")
    worker.add_argument("--agent-session")
    worker.add_argument("--agy-session")
    worker.add_argument("--claude-session")
    worker.add_argument("--session-name")
    worker.add_argument("--codex-session")
    worker.add_argument("--cwd")

    add = sub.add_parser("add", help="Register or renew a supervision lease")
    add.add_argument("--backend", choices=("auto", "cmux", "tmux", "inbox"), default="auto",
                     help="Transport backend: auto (default), cmux, tmux, or inbox (plain terminal)")
    add.add_argument("--pane", help="Target tmux pane id (e.g. %%3) or pane title")
    add.add_argument("--tab", help="Target cmux tab or tmux window name/id")
    add.add_argument("--workspace", help="Target cmux workspace or tmux session name/id")
    add.add_argument("--agy-session", help="External Antigravity session 36-char UUID")
    add.add_argument("--claude-session", help="External Claude Code session 36-char UUID (e.g. Antigravity IDE / VS Code / Terminal)")
    add.add_argument("--codex-session", help="External Codex session 36-char UUID (e.g. standalone terminal / IDE)")
    add.add_argument("--name", help="Display name override (with --agy-session, --claude-session, or --codex-session)")
    add.add_argument("--supervisor", help="Supervisor id: cmux term_.../conv:..., tmux %%<id>, or inbox:<name>")
    add.add_argument("--allow-reply", action="store_true",
                     help="Authorize on-demand cmux-reply from the bound local cmux terminal supervisor (--tab/--workspace only; omitted on renew revokes)")
    add.add_argument("--ttl", type=int, help="Inactivity expiry seconds (default: 14400 = 4h)")
    add.add_argument("--probe", type=int, help="Local health probe interval seconds (default: 120 = 2m)")
    add.add_argument("--stall", type=int, help="No-progress stall threshold seconds (default: 1800 = 30m)")

    cmux_rep = sub.add_parser("cmux-reply", help="Check or send a one-shot review reply to an authorized local cmux terminal")
    cmux_rep.add_argument("--id", required=True, help="Authorized cmux lease id")
    cmux_rep.add_argument("--target", required=True, help="Target cmux terminal id (e.g. term_...)")
    cmux_rep.add_argument("--session", required=True, help="Target agent full 36-char session UUID")
    cmux_rep.add_argument("--turn", help="Turn token issued by check mode; omit for read-only check")
    cmux_rep.add_argument("--supervisor", help=argparse.SUPPRESS)

    stop = sub.add_parser("stop", help="Deregister active lease(s)")
    stop.add_argument("--id", help="Specific lease id")
    stop.add_argument("--supervisor", help="Supervisor id override")
    stop.add_argument("--all", action="store_true", help="Deregister all leases")

    listing = sub.add_parser("list", help="List leases and pending wake queues")
    listing.add_argument("--json", action="store_true", help="Output JSON")

    wait_p = sub.add_parser("wait", help="Block until an inbox wake event arrives (plain terminal mode)")
    wait_p.add_argument("--id", help="Specific lease id")
    wait_p.add_argument("--supervisor", help="Supervisor inbox id (e.g. inbox:default)")
    wait_p.add_argument("--timeout", type=int, help="Max seconds to wait (exit 2 on timeout)")
    wait_p.add_argument("--ack", action="store_true", help="Acknowledge the event once received")
    wait_p.add_argument("--json", action="store_true", help="Output structured JSON event")

    ack_p = sub.add_parser("ack", help="Acknowledge pending inbox wake events")
    ack_p.add_argument("--id", help="Specific lease id")
    ack_p.add_argument("--all", action="store_true", help="Acknowledge all leases")

    sub.add_parser("tick", help="Run expiry and scope-close checks")

    timer = sub.add_parser("timer")
    timer.add_argument("--id", required=True)

    inst = sub.add_parser("install", help="Install turn-completion hooks (idempotent, backs up first)")
    inst.add_argument("--tools", help="Comma-separated tools, or auto (default), core, all")
    inst.add_argument("--dry-run", action="store_true", help="Preview changes without modifying files")

    uninst = sub.add_parser("uninstall", help="Remove agent-watchdog hooks cleanly")
    uninst.add_argument("--tools", help="Comma-separated tools, or all (default)")
    uninst.add_argument("--dry-run", action="store_true", help="Preview removals without modifying files")

    doc = sub.add_parser("doctor", help="Check hook health and registry status")
    doc.add_argument("--tools", help="Specific tools to require (comma-separated, auto [default], core, all)")

    adap = sub.add_parser("adapters", help="List supported agent hook adapters and presets")
    adap.add_argument("--json", action="store_true", help="Output JSON")

    sub.add_parser("version", help="Show version")

    for command, help_text in (("status-block", "Read-only lease review snapshot"),
                               ("diff-since", "Assistant and file changes since a review snapshot")):
        review = sub.add_parser(command, help=help_text)
        review.add_argument("--id", required=True)
        review.add_argument("--target", help="Exact lease target key for multi-target scopes")
        review.add_argument("--file", action="append", default=[], help="Delivery file (repeatable)")
        review.add_argument("--checklist", help="Markdown acceptance checklist")
        review.add_argument("--since", metavar="FILE", help="Previous --json snapshot")
        review.add_argument("--json", action="store_true", help="Print a reusable snapshot to stdout")

    args = parser.parse_args()
    if args.cmd in ("status-block", "diff-since"):
        cmd_review_snapshot(args)
    elif args.cmd == "worker":
        cmd_worker(args)
    elif args.cmd == "add":
        cmd_add(args)
    elif args.cmd == "cmux-reply":
        cmd_cmux_reply(args)
    elif args.cmd == "stop":
        cmd_stop(args)
    elif args.cmd == "list":
        cmd_list(args)
    elif args.cmd == "wait":
        cmd_wait(args)
    elif args.cmd == "ack":
        cmd_ack(args)
    elif args.cmd == "tick":
        cmd_tick(args)
    elif args.cmd == "timer":
        cmd_timer(args)
    elif args.cmd == "install":
        cmd_install(args)
    elif args.cmd == "uninstall":
        cmd_uninstall(args)
    elif args.cmd == "doctor":
        cmd_doctor(args)
    elif args.cmd == "adapters":
        cmd_adapters(args)
    elif args.cmd == "version":
        print("agent-watchdog %s" % get_version())
    else:
        parser.print_help()


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as exc:
        sys.stderr.write("agent-watchdog: %s\n" % exc)
        sys.exit(1)
    sys.exit(0)
