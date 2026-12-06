"""Dispenser messages accepted exactly as Monaparty v9 accepts them.

v9 ``dispenser.parse`` rejects a message that is not exactly 33 bytes, knows
only the statuses OPEN (0) and CLOSED (10), and always runs ``validate``
(mainnet 2,448,833: a mainchainrate above MAX_INT is invalid and records
nothing). The upstream extensions (status 1 = open on an empty address, the
trailing action / oracle address) stay frozen behind
``dispenser_extended_formats``.
"""

import struct

import pytest
from counterpartycore.lib import config, exceptions, ledger
from counterpartycore.lib.messages import dispenser, issuance

from .test_issuance_flags import ALICE, BOB, db, give_xmp, make_tx, msg20  # noqa: F401

DISPENSERS = 2145000  # dispensers (mainnet)
ASSET = "DISPENSE"
# a packed P2PKH address (version byte 50, as pack_legacy writes it)
ADDR21 = bytes([50]) + bytes(range(20))


def setup_asset(db):  # noqa: F811
    give_xmp(db, ALICE, 10 * config.UNIT, DISPENSERS)
    tx = make_tx(db, DISPENSERS, ALICE)
    issuance.parse(
        db, tx, msg20(ledger.issuances.generate_asset_id(ASSET), 1000, 0x00), issuance.ID
    )
    assert ledger.balances.get_balance(db, ALICE, ASSET) == 1000


def message(give, escrow, rate, status, asset=ASSET):
    return struct.pack(
        ">QQQQB", ledger.issuances.generate_asset_id(asset), give, escrow, rate, status
    )


def parse(db, block_index, source, data):  # noqa: F811
    tx = make_tx(db, block_index, source)
    dispenser.parse(db, tx, data)
    return tx


def dispensers(db, address):  # noqa: F811
    return ledger.markets.get_dispensers(db, address=address)


def ledger_rows(db, tx):  # noqa: F811
    return db.execute(
        "SELECT category FROM messages WHERE category IN ('credits', 'debits') "
        "AND json_extract(bindings, '$.event') = ?",
        (tx["tx_hash"],),
    ).fetchall()


def test_open_and_close(db):  # noqa: F811
    setup_asset(db)
    parse(db, DISPENSERS + 1, ALICE, message(1, 10, 1000, 0))
    assert [d["status"] for d in dispensers(db, ALICE)] == [0]
    assert ledger.balances.get_balance(db, ALICE, ASSET) == 990
    parse(db, DISPENSERS + 2, ALICE, message(1, 10, 1000, 10))
    assert [d["status"] for d in dispensers(db, ALICE)] == [10]
    assert ledger.balances.get_balance(db, ALICE, ASSET) == 1000


def test_mainchainrate_overflow_records_nothing(db):  # noqa: F811
    # mainnet 2,448,833 tx 0cec9bf0...: mainchainrate 10^19 > MAX_INT
    setup_asset(db)
    tx = parse(db, DISPENSERS + 1, ALICE, message(1, 10, 10**19, 0))
    assert dispensers(db, ALICE) == []
    assert ledger_rows(db, tx) == []
    assert ledger.balances.get_balance(db, ALICE, ASSET) == 1000


@pytest.mark.parametrize("status", [1, 2, 11, 20, 255])
def test_unknown_status_is_invalid(db, status):  # noqa: F811
    setup_asset(db)
    tx = parse(db, DISPENSERS + 1, ALICE, message(1, 10, 1000, status))
    assert dispensers(db, ALICE) == []
    assert ledger_rows(db, tx) == []


def test_open_on_empty_address_is_invalid(db):  # noqa: F811
    # upstream status 1 + the address to open on (54 bytes)
    setup_asset(db)
    tx = parse(db, DISPENSERS + 1, ALICE, message(1, 10, 1000, 1) + ADDR21)
    assert dispensers(db, ALICE) == []
    assert dispensers(db, BOB) == []
    assert ledger_rows(db, tx) == []
    assert ledger.balances.get_balance(db, ALICE, ASSET) == 1000


def test_open_with_trailing_oracle_is_invalid(db):  # noqa: F811
    # v11 would read the trailing 21 bytes as an oracle address and store it
    setup_asset(db)
    tx = parse(db, DISPENSERS + 1, ALICE, message(1, 10, 1000, 0) + ADDR21)
    assert dispensers(db, ALICE) == []
    assert ledger_rows(db, tx) == []


@pytest.mark.parametrize("extra", [b"\x00", ADDR21])
def test_close_with_trailing_bytes_is_invalid(db, extra):  # noqa: F811
    setup_asset(db)
    parse(db, DISPENSERS + 1, ALICE, message(1, 10, 1000, 0))
    tx = parse(db, DISPENSERS + 2, ALICE, message(1, 10, 1000, 10) + extra)
    assert [d["status"] for d in dispensers(db, ALICE)] == [0]
    assert ledger_rows(db, tx) == []


def test_short_message_is_invalid(db):  # noqa: F811
    setup_asset(db)
    tx = parse(db, DISPENSERS + 1, ALICE, message(1, 10, 1000, 0)[:-1])
    assert dispensers(db, ALICE) == []
    assert ledger_rows(db, tx) == []


def test_unpack_rejects_trailing_bytes():
    data = message(1, 10, 1000, 0)
    assert dispenser.unpack(data, return_dict=True, block_index=DISPENSERS)["status"] == "valid"
    for extra in (b"\x00", ADDR21):
        unpacked = dispenser.unpack(data + extra, return_dict=True, block_index=DISPENSERS)
        assert unpacked["status"] == "invalid: could not unpack"
        assert unpacked["oracle_address"] is None


def test_validate_before_activation(db):  # noqa: F811
    setup_asset(db)
    _, problems = dispenser.validate(db, ALICE, ASSET, 1, 10, 1000, 0, None, DISPENSERS - 1, None)
    assert "not activated yet." in problems


def test_validate_rejects_extensions(db):  # noqa: F811
    setup_asset(db)
    _, problems = dispenser.validate(db, ALICE, ASSET, 1, 10, 1000, 1, BOB, DISPENSERS + 1, None)
    assert problems == ["invalid status 1"]
    _, problems = dispenser.validate(db, ALICE, ASSET, 1, 10, 1000, 0, None, DISPENSERS + 1, BOB)
    assert problems == ["oracle dispensers are not enabled"]


@pytest.mark.parametrize("kwargs", [{"open_address": BOB}, {"oracle_address": BOB}])
def test_compose_rejects_extensions(db, kwargs):  # noqa: F811
    setup_asset(db)
    with pytest.raises(exceptions.ComposeError):
        dispenser.compose(db, ALICE, ASSET, 1, 10, 1000, 0, **kwargs)
