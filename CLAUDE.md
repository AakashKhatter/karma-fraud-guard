# Karma Fraud-Guard — Shared Agent Context

Drop this file in the repo root as CLAUDE.md (rename for your tool: AGENTS.md for Codex/Copilot, .cursorrules for Cursor). Every teammate's coding agent should read this before making changes, so everyone's agent works from the same spec.

## What we're building

A fraud-detection agent that tracks a **karma score (0–100)** per customer identity. The score drops when the agent recalls refund abuse or discovers that an account shares an address, IP, or payment method with another (lower-karma) account — i.e. the same person running multiple accounts. **Cognee** is the memory/graph layer; **Entire** tracks our coding-agent sessions and links them to commits.

**Hackathon track:** Track 7 — Open Innovation (customer-facing fraud scoring, not a dev-tooling product).

## Non-negotiable requirements (hackathon rules)

1. Two small data sources loaded into Cognee (see Data below).
2. The agent must call Cognee (recall/search) **at runtime** — no pre-computed, hard-coded answers.
3. Demo must show memory surviving a fresh restart/new conversation.
4. Repo must be enabled with Entire (`entire enable`) before the first coding-agent commit; push checkpoints with the code; demo one decision checkpoint.
5. Memory must be load-bearing — if Cognee is removed, the app should NOT still work the same way.

## Ontology (custom entities/relations — don't let Cognee default to generic ones)

**Entities:** Account, Address, IPAddress, PaymentMethod, RefundEvent

**Relations:**

- `USES_ADDRESS` (Account → Address)
- `USES_IP` (Account → IPAddress)
- `USES_PAYMENT` (Account → PaymentMethod)
- `REQUESTED` (Account → RefundEvent)
- `SHARES_ADDRESS` / `SHARES_IP` / `SHARES_PAYMENT` (Account ↔ Account, inferred when two accounts point at the same Address/IP/PaymentMethod node)

## Cognee operations, mapped to our use

| Operation | Use |
| :-- | :-- |
| remember | Load each account + its linked address/IP/payment + each refund event |
| recall | Given an account id, pull linked identities + refund history to compute/update karma |
| improve | Adjust karma as new refund/linkage evidence arrives |
| forget | Remove stale/resolved records (e.g. a disputed refund later confirmed legit) |

## Data (synthetic only — no real customer data)

Two sources, loaded as separate Cognee datasets:

1. **Accounts/orders** — 8–12 fake accounts (name, address, IP, payment fingerprint, order history). Include 2–3 accounts that intentionally share an address/IP/payment with another account under a different name, plus several clean accounts.
2. **Refunds/tickets** — a handful of refund requests per account; 1–2 accounts get a suspicious cluster (3–4 "item never arrived" claims) to make the karma drop visible.

Use one `dataset_name` convention so everyone's agent writes to the same graph instead of fragmenting it — agree this name before anyone starts loading data.

## Module ownership (edit only your file to avoid merge conflicts)

| File | Owner | Responsibility |
| :-- | :-- | :-- |
| `data/generate_synthetic.py` | TBD | Generates the two synthetic sources above |
| `cognee_client.py` | TBD | Wraps remember/recall/improve/forget calls |
| `karma.py` | TBD | Scoring formula + the action taken when karma crosses the threshold |
| `ui/` or demo script | TBD | Shows the identity graph + karma score (visible-memory bonus) |

Fill in owners and agree on each file's function signatures / data shapes **before** writing code — that's the main thing that breaks parallel agent work.

## Current assumptions (confirm or override)

- Coding agent: Claude Code
- LLM provider for Cognee: OpenAI
- Low-karma action: write a `held_orders` record + flag the account (a real simulated action, not just a log line)

## Open questions still to decide as a team

- Repo name
- Exact karma formula: starting score, deduction per signal type, and the action threshold
- How many synthetic accounts/orders for a convincing demo
- Which single decision will be our Entire checkpoint demo story

## Notes

<!-- Source of truth: the shared Google Doc. Keep this file in sync with it. -->
