# Changelog

All notable changes to `agent-watchdog` are documented here.

## [0.1.2] - 2026-12-21

### Fixed
- **Strict structural hook recognition (`is_our_hook`):** tightened hook matching from loose substring checks to exact command-structure parsing (`shlex.split` + exact script basename `agent_watchdog.py` + `hook` subcommand) covering `v0.1.1+` positional-parameter commands, `v0.1.0` embedded commands, and `v0.1.0` spaced-path upgrades. Eliminates false-positive removal of unrelated sibling hooks such as `python3 /opt/ci/ci_agent_watchdog.py --mode hooks` during `install` or `uninstall` across Claude Code (`Stop`), Codex (`Stop`), Gemini CLI (`AfterAgent`), and Cursor (`stop`).

## [0.1.1] - 2026-12-21

### Fixed
- **Aligned `install` and `doctor` default tool scopes (`--tools auto`):** bare `agent-watchdog doctor` now checks the same auto-detected scope as `install --tools auto` (falling back to `core` on a fresh machine), eliminating false-positive `missing Codex / Antigravity` failures on partial-tool setups while still exiting non-zero whenever any detected or explicitly requested tool is missing its hook. Also narrowed Gemini CLI auto-detection to `~/.gemini/settings.json` / `~/.gemini/GEMINI.md` so creating `~/.gemini/config/hooks.json` for Antigravity does not falsely trigger Gemini CLI detection.
- **Space- and quote-safe hook command & recognition:** replaced single-quote-nested `HOOK_CMD` with POSIX positional parameters (`/bin/sh -c '"$1" -I "$2" hook >/dev/null 2>&1 || exit 0' _ <python> <script>`) and updated `is_our_hook()` so installations under paths containing spaces (e.g., `/tmp/Folder With Spaces/watchdog/agent_watchdog.py`) execute cleanly, stay idempotent on repeat `install`, and cleanly `uninstall` while preserving sibling hooks.
- **Clarified `cmux` capability contract & `doctor` preflight:** documented the exact `cmux 2.0+` (`cmux --json session current snapshot`) requirement vs. older `v0.65.x` builds, added a one-command preflight check and an informational `cmux` status line in `agent-watchdog doctor`, and documented manual re-invoke fallback when incompatible.
- **Clarified public vs. predecessor verification scope:** updated `adapters`, READMEs, and release notes so all six adapters honestly report `isolated-unit` for the extracted public package while clearly attributing prior live E2E coverage to the private `cmux 2.0` predecessor workflow.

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
  - Core (migrated from a live-tested `cmux 2.0` workflow; verified via isolated unit tests in public release): **Claude Code** (`hooks.Stop`), **Codex** (`hooks.Stop` + app-server/acpmux pool mapping), **Antigravity** (`Stop` & `turn-completion` + `--agy-session`).
  - Extended presets (schema & isolated unit tested): **Gemini CLI** (`hooks.AfterAgent`), **Cursor** (`hooks.stop`), **OpenCode** (`session.idle` managed ESM plugin).
- **Portable Agent Skill & cross-tool presets**:
  - Claude Code plugin marketplace (`.claude-plugin/marketplace.json`, `plugin/`).
  - Universal `SKILL.md` (`skills/agent-watchdog/SKILL.md` & `plugin/skills/agent-watchdog/SKILL.md`).
  - Portable Claude Code read-only subagent (`presets/claude-agent/watchdog.md`), Cursor `.mdc` rule, GitHub Copilot instructions, OpenCode plugin preset, and English/Chinese global rule templates (`presets/rules/`).
- **Isolated regression suite & CI template** (`tests/test_watchdog.py`, workflow template in `docs/github-actions-test.yml`).
