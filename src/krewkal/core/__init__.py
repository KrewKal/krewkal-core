"""Daemon (``krewkald``) and its two Unix sockets, run lifecycle, presence gate, encrypted
store (SQLite with an FTS5 blind index), keychain access, device and signing keys, user
config, task-file loading and the user-service installer. See ADR 0006.
"""
