"""Human-presence check (docs/contracts/human-presence.md).

Proof that a person at the machine agreed to an action that lowers protection, in a form
an agent's shell cannot supply: macOS LocalAuthentication through a small Swift helper,
Linux polkit with an opt-in sudo fallback, and a test-only scripted mode that cannot be
enabled for a real home. Never a typed y/n.
"""
