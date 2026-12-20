<p align="right">
  <strong>English</strong> · <a href="README.zh-CN.md">简体中文</a>
</p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/readme/agent-watchdog-hero-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/readme/agent-watchdog-hero-light.svg">
  <img alt="agent-watchdog — lease-based cross-agent supervision and turn-completion wakeup" src="assets/readme/agent-watchdog-hero-light.svg">
</picture>

<p align="center">
  <strong>Event-driven, lease-based cross-agent supervision and turn-completion wakeup for AI coding agents.</strong>
</p>

<p align="center">
  <a href="https://github.com/LittlePeter52012/agent-watchdog/releases/latest"><img alt="Latest release" src="https://img.shields.io/github/v/release/LittlePeter52012/agent-watchdog?style=flat-square&color=0d9488"></a>
  <a href="LICENSE"><img alt="AGPL-3.0-only License" src="https://img.shields.io/badge/license-AGPL--3.0--only-22c55e?style=flat-square"></a>
  <img alt="Python 3.9+ stdlib only" src="https://img.shields.io/badge/python-3.9%2B%20stdlib%20only-0891b2?style=flat-square">
  <img alt="macOS and Linux" src="https://img.shields.io/badge/platform-macOS%20%C2%B7%20Linux-64748b?style=flat-square">
  <img alt="Zero polling" src="https://img.shields.io/badge/design-zero%20polling-0f766e?style=flat-square">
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

When one AI coding agent supervises or reviews another long-running agent task, naive setups break in three ways:

- **Wasteful polling loops:** agents spawn background `sleep` scripts that burn tokens, miss turn completions due to race conditions, or linger after the task closes.
- **Clobbered input:** blind keystroke injection overwrites the user's half-typed prompt or interrupts an active response.
- **One-shot supervision:** after one review round, the supervisor exits and never wakes when the worker finishes the requested fixes.

`agent-watchdog` replaces polling with **scoped leases + native turn-completion hooks** (Python 3.9+ standard library only, **zero third-party dependencies**, no persistent daemon). When any watched target finishes a turn, its hook wakes the supervisor *only if* the supervisor is idle and its input box is empty — otherwise the event queues cleanly and flushes automatically when the supervisor finishes its own turn.

## What makes it different

| Capability | How `agent-watchdog` handles it |
|---|---|
| **Scoped leases** | Watch a single `cmux` tab (`--tab`), an entire workspace (`--workspace`), or an external Antigravity session (`--agy-session <uuid>`) |
| **Terminal & conversation supervisors** | Supports both terminal supervisors and native `cmux` conversation tabs (`session-idle-facts-v1` + `agent send`) |
| **Draft-safe delivery** | Verifies cursor + prompt + separator/placeholder before sending keystrokes (supports Claude Code IDE `[⧉ ...]` badges, multiline drafts, and attachment drafts) |
| **3-phase locking** | Short registry lock + per-supervisor delivery lock + sequence-numbered queue subtraction — concurrent wakes merge cleanly and mid-flight events are never dropped |
| **Multi-tool presets** | Built-in adapters for **Claude Code**, **Codex**, **Antigravity**, **Gemini CLI**, **Cursor**, and **OpenCode** with `--dry-run`, automatic backup, and clean `uninstall` |
| **Portable supervisor agent** | Ships as a Claude Code plugin, universal `SKILL.md`, Claude subagent, Cursor `.mdc`, Copilot instructions, and EN/ZH global rules |

## 60-second quick start

**Requirements:** macOS or Linux, Bash, Git, Python 3.9+ (stdlib only — `/usr/bin/python3` on macOS works out of the box), and [cmux](https://github.com/manaflow-ai/cmux) for automatic terminal/conversation wakeup. The portable Skill and rule presets work in any AI coding agent even without `cmux` (with explicit manual re-invoke fallback).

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

# Preview changes without modifying any file
agent-watchdog install --tools auto --dry-run

# Install hooks (backs up existing files before editing; idempotent)
agent-watchdog install --tools auto

# Verify health
agent-watchdog doctor
```

### 3. Register a supervision lease

Run inside your supervisor tab (terminal or `cmux` conversation):

```bash
agent-watchdog add --tab "feature-worker"
# or watch an entire workspace
agent-watchdog add --workspace "release-prep"
# or watch an external Antigravity App / IDE session
agent-watchdog add --agy-session "12345678-1234-1234-1234-123456789abc" --name "release-check"
```

Check status or stop anytime:

```bash
agent-watchdog list
agent-watchdog stop
```

## Supported agent tools & presets

We clearly separate **live end-to-end verified** adapters from **schema & unit-tested presets** so there are no surprises:

| Tool | Adapter ID | Config target | Hook event | Status & verification boundary |
|---|---|---|---|---|
| **Claude Code** | `claude` | `~/.claude/settings.json` | `hooks.Stop` | **Core · Real E2E verified** (cmux terminal + conversation, IDE badge draft protection) |
| **Codex** | `codex` | `~/.codex/hooks.json` | `hooks.Stop` | **Core · Real E2E verified** (cmux terminal + `acpmux` pool + app-server 3-tier resolution; restart existing Codex sessions once after `install`) |
| **Antigravity** | `antigravity` | `~/.gemini/config/hooks.json` | `agent-watchdog.{Stop, turn-completion}` | **Core · Real E2E verified** (cmux terminal/conversation + external `--agy-session` UUID) |
| **Gemini CLI** | `gemini` | `~/.gemini/settings.json` | `hooks.AfterAgent` | **Preset · Schema & unit verified** (preserves existing hooks, 5000ms timeout; live E2E inside cmux terminal pending broader user testing) |
| **Cursor** | `cursor` | `~/.cursor/hooks.json` | `hooks.stop` | **Preset · Schema & unit verified** (`version: 1` format, preserves sibling hooks; live Cursor IDE hook trigger outside cmux requires manual re-invoke) |
| **OpenCode** | `opencode` | `~/.config/opencode/plugins/agent-watchdog.js` | `event: session.idle` | **Preset · Schema & unit verified** (managed ESM plugin with ownership marker; refuses to overwrite user files; live OpenCode TUI test pending) |

> [!NOTE]
> **Automatic wakeup boundary:** Automatic turn-completion injection requires the supervisor to run in a `cmux` terminal or `cmux` conversation tab. Outside `cmux` (e.g., standalone IDE panels), use the portable Skill/rule presets below — the supervisor explicitly reports that automatic wakeup is unavailable and falls back cleanly to manual re-invocation instead of spawning polling scripts.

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

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/readme/agent-watchdog-arch-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/readme/agent-watchdog-arch-light.svg">
  <img alt="agent-watchdog event-driven architecture diagram" src="assets/readme/agent-watchdog-arch-light.svg">
</picture>

1. **Lease-first ordering:** `agent-watchdog add` atomically persists the lease and starts a lightweight per-lease expiry timer (exits automatically on `stop`, scope closure, or 4h idle).
2. **Ultra-fast hook path:** When a target ends its turn, `agent-watchdog hook` exits `0` immediately (<40 ms) if no leases are active; otherwise it spawns a detached one-shot worker and returns immediately so the host agent never blocks.
3. **Draft-safe delivery:** For terminal supervisors, `agent-watchdog` reads screen cursor details, verifies the prompt marker (`❯`, `›`, `>`) and separator/placeholder, sends a harmless `End` key check, and only injects the wake cue if nothing is typed. For `cmux` conversation tabs, it checks `session-idle-facts-v1`, `hasDraft`, and attachment draft manifests before using native `cmux agent send`.
4. **Cues, not commands:** Wakeup messages (`[Watchdog Wake] ...`, or Chinese `【监军唤醒】...` when `AGENT_WATCHDOG_LANG=zh`) explicitly mark themselves as cues. Supervisors verify an active lease via `agent-watchdog list` before auditing deliverables read-only.

## Command reference

| Command | Description |
|---|---|
| `agent-watchdog adapters [--json]` | List all 6 hook adapters, config paths, install state, and verification tier |
| `agent-watchdog install [--tools core\|auto\|all\|a,b] [--dry-run]` | Idempotently merge turn-completion hooks (backs up existing files first) |
| `agent-watchdog uninstall [--tools all\|a,b] [--dry-run]` | Cleanly remove only `agent-watchdog` hooks, preserving unrelated hooks |
| `agent-watchdog doctor [--tools ...]` | Verify hook installation, CLI script, and active lease count |
| `agent-watchdog add --tab <target> \| --workspace <target> \| --agy-session <uuid>` | Register or renew a supervision lease (`--ttl <sec>`, `--supervisor <id>`, `--name <label>`) |
| `agent-watchdog list [--json]` | Run expiry/closure checks and list active leases, pending queues, and last wake |
| `agent-watchdog stop [--id <lease> \| --all]` | Deregister lease(s) without killing unrelated PIDs |
| `agent-watchdog tick` | Run expiry and scope-closure checks only |
| `agent-watchdog version` | Print CLI version |

**Environment variables:**
- `AGENT_WATCHDOG_STATE_DIR` — state directory for `leases.json`, locks, and `events.log` (default: `~/.local/state/agent-watchdog`)
- `AGENT_WATCHDOG_LANG` — wakeup language: `en` (default) or `zh` (`【监军唤醒】...`)
- `AGENT_WATCHDOG_PYTHON` — override Python interpreter path (default: `/usr/bin/python3` if present, else `python3`)

## Local-First Agent Toolkit Series

`agent-watchdog` is part of a small, zero-bloat, local-first toolkit for developers running multiple AI coding agents side by side:

| Repository | Visibility | Role in the series |
|---|---|---|
| [agent-sync](https://github.com/LittlePeter52012/agent-sync) | Public | **Config control plane:** sync Skills, MCP servers, rules, and capability ownership from one private Hub across 8 agents |
| [skill-router](https://github.com/LittlePeter52012/skill-router) (`skrt`) | Public | **Skill router:** discover, index, and route 300+ local Skills in `<50ms` |
| `agent-watchdog` (this repo) | Public | **Cross-agent supervisor:** lease-based turn-completion hooks, draft-safe wakeup, and portable read-only review workflow |

All three tools work independently and pair cleanly: distribute `skills/agent-watchdog` and `presets/rules/` via `agent-sync`, route to it via `skrt`, and supervise multi-agent runs with `agent-watchdog`.

## Development & security

Run the isolated test suite (uses temporary `HOME` and mocked `cmux`, never touches live configs or leases):

```bash
python3 -m unittest discover -s tests -v
```

Security reporting instructions are in [SECURITY.md](SECURITY.md).

## License

`agent-watchdog` is licensed under the [GNU Affero General Public License, version 3](LICENSE) (`AGPL-3.0-only`).
Copyright © 2026 LittlePeter52012.
