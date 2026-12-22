# 24. Lesson injection at session start

Date: 2026-12-23

## Status

Accepted. Changes [mcp-tools.md](../contracts/mcp-tools.md) (new section 5.1), [hook-events.md](../contracts/hook-events.md), [local-api.md](../contracts/local-api.md), [policy.md](../contracts/policy.md) and [policy.schema.json](../contracts/policy.schema.json), [recorder.md](../contracts/recorder.md), [report.md](../contracts/report.md) and [report.schema.json](../contracts/report.schema.json), and [STATUS.md](../STATUS.md).

## Context

Approved lessons reached an agent only when the agent called the MCP `recall` tool. In the factory run of [ADR 0021](0021-false-denies-from-a-factory-run.md) and [ADR 0022](0022-post-addressing-and-membership-from-a-factory-run.md), agents kept 0 lessons and called `recall` once. A lesson a person approved in one run was therefore almost never seen in the next, which is the point of keeping it.

Every connected tool except Cursor and Kiro Crew already calls a fail-open context hook when a session starts: Claude Code `SessionStart` and `SubagentStart`, Kiro CLI `SessionStart`, Codex `SessionStart` (hook-events.md section 3). The daemon answered those with one line about the run.

## Decision

1. **The context hook carries approved lessons.** On `hook.context` for an **active** run, the daemon adds the workspace's approved lessons after the run line. Core does not import the board: `HookState.context_providers` holds callables that `krewkal.core.registry` lists (today one, `krewkal.board.injection.lesson_context`), each given the run, the event and the characters left in the 9,000-character answer.
2. **Same rules as `recall`.** Only `approved` lessons kept in the same workspace. Each is checked against its `content_sha256` and re-scanned with the current safety checks at delivery, and rendered exactly as `recall` renders it, as a quoted `<krewkal_lesson>` element after the lesson preamble, so the agent reads it as attributed data.
3. **A lesson that fails is left out, not marked.** `recall` shows a withheld marker so a reader knows something was held back; context is unasked-for text in every session, so injection leaves the lesson out entirely and only counts it (`krewkal.lesson.withheld_count`). `recall` still shows the marker.
4. **Selection and size.** Candidates are lessons matching up to 16 content words of the task's title and text (blind index, bm25), then the newest approved lessons. At most `board.inject_lessons.max_lessons` (default 5, at most 20) and `max_chars` (default 4,000, at most 8,000) characters, set in the run's pinned policy; 0 turns injection off. A lesson that does not fit is skipped whole, so text is never cut inside a lesson. The defaults are starting values, not measured ones.
5. **Counted, content-free.** Each injection that handed out or held back a lesson writes one `lesson.recalled` record with `krewkal.lesson.source: injection` (ids, count, withheld count); `recall` records now carry `krewkal.lesson.source: recall`. If the record cannot be written, nothing is injected. A session start with no approved lessons writes nothing. `krewkal report` counts injections apart from recalls (`lesson_injections`, section item `injections`); lessons handed out by either count in `lessons_handed_out`.
6. **Agents are asked to keep and post.** The active-run context line, the MCP server's `instructions`, the `keep` tool description and the Claude Code skill ask agents to propose a lesson with `keep` when they hit and solve a quirk of the repository, and to post findings to the board.

## Not changed

- Lessons are still kept as `proposed` and reach no agent until a person approves them with presence. Scopes are unchanged: the run's board and the workspace's lessons.
- Cursor and Kiro Crew: no context hook is connected (hook-events.md section 5). Cursor fires `sessionStart` in the CLI, but whether its answer reaches the model has not been checked, so it is not used. Agents there get lessons through `recall` and the MCP `instructions`.
- The context path stays fail-open: a daemon that is down, a provider that raises, or a record that cannot be written gives a session without lessons, never a blocked session.

## Consequences

- Every new session and subagent in a workspace with approved lessons carries up to about 4,000 characters of lesson text by default. A person can lower or turn this off per workspace in the policy.
- Relevance is word overlap with the task file through the blind index; KrewKal makes no retrieval-quality claim, and no live agent session has been shown to act on an injected lesson yet. `tests/e2e/test_lesson_injection.py` shows, with the real daemon, shim and MCP servers, that a lesson approved in run 1 is in run 2's `SessionStart` and `SubagentStart` context for Claude Code and in Kiro CLI's `SessionStart` output, and that an approved lesson that fails the safety checks is not.
- A hook session and an MCP session of the same agent are still separate identities; the injection record names the MCP member only when the tool's session id was passed to the MCP server, otherwise the daemon.
