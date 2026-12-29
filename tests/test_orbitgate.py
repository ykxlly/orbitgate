from decimal import Decimal
from pathlib import Path

import pytest

from orbitgate.approval import ApprovalQueue
from orbitgate.policy import Decision, Policy, Proposal, evaluate
from orbitgate.stellar_client import execute_payment

DEST = "G" + "A" * 55


def proposal(amount="5", dest=DEST, purpose="pay for data"):
    return Proposal("agent-1", dest, Decimal(amount), purpose)


def test_large_payment_needs_human():
    verdict = evaluate(proposal("5"), Policy(), Decimal("0"))
    assert verdict.decision is Decision.NEEDS_HUMAN


def test_small_allowlisted_payment_auto_approves():
    policy = Policy(allowlist=frozenset({DEST}))
    verdict = evaluate(proposal("0.5"), policy, Decimal("0"))
    assert verdict.decision is Decision.AUTO_APPROVE


def test_small_unlisted_payment_needs_human():
    policy = Policy(allowlist=frozenset({"G" + "B" * 55}))
    verdict = evaluate(proposal("0.5"), policy, Decimal("0"))
    assert verdict.decision is Decision.NEEDS_HUMAN


def test_over_per_tx_cap_denied():
    verdict = evaluate(proposal("51"), Policy(), Decimal("0"))
    assert verdict.decision is Decision.DENY


def test_over_daily_cap_denied():
    verdict = evaluate(proposal("5"), Policy(), Decimal("96"))
    assert verdict.decision is Decision.DENY


def test_no_purpose_denied():
    verdict = evaluate(proposal("0.5", purpose="  "), Policy(), Decimal("0"))
    assert verdict.decision is Decision.DENY


def test_queue_lifecycle_and_chain(tmp_path: Path):
    queue = ApprovalQueue(tmp_path / "q.jsonl")
    record, _ = queue.propose(proposal())
    assert record.status == "pending"
    with pytest.raises(ValueError):
        queue.mark_executed(record.id, "deadbeef")  # not approved yet
    record = queue.approve(record.id, approver="hiroto")
    assert record.status == "approved"
    assert len(record.memo_hash()) == 32
    record = queue.mark_executed(record.id, "abc123")
    assert record.status == "executed"
    assert queue.verify_chain()
    assert queue.spent_today() == Decimal("5")


def test_chain_detects_tampering(tmp_path: Path):
    path = tmp_path / "q.jsonl"
    queue = ApprovalQueue(path)
    record, _ = queue.propose(proposal())
    queue.approve(record.id, approver="hiroto")
    text = path.read_text().replace('"amount_xlm": "5"', '"amount_xlm": "500"')
    path.write_text(text)
    assert not ApprovalQueue(path).verify_chain()


def test_execute_refuses_unapproved(tmp_path: Path):
    queue = ApprovalQueue(tmp_path / "q.jsonl")
    record, _ = queue.propose(proposal())
    with pytest.raises(ValueError):
        execute_payment(record, "S" + "A" * 55)
