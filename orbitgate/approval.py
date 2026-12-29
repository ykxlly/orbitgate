"""Hash-chained approval queue.

Every state change (proposed -> approved/rejected -> executed) is
appended to an audit log where each record carries the SHA-256 of the
previous one. Tampering with history breaks the chain, and the hash of
the approval record is what gets written into the Stellar transaction
memo, so an on-chain payment can be traced back to the exact human
decision that authorised it.
"""
from __future__ import annotations

import hashlib
import json
import time
import uuid
from dataclasses import asdict, dataclass
from decimal import Decimal
from pathlib import Path

from .policy import Decision, Policy, Proposal, Verdict, evaluate

GENESIS = "0" * 64


def _hash(payload: dict) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


@dataclass
class Record:
    id: str
    status: str  # pending | approved | rejected | executed | denied
    agent: str
    destination: str
    amount_xlm: str
    purpose: str
    verdict: str
    reasons: list[str]
    approver: str | None
    tx_hash: str | None
    prev_hash: str
    record_hash: str
    created_at: float

    def memo_hash(self) -> bytes:
        """32-byte hash for the Stellar memo: binds payment to approval."""
        return bytes.fromhex(self.record_hash)


class ApprovalQueue:
    def __init__(self, path: Path, policy: Policy | None = None):
        self.path = path
        self.policy = policy or Policy()
        self.records: list[Record] = []
        if path.exists():
            for line in path.read_text().splitlines():
                if line.strip():
                    self.records.append(Record(**json.loads(line)))

    # -- internals -----------------------------------------------------
    def _append(self, **fields) -> Record:
        prev = self.records[-1].record_hash if self.records else GENESIS
        base = dict(fields)
        base.setdefault("id", uuid.uuid4().hex[:12])
        base.setdefault("approver", None)
        base.setdefault("tx_hash", None)
        base["created_at"] = time.time()
        base["prev_hash"] = prev
        record = Record(record_hash=_hash(base), **base)
        self.records.append(record)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a") as fh:
            fh.write(json.dumps(asdict(record)) + "\n")
        return record

    def _latest(self, record_id: str) -> Record:
        for record in reversed(self.records):
            if record.id == record_id:
                return record
        raise KeyError(f"unknown proposal id: {record_id}")

    def spent_today(self) -> Decimal:
        day_start = time.time() - 24 * 3600
        total = Decimal("0")
        seen: set[str] = set()
        for record in reversed(self.records):
            if record.id in seen:
                continue
            seen.add(record.id)
            if record.status == "executed" and record.created_at >= day_start:
                total += Decimal(record.amount_xlm)
        return total

    # -- public API ----------------------------------------------------
    def propose(self, proposal: Proposal) -> tuple[Record, Verdict]:
        verdict = evaluate(proposal, self.policy, self.spent_today())
        status = {
            Decision.DENY: "denied",
            Decision.AUTO_APPROVE: "approved",
            Decision.NEEDS_HUMAN: "pending",
        }[verdict.decision]
        record = self._append(
            status=status,
            agent=proposal.agent,
            destination=proposal.destination,
            amount_xlm=str(proposal.amount_xlm),
            purpose=proposal.purpose,
            verdict=verdict.decision.value,
            reasons=list(verdict.reasons),
        )
        if status == "approved":
            record = self._transition(record, "approved", approver="policy:auto")
        return record, verdict

    def _transition(self, record: Record, status: str, **extra) -> Record:
        fields = asdict(record)
        fields.pop("record_hash")
        fields.pop("prev_hash")
        fields.pop("created_at")
        fields.update(status=status, **extra)
        return self._append(**fields)

    def approve(self, record_id: str, approver: str) -> Record:
        record = self._latest(record_id)
        if record.status != "pending":
            raise ValueError(f"proposal {record_id} is {record.status}, not pending")
        return self._transition(record, "approved", approver=approver)

    def reject(self, record_id: str, approver: str) -> Record:
        record = self._latest(record_id)
        if record.status != "pending":
            raise ValueError(f"proposal {record_id} is {record.status}, not pending")
        return self._transition(record, "rejected", approver=approver)

    def mark_executed(self, record_id: str, tx_hash: str) -> Record:
        record = self._latest(record_id)
        if record.status != "approved":
            raise ValueError(
                f"proposal {record_id} is {record.status}; only approved "
                "proposals may move money"
            )
        return self._transition(record, "executed", tx_hash=tx_hash)

    def verify_chain(self) -> bool:
        prev = GENESIS
        for record in self.records:
            if record.prev_hash != prev:
                return False
            payload = asdict(record)
            claimed = payload.pop("record_hash")
            if _hash(payload) != claimed:
                return False
            prev = claimed
        return True
