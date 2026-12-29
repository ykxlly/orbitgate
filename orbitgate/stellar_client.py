"""Stellar testnet execution.

The only place money moves. It refuses to run unless the approval
record is in `approved` state, and it writes the approval record's
hash into the transaction memo so anyone can verify on Horizon that
this payment corresponds to that human decision.
"""
from __future__ import annotations

import base64
import os
import time
from decimal import Decimal

import requests
from stellar_sdk import Asset, HashMemo, Keypair, Network, Server, TransactionBuilder

from .approval import Record
from .strkey import is_valid_account_id

HORIZON_TESTNET = "https://horizon-testnet.stellar.org"
FRIENDBOT = "https://friendbot.stellar.org"


def fund_testnet(public_key: str, attempts: int = 3) -> None:
    """Create + fund a testnet account via Friendbot (test XLM only).

    Friendbot is rate-limited and flaky under load, so retry with
    backoff instead of failing the demo on the first 429/5xx.
    """
    last_error: Exception | None = None
    for attempt in range(attempts):
        try:
            resp = requests.get(FRIENDBOT, params={"addr": public_key}, timeout=30)
            if resp.status_code in (200, 400):  # 400 = already funded
                return
            resp.raise_for_status()
        except requests.RequestException as exc:
            last_error = exc
        if attempt + 1 < attempts:
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"Friendbot funding failed after {attempts} attempts: {last_error}")


def execute_payment(record: Record, source_secret: str) -> str:
    """Send the approved payment on Stellar testnet. Returns tx hash."""
    if record.status != "approved":
        raise ValueError(
            f"refusing to execute: proposal is {record.status}, not approved"
        )
    if not is_valid_account_id(record.destination):
        raise ValueError(
            "refusing to execute: destination is not a valid Stellar account id"
        )
    server = Server(HORIZON_TESTNET)
    source = Keypair.from_secret(source_secret)
    account = server.load_account(source.public_key)
    tx = (
        TransactionBuilder(
            source_account=account,
            network_passphrase=Network.TESTNET_NETWORK_PASSPHRASE,
            base_fee=100,
        )
        .append_payment_op(
            destination=record.destination,
            asset=Asset.native(),
            amount=str(Decimal(record.amount_xlm)),
        )
        .add_memo(HashMemo(record.memo_hash()))
        .set_timeout(60)
        .build()
    )
    tx.sign(source)
    response = server.submit_transaction(tx)
    return response["hash"]


def verify_tx(tx_hash: str) -> dict:
    resp = requests.get(f"{HORIZON_TESTNET}/transactions/{tx_hash}", timeout=30)
    resp.raise_for_status()
    return resp.json()


def memo_matches(tx: dict, expected_approval_hash: str) -> bool:
    """True if a Horizon tx JSON carries the approval hash as memo.

    Horizon returns hash memos base64-encoded. This is the check any
    third party can run: fetch the transaction, decode the memo, and
    compare it with the hash of the human approval record.
    """
    if tx.get("memo_type") != "hash" or not tx.get("memo"):
        return False
    try:
        memo_hex = base64.b64decode(tx["memo"], validate=True).hex()
    except (ValueError, TypeError):
        return False
    return memo_hex == expected_approval_hash.lower()


def payment_matches(operations: list[dict], destination: str, amount_xlm: str) -> bool:
    """True if the tx operations contain the approved payment itself.

    Checking only the memo is not enough: anyone can copy a public
    memo hash into their own transaction. The payment operation must
    also pay the approved destination the approved amount.
    """
    for op in operations:
        if op.get("type") != "payment":
            continue
        if op.get("asset_type") != "native":
            continue
        if op.get("to") != destination:
            continue
        try:
            if Decimal(op.get("amount", "")) == Decimal(amount_xlm):
                return True
        except Exception:
            continue
    return False


def verify_approval_on_chain(
    tx_hash: str,
    expected_approval_hash: str,
    destination: str | None = None,
    amount_xlm: str | None = None,
) -> dict:
    """Fetch a tx from Horizon and check it against an approval hash.

    When destination/amount are given, also check that the settled
    payment operation matches what was approved — not just the memo.
    """
    tx = verify_tx(tx_hash)
    result = {
        "tx_hash": tx_hash,
        "successful": bool(tx.get("successful")),
        "memo_type": tx.get("memo_type"),
        "memo_matches_approval": memo_matches(tx, expected_approval_hash),
        "explorer": f"https://stellar.expert/explorer/testnet/tx/{tx_hash}",
    }
    if destination is not None and amount_xlm is not None:
        resp = requests.get(
            f"{HORIZON_TESTNET}/transactions/{tx_hash}/operations", timeout=30
        )
        resp.raise_for_status()
        operations = resp.json().get("_embedded", {}).get("records", [])
        result["payment_matches_approval"] = payment_matches(
            operations, destination, amount_xlm
        )
    return result


def secret_from_env() -> str:
    secret = os.environ.get("ORBITGATE_SOURCE_SECRET", "")
    if not secret:
        raise RuntimeError(
            "set ORBITGATE_SOURCE_SECRET to a Stellar *testnet* secret key"
        )
    return secret
