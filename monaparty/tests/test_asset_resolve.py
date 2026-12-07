"""API v2: an asset name given to the API resolves to that asset before any
longname. Monaparty longnames need not contain a dot (a numeric asset can have
the longname ``Xmp``), so upstream's ``asset OR asset_longname`` matched the
newer numeric asset: ``/v2/assets/XMP`` returned ``A10198475370513864456``."""

import tempfile

import pytest
from counterpartycore.lib import config
from counterpartycore.lib.api import dbbuilder, queries
from counterpartycore.lib.utils import database

from .test_issuance_flags import ALICE, BOB, NFT, db, give_xmp  # noqa: F401

NUMERIC = "A10198475370513864456"
NUMERIC2 = "A10198475370513864457"


@pytest.fixture
def state_db(db):  # noqa: F811
    give_xmp(db, ALICE, 1000 * config.UNIT, NFT)
    db.execute("PRAGMA wal_checkpoint")
    path = f"{tempfile.mkdtemp()}/state.db"
    state = database.get_db_connection(path, read_only=False, check_wal=False)
    state.execute("ATTACH DATABASE ? AS ledger_db", (config.DATABASE,))
    for migration in (
        "0004.create_and_populate_assets_info",
        "0006.create_and_populate_consolidated_tables",
        "0017.add_monaparty_asset_columns",
    ):
        dbbuilder.apply_migration(state, migration)
    # numeric assets created after XMP whose dotless longnames collide
    for asset, longname in ((NUMERIC, "Xmp"), (NUMERIC2, "FLORA")):
        state.execute(
            "INSERT INTO assets_info (asset, asset_id, asset_longname, divisible, supply) "
            "VALUES (?, ?, ?, 0, 1)",
            (asset, asset[1:], longname),
        )
    state.execute(
        "INSERT INTO assets_info (asset, asset_id, divisible, supply) VALUES ('FLORA', 1, 1, 7)"
    )
    for asset, longname, quantity in (
        ("XMP", None, 500),
        (NUMERIC, "Xmp", 1),
        ("FLORA", None, 7),
        (NUMERIC2, "FLORA", 1),
    ):
        state.execute(
            "INSERT INTO balances (address, asset, asset_longname, quantity) VALUES (?, ?, ?, ?)",
            (BOB, asset, longname, quantity),
        )
    yield state
    state.close()


def test_resolve_asset_name(state_db):
    assert queries.resolve_asset_name(state_db, "XMP") == "XMP"
    assert queries.resolve_asset_name(state_db, "xmp") == "XMP"
    assert queries.resolve_asset_name(state_db, "FLORA") == "FLORA"
    # a longname with no asset of that name
    assert queries.resolve_asset_name(state_db, "flora") == "FLORA"  # the asset wins
    state_db.execute(
        "UPDATE assets_info SET asset_longname = 'Monacute' WHERE asset = ?", (NUMERIC,)
    )
    assert queries.resolve_asset_name(state_db, "Monacute") == NUMERIC
    assert queries.resolve_asset_name(state_db, "monacute") == NUMERIC
    assert queries.resolve_asset_name(state_db, "NOSUCHASSET") == "NOSUCHASSET"


def test_get_asset_prefers_the_asset_name(state_db):
    assert queries.get_asset(state_db, "XMP").result["asset"] == "XMP"
    assert queries.get_asset(state_db, "FLORA").result["asset"] == "FLORA"
    assert queries.get_asset(state_db, NUMERIC).result["asset"] == NUMERIC


def test_balances_prefer_the_asset_name(state_db):
    rows = queries.get_balances_by_address_and_asset(state_db, BOB, "XMP").result
    assert [(r["asset"], r["quantity"]) for r in rows] == [("XMP", 500)]
    rows = queries.get_balances_by_address_and_asset(state_db, BOB, "FLORA").result
    assert [r["asset"] for r in rows] == ["FLORA"]
    rows = queries.get_asset_balances(state_db, "FLORA").result
    assert [r["asset"] for r in rows] == ["FLORA"]
    rows = queries.get_balances_by_addresses(state_db, BOB, asset="XMP").result
    assert [(r["asset"], r["total"]) for r in rows] == [("XMP", 500)]


def test_issuances_by_asset_prefers_the_asset_name(db):  # noqa: F811
    give_xmp(db, ALICE, 1000 * config.UNIT, NFT)
    # the ledger has XMP (asset_id 1) and no issuance for it; a numeric asset
    # with the longname "Xmp" must not be picked
    db.execute(
        "INSERT INTO assets (asset_id, asset_name, block_index, asset_longname) VALUES (?, ?, ?, ?)",
        (NUMERIC[1:], NUMERIC, NFT, "Xmp"),
    )
    assert queries.resolve_asset_name(db, "XMP", ledger=True) == "XMP"
    assert queries.resolve_asset_name(db, "xmp", ledger=True) == "XMP"
    assert queries.get_issuances_by_asset(db, "XMP").result == []
