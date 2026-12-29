# OrbitGate — approval-gated agent payments on Stellar

AI agents got wallets in 2026 (x402, MPP). The missing piece is not
*how* an agent pays — it is *who said yes*. OrbitGate is a small,
auditable gate between an agent's intent to pay and money actually
moving on Stellar:

1. **Propose.** The agent submits a payment proposal (destination,
   amount, purpose). No purpose, no payment. Invalid destinations
   (StrKey checksum), non-finite amounts, and sub-stroop precision
   are denied before a human ever sees them.
2. **Policy check.** A deterministic policy engine applies per-tx and
   daily caps and an optional destination allowlist. Approved payments
   *reserve* daily budget and the cap is re-checked at approval time,
   so queueing proposals cannot bypass it. Over-cap proposals are denied outright; anything at or above
   the auto-approve threshold (default 1 XLM) stops and waits for a
   human.
3. **Human approval.** A person approves or rejects in the queue.
   The proposing agent cannot approve its own proposal (separation of
   duties), and approvals expire after 1 hour — stale consent is not
   consent. Every state change is appended to a hash-chained audit
   log, so history cannot be quietly rewritten.
4. **Execute on Stellar.** Only `approved` records can move money —
   the execution layer refuses anything else. The SHA-256 hash of the
   approval record is written into the transaction memo, so anyone can
   verify on Horizon that this payment corresponds to that exact human
   decision.

```mermaid
flowchart LR
    A[AI agent] -->|propose: dest, amount, purpose| P{Policy engine<br/>caps · allowlist · threshold}
    P -->|deny| X[Denied<br/>logged]
    P -->|small + allowlisted| Q[Approval queue<br/>hash-chained audit log]
    P -->|needs human| H[Human approver<br/>≠ the agent, 1h TTL]
    H -->|approve / reject| Q
    Q -->|approved only| E[Stellar execution<br/>memo = approval hash]
    E --> S[(Stellar testnet)]
    S -.->|anyone can verify<br/>memo == approval hash| V[Third-party verifier<br/>Horizon / stellar.expert]
```

## Verified on Stellar testnet

Submitted proof transaction:

- Transaction: `3e412ef1d4221ef6de404dcec761f17a7a11ddd43563e79575383ea5d61ea533`
- Explorer: https://stellar.expert/explorer/testnet/tx/3e412ef1d4221ef6de404dcec761f17a7a11ddd43563e79575383ea5d61ea533
- Agent wallet: `GDEVGM4UTF7V2VLR2YWTKM2DCBLFZOU446OY6WQUG6HZW5LH7XIR2DVS`
- Payee: `GDVT6ILR42GT3SA4QCZ37LRIZI4NFFF27I3JP22XT3JPIRZDRSP2PSAC`
- Amount: 5 XLM, memo type `hash` carrying the approval-record hash
  `11614dc31249ee07ac9f713175dac7567b458e475cc4bf11e35a4fdf44c29900`

Verify it yourself — no OrbitGate code required:

```bash
curl -s https://horizon-testnet.stellar.org/transactions/3e412ef1d4221ef6de404dcec761f17a7a11ddd43563e79575383ea5d61ea533
# memo_type is "hash"; base64-decode the memo field and you get
# 11614dc31249ee07ac9f713175dac7567b458e475cc4bf11e35a4fdf44c29900
```

Or with the CLI:

```bash
.venv/bin/python -m orbitgate.cli verify \
  --tx 3e412ef1d4221ef6de404dcec761f17a7a11ddd43563e79575383ea5d61ea533 \
  --approval-hash 11614dc31249ee07ac9f713175dac7567b458e475cc4bf11e35a4fdf44c29900
# -> "memo_matches_approval": true
```

## How to run

Requires Python 3.11+. No secrets needed for the demo — it creates
throwaway testnet accounts and funds them via Friendbot. The demo
audit log starts fresh on every run, so the demo is reproducible.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m orbitgate.cli demo
```

Expected output: Friendbot funding → agent proposes 5 XLM → policy
verdict `needs_human` → human approves → payment settles on testnet →
Horizon verification prints `successful=True` and
`memo_matches_approval=True`.

Manual flow:

```bash
.venv/bin/python -m orbitgate.cli propose --destination G... --amount 5 --purpose "pay for one API data pull"
.venv/bin/python -m orbitgate.cli approve <id> --by your-name   # or: reject <id> --by your-name
ORBITGATE_SOURCE_SECRET=S... .venv/bin/python -m orbitgate.cli execute <id>
.venv/bin/python -m orbitgate.cli list     # proposals, committed-today, chain status
.venv/bin/python -m orbitgate.cli show <id>
.venv/bin/python -m orbitgate.cli verify <id>   # chain + on-chain memo check
```

Use `--state <path>` before the subcommand to keep separate audit
logs per agent wallet.

Tests (offline, no network) — 49 tests covering policy edges,
queue lifecycle, budget reservation and approval-time cap re-check, separation
of duties, approval
expiry, tamper/deletion detection, execution refusal, memo encoding,
and StrKey validation cross-checked against the Stellar SDK:

```bash
.venv/bin/pip install pytest
.venv/bin/python -m pytest -q
```

## Policy defaults

| Setting | Default | Meaning |
|---|---|---|
| `max_per_tx` | 50 XLM | Hard deny above this |
| `daily_cap` | 100 XLM | Rolling 24h; approved payments reserve budget |
| `auto_approve_below` | 1 XLM | At/above this, a human must approve |
| `allowlist` | empty | Empty = every destination needs a human |
| `approval_ttl_seconds` | 3600 | Pending proposals and approvals expire |

Invalid policy configurations (non-positive caps, threshold above the
per-tx cap, malformed allowlist entries) are rejected at construction,
not discovered at payment time.

## Why this, why Stellar

Agent payment rails (x402, MPP, wallet SDKs) solve *how* an agent
pays. They do not solve *who authorised it, for what purpose, and can
a third party check afterwards*. That approval-and-audit layer is
what a business needs before it lets an agent hold a funded wallet:
caps that cannot be queued around, a human in the loop above a
threshold, and a record that survives the agent.

Stellar fits this layer well: settlement is fast and fees are tiny
enough for per-call agent payments, the memo field gives every
transaction a 32-byte audit anchor at no extra cost, and Horizon
makes verification a plain HTTPS GET that any auditor can run without
trusting OrbitGate's own database.

## How it compares

| | Raw agent wallet | Stellar multisig | Smart-account session keys | OrbitGate |
|---|---|---|---|---|
| Who initiates | Agent | Human/agent with keys | Agent, within session scope | Agent proposes only |
| Who approves | Nobody | Key holders sign | Pre-authorised by scope | Human above threshold; agent cannot self-approve |
| Spending caps | None built in | Threshold weights, not amounts | Scope limits (varies) | Per-tx + daily caps, approved payments reserve budget |
| Purpose recorded | No | No | No | Mandatory, in the audit log |
| Third-party audit | Tx history only | Signers visible on-chain | On-chain scope | Memo hash binds tx to the exact approval record |
| Setup cost | Trivial | Account signer config | Contract account + tooling | One Python process, no contracts |

Multisig and session keys are stronger where key compromise is the
threat; OrbitGate is the layer that records *intent and consent* —
who proposed, why, who approved, and whether the settled payment
matches that decision. They compose: OrbitGate can sit in front of a
multisig account.

## Security properties (and their limits)

- **Execution refuses unapproved records** — checked in the queue
  state machine and again in the Stellar client.
- **Separation of duties** — the proposing agent's identity cannot
  approve or reject its own proposal.
- **Budget reservation** — approved-but-unexecuted payments count
  against the daily cap (regression-tested queue-bypass).
- **Expiry** — pending proposals and approvals older than the TTL
  cannot be approved or executed.
- **Tamper evidence** — the audit log is hash-chained; editing or
  deleting a record breaks `verify_chain()`. This makes tampering
  *detectable*, not impossible: whoever controls the file can rewrite
  the whole chain, which is why the approval hash is anchored
  on-chain in the memo.
- **Input validation** — destination StrKey checksum (dependency-free,
  `orbitgate/strkey.py`), finite amounts, stroop precision, mandatory
  purpose and agent identity.

## What's honest / unfinished

- Testnet only. Mainnet would need the same code path with a real
  key-management story (hardware signer or smart-account delegation),
  which is out of scope here.
- The approval queue is a local hash-chained JSONL file, not a
  multi-user service. Approver identity is a string, not a signature;
  a production version would sign approvals (e.g. with the approver's
  Stellar key) and serve the queue over an authenticated API.
- Policy is intentionally small: caps + allowlist + threshold. No ML,
  no heuristics — a spending gate should be boring and predictable.
- Native XLM only in this version; issued assets (e.g. USDC) are a
  small extension of the payment operation.

## Layout

- `orbitgate/policy.py` — deterministic spending policy + input validation
- `orbitgate/approval.py` — hash-chained approval queue + audit log
- `orbitgate/strkey.py` — dependency-free Stellar account-id validation
- `orbitgate/stellar_client.py` — the only place money moves; refuses
  unapproved records, stamps the approval hash into the memo, and
  verifies memos against Horizon
- `orbitgate/cli.py` — demo, propose/approve/reject/execute/list/show/verify
- `tests/` — 49 offline tests

## License

MIT
