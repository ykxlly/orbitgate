"""OrbitGate CLI.

  python -m orbitgate.cli demo      # full loop on Stellar testnet
  python -m orbitgate.cli propose --destination G... --amount 5 --purpose "..."
  python -m orbitgate.cli approve <id> --by hiroto
  python -m orbitgate.cli reject  <id> --by hiroto
  python -m orbitgate.cli execute <id>   # needs ORBITGATE_SOURCE_SECRET
  python -m orbitgate.cli list
  python -m orbitgate.cli show <id>
  python -m orbitgate.cli verify <id>    # audit chain + on-chain memo check
  python -m orbitgate.cli verify --tx <tx_hash> --approval-hash <hex>
"""
from __future__ import annotations

import argparse
import json
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

import requests
from stellar_sdk import Keypair
from stellar_sdk.exceptions import SdkError

from .approval import ApprovalQueue
from .policy import Proposal
from .stellar_client import (
    execute_payment,
    fund_testnet,
    secret_from_env,
    verify_approval_on_chain,
)

DEFAULT_STATE = Path("orbitgate_state.jsonl")
DEMO_STATE = Path("orbitgate_demo.jsonl")


def _queue(args) -> ApprovalQueue:
    return ApprovalQueue(Path(args.state))


def cmd_demo(_args) -> None:
    """End-to-end: agent proposes, policy escalates, human approves,
    payment settles on Stellar testnet with the approval hash as memo.

    The demo audit log starts fresh on every run, so the demo is
    reproducible: re-running it never trips the daily cap on
    yesterday's demo payments.
    """
    DEMO_STATE.unlink(missing_ok=True)
    source = Keypair.random()
    destination = Keypair.random()
    print("[1] funding testnet accounts via Friendbot")
    fund_testnet(source.public_key)
    fund_testnet(destination.public_key)
    print(f"    agent wallet : {source.public_key}")
    print(f"    payee        : {destination.public_key}")

    queue = ApprovalQueue(DEMO_STATE)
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

    print("[3] human approves (the agent cannot approve its own proposal)")
    record = queue.approve(record.id, approver="demo-human")
    approval_hash = record.record_hash
    print(f"    approval record hash: {approval_hash}")

    print("[4] executing on Stellar testnet (memo = approval hash)")
    tx_hash = execute_payment(record, source.secret)
    record = queue.mark_executed(record.id, tx_hash)
    print(f"    tx hash: {tx_hash}")
    print(f"    explorer: https://stellar.expert/explorer/testnet/tx/{tx_hash}")

    print("[5] verifying on Horizon: memo must equal the approval hash")
    result = verify_approval_on_chain(tx_hash, approval_hash)
    print(f"    successful={result['successful']} "
          f"memo_type={result['memo_type']} "
          f"memo_matches_approval={result['memo_matches_approval']}")
    print(f"    audit chain valid: {queue.verify_chain()}")
    print(json.dumps({"tx_hash": tx_hash,
                      "approval_hash": approval_hash,
                      "source": source.public_key,
                      "destination": destination.public_key}, indent=2))


def cmd_propose(args) -> None:
    try:
        amount = Decimal(args.amount)
    except InvalidOperation:
        sys.exit(f"error: --amount {args.amount!r} is not a number")
    record, verdict = _queue(args).propose(
        Proposal(args.agent, args.destination, amount, args.purpose)
    )
    print(f"id={record.id} status={record.status} verdict={verdict.decision.value}")
    for reason in verdict.reasons:
        print(f"  - {reason}")


def cmd_approve(args) -> None:
    record = _queue(args).approve(args.id, approver=args.by)
    print(f"id={record.id} status={record.status} approver={record.approver}")
    print(f"approval_hash={record.record_hash}")


def cmd_reject(args) -> None:
    record = _queue(args).reject(args.id, approver=args.by)
    print(f"id={record.id} status={record.status} approver={record.approver}")


def cmd_execute(args) -> None:
    queue = _queue(args)
    record = queue.latest(args.id)
    tx_hash = execute_payment(record, secret_from_env())
    queue.mark_executed(args.id, tx_hash)
    print(f"executed tx_hash={tx_hash}")
    print(f"explorer: https://stellar.expert/explorer/testnet/tx/{tx_hash}")


def cmd_list(args) -> None:
    queue = _queue(args)
    seen: dict[str, object] = {}
    for record in queue.records:
        seen[record.id] = record
    if not seen:
        print("(no proposals yet)")
    for record in seen.values():
        print(f"{record.id} {record.status:9s} {record.amount_xlm:>8s} XLM "
              f"-> {record.destination[:8]}... {record.purpose}")
    print(f"committed today (approved+executed, 24h): {queue.committed_today()} XLM")
    print(f"audit chain valid: {queue.verify_chain()}")


def cmd_show(args) -> None:
    queue = _queue(args)
    for record in queue.records:
        if record.id == args.id:
            print(f"{record.status:9s} approver={record.approver} "
                  f"tx={record.tx_hash} hash={record.record_hash[:16]}...")
    record = queue.latest(args.id)
    print(f"agent={record.agent} amount={record.amount_xlm} XLM "
          f"destination={record.destination}")
    print(f"purpose={record.purpose!r} verdict={record.verdict}")
    for reason in record.reasons:
        print(f"  - {reason}")


def cmd_verify(args) -> None:
    if args.tx:
        if not args.approval_hash:
            sys.exit("error: --tx needs --approval-hash <hex>")
        print(json.dumps(
            verify_approval_on_chain(args.tx, args.approval_hash), indent=2))
        return
    if not args.id:
        sys.exit("error: verify needs a proposal id, or --tx with --approval-hash")
    queue = _queue(args)
    print(f"audit chain valid: {queue.verify_chain()} "
          f"({len(queue.records)} records)")
    record = queue.latest(args.id)
    print(f"id={record.id} status={record.status}")
    if record.status == "executed" and record.tx_hash:
        # The memo carries the *approval* record hash, which is the
        # record just before the executed transition.
        history = [r for r in queue.records if r.id == args.id]
        approval = next(r for r in reversed(history) if r.status == "approved")
        result = verify_approval_on_chain(
            record.tx_hash, approval.record_hash,
            destination=record.destination, amount_xlm=record.amount_xlm,
        )
        print(json.dumps(result, indent=2))
    else:
        print("not executed yet: nothing to check on-chain")


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="orbitgate",
        description="Approval-gated agent payments on Stellar. "
                    "Agents propose, humans approve, every approval is "
                    "hash-chained and stamped into the tx memo.",
    )
    parser.add_argument("--state", default=str(DEFAULT_STATE),
                        help="audit-log JSONL path (default: %(default)s)")
    # Also accept --state after the subcommand: orbitgate list --state f
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--state", default=argparse.SUPPRESS,
                        help="audit-log JSONL path")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("demo", parents=[common], help="full loop on Stellar testnet").set_defaults(func=cmd_demo)
    p = sub.add_parser("propose", parents=[common], help="agent proposes a payment")
    p.add_argument("--agent", default="agent")
    p.add_argument("--destination", required=True)
    p.add_argument("--amount", required=True, help="amount in XLM, e.g. 5 or 0.5")
    p.add_argument("--purpose", required=True)
    p.set_defaults(func=cmd_propose)
    for name, func, helptext in (
        ("approve", cmd_approve, "human approves a pending proposal"),
        ("reject", cmd_reject, "human rejects a pending proposal"),
    ):
        p = sub.add_parser(name, parents=[common], help=helptext)
        p.add_argument("id")
        p.add_argument("--by", required=True, help="approver identity (not the agent)")
        p.set_defaults(func=func)
    p = sub.add_parser("execute", parents=[common], help="execute an approved payment (testnet)")
    p.add_argument("id")
    p.set_defaults(func=cmd_execute)
    sub.add_parser("list", parents=[common], help="list proposals and audit-chain status").set_defaults(func=cmd_list)
    p = sub.add_parser("show", parents=[common], help="show one proposal's full history")
    p.add_argument("id")
    p.set_defaults(func=cmd_show)
    p = sub.add_parser("verify", parents=[common], help="verify audit chain and on-chain memo")
    p.add_argument("id", nargs="?")
    p.add_argument("--tx", help="transaction hash to check on Horizon")
    p.add_argument("--approval-hash", help="expected approval record hash (hex)")
    p.set_defaults(func=cmd_verify)
    args = parser.parse_args()
    try:
        args.func(args)
    except (KeyError, ValueError, RuntimeError,
            requests.RequestException, SdkError) as exc:
        sys.exit(f"error: {exc}")


if __name__ == "__main__":
    main()
