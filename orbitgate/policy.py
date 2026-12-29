"""Deterministic payment policy for AI-agent spending.

An agent may *propose* a payment. It may never decide alone whether
money moves. Every proposal is checked against a small, auditable
policy before a human ever sees it, and anything above the auto-approve
threshold stops in the approval queue.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum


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


def evaluate(proposal: Proposal, policy: Policy, spent_today: Decimal) -> Verdict:
    reasons: list[str] = []

    if proposal.amount_xlm <= 0:
        return Verdict(Decision.DENY, ("amount must be positive",))
    if not proposal.purpose.strip():
        return Verdict(Decision.DENY, ("purpose is required: no purpose, no payment",))
    if proposal.amount_xlm > policy.max_per_tx:
        return Verdict(
            Decision.DENY,
            (f"amount {proposal.amount_xlm} XLM exceeds per-transaction cap "
             f"{policy.max_per_tx} XLM",),
        )
    if spent_today + proposal.amount_xlm > policy.daily_cap:
        return Verdict(
            Decision.DENY,
            (f"daily cap {policy.daily_cap} XLM would be exceeded "
             f"(spent today: {spent_today} XLM)",),
        )

    if proposal.amount_xlm >= policy.auto_approve_below:
        reasons.append(
            f"amount {proposal.amount_xlm} XLM is at or above the "
            f"auto-approve threshold {policy.auto_approve_below} XLM"
        )
    if policy.allowlist and proposal.destination not in policy.allowlist:
        reasons.append("destination is not on the allowlist")
    if not policy.allowlist:
        reasons.append("no allowlist configured: every destination needs a human")

    if reasons:
        return Verdict(Decision.NEEDS_HUMAN, tuple(reasons))
    return Verdict(Decision.AUTO_APPROVE, ("within all limits and allowlisted",))
