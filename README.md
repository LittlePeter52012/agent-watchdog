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
  <strong>Two-AI supervision loop: the CLI sends a wake cue when your worker agent finishes, drops, or stalls; a second AI reviewer follows the bundled rule to audit every requirement, send gaps back to re-check, and close on pass or escalate to you if the same issue fails twice.</strong>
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

When you hand a multi-step task to a coding agent (like Claude Code or Antigravity), it often **drops one or two requirements or declares "done" without verifying edge cases**. If you have a **second AI subscription** (for example, Codex reviewing Claude Code or Antigravity), that second AI can follow the bundled review rule to audit real deliverables, send concrete gaps back to the worker, and re-verify after fixes — **closing cleanly when all requirements pass, or stopping and escalating to you if the same issue fails twice** (never looping forever).

<p align="center">
  <img alt="Two-AI supervision loop: CLI wakes Agent B on finish or drop; Agent B audits requirements per rule, returns missed items to re-check, and closes on pass or escalates to you after 2 tries on the same issue" src="assets/readme/agent-watchdog-story-en.png" width="100%">
</p>

Making that two-AI review loop reliable in practice usually breaks in three places:

- **Wasteful polling loops:** the supervisor spawns background `sleep` scripts that burn tokens, miss completions due to race conditions, or linger after the task closes.
- **Clobbered input:** blind keystroke injection overwrites a half-typed draft or interrupts an active review.
- **One-shot supervision:** after sending feedback once, the supervisor exits and never wakes when the worker finishes the fixes.

`agent-watchdog` cleanly separates the **CLI wake layer** from the **Supervisor AI review rule** (Python 3.9+ stdlib only, **zero third-party dependencies**, no persistent daemon): the **CLI only sends a wake cue** via scoped leases, turn-completion hooks, and a local read-only probe (queueing politely if the supervisor is busy or has a draft); the **Supervisor AI** follows the bundled `SKILL.md`/rule preset to audit read-only, send batched feedback back to the worker, and stop on pass or after 2 rejections on the same issue.

## What makes it different

| Capability | How `agent-watchdog` handles it |
|---|---|
| **Scoped leases** | Watch a single `cmux` tab (`--tab`), an entire workspace (`--workspace`), an external Antigravity session (`--agy-session <uuid>`), or an external Claude Code session in Antigravity IDE / VS Code (`--claude-session <uuid>`) |
| **Hook-first + liveness fallback** | Sub-second turn-completion hooks paired with a local read-only per-lease timer probe (`--probe 120`, `--stall 1800`, 90m grace for `Compacting`/`xhigh`) that catches transport disconnects (`stream disconnected`, `API Error: fetch failed`), missed hooks, and stalls — zero extra daemons, zero target keystrokes |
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
| **`cmux`** | `cmux 2.0+` (`cmux-tui` with `session current snapshot`) | Full terminal & native conversation tab supervision, `End`-key draft verification, and `cmux attention` |
| **`inbox`** | Any plain terminal (zero multiplexer required) | Works with `--claude-session <uuid>` / `--agy-session <uuid>`, writes wake cues to `$STATE/inbox/` + optional OS notification, and pairs with `agent-watchdog wait --ack` |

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
agent-watchdog wait --ack                       # blocks until turn end / disconnect / stall

# External Antigravity App / IDE session (works with cmux, tmux, or inbox)
agent-watchdog add --agy-session "12345678-1234-1234-1234-123456789abc" --name "release-check"
```

Check status or stop anytime:

```bash
agent-watchdog list
agent-watchdog stop
```

## Supported agent tools & presets

A temporary cmux workspace also exercised disconnects, queued delivery, late hooks and consecutive turns with simulated terminal output and transcript fixtures. Live model connections were left intact.

All six adapters and three transport backends (`cmux`, `tmux`, `inbox`) in this public `v0.3.0` package are verified by **43 isolated unit/regression tests** (temporary `HOME`, isolated mocked `cmux`/`tmux`, Python 3.9 & 3.12+, including paths with spaces, sibling-hook preservation, multi-pane `tmux` routing & draft/copy-mode guards, plain-terminal `inbox` `wait`/`ack`, disconnect/missed-hook/stall probing, and external `--claude-session` / `--agy-session` state machines). We explicitly separate where core logic originated from what has been tested on the extracted public package itself:

| Tool | Adapter ID | Config target | Hook event | Public `v0.2.2` verification & boundary |
|---|---|---|---|---|
| **Claude Code** | `claude` | `~/.claude/settings.json` | `hooks.Stop` | **Core · Isolated unit tests passed** (logic migrated from a private `cmux 2.0` workflow live-tested on Claude Code; live E2E of the extracted public package pending) |
| **Codex** | `codex` | `~/.codex/hooks.json` | `hooks.Stop` | **Core · Isolated unit tests passed** (logic migrated from a private `cmux 2.0` workflow live-tested on Codex + `acpmux` pool; restart existing Codex sessions once after `install`; public live E2E pending) |
| **Antigravity** | `antigravity` | `~/.gemini/config/hooks.json` | `agent-watchdog.{Stop, turn-completion}` | **Core · Isolated unit tests passed** (logic migrated from a private `cmux 2.0` workflow live-tested on Antigravity + `--agy-session` UUID; public live E2E pending) |
| **Gemini CLI** | `gemini` | `~/.gemini/settings.json` | `hooks.AfterAgent` | **Preset · Schema & isolated unit tests passed** (preserves existing hooks, 5000ms timeout; live E2E pending) |
| **Cursor** | `cursor` | `~/.cursor/hooks.json` | `hooks.stop` | **Preset · Schema & isolated unit tests passed** (`version: 1` format, preserves sibling hooks; standalone IDE outside `cmux 2.0+` uses manual re-invoke; live E2E pending) |
| **OpenCode** | `opencode` | `~/.config/opencode/plugins/agent-watchdog.js` | `event: session.idle` | **Preset · Schema & isolated unit tests passed** (managed ESM plugin with ownership marker; refuses to overwrite user files; live OpenCode TUI test pending) |

> [!NOTE]
> **Automatic wakeup boundary:** Automatic turn-completion injection requires a compatible `cmux 2.0+` build (`cmux --json session current snapshot`) and a supervisor running in a `cmux` terminal or conversation tab. Outside compatible `cmux` hosts (including `v0.65.x` builds or standalone IDE panels), use the portable Skill/rule presets below — the supervisor explicitly reports that automatic wakeup is unavailable and falls back cleanly to manual re-invocation instead of spawning polling scripts.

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
2. **Ultra-fast hook path:** When a target ends its turn, `agent-watchdog hook` exits `0` immediately (<40 ms) if no leases are active; otherwise it spawns a detached one-shot worker and returns immediately so the host agent never blocks.
3. **Draft-safe delivery:** For terminal supervisors, `agent-watchdog` reads screen cursor details, verifies the prompt marker (`❯`, `›`, `>`) and separator/placeholder, sends a harmless `End` key check, and only injects the wake cue if nothing is typed. For `cmux` conversation tabs, it checks `session-idle-facts-v1`, `hasDraft`, and attachment draft manifests before using native `cmux agent send`.
4. **Cues, not commands:** Wakeup messages (`[Watchdog Wake] ...`, or Chinese `【监军唤醒】...` when `AGENT_WATCHDOG_LANG=zh`) explicitly mark themselves as cues. Supervisors verify an active lease via `agent-watchdog list` before auditing deliverables read-only.

## Command reference

| Command | Description |
|---|---|
| `agent-watchdog adapters [--json]` | List all 6 hook adapters, config paths, install state, and verification tier |
| `agent-watchdog install [--tools auto\|core\|all\|a,b] [--dry-run]` | Idempotently merge turn-completion hooks (defaults to `auto`; backs up existing files first) |
| `agent-watchdog uninstall [--tools all\|a,b] [--dry-run]` | Cleanly remove only `agent-watchdog` hooks, preserving unrelated hooks |
| `agent-watchdog doctor [--tools auto\|core\|all\|a,b]` | Verify hook installation for the selected scope (defaults to `auto`), `cmux` snapshot capability, and active leases |
| `agent-watchdog add --tab <target> \| --workspace <target> \| --agy-session <uuid> \| --claude-session <uuid>` | Register or renew a supervision lease (`--ttl`, `--probe`, `--stall`, `--supervisor`, `--name`) |
| `agent-watchdog list [--json]` | Run expiry/closure checks and list active leases, pending queues, and last wake |
| `agent-watchdog stop [--id <lease> \| --all]` | Deregister lease(s) without killing unrelated PIDs |
| `agent-watchdog tick` | Run expiry and scope-closure checks only |
| `agent-watchdog version` | Print CLI version |

**Environment variables:**
- `AGENT_WATCHDOG_STATE_DIR` — state directory for `leases.json`, locks, and `events.log` (default: `~/.local/state/agent-watchdog`)
- `AGENT_WATCHDOG_LANG` — wakeup language: `en` (default) or `zh` (`【监军唤醒】...`)
- `AGENT_WATCHDOG_PYTHON` — override Python interpreter path (default: `/usr/bin/python3` if present, else `python3`)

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
