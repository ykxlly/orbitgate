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
import os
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
            for lineno, line in enumerate(path.read_text().splitlines(), start=1):
                if not line.strip():
                    continue
                try:
                    self.records.append(Record(**json.loads(line)))
                except (json.JSONDecodeError, TypeError) as exc:
                    # Fail loudly with the location: silently skipping a
                    # record would break the chain in a way that looks
                    # like tampering, and guessing is worse than stopping.
                    raise ValueError(
                        f"audit log {path} line {lineno} is unreadable "
                        f"({exc}); refusing to load a partial history"
                    ) from exc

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
            fh.flush()
            os.fsync(fh.fileno())  # approval must survive a crash
        return record

    def latest(self, record_id: str) -> Record:
        """Most recent record for a proposal id (its current state)."""
        for record in reversed(self.records):
            if record.id == record_id:
                return record
        raise KeyError(f"unknown proposal id: {record_id}")

    # Backwards-compatible alias.
    _latest = latest

    def committed_today(self) -> Decimal:
        """XLM committed in the last 24h: executed *and* approved.

        Approved-but-not-yet-executed payments reserve budget.
        Counting only executed payments would let an agent queue many
        proposals while the spent total still reads zero, then execute
        them all past the daily cap.
        """
        day_start = time.time() - 24 * 3600
        total = Decimal("0")
        seen: set[str] = set()
        for record in reversed(self.records):
            if record.id in seen:
                continue
            seen.add(record.id)
            if record.status in ("approved", "executed") and record.created_at >= day_start:
                total += Decimal(record.amount_xlm)
        return total

    # Kept for compatibility; semantics are "committed", see above.
    spent_today = committed_today

    def _check_fresh(self, record: Record, action: str) -> None:
        age = time.time() - record.created_at
        if age > self.policy.approval_ttl_seconds:
            raise ValueError(
                f"proposal {record.id} is {int(age)}s old, past the "
                f"{self.policy.approval_ttl_seconds}s approval TTL; "
                f"refusing to {action} on stale consent — re-propose instead"
            )

    @staticmethod
    def _check_approver(record: Record, approver: str) -> None:
        if not approver.strip():
            raise ValueError("approver identity is required")
        if approver.strip() == record.agent.strip():
            raise ValueError(
                "separation of duties: the proposing agent cannot "
                "approve or reject its own proposal"
            )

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
            # format(..., "f") so 1e1 is stored as "10", never "1E+1".
            amount_xlm=format(proposal.amount_xlm, "f"),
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
        record = self.latest(record_id)
        if record.status != "pending":
            raise ValueError(f"proposal {record_id} is {record.status}, not pending")
        self._check_approver(record, approver)
        self._check_fresh(record, "approve")
        # Re-check the daily cap at approval time. Pending proposals do
        # not reserve budget, so without this an agent could queue many
        # proposals under the cap and have them all approved past it.
        committed = self.committed_today()
        if committed + Decimal(record.amount_xlm) > self.policy.daily_cap:
            raise ValueError(
                f"approving {record.amount_xlm} XLM would exceed the daily "
                f"cap {self.policy.daily_cap} XLM (already committed "
                f"today: {committed} XLM)"
            )
        return self._transition(record, "approved", approver=approver)

    def reject(self, record_id: str, approver: str) -> Record:
        record = self.latest(record_id)
        if record.status != "pending":
            raise ValueError(f"proposal {record_id} is {record.status}, not pending")
        self._check_approver(record, approver)
        return self._transition(record, "rejected", approver=approver)

    def mark_executed(self, record_id: str, tx_hash: str) -> Record:
        record = self.latest(record_id)
        if record.status != "approved":
            raise ValueError(
                f"proposal {record_id} is {record.status}; only approved "
                "proposals may move money"
            )
        self._check_fresh(record, "execute")
        if not self.verify_chain():
            raise ValueError(
                "audit chain is broken; refusing to execute on a "
                "tampered history"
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
