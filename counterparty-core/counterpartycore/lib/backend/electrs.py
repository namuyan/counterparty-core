import binascii
import logging
import re

import requests
from bitcoinutils.keys import PublicKey
from ecdsa.ellipticcurve import MalformedPointError

from counterpartycore.lib import config, exceptions

logger = logging.getLogger(config.LOGGER_NAME)


# Monaparty: the address goes into the URL path of the Esplora server (the
# monapablock adapter by default), so only plain base58 / bech32 characters are
# let through (no "/", "?", "#" or "..").
ADDRESS_RE = re.compile(r"^[0-9A-Za-z]{20,100}$")


def check_address(address):
    if not isinstance(address, str) or not ADDRESS_RE.match(address):
        raise exceptions.AddressError(f"Invalid address: {address}")
    return address


def electr_query(url):
    if not config.ELECTRS_URLS:
        raise exceptions.ElectrsError(
            "Electrs server not configured (start the server with --electrs-url, "
            "e.g. the Esplora adapter of monapablock: http://127.0.0.1:4100/esplora)"
        )
    last_error = None
    for base_url in config.ELECTRS_URLS:
        try:
            full_url = f"{base_url.rstrip('/')}/{url}"
            logger.debug("Querying Electrs: %s", full_url)
            response = requests.get(full_url, timeout=10)
            if 400 <= response.status_code < 500 and response.status_code != 429:
                # Monaparty: the request itself was refused (e.g. "Invalid
                # address" from monapablock); another backend would answer the same
                raise exceptions.ElectrsError(
                    f"Electrs refused the request (HTTP {response.status_code}): "
                    f"{response.text.strip()[:200]}"
                )
            response.raise_for_status()
            return response.json()
        except (requests.exceptions.RequestException, ValueError) as e:
            logger.warning("Electrs request failed for %s: %s", base_url, e)
            last_error = e
    raise exceptions.ElectrsError(
        f"All Electrs backends failed. Last error: {last_error}"
    ) from last_error


def get_utxos(address: str, unconfirmed: bool = False, unspent_tx_hash: str = None):
    """
    Returns a list of unspent outputs for a specific address
    :param address: The address to search for (e.g. $ADDRESS_7)
    :param unconfirmed: Include unconfirmed transactions
    :param unspent_tx_hash: Filter by unspent_tx_hash
    """
    utxo_list = electr_query(f"address/{check_address(address)}/utxo")
    result = []
    for utxo in utxo_list:
        if not utxo["status"]["confirmed"] and not unconfirmed:
            continue
        if unspent_tx_hash and utxo["txid"] != unspent_tx_hash:
            continue
        utxo["amount"] = utxo["value"] / 10**8
        result.append(utxo)
    return result


def get_history(address: str, unconfirmed: bool = False):
    """
    Returns all transactions involving a given address
    :param address: The address to search for (e.g. $ADDRESS_3)
    """
    tx_list = electr_query(f"address/{check_address(address)}/txs")
    result = []
    for tx in tx_list:
        if tx["status"]["confirmed"] or unconfirmed:
            result.append(tx)
    return result


def get_utxos_by_addresses(addresses: str, unconfirmed: bool = False, unspent_tx_hash: str = None):
    """
    Returns a list of unspent outputs for a list of addresses
    :param addresses: The addresses to search for (e.g. $ADDRESS_7,$ADDRESS_8)
    :param unconfirmed: Include unconfirmed transactions
    :param unspent_tx_hash: Filter by unspent_tx_hash
    """
    unspents = []
    for address in addresses.split(","):
        address_unspents = get_utxos(address, unconfirmed, unspent_tx_hash)
        for unspent in address_unspents:
            unspent["address"] = address
        unspents += address_unspents
    return unspents


def pubkey_from_tx(tx, pubkeyhash):
    for vin in tx["vin"]:
        if "witness" in vin:
            if len(vin["witness"]) >= 2:
                # catch unhexlify errs for when txinwitness[1] isn't a witness program (eg; for P2W)
                try:
                    pubkey = vin["witness"][1]
                    if pubkeyhash == PublicKey.from_hex(pubkey).get_segwit_address().to_string():
                        return pubkey
                except (binascii.Error, MalformedPointError):
                    pass
        elif "is_coinbase" not in vin or not vin["is_coinbase"]:
            asm = vin["scriptsig_asm"].split(" ")
            if len(asm) == 4:  # p2pkh
                # catch unhexlify errs for when asm[2] isn't a pubkey (eg; for P2SH)
                try:
                    pubkey = asm[3]
                    if (
                        pubkeyhash
                        == PublicKey.from_hex(pubkey).get_address(compressed=False).to_string()
                    ):
                        return pubkey
                    if (
                        pubkeyhash
                        == PublicKey.from_hex(pubkey).get_address(compressed=True).to_string()
                    ):
                        return pubkey
                except (binascii.Error, MalformedPointError):
                    pass
    for vout in tx["vout"]:
        asm = vout["scriptpubkey_asm"].split(" ")
        if len(asm) == 3 and asm[2] == "OP_CHECKSIG":  # p2pk
            try:
                pubkey = asm[1]
                if (
                    pubkeyhash
                    == PublicKey.from_hex(pubkey).get_address(compressed=False).to_string()
                ):
                    return pubkey
                if (
                    pubkeyhash
                    == PublicKey.from_hex(pubkey).get_address(compressed=True).to_string()
                ):
                    return pubkey
            except (binascii.Error, MalformedPointError):
                pass
    return None


def search_pubkey(pubkeyhash):
    transactions = get_history(pubkeyhash)
    for tx in transactions:
        pubkey = pubkey_from_tx(tx, pubkeyhash)
        if pubkey:
            return pubkey
    return None


def list_unspent(source, allow_unconfirmed_inputs):
    electr_unspent_list = get_utxos(
        source,
        unconfirmed=allow_unconfirmed_inputs,
    )
    if len(electr_unspent_list) > 0:
        unspent_list = []
        for unspent in electr_unspent_list:
            unspent_list.append(
                {
                    "txid": unspent["txid"],
                    "vout": unspent["vout"],
                    "value": unspent["value"],
                    "amount": unspent["value"] / config.UNIT,
                }
            )
        return unspent_list

    return []


def pubkeyhash_to_pubkey(address: str):
    """
    Get pubkey for an address.
    :param address: Address to get pubkey for. (e.g. $ADDRESS_1)
    """
    return search_pubkey(address)
