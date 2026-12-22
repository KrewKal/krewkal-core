# 22. Post addressing and membership from a factory run

Date: 2026-12-22

## Status

Accepted. Changes [post.md](../contracts/post.md), [post.schema.json](../contracts/post.schema.json), [mcp-tools.md](../contracts/mcp-tools.md), [local-api.md](../contracts/local-api.md), [run.md](../contracts/run.md) and [STATUS.md](../STATUS.md).

## Context

In the same factory run as [ADR 0021](0021-false-denies-from-a-factory-run.md), real agents made 32 calls to the MCP `post` tool and 13 failed:

| Count | Error | What the agent sent |
|---|---|---|
| 4 | `(root): 'to' is a required property` | a `handoff` with no `to` |
| 4 | `to: 'run' is not of type 'array'` | a `handoff` with `to: "run"` |
| 2 | `to: ['run'] is not valid under any of the given schemas` | `to: ["run"]` |
| 1 | `to: '"run"' is not valid ...` | the string `"run"` with its quotes |
| 2 | `cap_exceeded: max_agents reached` | a new session joining |

The schema errors came from the MCP server's own input check, before the daemon saw the call. They named the schema rule, not the fix, and nothing an agent could call listed the other members' agent refs, so an agent that wanted to hand work over had no way to address it.

The `max_agents` failures were suspected to be a hook membership and an MCP membership of one session counted twice. They are not: hook calls never create a membership; only `agent.register` does (MCP servers and SDK adapters). The cause was that a membership was never released. Each MCP server registers on `initialize`, with a random session id when the tool passes none, and `revoke_member` had no caller, so every session that had ever started kept its place. The factory ran four to seven Claude Code sessions one after another, plus one Strands agent; the cap counted all of them as present.

## Decision

1. **`to` is read as agents write it.** `posts.normalize_to` runs in the MCP server and in the daemon's `post.create`, before the schema: `"run"` with spaces or in capitals, `["run"]`, a quoted `"\"run\""`, and a list sent as a JSON string become `run` or the list. Anything else goes to the schema unchanged.
2. **Addressing mistakes say what to do.** `posts.check_addressing` runs before the schema: a `handoff` with no `to` or with `run` fails with `invalid_params` and the message "a handoff names the agents it hands work to: set 'to' to a list of agent refs (agt_...) of this run's members. Call run_status to see the members and their agent refs. To tell the whole run, use kind 'status' ...". A list mixing `run` with agent refs, and a recipient who is not an active member, fail with messages that point to `run_status`.
3. **`run_status` lists the members.** The tool's output gains `members` (active members' `agent_ref`, `tool`, `reported_agent_id`, `agent_type`; no session ids or tokens) and `scope_scratch`, and its text ends with the other members' agent refs.
4. **The tool tells agents first time.** The `post` tool description, and the `to` and `kind` descriptions in `post.schema.json`, say how to address a post and which kinds need a body.
5. **A session that ends gives its place back.** New local API method `agent.leave` (mcp, sdk; token required) revokes the caller's own membership and tokens. The MCP server calls it when stdin closes. `max_agents` counts active memberships, so sessions that run one after another no longer use up the cap; `counters.agents` still counts every membership ever added. The `cap_exceeded` message says how many members are active.

## Not changed

- The board service, inbox and lesson code: the fixes sit in input checks (`board/posts.py`), the MCP server, the run cap check and one daemon method.
- A crashed MCP server does not leave; its membership stays active until the run ends. A heartbeat or idle timeout for memberships would need a contract decision.
- Hook sessions and MCP sessions are still separate identities (STATUS.md): hook calls are attributed to a member only when the MCP server was given the tool's session id.

## Consequences

- An agent can leave and register again with a new session id to get fresh per-agent counters. Before this change the same was possible until `max_agents` memberships existed; now it is bounded by the run's total caps (`max_posts_total`, `max_tool_calls_total`) and recorded as `agent.revoked` and `agent.registered`.
- Clients that validate `post` input against the schema themselves still reject `["run"]`; the KrewKal MCP server and daemon accept it.
