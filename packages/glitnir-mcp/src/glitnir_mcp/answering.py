"""Whether the reply to a call that changed a campaign went out before the server stopped.

A save writes the call that made it beside the campaign, and that goes once the reply has been
sent. So a call that is still there after a restart is one the assistant never heard back from. It
would make it again, and an attack or a payment would count twice."""

from __future__ import annotations

import asyncio
import json
import secrets
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from pydantic_core import to_json

if TYPE_CHECKING:
    from starlette.types import ASGIApp, Message, Receive, Scope, Send

    from glitnir_mcp.store import Store

_THIS_RUN = secrets.token_hex(8)
# Enough to know a call by. A homebrew monster can have pages.
_MOST_SHOWN = 300
# An assistant sends some calls together. Those that come with the one that is told of the lost
# reply were made before it could read that, so for this many seconds they are told too.
_TOLD_FOR = 1.0


@dataclass
class _Answer:
    """What is under way for one request."""

    call: str = ""
    # The campaigns' keys, with the marks of this call's own saves and those of lost replies.
    saved: list[tuple[str, str]] = field(default_factory=list)
    lost: list[tuple[str, str]] = field(default_factory=list)


_ANSWER: ContextVar[_Answer | None] = ContextVar("answer", default=None)


class Answering:
    """Notes for each request over HTTP that its answer was sent."""

    def __init__(self, app: ASGIApp, store: Store) -> None:
        self._app = app
        self._store = store

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        answer = _Answer()
        _ANSWER.set(answer)

        async def sent(message: Message) -> None:
            await send(message)
            # At once, before another request can come in and take this one for unheard.
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                while answer.saved:
                    self._store.answered(*answer.saved.pop())
                later = asyncio.get_running_loop().call_later
                while answer.lost:
                    later(_TOLD_FOR, self._store.answered, *answer.lost.pop())

        await self._app(scope, receive, sent)


def begin(tool: str, arguments: dict[str, Any]) -> None:
    """The call that this request is about."""
    if answer := _ANSWER.get():
        given = {name: value for name, value in arguments.items() if value not in (None, False)}
        given.pop("campaign", None)
        shown = to_json(given, fallback=str).decode()
        if len(shown) > _MOST_SHOWN:
            shown = f"{shown[:_MOST_SHOWN]}…"
        answer.call = f"{tool} {shown}"


def mark(key: str, version: int) -> str | None:
    """What to save beside a campaign that this call brings to this version. None where nobody
    could tell whether the reply was sent, as over stdio."""
    answer = _ANSWER.get()
    if answer is None:
        return None
    made = json.dumps([_THIS_RUN, version, answer.call], ensure_ascii=False)
    answer.saved.append((key, made))
    return made


def unheard(key: str, version: int, mark: str | None) -> str | None:
    """The call whose reply never went out, if this is the mark of one. An older server saves
    without a mark, so the one of another version is out of date."""
    if mark is None:
        return None
    run, saved, call = json.loads(mark)
    answer = _ANSWER.get()
    if answer is None or run == _THIS_RUN or saved != version:
        return None
    answer.lost.append((key, mark))
    return str(call)


__all__ = ["Answering", "begin", "mark", "unheard"]
