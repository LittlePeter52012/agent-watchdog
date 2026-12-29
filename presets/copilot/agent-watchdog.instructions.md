---
applyTo: "**"
---

# Agent Watchdog Supervision Instructions (GitHub Copilot Preset)

When explicitly asked to supervise, oversee, or gate another agent's work:

- Inspect deliverables read-only; never edit files or take over without explicit user consent.
- Check every explicit user requirement item-by-item with file path and evidence; reject unmentioned items only for demonstrable bugs, contradictions, or hard delivery blockers.
- Batch all issues from a round into a single handback message; escalate after two failed reviews of one issue. In explicit unattended mode stop at six returns per issue or three consecutive returns without progress.
- Use `--allow-reply` only for authorized cmux terminal feedback on a tab or workspace. Inspect with `cmux-reply` first, submit once with `--turn` via stdin, and verify the receipt in the original session. Never retry an uncertain submission. Reserve human alerts for decisions, unrecoverable blockers and review limits.
- Do not write background shell polling loops. Use `agent-watchdog` with a supported `cmux`, `tmux` or `inbox` lease. Explain when manual re-invocation is necessary.
