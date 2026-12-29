"""Stellar testnet execution.

The only place money moves. It refuses to run unless the approval
record is in `approved` state, and it writes the approval record's
hash into the transaction memo so anyone can verify on Horizon that
this payment corresponds to that human decision.
"""
from __future__ import annotations

import os
from decimal import Decimal

import requests
from stellar_sdk import Asset, HashMemo, Keypair, Network, Server, TransactionBuilder

from .approval import Record

HORIZON_TESTNET = "https://horizon-testnet.stellar.org"
FRIENDBOT = "https://friendbot.stellar.org"


def fund_testnet(public_key: str) -> None:
    """Create + fund a testnet account via Friendbot (test XLM only)."""
    resp = requests.get(FRIENDBOT, params={"addr": public_key}, timeout=30)
    if resp.status_code not in (200, 400):  # 400 = already funded
        resp.raise_for_status()


def execute_payment(record: Record, source_secret: str) -> str:
    """Send the approved payment on Stellar testnet. Returns tx hash."""
    if record.status != "approved":
        raise ValueError(
            f"refusing to execute: proposal is {record.status}, not approved"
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


def secret_from_env() -> str:
    secret = os.environ.get("ORBITGATE_SOURCE_SECRET", "")
    if not secret:
        raise RuntimeError(
            "set ORBITGATE_SOURCE_SECRET to a Stellar *testnet* secret key"
        )
    return secret
