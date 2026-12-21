# Security policy

KrewKal is in development and has no released version. Reports about code in this repository are still welcome.

## Reporting a vulnerability

Email **security@krewkal.dev**.

> The security mailbox is not yet confirmed to receive mail. Confirming it, and publishing `security.txt`, are launch gates. While this repository is private, people with access should report to the maintainers directly and not in an issue.

Please include:

- what you found and where (file, commit or command),
- steps to reproduce,
- the impact you think it has.

Do not open a public issue for a security report. If you want to encrypt your report, ask for a key in a first message without details.

## What to expect

These are targets, not guarantees. We will tell you if we miss one.

| Step | Target |
|---|---|
| Acknowledge your report | 2 business days |
| Initial assessment and severity | 7 days |
| Fix or mitigation for critical and high issues | 30 days |
| Fix or mitigation for other issues | 90 days |

We will keep you informed, agree a disclosure date with you, and credit you in the advisory unless you ask us not to.

## Safe harbour

We will not pursue or support legal action against you for security research that:

- is done in good faith and follows this policy,
- avoids privacy violations, data destruction and service disruption,
- uses only your own accounts, machines and data,
- gives us reasonable time to fix the issue before you disclose it.

If in doubt, ask us first at security@krewkal.dev.

## Scope

In scope: code in this repository, its install scripts and its release artefacts once they exist.

Out of scope: the coding tools KrewKal connects to (report those to their vendors), and the known limits listed in the README and the trust-boundary document. A finding that shows a known limit is worse than documented is in scope.
