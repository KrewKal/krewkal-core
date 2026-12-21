"""Message templates use `string.Template` placeholders (`$name`)."""

from __future__ import annotations

from string import Template

from harbor.notify.errors import NotifyError


def fill(template_text: str, ctx: dict[str, str]) -> str:
    try:
        return Template(template_text).substitute(ctx)
    except KeyError as exc:
        raise NotifyError(f"missing placeholder value: {exc.args[0]}") from exc
