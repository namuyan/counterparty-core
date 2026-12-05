"""Sweeps pay the antispam fee in XMP and move the balances in asset-name
order, as Monaparty v9 does (mainnet block 2,146,540)."""

import struct

from counterpartycore.lib import config, ledger
from counterpartycore.lib.ledger.currentstate import CurrentState
from counterpartycore.lib.messages import issuance, sweep
from counterpartycore.lib.utils import address, monacoin

from .test_issuance_flags import ALICE, BOB, db, give_xmp, make_tx, msg20  # noqa: F401

SWEEP = 2145000  # sweep_send (mainnet)


def mainnet_addresses():
    for name in ("TESTNET3", "TESTNET4", "REGTEST", "SIGNET"):
        setattr(config, name, False)
    config.NETWORK_NAME = "mainnet"
    monacoin.select_bitcoinlib_params("mainnet")
    config.ADDRESSVERSION = config.ADDRESSVERSION_MAINNET
    config.P2SH_ADDRESSVERSION = config.P2SH_ADDRESSVERSION_MAINNET


def ledger_rows(db, block_index):  # noqa: F811
    return [
        (r["category"], r["address"], r["asset"], r["quantity"])
        for r in db.execute(
            "SELECT category, json_extract(bindings, '$.address') AS address, "
            "json_extract(bindings, '$.asset') AS asset, "
            "json_extract(bindings, '$.quantity') AS quantity FROM messages "
            "WHERE category IN ('credits', 'debits') AND block_index = ? "
            "ORDER BY message_index",
            (block_index,),
        ).fetchall()
    ]


def test_unpack_mainnet_2146540():
    """The sweep of mainnet tx 17f17894... (bech32 destination, flags 3)."""
    mainnet_addresses()
    CurrentState().set_current_block_index(2146540, skip_lock_time=True)
    message = bytes.fromhex("80b1738618f38e443b0c38164473cc2c2131bef67303")
    assert sweep.unpack(message, block_index=2146540) == {
        "destination": "mona1qk9ecvx8n3ezrkrpczez88npvyycmaannkh7ll2",
        "flags": 3,
        "memo": None,
    }


def test_sweep_balances_and_ownership(db):  # noqa: F811
    mainnet_addresses()
    give_xmp(db, ALICE, 10 * config.UNIT, SWEEP)
    for name in ("ZZZZZ", "BBBBB"):
        tx = make_tx(db, SWEEP, ALICE)
        issuance.parse(
            db, tx, msg20(ledger.issuances.generate_asset_id(name), 100, 0x00), issuance.ID
        )
    xmp_left = ledger.balances.get_balance(db, ALICE, config.XCP)
    assert xmp_left > sweep.ANTISPAM_FEE

    block = SWEEP + 1
    tx = make_tx(db, block, ALICE)
    message = struct.pack(
        sweep.FORMAT, address.pack(BOB), sweep.FLAG_BALANCES | sweep.FLAG_OWNERSHIP
    )
    sweep.parse(db, tx, message)

    row = db.execute("SELECT status FROM sweeps WHERE tx_index = ?", (tx["tx_index"],)).fetchone()
    assert row is not None and row["status"] == "valid"

    after_fee = xmp_left - sweep.ANTISPAM_FEE
    assert ledger_rows(db, block) == [
        ("debits", ALICE, "XMP", sweep.ANTISPAM_FEE),
        ("debits", ALICE, "BBBBB", 100),
        ("credits", BOB, "BBBBB", 100),
        ("debits", ALICE, "XMP", after_fee),
        ("credits", BOB, "XMP", after_fee),
        ("debits", ALICE, "ZZZZZ", 100),
        ("credits", BOB, "ZZZZZ", 100),
    ]
    for name in ("BBBBB", "ZZZZZ"):
        issuances = ledger.issuances.get_issuances(db, asset=name, status="valid", first=True)
        assert issuances[-1]["issuer"] == BOB


def test_sweep_needs_xmp(db):  # noqa: F811
    mainnet_addresses()
    give_xmp(db, ALICE, int(sweep.ANTISPAM_FEE) - 1, SWEEP)
    block = SWEEP + 1
    tx = make_tx(db, block, ALICE)
    sweep.parse(db, tx, struct.pack(sweep.FORMAT, address.pack(BOB), sweep.FLAG_BALANCES))
    assert ledger_rows(db, block) == []
