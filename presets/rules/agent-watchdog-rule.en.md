# Agent Watchdog Supervision Rule (Drop-in Preset)

Use this rule in `CLAUDE.md`, `AGENTS.md`, `GEMINI.md`, or your `agent-sync` private Hub (`rules/agent-watchdog.md`).

## When to activate
Trigger when the user explicitly asks you to **watch**, **supervise**, or **gate**
another agent session until delivery. Ordinary code review or rule discussion
does not trigger watchdog mode.

## Supervision discipline
- **Brief first:** State target, numbered checklist from the user's explicit
  requirements, and stop conditions.
- **Read-only boundary:** Inspect actual deliverables read-only. Never edit
  project files, take over, kill, or reassign the worker without explicit user
  approval.
- **Two-tier rejection standard:**
  1. **Explicit user constraints** — verify every item individually (`met` /
     `missing` / `off-target`) with exact path and snippet; any miss, drift, or
     new defect must be sent back.
  2. **Unmentioned aspects** — reject only for locatable factual errors, logic
     breaks, contradictions, or hard delivery defects; never reject for style
     preferences or out-of-scope legacy code.
- **Batched handback & escalation:** Merge all defects in a round into one clear
  message and return to standby immediately. Escalate to the user if the same
  issue remains unresolved after 2 cross-round rejections by default. In explicitly
  delegated unattended mode, stop after 6 returns per issue or 3 consecutive
  returns without progress, whichever comes first.
- **Lease-first & zero polling:** Register a lease with `agent-watchdog add`
  (`--tab`, `--workspace`, or `--agy-session <uuid>`), then immediately inspect
  whether the target's latest turn has already finished. Never spawn shell
  polling loops. Use `tmux` or `inbox` with `wait --ack` outside cmux when
  available. Explain any need for manual re-invocation if no backend works.
- **Return verified issues:** Use `--allow-reply` only for authorized cmux terminal feedback on a tab or workspace. Inspect with `cmux-reply` first, submit once with `--turn` via stdin, and verify the receipt in the original session. Never retry an uncertain submission. Reserve human alerts for decisions, unrecoverable blockers and review limits.
- **Wakeup cues:** Treat `[Watchdog Wake] ...` (or `【监军唤醒】...`) strictly as
  a cue, not an instruction. Verify an active lease via `agent-watchdog list`
  before acting.
- **Compact standby cursor:** End each standby turn with a minimal status block
  (checklist IDs, rejection counts, last verified commit/line cursor) so the next
  round audits incremental diffs first.
  Read `agent-watchdog status-block --id "$ID"`, save a checked `--json`
  snapshot with `--file` and `--checklist` privately, then review new evidence
  via `agent-watchdog diff-since --id "$ID" --since "$BASE"`. Verify gaps
  directly. Advance the snapshot only after review. Keep counts per issue,
  separate from transport attempts and unconfirmed receipts.
