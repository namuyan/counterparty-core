"""Monaparty: default listener ports (lib/config.py)."""

from counterpartycore.lib import config


def test_mainnet_default_ports():
    assert config.DEFAULT_API_PORT == 5030
    assert config.DEFAULT_RPC_PORT == 5130
    assert config.DEFAULT_ZMQ_PUBLISHER_PORT == 5031
    assert config.DEFAULT_HEALTHZ_PORT == 5032


def test_testnet_default_ports():
    assert config.DEFAULT_API_PORT_TESTNET4 == 15030
    assert config.DEFAULT_RPC_PORT_TESTNET4 == 15130
    assert config.DEFAULT_ZMQ_PUBLISHER_PORT_TESTNET4 == 15031
    assert config.DEFAULT_HEALTHZ_PORT_TESTNET4 == 15032


def test_no_clash_with_v9_node():
    # v9 counterparty-server (4000 / 14000) and counterblock (4100 / 14100)
    v9_ports = {4000, 4100, 14000, 14100}
    ours = {
        config.DEFAULT_API_PORT,
        config.DEFAULT_RPC_PORT,
        config.DEFAULT_ZMQ_PUBLISHER_PORT,
        config.DEFAULT_HEALTHZ_PORT,
        config.DEFAULT_API_PORT_TESTNET4,
        config.DEFAULT_RPC_PORT_TESTNET4,
        config.DEFAULT_ZMQ_PUBLISHER_PORT_TESTNET4,
        config.DEFAULT_HEALTHZ_PORT_TESTNET4,
    }
    assert len(ours) == 8
    assert not ours & v9_ports
