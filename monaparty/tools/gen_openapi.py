#!/usr/bin/env python3
"""Regenerate openapi.json from a Monacoin Core regtest (Monaparty).

Runs upstream's ``test/integrations/regtest/genapidoc.py`` unchanged, with
the Monaparty differences patched in from here:

- the database is ``monaparty.regtest.db`` and the node is reached by JSON-RPC
  (no ``bitcoin-cli``);
- examples whose fixture is missing (fair minting, UTXO, pools, mempool: frozen
  or unavailable on Monaparty) are left out instead of failing, and so are
  examples whose request does not answer 200; both are listed at the end;
- ``$ADDRESS_1`` is the burner with the most transactions, the asset groups
  get ``$ASSET_GROUP_1`` / ``$ASSET_GROUP_OWNER``, and the upstream example
  asset names (XCPTEST, MYASSET...) stand for an asset of ``$ADDRESS_1``;
- events never emitted on Monaparty and the attach/detach unpack samples are
  dropped; MONA/XMP replace BTC/XCP in the fixture queries;
- the title, servers and root example are Monaparty's, and Monacoin regtest
  addresses (m/n, rmona1) are converted to mainnet (M, mona1) before the
  hashes are replaced with placeholders, as upstream does.

Prepare the database with ``monaparty/tools/regtest_scenario.py --reset`` (a
fresh chain keeps the examples small), keep the regtest core running, then:

  # in the image (same package as the running core), from the repository root
  docker run --rm --network host -v "$PWD:/repo" -w /repo \\
      -v /srv/data/monaparty-v11/regtest:/data --entrypoint python3 monaparty-core:dev \\
      monaparty/tools/gen_openapi.py --data-dir /data --rpc-password '<p>'

  # or with the package installed locally
  python3 monaparty/tools/gen_openapi.py --data-dir /srv/data/monaparty-v11/regtest ...

Then check the result with ``monaparty/tools/sync_openapi_text.py --check``.
"""

import argparse
import base64
import importlib.util
import json
import os
import re
import sys
import types
import urllib.error
import urllib.request

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
GENAPIDOC = os.path.join(
    ROOT, "counterparty-core", "counterpartycore", "test", "integrations", "regtest", "genapidoc.py"
)
MISSING = "$MISSING_FIXTURE"

MONAPARTY_INTRO = """\
**Monaparty.** This is the API of the Monaparty core, a fork of Counterparty Core \
(v11) on Monacoin. Read Monacoin / MONA for Bitcoin / BTC and XMP for XCP \
everywhere below; the route names (`/v2/bitcoin/...`), the response headers and \
the field names keep the upstream spelling for compatibility. Fair minting, \
UTXO attach/detach, pools, the dispense message and the other upstream \
features that Monaparty has not activated are refused by compose. Monacoin Core \
v0.20.4 has no `pubsequence` ZeroMQ notification, so the core runs without \
mempool parsing and the mempool routes return nothing. Monaparty adds the asset \
groups (`/v2/assetgroups`, XMPIP-0020).

"""

# upstream example asset names in the docstrings -> an asset of $ADDRESS_1
# (longest first: the replacements are plain substring replacements)
EXAMPLE_ASSET_ALIASES = ["MYASSETA", "XCPTEST", "MYASSET"]

# message types of the unpack samples (upstream list minus attach/detach)
UNPACK_SAMPLES = {
    "broadcast": "BROADCAST",
    "btcpay": "BTC_PAY",
    "cancel": "CANCEL_ORDER",
    "destroy": "ASSET_DESTRUCTION",
    "dispenser": "OPEN_DISPENSER",
    "dispense": "DISPENSE",
    "dividend": "ASSET_DIVIDEND",
    "issuance": "ASSET_CREATION",
    "order": "OPEN_ORDER",
    "enhanced_send": "ENHANCED_SEND",
    "mpma_send": "MPMA_SEND",
    "sweep": "SWEEP",
}

SKIPPED = []


# --------------------------------------------------------------------------
# JSON-RPC in place of `bitcoin-cli` (genapidoc uses sh.bitcoin_cli)


class Rpc:
    def __init__(self, url, user, password):
        self.url = url
        self.auth = base64.b64encode(f"{user}:{password}".encode()).decode()

    def __call__(self, method, *params):
        body = json.dumps({"jsonrpc": "1.0", "id": "doc", "method": method, "params": params})
        request = urllib.request.Request(  # noqa: S310
            self.url,
            data=body.encode(),
            headers={"Content-Type": "application/json", "Authorization": f"Basic {self.auth}"},
        )
        try:
            with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310  # nosec B310
                result = json.loads(response.read())
        except urllib.error.HTTPError as e:
            # Monacoin Core answers RPC errors with HTTP 500 and a JSON body
            try:
                result = json.loads(e.read())
            except ValueError:
                raise RuntimeError(f"{method}: HTTP {e.code}") from e
        if result.get("error"):
            raise RuntimeError(f"{method}: {result['error']}")
        return result["result"]


def make_sh_stub(rpc):
    def cli(*args):
        args = [str(a) for a in args if not str(a).startswith("-")]
        method, params = args[0], []
        for value in args[1:]:
            try:
                params.append(json.loads(value))
            except ValueError:
                params.append(value)
        if MISSING in params:
            # a fixture the chain does not have (e.g. no UTXO of $ADDRESS_1 left
            # after several runs): the routes that use it get no example
            return MISSING
        result = rpc(method, *params)
        if method == "listunspent" and not result:
            result = [{"txid": MISSING, "vout": 0}]
        return result if isinstance(result, str) else json.dumps(result)

    class Baked:
        def bake(self, *_args, **_kwargs):
            return cli

    module = types.ModuleType("sh")
    module.bitcoin_cli = Baked()
    return module


# --------------------------------------------------------------------------
# database proxy: no row -> MISSING, MONA/XMP, $ADDRESS_1 = the busiest burner


class NullRow(dict):
    def __getitem__(self, key):
        return MISSING


BURNERS_SQL = "SELECT source FROM burns ORDER BY source"


class CursorProxy:
    def __init__(self, db, cursor):
        self.db = db
        self.cursor = cursor
        self.rows = None

    def execute(self, sql, *args):
        sql = sql.replace("('BTC', 'XCP')", "('MONA', 'XMP')")
        if sql.strip() == BURNERS_SQL:
            self.rows = busiest_burners(self.db)
            return self
        self.rows = None
        self.cursor.execute(sql, *args)
        return self

    def fetchone(self):
        if self.rows is not None:
            return self.rows.pop(0) if self.rows else NullRow()
        row = self.cursor.fetchone()
        return NullRow() if row is None else row

    def fetchall(self):
        if self.rows is not None:
            rows, self.rows = self.rows, []
            return rows
        return self.cursor.fetchall()


class DBProxy:
    def __init__(self, db):
        self.db = db

    def cursor(self):
        return CursorProxy(self.db, self.db.cursor())


def busiest_burners(db):
    burners = sorted({row["source"] for row in db.cursor().execute("SELECT source FROM burns")})
    counts = {}
    for row in db.cursor().execute("SELECT source FROM transactions"):
        counts[row["source"]] = counts.get(row["source"], 0) + 1
    burners.sort(key=lambda a: (-counts.get(a, 0), a))
    return [{"source": a} for a in burners]


# --------------------------------------------------------------------------


def load_genapidoc():
    spec = importlib.util.spec_from_file_location("genapidoc", GENAPIDOC)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def has_placeholder(value):
    return isinstance(value, str) and "$" in value


def patch(g, db, rpc, api_root):
    g.API_ROOT = api_root
    g.USE_API_CACHE = False
    g.API_CACHE = {}

    original_fixtures = g.generate_regtest_fixtures

    def generate_regtest_fixtures(_db):
        fixtures = original_fixtures(DBProxy(db))
        address = fixtures.get("$ADDRESS_1")
        # asset groups (Monaparty)
        group = (
            db.cursor()
            .execute(
                "SELECT asset_group, owner FROM assetgroups WHERE status = 'valid' ORDER BY rowid DESC LIMIT 1"
            )
            .fetchone()
        )
        fixtures["$ASSET_GROUP_1"] = group["asset_group"] if group else MISSING
        fixtures["$ASSET_GROUP_OWNER"] = group["owner"] if group else MISSING
        # upstream literal example assets -> a named asset issued by $ADDRESS_1
        mine = [
            row["asset"]
            for row in db.cursor().execute(
                "SELECT asset, issuer, asset_longname FROM issuances WHERE status = 'valid' ORDER BY rowid"
            )
            if row["issuer"] == address
            and not row["asset"].startswith("A")
            and not row["asset_longname"]
        ]
        main_asset = mine[0] if mine else MISSING
        for alias in EXAMPLE_ASSET_ALIASES:
            fixtures[alias] = main_asset
        # upstream numbers its fixtures after its own scenario; give the same
        # roles to the Monaparty scenario: the asset with sends, dividends and
        # a subasset, and an address that received it
        receiver = next(
            (
                row["destination"]
                for row in db.cursor().execute(
                    "SELECT asset, destination FROM sends WHERE status = 'valid' ORDER BY rowid"
                )
                if row["asset"] == main_asset and row["destination"] != address
            ),
            MISSING,
        )
        fixtures.update(
            {
                "$ASSET_5": main_asset,
                "$ASSET_7": main_asset,
                "$ADDRESS_5": receiver,
                "$ADDRESS_9": address,
            }
        )
        # the Electrs routes (/v2/bitcoin/addresses/...utxos) use $ADDRESS_7 and
        # $ADDRESS_8, which a Monaparty scenario does not have (3 burners)
        for key, value in (("$ADDRESS_7", address), ("$ADDRESS_8", receiver)):
            if fixtures.get(key) in (None, MISSING):
                fixtures[key] = value
        if fixtures.get("$LAST_MEMPOOL_TX_HASH") == MISSING:
            # no mempool on Monaparty: decode a mined transaction instead
            fixtures["$LAST_MEMPOOL_TX_HASH"] = fixtures["$LAST_TX_HASH"]
        missing = sorted(k for k, v in fixtures.items() if v == MISSING or has_placeholder(str(v)))
        if missing:
            print(f"fixtures not available on this chain: {', '.join(missing)}")
        return fixtures

    g.generate_regtest_fixtures = generate_regtest_fixtures

    original_get_example_output = g.get_example_output

    def get_example_output(path, args, add_verbose=True):
        if has_placeholder(path) or any(has_placeholder(str(v)) for v in args.values()):
            SKIPPED.append((path, "fixture missing"))
            return None, 0
        if "/compose/" in path and "estimatexcpfees" not in path:
            # several examples spend the same UTXOs of $ADDRESS_1
            args["disable_utxo_locks"] = True
        saved = dict(args)  # the call below takes the path keys out of args
        output, status = original_get_example_output(path, args, add_verbose=add_verbose)
        if status != 200 and path.endswith("/compose/burn") and "may be burned" in str(output):
            # $ADDRESS_1 has burned already
            output, status = original_get_example_output(
                path, dict(saved, overburn=True), add_verbose=add_verbose
            )
        if status != 200:
            SKIPPED.append((path, f"HTTP {status}: {str((output or {}).get('error'))[:100]}"))
            return None, status
        return output, status

    g.get_example_output = get_example_output

    original_gen_paths = g.gen_paths

    def gen_paths(_db):
        paths = original_gen_paths(DBProxy(db))
        for operation in paths.values():
            content = operation["get"]["responses"]["200"].get("content")
            if content and content["application/json"].get("example") is None:
                del operation["get"]["responses"]["200"]["content"]
            # a parameter whose example is a fixture the chain does not have
            # ($MISSING_FIXTURE, $ADDRESS_6...) gets no example
            for param in operation["get"].get("parameters", []):
                if has_placeholder(str(param.get("example", ""))):
                    del param["example"]
        return paths

    g.gen_paths = gen_paths

    # events: only those that happen on Monaparty
    emitted = {row["event"] for row in db.cursor().execute("SELECT DISTINCT event FROM messages")}
    event_list = []
    for group in g.EVENT_LIST:
        events = [e for e in group["events"] if e in emitted]
        if events:
            event_list.append({"group": group["group"], "events": events})
    g.EVENT_LIST[:] = event_list

    def gen_unpack_doc(_db):
        samples = {}
        for name, event in UNPACK_SAMPLES.items():
            tx_hash = g.get_event_tx_hash(DBProxy(db), event)
            if tx_hash != MISSING:
                samples[name] = tx_hash
        md = f"\nThere are {len(samples)} types of transactions:\n\n"
        md += "\n".join(f"- `{name}`" for name in samples)
        md += "\n\nHere is sample API output for each of these transactions:\n"
        for name, tx_hash in samples.items():
            output, _status = original_get_example_output(
                f"/v2/transactions/{tx_hash}", {"verbose": "true"}, add_verbose=False
            )
            md += f"\n**{name.capitalize()}**\n\n```\n{json.dumps(output, indent=4)}\n```\n"
        return md

    g.gen_unpack_doc = gen_unpack_doc

    def gen_root_path():
        output, _status = original_get_example_output("/v2/", {}, add_verbose=False)
        result = output["result"]
        result.update(
            {
                "network": "mainnet",
                "backend_height": 3021833,
                "counterparty_height": 3021833,
                "ledger_state": "Following",
            }
        )
        for key in ("routes", "openapi"):
            if isinstance(result.get(key), str):
                result[key] = result[key].replace(api_root.rstrip("/"), "http://localhost:5030")
        root = g._upstream_gen_root_path()
        root["get"]["responses"]["200"]["content"]["application/json"]["example"] = output
        return root

    g._upstream_gen_root_path = g.gen_root_path
    g.gen_root_path = gen_root_path


HASH_RE = re.compile(r"(?<![0-9a-f])[0-9a-f]{64}(?![0-9a-f])")


def convert_hashes(content, g):
    """Upstream's convert_hashes_to_placeholder, but only whole 64-hex strings:
    upstream's pattern also matched inside longer hex (public keys, raw
    transactions, data), leaving e.g. a pubkey as "0000...0dab"."""
    hashes = sorted(set(HASH_RE.findall(content)))
    mapping = {h: g.generate_placeholder_hash(i) for i, h in enumerate(hashes, start=1)}
    return HASH_RE.sub(lambda m: mapping[m.group(0)], content), len(hashes)


def to_mainnet(content, g, addresses):
    """Monacoin regtest addresses -> mainnet, then hash placeholders."""
    count = 0
    addresses = [a for a in addresses if a and re.match(r"^(rmona1|[mn2])", a)]
    for address in sorted(addresses, key=len, reverse=True):
        if address in content:
            mainnet = g.regtest_to_mainnet_address(address)
            if mainnet == address:
                raise AssertionError(f"could not convert {address} to mainnet")
            content = content.replace(address, mainnet)
            count += 1
    # any other regtest address that reached the doc (e.g. from the node)
    for pattern in (r"\brmona1[02-9ac-hj-np-z]{8,87}\b", r"\b[mn][1-9A-HJ-NP-Za-km-z]{25,34}\b"):
        for address in set(re.findall(pattern, content)):
            mainnet = g.regtest_to_mainnet_address(address)
            if mainnet != address:
                content = content.replace(address, mainnet)
                count += 1
    content, hashes = convert_hashes(content, g)
    left = [a for a in addresses if a in content] + re.findall(r"\brmona1\w+", content)
    if left:
        raise AssertionError(f"regtest addresses left in the doc: {left[:5]}")
    return content, count, hashes


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--data-dir", required=True, help="regtest data directory of the core")
    p.add_argument("--api", default="http://127.0.0.1:24000")
    p.add_argument("--rpc-url", default="http://127.0.0.1:19443")
    p.add_argument("--rpc-user", default="user")
    p.add_argument("--rpc-password", default=os.environ.get("MONA_RPC_PASSWORD", ""))
    p.add_argument("--out", default=os.path.join(ROOT, "openapi.json"))
    p.add_argument(
        "--server-url", default="http://localhost:5030", help="servers[0].url of the spec"
    )
    args = p.parse_args(argv)

    rpc = Rpc(args.rpc_url, args.rpc_user, args.rpc_password)
    if "sh" not in sys.modules:
        try:
            import sh  # noqa: F401, PLC0415
        except ImportError:
            pass
    sys.modules["sh"] = make_sh_stub(rpc)

    g = load_genapidoc()
    from counterpartycore.lib.utils import database  # noqa: PLC0415

    db_file = os.path.join(args.data_dir, "monaparty.regtest.db")
    if not os.path.exists(db_file):
        p.error(f"{db_file} does not exist")
    db = database.get_db_connection(db_file, read_only=True, check_wal=False)

    patch(g, db, rpc, args.api)
    g.OPENAPI_FILE = args.out
    g.update_openapi_spec(DBProxy(db))

    with open(args.out) as f:
        spec = json.load(f)
    spec["info"]["title"] = "Monaparty Core API"
    spec["info"]["description"] = MONAPARTY_INTRO + spec["info"]["description"]
    spec["servers"] = [{"url": args.server_url}]
    content = json.dumps(spec, indent=4)

    addresses = [row["address"] for row in db.cursor().execute("SELECT address FROM address_list")]
    content, address_count, hash_count = to_mainnet(content, g, addresses)
    with open(args.out, "w") as f:
        f.write(content)
    print(
        f"written {args.out}: {len(spec['paths'])} paths, "
        f"{address_count} addresses converted, {hash_count} hashes replaced"
    )
    if SKIPPED:
        print(f"\n{len(SKIPPED)} routes without an example:")
        for path, reason in SKIPPED:
            print(f"  {path}  ({reason})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
