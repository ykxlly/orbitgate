"""OrbitGate — approval-gated agent payments on Stellar.

Agents propose payments; a deterministic policy judges them; a human
approves anything above the threshold; only approved records can move
money, and the approval record's hash is stamped into the Stellar
transaction memo so anyone can verify who said yes.
"""
from .approval import ApprovalQueue, Record
from .policy import Decision, Policy, Proposal, Verdict, evaluate
from .strkey import is_valid_account_id

__version__ = "0.2.0"

__all__ = [
    "ApprovalQueue",
    "Decision",
    "Policy",
    "Proposal",
    "Record",
    "Verdict",
    "evaluate",
    "is_valid_account_id",
    "__version__",
]
