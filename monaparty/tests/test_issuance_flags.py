"""Monaparty asset flags in issuances (XMPIP-0003/0004/0005/0006/0020).

Runs ``messages.issuance.parse`` on a fresh mainnet ledger DB built from the
ledger migrations (no Bitcoin fixtures). Run with:

    python3 -m pytest monaparty/tests/test_issuance_flags.py
"""

import struct
import tempfile

import pytest
from counterpartycore.lib import config, ledger
from counterpartycore.lib.cli import log
from counterpartycore.lib.ledger.currentstate import CurrentState
from counterpartycore.lib.messages import issuance
from counterpartycore.lib.utils import assetnames, database

ALICE = "MUqM2tDnZXtJ4h87W2g8fFz9nW3GsYhMfu"
BOB = "MKfDhHYhJZB3b8X4owSCQB8WvPW9SL2YZk"

DELISTED = 1463600  # delisted_assets / non_reassignable_assets (mainnet)
NFT = 2323232  # non_fungible_assets (mainnet)
FEE_REVISION = 2270000  # fee_revision_2021_1q (mainnet)


# --- flags byte -------------------------------------------------------------


def v9_flags(flags):
    """The expressions of Monaparty v9 ``issuance.parse``."""
    return (
        (flags & 1) != 0,
        (flags & 2) == 0,
        (flags & 4) == 0,
        (flags & 8) == 0,
        (flags & 16) == 0,
    )


@pytest.mark.parametrize("flags", range(256))
def test_unpack_flags_matches_v9(flags):
    assert issuance.unpack_flags(flags) == v9_flags(flags)


@pytest.mark.parametrize("flags", range(32))
def test_pack_flags_roundtrip(flags):
    assert issuance.pack_flags(*issuance.unpack_flags(flags)) == flags


# --- ledger fixture -----------------------------------------------------------


@pytest.fixture
def db():
    # attach the custom logger methods (``logger.event`` etc.)
    import logging  # noqa: PLC0415

    logging.Logger.trace = log.trace
    logging.Logger.event = log.event
    logging.Logger.urgent = log.urgent
    for name in ("TESTNET3", "TESTNET4", "REGTEST", "SIGNET", "ENABLE_ZMQ_PUBLISHER"):
        setattr(config, name, False)
    tmp = tempfile.mkdtemp()
    config.DATABASE = f"{tmp}/monaparty.db"
    database.apply_outstanding_migration(config.DATABASE, config.LEDGER_DB_MIGRATIONS_DIR)
    conn = database.get_db_connection(config.DATABASE, read_only=False)
    conn.execute("PRAGMA foreign_keys = OFF")
    yield conn
    conn.close()


_TX_INDEX = [0]


def make_tx(db, block_index, source, destination=None):
    _TX_INDEX[0] += 1
    tx_index = _TX_INDEX[0]
    tx_hash = f"{tx_index:064x}"
    CurrentState().set_current_block_index(block_index, skip_lock_time=True)
    CurrentState().set_current_tx_hash(tx_hash, tx_index)
    db.execute(
        "INSERT OR IGNORE INTO blocks (block_index, block_hash, block_time) VALUES (?, ?, ?)",
        (block_index, bytes.fromhex(f"{block_index:064x}"), block_index),
    )
    return {
        "tx_index": tx_index,
        "tx_hash": tx_hash,
        "block_index": block_index,
        "block_time": block_index,
        "source": source,
        "destination": destination or "",
        "btc_amount": 0,
        "fee": 10000,
        "supported": True,
    }


def give_xmp(db, address, quantity, block_index):
    CurrentState().set_current_block_index(block_index, skip_lock_time=True)
    ledger.events.credit(db, address, config.XCP, quantity, 0, action="test", event="00" * 32)


def msg20(asset_id, quantity, flags, description="", callable_=False):
    desc = description.encode()
    return struct.pack(
        f">QQB?If{len(desc) + 1}p", asset_id, quantity, flags, callable_, 0, 0.0, desc
    )


def msg_format1(asset_id, quantity, byte):
    return struct.pack(">QQB", asset_id, quantity, byte)


def msg21(asset_id, quantity, flags, longname, description=""):
    compact = assetnames.compact_subasset_longname(longname)
    desc = description.encode()
    return struct.pack(
        f">QQBB{len(compact)}s{len(desc)}s", asset_id, quantity, flags, len(compact), compact, desc
    )


def last_issuance(db, tx):
    rows = db.execute("SELECT * FROM issuances WHERE tx_index = ?", (tx["tx_index"],)).fetchall()
    assert len(rows) == 1
    return rows[0]


def balance(db, address, asset):
    return ledger.balances.get_balance(db, address, asset)


def asset_id_of(name):
    return ledger.issuances.generate_asset_id(name)


# --- the transaction that forked at mainnet 1,423,399 -------------------------


def test_block_1423399_delisted_before_activation(db):
    data = bytes.fromhex(
        "5CC67FEF62472CD80000000005F5E10003000000000000000000"
        "187465737420666F722064656C69737465642061737365742E"
    )
    tx = make_tx(db, 1423399, ALICE)
    issuance.parse(db, tx, data, issuance.ID)
    row = last_issuance(db, tx)
    assert row["status"] == "invalid: invalid: delisted assets not supported yet."
    assert row["divisible"] and not row["listed"] and row["reassignable"]
    assert balance(db, ALICE, "A6685171363000823000") == 0
    assert db.execute("SELECT COUNT(*) AS c FROM debits").fetchone()["c"] == 0


@pytest.mark.parametrize(
    "flags,status",
    [
        (0x01, "valid"),
        (0x00, "valid"),
        (0x08, "valid"),  # non-vendable has no activation check
        (0x02, "invalid: invalid: delisted assets not supported yet."),
        (0x04, "invalid: invalid: non-reassignable assets not supported yet."),
        (0x10, "invalid: non-fungible assets not enabled"),
    ],
)
def test_flags_before_activation(db, flags, status):
    tx = make_tx(db, DELISTED - 1, ALICE)
    issuance.parse(db, tx, msg20(95428956661682177 + flags, 1000, flags), issuance.ID)
    assert last_issuance(db, tx)["status"] == status


def test_flags_after_activation_and_reissuance(db):
    asset_id = 95428956661682200
    tx = make_tx(db, DELISTED, ALICE)
    issuance.parse(db, tx, msg20(asset_id, 1000, 0x01 | 0x02 | 0x04), issuance.ID)
    row = last_issuance(db, tx)
    assert row["status"] == "valid"
    assert (row["listed"], row["reassignable"], row["vendable"], row["fungible"]) == (0, 0, 1, 1)
    asset = ledger.issuances.generate_asset_name(asset_id)
    assert balance(db, ALICE, asset) == 1000

    # the flags cannot be changed by a reissuance
    tx = make_tx(db, DELISTED + 1, ALICE)
    issuance.parse(db, tx, msg20(asset_id, 5, 0x01 | 0x04), issuance.ID)
    assert last_issuance(db, tx)["status"] == "invalid: cannot change listing flag"
    tx = make_tx(db, DELISTED + 1, ALICE)
    issuance.parse(db, tx, msg20(asset_id, 5, 0x01 | 0x02 | 0x04), issuance.ID)
    assert last_issuance(db, tx)["status"] == "valid"
    assert balance(db, ALICE, asset) == 1005


def test_format1_reads_a_bool(db):
    # FORMAT_1 (17 bytes) is '>QQ?' in v9: only "divisible" survives.
    asset_id = 95428956661682300
    tx = make_tx(db, 1430000, ALICE)
    issuance.parse(db, tx, msg_format1(asset_id, 10, 0x02), issuance.ID)
    row = last_issuance(db, tx)
    assert row["status"] == "valid"
    assert row["divisible"] and row["listed"]


def test_transfer_rules(db):
    asset_id = 95428956661682400
    tx = make_tx(db, 1430000, ALICE, destination=BOB)
    issuance.parse(db, tx, msg20(asset_id, 0, 0x01), issuance.ID)
    assert last_issuance(db, tx)["status"] == "invalid: cannot transfer a non‐existent asset"

    tx = make_tx(db, 1430000, ALICE)
    issuance.parse(db, tx, msg20(asset_id, 100, 0x01), issuance.ID)
    assert last_issuance(db, tx)["status"] == "valid"

    tx = make_tx(db, 1430001, ALICE, destination=BOB)
    issuance.parse(db, tx, msg20(asset_id, 100, 0x01), issuance.ID)
    row = last_issuance(db, tx)
    assert row["status"] == "invalid: cannot issue and transfer simultaneously"
    assert row["quantity"] == 0

    tx = make_tx(db, 1430002, ALICE, destination=BOB)
    issuance.parse(db, tx, msg20(asset_id, 0, 0x01), issuance.ID)
    row = last_issuance(db, tx)
    assert row["status"] == "valid"
    assert row["issuer"] == BOB


def test_fees(db):
    give_xmp(db, ALICE, 1000 * config.UNIT, 1430000)
    tx = make_tx(db, FEE_REVISION - 1, ALICE)
    issuance.parse(db, tx, msg20(asset_id_of("MONAPARTYA"), 1, 0x01), issuance.ID)
    assert last_issuance(db, tx)["fee_paid"] == int(0.5 * config.UNIT)
    tx = make_tx(db, FEE_REVISION, ALICE)
    issuance.parse(db, tx, msg20(asset_id_of("MONAPARTYB"), 1, 0x01), issuance.ID)
    assert last_issuance(db, tx)["fee_paid"] == 50 * config.UNIT
    tx = make_tx(db, FEE_REVISION, ALICE)
    issuance.parse(
        db, tx, msg21(95428956661682500, 1, 0x01, "MONAPARTYB.SUB"), issuance.SUBASSET_ID
    )
    row = last_issuance(db, tx)
    assert row["status"] == "valid"
    assert row["fee_paid"] == 25 * config.UNIT
    assert ledger.issuances.get_assets_by_longname(db, "MONAPARTYB.SUB")


def test_non_fungible(db):
    give_xmp(db, ALICE, 10 * config.UNIT, NFT)
    give_xmp(db, BOB, 10 * config.UNIT, NFT)

    tx = make_tx(db, NFT, ALICE)
    issuance.parse(db, tx, msg21(95428956661682600, 1, 0x10, "MYGROUP"), issuance.SUBASSET_ID)
    row = last_issuance(db, tx)
    assert row["status"] == "valid"
    assert row["fee_paid"] == int(0.0025 * config.UNIT) * 100
    assert row["locked"] and not row["fungible"] and not row["divisible"]
    assert row["asset_longname"] == "MYGROUP"
    asset = db.execute(
        "SELECT asset_longname, asset_group FROM assets WHERE asset_id = ?", ("95428956661682600",)
    ).fetchone()
    assert asset["asset_longname"] is None and asset["asset_group"] == "MYGROUP"
    group = db.execute("SELECT owner, status FROM assetgroups").fetchall()
    assert [(g["owner"], g["status"]) for g in group] == [(ALICE, "valid")]

    tx = make_tx(db, NFT, BOB)
    issuance.parse(db, tx, msg21(95428956661682601, 1, 0x10, "MYGROUP"), issuance.SUBASSET_ID)
    assert last_issuance(db, tx)["status"] == "invalid: asset group owned by another address"

    tx = make_tx(db, NFT, ALICE)
    issuance.parse(db, tx, msg21(95428956661682602, 2, 0x10, "MYGROUP"), issuance.SUBASSET_ID)
    assert last_issuance(db, tx)["status"] == "invalid: non-fungible asset can issue only 1 asset"

    tx = make_tx(db, NFT, ALICE)
    issuance.parse(db, tx, msg21(95428956661682603, 1, 0x11, "MYGROUP"), issuance.SUBASSET_ID)
    assert (
        last_issuance(db, tx)["status"]
        == "invalid: Cannot create the asset with non-fungible and divisible"
    )


def test_asset_row_after_invalid_issuance(db):
    # An invalid issuance pre-creates the ``assets`` row; the later valid
    # subasset creation must still store its longname.
    give_xmp(db, ALICE, 100 * config.UNIT, 1430000)
    tx = make_tx(db, 1430000, ALICE)
    issuance.parse(db, tx, msg20(asset_id_of("PARENTA"), 1, 0x01), issuance.ID)
    asset_id = 95428956661682700
    tx = make_tx(db, 1430001, BOB)  # BOB does not own PARENTA
    issuance.parse(db, tx, msg21(asset_id, 1, 0x01, "PARENTA.CHILD"), issuance.SUBASSET_ID)
    assert last_issuance(db, tx)["status"].startswith(
        "invalid: parent asset owned by another address"
    )
    tx = make_tx(db, 1430002, ALICE)
    issuance.parse(db, tx, msg21(asset_id, 1, 0x01, "PARENTA.CHILD"), issuance.SUBASSET_ID)
    assert last_issuance(db, tx)["status"] == "valid"
    assert ledger.issuances.get_assets_by_longname(db, "PARENTA.CHILD")


# --- the flags in orders, sends and dispensers --------------------------------

CAROL = "MMonapartyMMMMMMMMMMMMMMMMMMMUzGgh"


def issue(db, block_index, source, asset_id, quantity, flags):
    tx = make_tx(db, block_index, source)
    issuance.parse(db, tx, msg20(asset_id, quantity, flags), issuance.ID)
    assert last_issuance(db, tx)["status"] == "valid"
    return ledger.issuances.generate_asset_name(asset_id)


def test_order_checks(db):
    from counterpartycore.lib.messages import order  # noqa: PLC0415

    delisted = issue(db, DELISTED, ALICE, 95428956661682800, 100, 0x01 | 0x02)
    fixed = issue(db, DELISTED, ALICE, 95428956661682801, 100, 0x01 | 0x04)
    plain = issue(db, DELISTED, ALICE, 95428956661682802, 100, 0x01)

    def problems(give, get, source, block_index=DELISTED):
        CurrentState().set_current_block_index(block_index, skip_lock_time=True)
        return order.validate(db, give, 10, get, 10, 100, 0, block_index, source=source)

    assert problems(delisted, config.XCP, ALICE) == [f"Delisted asset ({delisted})"]
    assert problems(config.XCP, delisted, ALICE) == [f"Delisted asset ({delisted})"]
    assert problems(fixed, config.XCP, ALICE) == []  # the issuer can sell
    assert problems(fixed, config.XCP, BOB) == [f"non reassignable asset to give ({fixed})"]
    assert problems(config.XCP, fixed, BOB) == []  # the get side is not checked
    assert problems(plain, config.XCP, BOB) == []
    # before the activation height the flags are not looked at
    assert problems(delisted, config.XCP, ALICE, DELISTED - 1) == []


def test_send_checks(db):
    from counterpartycore.lib.messages.versions import (  # noqa: PLC0415
        enhancedsend,
        mpma,
        send1,
    )

    fixed = issue(db, DELISTED, ALICE, 95428956661682900, 100, 0x01 | 0x04)
    CurrentState().set_current_block_index(DELISTED, skip_lock_time=True)
    assert send1.validate(db, BOB, fixed, 10, source=ALICE) == []
    assert send1.validate(db, ALICE, fixed, 10, source=BOB) == []  # back to the issuer
    assert send1.validate(db, CAROL, fixed, 10, source=BOB) == ["non-reassignable asset"]
    assert enhancedsend.validate(db, CAROL, fixed, 10, None, source=BOB) == [
        "non-reassignable asset"
    ]
    assert mpma.validate(db, [(fixed, CAROL, 10), (config.XCP, CAROL, 10)], source=BOB) == [
        f"{fixed} is a non-reassignable asset"
    ]
    assert send1.validate(db, CAROL, "NOSUCHASSET", 10, source=BOB) == [
        "issuance not found (system error?)"
    ]
    CurrentState().set_current_block_index(DELISTED - 1, skip_lock_time=True)
    assert send1.validate(db, CAROL, fixed, 10, source=BOB) == []


def test_is_vendable(db):
    dispensers = 2145000
    vendable = issue(db, DELISTED, ALICE, 95428956661683000, 100, 0x01)
    not_vendable = issue(db, DELISTED, ALICE, 95428956661683001, 100, 0x01 | 0x08)
    delisted = issue(db, DELISTED, ALICE, 95428956661683002, 100, 0x01 | 0x02)
    CurrentState().set_current_block_index(dispensers - 1, skip_lock_time=True)
    assert not issuance.is_vendable(db, vendable)  # dispensers not enabled yet
    CurrentState().set_current_block_index(dispensers, skip_lock_time=True)
    assert issuance.is_vendable(db, vendable)
    assert not issuance.is_vendable(db, not_vendable)
    # mainnet enables enable_vendable_fix together with dispensers (2,145,000)
    assert issuance.is_vendable(db, delisted)
    assert issuance.is_vendable(db, config.XCP)
    assert not issuance.is_vendable(db, "NOSUCHASSET")
