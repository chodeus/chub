"""Pins the poster modules' Discord messages: what a reader sees, Discord's limits, one message per run."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from backend.extensions.poster_self_heal.manifest import notification_formatters
from backend.util.constants import NOTIFICATION_ITEM_CAP
from backend.util.notification import NotificationManager
from backend.util.notification_embeds import BLANK, GREEN, RED, took
from backend.util.notification_formatting import message_parts
from tests.conftest import discord_text

DISCORD = {"webhook": "https://discord.com/api/webhooks/1/tok", "color": "#112233"}
NOTIFIARR = {
    "webhook": "https://notifiarr.com/api/v1/notification/passthrough/KEY",
    "channel_id": 42,
}


def _row(title, year=None, season=None, **got):
    return {"title": title, "year": year, "season_number": season, **got}


def _artists(count, source="TheAudioDB"):
    return [_row(f"Artist {i}", source=source, in_plex=True) for i in range(count)]


def _posted(module, output, method="discord", config=DISCORD, **module_config):
    """The bodies a real send posts for one destination."""
    full_config = SimpleNamespace(
        notifications={
            "destinations": [
                {"id": "d", "method": method, "enabled": True, "modules": [module],
                 "events": {"success": True, "nothing_to_report": True}, "config": config}
            ]
        },
        **{module: SimpleNamespace(**module_config)},
    )
    manager = NotificationManager(full_config, MagicMock(), module_name=module)
    with patch.object(NotificationManager, "safe_post") as post:
        post.return_value = SimpleNamespace(status_code=204, text="")
        result = manager.send_notification(output)
    assert result["success"] is True
    return [call.args[1] for call in post.call_args_list]


def _color(module, output):
    [body] = _posted(module, output)
    return body["embeds"][0]["color"]


# --- Poster Renamerr ---


def test_a_run_reads_as_one_line_a_title():
    output = {
        "show": [
            _row("Dune: Prophecy", 2024, 0),
            _row("A Knight of the Seven Kingdoms", 2026, 0),
            _row("A Knight of the Seven Kingdoms", 2026, 2),
        ],
        "artist": [_row("Illy", source="TheAudioDB", in_plex=True)],
    }
    [body] = _posted("poster_renamerr", output)
    [embed] = body["embeds"]
    assert (embed["title"], embed["description"]) == ("Poster Renamerr", None)
    assert [(f["name"], f["value"]) for f in embed["fields"]] == [
        ("Shows: 2 got new posters",
         "• Dune: Prophecy (2024): Specials\n• A Knight of the Seven Kingdoms (2026): Specials, Season 2"),
        ("Artists: 1 got a new picture in Plex", "1 from TheAudioDB\n• Illy"),
    ]


@pytest.mark.parametrize(
    "seasons, told",
    [
        ([None], ""),
        ([None, 1], ": main poster, Season 1"),
        ([3, 1, 2, 5, 2], ": Seasons 1-3, 5"),
        ([0, 1, 2], ": Specials, Seasons 1-2"),
    ],
)
def test_a_show_names_the_seasons_that_got_a_poster(seasons, told):
    shown = discord_text("poster_renamerr", {"show": [_row("Lost", 2004, s) for s in seasons]})
    assert list(shown.values()) == [f"• Lost (2004){told}"]


def test_albums_of_one_name_are_told_apart_by_their_artist():
    rows = [_row("Greatest Hits", 1970, artist="Queen"), _row("Greatest Hits", 1972, artist="ABBA")]
    assert discord_text("poster_renamerr", {"album": rows}) == {
        "Albums: 2 got a new picture": "• Queen - Greatest Hits\n• ABBA - Greatest Hits"
    }


def test_a_film_in_two_instances_is_one_film():
    shown = discord_text("poster_renamerr", {"movie": [_row("Dune", 2021), _row("Dune", 2021)]})
    assert shown == {"Movies: 1 got a new poster": "• Dune (2021)"}


def test_a_picture_sent_to_two_servers_is_one_picture():
    shown = discord_text("poster_renamerr", {"artist": _artists(2) + _artists(2)})
    assert shown == {
        "Artists: 2 got a new picture in Plex": "2 from TheAudioDB\n• Artist 0\n• Artist 1"
    }


def test_a_long_list_shares_rows_and_counts_the_rest():
    shown = discord_text("poster_renamerr", {"artist": _artists(277) + _artists(1, "fanart.tv")[:1]})
    [(heading, text)] = shown.items()
    lead, names, rest = text.split("\n")
    assert heading == "Artists: 277 got a new picture in Plex"
    assert lead == "277 from TheAudioDB, 1 from fanart.tv"
    assert names.split(", ") == [f"Artist {i}" for i in range(NOTIFICATION_ITEM_CAP)]
    assert rest == f"…and {277 - NOTIFICATION_ITEM_CAP} more — see the server log"


def test_a_long_list_with_seasons_keeps_a_line_a_title():
    rows = [{"title": f"Show {n}", "season_number": season} for n in range(30) for season in (1, 3)]
    [(_heading, text)] = discord_text("poster_renamerr", {"show": rows}).items()
    assert text.splitlines() == [f"• Show {n}: Seasons 1, 3" for n in range(30)]


def test_names_too_long_for_one_field_go_on_in_the_next():
    rows = [_row(f"{i:02d} {'x' * 60}") for i in range(40)]
    [body] = _posted("poster_renamerr", {"album": rows})
    fields = [field for embed in body["embeds"] for field in embed["fields"]]
    assert [f["name"] for f in fields[1:]] == [BLANK] * (len(fields) - 1)
    assert all(len(field["value"]) <= 1024 for field in fields)
    text = " ".join(field["value"] for field in fields)
    assert text.split(", ") == [row["title"] for row in rows]


def test_titles_cannot_format_the_message():
    rows = [_row("*NSYNC", source="fanart.tv"), _row("[a](http://b)", source="fanart.tv")]
    [text] = discord_text("poster_renamerr", {"artist": rows}).values()
    assert text == "2 from fanart.tv\n• \\*NSYNC\n• \\[a\\](http://b)"


@pytest.mark.parametrize("first", ["# 1 Record", "> album", "- (Minus)"])
def test_a_name_that_opens_a_row_is_no_heading_quote_or_list(first):
    [text] = discord_text("poster_renamerr", {"album": [_row(first)] + _artists(20)}).values()
    assert text.split("\n")[1].startswith(f"\\{first}, Artist 0")


@pytest.mark.parametrize(
    "output, told, color",
    [
        ({}, "No new posters this run.", 0x112233),
        ({"empty_text": "No posters were uploaded (nothing changed)."},
         "No posters were uploaded (nothing changed).", 0x112233),
        ({"empty_text": "No new posters this run; Border Replacerr updated 3.", "redone": 3},
         "No new posters this run; Border Replacerr updated 3.", GREEN),
        ({"empty_text": "No posters were uploaded.", "failed": 1},
         "No posters were uploaded.\n1 poster could not be placed: see the server log", RED),
        ({"failed_steps": ["Arr sync", "Online music art"]},
         "No new posters this run.\nNot completed: Arr sync, Online music art (see the server log)", RED),
        ({"other_work": ["Orphan cleanup: 1 orphan moved", "Episode cards: 2 cleared"]},
         "No new posters this run.\nOrphan cleanup: 1 orphan moved\nEpisode cards: 2 cleared", GREEN),
        ({"movie": [_row("Dune", 2021)], "failed": 2},
         "2 posters could not be placed: see the server log", RED),
        ({"movie": [_row("Dune", 2021)]}, None, GREEN),
        ({"movie": [_row("Dune", 2021)], "server_errors": ["plex2 failed"]}, None, RED),
    ],
)
def test_the_bar_is_red_for_a_failure_and_green_for_something_new(output, told, color):
    [body] = _posted("poster_renamerr", output)
    [embed] = body["embeds"]
    assert (embed["description"], embed["color"]) == (told, color)


# --- Asset Renamerr ---


def test_artwork_is_listed_when_applied_and_counted_when_not():
    def entry(title, applied=True, source="local"):
        return {"title": title, "year": 2021, "source": source, "applied": applied}

    output = {
        "logo": [entry("Dune"), entry("Tenet", source="fanart"), entry("Nope", applied=False)],
        "squareart": [entry("Dune", applied=False)],
        "banner": [entry("Dune", applied=False), entry("Tenet", applied=False)],
        "background": [],
        "server_errors": [],
    }
    assert discord_text("asset_renamerr", output) == {
        "": "Not applied: 1 logo, 1 square art, 2 banners",
        "Logos: 2 applied": "1 from your files, 1 from fanart.tv\n• Dune (2021)\n• Tenet (2021)",
    }
    color = _color("asset_renamerr", output)
    assert color == GREEN


def test_artwork_names_the_seasons_that_got_it_and_the_album_artists():
    def entry(title, season=None, artist=None):
        return {"title": title, "year": 2020, "season_number": season, "artist": artist, "applied": True}

    output = {
        "background": [entry("Dark", 2), entry("Dark"), entry("Dark", 1), entry("Lost", 0)],
        "logo": [entry("Greatest Hits", artist="Queen"), entry("Greatest Hits", artist="Abba")],
    }
    assert discord_text("asset_renamerr", output) == {
        "Backgrounds: 4 applied": "• Dark (2020): main background, Seasons 1-2\n• Lost (2020): Specials",
        "Logos: 2 applied": "• Queen - Greatest Hits\n• Abba - Greatest Hits",
    }


def test_artwork_that_failed_is_told_apart_from_artwork_plex_has_no_title_for():
    rows = [{"title": title, "applied": False, "failed": title == "Dune"} for title in ("Dune", "Tenet")]
    output = {"logo": rows}
    assert discord_text("asset_renamerr", output) == {
        "": "No new artwork this run.\nNot applied: 2 logos (1 failed, see the server log)"
    }
    color = _color("asset_renamerr", output)
    assert color == RED


def test_a_run_without_new_artwork_says_so():
    output = {"logo": [], "server_errors": []}
    assert discord_text("asset_renamerr", output) == {"": "No new artwork this run."}
    color = _color("asset_renamerr", output)
    assert color == 0x112233


# --- Sync Gdrive ---


def _sync(failed=0, **counters):
    items = [{"owner": "MM2K/Solen_Collection", "counters": counters}, {"owner": "Idle", "counters": {}}]
    return {"total": 54, "succeeded": 54 - failed, "failed": failed, "elapsed": 412.3,
            "items": items, "agg_counters": counters}


def test_a_sync_tells_what_moved_and_where():
    output = _sync(copied=190, deleted=2)
    assert discord_text("sync_gdrive", output) == {
        "": "54 of 54 folders synced in 6m 52s: 190 copied, 2 deleted",
        "Folders with changes: 1": "• MM2K/Solen\\_Collection: 190 copied, 2 deleted",
    }
    color = _color("sync_gdrive", output)
    assert color == GREEN


def test_a_sync_that_moved_nothing_is_one_line():
    assert discord_text("sync_gdrive", _sync()) == {"": "54 of 54 folders synced in 6m 52s: nothing new"}
    color = _color("sync_gdrive", _sync())
    assert color == 0x112233


def test_a_sync_with_a_failed_folder_is_red():
    output = _sync(failed=1, copied=3)
    assert discord_text("sync_gdrive", output)[""] == (
        "53 of 54 folders synced in 6m 52s: 3 copied\n1 folder failed: see the server log"
    )
    color = _color("sync_gdrive", output)
    assert color == RED


@pytest.mark.parametrize("seconds, told", [(5.4, "5s"), (59.6, "1m 0s"), (412.3, "6m 52s"), (3725, "1h 2m")])
def test_a_run_time_reads_in_the_units_that_matter(seconds, told):
    assert took(seconds) == told


# --- Poster Self Heal ---


@pytest.mark.parametrize(
    "output, told, color",
    [
        ({"scanned": 204, "applied": 2, "proposed": 1, "pending": 3, "open": 4},
         "204 posters scanned: 2 applied, 1 proposed for review, 3 to pick by hand\n4 open for review", GREEN),
        ({"scanned": 204, "failed": 1, "open": 0}, "204 posters scanned: 1 could not be applied", RED),
        ({"scanned": 1, "proposed": 1, "open": 1},
         "1 poster scanned: 1 proposed for review\n1 open for review", 0x112233),
    ],
)
def test_a_healer_run_is_a_sentence(monkeypatch, output, told, color):
    monkeypatch.setattr(
        "backend.extensions.extension_notification_formatters", notification_formatters
    )
    [body] = _posted("poster_self_heal", output)
    [embed] = body["embeds"]
    assert (embed["title"], embed["description"], embed["color"]) == ("Poster Self Heal", told, color)


# --- one message for several embeds ---


def _runs(count, chars=0):
    run = {"server_name": "x" * chars or "Radarr", "instance_type": "radarr", "data": [],
           "budget": 5, "searches_attempted": 5, "items_searched": 5}
    return {f"radarr{i}": run for i in range(count)}


def test_upgradinatorrs_instances_share_a_message():
    [body] = _posted("upgradinatorr", _runs(4))
    assert [embed["title"] for embed in body["embeds"]] == ["Upgradinatorr: Radarr"] * 4


def test_a_message_never_passes_discords_limits():
    bodies = _posted("upgradinatorr", _runs(12))
    assert [len(body["embeds"]) for body in bodies] == [10, 2]
    parts = [{"fields": [{"name": "n", "value": "v" * 1000}] * 2}] * 5
    payloads = NotificationManager.build_discord_payload("Mod", parts, "now")
    assert [len(payload["embeds"]) for payload in payloads] == [2, 2, 1]


def test_a_dry_run_is_marked_once_a_message():
    [body] = _posted("upgradinatorr", _runs(3), dry_run=True)
    assert (body["content"], len(body["embeds"])) == ("__**Dry Run**__", 3)


# --- Notifiarr shows the same text ---


@pytest.mark.parametrize("dry_run, title", [(False, "Poster Renamerr"), (True, "Poster Renamerr (dry run)")])
def test_notifiarr_carries_the_same_message(dry_run, title):
    output = {"movie": [_row("Dune", 2021)], "failed": 1}
    [body] = _posted("poster_renamerr", output, "notifiarr", NOTIFIARR, dry_run=dry_run)
    text = body["discord"]["text"]
    assert (text["title"], text["description"]) == (title, "1 poster could not be placed: see the server log")
    assert [(f["title"], f["text"]) for f in text["fields"]] == [
        ("Movies: 1 got a new poster", "• Dune (2021)")
    ]
    assert body["discord"]["color"] == f"{RED:06X}"


def test_notifiarr_marks_a_dry_run_under_an_instances_own_title():
    [body] = _posted("upgradinatorr", _runs(1), "notifiarr", NOTIFIARR, dry_run=True)
    assert body["discord"]["text"]["title"] == "Upgradinatorr: Radarr (dry run)"
    assert body["notification"]["name"] == "Upgradinatorr (dry run)"


def test_no_poster_module_posts_a_code_block():
    for module, output in (
        ("poster_renamerr", {"movie": [_row("Dune", 2021)]}),
        ("asset_renamerr", {"logo": [{"title": "Dune", "year": 2021, "applied": True}]}),
        ("sync_gdrive", _sync(copied=1)),
    ):
        parts = message_parts(module, output)
        assert "```" not in str(parts)
