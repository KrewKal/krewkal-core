# 29. Push board posts into agents' context

Date: 2026-12-23

## Status

Accepted. Changes [mcp-tools.md](../contracts/mcp-tools.md) (new section 5.2), [post.md](../contracts/post.md) and [post.schema.json](../contracts/post.schema.json) (kind `finding`), [hook-events.md](../contracts/hook-events.md), [local-api.md](../contracts/local-api.md), [policy.md](../contracts/policy.md) and [policy.schema.json](../contracts/policy.schema.json) (`board.push`), [recorder.md](../contracts/recorder.md), [report.md](../contracts/report.md) and [report.schema.json](../contracts/report.schema.json) (`board_pushes`), and [STATUS.md](../STATUS.md).

## Context

The board was pull-only: an agent saw another agent's post only when it called `inbox`. Arm K of the value benchmark (`proof/value/` on the `value/bench` branch) found three things:

- agents used the board almost only for end-of-task `done` posts;
- later subagents rarely called `inbox` before running the check;
- a plain notes file ("read TEAM_NOTES.md before the check") beat KrewKal on repeats across agents.

Lessons had the same problem, and ADR 0024 fixed it by handing approved lessons to new sessions through the tools' context hooks. Posts of the live run were still left to `inbox`.

## Decision

1. **A second context provider pushes posts.** `krewkal.board.push.post_context` is listed before `lesson_context` in `krewkal.core.registry`. At `session_start` and `subagent_start` it adds the reader's newest unread posts after the run line and before the lessons.
2. **Mid-run digest on Claude Code `PostToolUse`.** After its observe call, the shim sends the same event to `hook.context`; for `post_tool` the daemon answers only a digest of posts that arrived since the last push, at most once every `digest_every_calls` tool calls of that agent, and the shim writes it as `hookSpecificOutput.additionalContext`. That second call fails open with a 0.5 s limit. Other tools' observe hooks print nothing: whether their mid-run output reaches the model is not checked.
3. **Same delivery rules as `inbox`.** Each post is re-checked with the current safety checks and latched as withheld if it fails, posts from revoked authors are withheld, flagged posts keep `scan="flag"`, and posts are rendered by the same quoting code with the post preamble.
4. **Withheld posts are never pushed.** Pushed text is unasked-for, so a withheld post is left out entirely and only counted, as injected lessons are. `inbox` still shows its marker.
5. **Once per reader, and read means read.** The reader is the registered agent with the event's tool and session id (and agent id, or the top-level agent), else the hook identity. Pushed post ids are kept per run and reader. For a registered reader, its next plain `inbox` call skips posts already pushed to it.
6. **Recorded like `inbox`.** One `post.delivered` per pushed post with `krewkal.post.channel: push` and one `inbox.read` with `krewkal.inbox.source: push`, its trigger event and the post ids. If a record cannot be written, nothing is pushed. `krewkal report` counts pushes as `board_pushes`, apart from `inbox_reads`, so an inbox call stays a measure of agents asking.
7. **A `finding` kind and guidance to post discoveries.** New post kind `finding` (body required) for an environment quirk, the fix for a failing command or a gotcha. The context line, the MCP `post` and `inbox` descriptions, the MCP `instructions` and the Claude Code skill ask agents to post a finding when they find it, not only when done, and say that posts reach them without asking.
8. **On by default, limits in the policy.** `board.push` with `enabled`, start limits (`max_posts` 8, `max_chars` 3,000), digest limits (`digest_every_calls` 5, `digest_max_posts` 3, `digest_max_chars` 1,500) and `kinds` (default `finding`, `blocked`, `handoff`, `question`, `done`). These are starting values, not measured ones.

## Not changed

- Scopes: posts stay within the run's board; lessons stay per workspace and still need a person's approval.
- The context path stays fail-open, and pushing never blocks a tool call.
- Kinds `claim` and `status` are not pushed by default; a policy can add them.

## Consequences

- A new session or subagent in a run with posts carries up to about 3,000 more characters, and an active agent gets up to 1,500 characters every fifth tool call when there is something new. A person can lower or turn either off per workspace.
- Claude Code subagents share their lead's MCP server, so each subagent is pushed posts as its own hook identity; such a reader can be pushed a post its own session wrote, and a named handoff never reaches it by push (it has no agent ref). Its `inbox` through the shared MCP member may show a post again that was pushed to the hook identity.
- Whether pushed posts change what agents do is a benchmark question, not something this ADR claims: arm K2 of the value benchmark re-runs arm K with push on. `tests/board/test_board_push.py` covers once-only delivery, withheld posts never pushed, the size caps, the digest cadence, the records and the report count; `tests/e2e/test_board_push.py` shows it through the real shim, daemon and MCP server.
