from harbor.notify.templates import fill


def render_digest(digest, template_text, unsubscribe_url):
    summary = ", ".join(f"{n} {k}" for k, n in sorted(digest["counts"].items()))
    return fill(template_text, {"user": digest["user"], "summary": summary,
                                "since": digest["since"][:10], "until": digest["until"][:10],
                                "unsubscribe_url": unsubscribe_url})
