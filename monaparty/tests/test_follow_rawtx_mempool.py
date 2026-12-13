"""Monaparty: --mempool-from-rawtx follows the mempool with ZMQ `rawtx`.

Monacoin Core v0.20.4 has no `pubsequence`. It publishes `rawtx` (and `hashtx`) when a
transaction enters the mempool and again for every transaction of a connected block.
"""

from unittest import mock

import pytest
from counterpartycore.lib import config, exceptions
from counterpartycore.lib.parser import follow

RAWTX = "tcp://127.0.0.1:28332"
BLOCK = "tcp://127.0.0.1:28333"


def notifications(sequence):
    n = [
        {"type": "pubrawtx", "address": RAWTX},
        {"type": "pubhashtx", "address": RAWTX},
        {"type": "pubrawblock", "address": BLOCK},
    ]
    if sequence:
        n.append({"type": "pubsequence", "address": RAWTX})
    return n


@pytest.mark.parametrize(
    "no_mempool,from_rawtx,sequence,expect_no_mempool,expect_rawtx",
    [
        (False, False, False, True, False),  # no `pubsequence`: mempool off as before
        (False, True, False, False, True),  # --mempool-from-rawtx: follow with `rawtx`
        (False, True, True, False, False),  # `pubsequence` present: upstream's `sequence`
        (True, True, False, True, False),  # --no-mempool wins
    ],
)
def test_mode(monkeypatch, no_mempool, from_rawtx, sequence, expect_no_mempool, expect_rawtx):
    monkeypatch.setattr(config, "NO_MEMPOOL", no_mempool, raising=False)
    monkeypatch.setattr(config, "MEMPOOL_FROM_RAWTX", from_rawtx, raising=False)
    monkeypatch.setattr(config, "BACKEND_CONNECT", "127.0.0.1", raising=False)
    with mock.patch.object(
        follow.backend.bitcoind, "get_zmq_notifications", return_value=notifications(sequence)
    ):
        assert follow.get_zmq_notifications_addresses() == (RAWTX, BLOCK)
    assert config.NO_MEMPOOL is expect_no_mempool
    assert config.MEMPOOL_FROM_RAWTX is expect_rawtx


def make_watcher():
    watcher = object.__new__(follow.BlockchainWatcher)
    watcher.db = mock.MagicMock()
    watcher.raw_tx_cache = {}
    watcher.hash_by_sequence = {}
    watcher.mempool_block = []
    watcher.mempool_block_hashes = []
    watcher.last_mempool_parsing_time = 0
    return watcher


def deliver(watcher, tx_hash, raw, seq):
    """A `hashtx` then a `rawtx` notification with the same sequence number."""
    watcher.receive_message(b"hashtx", bytes.fromhex(tx_hash), seq)
    watcher.receive_message(b"rawtx", bytes.fromhex(raw), seq)


def seq(n):
    return n.to_bytes(4, "little")


@pytest.fixture
def rawtx_mode(monkeypatch):
    monkeypatch.setattr(config, "NO_MEMPOOL", False, raising=False)
    monkeypatch.setattr(config, "MEMPOOL_FROM_RAWTX", True, raising=False)
    monkeypatch.setattr(config, "NETWORK_NAME", "mainnet", raising=False)
    in_mempool = set()

    def rpc(method, params, no_retry=False):
        assert method == "getmempoolentry"
        assert no_retry is True
        if params[0] not in in_mempool:
            raise exceptions.BitcoindRPCError("Transaction not in mempool")
        return {}

    with (
        mock.patch.object(follow.backend.bitcoind, "rpc", side_effect=rpc) as m_rpc,
        mock.patch.object(follow.mempool, "parse_mempool_transactions", return_value=[]) as parse,
        mock.patch.object(follow, "NotSupportedTransactionsCache"),
    ):
        yield in_mempool, m_rpc, parse


def test_mempool_rawtx_is_parsed_then_its_block_rawtx_is_not(rawtx_mode):
    in_mempool, m_rpc, parse = rawtx_mode
    watcher = make_watcher()
    a = "aa" * 32
    in_mempool.add(a)

    deliver(watcher, a, "0100", seq(1))  # enters the mempool
    parse.assert_called_once_with(watcher.db, ["0100"])
    assert watcher.mempool_block == []
    assert a in watcher.raw_tx_cache

    in_mempool.discard(a)
    deliver(watcher, a, "0100", seq(2))  # again, from its block
    assert parse.call_count == 1
    assert a not in watcher.raw_tx_cache
    assert m_rpc.call_count == 1  # no RPC for the second one


def test_block_transaction_never_in_the_mempool_is_skipped(rawtx_mode):
    _in_mempool, m_rpc, parse = rawtx_mode
    watcher = make_watcher()
    b = "bb" * 32

    deliver(watcher, b, "0200", seq(1))  # only in a block (e.g. the coinbase)
    parse.assert_not_called()
    assert watcher.raw_tx_cache == {}
    assert m_rpc.call_count == 1


def test_sequence_mode_unchanged(monkeypatch):
    """Without --mempool-from-rawtx `rawtx` only fills the cache (upstream)."""
    monkeypatch.setattr(config, "NO_MEMPOOL", False, raising=False)
    monkeypatch.setattr(config, "MEMPOOL_FROM_RAWTX", False, raising=False)
    watcher = make_watcher()
    c = "cc" * 32
    with (
        mock.patch.object(follow.backend.bitcoind, "rpc") as m_rpc,
        mock.patch.object(follow.mempool, "parse_mempool_transactions") as parse,
    ):
        deliver(watcher, c, "0300", seq(1))
        assert watcher.raw_tx_cache == {c: "0300"}
        deliver(watcher, c, "0300", seq(2))
        assert watcher.raw_tx_cache == {}
        m_rpc.assert_not_called()
        parse.assert_not_called()


def test_zmq_subscribes_sequence_only_without_rawtx_mode(monkeypatch):
    for from_rawtx, subscribed in [(True, False), (False, True)]:
        monkeypatch.setattr(config, "NO_MEMPOOL", False, raising=False)
        monkeypatch.setattr(config, "MEMPOOL_FROM_RAWTX", from_rawtx, raising=False)
        watcher = object.__new__(follow.BlockchainWatcher)
        watcher.zmq_context = None
        watcher.zmq_sub_socket_sequence = None
        watcher.zmq_sub_socket_rawblock = None
        watcher.zmq_sequence_address = RAWTX
        watcher.zmq_rawblock_address = BLOCK
        with mock.patch("zmq.asyncio.Context") as ctx:
            socket = mock.MagicMock()
            ctx.return_value.socket.return_value = socket
            watcher.connect_to_zmq()
        topics = [c.args[1] for c in socket.setsockopt_string.call_args_list]
        assert ("sequence" in topics) is subscribed
        assert "rawtx" in topics
