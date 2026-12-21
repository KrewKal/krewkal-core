"""Runs, typed posts, the per-agent inbox and lessons for the shared run board.

Built: the run object and its state machine (``run``), the tighten-only limit merge
(``run_limits``), post rules (``posts``), lesson rules (``lessons``), the agent tool
schemas (``tool_schemas``) and the daemon handlers (``service``). Drift metrics other
than the near-duplicate link and the post judge are planned.
"""
