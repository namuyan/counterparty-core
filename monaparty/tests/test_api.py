"""API v2 on Monaparty: issuance compose with the asset flags and NFTs, the
frozen features refused by compose, the asset flags and groups in the State
DB, and the asset group queries."""

import tempfile

import pytest
from counterpartycore.lib import config, exceptions
from counterpartycore.lib.api import composer, dbbuilder, queries, statetables
from counterpartycore.lib.ledger.currentstate import CurrentState
from counterpartycore.lib.messages import dispense, issuance
from counterpartycore.lib.parser import messagetype
from counterpartycore.lib.utils import database

from .test_issuance_flags import ALICE, BOB, NFT, db, give_xmp, make_tx  # noqa: F401
from .test_sweep import mainnet_addresses

FLAGS = 1463600  # delisted_assets / non_reassignable_assets (mainnet)


def compose_and_parse(db, block_index, **kwargs):  # noqa: F811
    CurrentState().set_current_block_index(block_index, skip_lock_time=True)
    source, destinations, data = issuance.compose(db, ALICE, **kwargs)
    assert source == ALICE
    message_type_id, message = messagetype.unpack(data)
    tx = make_tx(db, block_index, ALICE)
    issuance.parse(db, tx, message, message_type_id)
    row = db.execute("SELECT * FROM issuances WHERE tx_index = ?", (tx["tx_index"],)).fetchone()
    return message_type_id, data, row


def test_compose_flags(db):  # noqa: F811
    give_xmp(db, ALICE, 1000 * config.UNIT, FLAGS)
    message_type_id, data, row = compose_and_parse(
        db,
        FLAGS + 1,
        asset="FLAGTEST",
        quantity=100,
        divisible=False,
        listed=False,
        reassignable=False,
        vendable=False,
    )
    assert message_type_id == issuance.ID
    # >QQB?If: the flags byte follows asset_id and quantity
    assert data[1 + 16] == 0x02 | 0x04 | 0x08
    assert row["status"] == "valid"
    assert (row["listed"], row["reassignable"], row["vendable"], row["fungible"]) == (
        0,
        0,
        0,
        1,
    )


def test_compose_lock_and_reset(db):  # noqa: F811
    give_xmp(db, ALICE, 1000 * config.UNIT, FLAGS)
    compose_and_parse(db, FLAGS + 1, asset="LOCKTEST", quantity=100, description="hello")
    _id, _data, row = compose_and_parse(db, FLAGS + 2, asset="LOCKTEST", quantity=0, lock=True)
    assert row["status"] == "valid" and row["locked"]
    assert row["description"] == "hello"
    CurrentState().set_current_block_index(FLAGS + 3, skip_lock_time=True)
    with pytest.raises(exceptions.ComposeError):
        issuance.compose(db, ALICE, "LOCKTEST", 0, lock=True, description="other")
    with pytest.raises(exceptions.ComposeError):
        issuance.compose(db, ALICE, "LOCKTEST", 0, reset=True)
    with pytest.raises(exceptions.ComposeError):
        issuance.compose(db, ALICE, "LOCKTEST", 0, mime_type="image/png")


def test_compose_nft(db):  # noqa: F811
    give_xmp(db, ALICE, 1000 * config.UNIT, NFT)
    rows = []
    for _ in range(2):
        message_type_id, data, row = compose_and_parse(
            db, NFT + 1, asset="MYGROUP", quantity=1, divisible=False, fungible=False
        )
        assert message_type_id == issuance.SUBASSET_ID
        assert data[1 + 16] == 0x10
        assert row["status"] == "valid", row["status"]
        rows.append(row)
    assert rows[0]["asset"] != rows[1]["asset"]
    groups = db.execute(
        "SELECT asset_name, asset_group, asset_longname FROM assets WHERE asset_group = 'MYGROUP'"
    ).fetchall()
    assert len(groups) == 2 and all(g["asset_longname"] is None for g in groups)

    # only the owner of the group can issue into it
    CurrentState().set_current_block_index(NFT + 2, skip_lock_time=True)
    give_xmp(db, BOB, 1000 * config.UNIT, NFT + 2)
    with pytest.raises(exceptions.ComposeError):
        issuance.compose(db, BOB, "MYGROUP", 1, divisible=False, fungible=False)

    result = queries.get_assetgroups(db)
    assert [r["asset_group"] for r in result.result] == ["MYGROUP", "MYGROUP"]
    result = queries.get_assetgroups_by_owner(db, ALICE)
    assert len(result.result) == 2
    assert queries.get_assetgroups_by_owner(db, BOB).result == []
    assert len(queries.get_assetgroup(db, "MYGROUP").result) == 2


def test_frozen_compose(db):  # noqa: F811
    CurrentState().set_current_block_index(NFT, skip_lock_time=True)
    for name in ("fairminter", "fairmint", "attach", "detach", "move", "pooldeposit"):
        with pytest.raises(exceptions.ComposeError, match="not available"):
            composer.compose_data(db, name, {})
    with pytest.raises(exceptions.ComposeError, match="taproot"):
        composer.determine_encoding(ALICE, b"\x00" * 10, [], {"encoding": "taproot"})


def test_dispense_compose_without_data(db):  # noqa: F811
    mainnet_addresses()
    CurrentState().set_current_block_index(NFT, skip_lock_time=True)
    _source, destinations, data = dispense.compose(db, BOB, ALICE, 1000, skip_validation=True)
    assert destinations == [(ALICE, 1000)]
    assert data is None


def test_state_db_asset_columns(db):  # noqa: F811
    give_xmp(db, ALICE, 1000 * config.UNIT, NFT)
    compose_and_parse(db, NFT + 1, asset="FLAGTEST", quantity=10, listed=False)
    compose_and_parse(db, NFT + 1, asset="MYGROUP", quantity=1, divisible=False, fungible=False)
    db.execute("PRAGMA wal_checkpoint")

    state_path = f"{tempfile.mkdtemp()}/state.db"
    state_db = database.get_db_connection(state_path, read_only=False, check_wal=False)
    state_db.execute("ATTACH DATABASE ? AS ledger_db", (config.DATABASE,))
    dbbuilder.apply_migration(state_db, "0004.create_and_populate_assets_info")
    assert not statetables.has_monaparty_asset_columns(state_db)
    dbbuilder.apply_migration(state_db, "0017.add_monaparty_asset_columns")
    assert statetables.has_monaparty_asset_columns(state_db)

    row = state_db.execute("SELECT * FROM assets_info WHERE asset = 'FLAGTEST'").fetchone()
    assert (row["listed"], row["reassignable"], row["vendable"], row["fungible"]) == (0, 1, 1, 1)
    nft = state_db.execute("SELECT * FROM assets_info WHERE asset_group = 'MYGROUP'").fetchall()
    assert len(nft) == 1 and nft[0]["fungible"] == 0 and nft[0]["supply"] == 1
    result = queries.get_assets_by_assetgroup(state_db, "MYGROUP")
    assert [r["asset"] for r in result.result] == [nft[0]["asset"]]

    # the rollback path re-derives the table with the columns
    state_db.execute("DELETE FROM assets_info")
    statetables.populate_assets_info(state_db)
    row = state_db.execute("SELECT listed FROM assets_info WHERE asset = 'FLAGTEST'").fetchone()
    assert row["listed"] == 0
    xmp = state_db.execute("SELECT * FROM assets_info WHERE asset = ?", (config.XCP,)).fetchone()
    assert xmp["description"] == "The Monaparty protocol native currency"

    # a rebuild rolls 0017 back (and 0004 drops the table) and applies both again
    dbbuilder.reapply_migrations(
        state_db,
        ["0004.create_and_populate_assets_info", "0017.add_monaparty_asset_columns"],
    )
    assert statetables.has_monaparty_asset_columns(state_db)
    state_db.close()


def test_bet_compose_disabled_on_mainnet(db):  # noqa: F811
    CurrentState().set_current_block_index(NFT, skip_lock_time=True)
    with pytest.raises(exceptions.ComposeError, match="disabled"):
        composer.compose_data(db, "bet", {})
    # still composable on the test networks (the parameters are checked next)
    config.REGTEST = True
    try:
        with pytest.raises(exceptions.ComposeError, match="missing parameters"):
            composer.compose_data(db, "bet", {})
    finally:
        config.REGTEST = False
