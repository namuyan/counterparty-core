#!/usr/bin/env python3
"""Write the Monaparty checkpoints into lib/messages/data/checkpoints.py.

CHECKPOINTS_MAINNET and CHECKPOINTS_TESTNET4 (Monaparty testnet = Monacoin
testnet4) and their CONSENSUS_HASH_VERSION_* are replaced with the values in
monaparty/checkpoints/{mainnet,testnet}.json (ledger_hash / txlist_hash of the
v9 ledger, made by namuyan/monapa-analysis-chain 16_make_checkpoints.py).
messages_hash is not used: it depends on the Python version of the v9 node.
Other networks are left as upstream. The upstream file is kept in
monaparty/upstream/checkpoints.v11.5.0.py.

Usage: gen_checkpoints.py [--check]
"""

import json
import os
import re
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
OUT = os.path.join(
    ROOT, "counterparty-core", "counterpartycore", "lib", "messages", "data", "checkpoints.py"
)
NETS = {"MAINNET": "mainnet", "TESTNET4": "testnet"}


def render(name, data):
    lines = [f"CONSENSUS_HASH_VERSION_{name} = {data['consensus_hash_version']}"]
    lines.append(f"# Monaparty {NETS[name]}: {data['count']} checkpoints, {data['range'][0]}-{data['range'][1]}")
    lines.append(f"# from {data['source']}")
    lines.append(f"CHECKPOINTS_{name} = {{")
    for height in sorted(data["checkpoints"], key=int):
        cp = data["checkpoints"][height]
        key = f"config.BLOCK_FIRST_{name}" if int(height) == data["range"][0] else height
        lines.append(f"    {key}: {{")
        lines.append(f'        "ledger_hash": "{cp["ledger_hash"]}",')
        lines.append(f'        "txlist_hash": "{cp["txlist_hash"]}",')
        lines.append("    },")
    lines.append("}")
    return "\n".join(lines) + "\n"


def main():
    with open(OUT, encoding="utf-8") as f:
        old = f.read()
    new = old
    for name, net in NETS.items():
        with open(os.path.join(ROOT, "monaparty", "checkpoints", f"{net}.json"), encoding="utf-8") as f:
            data = json.load(f)
        pattern = re.compile(
            rf"(# Monaparty {net}:.*?\n# from .*?\n)?CONSENSUS_HASH_VERSION_{name} = \d+\n(# Monaparty.*?\n# from .*?\n)?CHECKPOINTS_{name} = \{{\n.*?\n\}}\n",
            re.S,
        )
        if not pattern.search(new):
            raise SystemExit(f"CHECKPOINTS_{name} not found")
        new = pattern.sub(lambda _m, n=name, d=data: render(n, d), new, count=1)
    if "--check" in sys.argv:
        if new != old:
            print("out of date:", OUT)
            sys.exit(1)
        print("up to date")
        return
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(new)
    print("written", OUT)


if __name__ == "__main__":
    main()
