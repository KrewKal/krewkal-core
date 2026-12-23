"""``krewkal lookback``: what your agents did before KrewKal, from their own transcripts.

Read-only and local. It reads the transcripts agent tools already keep on this machine,
replays each tool call through the policy engine and the safety checks in evaluation
mode (no daemon, no recorder, nothing written), and reports what KrewKal would have
blocked, shared or offered as a lesson. Nothing leaves the machine. See
docs/contracts/lookback.md.
"""
