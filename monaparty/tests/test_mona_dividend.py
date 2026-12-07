"""A MONA dividend is a plain MONA payment to the holders (as in v9); compose
refuses it when a holder address has an open dispenser, because that output
would be a dispense (the payer would buy from the dispenser)."""

import pytest
from counterpartycore.lib import config, exceptions, ledger
from counterpartycore.lib.ledger.currentstate import CurrentState
from counterpartycore.lib.messages import dividend

from .test_dispenser_v9 import ASSET, DISPENSERS, message, parse, setup_asset
from .test_issuance_flags import ALICE, BOB, db  # noqa: F401


def credit(db, address, asset, quantity):  # noqa: F811
    ledger.events.credit(db, address, asset, quantity, 0, action="test", event="00" * 32)


def test_mona_dividend_and_open_dispenser(db):  # noqa: F811
    setup_asset(db)
    credit(db, BOB, ASSET, 100)
    credit(db, BOB, config.XCP, 10 * config.UNIT)
    CurrentState().set_current_block_index(DISPENSERS + 1, skip_lock_time=True)

    # no dispenser: plain MONA outputs, no data
    source, outputs, data = dividend.compose(db, ALICE, 100_000, ASSET, config.BTC)
    assert source == ALICE and data is None
    assert outputs == [(BOB, 100 * 100_000)]

    # BOB opens a dispenser at the holder address: refused
    parse(db, DISPENSERS + 1, BOB, message(1, 10, 1000, 0))
    CurrentState().set_current_block_index(DISPENSERS + 2, skip_lock_time=True)
    with pytest.raises(exceptions.ComposeError, match="open dispenser"):
        dividend.compose(db, ALICE, 100_000, ASSET, config.BTC)
    # also without validation
    with pytest.raises(exceptions.ComposeError, match="open dispenser"):
        dividend.compose(db, ALICE, 100_000, ASSET, config.BTC, skip_validation=True)
    # an XMP dividend is a Monaparty message: not concerned
    credit(db, ALICE, config.XCP, 100 * config.UNIT)
    _source, outputs, data = dividend.compose(db, ALICE, 1, ASSET, config.XCP)
    assert outputs == [] and data

    # closed again: allowed
    parse(db, DISPENSERS + 2, BOB, message(1, 10, 1000, 10))
    CurrentState().set_current_block_index(DISPENSERS + 3, skip_lock_time=True)
    _source, outputs, data = dividend.compose(db, ALICE, 100_000, ASSET, config.BTC)
    assert outputs == [(BOB, 100 * 100_000)] and data is None
