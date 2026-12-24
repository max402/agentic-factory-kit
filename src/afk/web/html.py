"""HTML without a template language: every text is escaped unless it was built here."""

import html
import re
from collections.abc import Sequence


class Html(str):
    """Finished HTML."""

    __slots__ = ()


type Part = str | int | Sequence[Part] | None

EMPTY = {"link", "meta"}


def join(*parts: Part) -> Html:
    out: list[str] = []
    for part in parts:
        if isinstance(part, str | int):
            out.append(part if isinstance(part, Html) else html.escape(str(part)))
        elif part is not None:
            out.append(join(*part))
    return Html("".join(out))


def el(name: str, /, *inside: Part, **attributes: object) -> Html:
    """`class_` becomes `class`, `aria_label` becomes `aria-label`; None leaves one out."""
    said = "".join(
        f' {key.rstrip("_").replace("_", "-")}="{html.escape(str(value))}"'
        for key, value in attributes.items()
        if value is not None
    )
    return Html(f"<{name}{said}>" if name in EMPTY else f"<{name}{said}>{join(*inside)}</{name}>")


def linked(text: str, key: str) -> Html:
    """Names of tickets in a text become links."""
    pieces = re.split(rf"\b({re.escape(key)}-\d+)\b", text)
    return join(
        *(
            el("a", p, href=f"/ticket/{p.rpartition('-')[2]}") if i % 2 else p
            for i, p in enumerate(pieces)
        )
    )
