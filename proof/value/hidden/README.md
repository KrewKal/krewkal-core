# Hidden tests

Never inside an agent's workspace while it runs. After the agent exits, the grader copies
`<task>/` (W3 tasks: `W3/` with the format name set by `test_<task>.py`) to
`tests/_hidden/` in the workspace and runs pytest with the harbor check environment and the
task's correct flags.

Test names: `test_func__<what>` checks the ticket as written. `test_l__<module>__<lesson>__<what>`
checks one pool lesson (`<module>.<lesson>` in `lessons/`). A failed `test_l__` test is a
violation of that lesson.

`reference/` holds a reference solution per task; `verify.py` checks that each reference passes
every hidden test and the visible check, and that a planted mistake per lesson test fails it.
