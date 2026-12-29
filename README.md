# OrbitGate — approval-gated agent payments on Stellar

AI agents got wallets in 2026 (x402, MPP). The missing piece is not
*how* an agent pays — it is *who said yes*. OrbitGate is a small,
auditable gate between an agent's intent to pay and money actually
moving on Stellar:

1. **Propose.** The agent submits a payment proposal (destination,
   amount, purpose). No purpose, no payment.
2. **Policy check.** A deterministic policy engine applies per-tx and
   daily caps and an optional destination allowlist. Over-cap proposals
   are denied outright; anything at or above the auto-approve threshold
   (default 1 XLM) stops and waits for a human.
3. **Human approval.** A person approves or rejects in the queue.
   Every state change is appended to a hash-chained audit log, so
   history cannot be quietly rewritten.
4. **Execute on Stellar.** Only `approved` records can move money —
   the execution layer refuses anything else. The SHA-256 hash of the
   approval record is written into the transaction memo, so anyone can
   verify on Horizon that this payment corresponds to that exact human
   decision.

## Verified on Stellar testnet

- Transaction: `3e412ef1d4221ef6de404dcec761f17a7a11ddd43563e79575383ea5d61ea533`
- Explorer: https://stellar.expert/explorer/testnet/tx/3e412ef1d4221ef6de404dcec761f17a7a11ddd43563e79575383ea5d61ea533
- Agent wallet: `GDEVGM4UTF7V2VLR2YWTKM2DCBLFZOU446OY6WQUG6HZW5LH7XIR2DVS`
- Payee: `GDVT6ILR42GT3SA4QCZ37LRIZI4NFFF27I3JP22XT3JPIRZDRSP2PSAC`
- Amount: 5 XLM, memo type `hash` carrying the approval-record hash
  `11614dc31249ee07ac9f713175dac7567b458e475cc4bf11e35a4fdf44c29900`

## How to run

Requires Python 3.11+. No secrets needed for the demo — it creates
throwaway testnet accounts and funds them via Friendbot.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m orbitgate.cli demo
```

Expected output: Friendbot funding → agent proposes 5 XLM → policy
verdict `needs_human` → human approves → payment settles on testnet →
Horizon verification prints `successful=True` and the memo hash.

Manual flow:

```bash
.venv/bin/python -m orbitgate.cli propose --destination G... --amount 5 --purpose "pay for one API data pull"
.venv/bin/python -m orbitgate.cli approve <id> --by your-name
ORBITGATE_SOURCE_SECRET=S... .venv/bin/python -m orbitgate.cli execute <id>
.venv/bin/python -m orbitgate.cli list
```

Tests (offline, no network):

```bash
.venv/bin/pip install pytest
.venv/bin/python -m pytest -q
```

## What's honest / unfinished

- Testnet only. Mainnet would need the same code path with a real
  key-management story (hardware signer or smart-account delegation),
  which is out of scope here.
- The approval queue is a local hash-chained JSONL file, not a
  multi-user service. The chain makes tampering detectable, not
  impossible.
- Policy is intentionally small: caps + allowlist + threshold. No ML,
  no heuristics — a spending gate should be boring and predictable.

## Layout

- `orbitgate/policy.py` — deterministic spending policy
- `orbitgate/approval.py` — hash-chained approval queue + audit log
- `orbitgate/stellar_client.py` — the only place money moves; refuses
  unapproved records, stamps the approval hash into the memo
- `orbitgate/cli.py` — demo and manual commands
- `tests/test_orbitgate.py` — 9 tests: policy edges, queue lifecycle,
  tamper detection, execution refusal

## License

MIT
