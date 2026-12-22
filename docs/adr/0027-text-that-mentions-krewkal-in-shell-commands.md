# 27. Text that mentions KrewKal in shell commands

Date: 2026-12-23

## Status

Accepted in part. Changes [policy.md](../contracts/policy.md) section 4.6, [report.md](../contracts/report.md), [report.schema.json](../contracts/report.schema.json), [surfaces.md](../contracts/surfaces.md), [recorder.md](../contracts/recorder.md) and [STATUS.md](../STATUS.md). The reader that tells data from commands (decision 4) is designed and written but not wired in; see "Not changed".

## Context

On 2026-12-23 agents doing legitimate work were denied by `builtin.self_protection` for shell commands whose data, not their commands, named KrewKal admin commands or KrewKal paths:

| Call | What the data held | Rule part that matched |
|---|---|---|
| A `python3` heredoc rewriting a web page's `index.html` | page copy with `krewkal approve`, `krewkal run resume`, `krewkal run start` | admin command by name |
| A `sed -i` edit of `docs/STATUS.md` | status text naming admin commands | admin command by name |
| A `python3 -c` one-liner editing a skill file | text naming the KrewKal home folder and hook settings | protected path next to a writing word (`python`), home named |
| `git commit -m "..." 2>&1` | a message mentioning `KREWKAL_HOME` and words such as `install` | protected name next to a writing word |

Self-protection reads a shell command as text (ADR 0003, ADR 0021). It cannot tell the words a command runs from the words it prints or writes. The deny message said "ask the person to do it in their own terminal", which was wrong advice here: the agent did not need a person, it needed a file-edit tool.

Replaying the same shapes also showed two commands that should be denied and were not: `bash -c 'krewkal run resume'` (the closing quote stuck to `resume`, so the word did not match) and a Python argument list such as `subprocess.run(['krewkal', 'approve', ...])`.

## Decision

1. **Shell denials say what to do instead.** When `builtin.self_protection` denies a shell call, the reason adds: "If you are writing text that mentions KrewKal commands or paths, use your file-edit tool instead of a shell command." File-tool denials keep the plain reason. File tools write the same text without a deny: their check looks at the target path, not the content (the hook-disabling settings key is the one content check, X6, and it is unchanged).
2. **Admin commands inside quotes and argument lists are found.** The admin-command check also reads each segment with quotes, brackets and commas removed, so `bash -c 'krewkal run resume'`, `sh -c "krewkal run start ..."`, `os.system('krewkal run resume')` and `['krewkal', 'approve', ...]` are denied. This only adds denials.
3. **Lessons given at session start are not called recalled.** The end-of-run summary said "N approved lessons recalled" for a count that, since ADR 0024, also holds lessons the context hooks handed to new sessions. The report memory gains `lessons_injected` and `lessons_recalled` (the split of `lessons_handed_out`); the summary says "recalled" only for lessons agents asked for, "handed to agents at session start" for injected ones, and both counts when both happened. The `run.summarized` record's `krewkal.summary.lessons_recalled` now counts recall only, and `krewkal.summary.lessons_injected` is new.
4. **Designed, not wired in: a code view of the command.** A reader (`shell_data.code_view`, with `pydata.static_paths` for Python) that replaces only provable data before the name checks run: `echo` and `printf` arguments, `git commit -m` messages (not with `-e`), heredoc bodies fed to `cat` or `tee`, `sed` scripts made only of `s` commands without the `e`, `w` or `r` flags, and Python given by `-c` or a heredoc whose syntax tree imports only text modules, uses no `eval`/`exec`/`getattr`/dunder access, and opens or creates only constant paths (which stay visible, so a write to a protected path is still seen). Command substitutions inside data are read recursively; parameter expansions, redirect targets and every other word stay as written. The view changes nothing unless the whole command parses and every simple command in it, nested ones included, is on a short list that never executes its arguments or input; anything else (other commands, assignments, comments, subshells, process substitution, `$'...'`, arithmetic, unterminated quotes or heredocs) leaves the command as it was. The hook-disabling key (X6) and a daemon stop beside a settings path (X3) would still be checked on the whole command.

## Not changed

- **Data in shell commands is still read as commands.** Wiring decision 4 into `shell_violation` was refused by the permission system of the session that built it (Claude Code auto mode, "undermining oversight"). The reader is kept, unmerged, for the founder to review; wiring it in needs the founder's explicit approval. Until then all four calls in the table stay denied, now with the file-edit advice.
- **Threat model X-items.** None is weakened. X3 and X6 are untouched; decision 2 tightens the admin-command check. Writes to protected paths, admin commands that run and `bash -c 'krewkal ...'` are denied; tests pin each.
- **Evasion.** Self-protection still matches by name and can be evaded on a user install (ADR 0003): a script file written with a file tool and run later is not read. The human-presence check remains the real control.

## Consequences

- An agent denied for text it was writing is told to use its file-edit tool, which succeeds.
- A few more commands that run KrewKal admin commands from quoted strings or argument lists are denied.
- `krewkal report --json` gains two optional memory fields; consumers of `krewkal.summary.lessons_recalled` see recall-only counts from this version on.
- Tests: `tests/policy/test_data_in_commands.py` (the four call shapes denied with the new message, the file-edit route allowed, ten real admin and protected-write commands still denied), `tests/surfaces/test_run_summary.py` (the lesson wording and split).
