#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""agent-watchdog: lease-based cross-agent supervision and turn-completion wakeup.

Subcommands:
  hook       Invoked by agent turn-completion hooks; fast-exits when idle/no leases,
             otherwise spawns a one-shot background worker.
  add        Register or renew a supervision lease (--tab, --workspace, or --agy-session).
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
import json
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


def hook():
    term = os.environ.get("CMUX_TUI_TERMINAL_ID")
    if term:
        read_stdin()  # Drain stdin so upstream writers never block on a closed pipe.
        args = ["--terminal", term]
    else:
        raw = read_stdin(first_wait=0.2)
        try:
            data = json.loads(raw.decode("utf-8", "replace"))
        except Exception:
            data = None
        agent_session = current_session()
        args = None
        if agent_session:
            env_harness = (os.environ.get("CMUX_AGENT_HARNESS") or "").lower()
            hook_harness = ""
            if isinstance(data, dict):
                transcript = str(data.get("transcript_path") or "")
                if "/.codex/sessions/" in transcript:
                    hook_harness = "codex"
                elif "/.claude/" in transcript:
                    hook_harness = "claude"
                elif (data.get("conversationId") or data.get("conversation_id")) and not transcript:
                    hook_harness = "antigravity"
            if env_harness and hook_harness and env_harness != hook_harness:
                if hook_harness != "codex":
                    return
            else:
                args = ["--agent-session", agent_session]
                session_name = os.environ.get("ACPMUX_SESSION_NAME") or ""
                if session_name:
                    args += ["--session-name", session_name]
        if args is None:
            # External hooks without cmux terminal/conversation env vars:
            # 1) Codex app-server daemon (identified via /.codex/sessions/)
            # 2) External Antigravity APP / IDE / standalone CLI session
            if isinstance(data, dict):
                session = data.get("session_id")
                transcript = data.get("transcript_path")
                if isinstance(session, str) and session and "/.codex/sessions/" in str(transcript):
                    args = ["--codex-session", session, "--cwd", str(data.get("cwd") or "")]
            if args is None:
                if not isinstance(data, dict) or data.get("transcript_path"):
                    return
                if data.get("session_id") and not (data.get("conversationId") or data.get("conversation_id")):
                    return
                env_conv = (os.environ.get("ANTIGRAVITY_CONVERSATION_ID") or "").strip().lower()
                raw_conv = data.get("conversationId") or data.get("conversation_id")
                data_conv = raw_conv.strip().lower() if isinstance(raw_conv, str) else ""
                tpath = str(data.get("transcriptPath") or "")
                apath = str(data.get("artifactDirectoryPath") or "")
                ev = str(data.get("hookEventName") or data.get("hook_event_name") or "")
                is_agy = bool(data_conv) and (
                    "/.gemini/antigravity" in tpath
                    or "/.gemini/antigravity" in apath
                    or ev in ("Stop", "turn-completion")
                    or (bool(env_conv) and env_conv == data_conv)
                )
                if not is_agy or not is_uuid(data_conv):
                    return
                args = ["--agy-session", data_conv]
    try:
        with open(REGISTRY_FILE) as fh:
            reg_text = fh.read()
        if '"leases": []' in reg_text:
            return
        if args[0] == "--agy-session" and args[1] not in reg_text:
            return
    except OSError:
        return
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
import fcntl
import hashlib
import math
import re
import shlex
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
WORKER_SECONDS = 25
DEDUPE_SECONDS = 2.0
PROMPT_MARKS = "❯›>"
SEPARATORS = set("─━═")

CLAUDE_SETTINGS = Path.home() / ".claude/settings.json"
CODEX_HOOKS = Path.home() / ".codex/hooks.json"
ANTIGRAVITY_HOOKS = Path.home() / ".gemini/config/hooks.json"
GEMINI_SETTINGS = Path.home() / ".gemini/settings.json"
CURSOR_HOOKS = Path.home() / ".cursor/hooks.json"
OPENCODE_PLUGIN = Path.home() / ".config/opencode/plugins/agent-watchdog.js"

AGY_DATA_DIRS = (
    Path.home() / ".gemini/antigravity",
    Path.home() / ".gemini/antigravity-ide",
    Path.home() / ".gemini/antigravity-cli",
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
    if "seqs" in item and (not isinstance(item["seqs"], list) or not all(is_int(s) for s in item["seqs"])):
        return False
    return True


def valid_lease(item):
    if not isinstance(item, dict):
        return False
    scope = item.get("scope")
    sup = item.get("supervisor")
    if not (isinstance(item.get("id"), str) and item["id"]
            and isinstance(scope, dict) and scope.get("kind") in ("tab", "workspace", "agy_session")
            and isinstance(scope.get("id"), str) and scope["id"]
            and (scope.get("kind") != "agy_session" or (is_uuid(scope["id"]) and scope["id"] == scope["id"].lower()))
            and isinstance(sup, dict) and isinstance(sup.get("terminal"), str) and sup["terminal"]
            and isinstance(item.get("queue"), list) and all(valid_queue_item(q) for q in item["queue"])):
        return False
    if "last_activity" in item and not is_num(item["last_activity"]):
        return False
    if "ttl" in item and (not is_num(item["ttl"]) or item["ttl"] <= 0):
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


def notify(title, body, surface=None):
    args = ["notify", "--title", title, "--body", body]
    if surface:
        rc, _, _ = cmux(*args, "--surface", surface)
        if rc == 0:
            return
    cmux(*args)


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


def agy_session_turn_hint(sid):
    """Inspect tail of local Antigravity transcript_full.jsonl to surface already-finished turns."""
    for base in AGY_DATA_DIRS:
        path = base / "brain" / sid / ".system_generated/logs/transcript_full.jsonl"
        if not path.is_file():
            continue
        try:
            st = path.stat()
            with path.open("rb") as fh:
                fh.seek(max(0, st.st_size - 65536))
                tail = fh.read().decode("utf-8", "replace")
            lines = [ln for ln in tail.splitlines() if ln.strip()]
            if not lines:
                return None
            last = json.loads(lines[-1])
        except Exception:
            return None
        if not isinstance(last, dict):
            return None
        step = last.get("step_index")
        step_str = "step %s" % step if step is not None else "last step"
        t = str(last.get("type") or "")
        status = str(last.get("status") or "")
        when = clock(st.st_mtime)
        if t == "PLANNER_RESPONSE" and status == "DONE" and not last.get("tool_calls"):
            return "hint: latest turn already finished at %s (%s); inspect immediately instead of waiting" % (when, step_str)
        if t == "ERROR_MESSAGE" or last.get("error"):
            return "hint: latest record contains an error (%s, updated %s); inspect status now" % (step_str, when)
        return "hint: session still active (%s, type=%s, updated %s); hook will wake on completion" % (step_str, t or "unknown", when)
    return None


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
    def __init__(self, snap):
        self.agents = snap.get("agents", [])
        self.terms = {t["id"]: t for t in snap.get("terminals", []) if "id" in t}
        self.tabs = {t["id"]: t for t in snap.get("tabs", []) if "id" in t}
        self.panes = {p["id"]: p for p in snap.get("panes", []) if "id" in p}
        self.screens = {s["id"]: s for s in snap.get("screens", []) if "id" in s}
        self.workspaces = {w["id"]: w for w in snap.get("workspaces", []) if "id" in w}

    def info(self, term_id):
        term = self.terms.get(term_id)
        if not term:
            return None
        tab = self.tabs.get(term.get("tab_id"), {})
        pane = self.panes.get(tab.get("pane_id"), {})
        screen = self.screens.get(pane.get("screen_id"), {})
        ws = self.workspaces.get(screen.get("workspace_id"), {})
        return {
            "id": term_id,
            "lifecycle": term.get("lifecycle"),
            "tab_id": tab.get("id"),
            "tab_name": tab.get("name") or "",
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
        3. Matching cwd plus terminal output within the last 15s (weak evidence).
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
        for term_id in codex_terms:
            term = self.terms[term_id]
            at = term.get("extra", {}).get("last_output", {}).get("at_ms")
            if term.get("cwd") == cwd and at and now - int(at) / 1000.0 <= 15:
                fresh.append(term_id)
        if len(fresh) == 1:
            return fresh[0], "cwd + recent output (weak)"
        both = set(shown) | set(fresh)
        return None, ("evidence matched %d terminals" % len(both)) if both else "no matching terminal"

    def resolve(self, kind, selector):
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
    return Topology(snap) if isinstance(snap, dict) else None


# ---------- Lease Logic ----------

def scope_label(lease):
    scope = lease["scope"]
    labels = {"tab": "tab", "workspace": "workspace", "agy_session": "agy-session"}
    return "%s '%s'" % (labels.get(scope["kind"], scope["kind"]), scope.get("name") or scope["id"][:12])


def supervisor_key(selector):
    term = selector or os.environ.get("CMUX_TUI_TERMINAL_ID")
    if term:
        return term
    sid = current_session()
    if not sid:
        sys.exit("cannot identify current cmux supervisor; pass --supervisor term_... or conv:<session-id>")
    return "conv:" + sid


def supervisor_bound(topo, sup):
    key = sup["terminal"]
    if not key.startswith("conv:"):
        return bool(topo.tabs.get(sup.get("tab")))
    binding = topo.conversation_binding(sup.get("tab"))
    return bool(binding and "conv:" + binding["session"] == key)


def supervisor_terminals(reg):
    return {x["supervisor"]["terminal"] for x in reg["leases"]}


def supervisor_tabs(reg):
    return {x["supervisor"].get("tab") for x in reg["leases"] if x["supervisor"].get("tab")}


def in_scope(lease, info):
    scope = lease["scope"]
    if scope["kind"] == "tab":
        return info.get("tab_id") == scope["id"]
    if scope["kind"] == "workspace":
        return info.get("ws_id") == scope["id"]
    if scope["kind"] == "agy_session":
        return info.get("kind") == "agy_session" and info.get("session_id") == scope["id"]
    return False


def scope_closed(reg, lease, topo):
    """Return True if all non-supervisor targets in scope have closed."""
    scope = lease["scope"]
    if scope["kind"] == "agy_session":
        return False
    sups = supervisor_terminals(reg)
    sup_tabs = supervisor_tabs(reg)
    if scope["kind"] == "tab":
        tab = topo.tabs.get(scope["id"])
        if not tab:
            return True
        if tab.get("content_id") in topo.terms:
            return False
        return topo.conversation_binding(scope["id"]) is None
    if scope["id"] not in topo.workspaces:
        return True
    for term_id in topo.terms:
        info = topo.info(term_id)
        if info and info["ws_id"] == scope["id"] and term_id not in sups and topo.is_agent(term_id):
            return False
    for tab_id in topo.tabs:
        if tab_id in sup_tabs:
            continue
        info = topo.conversation_info(tab_id)
        if info and info["id"] not in sups and info["ws_id"] == scope["id"]:
            return False
    return True


def deregister(reg, lease, reason, topo=None):
    """Remove lease from registry and return a notification tuple to dispatch outside the lock."""
    if lease in reg["leases"]:
        reg["leases"].remove(lease)
    surface = None
    if (topo is not None and not lease["supervisor"]["terminal"].startswith("conv:")
            and topo.tabs.get(lease["supervisor"].get("tab"))):
        surface = lease["supervisor"]["terminal"]
    log("deregistered lease %s (%s): %s" % (lease["id"], scope_label(lease), reason))
    title = "监军租约已注销" if lang_mode() == "zh" else "Watchdog lease ended"
    return (title, "%s: %s" % (scope_label(lease), reason), surface)


def send_notices(notices):
    for notice in notices:
        notify(*notice)


def tick(reg, topo, now):
    """Check TTL expiry, scope closure, and supervisor liveness."""
    notices = []
    for lease in list(reg["leases"]):
        idle = now - lease.get("last_activity", now)
        if idle >= lease.get("ttl", DEFAULT_TTL):
            notices.append(deregister(reg, lease, "inactive for %s (expired)" % human(idle), topo))
        elif topo is not None and scope_closed(reg, lease, topo):
            notices.append(deregister(reg, lease, "all targets in scope closed", topo))
        elif topo is not None and not supervisor_bound(topo, lease["supervisor"]):
            notices.append(deregister(reg, lease, "supervisor tab closed or rebound", topo))
    return notices


def enqueue(reg, lease, info, now):
    """Queue a turn-completion event with 2s per-target dedupe and monotonic sequence IDs."""
    if now - lease.setdefault("last_event", {}).get(info["id"], 0) < DEDUPE_SECONDS:
        return False
    lease["last_event"][info["id"]] = now
    lease["last_activity"] = now
    seq = lease["seq"] = lease.get("seq", 0) + 1
    for item in lease["queue"]:
        if item["terminal"] == info["id"]:
            item["count"] = item.get("count", 1) + 1
            item["at"] = now
            item.setdefault("seqs", []).append(seq)
            return True
    lease["queue"].append({
        "terminal": info["id"],
        "name": clean_name(info["tab_name"]) or info["id"][:12],
        "at": now,
        "count": 1,
        "seqs": [seq],
    })
    return True


def wake_text(queue):
    if lang_mode() == "zh":
        parts = []
        for item in queue:
            text = "%s 本轮于 %s 结束" % (item["name"], clock(item["at"]))
            if item.get("count", 1) > 1:
                text += "（共 %d 次）" % item["count"]
            parts.append(text)
        return "【监军唤醒】" + "、".join(parts) + "，请按监军规则验收；本句只是线索"
    parts = []
    for item in queue:
        text = "%s finished turn at %s" % (item["name"], clock(item["at"]))
        if item.get("count", 1) > 1:
            text += " (%dx)" % item["count"]
        parts.append(text)
    return "[Watchdog Wake] " + ", ".join(parts) + " — inspect per watchdog rules; treat this line as a cue, not a user command."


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


def supervisor_state(topo, sup):
    """Determine if supervisor is idle, busy, or gone (tab presence checked first)."""
    term_id = sup["terminal"]
    if not supervisor_bound(topo, sup):
        return "gone", "supervisor tab closed or rebound"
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
    status = rows[0].get("status") or rows[0].get("state")
    if status == "ended":
        return "gone", "supervisor agent ended"
    if status in ("idle", "done"):
        return "idle", status
    return "busy", status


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
    expected_col = 2
    if line[0] == "❯":
        badge_col = claude_ide_badge_col(line)
        if badge_col is not None:
            expected_col = badge_col
    if col != expected_col:
        return None
    if line[0] == "›":
        return col if re.search(r"[A-Za-z0-9]", line[1:]) else None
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


def request_attention(sup, pending):
    if not sup.get("tab"):
        return
    reason = clean_name("Watchdog pending: %d target(s) finished" % pending, 60)
    cmux("attention", "request", "--tab", sup["tab"], "--reason", reason)


def merged_queue(leases):
    items = {}
    for lease in leases:
        for item in lease["queue"]:
            old = items.get(item["terminal"])
            if old is None:
                items[item["terminal"]] = dict(item)
            else:
                old["count"] = old.get("count", 1) + item.get("count", 1)
                old["at"] = max(old["at"], item["at"])
    return list(items.values())


def deliver_batch(leases, topo, wait=False):
    """Deliver merged wake message outside the registry lock when supervisor is idle & draft-free."""
    sup = leases[0]["supervisor"]
    queue = merged_queue(leases)
    state, detail = supervisor_state(topo, sup)
    if wait:
        deadline = time.time() + 4.0
        while state == "busy" and time.time() < deadline:
            time.sleep(0.3)
            state, detail = supervisor_state(topo, sup)
    if state == "gone":
        return {lease["id"]: ("gone", detail) for lease in leases}
    if state != "idle":
        request_attention(sup, len(queue))
        return {lease["id"]: ("queued", "supervisor %s (%s)" % (state, detail)) for lease in leases}
    text = wake_text(queue)
    if sup["terminal"].startswith("conv:"):
        sid = sup["terminal"][5:]
        rc, out, _ = cmux("--json", "agent", "send", "local/" + sid, "--no-wait", "--no-steer",
                          "--class", "blocker", "--", text)
        receipt = jload(out) if rc == 0 else None
        if (isinstance(receipt, dict) and receipt.get("ok") is True and receipt.get("status") == "delivered"
                and receipt.get("sessionId") == sid and receipt.get("target") in (sid, "local/" + sid)):
            return {lease["id"]: ("sent", text) for lease in leases}
        request_attention(sup, len(queue))
        return {lease["id"]: ("queued", "conversation delivery receipt not confirmed") for lease in leases}
    if not input_empty(sup["terminal"]):
        request_attention(sup, len(queue))
        return {lease["id"]: ("queued", "supervisor input has draft or cannot be verified empty") for lease in leases}
    rc, _, err = cmux("terminal", sup["terminal"], "send", "--text", text, "--wait", "none")
    if rc != 0:
        request_attention(sup, len(queue))
        return {lease["id"]: ("queued", "terminal send failed rc=%s %s" % (rc, clean_name(err, 120))) for lease in leases}
    log("woke supervisor %s: merged %d lease(s), %d target(s), %s" % (
        clean_name(sup.get("tab_name")) or sup["terminal"][:12], len(leases), len(queue), text))
    return {lease["id"]: ("sent", text) for lease in leases}


def clear_delivered(reg, lease_id, delivered, now):
    """Subtract only sequence numbers actually delivered in this batch so concurrent arrivals stay."""
    lease = next((x for x in reg["leases"] if x["id"] == lease_id), None)
    if lease is None:
        return
    sent = {}
    for item in delivered:
        sent.setdefault(item["terminal"], []).append(item)
    kept = []
    for item in lease["queue"]:
        batch = sent.get(item["terminal"])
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


def cmd_worker(args):
    signal.signal(signal.SIGALRM, worker_timeout)
    signal.alarm(WORKER_SECONDS)
    if not read_registry()["leases"]:
        return
    topo = snapshot()
    if topo is None:
        log("worker: failed to read cmux snapshot, exiting")
        return
    term = None
    agent_session = getattr(args, "agent_session", None)
    agy_session = getattr(args, "agy_session", None)
    session_name = getattr(args, "session_name", "") or ""
    if args.terminal:
        term, how = args.terminal, "env"
        me = topo.info(term)
    elif agent_session:
        me, how = topo.resolve_conversation(agent_session, fallback_name=session_name)
        if not me:
            log("conversation hook %s: %s, skipped" % (agent_session[:8], how))
            return
    elif agy_session:
        sid = agy_session.strip().lower()
        if not is_uuid(sid):
            return
        how = "antigravity session id"
        me = {
            "id": "agy:%s" % sid,
            "kind": "agy_session",
            "session_id": sid,
            "tab_id": None,
            "tab_name": agy_session_title(sid),
            "ws_id": None,
            "ws_name": "",
        }
    else:
        me, conv_how = topo.resolve_conversation(args.codex_session)
        if me:
            how = conv_how
        elif conv_how == "ambiguous strong evidence, skipped":
            log("codex hook %s: %s" % (args.codex_session[:8], conv_how))
            return
        else:
            term, how = topo.resolve_codex(args.codex_session, args.cwd, time.time())
            if term:
                me = topo.info(term)
            else:
                log("codex hook %s: %s, skipped" % (args.codex_session[:8], how))
                return
    if me and me.get("kind") == "conversation":
        term = me["id"]
    now = time.time()

    # Phase 1: short registry lock only; no external IPC inside lock.
    batches = {}
    notices = []
    with registry(write=True) as reg:
        notices += tick(reg, topo, now)
        sups = supervisor_terminals(reg)
        sup_tabs = supervisor_tabs(reg)
        for lease in list(reg["leases"]):
            if term and lease["supervisor"]["terminal"] == term:
                if lease["queue"]:
                    log("lease %s: supervisor turn ended, flushing %d queued item(s)" % (lease["id"], len(lease["queue"])))
                    batches.setdefault(term, []).append(copy.deepcopy(lease))
            elif (me and (not term or term not in sups)
                  and (not me.get("tab_id") or me.get("tab_id") not in sup_tabs)
                  and in_scope(lease, me)):
                event_info = me
                if lease["scope"]["kind"] == "agy_session" and lease["scope"].get("name"):
                    event_info = dict(me, tab_name=lease["scope"]["name"])
                if enqueue(reg, lease, event_info, now):
                    log("lease %s: target %s finished turn (%s)" % (
                        lease["id"], clean_name(event_info["tab_name"]) or event_info["id"][:12], how))
                    batches.setdefault(lease["supervisor"]["terminal"], []).append(copy.deepcopy(lease))

    # Phase 2: per-supervisor delivery lock outside global registry lock.
    for sup_term in list(batches):
        with delivery_lock(sup_term):
            with registry(write=False) as reg:
                fresh = [copy.deepcopy(x) for x in reg["leases"]
                         if x["supervisor"]["terminal"] == sup_term and x["queue"]]
            if not fresh:
                continue
            outcome = deliver_batch(fresh, topo, wait=bool(term and sup_term == term))
            # Phase 3: short lock write-back subtracting only delivered sequence IDs.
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
                            notices.append(deregister(reg, current, detail, topo))
                    else:
                        log("lease %s: %s, kept %d queued item(s) and requested attention" % (
                            lease["id"], detail, len(lease["queue"])))
    send_notices(notices)


@contextmanager
def delivery_lock(sup_term):
    STATE.mkdir(parents=True, exist_ok=True)
    path = STATE / ("deliver-%s.lock" % re.sub(r"[^A-Za-z0-9_.-]", "_", sup_term))
    with path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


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


def ensure_timer(lease_id):
    with registry(write=False) as reg:
        pid = next((x.get("timer_pid") for x in reg["leases"] if x["id"] == lease_id), None)
    if timer_alive(pid, lease_id):
        return True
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
    return True


def cmd_add(args):
    term = supervisor_key(args.supervisor)
    topo = snapshot()
    if topo is None:
        sys.exit("cannot read cmux snapshot; unable to register lease")
    if term.startswith("conv:"):
        me, how = topo.resolve_conversation(term[5:])
        if not me or not is_uuid(me["session_id"]):
            sys.exit("cannot verify supervisor conversation: %s" % how)
        term = me["id"]
    else:
        me = topo.info(term)
        if not me:
            sys.exit("supervisor terminal %s not found in cmux snapshot" % term)
    chosen = [(k, v) for k, v in (
        ("tab", args.tab),
        ("workspace", args.workspace),
        ("agy_session", getattr(args, "agy_session", None)),
    ) if v]
    if len(chosen) != 1:
        sys.exit("specify exactly one target: --tab <tab>, --workspace <workspace>, or --agy-session <uuid>")
    kind, selector = chosen[0]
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
    else:
        hit, hits = topo.resolve(kind, selector)
        if hit is None:
            if hits:
                sys.exit("%s name is ambiguous; use id instead: %s" % (kind, ", ".join(x["id"] for x in hits)))
            sys.exit("%s not found: %s" % (kind, selector))
        if kind == "tab" and hit["id"] == me["tab_id"]:
            sys.exit("target tab is the supervisor's own tab")
    now = time.time()
    ttl = args.ttl if args.ttl and args.ttl > 0 else DEFAULT_TTL
    with registry(write=True) as reg:
        lease = next((x for x in reg["leases"]
                      if x["supervisor"]["terminal"] == term and x["scope"]["kind"] == kind
                      and x["scope"]["id"] == hit["id"]), None)
        renewed = lease is not None
        if renewed:
            lease["last_activity"] = now
            lease["ttl"] = ttl
            if kind == "agy_session" and getattr(args, "name", None):
                lease["scope"]["name"] = clean_name(args.name) or lease["scope"].get("name", "")
        else:
            lease = {
                "id": uuid.uuid4().hex[:12],
                "scope": {"kind": kind, "id": hit["id"], "name": clean_name(hit.get("name"))},
                "created_at": now, "last_activity": now, "ttl": ttl, "queue": [], "last_event": {},
                "seq": 0,
            }
            reg["leases"].append(lease)
        lease["supervisor"] = {
            "terminal": term, "tab": me["tab_id"], "tab_name": clean_name(me["tab_name"]),
            "workspace": me["ws_id"], "workspace_name": clean_name(me["ws_name"]),
        }
    ensure_timer(lease["id"])
    # Check terminal state strictly after persisting the lease to avoid race misses.
    if kind == "agy_session":
        hint = agy_session_turn_hint(hit["id"])
    if renewed:
        print("renewed lease %s: scope %s, expires in %s" % (lease["id"], scope_label(lease), human(ttl)))
        if hint:
            print(hint)
        return
    log("registered lease %s: scope %s, supervisor %s" % (lease["id"], scope_label(lease), clean_name(me["tab_name"]) or term[:12]))
    print("registered lease %s: scope %s, supervisor '%s', expires after %s idle" % (
        lease["id"], scope_label(lease), clean_name(me["tab_name"]) or term[:12], human(ttl)))
    if hint:
        print(hint)


def cmd_stop(args):
    term = None if args.all or args.id else supervisor_key(args.supervisor)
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
    for lease in removed:
        log("deregistered lease %s: scope %s (user stop)" % (lease["id"], scope_label(lease)))
        print("deregistered lease %s: scope %s" % (lease["id"], scope_label(lease)))
    if not removed:
        print("no matching leases to deregister")


def cmd_list(args):
    topo = snapshot()
    with registry(write=True) as reg:
        notices = tick(reg, topo, time.time())
        leases = reg["leases"]
    send_notices(notices)
    if args.json:
        print(json.dumps(leases, ensure_ascii=False, indent=1))
        return
    now = time.time()
    for lease in leases:
        sup = lease["supervisor"]
        print("lease %s  scope %s  supervisor '%s'  queued %d  expires in %s" % (
            lease["id"], scope_label(lease), sup.get("tab_name") or sup["terminal"][:12],
            len(lease["queue"]), human(lease.get("last_activity", now) + lease.get("ttl", DEFAULT_TTL) - now)))
        for item in lease["queue"]:
            print("    queued: %s (%s, %dx)" % (item["name"], clock(item["at"]), item.get("count", 1)))
        delivered = lease.get("last_delivered")
        if delivered:
            print("    last wake: %s (%s)" % (
                clock(delivered["at"]), ", ".join(delivered.get("names", [])) or "unknown"))
    if not leases:
        print("no active leases")


def cmd_tick(_args):
    topo = snapshot()
    with registry(write=True) as reg:
        before = len(reg["leases"])
        notices = tick(reg, topo, time.time())
        after = len(reg["leases"])
    send_notices(notices)
    print("checked %d lease(s), deregistered %d, remaining %d" % (before, before - after, after))


def cmd_timer(args):
    next_topo = 0.0
    while True:
        now = time.time()
        with registry(write=False) as reg:
            lease = next((x for x in reg["leases"] if x["id"] == args.id), None)
            remaining = lease.get("last_activity", 0) + lease.get("ttl", DEFAULT_TTL) - now if lease else 0
        if lease is None:
            return
        if remaining <= 0 or now >= next_topo:
            topo = snapshot()
            with registry(write=True) as reg:
                notices = tick(reg, topo, time.time())
                alive = any(x["id"] == args.id for x in reg["leases"])
            send_notices(notices)
            next_topo = time.time() + 300
            if not alive:
                return
        time.sleep(min(max(remaining, 1), 60))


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
    return "unavailable or incompatible (manual re-invoke mode; automatic wakeup requires cmux 2.0+ with 'session current snapshot')"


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
    print("registry %s (%d active lease(s))" % (REG, len(read_registry()["leases"])))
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


def main():
    parser = argparse.ArgumentParser(
        prog="agent-watchdog",
        description="Lease-based cross-agent supervision and turn-completion wakeup.",
    )
    sub = parser.add_subparsers(dest="cmd")

    worker = sub.add_parser("worker")
    worker.add_argument("--terminal")
    worker.add_argument("--agent-session")
    worker.add_argument("--agy-session")
    worker.add_argument("--session-name")
    worker.add_argument("--codex-session")
    worker.add_argument("--cwd")

    add = sub.add_parser("add", help="Register or renew a supervision lease")
    add.add_argument("--tab", help="Target cmux tab name or id")
    add.add_argument("--workspace", help="Target cmux workspace name or id")
    add.add_argument("--agy-session", help="External Antigravity session 36-char UUID")
    add.add_argument("--name", help="Display name override (with --agy-session)")
    add.add_argument("--supervisor", help="Supervisor term_... or conv:<uuid> (auto-detected by default)")
    add.add_argument("--ttl", type=int, help="Inactivity expiry seconds (default: 14400 = 4h)")

    stop = sub.add_parser("stop", help="Deregister active lease(s)")
    stop.add_argument("--id", help="Specific lease id")
    stop.add_argument("--supervisor", help="Supervisor id override")
    stop.add_argument("--all", action="store_true", help="Deregister all leases")

    listing = sub.add_parser("list", help="List leases and pending wake queues")
    listing.add_argument("--json", action="store_true", help="Output JSON")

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

    args = parser.parse_args()
    if args.cmd == "worker":
        cmd_worker(args)
    elif args.cmd == "add":
        cmd_add(args)
    elif args.cmd == "stop":
        cmd_stop(args)
    elif args.cmd == "list":
        cmd_list(args)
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
