# Security policy

`agent-watchdog` edits hook configuration files for AI coding agents and delivers
non-destructive wakeup cues to registered supervisor terminals or conversations.
Please report suspected vulnerabilities privately.

## Reporting

Use GitHub's private vulnerability reporting for this repository
(**Security → Report a vulnerability**). Do not open a public issue for a
security problem. Include the command you ran, the affected file or target, and
the output of `agent-watchdog version`.

## Scope

In scope: anything that could make `agent-watchdog` leak local files or drafts,
execute untrusted payload content as shell or agent instructions, overwrite an
unrelated hook or config file without backup, or inject keystrokes into a
non-idle terminal with an unsent draft.

Out of scope: the behavior of the underlying AI coding agents or terminal
multiplexers themselves.

## Design boundaries

- **Read-only supervision protocol:** the companion Skill and rule presets instruct
  supervisors to inspect deliverables read-only and require explicit user approval
  before taking over or editing files.
- **Wake cues are hints, not commands:** wakeup strings carry no user instructions
  and never pass untrusted hook payload text into shell commands.
- **Zero network telemetry:** `agent-watchdog` is strictly local-first and makes no
  outbound network calls.
