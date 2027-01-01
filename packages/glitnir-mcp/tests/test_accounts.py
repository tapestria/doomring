"""A public server with accounts, over real HTTP: who gets in, and to whose campaigns."""

from __future__ import annotations

import asyncio
import json
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, closing, contextmanager
from pathlib import Path
from typing import IO, Any
from urllib.parse import parse_qsl, urlsplit

import httpx2
import jwt
import pytest
import uvicorn
from mcp import Client
from mcp.client.auth import OAuthClientProvider
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.auth import AuthorizationCodeResult, OAuthClientMetadata

from glitnir_mcp.campaign import Campaign
from glitnir_mcp.errors import GameError
from glitnir_mcp.server import create_server
from glitnir_mcp.store import Store
from tests.conftest import BROM, MIRA, Player, campaigns_in, code_in
from tests.sign_in_service import SignInService, new_key

_RUN = "from glitnir_mcp.cli import main; main()"
# PyJWT looks for an unknown key again at most once in 30 seconds. A test can't wait for that.
_RUN_ALWAYS_LOOKING = (
    "import functools, jwt; "
    "jwt.PyJWKClient = functools.partial(jwt.PyJWKClient, cooldown_duration=0); " + _RUN
)
_OPEN = {"search_srd", "get_srd_entry", "roll_dice"}
# A call to each tool that needs an account, complete but for the campaign's code. A new
# tool goes here, or in _OPEN when it touches no campaign.
_LOCKED: dict[str, dict[str, Any]] = {
    "show_table": {},
    "start_campaign": {"name": "Mine"},
    "get_campaign": {},
    "plan_story": {"premise": "Fog."},
    "get_story": {},
    "add_character": MIRA,
    "level_up": {"character": "Brom"},
    "make_check": {"character": "Brom", "kind": "skill", "name": "stealth"},
    "change_hp": {"character": "Brom", "kind": "damage", "amount": "5"},
    "cast_or_use": {"character": "Brom", "item": "potion of healing"},
    "change_inventory": {"character": "Brom", "gold": 5},
    "find_items": {},
    "create_item": {"name": "Bell", "description": "It rings.", "kind": "gear", "rarity": "common"},
    "save_npc": {"name": "Vero", "stat_block": "guard"},
    "find_monsters": {},
    "create_monster": {"name": "Frost Wolf", "description": "White.", "based_on": "wolf"},
    "remove_creation": {"kind": "monster", "name": "Frost Wolf"},
    "take_rest": {"kind": "long"},
    "start_fight": {"monsters": ["ogre"], "map": "open-field"},
    "fight_action": {"action": "end_turn"},
    "end_fight": {},
    "make_ruling": {"target": "Brom", "kind": "healing", "reason": "Rain."},
    "list_campaigns": {},
    "delete_campaign": {"name": "The Sunken Keep"},
}
# What ChatGPT adds to its tool calls.
_CHATGPT = {"openai/session": "v1/conversation", "openai/subject": "v1/player"}
_NOT_YOURS = "No campaign on this account has this code. Call list_campaigns."
_NEWEST = "2026-07-28"
_HEADERS = {
    "content-type": "application/json",
    "accept": "application/json, text/event-stream",
}
_BEFORE_ACCOUNTS = """
CREATE TABLE campaigns (
    key TEXT PRIMARY KEY,
    version INTEGER NOT NULL,
    state TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
)
"""
# What campaigns and characters have gained since.
_WITHOUT_NEW_FIELDS = (
    "json_remove(state, '$.monsters', '$.characters[0].spellbook', '$.characters[0].picks')"
)


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


def _wait_for(port: int) -> None:
    for _ in range(200):
        with socket.socket() as probe:
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.1)
    raise AssertionError("the server never started")


def _cli(data: Path, *options: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", _RUN, "--data-dir", str(data), *options],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        stdin=subprocess.DEVNULL,
    )


class Glitnir:
    """A running server, reached the way an app reaches it."""

    def __init__(self, port: int, data: Path, service: SignInService) -> None:
        self.port = port
        self.url = service.audience
        self.data = data
        self.service = service

    @contextmanager
    def running(
        self, *options: str, run: str = _RUN, log: IO[str] | None = None
    ) -> Iterator[Glitnir]:
        process = subprocess.Popen(
            [
                sys.executable, "-c", run, "--http", "--port", str(self.port),
                "--data-dir", str(self.data), "--sign-in-issuer", self.service.url,
                "--public-url", self.url, *options,
            ],
            stderr=log,
        )  # fmt: skip
        try:
            _wait_for(self.port)
            yield self
        finally:
            process.terminate()
            process.wait(timeout=10)

    @asynccontextmanager
    async def player(self, account: str) -> AsyncIterator[Player]:
        """An app that has signed in to this account."""
        bearer = {"authorization": f"Bearer {self.service.token(account)}"}
        async with (
            httpx2.AsyncClient(headers=bearer, timeout=30) as http,
            Client(streamable_http_client(self.url, http_client=http)) as client,
        ):
            yield Player(client)

    async def post(
        self,
        tool: str,
        token: str | None = None,
        *,
        newest: bool = False,
        meta: dict[str, Any] | None = None,
        authorization: str | None = None,
        **arguments: Any,
    ) -> httpx2.Response:
        """One bare tool call, for what the client library hides."""
        params: dict[str, Any] = {"name": tool, "arguments": arguments}
        if meta is not None:
            params["_meta"] = dict(meta)
        headers = dict(_HEADERS)
        if newest:
            params["_meta"] = params.get("_meta", {}) | {
                "io.modelcontextprotocol/protocolVersion": _NEWEST,
                "io.modelcontextprotocol/clientCapabilities": {},
                "io.modelcontextprotocol/clientInfo": {"name": "t", "version": "1"},
            }
            headers |= {
                "mcp-protocol-version": _NEWEST,
                "mcp-method": "tools/call",
                "mcp-name": tool,
            }
        if token is not None:
            authorization = f"Bearer {token}"
        if authorization is not None:
            headers["authorization"] = authorization
        call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
        return await self.send(json.dumps(call).encode(), headers)

    async def send(
        self, body: bytes | AsyncIterator[bytes], headers: dict[str, str] | None = None
    ) -> httpx2.Response:
        async with httpx2.AsyncClient(timeout=30) as http:
            return await http.post(self.url, content=body, headers=headers or _HEADERS)


@contextmanager
def _sign_in_service(audience: str) -> Iterator[SignInService]:
    port = _free_port()
    service = SignInService(port, audience)
    server = uvicorn.Server(
        uvicorn.Config(service.app, host="127.0.0.1", port=port, log_config=None)
    )
    thread = threading.Thread(target=server.run)
    thread.start()
    try:
        _wait_for(port)
        yield service
    finally:
        server.should_exit = True
        thread.join(timeout=10)


@pytest.fixture(scope="module")
def service() -> Iterator[SignInService]:
    with _sign_in_service(f"http://127.0.0.1:{_free_port()}/mcp") as service:
        yield service


@pytest.fixture(scope="module")
def glitnir(service: SignInService, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Glitnir]:
    """One server for the whole file. Each test plays on accounts of its own."""
    port = urlsplit(service.audience).port
    assert port
    server = Glitnir(port, tmp_path_factory.mktemp("accounts"), service)
    with server.running("--calls-per-minute", "1000"):
        yield server


def _takes_a_code(tool: Any) -> bool:
    return "campaign" in tool.input_schema["properties"]


# ── who gets in ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("newest", [False, True])
async def test_only_rules_and_dice_are_open(glitnir: Glitnir, newest: bool) -> None:
    async with Client(glitnir.url) as client:
        tools = {tool.name for tool in (await client.list_tools()).tools}
    assert len(tools) == 27
    answers = {tool: await glitnir.post(tool, newest=newest) for tool in tools | {"no_such_tool"}}
    assert {tool for tool, answer in answers.items() if answer.status_code != 401} == _OPEN
    host = glitnir.url.removesuffix("/mcp")
    assert answers["start_campaign"].headers["www-authenticate"] == (
        f'Bearer resource_metadata="{host}/.well-known/oauth-protected-resource/mcp", '
        'scope="openid"'
    )
    rolled = await glitnir.post("roll_dice", newest=newest, dice="d20")
    assert rolled.json()["result"].get("isError") is not True


async def test_the_sign_in_details_name_the_service_and_one_permission(glitnir: Glitnir) -> None:
    address = glitnir.url.replace("/mcp", "/.well-known/oauth-protected-resource/mcp")
    async with httpx2.AsyncClient() as http:
        details = (await http.get(address)).json()
    assert details["resource"] == glitnir.url
    assert details["authorization_servers"] == [glitnir.service.url]
    assert details["scopes_supported"] == ["openid"]


_BAD_TOKENS: dict[str, Callable[[SignInService], str]] = {
    "expired": lambda s: s.token("user_bad", exp=int(time.time()) - 60),
    "never expires": lambda s: s.token("user_bad", exp=None),
    "for another server": lambda s: s.token("user_bad", aud="https://other.example.com/mcp"),
    "for no server": lambda s: s.token("user_bad", aud=None),
    "from another service": lambda s: s.token("user_bad", iss="https://other.example.com"),
    "forged": lambda s: s.token("user_bad", key=new_key()),
    "unsigned": lambda s: jwt.encode({"sub": "user_bad"}, None, algorithm="none"),
    "an ID token": lambda s: s.token("user_bad", kind="JWT"),
    "of no stated type": lambda s: s.token("user_bad", kind=None),
    "without an account": lambda s: s.token("user_bad", sub=None),
    "of an empty account": lambda s: s.token(""),
    "junk": lambda s: "junk",
}


@pytest.mark.parametrize("bad", _BAD_TOKENS)
async def test_a_bad_token_is_refused_on_every_tool(glitnir: Glitnir, bad: str) -> None:
    token = _BAD_TOKENS[bad](glitnir.service)
    for tool, arguments in (("start_campaign", {"name": "X"}), ("roll_dice", {"dice": "d20"})):
        answer = await glitnir.post(tool, token, **arguments)
        assert answer.status_code == 401
        assert 'error="invalid_token"' in answer.headers["www-authenticate"]
        assert 'scope="openid"' in answer.headers["www-authenticate"]


async def test_a_good_token_opens_every_tool(glitnir: Glitnir) -> None:
    for kind in ("at+jwt", "application/at+jwt", "AT+JWT"):
        token = glitnir.service.token("user_good", kind=kind)
        for newest in (False, True):
            answer = await glitnir.post("list_campaigns", token, newest=newest)
            assert "This account has no campaigns" in answer.text


# ── ChatGPT ──────────────────────────────────────────────────────────────────


def _rows(data: Path) -> int:
    with closing(sqlite3.connect(data / "campaigns.db")) as db:
        count: int = db.execute("SELECT COUNT(*) FROM campaigns").fetchone()[0]
    return count


async def test_each_tool_says_whether_it_needs_sign_in(glitnir: Glitnir, database: Path) -> None:
    async with Client(glitnir.url) as client:
        tools = (await client.list_tools()).tools
    for tool in tools:
        expected = (
            {"type": "noauth"} if tool.name in _OPEN else {"type": "oauth2", "scopes": ["openid"]}
        )
        assert (tool.meta or {})["securitySchemes"] == [expected], tool.name
    # Without accounts there is no sign-in to speak of.
    async with Client(create_server(Store(database))) as client:
        assert not any(
            "securitySchemes" in (tool.meta or {}) for tool in (await client.list_tools()).tools
        )


async def test_every_reading_tool_says_it_destroys_nothing(glitnir: Glitnir) -> None:
    async with Client(glitnir.url) as client:
        tools = (await client.list_tools()).tools
    reading = [tool for tool in tools if tool.annotations and tool.annotations.read_only_hint]
    assert len(reading) == 10
    assert all(tool.annotations.destructive_hint is False for tool in reading if tool.annotations)


@pytest.mark.parametrize("newest", [False, True])
@pytest.mark.parametrize("key", _CHATGPT)
async def test_chatgpt_without_a_token_gets_a_result_that_asks_to_sign_in(
    glitnir: Glitnir, newest: bool, key: str
) -> None:
    host = glitnir.url.removesuffix("/mcp")
    meta = {key: _CHATGPT[key]}
    before = _rows(glitnir.data)
    for tool, arguments in (_LOCKED | {"no_such_tool": {}}).items():
        answer = await glitnir.post(tool, newest=newest, meta=meta, **arguments)
        assert answer.status_code == 200, tool
        assert "www-authenticate" not in answer.headers
        message = answer.json()
        assert message.keys() == {"jsonrpc", "id", "result"}
        assert message["id"] == 1
        result = message["result"]
        assert result["isError"] is True
        assert result["content"] == [
            {
                "type": "text",
                "text": "Sign in to your Tapestria account to use this. Nothing was done.",
            }
        ]
        assert result["_meta"] == {
            "mcp/www_authenticate": [
                f'Bearer resource_metadata="{host}/.well-known/oauth-protected-resource/mcp", '
                'scope="openid", error="invalid_token", '
                'error_description="Sign in to your Tapestria account to use this."'
            ]
        }
    assert _rows(glitnir.data) == before
    rolled = await glitnir.post("roll_dice", newest=newest, meta=meta, dice="d20")
    assert rolled.json()["result"]["isError"] is False


@pytest.mark.parametrize("mode", ["legacy", _NEWEST])
async def test_a_client_reads_the_request_to_sign_in(glitnir: Glitnir, mode: str) -> None:
    async with Client(glitnir.url, mode=mode) as client:
        result = await client.call_tool("list_campaigns", {}, meta=dict(_CHATGPT))
        assert result.is_error
        assert result.meta
        assert "mcp/www_authenticate" in result.meta


@pytest.mark.parametrize("bad", _BAD_TOKENS)
async def test_a_bad_token_from_chatgpt_is_refused_as_from_anybody(
    glitnir: Glitnir, bad: str
) -> None:
    token = _BAD_TOKENS[bad](glitnir.service)
    for tool, arguments in (("start_campaign", {"name": "X"}), ("roll_dice", {"dice": "d20"})):
        theirs = await glitnir.post(tool, token, meta=_CHATGPT, **arguments)
        anybodys = await glitnir.post(tool, token, **arguments)
        assert theirs.status_code == anybodys.status_code == 401
        assert theirs.headers["www-authenticate"] == anybodys.headers["www-authenticate"]
        assert theirs.content == anybodys.content


@pytest.mark.parametrize("authorization", ["Bearer", "Basic dXNlcjpwYXNz", ""])
async def test_chatgpt_with_any_authorization_header_gets_the_401(
    glitnir: Glitnir, authorization: str
) -> None:
    answer = await glitnir.post("list_campaigns", meta=_CHATGPT, authorization=authorization)
    assert answer.status_code == 401


async def test_other_apps_keep_the_401(glitnir: Glitnir) -> None:
    plain = await glitnir.post("list_campaigns")
    # What says nothing sure about who calls: a hint, a key of another name, a progress token.
    for meta in ({}, {"openai/locale": "en"}, {"openai/sessions": "v1"}, {"progressToken": 1}):
        answer = await glitnir.post("list_campaigns", meta=meta)
        assert answer.status_code == 401
        assert answer.content == plain.content
        assert answer.headers["www-authenticate"] == plain.headers["www-authenticate"]


@pytest.mark.parametrize(
    "change",
    [
        {"id": None},  # nothing to answer to
        {"id": True},
        {"id": [1]},
        {"method": "tools/list", "params": None},
        {"params": ["openai/session"]},
        {"params": {"name": "list_campaigns", "_meta": "openai/session"}},
    ],
)
async def test_an_odd_call_is_never_answered_with_a_result(
    glitnir: Glitnir, change: dict[str, Any]
) -> None:
    call = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "list_campaigns", "_meta": _CHATGPT},
    } | change
    answer = await glitnir.send(json.dumps(call).encode())
    assert "mcp/www_authenticate" not in answer.text
    assert "This account has" not in answer.text
    assert answer.status_code < 500


async def test_the_request_to_sign_in_returns_any_id(glitnir: Glitnir) -> None:
    for call_id in ("call-7", 0, "half a character \ud800"):
        body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": call_id,
                "method": "tools/call",
                "params": {"name": "list_campaigns", "_meta": _CHATGPT},
            }
        )
        answer = await glitnir.send(body.encode())
        assert answer.status_code == 200
        assert answer.json()["id"] == json.loads(body)["id"]


async def test_chatgpt_signed_in_is_served_as_anybody(glitnir: Glitnir) -> None:
    token = glitnir.service.token("user_chatgpt")
    answer = await glitnir.post("list_campaigns", token, meta=_CHATGPT)
    assert "This account has no campaigns" in answer.text
    assert "www_authenticate" not in answer.text


_START = json.dumps(
    {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "start_campaign", "arguments": {"name": "Odd"}},
    }
)


@pytest.mark.parametrize(
    "body",
    [
        f"[{_START}]",
        _START.replace('"name": "start_campaign"', '"name": "roll_dice", "name": "start_campaign"'),
        _START.replace('"name": "start_campaign"', '"name": "start_campaign", "name": "roll_dice"'),
        _START.replace('"method": "tools/call"', '"method": "tools/call", "method": "tools/list"'),
        _START.replace("start_campaign", "\\u0073tart_campaign"),
        _START.replace('"method"', '"\\u006dethod"'),
        _START.replace('"start_campaign"', '["start_campaign"]'),
        "\ufeff" + _START,
        _START.replace('"id": 1', '"id": 1, "z": ' + "[" * 100_000 + "]" * 100_000),
        _START.replace('"id": 1', '"id": 1, "z": ' + "9" * 5000),
        "{",
        "",
    ],
)
async def test_no_odd_body_starts_a_campaign_without_an_account(
    glitnir: Glitnir, body: str
) -> None:
    answer = await glitnir.send(body.encode())
    assert "code is" not in answer.text
    assert answer.status_code < 500
    with closing(sqlite3.connect(glitnir.data / "campaigns.db")) as db:
        assert not db.execute("SELECT 1 FROM campaigns WHERE owner IS NULL").fetchall()


async def test_a_call_that_arrives_in_pieces_still_needs_an_account(glitnir: Glitnir) -> None:
    async def pieces() -> AsyncIterator[bytes]:
        yield _START[:40].encode()
        await asyncio.sleep(0.3)
        yield _START[40:].encode()

    assert (await glitnir.send(pieces())).status_code == 401


async def test_a_huge_request_is_refused(glitnir: Glitnir) -> None:
    assert (await glitnir.send(b" " * 300_000)).status_code == 413


async def test_a_call_the_gate_lets_through_still_needs_an_account(database: Path) -> None:
    """The server without the gate in front of it, as if the gate had made a mistake."""
    old = Store(database)
    async with Client(create_server(old)) as client:
        before = Player(client)
        await before.begin(BROM)
    async with Client(create_server(old, accounts=True)) as client:
        nobody = Player(client)
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
        assert tools.keys() == _LOCKED.keys() | _OPEN
        for name, arguments in _LOCKED.items():
            code = {"campaign": before.code} if _takes_a_code(tools[name]) else {}
            assert "needs an account" in await nobody.refused(name, **code, **arguments), name
        assert not any(_takes_a_code(tools[name]) for name in _OPEN)
        assert "=" in await nobody.call("roll_dice", dice="d20")


async def test_an_app_signs_in_when_a_tool_asks_and_repeats_its_call(glitnir: Glitnir) -> None:
    service = glitnir.service
    service.visitor = "user_oauth"
    service.asked.clear()
    came_back: dict[str, str] = {}

    class Memory:
        tokens = None
        app = None

        async def get_tokens(self) -> Any:
            return self.tokens

        async def set_tokens(self, tokens: Any) -> None:
            self.tokens = tokens

        async def get_client_info(self) -> Any:
            return self.app

        async def set_client_info(self, client_info: Any) -> None:
            self.app = client_info

    async def show_sign_in_page(url: str) -> None:
        async with httpx2.AsyncClient() as browser:
            back = (await browser.get(url)).headers["location"]
        came_back.update(parse_qsl(urlsplit(back).query))

    async def wait_for_return() -> AuthorizationCodeResult:
        return AuthorizationCodeResult(**came_back)

    sign_in = OAuthClientProvider(
        glitnir.url,
        OAuthClientMetadata(
            client_name="App",
            redirect_uris=["http://localhost:9/back"],
            token_endpoint_auth_method="none",
        ),
        Memory(),
        show_sign_in_page,
        wait_for_return,
    )
    async with (
        httpx2.AsyncClient(auth=sign_in, timeout=30) as http,
        Client(streamable_http_client(glitnir.url, http_client=http)) as client,
    ):
        app = Player(client)
        await app.call("roll_dice", dice="2d6")
        assert service.asked == []
        await app.begin(BROM)
    assert [asked["scope"] for asked in service.asked] == ["openid"]
    async with glitnir.player("user_oauth") as later:
        assert "'The Sunken Keep'" in await later.call("list_campaigns")


async def test_when_the_sign_in_service_is_down_rules_and_dice_still_work(tmp_path: Path) -> None:
    port = _free_port()
    with _sign_in_service(f"http://127.0.0.1:{port}/mcp") as service:
        token = service.token("user_a")
    with Glitnir(port, tmp_path, service).running() as glitnir:
        assert (await glitnir.post("roll_dice", dice="d20")).status_code == 200
        assert (await glitnir.post("list_campaigns")).status_code == 401
        # Not a 401: the app would throw away a token that is still good.
        down = await glitnir.post("list_campaigns", token)
        assert down.status_code == 503
        assert down.headers["retry-after"] == "30"


async def test_a_silent_sign_in_service_is_not_asked_by_every_call(tmp_path: Path) -> None:
    port = _free_port()
    with (
        _sign_in_service(f"http://127.0.0.1:{port}/mcp") as service,
        Glitnir(port, tmp_path, service).running() as glitnir,
    ):
        token = service.token("user_a")
        service.answering.clear()
        try:
            began = time.monotonic()
            waited = await asyncio.gather(
                *(glitnir.post("list_campaigns", token) for _ in range(10))
            )
            assert [answer.status_code for answer in waited] == [503] * 10
            assert time.monotonic() - began < 9  # one wait of 5 seconds, not ten

            began = time.monotonic()
            assert (await glitnir.post("list_campaigns", token)).status_code == 503
            assert time.monotonic() - began < 2
        finally:
            service.answering.set()
        await asyncio.sleep(5)
        assert (await glitnir.post("list_campaigns", token)).status_code == 200


async def test_a_junk_token_never_holds_up_a_player(tmp_path: Path) -> None:
    port = _free_port()
    with (
        _sign_in_service(f"http://127.0.0.1:{port}/mcp") as service,
        Glitnir(port, tmp_path, service).running(run=_RUN_ALWAYS_LOOKING) as glitnir,
    ):
        token = service.token("user_a")
        assert (await glitnir.post("list_campaigns", token)).status_code == 200
        service.answering.clear()
        try:
            junk = service.token("user_a", key_id="no-such-key")
            # More of them than the server has threads.
            held = [asyncio.create_task(glitnir.post("roll_dice", junk)) for _ in range(40)]
            await asyncio.sleep(1)
            began = time.monotonic()
            assert (await glitnir.post("list_campaigns", token)).status_code == 200
            assert time.monotonic() - began < 2
            assert not any(task.done() for task in held)
            assert {answer.status_code for answer in await asyncio.gather(*held)} == {503}
        finally:
            service.answering.set()


@pytest.mark.parametrize(
    ("options", "reason"),
    [
        (["--http", "--sign-in-issuer", "https://id.example.com"], "go together"),
        (["--http", "--public-url", "https://rules.example.com/mcp"], "go together"),
        (["--http", "--sign-in-issuer", "", "--public-url", ""], "invalid address value"),
        (
            ["--http", "--sign-in-issuer", "https://id.example.com", "--public-url", ""],
            "invalid address value",
        ),
        (
            [
                "--http",
                "--sign-in-issuer",
                "http://id.example.com",
                "--public-url",
                "https://rules.example.com/mcp",
            ],
            "invalid address value",
        ),
        (
            [
                "--sign-in-issuer",
                "https://id.example.com",
                "--public-url",
                "https://rules.example.com/mcp",
            ],
            "need --http",
        ),
    ],
)
def test_sign_in_half_set_never_starts(tmp_path: Path, options: list[str], reason: str) -> None:
    stopped = _cli(tmp_path, *options)
    assert stopped.returncode == 2
    assert reason in stopped.stderr


@pytest.mark.parametrize("host", ["rules.example.com", "rules.example.com:8443"])
async def test_the_public_address_needs_no_public_host(tmp_path: Path, host: str) -> None:
    port = _free_port()
    service = SignInService(_free_port(), f"https://{host}/mcp")

    async def status(name: str, origin: str) -> int:
        """The answer to a call that a proxy passes on under this name."""
        call = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        async with httpx2.AsyncClient(timeout=30) as http:
            answer = await http.post(
                f"http://127.0.0.1:{port}/mcp",
                json=call,
                headers=_HEADERS | {"host": name, "origin": origin},
            )
        return answer.status_code

    with Glitnir(port, tmp_path, service).running("--public-host", "extra.example.com"):
        assert await status(host, f"https://{host}") == 200
        assert await status("extra.example.com", "https://extra.example.com") == 200
        assert await status("other.example.com", f"https://{host}") == 421
        assert await status(host, "https://other.example.com") == 403
        assert await status(host, f"http://{host}") == 403


# ── whose campaigns ──────────────────────────────────────────────────────────


async def _shut_out(player: Player, tool: str, **arguments: Any) -> None:
    """Refused in the very same words whatever the reason, so nobody learns which codes exist."""
    arguments = {"campaign": player.code} | arguments
    text = await player.refused(tool, **arguments)
    assert text == f"Error executing tool {tool}: {_NOT_YOURS}"


async def test_openai_reads_its_code_without_an_account(tmp_path: Path) -> None:
    port = _free_port()
    where = f"http://127.0.0.1:{port}/.well-known/openai-apps-challenge"
    code = "-Ab_9z"  # they can begin with a dash
    with _sign_in_service(f"http://127.0.0.1:{port}/mcp") as service:
        server = Glitnir(port, tmp_path, service)
        with server.running(f"--openai-challenge={code}"):
            answer = httpx2.get(where)
            assert (answer.status_code, answer.content) == (200, code.encode())
            assert answer.headers["content-type"].startswith("text/plain")
            assert (await server.post("list_campaigns")).status_code == 401
        with server.running():
            assert httpx2.get(where).status_code == 404


async def test_a_campaign_opens_only_for_its_account(glitnir: Glitnir) -> None:
    async with glitnir.player("user_owner") as owner, glitnir.player("user_other") as other:
        await owner.begin(BROM)
        other.code = owner.code
        for tool in (await other.client.list_tools()).tools:
            if _takes_a_code(tool):
                await _shut_out(other, tool.name, **_LOCKED[tool.name])
        for no_such_code in ("2222-2222-2222-2222", "2222"):
            await _shut_out(other, "get_campaign", campaign=no_such_code)
        assert "no campaigns" in await other.call("list_campaigns")
        assert await owner.hp("Brom") == 44


async def test_accounts_and_codes_alone_never_mix(glitnir: Glitnir) -> None:
    """The two kinds of server on one file: from before accounts, and with them."""
    store = Store(glitnir.data / "campaigns.db")
    async with Client(create_server(store)) as client, glitnir.player("user_mix") as owner:
        by_code = Player(client)
        await by_code.begin(BROM)
        await owner.begin(MIRA)
        ownerless, owned = by_code.code, owner.code
        await _shut_out(owner, "get_campaign", campaign=ownerless)
        await _shut_out(owner, "delete_campaign", campaign=ownerless, name="The Sunken Keep")
        assert "belongs to an account" in await by_code.refused("get_campaign", campaign=owned)
        assert "Mira" in await owner.play("get_campaign")
        assert "Brom" in await by_code.play("get_campaign")
        store.delete(ownerless)


async def test_many_players_at_once_keep_their_own_campaigns(glitnir: Glitnir) -> None:
    async def play(number: int) -> str:
        token = glitnir.service.token(f"user_crowd_{number}")
        newest = number % 2 == 0
        await glitnir.post("start_campaign", token, newest=newest, name=f"Story {number}")
        answer = await glitnir.post("list_campaigns", token, newest=newest)
        text: str = answer.json()["result"]["content"][0]["text"]
        return text

    lists = await asyncio.gather(*(play(number) for number in range(30)))
    for number, text in enumerate(lists):
        assert text.startswith(f"'Story {number}', code ")
        assert len(campaigns_in(text)) == 1


async def test_the_list_shows_the_last_played_first(glitnir: Glitnir) -> None:
    async with glitnir.player("user_list") as player:
        assert "another account" in await player.call("list_campaigns")
        first = code_in(await player.call("start_campaign", name="First"))
        second = code_in(await player.call("start_campaign", name="Second"))
        one, _ = campaigns_in(await player.call("list_campaigns"))
        assert one.startswith(f"'Second', code {second}: no heroes yet. Last played 20")
        await asyncio.sleep(1.1)  # a campaign's time is kept to the second
        await player.call("add_character", campaign=first, **BROM)
        await player.call("add_character", campaign=first, **MIRA)
        await player.call("start_fight", campaign=first, monsters=["ogre"], map="open-field")
        one, two = campaigns_in(await player.call("list_campaigns"))
        assert one.startswith(f"'First', code {first}: Brom, Mira. A fight is running. Last")
        assert two.startswith("'Second'")
        # A new chat goes on from the list alone.
        assert "A fight is running" in await player.call("get_campaign", campaign=first)


async def test_a_name_is_used_once_on_an_account(glitnir: Glitnir) -> None:
    async with glitnir.player("user_names") as player, glitnir.player("user_same") as other:
        await player.begin()
        text = await player.refused("start_campaign", name="the sunken keep")
        assert "already has a campaign called 'The Sunken Keep'" in text
        assert player.code in text
        await player.call("start_campaign", name="***")
        assert len(campaigns_in(await player.call("list_campaigns"))) == 2
        await other.begin()


def test_a_name_is_used_once_by_calls_at_the_same_moment(database: Path) -> None:
    """Several servers on one file, as each has a store of its own."""
    writers = 8
    together = threading.Barrier(writers)

    def start(names: list[str]) -> int:
        store = Store(database)
        started = 0
        for name in names:
            together.wait(timeout=30)
            try:
                store.create(Campaign(name=name), "user_race")
            except GameError:
                continue
            started += 1
        return started

    names = [f"Story {number}" for number in range(20)]
    with ThreadPoolExecutor(writers) as pool:
        started = sum(pool.map(start, [names] * writers))
    assert started == len(names)
    assert sorted(kept.name for kept in Store(database).listed("user_race")) == sorted(names)


async def test_a_campaign_is_deleted_by_its_exact_name(glitnir: Glitnir) -> None:
    async with glitnir.player("user_delete") as player:
        await player.begin(BROM | {"name": "Zanzibar"})
        for wrong in ("the sunken keep", "Zanzibar", ""):
            text = await player.denied("delete_campaign", name=wrong)
            assert "is called 'The Sunken Keep'" in text
        assert "Zanzibar" in await player.play("get_campaign")
        text = await player.play("delete_campaign", name="The Sunken Keep")
        assert text.startswith("Campaign 'The Sunken Keep' is deleted.")
        await _shut_out(player, "get_campaign")
        await player.begin()
    on_disk = b"".join(file.read_bytes() for file in glitnir.data.glob("campaigns.db*"))
    assert b"Zanzibar" not in on_disk


async def test_an_account_keeps_fifty_campaigns(glitnir: Glitnir) -> None:
    token = glitnir.service.token("user_full")
    started = await asyncio.gather(
        *(glitnir.post("start_campaign", token, name=f"Story {n}") for n in range(53))
    )
    texts = [answer.json()["result"]["content"][0]["text"] for answer in started]
    assert sum("is ready" in text for text in texts) == 50
    assert sum("50 campaigns, the most it can keep" in text for text in texts) == 3
    async with glitnir.player("user_full") as player:
        listed = campaigns_in(await player.call("list_campaigns"))
        assert len(listed) == 50
        name, code = listed[0].split("'")[1], listed[0].split("code ")[1][:19]
        await player.call("delete_campaign", campaign=code, name=name)
        await player.call("start_campaign", name="One more")


async def test_calls_are_counted_for_each_account(tmp_path: Path) -> None:
    port = _free_port()
    with (
        _sign_in_service(f"http://127.0.0.1:{port}/mcp") as service,
        Glitnir(port, tmp_path, service).running(
            "--calls-per-minute", "4", "--campaigns-per-minute", "1"
        ) as glitnir,
    ):
        async with glitnir.player("user_busy") as busy, glitnir.player("user_calm") as calm:
            await busy.call("start_campaign", name="One")
            # One a minute for everyone is the limit of a server without accounts.
            await busy.call("start_campaign", name="Two")
            await busy.call("list_campaigns")
            await busy.refused("get_campaign", campaign="2222")
            assert "Too many calls for this account" in await busy.refused("list_campaigns")
            await busy.call("roll_dice", dice="d20")
            await calm.call("list_campaigns")


async def test_the_words_fit_a_server_with_accounts(glitnir: Glitnir, player: Player) -> None:
    finished: dict[str, Any] = {
        "name": "Hild",
        "species": "goliath",
        "class_levels": {"barbarian": 1},
        "background": "soldier",
        "ability_scores": {"str": 15, "dex": 13, "con": 14, "int": 8, "wis": 12, "cha": 10},
        "score_method": "standard array",
        "gold": 100,
        "choices": [
            *("background:strength+2,constitution+1", "skill:perception", "skill:survival"),
            *("mastery:greataxe", "mastery:handaxe", "stones-endurance"),
        ],
    }
    async with glitnir.player("user_words") as signed_in:
        for app, with_accounts in ((signed_in, True), (player, False)):
            instructions = app.client.instructions or ""
            assert ("list_campaigns" in instructions) == with_accounts
            assert ("only way back" in instructions) != with_accounts
            tools = {t.name: t for t in (await app.client.list_tools()).tools}
            assert ({"list_campaigns", "delete_campaign"} <= tools.keys()) == with_accounts
            assert ("needs to keep it" in tools["start_campaign"].description) != with_accounts
            begun = await app.call("start_campaign", name="Words")
            assert ("anyone who has it can play" in begun) != with_accounts
            code = code_in(begun)
            done = await app.call("add_character", campaign=code, **finished)
            assert "Next question" not in done
            assert (f"\nThe campaign's code is {code}" in done) != with_accounts
        assert tools.keys().isdisjoint({"list_campaigns", "delete_campaign"})


# ── for whoever runs the server ──────────────────────────────────────────────


async def test_the_log_names_no_account_token_or_code(tmp_path: Path) -> None:
    port = _free_port()
    log = tmp_path / "log"
    with (
        _sign_in_service(f"http://127.0.0.1:{port}/mcp") as service,
        log.open("w") as written,
        Glitnir(port, tmp_path, service).running(log=written) as glitnir,
    ):
        good = service.token("user_secret")
        expired = service.token("user_secret", exp=int(time.time()) - 60)
        unknown = service.token("user_secret", key_id="no-such-key")
        code = code_in((await glitnir.post("start_campaign", good, name="Hush")).text)
        await glitnir.post("get_campaign", good, campaign=code)
        await glitnir.post("get_campaign", good, campaign=code, extra=code)
        whisper = _LOCKED["create_item"] | {"name": "Whisperbell", "campaign": code}
        await glitnir.post("create_item", good, **whisper)
        await glitnir.post("remove_creation", good, campaign=code, kind="item", name="Whisperbells")
        await glitnir.post("get_campaign", campaign=code)
        await glitnir.post("get_campaign", service.token("user_nosy"), campaign=code)
        await glitnir.post("start_campaign", good, name="Hush")
        for bad in (expired, unknown):
            assert (await glitnir.post("get_campaign", bad, campaign=code)).status_code == 401
        with closing(sqlite3.connect(tmp_path / "campaigns.db", autocommit=True)) as db:
            db.execute("UPDATE campaigns SET state = json_remove(state, '$.name')")
        await glitnir.post("get_campaign", good, campaign=code)
        await glitnir.post("list_campaigns", good)
    lines = log.read_text()
    for expected in ("outcome=ok", "outcome=refused", "crashed: ", "token refused"):
        assert expected in lines
    secrets = [code, code.replace("-", ""), "user_secret", "user_nosy", "hisperbell"]
    # A token's three parts, so that a piece of one is found too.
    secrets += [part for token in (good, expired, unknown) for part in token.split(".")]
    assert [secret for secret in secrets if secret in lines] == []


async def test_an_account_is_exported_and_deleted_whole(glitnir: Glitnir) -> None:
    async with glitnir.player("user_leaves") as leaves, glitnir.player("user_stays") as stays:
        await stays.begin(MIRA)
        await leaves.begin(BROM | {"name": "Quillon"})
        second = code_in(await leaves.call("start_campaign", name="Second"))
        for player in (leaves, stays):
            await player.play("create_item", **_LOCKED["create_item"] | {"name": "Quillbell"})
        await leaves.play("create_monster", **_LOCKED["create_monster"] | {"name": "Quill Wolf"})

        kept = json.loads(_cli(glitnir.data, "--export-account", "user_leaves").stdout)
        assert kept["account"] == "user_leaves"
        assert {c["code"] for c in kept["campaigns"]} == {leaves.code, second}
        assert "Quillon" in json.dumps(kept)
        assert [item["name"] for item in kept["homebrew"]["items"]] == ["Quillbell"]
        assert [monster["name"] for monster in kept["homebrew"]["monsters"]] == ["Quill Wolf"]
        assert "Mira" not in json.dumps(kept)

        for flag in ("--export", "--delete"):
            refused = _cli(glitnir.data, flag, leaves.code)
            assert refused.returncode == 1
            assert "belongs to an account" in refused.stderr
            assert not refused.stdout

        gone = _cli(glitnir.data, "--delete-account", "user_leaves")
        assert gone.stdout == "Deleted 2 campaigns and 2 homebrew items and monsters.\n"
        assert "no campaigns" in await leaves.call("list_campaigns")
        assert "Mira" in await stays.play("get_campaign")
        assert "It rings" in await stays.play("find_items", query="quillbell")
        await leaves.begin()
        assert "No item fits" in await leaves.play("find_items", source="homebrew")
    again = _cli(glitnir.data, "--delete-account", "user_leaves").stdout
    assert again == "Deleted 1 campaigns and 0 homebrew items and monsters.\n"
    on_disk = b"".join(file.read_bytes() for file in glitnir.data.glob("campaigns.db*"))
    assert b"Quillon" not in on_disk
    assert b"Quill Wolf" not in on_disk


async def test_a_file_from_before_accounts_still_opens(player: Player, database: Path) -> None:
    await player.begin(BROM)
    with closing(sqlite3.connect(database)) as db:
        saved = db.execute(f"SELECT key, version, {_WITHOUT_NEW_FIELDS} FROM campaigns").fetchall()
    old = database.with_name("old.db")
    with closing(sqlite3.connect(old, autocommit=True)) as db:
        db.execute(_BEFORE_ACCOUNTS)
        db.executemany("INSERT INTO campaigns (key, version, state) VALUES (?, ?, ?)", saved)

    # Several servers start on it at once, and again later.
    await asyncio.gather(*(asyncio.to_thread(Store, old) for _ in range(8)))
    async with Client(create_server(Store(old), pages="http://127.0.0.1/f/")) as client:
        later = Player(client)
        later.code = player.code
        assert "Brom" in await later.play("get_campaign")
        assert "level 6 Fighter" in await later.play(
            "level_up", character="Brom", choices=["asi:fighter:6:strength+2"]
        )
        started = await later.play("start_fight", monsters=["wolf"], map="open-field")
        assert "The map, live: http://127.0.0.1/f/" in started
        await later.begin(MIRA)
    with closing(sqlite3.connect(old, autocommit=True)) as db:
        # The version before accounts saves without naming the new columns.
        db.executemany(
            "INSERT INTO campaigns (key, version, state) VALUES ('x', ?, ?)", [saved[0][1:]]
        )
        assert db.execute("SELECT owner, code FROM campaigns").fetchall() == [(None, None)] * 3
