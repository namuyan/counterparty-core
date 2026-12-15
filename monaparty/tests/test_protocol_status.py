"""Monaparty: the node never fetches upstream's protocol_changes.json.

v11.6.0 halts block parsing and answers 503 while the protocol status is
"unknown" (never verified). With PROTOCOL_CHANGES_URL unset,
check.software_version() must record "no requirements, verified" instead.
"""

from counterpartycore.lib import config
from counterpartycore.lib.parser import check
from counterpartycore.lib.utils import protocolstatus


class FakeState:
    def current_block_index(self):
        return 4_189_197


def test_no_remote_check_records_compatible(monkeypatch):
    monkeypatch.setattr(config, "PROTOCOL_CHANGES_URL", None, raising=False)
    monkeypatch.setattr(config, "FORCE", False, raising=False)
    monkeypatch.setattr(check, "CurrentState", FakeState)
    state = protocolstatus.ProtocolStatus()
    monkeypatch.setattr(protocolstatus, "_state", state)  # restored after the test

    status = protocolstatus.evaluate(state.read(), 4_189_197)[0]
    assert status["status"] == "unknown"  # the v11.6.0 default that halts the parser

    assert check.software_version() is True

    status = protocolstatus.evaluate(state.read(), 4_189_197)[0]
    assert status["status"] == "compatible"
    assert protocolstatus.error(status) is None
    state.require_supported(4_189_197)  # does not raise
    assert protocolstatus.can_serve(4_189_197)
