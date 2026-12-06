"""Message and transaction formats accepted exactly as Monaparty v9 accepts them.

Each case is an unconditional upstream change, kept behind a frozen Monaparty
gate so that v11 decides like v9:

- ``destroy_variable_tag``: a destroy is exactly 24 bytes (``>QQ8s``).
- ``mpma_memo_utf8_required``: a non-UTF-8 string memo leaves an mpma valid.
- ``sighash_flag_check``: the SIGHASH flag of the first input is not checked.
"""

import struct

import pytest
from bitstring import BitArray, ConstBitStream
from counterpartycore.lib import config, exceptions, ledger
from counterpartycore.lib.messages import destroy
from counterpartycore.lib.messages.versions import mpma
from counterpartycore.lib.parser import gettxinfo, protocol
from counterpartycore.lib.utils import address, mpmaencoding

from .test_issuance_flags import ALICE, BOB, db, give_xmp, make_tx  # noqa: F401
from .test_sweep import ledger_rows, mainnet_addresses

DESTROY = 2145000  # destroy_reactivated / mpma_sends (mainnet)
XMP_ID = 1


def enable(monkeypatch, name):
    real = protocol.enabled
    monkeypatch.setattr(
        protocol,
        "enabled",
        lambda change, block_index=None: change == name or real(change, block_index),
    )


# --- destroy ------------------------------------------------------------------


def destroy_message(quantity, tag):
    return struct.pack(">QQ", XMP_ID, quantity) + tag


@pytest.mark.parametrize(
    "tag,valid",
    [
        (b"\x00" * 8, True),
        (b"\x01\x02\x03\x04\x05\x06\x07\x08", True),
        (b"", False),  # 16 bytes: upstream's empty tag
        (b"bugs!", False),
        (b"\x00" * 9, False),
        (b"a much longer upstream tag", False),
    ],
)
def test_destroy_length(db, tag, valid):  # noqa: F811
    mainnet_addresses()
    give_xmp(db, ALICE, 10 * config.UNIT, DESTROY)
    tx = make_tx(db, DESTROY + 1, ALICE)
    destroy.parse(db, tx, destroy_message(100, tag))
    rows = ledger_rows(db, DESTROY + 1)
    if valid:
        assert rows == [("debits", ALICE, config.XCP, 100)]
    else:
        assert rows == []
    assert ledger.balances.get_balance(db, ALICE, config.XCP) == 10 * config.UNIT - (
        100 if valid else 0
    )


@pytest.mark.parametrize("tag", [b"", b"x", b"\x00" * 9])
def test_destroy_unpack_rejects_other_lengths(tag):
    with pytest.raises(exceptions.UnpackError):
        destroy.unpack(None, destroy_message(5, tag), block_index=DESTROY)


def test_destroy_compose_tag(db):  # noqa: F811
    mainnet_addresses()
    give_xmp(db, ALICE, 10 * config.UNIT, DESTROY)
    make_tx(db, DESTROY + 1, ALICE)
    _source, _destinations, data = destroy.compose(db, ALICE, config.XCP, 100, "0a0b")
    assert data[1:] == destroy_message(100, b"\x0a\x0b" + b"\x00" * 6)
    for bad in ("bugs!", "00" * 9):
        with pytest.raises(exceptions.ComposeError):
            destroy.compose(db, ALICE, config.XCP, 100, bad)


def test_destroy_upstream_when_enabled(db, monkeypatch):  # noqa: F811
    enable(monkeypatch, "destroy_variable_tag")
    mainnet_addresses()
    give_xmp(db, ALICE, 10 * config.UNIT, DESTROY)
    tx = make_tx(db, DESTROY + 1, ALICE)
    destroy.parse(db, tx, destroy_message(100, b"bugs!"))
    assert ledger_rows(db, DESTROY + 1) == [("debits", ALICE, config.XCP, 100)]


# --- mpma memo ----------------------------------------------------------------


def memo_stream(memo, is_hex):
    bits = BitArray("0b1")
    bits.append("0b1" if is_hex else "0b0")
    bits.append(f"uint:6={len(memo)}")
    bits.append(BitArray(bytes=memo))
    return ConstBitStream(bits)


def test_decode_memo():
    assert mpmaencoding._decode_memo(memo_stream(b"hi", False), DESTROY) == ("hi", False)
    assert mpmaencoding._decode_memo(memo_stream(b"\xff\xfe", True), DESTROY) == (
        b"\xff\xfe",
        True,
    )
    # v9 keeps the raw bytes of a string memo that is not UTF-8
    assert mpmaencoding._decode_memo(memo_stream(b"\xff\xfe", False), DESTROY) == (
        b"\xff\xfe",
        False,
    )


def test_decode_memo_upstream_when_enabled(monkeypatch):
    enable(monkeypatch, "mpma_memo_utf8_required")
    with pytest.raises(UnicodeDecodeError):
        mpmaencoding._decode_memo(memo_stream(b"\xff\xfe", False), DESTROY)


def test_mpma_with_non_utf8_memo_is_valid(db):  # noqa: F811
    mainnet_addresses()
    carol = address.unpack_legacy(bytes([50]) + b"\x11" * 20)
    give_xmp(db, ALICE, 10 * config.UNIT, DESTROY)
    tx = make_tx(db, DESTROY + 1, ALICE)
    data = mpmaencoding._encode_mpma_send(
        db,
        [(config.XCP, BOB, 10), (config.XCP, carol, 20)],
        memo="ab",
        memo_is_hex=False,
        block_index=DESTROY + 1,
    )
    bits = BitArray(bytes=data)
    assert bits.replace(BitArray(bytes=b"ab"), BitArray(bytes=b"\xff\xfe"), count=1) == 1
    mpma.parse(db, tx, bits.bytes)
    rows = ledger_rows(db, DESTROY + 1)
    assert sorted(rows) == sorted(
        [
            ("credits", BOB, config.XCP, 10),
            ("credits", carol, config.XCP, 20),
            ("debits", ALICE, config.XCP, 30),
        ]
    )


# --- SIGHASH flag ---------------------------------------------------------------


def unsigned_tx(script_sig=b"\x51"):
    # first input without any DER signature: upstream cannot determine the flag
    return {"tx_id": "00" * 32, "vin": [{"script_sig": script_sig}], "segwit": False}


def test_sighash_not_checked():
    gettxinfo.check_signatures_sighash_flag(unsigned_tx(), DESTROY)


def test_sighash_checked_when_enabled(monkeypatch):
    enable(monkeypatch, "sighash_flag_check")
    with pytest.raises(gettxinfo.SighashFlagError):
        gettxinfo.check_signatures_sighash_flag(unsigned_tx(), DESTROY)
