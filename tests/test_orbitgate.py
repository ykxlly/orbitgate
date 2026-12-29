import base64
from decimal import Decimal
from pathlib import Path

import pytest

from orbitgate.approval import ApprovalQueue
from orbitgate.policy import Decision, Policy, Proposal, evaluate
from orbitgate.stellar_client import execute_payment, memo_matches, payment_matches

# Real (testnet) account ids: policy validation checks the StrKey
# checksum, so test fixtures must be genuinely valid addresses.
DEST = "GDVT6ILR42GT3SA4QCZ37LRIZI4NFFF27I3JP22XT3JPIRZDRSP2PSAC"
OTHER = "GDEVGM4UTF7V2VLR2YWTKM2DCBLFZOU446OY6WQUG6HZW5LH7XIR2DVS"


def proposal(amount="5", dest=DEST, purpose="pay for data", agent="agent-1"):
    return Proposal(agent, dest, Decimal(amount), purpose)


# -- policy: escalation and caps --------------------------------------

def test_large_payment_needs_human():
    verdict = evaluate(proposal("5"), Policy(), Decimal("0"))
    assert verdict.decision is Decision.NEEDS_HUMAN


def test_small_allowlisted_payment_auto_approves():
    policy = Policy(allowlist=frozenset({DEST}))
    verdict = evaluate(proposal("0.5"), policy, Decimal("0"))
    assert verdict.decision is Decision.AUTO_APPROVE


def test_small_unlisted_payment_needs_human():
    policy = Policy(allowlist=frozenset({OTHER}))
    verdict = evaluate(proposal("0.5"), policy, Decimal("0"))
    assert verdict.decision is Decision.NEEDS_HUMAN


def test_over_per_tx_cap_denied():
    verdict = evaluate(proposal("51"), Policy(), Decimal("0"))
    assert verdict.decision is Decision.DENY


def test_over_daily_cap_denied():
    verdict = evaluate(proposal("5"), Policy(), Decimal("96"))
    assert verdict.decision is Decision.DENY


def test_exactly_at_caps_is_allowed_to_escalate():
    # 50 == per-tx cap and 50 + 50 == daily cap: not over, so it
    # escalates to a human instead of being denied.
    verdict = evaluate(proposal("50"), Policy(), Decimal("50"))
    assert verdict.decision is Decision.NEEDS_HUMAN


def test_at_auto_approve_threshold_needs_human():
    policy = Policy(allowlist=frozenset({DEST}))
    verdict = evaluate(proposal("1"), policy, Decimal("0"))
    assert verdict.decision is Decision.NEEDS_HUMAN


# -- policy: input validation ------------------------------------------

def test_no_purpose_denied():
    verdict = evaluate(proposal("0.5", purpose="  "), Policy(), Decimal("0"))
    assert verdict.decision is Decision.DENY


def test_zero_and_negative_denied():
    for amount in ("0", "-5"):
        verdict = evaluate(proposal(amount), Policy(), Decimal("0"))
        assert verdict.decision is Decision.DENY


def test_non_finite_amount_denied_not_crash():
    for amount in ("NaN", "Infinity", "-Infinity"):
        verdict = evaluate(proposal(amount), Policy(), Decimal("0"))
        assert verdict.decision is Decision.DENY


def test_sub_stroop_amount_denied():
    # 8 decimal places cannot settle: Stellar precision is 7.
    verdict = evaluate(proposal("0.00000001"), Policy(), Decimal("0"))
    assert verdict.decision is Decision.DENY
    verdict = evaluate(proposal("0.0000001"), Policy(), Decimal("0"))
    assert verdict.decision is not Decision.DENY


def test_invalid_destination_denied():
    bad_checksum = DEST[:-1] + ("A" if DEST[-1] != "A" else "B")
    for dest in (bad_checksum, DEST.lower(), "G" + "A" * 55, "", "not-an-address"):
        verdict = evaluate(proposal("0.5", dest=dest), Policy(), Decimal("0"))
        assert verdict.decision is Decision.DENY, dest


def test_invalid_policy_rejected_at_construction():
    with pytest.raises(ValueError):
        Policy(max_per_tx=Decimal("0"))
    with pytest.raises(ValueError):
        Policy(auto_approve_below=Decimal("60"))  # above per-tx cap
    with pytest.raises(ValueError):
        Policy(max_per_tx=Decimal("200"))  # above daily cap
    with pytest.raises(ValueError):
        Policy(allowlist=frozenset({"G" + "A" * 55}))  # bad checksum


# -- queue lifecycle ----------------------------------------------------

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
    assert queue.committed_today() == Decimal("5")


def test_reject_lifecycle(tmp_path: Path):
    queue = ApprovalQueue(tmp_path / "q.jsonl")
    record, _ = queue.propose(proposal())
    record = queue.reject(record.id, approver="hiroto")
    assert record.status == "rejected"
    with pytest.raises(ValueError):
        queue.approve(record.id, approver="hiroto")  # no longer pending
    with pytest.raises(ValueError):
        queue.mark_executed(record.id, "abc123")
    assert queue.committed_today() == Decimal("0")
    assert queue.verify_chain()


def test_agent_cannot_approve_own_proposal(tmp_path: Path):
    queue = ApprovalQueue(tmp_path / "q.jsonl")
    record, _ = queue.propose(proposal(agent="agent-1"))
    with pytest.raises(ValueError, match="separation of duties"):
        queue.approve(record.id, approver="agent-1")
    with pytest.raises(ValueError, match="separation of duties"):
        queue.reject(record.id, approver="agent-1")
    with pytest.raises(ValueError):
        queue.approve(record.id, approver="  ")
    assert queue.latest(record.id).status == "pending"


def test_double_approval_refused(tmp_path: Path):
    queue = ApprovalQueue(tmp_path / "q.jsonl")
    record, _ = queue.propose(proposal())
    queue.approve(record.id, approver="hiroto")
    with pytest.raises(ValueError):
        queue.approve(record.id, approver="hiroto")


def test_approved_payments_reserve_daily_budget(tmp_path: Path):
    """Queueing proposals must not bypass the daily cap.

    Regression: counting only *executed* payments let an agent queue
    three 50 XLM proposals (spent reads 0), get them approved, and
    execute 150 XLM against a 100 XLM daily cap.
    """
    queue = ApprovalQueue(tmp_path / "q.jsonl")
    first, _ = queue.propose(proposal("50"))
    second, _ = queue.propose(proposal("50"))
    queue.approve(first.id, approver="hiroto")
    queue.approve(second.id, approver="hiroto")
    assert queue.committed_today() == Decimal("100")
    third, verdict = queue.propose(proposal("50"))
    assert verdict.decision is Decision.DENY
    assert third.status == "denied"


def test_queued_proposals_cannot_be_approved_past_daily_cap(tmp_path: Path):
    """Pending proposals reserve nothing, so approval re-checks the cap.

    Regression: queueing ten 50 XLM proposals against a 100 XLM daily
    cap all passed propose(); approving them all must stop at 100.
    """
    queue = ApprovalQueue(tmp_path / "q.jsonl")
    ids = [queue.propose(proposal("50"))[0].id for _ in range(3)]
    queue.approve(ids[0], approver="hiroto")
    queue.approve(ids[1], approver="hiroto")
    with pytest.raises(ValueError, match="daily cap"):
        queue.approve(ids[2], approver="hiroto")
    assert queue.committed_today() == Decimal("100")


def test_scientific_notation_amount_stored_plain(tmp_path: Path):
    queue = ApprovalQueue(tmp_path / "q.jsonl")
    record, _ = queue.propose(proposal("1e1"))
    assert record.amount_xlm == "10"


def test_stale_approval_refused(tmp_path: Path):
    queue = ApprovalQueue(tmp_path / "q.jsonl")
    record, _ = queue.propose(proposal())
    record.created_at -= queue.policy.approval_ttl_seconds + 1
    with pytest.raises(ValueError, match="stale consent"):
        queue.approve(record.id, approver="hiroto")


def test_stale_execution_refused(tmp_path: Path):
    queue = ApprovalQueue(tmp_path / "q.jsonl")
    record, _ = queue.propose(proposal())
    record = queue.approve(record.id, approver="hiroto")
    record.created_at -= queue.policy.approval_ttl_seconds + 1
    with pytest.raises(ValueError, match="stale consent"):
        queue.mark_executed(record.id, "abc123")


def test_auto_approved_small_payment(tmp_path: Path):
    policy = Policy(allowlist=frozenset({DEST}))
    queue = ApprovalQueue(tmp_path / "q.jsonl", policy=policy)
    record, verdict = queue.propose(proposal("0.5"))
    assert verdict.decision is Decision.AUTO_APPROVE
    assert record.status == "approved"
    assert record.approver == "policy:auto"
    assert queue.verify_chain()


def test_chain_detects_tampering(tmp_path: Path):
    path = tmp_path / "q.jsonl"
    queue = ApprovalQueue(path)
    record, _ = queue.propose(proposal())
    queue.approve(record.id, approver="hiroto")
    text = path.read_text().replace('"amount_xlm": "5"', '"amount_xlm": "500"')
    path.write_text(text)
    assert not ApprovalQueue(path).verify_chain()


def test_chain_detects_deleted_record(tmp_path: Path):
    path = tmp_path / "q.jsonl"
    queue = ApprovalQueue(path)
    record, _ = queue.propose(proposal())
    queue.approve(record.id, approver="hiroto")
    lines = path.read_text().splitlines()
    path.write_text("\n".join(lines[1:]) + "\n")  # drop the proposal
    assert not ApprovalQueue(path).verify_chain()


def test_queue_reloads_from_disk(tmp_path: Path):
    path = tmp_path / "q.jsonl"
    queue = ApprovalQueue(path)
    record, _ = queue.propose(proposal())
    queue.approve(record.id, approver="hiroto")
    reloaded = ApprovalQueue(path)
    assert reloaded.latest(record.id).status == "approved"
    assert reloaded.verify_chain()


# -- execution layer ------------------------------------------------------

def test_execute_refuses_unapproved(tmp_path: Path):
    queue = ApprovalQueue(tmp_path / "q.jsonl")
    record, _ = queue.propose(proposal())
    with pytest.raises(ValueError):
        execute_payment(record, "S" + "A" * 55)


def test_corrupt_audit_log_fails_loudly(tmp_path: Path):
    path = tmp_path / "q.jsonl"
    queue = ApprovalQueue(path)
    queue.propose(proposal())
    with path.open("a") as fh:
        fh.write('{"id": "truncated')  # crash mid-write
    with pytest.raises(ValueError, match="line 2"):
        ApprovalQueue(path)


def test_friendbot_retries_then_succeeds(monkeypatch):
    import orbitgate.stellar_client as client

    calls = {"n": 0}

    class Resp:
        def __init__(self, status):
            self.status_code = status

        def raise_for_status(self):
            raise client.requests.HTTPError(f"{self.status_code}")

    def flaky_get(url, params, timeout):
        calls["n"] += 1
        return Resp(429 if calls["n"] < 3 else 200)

    monkeypatch.setattr(client.requests, "get", flaky_get)
    monkeypatch.setattr(client.time, "sleep", lambda _s: None)
    client.fund_testnet(DEST)
    assert calls["n"] == 3


def test_memo_matches_horizon_encoding():
    approval_hash = "11614dc31249ee07ac9f713175dac7567b458e475cc4bf11e35a4fdf44c29900"
    tx = {
        "memo_type": "hash",
        "memo": base64.b64encode(bytes.fromhex(approval_hash)).decode(),
    }
    assert memo_matches(tx, approval_hash)
    assert not memo_matches(tx, "0" * 64)
    assert not memo_matches({"memo_type": "text", "memo": "hello"}, approval_hash)
    assert not memo_matches({"memo_type": "hash", "memo": "!!!not-base64!!!"}, approval_hash)
    assert not memo_matches({}, approval_hash)


def test_payment_matches_checks_destination_and_amount():
    ops = [{"type": "payment", "asset_type": "native",
            "to": DEST, "amount": "5.0000000"}]
    assert payment_matches(ops, DEST, "5")
    # A copied memo on someone else's payment must not verify.
    assert not payment_matches(ops, OTHER, "5")
    assert not payment_matches(ops, DEST, "1000")
    assert not payment_matches([], DEST, "5")
    issued = [{"type": "payment", "asset_type": "credit_alphanum4",
               "to": DEST, "amount": "5"}]
    assert not payment_matches(issued, DEST, "5")
