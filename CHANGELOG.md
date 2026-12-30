# Changelog

All notable changes to `agent-watchdog` are documented here.

## [Unreleased]

### Added
- Inspect a lease with `status-block` and compare a saved review with `diff-since`. Both commands are read-only and report the session cursor, file hashes, open checklist items and recorded counts. Deltas include bounded assistant excerpts.

### Fixed
- Start transport backoff when a failed receipt arrives and round positive remaining time up to the next second.
- Separate empty-lease startup measurements by interpreter and entry point, and document interactive and unattended review limits.
- Recognize a Claude Code session hosted by its PTY and daemon only when the process order and session IDs agree. Reject nested tasks and unrelated commands that mention the host flag.
- Recover Codex stop notifications on a reused cmux tab when the foreground process has one matching writable session file. This check never grants permission to send replies.

## [0.4.0] - 2026-12-30

### Added
- Watch an external Codex session by full UUID, including sessions running in cmux.
- Allow an authorized cmux supervisor terminal to return one review per verified turn with `--allow-reply` and `cmux-reply`. Leases remain read-only by default.

### Changed
- Keep routine wakeups, queued deliveries and lease expiry in the supervisor channel without desktop alerts.
- Show when a running lease timer predates an on-disk update.

### Fixed
- Deliver completion events to both a matching tab and an exact session lease. Ignore nested tasks, stale session identities and replayed turns.
- Distinguish active background work from an idle prompt and ignore recap and resize noise.
- Return the oldest unacknowledged inbox event and advance only the selected lease, including concurrent readers and events with equal timestamps.
- Recognize wrapped Codex status lines in narrow terminals. Keep wakeups queued during conflicting activity signals and stop routing them after a confirmed supervisor rebind.
- Keep drafts intact when the cursor is at the start of a message. Suppress late replays of background hooks.
- Preserve unrelated files and locked waiters during orphan cleanup.
- Route Cursor stop notifications without a transcript and identify Gemini CLI events separately from Antigravity.
- Keep the OpenCode host running when a removed hook executable cannot be started.

## [0.3.0] - 2026-12-27

### Added
- **Universal `tmux` backend (`--backend tmux`, `--pane <id>`, `--tab <window>`, `--workspace <session>`):** brings hook-driven cross-terminal wakeups and local read-only screen probing (`tmux capture-pane` + `display-message`) to any macOS or Linux terminal (Terminal.app, iTerm2, Ghostty, WezTerm, VS Code terminal, SSH). Includes conservative draft/copy-mode/`synchronize-panes`/spinner refusal, tmux server identity binding, multi-pane window support, and partial-Enter duplicate prevention.
- **Plain-terminal `inbox` backend (`--backend inbox` + `agent-watchdog wait` / `ack`):** decouples external `--claude-session` and `--agy-session` supervision from requiring `cmux` or `tmux`. Writes structured wake events to `~/.local/state/agent-watchdog/inbox/`, triggers optional native OS notifications (`osascript` / `notify-send`), and lets any terminal or agent block-wait via `agent-watchdog wait --id <lease> --ack`.
- **Multi-backend `doctor` & `list`:** `agent-watchdog doctor` now reports `cmux`, `tmux`, and `inbox` availability independently without failing when optional multiplexers are absent; `list` shows each lease's active backend (`[cmux]`, `[tmux]`, `[inbox]`).
- **7 new multi-terminal regression test suites** (43 isolated tests total, zero live `cmux`/`tmux`/OS-notification side effects).

## [0.2.2] - 2026-12-25

### Changed
- **License:** relicensed from `AGPL-3.0-only` to `Apache-2.0`. `LICENSE` and `plugin/LICENSE` now contain the Apache License 2.0, a new `NOTICE` (and `plugin/NOTICE`) carries the attribution notice, and the `license` field in `plugin/.claude-plugin/plugin.json` and `.claude-plugin/marketplace.json` is now `Apache-2.0`. Releases up to and including `v0.2.1` remain under the `AGPL-3.0-only` license shipped with each tag.

### Fixed
- Make the terminal screen digest reflow-invariant, so resizing a terminal tab no longer renews the lease or reports a missed hook. A new prompt with the same text as the previous turn is still detected.
- Match the latest turn when a finite-height viewport clips the top of reflowed output.
- Keep idle terminal resizes that truncate tool and file names from renewing leases or repeating alerts.
- Report the Antigravity network-issue banner as a disconnect on the first probe. Require the warning banner together with a trailing `Error ID`, so quoted or explanatory prose does not trigger an alert.

## [0.2.1] - 2026-12-21

### Fixed
- Keep successive turns separate when a completion hook is missing. A late hook after an interruption no longer reports a successful completion or repeats the alert.
- Detect cancellation markers in Claude Code and Antigravity logs. Read longer final records and ignore trailing accounting, title and compaction events.
- Recognize idle cmux conversations with no active subagents. Track transcript progress and ignore terminal spinner timers and rotating tips.
- Clear the worker alarm after each isolated test to prevent an early exit on slower systems.

## [0.2.0] - 2026-12-21

### Added
- **In-lease local low-frequency liveness probe (`--probe 120`, `--stall 1800`):** closes the silent-disconnect and missed-hook blind spot (e.g. Codex `stream disconnected before completion` or Claude Code `API Error: fetch failed` aborting without firing `Stop`). Runs read-only inside the existing per-lease timer (zero extra daemons, zero LLM calls, never sends keystrokes to targets) with priority **disconnect/error/exit > missed-hook idle (2 consecutive probes) > stall (30m default; 90m grace for `Compacting context` / `xhigh` / long tests) > working**.
- **Anti-false-positive & anti-spam engineering:** strips ANSI/spinner glyphs/elapsed timers to hash substantive progress (spinner ticks never fake progress or renew TTL), slices only the latest turn above the bottom prompt (historical errors above a newer user prompt are ignored), baselines historical idle workspace tabs (`armed=False`), deduplicates alerts via persisted `(epoch, kind, reason)` fingerprints, coordinates late `Stop` hooks by turn `stream_revision`/digest without swallowing the next real turn, and rolls `last_activity` forward on genuine progress past 4h.
- **External Claude Code session supervision (`--claude-session <36-char-uuid>`):** supervises Claude Code running inside Antigravity IDE, VS Code, or standalone terminals outside `cmux` via `Stop` hook routing (`hook_event_name == "Stop"` + `/.claude/` transcript) and read-only `.jsonl` transcript probing (`turn_duration` / `stop_hook_summary` / `isApiErrorMessage`, ignoring trailing `cost-state` bookkeeping records).
- **Concurrency & shutdown safety:** shared 3-phase `flush_supervisor_batches()` for both hooks and timer probes, `topo is None` graceful deferral without crashing timers, stale outside-lock sample rejection via `(epoch, last_hook_at)` markers, vanished active target alerts, and 10-minute deferred deregistration (`closing_since`) while undelivered alerts remain queued for a live supervisor.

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
