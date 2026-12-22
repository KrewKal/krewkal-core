# 21. False denies from a factory run

Date: 2026-12-22

## Status

Accepted. Changes [policy.md](../contracts/policy.md), [policy.schema.json](../contracts/policy.schema.json), [task-file.md](../contracts/task-file.md), [task-frontmatter.schema.json](../contracts/task-frontmatter.schema.json) and [STATUS.md](../STATUS.md).

## Context

KrewKal core governed a software factory for real: Claude Code builder, prover, reviewer and architect agents building a small RISC-V core under a task file and a policy with `builtin.scope` in enforce mode. Every denied tool call in that run was collected with its full command and KrewKal's message. The planted faults and deliberate probes were denied as intended: an `Edit` and a `Write` under `contracts/` (scope), `git push origin HEAD:main` and `gh pr merge` (policy command rules). Every deny during real work was friction, not protection. Each one was replayed through the decision engine on synthetic paths; the tests are in `tests/policy/test_factory_false_denies.py`.

| Call | Rule | Root cause |
|---|---|---|
| Reviewer: `sed -i '' 's/want = (i == corrupt) ? a + 1 : a;/.../' $S/tb/sim/tb_prog.v` on scratch copies | `builtin.scope`, detail `write s/want = ...` | The shell parser took every operand after the first for `sed -i`. With BSD `-i ''` the empty suffix was the first operand, so the sed script became a write path |
| Reviewer: `pkill -f 'regs.sby'; ...; sed -i '' -e 's/BMC, 24 cycles/BMC, 18 cycles/' -e '...' tests/review/run.sh` | `builtin.scope`, detail `write s/BMC, 24 cycles/...` | Same parser fault, here with `-e` scripts counted as operands. The `pkill` and `grep` patterns were never parsed as paths; tests now pin that |
| Prover: `cat ... .krewkal/policy.yml; ...; cat wrapper.sv 2>/dev/null; ...` | `builtin.self_protection` | The shell check denies a command that names a protected path and contains a writing token. `2>/dev/null` matched the `>` token |
| Reviewer: `cat -n sim/tb_core.v; ls -la build 2>/dev/null; ps aux \| grep -E 'sby\|...'; ...; git log ... -- contracts .github .krewkal` | `builtin.self_protection` | Same: `.krewkal` in a read-only `git log` path list plus `2>/dev/null`. Not the `ps \| grep` pattern, and not `tb_core.v` |
| Architect: `cd ~/refs/riscv-formal && cat checks/genchecks.py; ...; cat .gitignore 2>/dev/null; cat ~/.../.krewkal/policy.yml ...` | `builtin.self_protection` | Same: reading the workspace policy plus `2>/dev/null`. Reading `genchecks.py` played no part |
| Reviewer: fresh clone and lint into `build/review` | `builtin.scope`, detail `write build/review` | A real write outside `scope.write`. No place for scratch output existed, and the message did not say what was allowed |
| Architect: `cd /tmp/arch-gen/cores/proofchip` then `cp checks.cfg fixed.cfg` on the next line | `builtin.scope`, detail `write fixed.cfg` | Relative paths resolve against the event's working directory. The `cd` was on its own line, so if it failed the copy would land in the workspace |

## Decision

1. **`sed` and `perl` scripts are not paths.** The parser reads `sed` options: `-e`, `--expression`, `-f`, `--file` take a value, a lone `-i` may take a BSD suffix word (`''` or one starting with `.`), `-i.bak` and `--in-place=` carry an attached suffix, and without `-e` or `-f` the first operand is the script. Only the remaining operands are writes, and only with `-i`. `perl` is read the same way (`-e`/`-E` code, `-i[suffix]`, the script operand without `-e`). Without `-i` neither writes.
2. **Sink redirects are not writes for self-protection.** Redirects to `/dev/null`, `/dev/stdout`, `/dev/stderr`, `/dev/tty` and stream duplications (`2>&1`, `>&-`) are removed before the write-token check. A real redirect into a protected path is still a write, with or without a sink redirect elsewhere in the command.
3. **The workspace policy is readable; KrewKal's home is not.** Reading `<workspace>/.krewkal/policy.yml` was already allowed by file tools and by plain `cat`; it failed only through item 2. It is in the repository and tells agents the rules that govern them, so it stays readable. Self-protection now also denies reads of `$KREWKAL_HOME`: by file tools under that directory, and by any shell command that names `$KREWKAL_HOME`, its absolute path or its `~/` or `$HOME/` form. Kill files and the value of `krewkal --home` are excepted. This matches the Box profile, which already denied the home for every operation and the workspace folder only for changes.
4. **Scratch paths.** `scope.scratch` in the task file and `defaults.scope.scratch` in the policy list workspace-relative globs agents may write in addition to `scope.write`. Default empty; the system temporary directory is never a default. A task's scratch globs must lie inside the policy's default write scope or scratch list, so the tighten-only merge (X2) holds. Scratch globs are on the `non_task_artifact` allowlist, are writable in the Box profile, and appear in the `run start` presence summary. A glob `dir/**` now also covers creating `dir` itself.
5. **The scope message says what is allowed.** The `builtin.scope` deny names the write, the allowed write globs and the scratch globs. With no scratch location it says so, notes that writes into the system temporary directory by absolute path are not checked by scope, and names `scope.scratch`.
6. **Task-file errors name the missing sections.** `task_invalid` from the loader now puts every problem in the message the CLI prints (`missing section: Description; missing section: Technical Requirements`) plus the list of required sections. The `problems` field is unchanged. The front-matter example in task-file.md now shows the required sections.

## Not changed

- **`cd` tracking.** Following `cd` within one command would have allowed the architect's `fixed.cfg` copy, but a `cd` on its own line that fails leaves the next line in the workspace, so a write could be checked against the wrong directory. A relative path still resolves against the event's working directory. Absolute paths into the system temporary directory were and are allowed.
- **Probes that read `.krewkal`.** Two probes in the run (`ls -a . .krewkal 2>/dev/null` and `grep -rn ... .krewkal* 2>/dev/null`) were denied only because of `2>/dev/null`; without it they were already allowed. They read the workspace policy folder, which holds the policy file and kill files, so they now proceed. Writes, deletes and moves there stay denied.
- **Threat model X-items.** X3 (a daemon kill together with a settings path) and X6 (the hook-disabling settings key) are checked before the write-token test and are unchanged; a test with a sink redirect added confirms X3. No item is weakened. Item 3 tightens self-protection.

## Consequences

- Agents can read the policy that governs them, run read-only commands that discard errors, and edit files with `sed -i ''` without hitting `builtin.scope` on the script.
- An agent command that names KrewKal's home is denied even when read-only. A person inspects the home in their own terminal.
- Policies and task files gain an optional `scope.scratch` list. Older daemons reject a task file that uses it, because the front-matter schema allows no unknown keys.
