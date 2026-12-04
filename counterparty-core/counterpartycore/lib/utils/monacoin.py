"""Monacoin chain parameters for the Python Bitcoin libraries (Monaparty).

python-bitcoinlib (`bitcoin`) and bitcoin-utils (`bitcoinutils`) only know the
Bitcoin networks. Monaparty patches their parameters with the Monacoin values
(Monacoin Core v0.20.4 `src/chainparams.cpp`, `src/chainparamsbase.cpp`):

| network | P2PKH | P2SH (SCRIPT_ADDRESS2) | WIF | HRP   | magic    | P2P   | RPC   |
|---------|-------|------------------------|-----|-------|----------|-------|-------|
| mainnet | 50    | 55                     | 176 | mona  | fbc0b6db | 9401  | 9402  |
| testnet | 111   | 117                    | 239 | tmona | fdd2c8f1 | 19403 | 19402 |
| regtest | 111   | 117                    | 239 | rmona | fabfb5da | 20444 | 19443 |

The Rust side has the same table in counterparty-rs/src/monacoin.rs.
"""

import bitcoin
import bitcoin.core
from bitcoinutils import constants as bitcoinutils_constants

MONACOIN_PARAMS = {
    "mainnet": {
        "p2pkh": 50,
        "p2sh": 55,
        "wif": 176,
        "hrp": "mona",
        "magic": b"\xfb\xc0\xb6\xdb",
        "p2p_port": 9401,
        "rpc_port": 9402,
    },
    "testnet": {
        "p2pkh": 111,
        "p2sh": 117,
        "wif": 239,
        "hrp": "tmona",
        "magic": b"\xfd\xd2\xc8\xf1",
        "p2p_port": 19403,
        "rpc_port": 19402,
    },
    "regtest": {
        "p2pkh": 111,
        "p2sh": 117,
        "wif": 239,
        "hrp": "rmona",
        "magic": b"\xfa\xbf\xb5\xda",
        "p2p_port": 20444,
        "rpc_port": 19443,
    },
}

# bitcoin-utils network name -> Monacoin parameters
BITCOINUTILS_NETWORKS = {
    "mainnet": "mainnet",
    "testnet": "testnet",
    "signet": "testnet",
    "regtest": "regtest",
}


def bitcoinlib_network(network_name):
    """python-bitcoinlib / bitcoin-utils network name for a config.NETWORK_NAME."""
    if network_name.startswith("testnet") or network_name == "signet":
        return "testnet"
    if network_name == "regtest":
        return "regtest"
    return "mainnet"


def patch_bitcoinutils():
    """Replace the bitcoin-utils prefixes with Monacoin's (in place, idempotent)."""
    for name, net in BITCOINUTILS_NETWORKS.items():
        p = MONACOIN_PARAMS[net]
        bitcoinutils_constants.NETWORK_P2PKH_PREFIXES[name] = bytes([p["p2pkh"]])
        bitcoinutils_constants.NETWORK_P2SH_PREFIXES[name] = bytes([p["p2sh"]])
        bitcoinutils_constants.NETWORK_WIF_PREFIXES[name] = bytes([p["wif"]])
        bitcoinutils_constants.NETWORK_SEGWIT_PREFIXES[name] = p["hrp"]
        bitcoinutils_constants.NETWORK_DEFAULT_PORTS[name] = p["rpc_port"]


def select_bitcoinlib_params(network):
    """`bitcoin.SelectParams(network)` followed by the Monacoin values.

    `network` is 'mainnet', 'testnet' or 'regtest'. python-bitcoinlib reads
    `bitcoin.params` at call time (CBech32Data, CBitcoinAddress), so the
    selected params object is patched.
    """
    bitcoin.SelectParams(network)
    p = MONACOIN_PARAMS[network]
    params = bitcoin.params
    params.MESSAGE_START = p["magic"]
    params.DEFAULT_PORT = p["p2p_port"]
    params.RPC_PORT = p["rpc_port"]
    params.BASE58_PREFIXES = {
        "PUBKEY_ADDR": p["p2pkh"],
        "SCRIPT_ADDR": p["p2sh"],
        "SECRET_KEY": p["wif"],
    }
    params.BECH32_HRP = p["hrp"]
    return params


patch_bitcoinutils()
