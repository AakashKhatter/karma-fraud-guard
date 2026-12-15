# Karma Fraud-Guard

A fraud-detection agent that gives every customer account a **karma score from 0 to 100**. The score drops when memory shows refund abuse, or when an account shares an address, IP address or payment card with a lower-karma account, which is a sign of one person running several accounts. Low-karma accounts are flagged and their pending orders are held.

[Cognee](https://github.com/topoteretes/cognee) is the memory layer. [Entire](https://entire.com) records the coding-agent sessions behind each commit.

## How it works

1. Two synthetic data sources are loaded into Cognee: **accounts with their orders**, and **refund requests**.
2. To check an account, the agent recalls from Cognee its refunds, its pending orders, and every account that shares an address, IP address or card with it, along with their refunds.
3. `karma.py` scores that evidence and explains every deduction.
4. Below 60, the account is flagged and its pending orders are held. If its score recovers, they are released.

Nothing is precomputed. Without Cognee there is no evidence, so every account scores 100 and nothing is held.

## Karma score

Every account starts at 100.

| Signal | Points |
|---|---|
| Each "Item never arrived" claim | −8 |
| Each other refund (damaged, wrong item, not as described) | −2 |
| Each claim with outcome `CONFIRMED_ABUSE` | −5 extra |
| 3 or more "Item never arrived" claims within 30 days | −15, once |
| Shares an **address** with a risky account | −10 |
| Shares an **IP address** with a risky account | −10 |
| Shares a **payment card** with a risky account | −25 |

A linked account is risky when its own refund score is below 80 and lower than this account's. Linked accounts are judged on their own refunds only, so scores can't feed back into each other. The total penalty from links is capped at 40.

| Score | Band | Action |
|---|---|---|
| 80–100 | ok | none |
| 60–79 | watch | none yet |
| below 60 | hold | flag the account and hold its pending orders |

The numbers are constants at the top of `karma.py`.

## Repository layout

| Path | Contents |
|---|---|
| `data/generate_synthetic.py` | Builds the synthetic data. Same output on every run. |
| `data/accounts_orders.json` | Source 1: 12 accounts and their orders |
| `data/refunds_tickets.json` | Source 2: refund requests |
| `data/demo_events.json` | Events fed in during the demo: a new claim, and claims later confirmed genuine |
| `karma.py` | Scoring, plus the hold and release action (stored in `state/actions.db`) |
| `tests/` | Unit tests |
| `cognee_client.py` | The Cognee memory layer: remember, recall, improve and forget (in review) |

## Quick start

Requires Python 3.10 or later (tested with 3.13). The generator and `karma.py` use only the standard library.

```bash
python data/generate_synthetic.py          # rebuild the data files
python -m unittest discover -s tests       # run the tests
python karma.py evidence.json              # score evidence saved from a recall
```

## Data

All data is synthetic: made-up names and addresses, and IP addresses from the ranges reserved for documentation (RFC 5737). There is no real customer data.

An account:

```json
{
  "account_id": "A001",
  "name": "Maya Chen",
  "address": "14 Larkspur Lane, Portland, OR 97201",
  "ip_address": "198.51.100.11",
  "payment_fingerprint": "P01",
  "orders": [{"order_id": "O001", "amount": 24.0, "timestamp": "2026-08-02", "status": "delivered"}]
}
```

A refund:

```json
{
  "refund_id": "R001",
  "account_id": "A001",
  "order_id": "O002",
  "amount": 39.5,
  "reason": "Damaged",
  "support_message": "Lamp arrived with a cracked base. Photo attached.",
  "timestamp": "2026-10-20",
  "outcome": "APPROVED"
}
```

| Field | Values |
|---|---|
| Order `status` | `delivered`, `shipped`, `pending` |
| Refund `reason` | `Item never arrived`, `Damaged`, `Wrong item`, `Not as described` |
| Refund `outcome` | `APPROVED`, `CONFIRMED_ABUSE`, `PENDING`, `DISPUTED` |

The data includes:
- three accounts sharing one card, with a cluster of "never arrived" claims
- a refund abuser with no linked accounts
- a household that shares an address (a link that shouldn't be penalised)
- a customer whose "never arrived" claims turn out to be genuine
- honest customers with ordinary returns

## Working on the repo

- **One branch per change:** open a pull request into `main`, and merge it with **Create a merge commit**, not squash, so each commit keeps its Entire checkpoint link.
- **Entire:** after cloning, install the [Entire CLI](https://docs.entire.com/cli/installation.md) and run `entire enable --agent claude-code`. Git hooks aren't copied when you clone, so each person installs them.
- **Secrets:** keep API keys in `.env`, which git ignores. Never paste a key into an agent chat, because Entire uploads session transcripts with each push.
