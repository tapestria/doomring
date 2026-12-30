"""The page of a campaign's fights. It is private until the player who keeps the campaign lets
everyone with the link watch, on the page itself.

Whether a browser may look is asked anew for each request, before anything else. A private page
says nothing of its campaign. Looking changes nothing: neither the campaign nor the copy of the
fight that the tools go on from.

The work has two threads of its own, so a crowd of viewers waits for each other and not the
players for them. One drawing is made for each save of a campaign, however many watch, and
"anything new?" is answered from the campaign's version alone.

Behind the same sign-in is the page where a player makes keys for apps that can't sign in."""

from __future__ import annotations

import asyncio
import contextvars
import hmac
import logging
import re
import secrets
import unicodedata
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date
from hashlib import sha256
from html import escape
from pathlib import Path
from typing import Literal
from urllib.parse import parse_qs

from nat20_bridge.encounter import sanitize_name
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response
from starlette.routing import Route

from glitnir_mcp import __version__, homebrew, pictures, tokens
from glitnir_mcp.campaign import Campaign
from glitnir_mcp.drawing import badge, is_a_part, legend, picture
from glitnir_mcp.errors import GameError, where
from glitnir_mcp.fights import as_it_stands
from glitnir_mcp.limits import Viewers
from glitnir_mcp.pictures import Picture, Pictures
from glitnir_mcp.signin import KEY_HEADER
from glitnir_mcp.store import (
    MOST_KEYS,
    NO_ROOM_FOR_KEYS,
    SIGN_IN_FIRST,
    Key,
    Look,
    NoKeyError,
    Store,
    Visitor,
)
from glitnir_mcp.visiting import Door, SignInError
from glitnir_mcp.watching import Creature, Shown, shown

_LOGGER = logging.getLogger("glitnir_mcp")

PATH = "/f/"
# Where the sign-in service sends browsers back to. Whoever hosts the server registers it there.
SIGNED_IN = f"{PATH}signed-in"
# No campaign's page: their codes are longer.
_KEYS = "keys"
KEYS = f"{PATH}{_KEYS}"
# All drawings together, with the pictures of their creatures. A drawing is between 5 and 100 KB, a
# picture 4 KB as a rule.
_MOST_BYTES = 8 * 1024 * 1024
_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'self'; script-src 'self'; "
    "connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
    # The address goes to no other site. With "no-referrer" our own forms would come without
    # their origin too, as if from anywhere.
    "Referrer-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
    "X-Robots-Tag": "noindex",
}
# A picture's address changes with it, so it can be kept for good.
_KEPT_FOR_GOOD = {"Cache-Control": "public, max-age=31536000, immutable"}
# The addresses of the creatures' pictures are keyed: the tiles are public, so from the bytes alone
# anybody could work out an address and ask whether some campaign here shows that creature.
_KEY = secrets.token_bytes(32)
# Neither a browser nor a server on the way keeps a page: it ends with its campaign.
_KEPT_NOWHERE = {"Cache-Control": "no-store"}
_HTML = "text/html; charset=utf-8"

_OVER = "The fight is over. The next one of this campaign shows here by itself when it starts."
_CANT_BE_SHOWN = (
    "This fight can't be shown any more. The next one of this campaign shows here by itself when "
    "it starts."
)
_TOO_MANY = "Too many viewers right now. The page tries again by itself."
# Seconds. The script waits as long.
_TRY_AGAIN = "15"

_PRIVATE = "This map is private"
_SHARE = "Let anyone with the link watch"
_NO_COOKIE = (
    "The sign-in took longer than 10 minutes, or this browser doesn't keep cookies, as some apps' "
    "built-in browsers don't. Open the page's link again, best in Safari, Chrome or Firefox "
    "itself, and sign in there if it asks you to."
)
_TOO_MANY_SIGN_INS = "Too many sign-ins right now. Try again in a minute."
_TOO_MANY_CLICKS = "This page is asked for too often right now. Try again in a minute."
_NOT_FROM_HERE = "This didn't come from the page itself, so nothing was changed."
_YOUR_KEYS = "Keys for your apps"
_WHAT_FOR = "An app that can't sign in to Glitnir, such as SillyTavern, can use a key instead."
_CAREFUL = (
    "Whoever has a key can play, change and delete your campaigns. Give it only to an app that you "
    "trust, and never write it in a chat."
)
_NO_NAME = "Give the key a name, so that you know later which app it is for."
_LONGEST_NAME = 40
# Under a map with a picture. The style sheet alone does the switching.
_SWITCH = (
    '<p class="switch"><label><input type="checkbox" id="rules"> Show rules marks</label></p>'
    '<p class="switch quiet">Whatever has no mark is only decoration. '
    "So are light and weather.</p>"
)


@dataclass(frozen=True)
class _Drawn:
    """What a page shows of the campaign, whoever looks."""

    as_of: str
    campaign: str
    # The line under the title.
    line: str
    # As it is sent, which is also what it takes in memory.
    fight: bytes
    # Of the creatures on it, by the last part of their addresses.
    pictures: Mapping[str, bytes] = field(default_factory=dict)


class _Album:
    """The pictures of the creatures of one drawing."""

    def __init__(self) -> None:
        self.pictures: dict[str, bytes] = {}

    def __call__(
        self, token: str, rim: tokens.Color | None = None, *, lying: bool, dead: bool
    ) -> str:
        content = tokens.picture(token, rim, lying=lying, dead=dead)
        name = f"{hmac.new(_KEY, content, sha256).hexdigest()[:32]}.png"
        self.pictures[name] = content
        return f"{PATH}token/{name}"


class _Shelf:
    """The latest drawing of each page, and the pictures that these have, each once. The drawings
    untouched for longest go first."""

    def __init__(self, most_bytes: int) -> None:
        self._most = most_bytes
        self._drawn: OrderedDict[str, _Drawn] = OrderedDict()
        self._size = 0
        # Name to the picture and the number of drawings that have it.
        self._pictures: dict[str, tuple[bytes, int]] = {}

    def picture(self, name: str) -> bytes | None:
        """One that a drawing here has."""
        found = self._pictures.get(name)
        return None if found is None else found[0]

    def find(self, page: str, as_of: str) -> _Drawn | None:
        drawn = self._drawn.get(page)
        if drawn is None or drawn.as_of != as_of:
            return None
        self._drawn.move_to_end(page)
        return drawn

    def keep(self, page: str, drawn: _Drawn) -> None:
        self.forget(page)
        self._drawn[page] = drawn
        self._size += len(drawn.fight)
        for name, content in drawn.pictures.items():
            _, held = self._pictures.get(name, (content, 0))
            self._pictures[name] = content, held + 1
            self._size += 0 if held else len(content)
        while self._size > self._most:
            self.forget(next(iter(self._drawn)))

    def forget(self, page: str) -> None:
        if not (gone := self._drawn.pop(page, None)):
            return
        self._size -= len(gone.fight)
        for name in gone.pictures:
            content, held = self._pictures.pop(name)
            if held > 1:
                self._pictures[name] = content, held - 1
            else:
                self._size -= len(content)


class _Pages:
    def __init__(
        self,
        store: Store,
        door: Door,
        viewers: Viewers,
        sign_ins: Viewers,
        grounds: Pictures,
        *,
        has_keys: bool,
    ) -> None:
        self._grounds = grounds
        self._has_keys = has_keys
        # Everybody signs in for that one page, so it takes as many as all maps together.
        self._sign_ins_for_keys = Viewers(of_a_page=300, together=300)
        self._store = store
        self._door = door
        self._viewers = viewers
        self._sign_ins = sign_ins
        self._shelf = _Shelf(_MOST_BYTES)
        self._looking = ThreadPoolExecutor(max_workers=1, thread_name_prefix="look")
        # A fight that the tools don't keep any more is played from its start for this, which
        # can take a second and more.
        self._drawing = ThreadPoolExecutor(max_workers=1, thread_name_prefix="draw")
        self._one_at_a_time = asyncio.Lock()

    # ── looking ──────────────────────────────────────────────────────────────

    async def whole(self, request: Request) -> Response:
        """The page, with the fight as it stands: it can be read without the script too."""
        answer = await self._answer(request, whole=True)
        # For this page and for whatever the script puts into it later.
        answer.headers["Content-Security-Policy"] += "; img-src 'self'"
        return answer

    async def token(self, request: Request) -> Response:
        """A creature's picture, while a drawing here has it. Nothing is drawn for the asking."""
        name = request.path_params["name"]
        content = self._shelf.picture(name)
        if content is None:
            return _nothing()
        return _kept_for_good(request, content, "image/png", f'"{name.removesuffix(".png")}"')

    async def now(self, request: Request) -> Response:
        """What the script puts into the page, or 304 when the page has it already."""
        return await self._answer(request, whole=False)

    async def _answer(self, request: Request, *, whole: bool) -> Response:
        page, session = request.path_params["page"], self._door.session(request)
        look = await self._look(page, session)
        if not self._fits(page, look):
            text = _TOO_MANY.encode()
            if whole:
                # It has the script, which tries again. And its owner can still get in.
                foot = f"{_head('Glitnir', '')}{_foot(page, look)}" if look else ""
                text = _document("Glitnir", foot, trouble=_TOO_MANY)
            return _html(text, {"Retry-After": _TRY_AGAIN}, status=429)
        drawn = None
        if look and look.allowed:
            etag = self._etag(look.as_of, look)
            # A server on the way that packs the reply marks the tag as a weak one.
            if request.headers.get("if-none-match", "").removeprefix("W/") == etag:
                return Response(status_code=304, headers=_HEADERS | _KEPT_NOWHERE | {"ETag": etag})
            drawn = self._shelf.find(page, look.as_of)
            if drawn is None:
                drawn = await self._drawn(page)
                # The drawing takes a while, and the page may have become private meanwhile.
                look = await self._look(page, session)
        if look and not look.allowed:
            return _shown(_PRIVATE, _private(page, look), whole=whole, status=403)
        if look is None or drawn is None:
            return _nothing(whole=whole)
        etag = self._etag(drawn.as_of, look)
        return _shown(drawn.campaign, _campaign(page, look, drawn), whole=whole, etag=etag)

    def _etag(self, as_of: str, look: Look) -> str:
        # Another version of the server, or other pictures, may draw the same fight differently.
        seen = f"{__version__} {as_of} {look.shared} {look.signed_in} {look.owns}"
        if self._grounds.of_maps:
            seen += f" {self._grounds.digest}"
        # A server that started anew has other addresses for the creatures' pictures.
        seen += f" {hmac.new(_KEY, b'etag', sha256).hexdigest()}"
        return f'"{sha256(seen.encode()).hexdigest()[:20]}"'

    def _fits(self, page: str, look: Look | None) -> bool:
        """Whether one more request for this page fits."""
        if look is None:
            return self._viewers.guess()
        return self._viewers.look(page, owns=look.owns)

    async def _look(self, page: str, session: str = "") -> Look | None:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._looking, self._store.look, page, session)

    async def _drawn(self, page: str) -> _Drawn | None:
        """The page as the campaign was saved last. Whoever waited for somebody else's drawing
        finds it here."""
        async with self._one_at_a_time:
            look = await self._look(page)
            if look is None:
                self._shelf.forget(page)
                return None
            drawn = self._shelf.find(page, look.as_of)
            if drawn is None:
                loop = asyncio.get_running_loop()
                # In a context of its own, which then holds the campaign's homebrew.
                context = contextvars.copy_context()
                drawn = await loop.run_in_executor(
                    self._drawing, context.run, self._draw, page, look.as_of
                )
                if drawn is not None:
                    self._shelf.keep(page, drawn)
            return drawn

    def _draw(self, page: str, as_of: str) -> _Drawn | None:
        """The page as it is now: ``as_of``, or saved since."""
        try:
            found = self._store.shown_on(page)
            if found is None:
                return None
            as_of, row = found
            homebrew.use(row.campaign, row.library)
            pictures.IN_USE.set(self._grounds)
            line, fight, creatures = asyncio.run(_body(row.campaign))
            return _Drawn(as_of, row.campaign.name, line, fight.encode(), creatures)
        except Exception as exc:  # noqa: BLE001  # the web server would log its message
            _LOGGER.error("a page crashed: %s", where(exc))  # noqa: TRY400  # the message stays out
            return _Drawn(as_of, "Glitnir", _CANT_BE_SHOWN, b"")

    # ── signing in ───────────────────────────────────────────────────────────

    async def sign_in(self, request: Request) -> Response:
        """To the sign-in service, and from there back to one of our pages. For a page that
        exists it isn't counted: it costs nothing, and a crowd would keep the owner out."""
        page = request.query_params.get("to", "")
        look = await self._way_back(page, self._door.session(request))
        if look is None:
            return self._no_such_page()
        try:
            return _bare(await self._door.send_off(page, anew=look.signed_in and not look.owns))
        except SignInError as exc:
            return _not_signed_in(str(exc), page, status=exc.status)

    async def signed_in(self, request: Request) -> Response:
        """Back from the sign-in service."""
        begun = self._door.begun(request)
        if begun is None:
            return _not_signed_in(_NO_COOKIE)
        if await self._way_back(begun.page) is None:
            return self._no_such_page()
        sign_ins = self._sign_ins_for_keys if begun.page == _KEYS else self._sign_ins
        try:
            code = self._door.code(request, begun)
            if not sign_ins.look(begun.page):
                return _not_signed_in(_TOO_MANY_SIGN_INS, begun.page, status=429)
            account = await self._door.account(code, begun)
        except SignInError as exc:
            return _not_signed_in(str(exc), begun.page, status=exc.status)
        answer = _to(begun.page)
        self._door.let_in(answer, await asyncio.to_thread(self._store.begin_session, account))
        return answer

    async def _way_back(self, page: str, session: str = "") -> Look | None:
        """A page that a sign-in may lead back to. The one for keys is nobody's own, so whoever is
        signed in there and signs in again is asked which account it shall be."""
        if page != _KEYS or not self._has_keys:
            return await self._look(page, session)
        visitor = await asyncio.to_thread(self._store.visitor, session)
        return Look(as_of="", shared=False, signed_in=visitor is not None, owns=False)

    def _no_such_page(self) -> Response:
        if self._viewers.guess():
            return _nothing()
        return _message("Not now", _TOO_MANY_CLICKS, None, status=429)

    # ── the buttons ──────────────────────────────────────────────────────────

    async def share(self, request: Request) -> Response:
        return await self._change(request, "share")

    async def make_private(self, request: Request) -> Response:
        return await self._change(request, "private")

    async def sign_out(self, request: Request) -> Response:
        return await self._change(request, "sign-out")

    async def _change(
        self, request: Request, what: Literal["share", "private", "sign-out"]
    ) -> Response:
        """A button was pressed. Whoever may not press it only gets the page as it is."""
        page, session = request.path_params["page"], self._door.session(request)
        look = await self._look(page, session)
        if look is None:
            return self._no_such_page()
        if not self._fits(page, look):
            return _message("Not now", _TOO_MANY_CLICKS, page, status=429)
        if not self._door.from_our_page(request):
            return _message("Nothing changed", _NOT_FROM_HERE, page, status=403)
        answer = _to(page)
        if what == "sign-out":
            if look.signed_in:
                await asyncio.to_thread(self._store.end_session, session)
            self._door.let_out(answer)
        elif look.owns:
            await asyncio.to_thread(self._store.share, page, session, shared=what == "share")
        return answer


class _KeysPage:
    """Where a player makes a key for an app that can't sign in, sees it once, and revokes it.
    ``tools`` is the address of the tools, which the app needs too."""

    def __init__(self, store: Store, door: Door, viewers: Viewers, tools: str) -> None:
        self._store = store
        self._door = door
        self._viewers = viewers
        self._tools = tools

    async def show(self, request: Request) -> Response:
        visitor = await self._visitor(request)
        return self._too_many(visitor) or await self._page(visitor)

    async def make(self, request: Request) -> Response:
        return await self._change(request, "make")

    async def revoke(self, request: Request) -> Response:
        return await self._change(request, "revoke")

    async def sign_out(self, request: Request) -> Response:
        return await self._change(request, "sign-out")

    async def _change(
        self, request: Request, what: Literal["make", "revoke", "sign-out"]
    ) -> Response:
        """A button was pressed. Whoever isn't signed in any more is asked to."""
        visitor = await self._visitor(request)
        if refusal := self._too_many(visitor):
            return refusal
        if not self._door.from_our_page(request):
            return _message("Nothing changed", _NOT_FROM_HERE, _KEYS, status=403)
        answer = _to(_KEYS)
        if visitor is None:
            return answer
        session = self._door.session(request)
        if what == "sign-out":
            await asyncio.to_thread(self._store.end_session, session)
            self._door.let_out(answer)
            return answer
        form = parse_qs((await request.body()).decode(errors="replace"))
        if what == "revoke":
            sha256 = form.get("key", [""])[0]
            await asyncio.to_thread(self._store.revoke_key, visitor.account, sha256)
            return answer
        # Without marks that nobody sees: a name of them alone would be none.
        seen = "".join(c for c in form.get("name", [""])[0] if unicodedata.category(c) != "Cf")
        name = sanitize_name(seen, _LONGEST_NAME)
        if not name:
            return await self._page(visitor, _NO_NAME)
        try:
            key = await asyncio.to_thread(self._store.add_key, session, name)
        except NoKeyError as exc:
            return await self._page(await self._visitor(request), str(exc))
        # The answer to the button itself. So the key is at no address, and a page that is loaded
        # again finds the name taken.
        body = _new_key(name, key, self._tools)
        return _html(_document("Your new key", body, follows=False))

    async def _visitor(self, request: Request) -> Visitor | None:
        return await asyncio.to_thread(self._store.visitor, self._door.session(request))

    def _too_many(self, visitor: Visitor | None) -> Response | None:
        """Each account is counted by itself. Whoever isn't signed in gets one short page that
        costs nothing more, and counting those would let a crowd close it."""
        if visitor is None or self._viewers.look(visitor.account, owns=True):
            return None
        return _message("Not now", _TOO_MANY_CLICKS, _KEYS, status=429)

    async def _page(self, visitor: Visitor | None, refusal: str = "") -> Response:
        """``refusal``: why no key was made."""
        title = "No key was made" if refusal else _YOUR_KEYS
        head = _head(title, escape(refusal or _WHAT_FOR))
        if visitor is None:
            body = _keys_of_whom()
        else:
            keys = await asyncio.to_thread(self._store.keys, visitor.account)
            body = _keys(keys, lately=visitor.lately)
        text = _document(title, f'{head}<div class="keys">{body}</div>', follows=False)
        return _html(text, status=400 if refusal else 200)


async def _body(campaign: Campaign) -> tuple[str, str, Mapping[str, bytes]]:
    """The line under the title, the fight below it, and the pictures that it has."""
    if campaign.fight is None:
        return _OVER, "", {}
    try:
        async with as_it_stands(campaign, keeps=False) as battle:
            assert battle is not None  # nosec B101  # a fight is running
            fight = shown(campaign, battle)
            album = _Album()
            drawn = _fight(fight, album)
            line = f"<b>Round {fight.round}.</b> {escape(fight.turn)}"
            return line, drawn, album.pictures
    except GameError:  # its reason names every foe
        return _CANT_BE_SHOWN, "", {}


# ── the page's text ──────────────────────────────────────────────────────────


def _head(title: str, line: str) -> str:
    """The script reads the line out when it changes."""
    return f'<h1>{escape(title)}</h1><p id="turn">{line}</p>'


def _campaign(page: str, look: Look, drawn: _Drawn) -> str:
    who = _who_can_watch(page, look) if look.owns else ""
    return f"{_head(drawn.campaign, drawn.line)}{who}{drawn.fight.decode()}{_foot(page, look)}"


def _private(page: str, look: Look) -> str:
    """The same for each campaign: only the page's own code is in it."""
    if look.signed_in:
        yours = (
            "<p>You are signed in, but the campaign is on another account. If that one is yours "
            f"too, sign in with it.</p>{_button(page, 'Sign in again')}"
        )
    else:
        yours = (
            "<p><b>Is it yours?</b> Sign in with the account that you chose when you connected "
            f"Glitnir to the chat.</p>{_button(page, 'Sign in')}"
        )
    return (
        f"{_head(_PRIVATE, 'Only the campaign&#x27;s player can see it.')}{yours}"
        "<p><b>Is it somebody else&#x27;s?</b> Ask them to open this page, sign in and press "
        f"“{_SHARE}”. Then the map shows here by itself.</p>"
        f"{_sign_out(page) if look.signed_in else ''}"
    )


def _who_can_watch(page: str, look: Look) -> str:
    """Each button says what it does and does that, also when the page is an old one."""
    told, press, does, look_of_it = (
        ("Anyone with the link can watch.", "Make it private again", "private", "watch quieter")
        if look.shared
        else ("Only you can see this page.", _SHARE, "share", "watch")
    )
    return (
        f'<form class="{look_of_it}" method="post" action="{PATH}{page}/{does}">'
        f"<p>{told}</p><button>{press}</button></form>"
    )


def _sign_out(page: str) -> str:
    return (
        f'<form class="account" method="post" action="{PATH}{page}/sign-out">'
        "<p>You are signed in.</p><button>Sign out</button></form>"
    )


def _foot(page: str, look: Look) -> str:
    """Who is signed in, and for everyone but the owner how the owner would sign in."""
    if look.owns:
        return _sign_out(page)
    if look.signed_in:
        return (
            '<p class="account">This campaign is on another account. If that one is yours too, '
            f'<a href="{_sign_in(page)}">sign in with it</a> to choose who can watch.</p>'
            f"{_sign_out(page)}"
        )
    return (
        f'<p class="account">Is this your campaign? <a href="{_sign_in(page)}">Sign in</a> to '
        "choose who can watch.</p>"
    )


def _keys_of_whom() -> str:
    return (
        "<p>To make one, sign in with the account that you use for Glitnir in your other chats."
        f"</p>{_button(_KEYS, 'Sign in')}"
    )


def _keys(keys: Sequence[Key], *, lately: bool) -> str:
    """An account's keys, with a form for the next one if its player signed in ``lately``."""
    listed = "".join(
        f"<li><div><strong>{escape(key.name)}</strong>"
        f'<span class="more">Made on {_day(key.made_on)}. '
        f"{f'Last used on {_day(key.used_on)}' if key.used_on else 'Not used yet'}.</span></div>"
        f'<form class="quieter" method="post" action="{KEYS}/revoke">'
        f'<button name="key" value="{key.sha256}" aria-label="Revoke {escape(key.name)}">Revoke'
        "</button></form></li>"
        for key in keys
    )
    if len(keys) >= MOST_KEYS:
        make = f"<p>{NO_ROOM_FOR_KEYS}</p>"
    elif not lately:
        make = f"<p>{SIGN_IN_FIRST}</p>{_button(_KEYS, 'Sign in again')}"
    else:
        make = (
            f'<form class="watch" method="post" action="{KEYS}">'
            '<label for="name">Name of the app</label>'
            f'<input id="name" name="name" maxlength="{_LONGEST_NAME}" autocomplete="off" required>'
            "<button>Make a key</button></form>"
        )
    return (
        f"<p>{_CAREFUL}</p><h2>Your keys</h2>"
        f"{f'<ul class="people">{listed}</ul>' if keys else '<p>None yet.</p>'}"
        f"<h2>A new key</h2>{make}"
        '<p class="quiet">A key that you revoke stops working at once. The others go on. '
        "Days are in UTC.</p>"
        f'<form class="account" method="post" action="{KEYS}/sign-out"><p>You are signed in. '
        f'<a href="{_sign_in(_KEYS)}">Sign in with another account</a></p>'
        "<button>Sign out</button></form>"
    )


def _new_key(name: str, key: str, tools: str) -> str:
    return (
        f"{_head('Your new key', 'Copy it now. It is shown only this once.')}"
        f'<div class="keys"><code class="key">{key}</code>'
        f"<p>It is for {escape(name)}. Enter it there as a header:</p>"
        f"<ul><li>Address of the server: <code>{escape(tools)}</code></li>"
        f"<li>Name of the header: <code>{KEY_HEADER}</code></li>"
        "<li>Value of the header: the key</li></ul>"
        f'<p>{_CAREFUL}</p><p><a class="button" href="{KEYS}">I have copied it</a></p></div>'
    )


def _day(day: str) -> str:
    on = date.fromisoformat(day)
    return f"{on.day} {on:%B %Y}"


def _button(page: str, text: str) -> str:
    return f'<p><a class="button" href="{_sign_in(page)}">{text}</a></p>'


def _sign_in(page: str) -> str:
    return f"{PATH}sign-in?to={page}"


def _fight(fight: Shown, album: _Album) -> str:
    ours = [c for c in fight.creatures if c.ours]
    theirs = [c for c in fight.creatures if not c.ours]
    part = (
        "The map is bigger: only the part around the fight is shown. " if is_a_part(fight) else ""
    )
    found = pictures.IN_USE.get().find(fight.map_name, fight.look, fight.scene)
    entries = legend(fight, painted=found is not None)
    marks = "".join(f"<li>{mark}{escape(words)}</li>" for mark, words in entries)
    drawn = picture(fight, album, _address(found) if found else None)
    switch = _SWITCH if found else ""
    # ``data-keep``: the script looks inside for what changed, so that the switch stays as it is
    # and a map that is scrolled stays where it is.
    return (
        '<div class="fight" data-keep><div data-keep><div class="map-box" data-keep '
        'role="group" aria-label="The map. In a narrow window it scrolls sideways.">'
        f'<div class="stage" data-keep>{drawn}{_floor(drawn)}</div></div>'
        f'{switch}<ul class="legend">{marks}</ul></div>'
        f"<div><h2>The heroes&#x27; side</h2>{_people(ours, album)}<h2>Foes in sight</h2>"
        f"{_people(theirs, album) if theirs else '<p>None.</p>'}"
        '<p class="quiet">Foes that no hero can see are never shown here. '
        f"{part}Places are column, row on the map, and one square is 5 ft.</p></div></div>"
    )


def _floor(drawn: str) -> str:
    """As wide as a narrow window lets the map get, 28 pixels a square. Below that the map
    scrolls in its own box."""
    found = re.search(r' width="(\d+)"', drawn)
    assert found is not None  # nosec B101  # the map says how wide it is
    return f'<svg class="floor" width="{int(found[1]) * 7 // 10}" height="0" aria-hidden="true"/>'


def _address(found: Picture) -> str:
    return f"{PATH}map/{found.file}"


def _people(creatures: Sequence[Creature], album: _Album) -> str:
    standing = "".join(_person(c, album) for c in creatures if c.state != "dead")
    dead = "".join(
        f"<li>{badge(c, album)}{escape(c.name)}, {c.health}, at {c.cell}</li>"
        for c in creatures
        if c.state == "dead"
    )
    return (f'<ul class="people">{standing}</ul>' if standing else "") + (
        f'<ul class="dead">{dead}</ul>' if dead else ""
    )


def _person(creature: Creature, album: _Album) -> str:
    size = [creature.size] if creature.big else []
    more = ", ".join([f"at {creature.cell}", *size, *creature.notes])
    return (
        f"<li{' class="turn"' if creature.turn else ''}>{badge(creature, album)}"
        f"<div><p><span><strong>{escape(creature.name)}</strong>"
        f"{' <em>acting now</em>' if creature.turn else ''}"
        f"{' <em>can use a Reaction</em>' if creature.asked else ''}</span> "
        f"<span>{escape(creature.health)}</span></p>"
        f'{_bar(creature.left)}<span class="more">{escape(more)}</span></div></li>'
    )


def _bar(left: float | None) -> str:
    if left is None:
        return ""
    state = "well" if left > 0.5 else "hurt"
    return (
        f'<svg class="bar {state}" viewBox="0 0 100 4" preserveAspectRatio="none" '
        f'aria-hidden="true"><rect class="all" width="100" height="4"/>'
        f'<rect class="left" width="{100 * left:.0f}" height="4"/></svg>'
    )


def _document(
    title: str, body: str, *, etag: str = "", trouble: str = "", follows: bool = True
) -> bytes:
    """``follows``: with the script, for a page that can change."""
    script = (
        f'<script src="{PATH}page.js?v={__version__}" defer></script>'
        "<noscript><p>Load the page again to see what happened since.</p></noscript>"
    )
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="color-scheme" content="light dark"><meta name="robots" content="noindex">'
        f"<title>{escape(title)}</title>"
        f'<link rel="stylesheet" href="{PATH}page.css?v={__version__}"></head><body>'
        f'<main id="now" data-seen="{escape(etag)}">{body or f"<h1>{escape(title)}</h1>"}</main>'
        '<p id="said" role="status"></p>'
        f'<p id="trouble"{"" if trouble else " hidden"}>{trouble}</p>'
        f"{script if follows else ''}"
        '<footer><a href="https://glitnir.tapestria.quest/">Glitnir: RPG Tools</a>'
        '<p>Made by the creator of <a href="https://tapestria.quest">Tapestria</a>, an open world'
        " RPG shared by all players. Your account works there too.</p></footer>"
        "</body></html>"
    ).encode()


# ── over HTTP ────────────────────────────────────────────────────────────────


def _html(text: bytes, more: Mapping[str, str] | None = None, *, status: int = 200) -> Response:
    headers = _HEADERS | _KEPT_NOWHERE | dict(more or {})
    return Response(text, status_code=status, headers=headers, media_type=_HTML)


def _shown(
    title: str, body: str, *, whole: bool, status: int = 200, etag: str | None = None
) -> Response:
    text = _document(title, body, etag=etag or "") if whole else body.encode()
    return _html(text, {"ETag": etag} if etag else None, status=status)


def _message(title: str, words: str, page: str | None, *, status: int, again: str = "") -> Response:
    """A short page of its own. ``page``: the one to go back to, which exists."""
    where_to = "your keys" if page == _KEYS else "the map"
    back = "" if page is None else f'<p><a href="{PATH}{page}">Back to {where_to}</a></p>'
    body = f"{_head(title, escape(words))}{again}{back}"
    return _html(_document(title, body, follows=False), status=status)


def _not_signed_in(words: str, page: str | None = None, *, status: int = 400) -> Response:
    again = "" if page is None else _button(page, "Try again")
    return _message("The sign-in didn't work", words, page, status=status, again=again)


def _nothing(*, whole: bool = True) -> Response:
    title = "Nothing to see here"
    body = _head(title, "The link is wrong, or its campaign was deleted.")
    return _html(_document(title, body, follows=False) if whole else body.encode(), status=404)


async def _no_page(_request: Request) -> Response:
    return _nothing()


def _to(page: str) -> Response:
    return _bare(RedirectResponse(f"{PATH}{page}", 303))


def _bare(answer: Response) -> Response:
    """An answer without a page, such as a redirect."""
    answer.headers.update(_HEADERS | _KEPT_NOWHERE)
    return answer


def _file(name: str, kind: str) -> Route:
    """A file beside this one. Its address names the version, so a browser can keep it."""
    text = Path(__file__).with_name(name).read_text(encoding="utf-8")

    async def send(_request: Request) -> Response:
        headers = _HEADERS | {"Cache-Control": "public, max-age=86400"}
        return Response(text, headers=headers, media_type=kind)

    return Route(f"{PATH}{name}", send)


def _picture(found: Picture) -> Route:
    """A map's picture, for anybody: it holds nothing of a campaign."""

    async def send(request: Request) -> Response:
        return _kept_for_good(request, found.content, found.kind, f'"{found.digest}"')

    return Route(_address(found), send)


def _kept_for_good(request: Request, content: bytes, kind: str, etag: str) -> Response:
    headers = _HEADERS | _KEPT_FOR_GOOD | {"ETag": etag}
    if request.headers.get("if-none-match", "").removeprefix("W/") == etag:
        return Response(status_code=304, headers=headers)
    return Response(content, headers=headers, media_type=kind)


def add_pages(
    app: Starlette,
    store: Store,
    door: Door,
    viewers: Viewers | None = None,
    sign_ins: Viewers | None = None,
    grounds: Pictures = pictures.NONE,
    tools: str | None = None,
) -> None:
    """Serve the pages of the campaigns in ``store`` below ``PATH``. Their owners come in by
    ``door``. ``grounds``: pictures of built-in maps, for the fights on them. ``tools``: the
    address of the tools, for which players can make keys. Without it there is no page for that."""
    # Each one asks the sign-in service.
    sign_ins = sign_ins or Viewers(of_a_page=30, together=300)
    viewers = viewers or Viewers()
    pages = _Pages(store, door, viewers, sign_ins, grounds, has_keys=tools is not None)
    if tools is not None:
        keys = _KeysPage(store, door, viewers, tools)
        app.router.routes.extend(
            [
                Route(KEYS, keys.show),
                Route(KEYS, keys.make, methods=["POST"]),
                Route(f"{KEYS}/revoke", keys.revoke, methods=["POST"]),
                Route(f"{KEYS}/sign-out", keys.sign_out, methods=["POST"]),
            ]
        )
    app.router.routes.extend(
        [
            _file("page.css", "text/css; charset=utf-8"),
            _file("page.js", "text/javascript; charset=utf-8"),
            *map(_picture, grounds.of_maps.values()),
            Route(f"{PATH}token/{{name}}", pages.token),
            Route(f"{PATH}sign-in", pages.sign_in),
            Route(SIGNED_IN, pages.signed_in),
            Route(f"{PATH}{{page}}", pages.whole),
            Route(f"{PATH}{{page}}/now", pages.now),
            Route(f"{PATH}{{page}}/share", pages.share, methods=["POST"]),
            Route(f"{PATH}{{page}}/private", pages.make_private, methods=["POST"]),
            Route(f"{PATH}{{page}}/sign-out", pages.sign_out, methods=["POST"]),
            # Else the app would send whoever adds a slash on, with none of the headers.
            Route(f"{PATH}{{more:path}}", _no_page),
        ]
    )


__all__ = ["KEYS", "PATH", "SIGNED_IN", "add_pages"]
