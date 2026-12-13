"""Monaparty: mempool transactions are parsed one by one on every network.

Upstream batches 100 transactions on mainnet (or waits 60 seconds), but the batch
is only checked when the next transaction arrives. Monacoin's mempool is quiet, so
a lone transaction usually got mined before it was parsed.
"""

import time

import pytest
from counterpartycore.lib import config
from counterpartycore.lib.parser import follow


@pytest.mark.parametrize("network", ["mainnet", "testnet4", "regtest"])
def test_one_transaction_is_parsed_at_once(monkeypatch, network):
    monkeypatch.setattr(config, "NETWORK_NAME", network, raising=False)
    watcher = object.__new__(follow.BlockchainWatcher)
    watcher.last_mempool_parsing_time = time.time()  # just parsed: no timeout

    watcher.mempool_block = []
    assert watcher.need_to_parse_mempool_block() is False
    watcher.mempool_block = ["rawtx"]
    assert watcher.need_to_parse_mempool_block() is True
