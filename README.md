<p align="right">
  <strong>English</strong> · <a href="README.zh-CN.md">简体中文</a>
</p>

<p align="center">
  <sub><strong><a href="https://agenttools.cc/">Local-First Agent Toolkit</a></strong> · <a href="https://github.com/LittlePeter52012/agent-sync/tree/main/templates/hub">Agent Hub (template)</a> · <a href="https://github.com/LittlePeter52012/agent-sync">agent-sync</a> · <strong>agent-watchdog</strong> · <a href="https://github.com/LittlePeter52012/skill-router">skill-router</a></sub>
</p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/readme/agent-watchdog-hero-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/readme/agent-watchdog-hero-light.svg">
  <img alt="agent-watchdog — lease-based cross-agent supervision and turn-completion wakeup" src="assets/readme/agent-watchdog-hero-light.svg">
</picture>

<p align="center">
  <strong>Two-AI supervision loop: the CLI sends a wake cue when your worker agent finishes, drops, or stalls; a second AI reviewer follows the bundled rule to audit every requirement, send gaps back to re-check, and close on pass or escalate issues still open after two rejections in interactive mode.</strong>
</p>

<p align="center">
  <a href="https://github.com/LittlePeter52012/agent-watchdog/releases/latest"><img alt="Latest release" src="https://img.shields.io/github/v/release/LittlePeter52012/agent-watchdog?style=flat-square&color=0d9488"></a>
  <a href="LICENSE"><img alt="Apache-2.0 License" src="https://img.shields.io/badge/license-Apache--2.0-22c55e?style=flat-square"></a>
  <img alt="Python 3.9+ stdlib only" src="https://img.shields.io/badge/python-3.9%2B%20stdlib%20only-0891b2?style=flat-square">
  <img alt="macOS and Linux" src="https://img.shields.io/badge/platform-macOS%20%C2%B7%20Linux-64748b?style=flat-square">
  <img alt="Hook-first with local probe" src="https://img.shields.io/badge/design-hook--first%20%C2%B7%20local%20probe-0f766e?style=flat-square">
</p>

<p align="center">
  <a href="#why-agent-watchdog">Why</a> ·
  <a href="#60-second-quick-start">Quick start</a> ·
  <a href="#supported-agent-tools--presets">Supported tools</a> ·
  <a href="#portable-agent-skill--presets">Portable Agent</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#command-reference">Commands</a> ·
  <a href="#local-first-agent-toolkit-series">Series</a>
</p>

---

## Why agent-watchdog

When you hand a multi-step task to a coding agent (like Claude Code or Antigravity), it often **drops one or two requirements or declares "done" without verifying edge cases**. If you have a **second AI subscription** (for example, Codex reviewing Claude Code or Antigravity), that second AI can follow the bundled review rule to audit real deliverables, send concrete gaps back to the worker, and re-verify after fixes — **closing cleanly when all requirements pass, or escalating an unresolved issue after two rejections in interactive mode** (never looping forever).

<p align="center">
  <img alt="Two-AI supervision loop: CLI wakes Agent B on finish or drop; Agent B audits requirements per rule, returns missed items to re-check, and closes on pass or escalates to you after 2 tries on the same issue" src="assets/readme/agent-watchdog-story-en.png" width="100%">
</p>

Making that two-AI review loop reliable in practice usually breaks in three places:

- **Wasteful polling loops:** the supervisor spawns background `sleep` scripts that burn tokens, miss completions due to race conditions, or linger after the task closes.
- **Clobbered input:** blind keystroke injection overwrites a half-typed draft or interrupts an active review.
- **One-shot supervision:** after sending feedback once, the supervisor exits and never wakes when the worker finishes the fixes.

`agent-watchdog` uses only the Python 3.9+ standard library and needs no persistent daemon. The **CLI** manages leases, hooks, low-frequency probes and read-only review snapshots. It queues wake cues while the supervisor is busy or has a draft and supports authorized feedback to the original cmux terminal. The **supervisor** follows the bundled `SKILL.md` or rule preset to verify deliverables, batch feedback and recheck the work. By default, escalate an issue that remains unresolved after two rejections. In explicitly delegated unattended mode, stop at six rejections per issue or three consecutive rounds without substantive progress, whichever comes first. The supervisor tracks these limits separately from transport permissions.

## What makes it different

| Capability | How `agent-watchdog` handles it |
|---|---|
| **Scoped leases** | Watch a single `cmux` tab or `tmux` window (`--tab`), a `tmux` pane (`--pane`), an entire workspace/session (`--workspace`), or an external session UUID (`--claude-session`, `--codex-session`, `--agy-session`) |
| **Hook-first + liveness fallback** | Sub-second turn-completion hooks (with subagent & nested CLI call-chain filtering, bounded `(session, turn)` dedupe, and reused-terminal session verification) paired with a local read-only per-lease timer probe (`--probe 120`, `--stall 1800`, 90m grace for active `Compacting`/`xhigh`/test runs) that catches transport disconnects (`stream disconnected`, `API Error: fetch failed`), missed hooks, and stalls — ignoring completed spinner summaries, idle resizes, and Codex `↳ Recap:` auto-refreshes, while tracking disk-script drift on long-lived timers |
| **Multi-terminal backends** | Works across **`cmux 2.0+`** (terminal & native conversation tabs), universal **`tmux`** (any macOS/Linux terminal: Terminal.app, iTerm2, Ghostty, WezTerm, VS Code terminal, SSH), and **plain terminals (`inbox` + `wait`/`ack`)** without any multiplexer |
| **Draft-safe delivery** | Verifies cursor + prompt + separator/placeholder before sending keystrokes (supports Claude Code IDE `[⧉ ...]` badges, multiline drafts, and attachment drafts) |
| **3-phase locking** | Short registry lock + per-supervisor delivery lock + sequence-numbered queue subtraction — concurrent wakes merge cleanly and mid-flight events are never dropped |
| **Multi-tool presets** | Built-in adapters for **Claude Code**, **Codex**, **Antigravity**, **Gemini CLI**, **Cursor**, and **OpenCode** with `--dry-run`, automatic backup, and clean `uninstall` |
| **Portable supervisor agent** | Ships as a Claude Code plugin, universal `SKILL.md`, Claude subagent, Cursor `.mdc`, Copilot instructions, and EN/ZH global rules |

## 60-second quick start

**Requirements:** macOS or Linux, Bash, Git, and Python 3.9+ (stdlib only — `/usr/bin/python3` on macOS works out of the box).

**Multi-terminal transport backends (`--backend auto|cmux|tmux|inbox`):**

| Backend | Works in | What you get |
|---|---|---|
| **`tmux`** | Any macOS/Linux terminal (Terminal.app, iTerm2, Ghostty, WezTerm, VS Code, SSH) | Auto-detected via `$TMUX_PANE`; supports `--pane`, `--tab` (window), `--workspace` (session), read-only `capture-pane` probing, conservative draft/copy-mode/`synchronize-panes` guard, and `send-keys` wakeup |
| **`cmux`** | `cmux 2.0+` (`cmux-tui` with `session current snapshot`) | Terminal and native conversation wakeups with draft checks. Verified terminal-to-terminal review is opt-in. |
| **`inbox`** | Any plain terminal (zero multiplexer required) | Works with `--claude-session <uuid>` / `--codex-session <uuid>` / `--agy-session <uuid>`, writes wake cues to `$STATE/inbox/` without desktop alerts, cleans up orphan `wait-*.fifo`/`.lock` files on expiry/stop, and pairs with `agent-watchdog wait --ack` |

### 1. Install the CLI

```bash
git clone https://github.com/LittlePeter52012/agent-watchdog.git ~/.local/share/agent-watchdog
mkdir -p ~/.local/bin
ln -sf ~/.local/share/agent-watchdog/bin/agent-watchdog ~/.local/bin/agent-watchdog
export PATH="$HOME/.local/bin:$PATH"   # add to your shell profile if needed
```

### 2. Preview and install turn-completion hooks

```bash
# Inspect all supported adapters and verification tiers
agent-watchdog adapters

# Preview changes without modifying any file (defaults to --tools auto)
agent-watchdog install --tools auto --dry-run

# Install hooks for detected tools (backs up existing files before editing; idempotent)
agent-watchdog install --tools auto

# Verify health (bare `doctor` checks the same auto-detected scope; use `--tools` to override)
agent-watchdog doctor
```

### 3. Register a supervision lease

Run inside your supervisor terminal (`tmux` pane, `cmux` tab/conversation, or any plain terminal):

```bash
# In tmux (any macOS/Linux terminal — auto-detects $TMUX_PANE)
agent-watchdog add --pane "%1"
agent-watchdog add --tab "worker-window"        # watches all non-supervisor panes in the window

# In cmux 2.0+
agent-watchdog add --tab "feature-worker"
agent-watchdog add --workspace "release-prep"

# In any plain terminal (zero multiplexer required — inbox + wait/ack)
agent-watchdog add --backend inbox --claude-session "11112222-3333-4444-5555-666677778888" --name "ide-fix"
agent-watchdog add --backend inbox --codex-session "33334444-5555-6666-7777-88889999aaaa" --name "codex-fix"
agent-watchdog wait --ack                       # wait for and acknowledge one cue

# External Antigravity App / IDE session (works with cmux, tmux, or inbox)
agent-watchdog add --agy-session "12345678-1234-1234-1234-123456789abc" --name "release-check"
```

Check status or stop anytime:

```bash
agent-watchdog list
agent-watchdog stop
```

### Send one verified correction to a cmux terminal

Routine completions, queued wakeups and lease expiry stay with the supervisor. Reserve requests for human attention for decisions the supervisor cannot make or recover from on its own.

Leases are read-only by default. If the user wants the supervisor to return verified defects to the original terminal, enable replies explicitly on a `cmux` tab or workspace lease. The supervisor must run in a cmux terminal with a verifiable session. Use the returned lease ID, target terminal ID and full session UUID.

```bash
agent-watchdog add --backend cmux --tab "$TAB" --allow-reply
agent-watchdog cmux-reply --id "$ID" --target "$TERM_ID" --session "$TARGET_UUID"
agent-watchdog cmux-reply --id "$ID" --target "$TERM_ID" --session "$TARGET_UUID" --turn "$TURN" < "$DRAFT"
```

The second command only inspects the target. Check that this is still the turn you reviewed before using its token as `TURN`. Send a short UTF-8 review from stdin (up to 3,500 bytes). Line breaks are folded into a single message. Changes in session, scope or turn, ongoing work, drafts and uncertain identity block delivery. Confirm the receipt ID in the original session's input before counting the reply. Never retry an ambiguous submission. Review the next deliverable when the supervisor wakes. Renew without `--allow-reply` to disable replies. Native conversation tabs, `tmux` and `inbox` keep their existing wakeup paths.

### Resume a review without rereading the session

After checking the lease and queue with `agent-watchdog list`, run `agent-watchdog status-block --id "$ID"`. Both review commands are read-only. They never advance a cursor on disk, acknowledge events, change a lease, or open a reply channel. Supply the deliverables and Markdown checklist once and keep the verified JSON snapshot outside the project.

```bash
BASE=$(mktemp)
agent-watchdog status-block --id "$ID" --file ./report.md --file ./result.csv \
  --checklist "$HOME/review.md" --json > "$BASE"
agent-watchdog diff-since --id "$ID" --since "$BASE"
```

- To use just `--id`, keep the verified snapshot as `review-$ID.json` in the state directory (default `~/.local/state/agent-watchdog`). Use `--target` and separate `--since` files for multi-target leases. Snapshots contain local paths and short excerpts. Keep them private.
- An open item such as `- [ ] [R=2 N=1] Verify receipt` carries the supervisor's per-issue rejections and consecutive rounds without progress. Check it off with `[x]`. Machine counters are separate. A submission alone proves only transport acceptance. A question mark means unrecorded. Missing files, unavailable logs and unconfigured checklists require independent verification.
- The initial cursor covers the last 256 KiB of the exact local Codex, Claude or Antigravity session. A delta reads up to 1 MiB of complete new records and shows up to three assistant excerpts. Treat those as leads. Track up to 64 files. Unchanged device, inode, size, mtime and ctime allow reuse of SHA-256. Text output shows eight paths and eight open items at most. JSON keeps all hashes.
- For the next checkpoint, redirect `diff-since … --json` to a **different** private file. If `assistant.more` is true, pass that page to `--since` for the next page. An incomplete line stays pending (`partial`). Inspect skipped records or gaps directly. On rotation, truncation or target change, set aside the old baseline and verify again. Advance the baseline only after reviewing the evidence.

## Supported agent tools & presets

A temporary cmux workspace also exercised disconnects, queued delivery, late hooks and consecutive turns with simulated terminal output and transcript fixtures. Live model connections were left intact.

The [isolated regression suite](tests/) covers six adapters and three transports (`cmux`, `tmux`, `inbox`) (temporary `HOME`, isolated mocked `cmux`/`tmux`, Python 3.9 & 3.12+, including paths with spaces, sibling-hook preservation, multi-pane `tmux` routing & draft/copy-mode guards, plain-terminal `inbox` `wait`/`ack`, completion-line & resize-safe stall probing, subagent/nested CLI call-chain filtering & bounded turn dedupe, reused-terminal Antigravity session verification, Codex `↳ Recap:` idle guard, orphan `wait-*.fifo`/`.lock` cleanup, long-lived timer script-mtime drift reporting, and external `--claude-session` / `--codex-session` / `--agy-session` state machines). We explicitly separate where core logic originated from what has been tested on the extracted public package itself:

| Tool | Adapter ID | Config target | Hook event | Public verification & boundary |
|---|---|---|---|---|
| **Claude Code** | `claude` | `~/.claude/settings.json` | `hooks.Stop` | **Core · Isolated unit tests passed** (logic migrated from a private `cmux 2.0` workflow live-tested on Claude Code; live E2E of the extracted public package pending) |
| **Codex** | `codex` | `~/.codex/hooks.json` | `hooks.Stop` | **Core · Isolated unit tests passed** (logic migrated from a private `cmux 2.0` workflow live-tested on Codex + `acpmux` pool; restart existing Codex sessions once after `install`; public live E2E pending) |
| **Antigravity** | `antigravity` | `~/.gemini/config/hooks.json` | `agent-watchdog.{Stop, turn-completion}` | **Core · Isolated unit tests passed** (logic migrated from a private `cmux 2.0` workflow live-tested on Antigravity + `--agy-session` UUID; public live E2E pending) |
| **Gemini CLI** | `gemini` | `~/.gemini/settings.json` | `hooks.AfterAgent` | **Preset · Schema & isolated unit tests passed** (preserves existing hooks, 5000ms timeout; live E2E pending) |
| **Cursor** | `cursor` | `~/.cursor/hooks.json` | `hooks.stop` | **Preset · Schema & isolated unit tests passed** (`version: 1` format, preserves sibling hooks; standalone IDE outside `cmux 2.0+` uses manual re-invoke; live E2E pending) |
| **OpenCode** | `opencode` | `~/.config/opencode/plugins/agent-watchdog.js` | `event: session.idle` | **Preset · Schema & isolated unit tests passed** (managed ESM plugin with ownership marker; refuses to overwrite user files; live OpenCode TUI test pending) |

> [!NOTE]
> **Transport & wakeup boundary:** Direct turn-completion injection works across universal **`tmux`** (any macOS/Linux terminal) and compatible **`cmux 2.0+`** (`cmux --json session current snapshot`). Outside both multiplexers, use the built-in **`inbox`** backend (`--backend inbox` + `agent-watchdog wait --ack`) for external `--claude-session` / `--codex-session` / `--agy-session` UUIDs, or fall back to manual re-invocation with the portable Skill/rule presets below instead of spawning polling scripts.

## Portable Agent Skill & presets

You can migrate the **Watchdog Supervisor** workflow (read-only verification, two-tier rejection standard, batched handbacks, escalation cap, compact standby cursor) into almost any AI coding agent:

- **Claude Code Plugin Marketplace:**
  ```text
  /plugin marketplace add LittlePeter52012/agent-watchdog
  /plugin install agent-watchdog@agent-watchdog
  ```
- **Universal Agent Skill (`SKILL.md`):** copy [`skills/agent-watchdog/SKILL.md`](skills/agent-watchdog/SKILL.md) into `~/.claude/skills/`, `~/.codex/skills/`, `~/.agents/skills/`, `~/.cursor/skills/`, `~/.gemini/skills/`, `~/.config/opencode/skills/`, or manage it across all tools with [`agent-sync`](https://github.com/LittlePeter52012/agent-sync).
- **Claude Code Read-Only Subagent:** copy [`presets/claude-agent/watchdog.md`](presets/claude-agent/watchdog.md) to `~/.claude/agents/watchdog.md`.
- **Drop-in Global Rules:** [`presets/rules/agent-watchdog-rule.en.md`](presets/rules/agent-watchdog-rule.en.md) · [`presets/rules/agent-watchdog-rule.zh-CN.md`](presets/rules/agent-watchdog-rule.zh-CN.md) (for `CLAUDE.md`, `AGENTS.md`, `GEMINI.md`, or `agent-sync` Hub `rules/`).
- **Cursor Rule Preset:** [`presets/cursor/agent-watchdog.mdc`](presets/cursor/agent-watchdog.mdc).
- **GitHub Copilot Instructions Preset:** [`presets/copilot/agent-watchdog.instructions.md`](presets/copilot/agent-watchdog.instructions.md).
- **OpenCode Plugin Preset:** [`presets/opencode-plugin/agent-watchdog.js`](presets/opencode-plugin/agent-watchdog.js).

## How it works

`agent-watchdog` separates **wakeup signaling (CLI)** from **auditing & handback (Supervisor AI rule)**:

1. **Lease-first ordering:** `agent-watchdog add` atomically persists the lease and starts a lightweight per-lease expiry timer (exits automatically on `stop`, scope closure, or 4h idle).
2. **Hook startup.** With an empty lease registry, `agent-watchdog hook` returns `0` without starting a worker. With active leases, it filters subagent payloads and nested or non-interactive CLI subtasks (`-p`/`exec`/`AGENT_WATCHDOG_SUBTASK=1`) before delegating bounded `(session, turn)` deduplication to a detached worker.
3. **Draft-safe delivery:** For terminal supervisors, `agent-watchdog` reads screen cursor details, verifies the prompt marker (`❯`, `›`, `>`) and separator/placeholder, sends a harmless `End` key check, and only injects the wake cue if nothing is typed. For `cmux` conversation tabs, it checks `session-idle-facts-v1`, `hasDraft`, and attachment draft manifests before using native `cmux agent send`.
4. **Cues, not commands:** Wakeup messages (`[Watchdog Wake] ...`, or Chinese `【监军唤醒】...` when `AGENT_WATCHDOG_LANG=zh`) explicitly mark themselves as cues. Supervisors verify an active lease via `agent-watchdog list` before auditing deliverables read-only.

### Empty-lease hook timing

One macOS 27.2.1 arm64 run on 2026-12-30, **median / P95 wall time in ms**. Each entry started a new process in a temporary home with an empty lease registry and a complete Stop payload on closed stdin. We discarded two warmups per entry and interleaved 30 runs per entry. Direct invokes `python -I …/agent_watchdog.py hook`. The generated command includes the installer's `/bin/sh` wrapper. The CLI column uses the default symlinked `agent-watchdog hook` entry.

| Interpreter | Direct | Generated hook | CLI |
|---|---:|---:|---:|
| Python 3.9.6 | 62.0 / 63.7 | 66.0 / 67.6 | 71.8 / 74.4 |
| Python 3.12.12 | 37.0 / 39.4 | 41.6 / 42.8 | — |

Timings vary with the host, load, startup caches and stdin readiness. A previous audit measured 108–167 ms. These samples exclude active leases, worker execution and end-to-end notification latency.

## Command reference

| Command | Description |
|---|---|
| `agent-watchdog adapters [--json]` | List all 6 hook adapters, config paths, install state, and verification tier |
| `agent-watchdog install [--tools auto\|core\|all\|a,b] [--dry-run]` | Idempotently merge turn-completion hooks (defaults to `auto`; backs up existing files first) |
| `agent-watchdog uninstall [--tools all\|a,b] [--dry-run]` | Cleanly remove only `agent-watchdog` hooks, preserving unrelated hooks |
| `agent-watchdog doctor [--tools auto\|core\|all\|a,b]` | Verify hook installation for the selected scope (defaults to `auto`), `cmux`/`tmux`/`inbox` readiness, active leases, and whether any running timer predates the script on disk |
| `agent-watchdog add --pane <id> \| --tab <target> \| --workspace <target> \| --claude-session <uuid> \| --codex-session <uuid> \| --agy-session <uuid>` | Register or renew a supervision lease (`--backend`, `--ttl`, `--probe`, `--stall`, `--supervisor`, `--name`) |
| `agent-watchdog status-block --id <lease> [--target <key>] [--file <path>]… [--checklist <path>] [--json]` | Read the current cursor, file fingerprints, open items and counters |
| `agent-watchdog diff-since --id <lease> [--since <snapshot>] [--json]` | Read new assistant excerpts and changed fingerprints since a saved review |
| `agent-watchdog list [--json]` | Run expiry/closure checks and list active leases, pending queues, timer staleness, and last wake |
| `agent-watchdog cmux-reply --id <lease> --target <terminal> --session <uuid> [--turn <token>]` | Check a cmux terminal or submit one review from stdin on a lease with `--allow-reply` |
| `agent-watchdog wait [--id <lease>] [--timeout <sec>] [--ack] [--json]` | Read the oldest unconfirmed event for the lease. Without `--ack`, the next call returns it again. Timeout exits `2` |
| `agent-watchdog ack (--id <lease> \| --all)` | Acknowledge all events currently pending for one lease or all leases |
| `agent-watchdog stop [--id <lease> \| --all]` | Deregister lease(s) and clean up orphan `wait-*.fifo`/`.lock` files without killing unrelated PIDs |
| `agent-watchdog tick` | Run expiry, scope-closure, and orphan wait-file cleanup checks only |
| `agent-watchdog version` | Print CLI version |

**Environment variables:**
- `AGENT_WATCHDOG_STATE_DIR` — state directory for `leases.json`, locks, and `events.log` (default: `~/.local/state/agent-watchdog`)
- `AGENT_WATCHDOG_LANG` — wakeup language: `en` (default) or `zh` (`【监军唤醒】...`)
- `AGENT_WATCHDOG_PYTHON` — override Python interpreter path (default: `/usr/bin/python3` if present, else `python3`)
- `AGENT_WATCHDOG_SUBTASK` — set to `1` in custom wrapper scripts to mark child CLI runs as subtasks so they never inherit parent terminal leases

## Local-First Agent Toolkit Series

> **Configure once. Work across agents. Stay in control.**  
> Create your private **Agent Hub** with `agent-sync init`, share your setup across coding agents with [`agent-sync`](https://github.com/LittlePeter52012/agent-sync), and let **`agent-watchdog`** wake your reviewer when work finishes or needs attention. Optional companion: [`skill-router`](https://github.com/LittlePeter52012/skill-router) helps your agents discover local Skills in `<50ms`.

<p align="center">
  <img alt="Local-First Agent Toolkit: Private Agent Hub, agent-sync, agent-watchdog, and optional skill-router" src="assets/readme/toolkit-series-en.png" width="100%">
</p>

| Component | Visibility | Role in the series |
|---|---|---|
| [Agent Hub](https://github.com/LittlePeter52012/agent-sync/tree/main/templates/hub) (`~/.config/agent-hub`) | **Private** (on your machine) | **Define:** your personal Skills allowlist, shared MCP definitions, and global rules initialized cleanly via `agent-sync init` |
| [agent-sync](https://github.com/LittlePeter52012/agent-sync) | Open Source | **Sync:** distributes Skills, MCP servers, rules, and capability ownership from your private Hub across 8+ agents |
| **`agent-watchdog`** (this repo) | Open Source | **Watch:** lease-based turn-completion hooks, local disconnect/stall probes, draft-safe wakeup, and portable read-only review presets |
| [skill-router](https://github.com/LittlePeter52012/skill-router) (`skrt`) | Open Source · Optional | **Discover:** indexes synced local Skill directories and routes 300+ Skills in `<50ms` |

> **Your configuration always stays yours.** Public repositories ship only generic tools and clean starter templates. `agent-sync init` creates an empty private Hub on your machine, and credentials remain inside each product's own authentication store. `agent-watchdog` works fully standalone and can also have its Skill and rule presets distributed across agents via `agent-sync`.

## Development & security

Run the isolated test suite (uses temporary `HOME` and mocked `cmux`, never touches live configs or leases):

```bash
python3 -m unittest discover -s tests -v
```

Security reporting instructions are in [SECURITY.md](SECURITY.md).

## License

`agent-watchdog` (`main` branch) is licensed under the [Apache License, Version 2.0](LICENSE) (`Apache-2.0`), with informational attribution in [NOTICE](NOTICE).
Copyright © 2026 LittlePeter52012.

Under Section 4 of the Apache License 2.0, redistributions (with or without modifications) must include a copy of [LICENSE](LICENSE), prominent notices on any modified files, and applicable copyright/attribution notices in source form; distributed derivative works must include a readable copy of applicable attribution notices from [NOTICE](NOTICE) in a `NOTICE` file, accompanying source/documentation, or a third-party notices display (private use or modification alone does not trigger redistribution notice obligations, and `NOTICE` does not add terms to the License). This license does not grant trademark rights (Section 6). Earlier releases (including `v0.2.1`) remain under each tag's original `AGPL-3.0-only` `LICENSE`.
