"""Keys for apps that can't sign in: a player makes one on a page, and the app sends it."""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import time
from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import asynccontextmanager, closing
from html import unescape
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from glitnir_mcp.limits import Viewers
from glitnir_mcp.pages import KEYS
from glitnir_mcp.signin import KEY_HEADER
from glitnir_mcp.store import Store
from tests.conftest import BROM, Player, campaigns_in
from tests.page_server import CLIENT_ID, SHARE, Browser, link_in, page_server, sign_in_address
from tests.sign_in_service import SignInService
from tests.test_accounts import _CHATGPT, _HEADERS, Glitnir, _cli, _free_port, _sign_in_service

_OPTIONS = ("--pages-client-id", CLIENT_ID, "--player-keys")
_UNKNOWN = f"glt_{'2' * 32}"
_SHOWN = re.compile(r'<code class="key">(glt_[2-9a-z]{32})</code>')


@pytest.fixture(scope="module")
def service() -> Iterator[SignInService]:
    with _sign_in_service(f"http://127.0.0.1:{_free_port()}/mcp") as service:
        yield service


@pytest.fixture(scope="module")
def glitnir(service: SignInService, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Glitnir]:
    """One server for the whole file. Each test has accounts of its own."""
    port = urlsplit(service.audience).port
    assert port
    with Glitnir(port, tmp_path_factory.mktemp("data"), service).running(*_OPTIONS) as server:
        yield server


class KeysPage:
    """The page for keys in the browser of one account."""

    def __init__(self, glitnir: Glitnir, http: httpx2.AsyncClient) -> None:
        self.http = http
        self.link = f"{glitnir.url.removesuffix('/mcp')}{KEYS}"
        self.browser = Browser(http, glitnir.service)

    async def text(self) -> str:
        answer = await self.http.get(self.link)
        assert answer.status_code == 200
        return answer.text

    async def send(self, more: str = "", *, headers: Any = None, **form: str) -> httpx2.Response:
        """Press a button as a browser does it."""
        origin = {"origin": self.link.removesuffix(KEYS)}
        return await self.http.post(
            f"{self.link}{more}", data=form, headers=origin if headers is None else headers
        )

    async def make(self, name: str) -> str:
        answer = await self.send(name=name)
        assert answer.status_code == 200, answer.text
        found = _SHOWN.search(answer.text)
        assert found
        return found[1]

    async def revoke(self, name: str) -> httpx2.Response:
        button = re.search(
            rf'<button name="key" value="(\w+)" aria-label="Revoke {re.escape(name)}">',
            await self.text(),
        )
        assert button
        return await self.send("/revoke", key=button[1])

    async def names(self) -> list[str]:
        return re.findall(r"<li><div><strong>(.*?)</strong>", await self.text())


@asynccontextmanager
async def _page(glitnir: Glitnir, account: str | None = None) -> AsyncIterator[KeysPage]:
    async with httpx2.AsyncClient(timeout=30) as http:
        page = KeysPage(glitnir, http)
        if account is not None:
            answer = await page.browser.sign_in(page.link, account)
            assert (str(answer.url), answer.status_code) == (page.link, 200)
        yield page


@asynccontextmanager
async def _app(glitnir: Glitnir, key: str) -> AsyncIterator[Player]:
    """An app that has a key and no sign-in."""
    async with (
        httpx2.AsyncClient(headers={KEY_HEADER: key}, timeout=30) as http,
        Client(streamable_http_client(glitnir.url, http_client=http)) as client,
    ):
        yield Player(client)


async def _call(
    glitnir: Glitnir,
    tool: str,
    headers: Sequence[tuple[str, str | bytes]] = (),
    *,
    meta: dict[str, Any] | None = None,
    query: str = "",
    **arguments: Any,
) -> httpx2.Response:
    """One bare tool call."""
    params = {"name": tool, "arguments": arguments} | ({"_meta": meta} if meta else {})
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
    async with httpx2.AsyncClient(timeout=30) as http:
        sent: Any = [*_HEADERS.items(), *headers]
        return await http.post(f"{glitnir.url}{query}", json=call, headers=sent)


async def _opens(glitnir: Glitnir, key: str) -> bool:
    answer = await _call(glitnir, "list_campaigns", [(KEY_HEADER, key)])
    assert answer.status_code in (200, 401)
    return answer.status_code == 200


def _rows(data: Path, sql: str, *values: str) -> list[Any]:
    with closing(sqlite3.connect(data / "campaigns.db", autocommit=True)) as db:
        return db.execute(sql, values).fetchall()


def _on_disk(data: Path) -> bytes:
    return b"".join(file.read_bytes() for file in data.glob("campaigns.db*"))


# ── from the page to the app ─────────────────────────────────────────────────


async def test_a_player_makes_a_key_plays_with_it_and_revokes_it(glitnir: Glitnir) -> None:
    async with _page(glitnir) as page:
        before = await page.text()
        assert "sign in with the account that you use for Glitnir" in before
        assert "<form" not in before
    async with _page(glitnir, "user_maker") as page:
        assert "None yet." in await page.text()
        answer = await page.send(name="SillyTavern")
        # All that the app has to be told.
        for needed in (glitnir.url, KEY_HEADER, "SillyTavern", "only this once"):
            assert needed in answer.text
        found = _SHOWN.search(answer.text)
        assert found
        key = found[1]
        assert "Not used yet." in await page.text()

        async with _app(glitnir, key) as app, glitnir.player("user_maker") as signed_in:
            await app.begin(BROM)
            # The same account as with a sign-in, and nobody else's.
            signed_in.code = app.code
            assert "Brom" in await signed_in.play("get_campaign")
            async with glitnir.player("user_not_the_maker") as other:
                assert "no campaigns" in await other.call("list_campaigns")
            assert "Last used on" in await page.text()

            answer = await page.revoke("SillyTavern")
            assert (answer.status_code, answer.headers["location"]) == (303, KEYS)
            assert not await _opens(glitnir, key)
            assert "Brom" in await signed_in.play("get_campaign")
        assert await page.names() == []


async def test_a_key_is_shown_once(glitnir: Glitnir) -> None:
    async with _page(glitnir, "user_once") as page:
        made = await page.send(name="Phone")
        found = _SHOWN.search(made.text)
        assert found
        assert made.headers["cache-control"] == "no-store"
        assert "etag" not in made.headers
        assert "script" not in made.text
        # The page that is loaded again sends its form again.
        again = await page.send(name="Phone")
        assert again.status_code == 400
        assert "You already have a key called “Phone”" in again.text
        assert await page.names() == ["Phone"]
        for text in (again.text, await page.text()):
            assert "glt_" not in text
        for more in ("/revoke", "/sign-out", "/Phone", "/"):
            assert (await page.http.get(f"{page.link}{more}")).status_code == 404
        assert await _opens(glitnir, found[1])


async def test_an_account_has_five_keys_at_most(glitnir: Glitnir) -> None:
    async with _page(glitnir, "user_five") as page:
        answers = await asyncio.gather(*(page.send(name=f"App {n}") for n in range(8)))
        assert sorted(answer.status_code for answer in answers) == [200] * 5 + [400] * 3
        assert sum("You have 5 keys" in answer.text for answer in answers if answer.is_error) == 3
        keys = [found[1] for answer in answers if (found := _SHOWN.search(answer.text))]
        assert len(set(keys)) == 5
        assert all([await _opens(glitnir, key) for key in keys])
        text = await page.text()
        assert "You have 5 keys" in text
        assert '<input id="name"' not in text
        await page.revoke((await page.names())[0])
        await page.make("Another")
        assert len(await page.names()) == 5
        assert sum([await _opens(glitnir, key) for key in keys]) == 4
    async with _page(glitnir, "user_six") as other:
        await other.make("App 1")


async def test_two_presses_at_once_make_one_key(glitnir: Glitnir) -> None:
    async with _page(glitnir, "user_twice") as page:
        answers = await asyncio.gather(*(page.send(name="Same") for _ in range(6)))
        assert sorted(answer.status_code for answer in answers) == [200] + [400] * 5
        assert await page.names() == ["Same"]


async def test_a_name_is_only_ever_text(glitnir: Glitnir) -> None:
    async with _page(glitnir, "user_names") as page:
        for nothing in ("", "  \r\n\t ", "\u200b", "\ufeff \u202e"):
            answer = await page.send(name=nothing)
            assert answer.status_code == 400
            assert "Give the key a name" in answer.text
        assert (await page.send()).status_code == 400
        odd = "<b onclick=\"x()\">'Zoë' & 日本</b>"
        answer = await page.send(name=odd)
        assert "<b onclick" not in answer.text
        assert odd in unescape(answer.text)
        await page.send(name=odd.upper())
        assert "<b onclick" not in await page.text()
        assert [unescape(name) for name in await page.names()] == [odd]
        await page.revoke((await page.names())[0])
        await page.make("two\r\nlines" + "x" * 5000)
        assert await page.names() == ["two lines" + "x" * 31]
        await page.make("\u202egnp.exe")
        assert (await page.names())[1:] == ["gnp.exe"]


# ── a key that isn't good ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "bad",
    {
        "unknown": lambda _: [_UNKNOWN],
        "cut off": lambda key: [key[:-1]],
        "too long": lambda key: [f"{key}2"],
        "in capitals": lambda key: [key.upper()],
        "huge": lambda _: ["glt_" + "2" * 30_000],
        "not ASCII": lambda _: [f"glt_{'é' * 32}".encode()],
        "empty": lambda _: [""],
        "with Bearer": lambda key: [f"Bearer {key}"],
        "twice": lambda key: [key, key],
        "beside another": lambda key: [key, _UNKNOWN],
    }.items(),
    ids=lambda bad: bad[0].replace(" ", "-"),
)
async def test_a_bad_key_closes_only_what_needs_an_account(glitnir: Glitnir, bad: Any) -> None:
    case, spoil = bad
    async with _page(glitnir, f"user_bad_{case.replace(' ', '_')}") as page:
        good = await page.make("App")
    headers = [(KEY_HEADER, value) for value in spoil(good)]
    # Nor does it matter what ChatGPT would say.
    for meta in (None, _CHATGPT):
        answer = await _call(glitnir, "list_campaigns", headers, meta=meta)
        assert answer.status_code == 401
        told = answer.json()
        assert told["error"] == "invalid_token"
        assert KEY_HEADER in told["error_description"]
        assert told["error_description"].endswith(glitnir.url.replace("/mcp", KEYS))
        challenge = answer.headers["www-authenticate"]
        assert challenge.startswith("Bearer resource_metadata=")
        assert told["error_description"] in challenge
        assert "glt_" not in answer.text + challenge
    for tool, arguments in (
        ("roll_dice", {"dice": "d20"}),
        ("get_srd_entry", {"name": "fireball"}),
    ):
        answer = await _call(glitnir, tool, headers, **arguments)
        assert answer.status_code == 200
        assert answer.json()["result"]["isError"] is False
    assert await _opens(glitnir, good)


async def test_an_app_with_a_bad_key_connects_and_rolls(glitnir: Glitnir) -> None:
    async with _app(glitnir, _UNKNOWN) as app:
        assert (await app.client.list_tools()).tools
        await app.call("roll_dice", dice="d20")


async def test_beside_an_authorization_header_a_key_means_nothing(glitnir: Glitnir) -> None:
    async with _page(glitnir, "user_key") as page:
        key = await page.make("App")
    async with glitnir.player("user_key") as player:
        await player.call("start_campaign", name="By the key")
    token = glitnir.service.token("user_token")
    expired = glitnir.service.token("user_key", exp=int(time.time()) - 60)
    for sent in (key, _UNKNOWN):
        both = [(KEY_HEADER, sent), ("authorization", f"Bearer {token}")]
        assert "no campaigns" in (await _call(glitnir, "list_campaigns", both)).text
    for bad in (f"Bearer {expired}", "Bearer junk", "Basic dXNlcjpwYXNz", ""):
        for tool, arguments in (("list_campaigns", {}), ("roll_dice", {"dice": "d20"})):
            alone = await _call(glitnir, tool, [("authorization", bad)], **arguments)
            beside = [("authorization", bad), (KEY_HEADER, key)]
            answer = await _call(glitnir, tool, beside, **arguments)
            assert answer.status_code == alone.status_code
            assert answer.headers.get("www-authenticate") == alone.headers.get("www-authenticate")
            assert "By the key" not in answer.text


async def test_a_key_counts_only_in_its_header(glitnir: Glitnir) -> None:
    async with _page(glitnir, "user_elsewhere") as page:
        key = await page.make("App")
    for query in (f"?key={key}", f"?{KEY_HEADER}={key}", f"?{KEY_HEADER.lower()}={key}"):
        assert (await _call(glitnir, "list_campaigns", query=query)).status_code == 401
    cookies = f"{KEY_HEADER}={key}; glitnir={key}"
    for header in (("authorization", f"Bearer {key}"), ("cookie", cookies)):
        assert (await _call(glitnir, "list_campaigns", [header])).status_code == 401
    # Nor is it a way into the pages.
    async with httpx2.AsyncClient() as http:
        for sent in ({KEY_HEADER: key}, {"cookie": f"glitnir={key}"}):
            assert "sign in with the account" in (await http.get(page.link, headers=sent)).text


async def test_no_other_site_gets_leave_to_send_a_key(glitnir: Glitnir) -> None:
    for origin in ("http://localhost:8000", "https://elsewhere.example"):
        asks = {
            "origin": origin,
            "access-control-request-method": "POST",
            "access-control-request-headers": KEY_HEADER,
        }
        async with httpx2.AsyncClient() as http:
            answer = await http.options(glitnir.url, headers=asks)
        assert answer.status_code >= 400
        assert not [name for name in answer.headers if name.startswith("access-control-")]


# ── who may press the buttons ────────────────────────────────────────────────


@pytest.mark.parametrize(
    "headers",
    [
        {"origin": "null"},
        {"origin": "https://elsewhere.example"},
        {"accept": "*/*"},
        {"sec-fetch-site": "cross-site"},
        {"sec-fetch-site": "same-site"},
    ],
)
async def test_a_button_on_another_site_does_nothing(
    glitnir: Glitnir, headers: dict[str, str]
) -> None:
    async with _page(glitnir, f"user_forged_{'_'.join(headers.values())}") as page:
        key = await page.make("Mine")
        found = re.search(r'name="key" value="(\w+)"', await page.text())
        assert found
        for more, form in (
            ("", {"name": "Theirs"}),
            ("/revoke", {"key": found[1]}),
            ("/sign-out", {}),
        ):
            answer = await page.send(more, headers=headers, **form)
            assert answer.status_code == 403
            assert "nothing was changed" in answer.text
            assert "Back to your keys" in answer.text
        assert await page.names() == ["Mine"]
        assert await _opens(glitnir, key)


async def test_nobody_else_can_revoke_a_key(glitnir: Glitnir) -> None:
    async with (
        _page(glitnir, "user_keeps") as keeps,
        _page(glitnir, "user_nosy") as nosy,
        _page(glitnir) as nobody,
    ):
        key = await keeps.make("Mine")
        found = re.search(r'name="key" value="(\w+)"', await keeps.text())
        assert found
        assert "Mine" not in await nosy.text()
        for page in (nosy, nobody):
            for form in ({"key": found[1]}, {"key": key}, {}):
                assert (await page.send("/revoke", **form)).status_code == 303
        assert await _opens(glitnir, key)
        # Whoever isn't signed in is asked to, and makes none.
        answer = await nobody.send(name="Ghost")
        assert (answer.status_code, answer.headers["location"]) == (303, KEYS)
    assert not _rows(glitnir.data, "SELECT * FROM keys WHERE name = 'Ghost'")


async def test_a_key_outlives_the_sign_in_that_made_it(glitnir: Glitnir) -> None:
    async with _page(glitnir, "user_ended") as page:
        key = await page.make("App")
        ended = "UPDATE sessions SET ends_at = datetime('now', '-1 second') WHERE owner = ?"
        _rows(glitnir.data, ended, "user_ended")
        assert "App" not in await page.text()
        assert (await page.send(name="Late")).status_code == 303
        await page.browser.sign_in(page.link, "user_ended")
        assert await page.names() == ["App"]
        assert (await page.send("/sign-out")).status_code == 303
        assert "sign in with the account" in await page.text()
        assert await _opens(glitnir, key)


async def test_a_new_key_needs_a_new_sign_in(glitnir: Glitnir) -> None:
    async with _page(glitnir, "user_shared_computer") as page:
        await page.make("Old")
        older = "UPDATE sessions SET ends_at = datetime(ends_at, '-11 minutes') WHERE owner = ?"
        _rows(glitnir.data, older, "user_shared_computer")
        text = await page.text()
        assert "To make a key, sign in again" in text
        assert '<input id="name"' not in text
        answer = await page.send(name="New")
        assert answer.status_code == 400
        assert "To make a key, sign in again" in answer.text
        # What limits the harm of a key stays open.
        assert await page.names() == ["Old"]
        await page.revoke("Old")
        assert await page.names() == []
        answer = await page.browser.sign_in(page.link, "user_shared_computer")
        assert parse_qs(urlsplit(str(answer.history[0].headers["location"])).query)["prompt"]
        await page.make("New")


async def test_a_deleted_account_gets_no_key(glitnir: Glitnir) -> None:
    async with _page(glitnir, "user_leaves") as page:
        with closing(sqlite3.connect(glitnir.data / "campaigns.db", autocommit=True)) as db:
            db.execute("BEGIN IMMEDIATE")
            pressed = asyncio.create_task(page.send(name="Late"))
            # The page has seen the sign-in by then, and waits to write the key.
            await asyncio.sleep(1)
            assert not pressed.done()
            db.execute("DELETE FROM sessions WHERE owner = 'user_leaves'")
            db.execute("COMMIT")
        answer = await pressed
        assert answer.status_code == 400
        assert "sign in with the account" in answer.text
    assert not _rows(glitnir.data, "SELECT * FROM keys WHERE owner = 'user_leaves'")


async def test_another_account_can_sign_in(glitnir: Glitnir) -> None:
    async with _page(glitnir, "user_first") as page:
        await page.make("First")
        again = f'href="{urlsplit(sign_in_address(page.link)).path}?to=keys"'
        assert again in await page.text()
        # The sign-in service knows the browser, and has to be told to ask.
        answer = await page.browser.sign_in(page.link, "user_second")
        assert parse_qs(urlsplit(str(answer.history[0].headers["location"])).query)["prompt"]
        assert await page.names() == []
        answer = await page.http.get(f"{page.link.removesuffix('keys')}signed-in?state=x&code=x")
        assert answer.status_code == 400
        service = glitnir.service
        service.declines = True
        try:
            answer = await page.browser.sign_in(page.link, "user_first")
        finally:
            service.declines = False
        assert "The sign-in was canceled" in answer.text
        assert "Back to your keys" in answer.text


async def test_many_can_sign_in_for_the_one_page(glitnir: Glitnir) -> None:
    # The page of a map takes 30 a minute.
    for number in range(35):
        async with _page(glitnir, f"user_queue_{number}"):
            pass


async def test_the_same_sign_in_opens_the_keys_and_a_map(glitnir: Glitnir) -> None:
    async with _page(glitnir, "user_both") as page:
        key = await page.make("App")
        async with _app(glitnir, key) as app:
            await app.begin(BROM)
            started = await app.play("start_fight", monsters=["zombie"], map="open-field")
        assert SHARE in (await page.http.get(link_in(started))).text


# ── limits and load ──────────────────────────────────────────────────────────


async def test_calls_by_key_and_by_sign_in_are_counted_together(tmp_path: Path) -> None:
    port = _free_port()
    with (
        _sign_in_service(f"http://127.0.0.1:{port}/mcp") as service,
        Glitnir(port, tmp_path, service).running(*_OPTIONS, "--calls-per-minute", "4") as glitnir,
    ):
        async with _page(glitnir, "user_busy") as page:
            keys = [await page.make(name) for name in ("One", "Two")]
        token = ("authorization", f"Bearer {service.token('user_busy')}")
        for header in ((KEY_HEADER, keys[0]), (KEY_HEADER, keys[1]), token, token):
            assert "no campaigns" in (await _call(glitnir, "list_campaigns", [header])).text
        for header in ((KEY_HEADER, keys[0]), (KEY_HEADER, keys[1]), token):
            answer = await _call(glitnir, "list_campaigns", [header])
            assert "Too many calls for this account" in answer.text
        async with glitnir.player("user_calm") as calm:
            await calm.call("list_campaigns")


async def test_a_crowd_closes_the_page_for_nobody(tmp_path: Path) -> None:
    port = _free_port()
    with (
        _sign_in_service(f"http://127.0.0.1:{port}/mcp") as service,
        page_server(
            tmp_path / "campaigns.db", service, Viewers(of_a_page=5, together=5), has_keys=True
        ) as site,
    ):
        server = Glitnir(port, tmp_path, service)
        assert server.url.startswith(site)
        async with _page(server) as crowd, _page(server, "user_eager") as eager:
            for _ in range(20):
                assert "sign in with the account" in await crowd.text()
            # An account closes the page for itself alone. It was there once to sign in.
            for _ in range(4):
                await eager.text()
            assert (await eager.http.get(eager.link)).status_code == 429
            async with _page(server, "user_patient") as patient:
                await patient.make("App")


async def test_the_last_use_is_written_once_a_day(glitnir: Glitnir) -> None:
    async with _page(glitnir, "user_daily") as page:
        key = await page.make("App")
        _rows(glitnir.data, "UPDATE keys SET used_on = '2026-02-03' WHERE owner = ?", "user_daily")
        assert "Last used on 3 February 2026" in await page.text()
        # The first calls of a day come together, and none waits for or trips over another.
        assert all(await asyncio.gather(*(_opens(glitnir, key) for _ in range(20))))
        assert "3 February" not in await page.text()
    with closing(sqlite3.connect(glitnir.data / "campaigns.db", autocommit=True)) as db:
        # From then on a call by key writes nothing, so it needs to wait for nobody who does.
        db.execute("BEGIN IMMEDIATE")
        assert await _opens(glitnir, key)
        assert not await _opens(glitnir, _UNKNOWN)
        # Nor does the first one of a day: then the next one writes the day.
        db.execute("ROLLBACK")
        db.execute("UPDATE keys SET used_on = '2026-02-03' WHERE owner = 'user_daily'")
        db.execute("BEGIN IMMEDIATE")
        async with asyncio.timeout(5):
            assert await _opens(glitnir, key)
        db.execute("ROLLBACK")
    used = "SELECT used_on FROM keys WHERE owner = 'user_daily'"
    assert _rows(glitnir.data, used) == [("2026-02-03",)]
    assert await _opens(glitnir, key)
    assert _rows(glitnir.data, used) != [("2026-02-03",)]


async def test_two_servers_on_one_file_know_the_same_keys(glitnir: Glitnir) -> None:
    second = Glitnir(_free_port(), glitnir.data, glitnir.service)
    with second.running(*_OPTIONS):
        second.url = f"http://127.0.0.1:{second.port}/mcp"
        async with _page(glitnir, "user_pair") as page:
            key = await page.make("App")
            assert await _opens(second, key)
            await page.revoke("App")
            assert not await _opens(second, key)


# ── what is kept ─────────────────────────────────────────────────────────────


async def test_a_key_is_in_no_log_file_or_export(tmp_path: Path) -> None:
    port = _free_port()
    log = tmp_path / "log"
    with (
        _sign_in_service(f"http://127.0.0.1:{port}/mcp") as service,
        log.open("w") as written,
        Glitnir(port, tmp_path, service).running(*_OPTIONS, log=written) as glitnir,
    ):
        async with _page(glitnir, "user_secret") as page, _page(glitnir, "user_stays") as stays:
            key = await page.make("Quillphone")
            other = await stays.make("Tablet")
            await page.send(name="Quillphone")
            async with _app(glitnir, key) as app:
                await app.begin(BROM)
                await app.refused("get_campaign", campaign="2222")
            await _call(glitnir, "list_campaigns", [(KEY_HEADER, key), (KEY_HEADER, key)])
            await _call(glitnir, "list_campaigns", [(KEY_HEADER, f"{key}x")])
            await _call(glitnir, "list_campaigns", query=f"?key={quote(key)}")
            await _call(glitnir, "list_campaigns", [("authorization", f"Bearer {key}")])
            on_disk = _on_disk(tmp_path)
            assert b"Quillphone" in on_disk
            exported = _cli(tmp_path, "--export-account", "user_secret").stdout
            kept = json.loads(exported)["keys"]
            assert [one.keys() for one in kept] == [{"sha256", "name", "made_on", "used_on"}]
            assert kept[0]["name"] == "Quillphone"
            assert "Tablet" not in exported
            secret = key.removeprefix("glt_")
            assert secret.encode() not in on_disk
            assert secret not in exported

            # A revoked one leaves nothing, also while somebody else has the file open.
            hashed = kept[0]["sha256"]
            assert hashed.encode() in on_disk
            with closing(sqlite3.connect(tmp_path / "campaigns.db", autocommit=True)) as reader:
                assert reader.execute("SELECT count(*) FROM keys").fetchone() == (2,)
                await page.revoke("Quillphone")
                on_disk = _on_disk(tmp_path)
            assert b"Quillphone" not in on_disk
            assert hashed.encode() not in on_disk
            key = await page.make("Quillphone")
            secret = key.removeprefix("glt_")

            assert _cli(tmp_path, "--delete-account", "user_secret").returncode == 0
            assert not await _opens(glitnir, key)
            assert await _opens(glitnir, other)
            assert "sign in with the account" in await page.text()
        assert _rows(tmp_path, "SELECT owner FROM keys") == [("user_stays",)]
        on_disk = _on_disk(tmp_path)
        assert b"Quillphone" not in on_disk
    lines = log.read_text()
    assert "outcome=refused" in lines
    assert [word for word in (secret, "glt_", "Quillphone", "user_secret") if word in lines] == []


async def test_a_file_from_before_keys_still_opens(tmp_path: Path) -> None:
    """And the version before opens one from after: the keys are a table of their own."""
    port = _free_port()
    with _sign_in_service(f"http://127.0.0.1:{port}/mcp") as service:
        server = Glitnir(port, tmp_path, service)
        with server.running():
            async with server.player("user_old") as player:
                await player.begin(BROM)
        _rows(tmp_path, "DROP TABLE keys")
        _rows(tmp_path, "PRAGMA user_version = 4")
        # Several servers start on it at once.
        await asyncio.gather(
            *(asyncio.to_thread(Store, tmp_path / "campaigns.db") for _ in range(8))
        )
        assert _rows(tmp_path, "PRAGMA user_version") == [(5,)]
        with server.running(*_OPTIONS):
            async with _page(server, "user_old") as page:
                key = await page.make("App")
            async with _app(server, key) as app:
                assert len(campaigns_in(await app.call("list_campaigns"))) == 1


# ── only where it is switched on ─────────────────────────────────────────────


async def test_without_the_option_there_are_no_keys(tmp_path: Path) -> None:
    port = _free_port()
    with _sign_in_service(f"http://127.0.0.1:{port}/mcp") as service:
        server = Glitnir(port, tmp_path, service)
        with server.running(*_OPTIONS):
            async with _page(server, "user_a") as page:
                key = await page.make("App")
                assert await _opens(server, key)
        with server.running("--pages-client-id", CLIENT_ID):
            plain = await _call(server, "list_campaigns")
            assert plain.status_code == 401
            for sent in (key, _UNKNOWN):
                answer = await _call(server, "list_campaigns", [(KEY_HEADER, sent)])
                assert answer.status_code == 401
                assert answer.content == plain.content
                assert answer.headers["www-authenticate"] == plain.headers["www-authenticate"]
                asked = await _call(server, "list_campaigns", [(KEY_HEADER, sent)], meta=_CHATGPT)
                assert "mcp/www_authenticate" in asked.text
            async with httpx2.AsyncClient() as http:
                assert (await http.get(page.link)).status_code == 404
                assert (await http.get(sign_in_address(page.link))).status_code == 404
                assert (await http.post(page.link, data={"name": "x"})).status_code == 405


def test_keys_half_set_never_start(tmp_path: Path) -> None:
    accounts = ("--sign-in-issuer", "https://id.example.com", "--public-url", "https://r.example.com/mcp")  # fmt: skip
    stopped = _cli(tmp_path, "--http", *accounts, "--player-keys")
    assert stopped.returncode == 2
    assert "--player-keys needs --pages-client-id" in stopped.stderr
