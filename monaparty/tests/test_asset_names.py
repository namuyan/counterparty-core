"""Monaparty: no Bitcoin/Counterparty names (BTC / XCP) in what the API shows.

Ledger code uses config.BTC / config.XCP (MONA / XMP). The API docs come from
the route docstrings (/v2/routes, openapi.json), so they must not say BTC/XCP
either. Messages that v9 also wrote literally (e.g. "cannot send bitcoins")
are kept as they are.
"""

import os
import re

from counterpartycore.lib import config
from counterpartycore.lib.api import routes
from counterpartycore.lib.cli import main as cli_main
from counterpartycore.lib.cli import setup as cli_setup

LIB = os.path.join(os.path.dirname(config.__file__))
WORD = re.compile(r"\b(BTC|XCP)\b")
LITERAL = re.compile(r"[\"'](BTC|XCP)[\"']")


def test_no_quoted_asset_literals_in_lib():
    hits = []
    for base, _dirs, files in os.walk(LIB):
        for name in files:
            if not name.endswith(".py"):
                continue
            path = os.path.join(base, name)
            with open(path, encoding="utf-8") as f:
                for number, line in enumerate(f, 1):
                    if LITERAL.search(line) and not line.lstrip().startswith("#"):
                        hits.append(f"{os.path.relpath(path, LIB)}:{number}")
    # config.py defines BTC = "MONA" / XCP = "XMP" (the names are not quoted)
    assert hits == []


def test_route_docs_use_monaparty_names():
    hits = []
    for path, route in routes.ROUTES.items():
        if WORD.search(route["description"] or ""):
            hits.append(f"{path}: description")
        for arg in route["args"]:
            if WORD.search(arg.get("description") or ""):
                hits.append(f"{path}: {arg['name']}")
    assert hits == []


def test_burn_doc_has_monaparty_burn_period():
    description = routes.ROUTES["/v2/addresses/<address>/compose/burn"]["description"]
    assert str(config.BURN_START_MAINNET) in description
    assert str(config.BURN_END_MAINNET) in description


def test_default_cookie_file_is_monacoin():
    for names, options in cli_main.CONFIG_ARGS:
        if "--backend-cookie-file" in names:
            assert options["default"] == os.path.expanduser("~/.monacoin/.cookie")
            return
    raise AssertionError("--backend-cookie-file not found")


def test_setup_reads_monacoin_conf_main_section(tmp_path, monkeypatch):
    monkeypatch.setattr(cli_setup.platform, "system", lambda: "Linux")
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".monacoin").mkdir()
    (tmp_path / ".monacoin" / "monacoin.conf").write_text(
        "server=1\n"
        "rpcuser=user\n"
        "rpcpassword=secret\n"
        "[main]\n"
        "rpcport=9402\n"
        "[test]\n"
        "rpcport=19402\n"
        "[regtest]\n"
        "rpcport=19443\n"
        "rpcpassword=other\n",
        encoding="utf-8",
    )
    assert cli_setup.extract_bitcoincore_config() == {
        "backend-user": "user",
        "backend-password": "secret",
        "backend-port": "9402",
    }


def test_setup_without_monacoin_conf(tmp_path, monkeypatch):
    monkeypatch.setattr(cli_setup.platform, "system", lambda: "Linux")
    monkeypatch.setenv("HOME", str(tmp_path))
    assert cli_setup.extract_bitcoincore_config() == {}
