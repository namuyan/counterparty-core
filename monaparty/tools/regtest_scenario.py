#!/usr/bin/env python3
"""Monaparty regtest scenario (T3 + T8): compose, sign, send and check every
supported message type against a Monacoin Core regtest node.

Standard library only. Runs on the host next to ``monacoind -regtest``; the
Monaparty core runs in Docker (``--core docker``, the default) or as a local
``counterparty-server`` process (``--core local``).

What it does
------------
1. Optional ``--reset``: stop the core, wipe its data directory, stop
   monacoind, delete ``<monacoin-datadir>/regtest`` and start monacoind again.
2. Put ``regtest_disabled_changes.json`` (every frozen protocol change, i.e.
   block index >= 99,999,999) in the core data directory *before* the first
   block is parsed, so regtest follows the mainnet rules of Monaparty.
3. Mine to block 110 at least, start the core and wait until it follows.
4. Fresh addresses and asset names on every run, so the scenario can be
   repeated on the same chain without ``--reset``.
5. T3: burn, issuance (named, subasset, non-fungible asset group), enhanced
   send, mpma, dividend (XMP), order (asset/asset, MONA + btcpay, expiration,
   cancel), broadcast, dispenser (open, dispense, close), destroy, sweep, bet
   (compose only) and the MONA dividend (a plain MONA payment, see below).
6. T8: compose refuses the frozen features; transactions of frozen formats
   (composed with the gate lifted for a moment, never while mining) are
   recorded as unsupported or invalid, as in Monaparty v9.
7. Optional ``--electrs-url``: the core gets the Esplora adapter of
   monapablock (``addrindex`` + ``serve`` on regtest), and
   ``/v2/bitcoin/addresses/...`` is checked against monacoind's wallet.

Every check prints ``OK`` or ``NG``; the exit status is 1 if any check failed.
The resulting database also feeds ``monaparty/tools/gen_openapi.py``.

Examples
--------
  # Ubuntu server (core in Docker, data in /srv/data/monaparty-v11/regtest)
  python3 monaparty/tools/regtest_scenario.py --reset \\
      --rpc-password '<p>' --core-data /srv/data/monaparty-v11/regtest

  # again on the same chain (no reset)
  python3 monaparty/tools/regtest_scenario.py --rpc-password '<p>' \\
      --core-data /srv/data/monaparty-v11/regtest
"""

import argparse
import base64
import json
import os
import random
import shlex
import shutil
import string
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

UNIT = 100_000_000
FROZEN_BLOCK_INDEX = 99_999_999
DISABLED_FILE = "regtest_disabled_changes.json"
DB_FILE = "monaparty.regtest.db"
REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
REPO_PROTOCOL_CHANGES = os.path.join(
    REPO_ROOT, "counterparty-core", "counterpartycore", "protocol_changes.json"
)

# gates lifted for a moment to compose a transaction of a frozen format (T8)
GATE_FAIRMINTER = ["fairminter", "fairminter_v2"]
GATE_DESTROY_TAG = ["destroy_variable_tag"]
GATE_DISPENSER = ["dispenser_extended_formats", "dispenser_origin_permission_extended"]


class ScenarioError(Exception):
    pass


class ComposeRefused(Exception):
    pass


# --------------------------------------------------------------------------
# small helpers


def log(message=""):
    print(message, flush=True)


def random_name(prefix, length=8):
    return prefix + "".join(random.choice(string.ascii_uppercase) for _ in range(length - 1))  # noqa: S311


def http_json(url, payload=None, auth=None, timeout=60):
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    if auth is not None:
        token = base64.b64encode(f"{auth[0]}:{auth[1]}".encode()).decode()
        headers["Authorization"] = f"Basic {token}"
    request = urllib.request.Request(url, data=data, headers=headers)  # noqa: S310
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310  # nosec B310
            return response.status, json.loads(response.read() or b"null")
    except urllib.error.HTTPError as e:
        body = e.read()
        try:
            return e.code, json.loads(body)
        except ValueError:
            return e.code, {"error": body.decode(errors="replace")}


# --------------------------------------------------------------------------
# Monacoin Core


class Node:
    def __init__(self, args):
        self.url = args.rpc_url
        if args.rpc_cookie:
            with open(os.path.expanduser(args.rpc_cookie)) as f:
                self.auth = tuple(f.read().strip().split(":", 1))
        else:
            self.auth = (args.rpc_user, args.rpc_password)
        self.args = args

    def call(self, method, *params, wallet=True):
        url = self.url
        if wallet and self.args.wallet:
            url = f"{self.url}/wallet/{urllib.parse.quote(self.args.wallet)}"
        status, result = http_json(
            url,
            {"jsonrpc": "1.0", "id": "scenario", "method": method, "params": list(params)},
            auth=self.auth,
        )
        if result is None:
            raise ScenarioError(f"RPC {method}: HTTP {status}")
        if result.get("error"):
            raise ScenarioError(f"RPC {method}: {result['error']}")
        return result["result"]

    def alive(self):
        try:
            self.call("getblockcount", wallet=False)
            return True
        except (ScenarioError, OSError):
            return False

    def wait_alive(self, timeout=120):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.alive():
                return
            time.sleep(1)
        raise ScenarioError("monacoind RPC is not reachable")

    def height(self):
        return self.call("getblockcount", wallet=False)

    def new_address(self):
        # compose takes the UTXOs from the wallet: legacy P2PKH (m/n...)
        return self.call("getnewaddress", "", "legacy")

    def ensure_wallet(self):
        try:
            self.call("getwalletinfo")
        except ScenarioError:
            # v0.20 creates the default wallet, but a reset node may not have it loaded
            try:
                self.call("loadwallet", self.args.wallet or "", wallet=False)
            except ScenarioError:
                self.call("createwallet", self.args.wallet or "", wallet=False)

    def stop_and_wipe(self):
        datadir = os.path.expanduser(self.args.monacoin_datadir)
        chain_dir = os.path.join(datadir, "regtest")
        if os.path.basename(os.path.normpath(chain_dir)) != "regtest":
            raise ScenarioError(f"refusing to delete {chain_dir}")
        if self.alive():
            if self.height() > 5000 and not self.args.yes:
                raise ScenarioError("the regtest chain is long; pass --yes to delete it")
            self.call("stop", wallet=False)
            deadline = time.time() + 60
            while self.alive() and time.time() < deadline:
                time.sleep(1)
            time.sleep(2)
        if os.path.isdir(chain_dir):
            log(f"deleting {chain_dir}")
            shutil.rmtree(chain_dir)

    def start(self):
        if self.alive():
            return
        command = shlex.split(self.args.monacoind) + ["-regtest", "-daemon"]
        if self.args.monacoin_datadir_given:
            command.append(f"-datadir={os.path.expanduser(self.args.monacoin_datadir)}")
        log("starting " + " ".join(command))
        subprocess.run(command, check=True)  # noqa: S603
        self.wait_alive()


# --------------------------------------------------------------------------
# Monaparty core


class Core:
    """Start/stop the core and read/write files in its data directory."""

    def __init__(self, args):
        self.args = args
        self.data = os.path.expanduser(args.core_data)

    # -- docker -------------------------------------------------------------
    def _docker(self, *command, stdin=None, check=True):
        return subprocess.run(  # noqa: S603
            ["docker", *command],  # noqa: S607
            input=stdin,
            capture_output=True,
            text=True,
            check=check,  # noqa: S607
        )

    def _docker_sh(self, script, stdin=None):
        return self._docker(
            "run",
            "--rm",
            "-i",
            "-v",
            f"{self.data}:/data",
            "--entrypoint",
            "sh",
            self.args.image,
            "-c",
            script,
            stdin=stdin,
        )

    def running(self):
        if self.args.core == "docker":
            result = self._docker(
                "inspect", "-f", "{{.State.Running}}", self.args.container, check=False
            )
            return result.returncode == 0 and result.stdout.strip() == "true"
        pid = self._local_pid()
        return pid is not None

    def _local_pid(self):
        try:
            with open(os.path.join(self.data, "scenario-core.pid")) as f:
                pid = int(f.read().strip())
            os.kill(pid, 0)
            return pid
        except (OSError, ValueError):
            return None

    def server_args(self):
        args = self.args
        return (
            [
                "start",
                "--data-dir",
                "/data" if args.core == "docker" else self.data,
                "--regtest",
                "--backend-connect",
                args.backend_connect,
                "--backend-port",
                str(args.backend_port),
                "--backend-user",
                args.backend_user or args.rpc_user,
                "--backend-password",
                args.backend_password or args.rpc_password,
            ]
            + (["--electrs-url", args.electrs_url] if args.electrs_url else [])
            + shlex.split(args.core_extra)
        )

    def started_with(self, flag, value):
        """Whether the running container got `flag value` (None: unknown, --core local)."""
        if self.args.core != "docker":
            return None
        result = self._docker("inspect", "-f", "{{json .Args}}", self.args.container, check=False)
        if result.returncode != 0:
            return None
        started = json.loads(result.stdout)
        return any(a == flag and b == value for a, b in zip(started, started[1:], strict=False))

    def start(self):
        if self.running():
            if (
                self.args.electrs_url
                and self.started_with("--electrs-url", self.args.electrs_url) is False
            ):
                # the core continues from its database; only the arguments change
                log(f"restarting {self.args.container} with --electrs-url {self.args.electrs_url}")
                self.stop()
            else:
                return
        if self.args.core == "docker":
            self._docker("rm", "-f", self.args.container, check=False)
            log(f"starting container {self.args.container} ({self.args.image})")
            self._docker(
                "run",
                "-d",
                "--name",
                self.args.container,
                "--network",
                "host",
                "-v",
                f"{self.data}:/data",
                self.args.image,
                *self.server_args(),
            )
        else:
            os.makedirs(self.data, exist_ok=True)
            log_file = open(os.path.join(self.data, "scenario-core.log"), "a")  # noqa: SIM115
            process = subprocess.Popen(  # noqa: S603
                shlex.split(self.args.core_cmd) + self.server_args(),
                stdout=log_file,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            with open(os.path.join(self.data, "scenario-core.pid"), "w") as f:
                f.write(str(process.pid))
            log(f"started counterparty-server (pid {process.pid})")

    def stop(self):
        if self.args.core == "docker":
            self._docker("stop", self.args.container, check=False)
            self._docker("rm", "-f", self.args.container, check=False)
            return
        pid = self._local_pid()
        if pid is None:
            return
        os.kill(pid, 15)
        deadline = time.time() + 60
        while self._local_pid() is not None and time.time() < deadline:
            time.sleep(1)

    def wipe(self):
        log(f"wiping {self.data}")
        if self.args.core == "docker":
            self._docker_sh("find /data -mindepth 1 -delete")
        elif os.path.isdir(self.data):
            for name in os.listdir(self.data):
                path = os.path.join(self.data, name)
                if os.path.isdir(path) and not os.path.islink(path):
                    shutil.rmtree(path)
                else:
                    os.remove(path)

    def has_db(self):
        if self.args.core == "docker":
            return (
                self._docker_sh(f"test -e /data/{DB_FILE} && echo yes || true").stdout.strip()
                == "yes"
            )
        return os.path.exists(os.path.join(self.data, DB_FILE))

    def read_disabled(self):
        if self.args.core == "docker":
            out = self._docker_sh(f"cat /data/{DISABLED_FILE} 2>/dev/null || true").stdout
        else:
            path = os.path.join(self.data, DISABLED_FILE)
            out = open(path).read() if os.path.exists(path) else ""
        return json.loads(out) if out.strip() else None

    def write_disabled(self, names):
        content = json.dumps(sorted(names), indent=1) + "\n"
        if self.args.core == "docker":
            script = f"cat > /data/{DISABLED_FILE}.tmp && mv /data/{DISABLED_FILE}.tmp /data/{DISABLED_FILE}"
            if self.running():
                self._docker("exec", "-i", self.args.container, "sh", "-c", script, stdin=content)
            else:
                self._docker_sh(script, stdin=content)
            return
        os.makedirs(self.data, exist_ok=True)
        path = os.path.join(self.data, DISABLED_FILE)
        with open(path + ".tmp", "w") as f:
            f.write(content)
        os.replace(path + ".tmp", path)

    def protocol_changes(self):
        if self.args.protocol_changes:
            with open(self.args.protocol_changes) as f:
                return json.load(f)
        if self.args.core == "docker":
            code = (
                "import counterpartycore, os, sys; "
                "sys.stdout.write(open(os.path.join(os.path.dirname(counterpartycore.__file__), "
                "'protocol_changes.json')).read())"
            )
            out = self._docker(
                "run", "--rm", "--entrypoint", "python3", self.args.image, "-c", code
            ).stdout
            return json.loads(out)
        with open(REPO_PROTOCOL_CHANGES) as f:
            return json.load(f)

    def logs(self, lines=40):
        if self.args.core == "docker":
            result = self._docker("logs", "--tail", str(lines), self.args.container, check=False)
            return result.stdout + result.stderr
        path = os.path.join(self.data, "scenario-core.log")
        if not os.path.exists(path):
            return ""
        with open(path) as f:
            return "".join(f.readlines()[-lines:])


class Api:
    def __init__(self, base):
        self.base = base.rstrip("/")

    def get(self, path, **params):
        query = urllib.parse.urlencode(
            {
                k: (str(v).lower() if isinstance(v, bool) else v)
                for k, v in params.items()
                if v is not None
            },
            doseq=True,
        )
        url = f"{self.base}{path}" + (f"?{query}" if query else "")
        return http_json(url)

    def result(self, path, **params):
        status, body = self.get(path, **params)
        if status != 200 or "result" not in (body or {}):
            raise ScenarioError(f"GET {path}: HTTP {status} {body}")
        return body["result"]


# --------------------------------------------------------------------------
# the scenario


class Scenario:
    def __init__(self, args):
        self.args = args
        self.node = Node(args)
        self.core = Core(args)
        self.api = Api(args.api)
        self.results = []
        self.frozen = None
        self.miner = None
        self.vars = {}

    # -- reporting ----------------------------------------------------------
    def check(self, name, condition, detail=""):
        self.results.append((name, bool(condition), detail))
        log(f"  {'OK' if condition else 'NG'}  {name}" + (f"  ({detail})" if detail else ""))
        if not condition and self.args.stop_on_fail:
            raise ScenarioError(f"check failed: {name}")
        return bool(condition)

    def section(self, title):
        log(f"\n== {title}")

    # -- chain helpers ------------------------------------------------------
    def wait_core(self, timeout=180):
        target = self.node.height()
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            try:
                status, body = self.api.get("/v2/")
                if status == 200:
                    info = body["result"]
                    last = info.get("counterparty_height")
                    if info.get("server_ready") and (last or 0) >= target:
                        return
            except (OSError, ValueError, KeyError):
                pass
            time.sleep(0.5)
        raise ScenarioError(f"core did not reach block {target} (at {last})\n{self.core.logs()}")

    def mine(self, blocks=1):
        self.node.call("generatetoaddress", blocks, self.miner)
        self.wait_core()

    def compose(self, source, name, utxo=False, **params):
        params.setdefault("exact_fee", self.args.fee)
        # every composed tx is mined at once, and the compose-only checks (bet,
        # refusals) must not lock the UTXOs of the next transaction
        params.setdefault("disable_utxo_locks", True)
        kind = "utxos" if utxo else "addresses"
        status, body = self.api.get(f"/v2/{kind}/{source}/compose/{name}", **params)
        if status != 200 or "result" not in (body or {}):
            raise ComposeRefused((body or {}).get("error", body))
        return body["result"]["rawtransaction"]

    def sign_send(self, raw, sighash=None):
        if sighash:
            signed = self.node.call("signrawtransactionwithwallet", raw, [], sighash)
        else:
            signed = self.node.call("signrawtransactionwithwallet", raw)
        if not signed.get("complete"):
            raise ScenarioError(f"could not sign: {signed.get('errors')}")
        return self.node.call("sendrawtransaction", signed["hex"])

    def tx(self, source, name, sighash=None, **params):
        """compose -> sign -> send -> mine 1 -> events of the transaction"""
        raw = self.compose(source, name, **params)
        return self.send_and_events(raw, sighash=sighash)

    def send_and_events(self, raw, sighash=None):
        tx_hash = self.sign_send(raw, sighash=sighash)
        self.mine(1)
        events = self.api.result(f"/v2/transactions/{tx_hash}/events", limit=1000)
        return tx_hash, [(e["event"], e["params"]) for e in events]

    def balance(self, address, asset):
        rows = self.api.result(f"/v2/addresses/{address}/balances/{asset}")
        return sum(r["quantity"] for r in rows if not r.get("utxo"))

    def refused(self, name, source, compose_name, utxo=False, **params):
        try:
            self.compose(source, compose_name, utxo=utxo, **params)
        except ComposeRefused as e:
            return self.check(f"compose refuses {name}", True, str(e)[:120])
        return self.check(f"compose refuses {name}", False, "composed")

    def with_gates(self, gates, func):
        """Lift frozen gates, run func (compose only), put them back."""
        lifted = [g for g in self.frozen if g not in gates]
        self.core.write_disabled(lifted)
        try:
            return func()
        finally:
            self.core.write_disabled(self.frozen)

    @staticmethod
    def find(events, name):
        return [p for e, p in events if e == name]

    # -- setup --------------------------------------------------------------
    def setup(self):
        args = self.args
        self.section("setup")
        changes = self.core.protocol_changes()
        self.frozen = sorted(
            k for k, v in changes.items() if v.get("block_index", 0) >= FROZEN_BLOCK_INDEX
        )
        log(f"frozen protocol changes: {len(self.frozen)}")

        if args.reset:
            self.core.stop()
            self.core.wipe()
            self.node.stop_and_wipe()
        self.node.start()
        self.node.wait_alive()
        self.node.ensure_wallet()

        current = self.core.read_disabled()
        if current is None:
            if self.core.has_db():
                raise ScenarioError(
                    f"{DISABLED_FILE} is missing but the core database exists; run with --reset"
                )
            self.core.write_disabled(self.frozen)
        elif sorted(current) != self.frozen:
            if self.core.running() or self.core.has_db():
                if not args.force:
                    raise ScenarioError(
                        f"{DISABLED_FILE} differs from the frozen list of this build "
                        f"({len(current)} vs {len(self.frozen)}); run with --reset (or --force)"
                    )
            self.core.write_disabled(self.frozen)

        self.miner = self.node.new_address()
        height = self.node.height()
        if height < 110:
            self.node.call("generatetoaddress", 110 - height, self.miner)
        self.core.start()
        self.wait_core(timeout=args.start_timeout)
        if not args.reset and height >= 110:
            # let stale orders and matches of an interrupted earlier run expire
            self.mine(25)
        log(f"chain height {self.node.height()}")

        names = ["A", "B", "C", "D", "E"]
        self.vars.update({n: self.node.new_address() for n in names})
        amounts = {"A": 5, "B": 5, "C": 5, "D": 3, "E": 1}
        self.node.call("sendmany", "", {self.vars[n]: amounts[n] for n in names})
        self.mine(1)
        for n in names:
            log(f"  {n} = {self.vars[n]}")

    # -- T3 -----------------------------------------------------------------
    def t3(self):
        A, B, C, D, E = (self.vars[n] for n in "ABCDE")
        T = random_name("S")
        G = random_name("G")
        U = random_name("W")
        self.vars.update(T=T, G=G, U=U)

        self.section("burn")
        for who in (A, B, D):
            _, ev = self.tx(who, "burn", quantity=UNIT)
            burn = self.find(ev, "BURN")
            credit = [p for p in self.find(ev, "CREDIT") if p["asset"] == "XMP"]
            ok = bool(burn) and burn[0]["status"] == "valid" and len(credit) == 1
            earned = burn[0]["earned"] if burn else 0
            self.check(
                f"burn 1 MONA -> {earned / UNIT} XMP", ok and credit[0]["quantity"] == earned
            )
            self.check("burn rate between 1000 and 1500", 1000 * UNIT <= earned <= 1500 * UNIT)

        self.section("issuance")
        xmp = self.balance(A, "XMP")
        _, ev = self.tx(
            A, "issuance", asset=T, quantity=1000 * UNIT, divisible=True, description="scenario"
        )
        iss = self.find(ev, "ASSET_ISSUANCE")
        self.check(f"issuance {T}", iss and iss[0]["status"] == "valid")
        self.check(
            "named asset fee 50 XMP",
            xmp - self.balance(A, "XMP") == 50 * UNIT,
            f"{(xmp - self.balance(A, 'XMP')) / UNIT}",
        )
        self.check("A holds 1000", self.balance(A, T) == 1000 * UNIT)

        sub = f"{T}.child"
        _, ev = self.tx(A, "issuance", asset=sub, quantity=10, divisible=False)
        iss = self.find(ev, "ASSET_ISSUANCE")
        self.check(
            f"subasset {sub}",
            iss and iss[0]["status"] == "valid" and iss[0].get("asset_longname") == sub,
        )

        for i in range(2):
            _, ev = self.tx(A, "issuance", asset=G, quantity=1, divisible=False, fungible=False)
            iss = self.find(ev, "ASSET_ISSUANCE")
            self.check(
                f"non-fungible asset #{i + 1} in group {G}", iss and iss[0]["status"] == "valid"
            )
        group = self.api.result(f"/v2/assetgroups/{G}")
        self.check("/v2/assetgroups/<group> lists 2", len(group) == 2)
        assets = self.api.result(f"/v2/assetgroups/{G}/assets")
        self.check("/v2/assetgroups/<group>/assets lists 2", len(assets) == 2)
        owned = self.api.result(f"/v2/addresses/{A}/assetgroups")
        self.check("/v2/addresses/<a>/assetgroups", len(owned) == 2)
        self.check("/v2/assetgroups", len(self.api.result("/v2/assetgroups", limit=1000)) >= 2)

        self.section("send / mpma")
        _, ev = self.tx(A, "send", destination=B, asset=T, quantity=100 * UNIT, memo="hello")
        s = self.find(ev, "ENHANCED_SEND")
        self.check("enhanced send with memo", s and s[0]["status"] == "valid")
        self.check("B holds 100", self.balance(B, T) == 100 * UNIT)

        before = {who: (self.balance(who, T), self.balance(who, "XMP")) for who in (B, C)}
        _, ev = self.tx(
            A,
            "mpma",
            assets=f"{T},{T},XMP,XMP",
            destinations=f"{B},{C},{B},{C}",
            quantities=f"{200 * UNIT},{200 * UNIT},{UNIT},{UNIT}",
            memo="mpma memo",
        )
        sends = self.find(ev, "MPMA_SEND")
        self.check(
            "mpma: 4 valid sends", len(sends) == 4 and all(p["status"] == "valid" for p in sends)
        )
        self.check(
            "mpma balances",
            all(
                self.balance(w, T) - before[w][0] == 200 * UNIT
                and self.balance(w, "XMP") - before[w][1] == UNIT
                for w in (B, C)
            ),
        )

        self.section("dividend")
        holders = {B: self.balance(B, T), C: self.balance(C, T)}
        before = {w: self.balance(w, "XMP") for w in (A, B, C)}
        qpu = UNIT // 100  # 0.01 XMP per unit
        _, ev = self.tx(A, "dividend", asset=T, dividend_asset="XMP", quantity_per_unit=qpu)
        div = self.find(ev, "ASSET_DIVIDEND")
        self.check("XMP dividend", div and div[0]["status"] == "valid")
        expected = {w: q * qpu // UNIT for w, q in holders.items()}
        self.check(
            "holders credited",
            all(self.balance(w, "XMP") - before[w] == expected[w] for w in (B, C)),
            ", ".join(f"{expected[w] / UNIT}" for w in (B, C)),
        )
        fee = before[A] - self.balance(A, "XMP") - sum(expected.values())
        self.check("dividend fee 0.0002 XMP per holder", fee == 2 * 20000, f"{fee / UNIT}")

        self.section("order (asset / asset)")
        _, ev = self.tx(
            A,
            "order",
            give_asset=T,
            give_quantity=10 * UNIT,
            get_asset="XMP",
            get_quantity=UNIT,
            expiration=10,
            fee_required=0,
        )
        o1 = self.find(ev, "OPEN_ORDER")[0]["tx_hash"]
        _, ev = self.tx(
            B,
            "order",
            give_asset="XMP",
            give_quantity=UNIT,
            get_asset=T,
            get_quantity=10 * UNIT,
            expiration=10,
            fee_required=0,
        )
        o2 = self.find(ev, "OPEN_ORDER")[0]["tx_hash"]
        self.check("orders matched", bool(self.find(ev, "ORDER_MATCH")))
        self.check(
            "both filled",
            all(self.api.result(f"/v2/orders/{h}")["status"] == "filled" for h in (o1, o2)),
        )

        self.section("order (MONA) + btcpay")
        _, ev = self.tx(
            A,
            "order",
            give_asset="XMP",
            give_quantity=10 * UNIT,
            get_asset="MONA",
            get_quantity=UNIT // 100,
            expiration=10,
            fee_required=0,
        )
        o1 = self.find(ev, "OPEN_ORDER")[0]["tx_hash"]
        _, ev = self.tx(
            B,
            "order",
            give_asset="MONA",
            give_quantity=UNIT // 100,
            get_asset="XMP",
            get_quantity=10 * UNIT,
            expiration=10,
            fee_required=0,
        )
        o2 = self.find(ev, "OPEN_ORDER")[0]["tx_hash"]
        match = self.find(ev, "ORDER_MATCH")
        self.check("match pending", match and match[0]["status"] == "pending")
        match_id = f"{o1}_{o2}"
        xmp = self.balance(B, "XMP")
        _, ev = self.tx(B, "btcpay", order_match_id=match_id)
        pay = self.find(ev, "BTC_PAY")
        self.check("btcpay valid", pay and pay[0]["status"] == "valid")
        matches = self.api.result(f"/v2/orders/{o1}/matches")
        self.check("match completed", matches and matches[0]["status"] == "completed")
        self.check("buyer gets 10 XMP", self.balance(B, "XMP") - xmp == 10 * UNIT)
        self.vars["btcpay_match"] = match_id

        self.section("order (MONA sell) expiration")
        _, ev = self.tx(
            C,
            "order",
            give_asset="MONA",
            give_quantity=UNIT // 100,
            get_asset="XMP",
            get_quantity=UNIT,
            expiration=2,
            fee_required=0,
        )
        o3 = self.find(ev, "OPEN_ORDER")[0]["tx_hash"]
        self.check("no debit for a MONA sell order", not self.find(ev, "DEBIT"))
        self.mine(3)
        self.check(
            "MONA sell order expired", self.api.result(f"/v2/orders/{o3}")["status"] == "expired"
        )

        self.section("cancel")
        t_before = self.balance(A, T)
        _, ev = self.tx(
            A,
            "order",
            give_asset=T,
            give_quantity=5 * UNIT,
            get_asset="XMP",
            get_quantity=100 * UNIT,
            expiration=10,
            fee_required=0,
        )
        o4 = self.find(ev, "OPEN_ORDER")[0]["tx_hash"]
        _, ev = self.tx(A, "cancel", offer_hash=o4)
        c = self.find(ev, "CANCEL_ORDER")
        self.check("cancel valid", c and c[0]["status"] == "valid")
        self.check("order cancelled", self.api.result(f"/v2/orders/{o4}")["status"] == "cancelled")
        self.check("escrow returned", self.balance(A, T) == t_before)

        self.section("broadcast / bet")
        timestamp = int(time.time())
        _, ev = self.tx(
            A, "broadcast", timestamp=timestamp, value=1, fee_fraction=0, text="scenario"
        )
        b = self.find(ev, "BROADCAST")
        self.check("broadcast valid", b and b[0]["status"] == "valid")
        try:
            self.compose(
                B,
                "bet",
                feed_address=A,
                bet_type=2,
                deadline=timestamp + 3600,
                wager_quantity=UNIT,
                counterwager_quantity=UNIT,
                expiration=10,
                target_value=1,
                leverage=5040,
            )
            self.check("bet composes on regtest", True)
        except ComposeRefused as e:
            self.check("bet composes on regtest", False, str(e)[:120])

        self.section("dispenser")
        t_before = self.balance(A, T)
        _, ev = self.tx(
            A,
            "dispenser",
            asset=T,
            give_quantity=UNIT,
            escrow_quantity=10 * UNIT,
            mainchainrate=100_000,
            status=0,
        )
        d = self.find(ev, "OPEN_DISPENSER")
        self.check("dispenser opened", d and d[0]["status"] == 0)
        dispenser_hash = d[0]["tx_hash"] if d else None
        self.check("escrow 10", t_before - self.balance(A, T) == 10 * UNIT)
        b_before = self.balance(B, T)
        # as in v9: a plain MONA payment to the dispenser address (the upstream
        # dispense message, compose/dispense, is frozen: enable_dispense_tx)
        _, ev = self.tx(B, "send", destination=A, asset="MONA", quantity=200_000)
        self.check(
            "dispense 2 units (MONA sent to the dispenser)",
            self.find(ev, "DISPENSE") and self.balance(B, T) - b_before == 2 * UNIT,
        )
        _, ev = self.tx(
            A,
            "dispenser",
            asset=T,
            give_quantity=UNIT,
            escrow_quantity=10 * UNIT,
            mainchainrate=100_000,
            status=10,
        )
        self.check(
            "dispenser closed", self.api.result(f"/v2/dispensers/{dispenser_hash}")["status"] == 10
        )
        self.check("rest of escrow returned", t_before - self.balance(A, T) == 2 * UNIT)

        # an XMP dispenser too (the API examples use one)
        _, ev = self.tx(
            A,
            "dispenser",
            asset="XMP",
            give_quantity=UNIT,
            escrow_quantity=2 * UNIT,
            mainchainrate=1_000_000,
            status=0,
        )
        d = self.find(ev, "OPEN_DISPENSER")
        self.check("XMP dispenser opened", d and d[0]["status"] == 0)
        _, ev = self.tx(
            A,
            "dispenser",
            asset="XMP",
            give_quantity=UNIT,
            escrow_quantity=2 * UNIT,
            mainchainrate=1_000_000,
            status=10,
        )
        self.check(
            "XMP dispenser closed",
            d and self.api.result(f"/v2/dispensers/{d[0]['tx_hash']}")["status"] == 10,
        )

        self.section("destroy")
        t_before = self.balance(A, T)
        _, ev = self.tx(A, "destroy", asset=T, quantity=UNIT, tag="cafe")
        d = self.find(ev, "ASSET_DESTRUCTION")
        self.check(
            "destroy with an 8-byte tag",
            d and d[0]["status"] == "valid" and t_before - self.balance(A, T) == UNIT,
        )

        self.section("sweep")
        _, ev = self.tx(D, "issuance", asset=U, quantity=500, divisible=False)
        self.check(f"issuance {U} by D", self.find(ev, "ASSET_ISSUANCE"))
        d_xmp = self.balance(D, "XMP")
        _, ev = self.tx(D, "sweep", destination=E, flags=3, memo="sweep")
        sw = self.find(ev, "SWEEP")
        self.check("sweep valid", sw and sw[0]["status"] == "valid")
        self.check(
            "asset and XMP moved",
            self.balance(E, U) == 500
            and self.balance(D, U) == 0
            and self.balance(E, "XMP") == d_xmp - UNIT // 2,
            f"E XMP {self.balance(E, 'XMP') / UNIT}",
        )
        asset = self.api.result(f"/v2/assets/{U}")
        self.check("ownership moved", asset["owner"] == E and asset["issuer"] == D)

        self.section("MONA dividend (plain MONA payment, not a Monaparty message)")
        self.mona_dividend()

    def mona_dividend(self):
        A, B, C = (self.vars[n] for n in "ABC")
        T = self.vars["T"]
        qpu = 10_000  # 0.0001 MONA per unit -> B and C get more than the dust limit
        # C runs a dispenser of T at its own address: the MONA dividend would pay
        # it, i.e. buy from it, so compose refuses
        _, ev = self.tx(
            C,
            "dispenser",
            asset=T,
            give_quantity=UNIT,
            escrow_quantity=5 * UNIT,
            mainchainrate=1_000_000,
            status=0,
        )
        opened = self.find(ev, "OPEN_DISPENSER")
        self.check("C opens a dispenser", opened)
        try:
            self.compose(A, "dividend", asset=T, dividend_asset="MONA", quantity_per_unit=qpu)
            self.check("MONA dividend refused: a holder has an open dispenser", False, "composed")
        except ComposeRefused as e:
            self.check(
                "MONA dividend refused: a holder has an open dispenser",
                "open dispenser" in str(e),
                str(e)[:120],
            )
        _, ev = self.tx(
            C,
            "dispenser",
            asset=T,
            give_quantity=UNIT,
            escrow_quantity=5 * UNIT,
            mainchainrate=1_000_000,
            status=10,
        )
        self.check(
            "C closes the dispenser",
            opened and self.api.result(f"/v2/dispensers/{opened[0]['tx_hash']}")["status"] == 10,
        )

        holders = {w: self.balance(w, T) for w in (B, C)}
        try:
            raw = self.compose(A, "dividend", asset=T, dividend_asset="MONA", quantity_per_unit=qpu)
        except ComposeRefused as e:
            self.check("MONA dividend composes (v9 behaviour)", False, str(e)[:160])
            return
        self.check("MONA dividend composes (v9 behaviour)", True)
        decoded = self.node.call("decoderawtransaction", raw, wallet=False)
        outs = {}
        has_data = False
        for vout in decoded["vout"]:
            spk = vout["scriptPubKey"]
            if spk.get("type") in ("nulldata", "multisig"):
                has_data = True
            for address in spk.get("addresses", []):
                outs[address] = outs.get(address, 0) + round(vout["value"] * UNIT)
        expected = {w: q * qpu // UNIT for w, q in holders.items()}
        self.check("no Monaparty data in the transaction", not has_data)
        self.check(
            "pays each holder in MONA",
            all(outs.get(w) == expected[w] for w in (B, C)),
            ", ".join(f"{expected[w] / UNIT} MONA" for w in (B, C)),
        )
        a_t = self.balance(A, T)
        a_xmp = self.balance(A, "XMP")
        tx_hash, ev = self.send_and_events(raw)
        self.check(
            "nothing in the ledger (no ASSET_DIVIDEND, no DISPENSE, no XMP fee)",
            not self.find(ev, "ASSET_DIVIDEND")
            and not self.find(ev, "DISPENSE")
            and self.balance(A, "XMP") == a_xmp
            and self.balance(A, T) == a_t,
        )
        self.vars["mona_dividend_tx"] = tx_hash

    # -- T8 -----------------------------------------------------------------
    # -- Electrs (the Esplora adapter of monapablock) -----------------------
    def electrs(self):
        """/v2/bitcoin/addresses/... through --electrs-url against monacoind's wallet."""
        A, B = self.vars["A"], self.vars["B"]
        self.section(f"Electrs: {self.args.electrs_url}")
        self.mine(1)  # nothing unconfirmed: the adapter does not index the mempool

        def expected_utxos(address):
            return sorted(
                (u["txid"], u["vout"], round(u["amount"] * 10**8))
                for u in self.node.call("listunspent", 1, 9999999, [address])
            )

        def core_utxos(address):
            status, body = self.api.get(f"/v2/bitcoin/addresses/{address}/utxos")
            if status != 200:
                return status, (body or {}).get("error")
            return status, sorted((u["txid"], u["vout"], u["value"]) for u in body["result"])

        # the adapter's address index follows monacoind on its own: wait for it
        expected = expected_utxos(A)
        deadline = time.time() + self.args.electrs_timeout
        while True:
            status, got = core_utxos(A)
            if (status == 200 and got == expected) or time.time() > deadline:
                break
            time.sleep(2)
        if status == 200 and got != expected:
            detail = self.utxo_diff(got, expected)
        else:
            detail = f"{len(expected)} UTXOs" if got == expected else f"HTTP {status}: {got}"
        self.check("utxos of A = listunspent", status == 200 and got == expected, detail)

        status, body = self.api.get("/v2/bitcoin/addresses/utxos", addresses=f"{A},{B}")
        rows = (body or {}).get("result") or []
        self.check(
            "utxos of A,B (addresses=)",
            status == 200
            and sorted((u["txid"], u["vout"], u["value"]) for u in rows if u["address"] == B)
            == expected_utxos(B)
            and {u["address"] for u in rows} <= {A, B},
            f"HTTP {status}, {len(rows)} UTXOs",
        )

        status, body = self.api.get(f"/v2/bitcoin/addresses/{A}/transactions")
        txs = (body or {}).get("result") or []
        newest = {u[0] for u in expected}
        self.check(
            "transactions of A",
            status == 200
            and txs
            and all(t["status"]["confirmed"] for t in txs)
            and (len(txs) >= 25 or newest <= {t["txid"] for t in txs}),
            f"HTTP {status}, {len(txs)} transactions",
        )

        # A has signed transactions (P2PKH), so the adapter knows its public key
        pubkey = self.node.call("getaddressinfo", A).get("pubkey")
        status, body = self.api.get(f"/v2/bitcoin/addresses/{A}/pubkey")
        self.check(
            "pubkey of A = getaddressinfo",
            status == 200 and (body or {}).get("result") == pubkey,
            f"HTTP {status}: {(body or {}).get('result', (body or {}).get('error'))}",
        )

        # the address is checked before it goes into the URL of the adapter
        status, body = self.api.get("/v2/bitcoin/addresses/notanaddress/utxos")
        self.check(
            "invalid address refused",
            status == 400 and "nvalid address" in str((body or {}).get("error")),
            f"HTTP {status}: {(body or {}).get('error')}",
        )

    def utxo_diff(self, got, expected):
        """Which UTXOs only one side has, with what monacoind says of each output."""

        def describe(txid, vout, value):
            out = self.node.call("gettxout", txid, vout, True)
            if out is None:
                state = "spent (gettxout: null)"
            else:
                spk = out.get("scriptPubKey", {})
                state = (
                    f"unspent, {out.get('confirmations')} conf, {spk.get('type')} "
                    f"{spk.get('address') or spk.get('addresses')}"
                )
            return f"{txid}:{vout} {value} sat [{state}]"

        only_core = sorted(set(got) - set(expected))
        only_wallet = sorted(set(expected) - set(got))
        lines = [f"core {len(got)}, listunspent {len(expected)}"]
        lines += [f"only core: {describe(*u)}" for u in only_core[:5]]
        lines += [f"only listunspent: {describe(*u)}" for u in only_wallet[:5]]
        if len(only_core) > 5 or len(only_wallet) > 5:
            lines.append(f"(+{max(len(only_core) - 5, 0)} / +{max(len(only_wallet) - 5, 0)} more)")
        return "\n      ".join(lines)

    def t8(self):
        A, B, C = (self.vars[n] for n in "ABC")
        T = self.vars["T"]
        self.section("T8: compose refuses the frozen features")
        new_asset = random_name("F")
        self.refused("fairminter", A, "fairminter", asset=new_asset, lot_price=1, lot_size=1)
        self.refused("fairmint", A, "fairmint", asset=T)
        self.refused("dispense message", B, "dispense", dispenser=A, quantity=1000)
        self.refused("attach", A, "attach", asset=T, quantity=UNIT)
        utxo = next((u for u in self.node.call("listunspent", 0, 9999999, [A])), None)
        if utxo:
            utxo_id = f"{utxo['txid']}:{utxo['vout']}"
            self.refused("detach", utxo_id, "detach", utxo=True, destination=A)
            self.refused("movetoutxo", utxo_id, "movetoutxo", utxo=True, destination=B)
        self.refused(
            "pooldeposit",
            A,
            "pooldeposit",
            asset_a="XMP",
            asset_b=T,
            quantity_a=UNIT,
            quantity_b=UNIT,
        )
        self.refused("poolwithdraw", A, "poolwithdraw", asset_a="XMP", asset_b=T, quantity=1)
        self.refused(
            "dispenser with open_address",
            A,
            "dispenser",
            asset=T,
            give_quantity=UNIT,
            escrow_quantity=UNIT,
            mainchainrate=1000,
            status=1,
            open_address=C,
        )
        self.refused(
            "dispenser with oracle_address",
            A,
            "dispenser",
            asset=T,
            give_quantity=UNIT,
            escrow_quantity=UNIT,
            mainchainrate=1000,
            status=0,
            oracle_address=C,
        )
        self.refused("destroy with a 9-byte tag", A, "destroy", asset=T, quantity=1, tag="00" * 9)

        self.section("T8: frozen formats on chain")
        # fairminter: recorded as an unsupported transaction
        raw = self.with_gates(
            GATE_FAIRMINTER,
            lambda: self.compose(
                A, "fairminter", asset=random_name("F"), lot_price=1, lot_size=1, validate=False
            ),
        )
        xmp = self.balance(A, "XMP")
        _, ev = self.send_and_events(raw)
        names = sorted({e for e, _ in ev})
        parsed = self.find(ev, "TRANSACTION_PARSED")
        self.check(
            "fairminter tx: unsupported, no ledger change",
            names == ["NEW_TRANSACTION", "TRANSACTION_PARSED"]
            and parsed
            and parsed[0]["supported"] is False
            and self.balance(A, "XMP") == xmp,
            ",".join(names),
        )

        # destroy with a long tag: invalid (could not unpack), nothing debited
        raw = self.with_gates(
            GATE_DESTROY_TAG,
            lambda: self.compose(
                A, "destroy", asset=T, quantity=UNIT, tag="ab" * 16, validate=False
            ),
        )
        t_before = self.balance(A, T)
        _, ev = self.send_and_events(raw)
        d = self.find(ev, "ASSET_DESTRUCTION")
        self.check(
            "destroy with a 16-byte tag: invalid, nothing debited",
            d and d[0]["status"].startswith("invalid") and self.balance(A, T) == t_before,
            d[0]["status"] if d else "no event",
        )

        # dispenser status 1 opened for another address: no dispenser, no escrow
        raw = self.with_gates(
            GATE_DISPENSER,
            lambda: self.compose(
                A,
                "dispenser",
                asset=T,
                give_quantity=UNIT,
                escrow_quantity=UNIT,
                mainchainrate=1000,
                status=1,
                open_address=C,
                validate=False,
            ),
        )
        t_before = self.balance(A, T)
        _, ev = self.send_and_events(raw)
        opened = [p for p in self.find(ev, "OPEN_DISPENSER") if p.get("status") == 0]
        at_c = self.api.result(f"/v2/addresses/{C}/dispensers", status="open")
        at_c = [
            d for d in at_c if d.get("asset") == T and d.get("source") == C and d.get("origin") == A
        ]
        self.check(
            "dispenser status 1 for another address: none, no escrow",
            not opened and not at_c and self.balance(A, T) == t_before,
        )

        # SIGHASH_NONE on the first input: still a valid send (as in v9)
        b_before = self.balance(B, T)
        _, ev = self.tx(A, "send", sighash="NONE", destination=B, asset=T, quantity=UNIT)
        s = self.find(ev, "ENHANCED_SEND")
        self.check(
            "send signed with SIGHASH_NONE is valid",
            s and s[0]["status"] == "valid" and self.balance(B, T) - b_before == UNIT,
        )

    # -- main ---------------------------------------------------------------
    def run(self):
        started = time.time()
        try:
            self.setup()
            if not self.args.skip_t3:
                self.t3()
            if not self.args.skip_t8:
                if "T" not in self.vars:
                    raise ScenarioError("T8 needs the T3 issuance (do not pass --skip-t3)")
                self.t8()
            if self.args.electrs_url:
                self.electrs()
        except (ScenarioError, ComposeRefused) as e:
            self.results.append(("scenario aborted", False, str(e)))
            log(f"\nABORTED: {e}")
        finally:
            if self.frozen is not None and self.core.running():
                try:
                    self.core.write_disabled(self.frozen)
                except (subprocess.CalledProcessError, OSError):
                    pass
        failed = [r for r in self.results if not r[1]]
        log("\n== summary")
        log(
            f"  {len(self.results) - len(failed)} OK, {len(failed)} NG, "
            f"{time.time() - started:.0f} s, chain height {self.node.height()}"
        )
        for name, _, detail in failed:
            log(f"  NG  {name}" + (f"  ({detail})" if detail else ""))
        if self.args.json:
            with open(self.args.json, "w") as f:
                json.dump(
                    {
                        "vars": self.vars,
                        "results": [
                            {"check": n, "ok": ok, "detail": d} for n, ok, d in self.results
                        ],
                    },
                    f,
                    indent=1,
                )
        if self.args.stop_core:
            self.core.stop()
        return 1 if failed else 0


def parse_args(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument(
        "--reset",
        action="store_true",
        help="wipe the core data and the monacoind regtest chain first",
    )
    p.add_argument("--yes", action="store_true", help="do not ask before deleting a long chain")
    p.add_argument(
        "--force",
        action="store_true",
        help="go on although the disabled list differs from this build",
    )
    p.add_argument("--skip-t3", action="store_true")
    p.add_argument("--skip-t8", action="store_true")
    p.add_argument("--stop-on-fail", action="store_true")
    p.add_argument("--stop-core", action="store_true", help="stop the core at the end")
    p.add_argument("--json", help="write the addresses, asset names and results here")
    p.add_argument("--seed", type=int, help="random seed for the asset names")
    p.add_argument("--fee", type=int, default=10000, help="exact_fee of every compose (sat)")
    g = p.add_argument_group("Monacoin Core")
    g.add_argument("--rpc-url", default="http://127.0.0.1:19443")
    g.add_argument("--rpc-user", default="user")
    g.add_argument("--rpc-password", default=os.environ.get("MONA_RPC_PASSWORD", ""))
    g.add_argument("--rpc-cookie", help="cookie file instead of user/password")
    g.add_argument("--wallet", default="", help="wallet name (default wallet if empty)")
    g.add_argument("--monacoind", default="monacoind", help="command to start monacoind")
    g.add_argument(
        "--monacoin-datadir",
        default=None,
        help="monacoind -datadir (default ~/.monacoin); its regtest/ is deleted by --reset",
    )
    g = p.add_argument_group("Monaparty core")
    g.add_argument("--core", choices=["docker", "local"], default="docker")
    g.add_argument("--core-data", default="/srv/data/monaparty-v11/regtest")
    g.add_argument("--image", default="monaparty-core:dev")
    g.add_argument("--container", default="monaparty-v11-regtest")
    g.add_argument("--core-cmd", default="counterparty-server", help="--core local: command")
    g.add_argument("--core-extra", default="", help="extra arguments for `start`")
    g.add_argument("--backend-connect", default="127.0.0.1")
    g.add_argument("--backend-port", type=int, default=19443)
    g.add_argument("--backend-user", default=None, help="default: --rpc-user")
    g.add_argument("--backend-password", default=None, help="default: --rpc-password")
    g.add_argument("--api", default="http://127.0.0.1:24000")
    g.add_argument("--start-timeout", type=int, default=600)
    g.add_argument(
        "--electrs-url",
        help="Esplora adapter for the core (monapablock: http://127.0.0.1:24200/esplora "
        "on regtest); also checks /v2/bitcoin/addresses/... at the end. "
        "A running core container without it is restarted",
    )
    g.add_argument(
        "--electrs-timeout",
        type=int,
        default=180,
        help="seconds to wait for the adapter to reach the tip",
    )
    g.add_argument(
        "--protocol-changes",
        help="protocol_changes.json to read the frozen list from "
        "(default: the image, or the repository with --core local)",
    )
    args = p.parse_args(argv)
    args.monacoin_datadir_given = args.monacoin_datadir is not None
    if args.monacoin_datadir is None:
        args.monacoin_datadir = "~/.monacoin"
    if not args.rpc_password and not args.rpc_cookie:
        p.error("--rpc-password (or MONA_RPC_PASSWORD, or --rpc-cookie) is required")
    return args


def main(argv=None):
    args = parse_args(argv)
    if args.seed is not None:
        random.seed(args.seed)
    return Scenario(args).run()


if __name__ == "__main__":
    sys.exit(main())
