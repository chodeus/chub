"""Regression tests for SyncGDrive._refresh_poster_cache_for_folder.

A gdrive_list folder that lives outside every renamer source_dir must be
re-indexed as search_only=1 (findable in Assets Search, excluded from
matching) WITHOUT raising. Guards the unbound-`priority` bug on the
search-only path: the trailing log line referenced `priority`, which was
only assigned on the owned branch, so syncing an "Extras" drive threw
"cannot access local variable 'priority'" and indexed zero rows.
"""

import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from backend.util.database import ChubDB


def _logger():
    return SimpleNamespace(
        debug=lambda *a, **k: None,
        info=lambda *a, **k: None,
        warning=lambda *a, **k: None,
        error=lambda *a, **k: None,
        get_adapter=lambda *a, **k: _logger(),
    )


@pytest.fixture
def sync(tmp_path, monkeypatch):
    """The real per-folder refresh over the real modules; ``cfg`` is live."""
    from backend.modules.sync_gdrive import SyncGDrive
    from backend.util.config import ChubConfig
    from tests.conftest import StubLogger

    cfg = ChubConfig()
    monkeypatch.setattr("backend.util.base_module.load_config", lambda: cfg)
    monkeypatch.setattr(SyncGDrive, "get_rclone_path", lambda self: "/usr/bin/rclone")
    with ChubDB(_logger(), db_path=str(tmp_path / "chub.db")) as db:
        module = SyncGDrive(logger=StubLogger())
        module.db = db

        def add(path):
            file = tmp_path / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(b"x")
            return file

        def refresh(folder):
            module._refresh_poster_cache_for_folder(str(tmp_path / folder))
            assert module.logger.messages["error"] == []
            rows = db.poster.execute_query(
                "SELECT * FROM poster_cache ORDER BY file", fetch_all=True
            )
            return [
                (os.path.relpath(r["file"], tmp_path), r["image_type"], r["search_only"])
                for r in rows
            ]

        yield SimpleNamespace(
            cfg=cfg, db=db, add=add, refresh=refresh, root=tmp_path, module=module
        )


def test_refresh_marks_gdrive_only_folder_search_only(sync):
    sync.add("Extras/Tarantula212/Dune (2021) - Logo.png")

    rows = sync.refresh("Extras/Tarantula212")

    assert rows == [("Extras/Tarantula212/Dune (2021) - Logo.png", "logo", 1)]
    # Findable, and excluded from matching.
    assert len(sync.db.poster.browse(image_type="artwork")["items"]) == 1
    assert sync.db.poster.get_by_normalized_title("dune", image_type="logo") is None


@pytest.mark.parametrize("listed", ["Drives/A", "Drives", "Drives/A/Logos"])
def test_syncing_a_drive_reads_the_artwork_of_a_separate_asset_renamerr(sync, listed):
    """Asset Renamerr lists the drive, its parent or a folder in it, and runs on its own schedule."""
    sync.cfg.poster_renamerr.source_dirs = [str(sync.root / "Drives/A")]
    sync.cfg.asset_renamerr.source_dirs = [str(sync.root / "Local"), str(sync.root / listed)]
    sync.add("Local/Dune (2021) - Logo.png")
    sync.add("Drives/A/Dune (2021).jpg")
    sync.add("Drives/B/Dune (2021) - Logo.png")
    gone = sync.add("Drives/A/Logos/Arrival (2016) - Logo.png")
    before = sync.refresh("Drives/A")

    gone.unlink()
    sync.add("Drives/A/Logos/Dune (2021) - Logo.png")
    after = sync.refresh("Drives/A")

    poster = ("Drives/A/Dune (2021).jpg", "poster", 0)
    assert before == [poster, ("Drives/A/Logos/Arrival (2016) - Logo.png", "logo", 0)]
    assert after == [poster, ("Drives/A/Logos/Dune (2021) - Logo.png", "logo", 0)]
    logo = sync.db.poster.get_by_normalized_title("dune", image_type="logo")
    assert logo["priority"] == 1


def test_syncing_a_drive_does_not_warn_about_a_missing_folder_elsewhere(sync):
    sync.cfg.asset_renamerr.source_dirs = [str(sync.root / "Gone")]
    sync.add("Drives/A/Dune (2021).jpg")

    sync.refresh("Drives/A")

    assert "Source dir not found" not in str(sync.module.logger.messages["warning"])


def test_no_lookup_sees_the_synced_drive_half_read(sync, monkeypatch):
    from backend.modules.asset_renamerr import AssetRenamerr
    from backend.modules.poster_renamerr import _POSTER_CACHE_REBUILD_LOCK

    locked = []
    monkeypatch.setattr(
        AssetRenamerr,
        "scan_local_sources",
        lambda *_: locked.append(_POSTER_CACHE_REBUILD_LOCK.locked()),
    )
    sync.add("Drives/A/Dune (2021).jpg")
    sync.refresh("Drives/A")

    assert locked == [True]
    assert not _POSTER_CACHE_REBUILD_LOCK.locked()


def test_syncing_a_drive_lists_no_artwork_when_asset_renamerr_uses_only_fanart(sync):
    drive = str(sync.root / "Drives/A")
    sync.cfg.poster_renamerr.source_dirs = sync.cfg.asset_renamerr.source_dirs = [drive]
    sync.cfg.asset_renamerr.sources = ["fanart"]
    sync.add("Drives/A/Dune (2021) - Logo.png")

    rows = sync.refresh("Drives/A")

    assert rows == []


def _sync_cfg(sa="", client_id=""):
    return SimpleNamespace(gdrive_sa_location=sa, client_id=client_id)


def test_shared_client_id_used_when_neither_auth_method_is_set():
    from backend.modules.sync_gdrive import uses_shared_rclone_client_id

    assert uses_shared_rclone_client_id(_sync_cfg()) is True


def test_service_account_bypasses_the_shared_client_id(tmp_path):
    """An SA authenticates with its own key — no OAuth client is involved."""
    from backend.modules.sync_gdrive import uses_shared_rclone_client_id

    sa = tmp_path / "sa.json"
    sa.write_text("{}")
    assert uses_shared_rclone_client_id(_sync_cfg(sa=str(sa))) is False


def test_missing_sa_file_still_counts_as_the_shared_client_id(tmp_path):
    """run() nulls a missing SA path and falls through to OAuth, so this warns."""
    from backend.modules.sync_gdrive import uses_shared_rclone_client_id

    missing = str(tmp_path / "nope.json")
    assert uses_shared_rclone_client_id(_sync_cfg(sa=missing)) is True
    assert uses_shared_rclone_client_id(_sync_cfg(sa=missing, client_id="mine")) is False


def test_sa_path_pointing_at_a_directory_is_not_credentials(tmp_path):
    from backend.modules.sync_gdrive import uses_shared_rclone_client_id

    assert uses_shared_rclone_client_id(_sync_cfg(sa=str(tmp_path))) is True


def test_own_client_id_bypasses_the_shared_one():
    from backend.modules.sync_gdrive import uses_shared_rclone_client_id

    assert uses_shared_rclone_client_id(_sync_cfg(client_id="my-own.apps.google")) is False


def test_whitespace_only_credentials_still_count_as_unset():
    from backend.modules.sync_gdrive import uses_shared_rclone_client_id

    assert uses_shared_rclone_client_id(_sync_cfg(sa="  ", client_id="  ")) is True


def test_missing_attributes_are_treated_as_unset():
    """An older config object may not carry the fields at all."""
    from backend.modules.sync_gdrive import uses_shared_rclone_client_id

    assert uses_shared_rclone_client_id(SimpleNamespace()) is True


def test_a_poster_replaced_at_the_same_name_gets_its_new_size(sync):
    """The per-folder refresh re-reads a changed file instead of keeping its old size."""
    from PIL import Image

    poster = sync.add("Extras/Contributor/Dune (2021).jpg")
    Image.new("RGB", (600, 900)).save(poster, format="JPEG")
    os.utime(poster, ns=(1_000_000_000, 1_000_000_000))
    sync.refresh("Extras/Contributor")
    first = [(r["title"], r["width"]) for r in sync.db.poster.find_low_resolution()]

    Image.new("RGB", (2000, 3000)).save(poster, format="JPEG")
    sync.refresh("Extras/Contributor")
    rows = sync.db.poster.find_low_resolution(min_width=2500)

    assert first == [("Dune", 600)]
    assert [(r["title"], r["width"]) for r in rows] == [("Dune", 2000)]


def test_a_cancelled_sync_tells_how_many_folders_it_did(sync, monkeypatch):
    from backend.util.config import GDriveListEntry
    from tests.conftest import discord_text

    sync.cfg.sync_gdrive.gdrive_list = [
        GDriveListEntry(id=str(n), name=f"Drive {n}", location=str(sync.root / str(n))) for n in range(12)
    ]
    done, sent = [], []
    sync.module.is_cancelled = lambda: len(done) >= 4
    monkeypatch.setattr("backend.modules.sync_gdrive._SYNC_WORKERS", 1)
    monkeypatch.setattr(sync.module, "sync_folder", lambda *a, **k: (done.append(a) or True, {}))
    monkeypatch.setattr(
        "backend.modules.sync_gdrive.NotificationManager",
        lambda *a, **k: SimpleNamespace(send_notification=sent.append),
    )

    sync.module.run()

    assert discord_text("sync_gdrive", sent[0])[""].startswith("4 of 12 folders synced in ")
