"""Dispenses credit the open dispensers of an address in creation order, as
Monaparty v9 does (mainnet block 2,145,082)."""

import struct

from counterpartycore.lib import config, ledger
from counterpartycore.lib.ledger.currentstate import CurrentState
from counterpartycore.lib.messages import dispense, dispenser, issuance

from .test_issuance_flags import ALICE, BOB, db, give_xmp, make_tx, msg20  # noqa: F401

DISPENSERS = 2145000


def open_dispenser(db, block_index, source, asset, give, escrow, rate):  # noqa: F811
    tx = make_tx(db, block_index, source)
    message = struct.pack(
        ">QQQQB", ledger.issuances.generate_asset_id(asset), give, escrow, rate, 0
    )
    dispenser.parse(db, tx, message)
    rows = ledger.markets.get_dispensers(db, address=source, asset=asset)
    assert rows and rows[-1]["status"] == 0, rows


def test_creation_order(db):  # noqa: F811
    give_xmp(db, ALICE, 10 * config.UNIT, DISPENSERS)
    # named assets; "ZZZZZ" is opened first, "BBBBB" second
    for name in ("ZZZZZ", "BBBBB"):
        tx = make_tx(db, DISPENSERS, ALICE)
        issuance.parse(
            db, tx, msg20(ledger.issuances.generate_asset_id(name), 100, 0x00), issuance.ID
        )
    open_dispenser(db, DISPENSERS + 1, ALICE, "ZZZZZ", 1, 10, 1000)
    open_dispenser(db, DISPENSERS + 2, ALICE, "BBBBB", 1, 10, 1000)

    tx = make_tx(db, DISPENSERS + 3, BOB, destination=ALICE)
    tx["btc_amount"] = 1000
    CurrentState().set_current_block_index(DISPENSERS + 3, skip_lock_time=True)
    db.execute(
        "INSERT INTO transactions (tx_index, tx_hash, block_index, block_time, btc_amount, fee) "
        "VALUES (?, ?, ?, ?, ?, 0)",
        (tx["tx_index"], bytes.fromhex(tx["tx_hash"]), tx["block_index"], tx["block_time"], 1000),
    )
    dispense.parse(db, tx)
    credits = db.execute(
        "SELECT json_extract(bindings, '$.asset') AS asset FROM messages "
        "WHERE category = 'credits' AND block_index = ? ORDER BY message_index",
        (DISPENSERS + 3,),
    ).fetchall()
    assert [c["asset"] for c in credits] == ["ZZZZZ", "BBBBB"]
