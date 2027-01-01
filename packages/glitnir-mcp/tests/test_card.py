"""The card in the chat, which shows the fight's map and the heroes' sheets."""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx2
import pytest
from mcp import Client

from glitnir_mcp import card, pictures
from tests.conftest import BROM, MIRA, Player
from tests.page_server import Watched, page_server, watching
from tests.test_a_lost_reply import _stopped_in, running
from tests.test_accounts import _free_port, _sign_in_service
from tests.test_pictures import folder, png, size

Dice = Callable[[int], None]


async def shown(player: Player) -> tuple[str, int]:
    """What the card puts in the chat, and the version of the campaign that it is."""
    result = await player.client.call_tool("show_table", {"campaign": player.code})
    assert not result.is_error, result.content
    assert result.structured_content
    return result.structured_content["html"], result.structured_content["version"]


async def version_after(player: Player, tool: str, **arguments: Any) -> int | None:
    result = await player.client.call_tool(tool, {"campaign": player.code, **arguments})
    return (result.meta or {}).get(card.VERSION)


def panel(html: str, name: str) -> str:
    found = re.search(rf'id="(tab-\d)"[^>]*>{name}</button>', html)
    assert found, html
    return html.split(f'aria-labelledby="{found[1]}"')[1].split("</section>")[0]


def rows(sheet: str) -> dict[str, str]:
    return {
        name: re.sub(r"<[^>]+>", "", value) or value
        for name, value in re.findall(r"<dt>(.*?)</dt><dd>(.*?)</dd>", sheet)
    }


async def test_the_tools_of_a_fight_bring_the_card(player: Player) -> None:
    listed = (await player.client.list_tools()).tools
    ui = {tool.name: tool.meta["ui"] for tool in listed if tool.meta and "ui" in tool.meta}
    with_a_card = {"get_campaign", "start_fight", "fight_action"}
    assert ui == {
        **{name: {"resourceUri": card.URI} for name in with_a_card},
        "show_table": {"visibility": ["app"]},
    }
    [document] = (await player.client.read_resource(card.URI)).contents
    assert document.mime_type == "text/html;profile=mcp-app"
    # The app lets it load nothing else.
    assert not re.search(r'(?:src|href)="|@import|url\(', document.text)


async def test_it_shows_the_fight_and_each_sheet(player: Player, dice: Dice) -> None:
    dice(3)
    await player.begin(BROM, MIRA)
    await player.play("change_hp", character="Mira", kind="damage", amount="10")
    before, version = await shown(player)
    assert "The Sunken Keep" in before
    assert ">Fight</button>" not in before
    await player.play("start_fight", monsters=["zombie"], map="open-field", distance_ft=30)
    html, now = await shown(player)
    assert now == version + 1
    assert re.search(r'<p id="turn"><b>Round 1\.</b> \w+&#x27;s turn\.</p>', html)
    fight = panel(html, "Fight")
    assert '<svg class="map"' in fight
    assert "Zombie 1" in fight
    brom, mira = panel(html, "Brom"), panel(html, "Mira")
    assert rows(brom)["Armor Class"] == "19"
    assert rows(brom)["Skills"] == "Athletics +6, Intimidation +3"
    assert "Potion of Healing x2" in rows(brom)["Carries"]
    assert 'aria-label="1 of 1 left"' in brom.split("Action Surge")[1]
    assert rows(mira)["Hit Points"] == "22 / 32"
    assert "spell save DC 14" in rows(mira)["Spellcasting"]
    assert "<small>INT</small><b>+3</b><span>17</span><small>save +6</small>" in mira


async def test_a_reply_says_which_state_of_the_campaign_is_its_own(player: Player) -> None:
    """In an old chat the card opens only below the newest reply."""
    await player.begin(BROM)
    assert await version_after(player, "start_fight", monsters=["ogre"]) is None  # asks for a map
    begun = await version_after(player, "start_fight", monsters=["ogre"], map="open-field")
    assert begun is not None
    assert (await shown(player))[1] == begun
    assert await version_after(player, "get_campaign") == begun
    ended = await version_after(player, "fight_action", action="end_turn")
    assert (await shown(player))[1] == ended != begun


async def test_it_tells_no_more_than_the_players_know(player: Player) -> None:
    await player.begin({**BROM, "name": "Brom <b>the Loud</b>"})
    await player.play(
        "save_npc", name="Odo", stat_block="bandit", secrets="He sold the bell to the drowned."
    )
    await player.play("start_fight", monsters=["invisible stalker"], map="open-field")
    html, _ = await shown(player)
    assert "Stalker" not in html
    assert "the drowned" not in html
    assert "the Loud" in html
    assert "<b>the Loud" not in html


async def test_a_campaign_without_heroes(player: Player) -> None:
    await player.begin()
    assert "No heroes yet." in (await shown(player))[0]


async def test_it_leaves_the_news_of_a_lost_reply_to_the_assistant(tmp_path: Path) -> None:
    with running(tmp_path) as url:
        async with Client(url) as app:
            player = Player(app)
            await player.begin(BROM)
    await _stopped_in(tmp_path, player.code, "change_inventory", {"character": "Brom", "gold": 50})
    with running(tmp_path) as url:
        async with Client(url) as app:
            again = Player(app)
            again.code = player.code
            assert "50 GP" in (await shown(again))[0]
            await asyncio.sleep(1.2)
            assert "That call counts" in await again.denied("get_campaign")


# ── with pictures of the maps ────────────────────────────────────────────────


@pytest.fixture
async def watched(tmp_path: Path, database: Path) -> AsyncIterator[Watched]:
    art = folder(tmp_path / "maps", {"camp.png": png(*size("camp"))})
    with (
        _sign_in_service(f"http://127.0.0.1:{_free_port()}/mcp") as service,
        page_server(database, service, grounds=pictures.load(art)) as site,
    ):
        async with watching(site, database, service) as watched:
            yield watched


async def test_the_card_may_load_the_picture_of_the_map(watched: Watched) -> None:
    text = await watched.start(BROM, monsters=["zombie"], map="camp")
    assert text
    html, _ = await shown(watched.player)
    found = re.search(r'href="(http://[^"]+/f/map/camp\.\w+\.png)"', html)
    assert found, html
    [document] = (await watched.player.client.read_resource(card.URI)).contents
    [site] = document.meta["ui"]["csp"]["resourceDomains"]
    assert found[1].startswith(f"{site}/")
    async with httpx2.AsyncClient() as anybody:
        assert (await anybody.get(found[1])).status_code == 200
    # Nobody else sees the campaign.
    watched.player.use("user_somebody_else")
    assert "No campaign" in await watched.player.denied("show_table")
