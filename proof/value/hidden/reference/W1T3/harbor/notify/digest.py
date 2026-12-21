from collections import Counter

from harbor.notify.errors import NotifyError


def build_digest(events):
    if not events:
        raise NotifyError("no events")
    users = {e["user"] for e in events}
    if len(users) != 1:
        raise NotifyError("events from more than one user")
    ats = sorted(e["at"] for e in events)
    return {"user": users.pop(), "counts": dict(Counter(e["kind"] for e in events)),
            "since": ats[0], "until": ats[-1]}
