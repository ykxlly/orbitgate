"""OrbitGate CLI.

  python -m orbitgate.cli demo      # full loop on Stellar testnet
  python -m orbitgate.cli propose --destination G... --amount 5 --purpose "..."
  python -m orbitgate.cli approve <id> --by hiroto
  python -m orbitgate.cli execute <id>   # needs ORBITGATE_SOURCE_SECRET
  python -m orbitgate.cli list
"""
from __future__ import annotations

import argparse
import json
from decimal import Decimal
from pathlib import Path

from stellar_sdk import Keypair

from .approval import ApprovalQueue
from .policy import Proposal
from .stellar_client import execute_payment, fund_testnet, secret_from_env, verify_tx

STATE = Path("orbitgate_state.jsonl")


def _queue() -> ApprovalQueue:
    return ApprovalQueue(STATE)


def cmd_demo(_args) -> None:
    """End-to-end: agent proposes, policy escalates, human approves,
    payment settles on Stellar testnet with the approval hash as memo."""
    source = Keypair.random()
    destination = Keypair.random()
    print(f"[1] funding testnet accounts via Friendbot")
    fund_testnet(source.public_key)
    fund_testnet(destination.public_key)
    print(f"    agent wallet : {source.public_key}")
    print(f"    payee        : {destination.public_key}")

    queue = ApprovalQueue(Path("orbitgate_demo.jsonl"))
    print("[2] agent proposes a 5 XLM payment")
    record, verdict = queue.propose(
        Proposal(
            agent="demo-agent",
            destination=destination.public_key,
            amount_xlm=Decimal("5"),
            purpose="pay for one API data pull",
        )
    )
    print(f"    policy verdict: {verdict.decision.value} — {'; '.join(verdict.reasons)}")
    assert record.status == "pending", "5 XLM must not auto-approve"

    print("[3] human approves")
    record = queue.approve(record.id, approver="demo-human")
    print(f"    approval record hash: {record.record_hash}")

    print("[4] executing on Stellar testnet (memo = approval hash)")
    tx_hash = execute_payment(record, source.secret)
    record = queue.mark_executed(record.id, tx_hash)
    print(f"    tx hash: {tx_hash}")
    print(f"    explorer: https://stellar.expert/explorer/testnet/tx/{tx_hash}")

    print("[5] verifying on Horizon")
    tx = verify_tx(tx_hash)
    print(f"    successful={tx['successful']} memo_type={tx['memo_type']} "
          f"memo={tx.get('memo')}")
    print(f"    audit chain valid: {queue.verify_chain()}")
    print(json.dumps({"tx_hash": tx_hash,
                      "approval_hash": record.record_hash,
                      "source": source.public_key,
                      "destination": destination.public_key}, indent=2))


def cmd_propose(args) -> None:
    record, verdict = _queue().propose(
        Proposal(args.agent, args.destination, Decimal(args.amount), args.purpose)
    )
    print(f"id={record.id} status={record.status} verdict={verdict.decision.value}")
    for reason in verdict.reasons:
        print(f"  - {reason}")


def cmd_approve(args) -> None:
    record = _queue().approve(args.id, approver=args.by)
    print(f"id={record.id} status={record.status} approver={record.approver}")


def cmd_execute(args) -> None:
    queue = _queue()
    record = queue._latest(args.id)
    tx_hash = execute_payment(record, secret_from_env())
    queue.mark_executed(args.id, tx_hash)
    print(f"executed tx_hash={tx_hash}")


def cmd_list(_args) -> None:
    queue = _queue()
    seen: dict[str, object] = {}
    for record in queue.records:
        seen[record.id] = record
    for record in seen.values():
        print(f"{record.id} {record.status:9s} {record.amount_xlm:>8s} XLM "
              f"-> {record.destination[:8]}... {record.purpose}")
    print(f"audit chain valid: {queue.verify_chain()}")


def main() -> None:
    parser = argparse.ArgumentParser(prog="orbitgate")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("demo").set_defaults(func=cmd_demo)
    p = sub.add_parser("propose")
    p.add_argument("--agent", default="agent")
    p.add_argument("--destination", required=True)
    p.add_argument("--amount", required=True)
    p.add_argument("--purpose", required=True)
    p.set_defaults(func=cmd_propose)
    p = sub.add_parser("approve")
    p.add_argument("id")
    p.add_argument("--by", required=True)
    p.set_defaults(func=cmd_approve)
    p = sub.add_parser("execute")
    p.add_argument("id")
    p.set_defaults(func=cmd_execute)
    sub.add_parser("list").set_defaults(func=cmd_list)
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
