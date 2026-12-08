"""Electrs (Esplora) backend on Monaparty: the Esplora adapter of monapablock
(`--electrs-url http://127.0.0.1:<port>/esplora`) in the shape it returns,
the address check before the address goes into the URL, and the failover."""

import flask
import pytest
import requests
from bitcoinutils.keys import PrivateKey
from counterpartycore.lib import config, exceptions
from counterpartycore.lib.api import apiserver
from counterpartycore.lib.backend import electrs
from counterpartycore.lib.utils import helpers, monacoin

from .test_sweep import mainnet_addresses

BASE = "http://127.0.0.1:4100/esplora"


class FakeResponse:
    def __init__(self, status, body):
        self.status_code = status
        self._body = body
        self.text = body if isinstance(body, str) else ""

    def json(self):
        if isinstance(self._body, str):
            raise ValueError("not JSON")
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError(f"HTTP {self.status_code}")


class Calls(list):
    routes: dict


@pytest.fixture
def calls(monkeypatch):
    """requests.get answers from `calls.routes` (url -> FakeResponse) and records the URLs."""
    log = Calls()
    log.routes = {}

    def get(url, timeout=None):
        log.append(url)
        if url not in log.routes:
            raise requests.exceptions.ConnectionError(f"no route {url}")
        return log.routes[url]

    monkeypatch.setattr(electrs.requests, "get", get)
    monkeypatch.setattr(config, "ELECTRS_URLS", [BASE + "/"], raising=False)
    return log


@pytest.fixture
def mainnet():
    mainnet_addresses()
    monacoin.patch_bitcoinutils()
    helpers.setup_bitcoinutils("mainnet")
    key = PrivateKey(secret_exponent=0x4D4F4E41504152545921)
    return key.get_public_key()


def status(height=150):
    return {"confirmed": True, "block_height": height, "block_hash": "00" * 32, "block_time": 1}


@pytest.mark.parametrize(
    "bad",
    ["../../ipfs/x", "M" * 10, "MAbc?x=1", "MAbc/utxo", "MAbc#x", "", None, "a" * 101, "1_2_3"],
)
def test_check_address_rejects(bad):
    with pytest.raises(exceptions.AddressError):
        electrs.check_address(bad)


def test_rejected_address_is_not_sent(calls):
    with pytest.raises(exceptions.AddressError):
        electrs.get_utxos("../../v2/addresses")
    assert calls == []


def test_not_configured(monkeypatch):
    monkeypatch.setattr(config, "ELECTRS_URLS", None, raising=False)
    with pytest.raises(exceptions.ElectrsError, match="--electrs-url"):
        electrs.get_history("MJTvLiDj9vLyLfu2nVLNnTUYjXQaS1Ma5a")


def test_utxos_monapablock_shape(calls, mainnet):
    address = mainnet.get_address().to_string()
    assert address.startswith("M")
    calls.routes[f"{BASE}/address/{address}/utxo"] = FakeResponse(
        200,
        [
            {"txid": "aa" * 32, "vout": 0, "status": status(), "value": 100000000},
            {"txid": "bb" * 32, "vout": 2, "status": {"confirmed": False}, "value": 54600},
        ],
    )
    # the trailing "/" of the URL is not doubled
    utxos = electrs.get_utxos(address)
    assert calls == [f"{BASE}/address/{address}/utxo"]
    assert [(u["txid"], u["vout"], u["amount"]) for u in utxos] == [("aa" * 32, 0, 1.0)]
    assert len(electrs.get_utxos(address, unconfirmed=True)) == 2
    assert electrs.get_utxos(address, unspent_tx_hash="bb" * 32) == []
    assert electrs.list_unspent(address, False) == [
        {"txid": "aa" * 32, "vout": 0, "value": 100000000, "amount": 1.0}
    ]
    both = electrs.get_utxos_by_addresses(f"{address},{address}")
    assert [u["address"] for u in both] == [address, address]


def test_refused_request_no_failover(calls, monkeypatch, mainnet):
    monkeypatch.setattr(config, "ELECTRS_URLS", [BASE, "http://127.0.0.1:9999/esplora"])
    address = mainnet.get_address().to_string()
    calls.routes[f"{BASE}/address/{address}/txs"] = FakeResponse(400, "Invalid address")
    with pytest.raises(exceptions.ElectrsError, match="HTTP 400.*Invalid address"):
        electrs.get_history(address)
    assert len(calls) == 1  # the second backend is not asked


def test_failover(calls, monkeypatch, mainnet):
    second = "http://127.0.0.1:9999/esplora"
    monkeypatch.setattr(config, "ELECTRS_URLS", [BASE, second])
    address = mainnet.get_address().to_string()
    calls.routes[f"{BASE}/address/{address}/txs"] = FakeResponse(503, "addrindex is behind")
    calls.routes[f"{second}/address/{address}/txs"] = FakeResponse(200, [])
    assert electrs.get_history(address) == []
    assert len(calls) == 2
    # not JSON (a proxy's error page) counts as a failure too
    calls.routes[f"{second}/address/{address}/txs"] = FakeResponse(200, "<html>")
    with pytest.raises(exceptions.ElectrsError, match="All Electrs backends failed"):
        electrs.get_history(address)


def esplora_tx(vin, vout=()):
    return {"txid": "cc" * 32, "vin": vin, "vout": list(vout), "status": status()}


def test_pubkey_p2pkh_scriptsig(calls, mainnet):
    """monapablock writes scriptsig_asm in the rust-bitcoin style (OP_PUSHBYTES_n)."""
    pub = mainnet.to_hex(compressed=True)
    address = mainnet.get_address(compressed=True).to_string()
    sig = "30" * 71
    tx = esplora_tx(
        [
            {
                "txid": "dd" * 32,
                "vout": 0,
                "scriptsig": "",
                "scriptsig_asm": f"OP_PUSHBYTES_72 {sig} OP_PUSHBYTES_33 {pub}",
                "is_coinbase": False,
            }
        ]
    )
    calls.routes[f"{BASE}/address/{address}/txs"] = FakeResponse(200, [tx])
    assert electrs.pubkeyhash_to_pubkey(address) == pub


def test_pubkey_p2wpkh_witness(calls, mainnet):
    pub = mainnet.to_hex(compressed=True)
    address = mainnet.get_segwit_address().to_string()
    assert address.startswith("mona1")
    tx = esplora_tx(
        [
            {
                "txid": "dd" * 32,
                "vout": 1,
                "scriptsig": "",
                "scriptsig_asm": "",
                "witness": ["30" * 71, pub],
                "is_coinbase": False,
            }
        ]
    )
    calls.routes[f"{BASE}/address/{address}/txs"] = FakeResponse(200, [tx])
    assert electrs.pubkeyhash_to_pubkey(address) == pub


def test_pubkey_unknown(calls, mainnet):
    address = mainnet.get_address().to_string()
    coinbase = esplora_tx(
        [{"txid": "00" * 32, "vout": 4294967295, "scriptsig_asm": "", "is_coinbase": True}],
        [{"scriptpubkey_asm": "OP_DUP OP_HASH160 OP_PUSHBYTES_20 " + "11" * 20}],
    )
    calls.routes[f"{BASE}/address/{address}/txs"] = FakeResponse(200, [coinbase])
    assert electrs.pubkeyhash_to_pubkey(address) is None


@pytest.mark.parametrize(
    "path,cachable",
    [
        ("/v2/bitcoin/addresses/MAbc/utxos", False),
        ("/v2/bitcoin/addresses/MAbc/transactions", False),
        ("/v2/bitcoin/addresses/MAbc/pubkey", False),
        ("/v2/bitcoin/transactions/" + "aa" * 32, False),
        ("/v2/addresses/MAbc/balances", True),
    ],
)
def test_bitcoin_routes_not_cached(monkeypatch, path, cachable):
    """/v2/bitcoin/... comes from monacoind and the Esplora adapter, which do not
    follow the core's blocks: a per-block cache kept stale UTXOs (regtest)."""
    monkeypatch.setattr(config, "DISABLE_API_CACHE", False, raising=False)
    with flask.Flask(__name__).test_request_context(path):
        assert apiserver.is_cachable(path, None, []) is cachable
