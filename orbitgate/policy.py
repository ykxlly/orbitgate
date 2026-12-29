"""Deterministic payment policy for AI-agent spending.

An agent may *propose* a payment. It may never decide alone whether
money moves. Every proposal is checked against a small, auditable
policy before a human ever sees it, and anything above the auto-approve
threshold stops in the approval queue.

The policy is intentionally boring: caps, an allowlist, a threshold,
and input validation. No ML, no heuristics — a spending gate should
be predictable enough that a human can reason about every verdict.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum

from .strkey import is_valid_account_id

# Stellar amounts are int64 stroops: 1 XLM = 10^7 stroops, so any
# amount with more than 7 decimal places cannot settle on-chain.
MAX_DECIMAL_PLACES = 7


class Decision(str, Enum):
    AUTO_APPROVE = "auto_approve"
    NEEDS_HUMAN = "needs_human"
    DENY = "deny"


@dataclass(frozen=True)
class Policy:
    """Spending limits for one agent wallet. Amounts are in XLM."""

    max_per_tx: Decimal = Decimal("50")
    daily_cap: Decimal = Decimal("100")
    auto_approve_below: Decimal = Decimal("1")
    # Empty allowlist means "any destination, but always ask a human".
    allowlist: frozenset[str] = field(default_factory=frozenset)
    # A pending proposal older than this can no longer be approved,
    # and an approval older than this can no longer be executed.
    # Stale consent is not consent.
    approval_ttl_seconds: int = 3600

    def __post_init__(self) -> None:
        for name in ("max_per_tx", "daily_cap", "auto_approve_below"):
            value = getattr(self, name)
            if not value.is_finite() or value <= 0:
                raise ValueError(f"{name} must be a positive finite amount")
        if self.auto_approve_below > self.max_per_tx:
            raise ValueError("auto_approve_below must not exceed max_per_tx")
        if self.max_per_tx > self.daily_cap:
            raise ValueError("max_per_tx must not exceed daily_cap")
        if self.approval_ttl_seconds <= 0:
            raise ValueError("approval_ttl_seconds must be positive")
        for address in self.allowlist:
            if not is_valid_account_id(address):
                raise ValueError(f"allowlist entry is not a valid account id: {address!r}")


@dataclass(frozen=True)
class Proposal:
    agent: str
    destination: str
    amount_xlm: Decimal
    purpose: str


@dataclass(frozen=True)
class Verdict:
    decision: Decision
    reasons: tuple[str, ...]


def _decimal_places(amount: Decimal) -> int:
    exponent = amount.as_tuple().exponent
    return max(0, -exponent)


def evaluate(proposal: Proposal, policy: Policy, committed_today: Decimal) -> Verdict:
    """Judge one proposal.

    ``committed_today`` is everything already approved or executed in
    the last 24 hours — approved-but-not-yet-executed payments reserve
    budget, so queueing many proposals cannot bypass the daily cap.
    """
    amount = proposal.amount_xlm
    if not amount.is_finite():
        return Verdict(Decision.DENY, ("amount must be a finite number",))
    if amount <= 0:
        return Verdict(Decision.DENY, ("amount must be positive",))
    if _decimal_places(amount) > MAX_DECIMAL_PLACES:
        return Verdict(
            Decision.DENY,
            (f"amount has more than {MAX_DECIMAL_PLACES} decimal places; "
             "Stellar settles in stroops (1 XLM = 10^7 stroops)"),
        )
    if not proposal.agent.strip():
        return Verdict(Decision.DENY, ("agent identity is required",))
    if not proposal.purpose.strip():
        return Verdict(Decision.DENY, ("purpose is required: no purpose, no payment",))
    if not is_valid_account_id(proposal.destination):
        return Verdict(
            Decision.DENY,
            ("destination is not a valid Stellar account id (StrKey checksum failed)",),
        )
    if amount > policy.max_per_tx:
        return Verdict(
            Decision.DENY,
            (f"amount {amount} XLM exceeds per-transaction cap "
             f"{policy.max_per_tx} XLM",),
        )
    if committed_today + amount > policy.daily_cap:
        return Verdict(
            Decision.DENY,
            (f"daily cap {policy.daily_cap} XLM would be exceeded "
             f"(already committed today: {committed_today} XLM)",),
        )

    reasons: list[str] = []
    if amount >= policy.auto_approve_below:
        reasons.append(
            f"amount {amount} XLM is at or above the "
            f"auto-approve threshold {policy.auto_approve_below} XLM"
        )
    if policy.allowlist and proposal.destination not in policy.allowlist:
        reasons.append("destination is not on the allowlist")
    if not policy.allowlist:
        reasons.append("no allowlist configured: every destination needs a human")

    if reasons:
        return Verdict(Decision.NEEDS_HUMAN, tuple(reasons))
    return Verdict(Decision.AUTO_APPROVE, ("within all limits and allowlisted",))
