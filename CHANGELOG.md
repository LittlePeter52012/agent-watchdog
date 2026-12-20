# Changelog

All notable changes to `agent-watchdog` are documented here.

## [0.1.0] - 2026-12-21

Initial public release of `agent-watchdog`, extracted and generalized as part of the
Local-First Agent Toolkit series alongside `agent-sync` and `skill-router`.

### Added
- **Lease-based turn-completion wakeup CLI** (`bin/agent-watchdog`, `watchdog/agent_watchdog.py`):
  - Scoped supervision leases for cmux tabs (`--tab`), cmux workspaces (`--workspace`), and external Antigravity sessions (`--agy-session <uuid>`).
  - Support for both cmux terminal supervisors and native cmux conversation-tab supervisors (`session-idle-facts-v1` + `agent send`).
  - Three-phase locking (short registry lock + per-supervisor delivery lock + sequence-numbered queue write-back) so concurrent completions merge cleanly without losing events arriving mid-delivery.
  - Draft-safe terminal screen inspection (Claude Code `❯` including IDE `[⧉ ... ]` badge, Codex `›` placeholder verification, Antigravity `>` separator scan) with conservative fallback to attention requests.
  - Automatic lease expiry via per-lease one-shot timer (default 4h inactivity, renewed on activity) and scope/supervisor closure cleanup.
- **Multi-tool hook adapters & presets** (`install --tools`, `uninstall`, `doctor`, `adapters`, `--dry-run`):
  - Core (real E2E verified): **Claude Code** (`hooks.Stop`), **Codex** (`hooks.Stop` + app-server/acpmux pool mapping), **Antigravity** (`Stop` & `turn-completion` + `--agy-session`).
  - Extended presets (schema & unit tested): **Gemini CLI** (`hooks.AfterAgent`), **Cursor** (`hooks.stop`), **OpenCode** (`session.idle` managed ESM plugin).
- **Portable Agent Skill & cross-tool presets**:
  - Claude Code plugin marketplace (`.claude-plugin/marketplace.json`, `plugin/`).
  - Universal `SKILL.md` (`skills/agent-watchdog/SKILL.md` & `plugin/skills/agent-watchdog/SKILL.md`).
  - Portable Claude Code read-only subagent (`presets/claude-agent/watchdog.md`), Cursor `.mdc` rule, GitHub Copilot instructions, OpenCode plugin preset, and English/Chinese global rule templates (`presets/rules/`).
- **Isolated regression suite & CI template** (`tests/test_watchdog.py`, workflow template in `docs/github-actions-test.yml`).
