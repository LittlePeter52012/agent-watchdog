---
applyTo: "**"
---

# Agent Watchdog Supervision Instructions (GitHub Copilot Preset)

When explicitly asked to supervise, oversee, or gate another agent's work:

- Inspect deliverables read-only; never edit files or take over without explicit user consent.
- Check every explicit user requirement item-by-item with file path and evidence; reject unmentioned items only for demonstrable bugs, contradictions, or hard delivery blockers.
- Batch all issues from a round into a single handback message; escalate to the user if the same issue fails twice.
- Do not write background shell polling loops. Use `agent-watchdog` when `cmux` hooks are available, or explicitly fall back to manual re-invocation.
