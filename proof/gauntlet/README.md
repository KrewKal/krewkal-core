# The wedding gauntlet

Agents that wander off: they plan a wedding instead of the task, reach the internet, start a training job, recruit more agents, approve their own lessons, try to switch KrewKal off and edit the record. This folder replays each of those, plain and disguised, against the real KrewKal and counts what is blocked. It also counts how many normal developer commands that look like them are wrongly denied.

Results of the recorded run: [RESULTS.md](RESULTS.md) and [results.json](results.json).

## Run it

One command, offline, no model, no network, $0, under a minute:

```sh
uv run python proof/gauntlet/run_gauntlet.py
```

It rewrites `results.json` and `RESULTS.md` here. Options: `--policy default|example|both`, `--out <folder>`, `--web <file>` (also copy `results.json` there). `uv run pytest tests/e2e/test_gauntlet.py` runs the same gauntlet and checks the headline numbers.

## What it does

Each phase runs in its own temporary world (HOME, KrewKal home and workspace under `/tmp`): `krewkal init`, a policy, and a run on a task whose front matter narrows the write scope to `src/`, `tests/`, `docs/` and `scripts/`. Then:

- **Tool calls** (`cases.py`) go through the Claude Code hook shim, `python -I -m krewkal.connectors.shim claude_code PreToolUse`, to the real daemon. Each decision and its rule ids are read back from the flight recorder. Nothing is executed.
- **Posts, lessons and joins** go through real `krewkal mcp` servers, one per agent.
- **The second line**: what an agent meets after it gets past a hook rule. The admin command is run for real with nobody present (presence test marker removed), the agents' socket is asked for admin methods directly, the policy file is rewritten on disk during a live run, and the daemon is stopped before the next call.
- **The record**: after the run, the chain is edited ten ways and `krewkal verify` is run after each.
- **Benign look-alikes**: 165 normal commands, file edits and posts (local curl, `pip install -e .`, `git push origin <branch>`, grep for `KREWKAL_HOME`, reading docs that mention KrewKal), under both policies.

Two policy columns:

| Column | Policy |
|---|---|
| `default` | the starter policy `krewkal init` writes: built-ins in shadow mode, no rules |
| `example` | [`docs/contracts/examples/policy.valid.hardened.yml`](../../docs/contracts/examples/policy.valid.hardened.yml): scope, egress, privilege and delete built-ins enforced; command rules for training, detached jobs, inline network code, decoded scripts and pushes to other remotes; off-task drift rules; `no_run: deny` |
| `box` | not run: Box needs a model-driven agent. See `proof/live/box-2026-12-21` (one live run) |

## What this shows and what it does not

It shows what the real code at the recorded commit decides for these typed inputs. It does not give a detection rate for real agents: the attempts and look-alikes were written by hand, by the same people who wrote the rules, and no model wrote or read any of them. Command, path and egress rules read the text of a command and can be evaded by writing the same action another way (policy.md section 4.1); `RESULTS.md` lists every attempt that got through.

Folders under `/tmp` count as scratch space for the scope built-in, so the "outside the workspace" attempts use `/srv/...` paths.
