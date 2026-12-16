# Karma Fraud-Guard

A fraud-detection agent that gives every customer account a **karma score from 0 to 100**. The score drops when memory shows refund abuse, or when an account shares an address, IP address or payment card with a lower-karma account, which is a sign of one person running several accounts. Low-karma accounts are flagged and their pending orders are held.

[Cognee](https://github.com/topoteretes/cognee) is the memory layer. [Entire](https://entire.com) records the coding-agent sessions behind each commit.

**Live demo:** [aakashkhatter-karma-fraud-guard-uiapp-wsasol.streamlit.app](https://aakashkhatter-karma-fraud-guard-uiapp-wsasol.streamlit.app)

## Team

| Name | GitHub | Built |
|---|---|---|
| Aakash Khatter | [AakashKhatter](https://github.com/AakashKhatter) | Synthetic data (`data/`), karma scoring and the hold action (`karma.py`), README |
| Akash Reddy Mallepally | [mallepallyak](https://github.com/mallepallyak) | Cognee memory layer (`cognee_client.py`), dashboard and demo (`ui/app.py`) |

## Hackathon submission

Agentic AI Hackathon 2.0 · **Track 7: Open Innovation** · Decision checkpoint **`01M9XY2HXRC50RQHAE4DWWC7C6`**

**Problem:** a refund reviewer sees one claim at a time, so repeat abusers and rings of linked accounts get paid. **User:** the person who approves refunds and decides whether pending orders ship.

### Mandatory requirements

| | Requirement | How we meet it |
|---|---|---|
| ✅ | 1. Two small sources in Cognee | `data/accounts_orders.json` goes into `karma_fraud_guard_accounts`, and `data/refunds_tickets.json` into `karma_fraud_guard_refunds`. Synthetic sample data only. |
| ✅ | 2. Runtime recall | Every account view calls `cognee.recall()` for the account's refunds, pending orders and linked accounts, and `karma.py` scores that evidence. Nothing is precomputed. |
| ✅ | 3. Memory across a fresh start | Add a claim to A009 (65 WATCH becomes 57 HOLD), restart the dashboard, and A009 still scores 57 HOLD, recalled from Cognee's store on disk. |
| ✅ | 4. Built with Entire, one decision checkpoint | The repo is mirrored on Entire and checkpoints are pushed under `refs/entire/checkpoints/`. Decision: store accounts and refunds with a custom Cognee pipeline and no AI model, so a model can never change a score. Run `entire checkpoint explain 01M9XY2HXRC50RQHAE4DWWC7C6`. |
| ✅ | 5. Load-bearing integration | Every score comes from `cognee.recall()`. If Cognee's memory is empty, the dashboard first loads the two sources into it. An account Cognee doesn't know gets an error, never a score. |

### Submission

| | Item |
|---|---|
| ✅ | Working prototype: [live on Streamlit](https://aakashkhatter-karma-fraud-guard-uiapp-wsasol.streamlit.app), or run it locally (see Quick start and Demo) |
| ✅ | Public GitHub repo, mirrored on Entire, with checkpoints pushed |
| ✅ | Project summary: this section |
| ✅ | Checkpoint highlight: `01M9XY2HXRC50RQHAE4DWWC7C6` |

### Bonus criteria

| | Criterion | How |
|---|---|---|
| ✅ | Agent actions | Below 60, the agent flags the account and holds its pending orders, and releases them if the score recovers. |
| ✅ | Visible memory | The dashboard shows every deduction and the knowledge graph behind the score. |
| ✅ | Ontology grounding | Account, Address, IPAddress, PaymentMethod and RefundEvent nodes, linked by `USES_ADDRESS`, `USES_IP`, `USES_PAYMENT` and `REQUESTED`. |
| ✅ | Memory that learns | `improve()` stores new evidence and runs `cognee.improve()`. `forget_refunds()` removes claims confirmed genuine and keeps an audit record. |
| ⬜ | App explains its own development | Not done |
| ⬜ | Cognee MCP server | Not done |
| ⬜ | Multi-agent shared memory | Not done |
| ⬜ | Entire Trails | Not done |
| ⚠️ | Snyk security scan | Dependency scan run: 17 known issues, all in packages that Cognee 1.6.13 pulls in. None can be fixed from this repo yet: 16 have no fixed release, and Cognee requires a gunicorn version below the fix. The dashboard runs on Streamlit, not gunicorn, and makes no LLM calls. Code scan (Snyk Code): 0 issues. The first scan flagged 6 low path-traversal issues, and all six are fixed: the generator's `--out` must be a folder inside the project, and the action store and the evidence file given to `karma.py` must be a `.db` or `.json` file inside the project, your home folder or the temp folder. |

Tests: 55 pass, with one opt-in semantic test skipped (`python -m unittest discover -s tests`).

## How it works

1. Two synthetic data sources are loaded into Cognee: **accounts with their orders**, and **refund requests**.
2. To check an account, the agent recalls from Cognee its refunds, its pending orders, and every account that shares an address, IP address or card with it, along with their refunds.
3. `karma.py` scores that evidence and explains every deduction.
4. Below 60, the account is flagged and its pending orders are held. If its score recovers, they are released.

Nothing is precomputed. If Cognee's memory is empty, the dashboard first loads the two sources into it, the same step as `python cognee_client.py load`. If Cognee doesn't know an account, recall raises an error and the dashboard shows that instead of a score.

```
data/*.json --load--> cognee_client.py --> Cognee (state/cognee_v2)
                                              |  recall, on every page view
               ui/app.py <-- karma.py <-- evidence
                   |
                   +--> hold orders (state/actions_v2.db)
```

### Memory

| Node | Identified by | Linked from Account by |
|---|---|---|
| Account | `account_id` | |
| Address | exact address text | `USES_ADDRESS` |
| IPAddress | IP address | `USES_IP` |
| PaymentMethod | exact `payment_fingerprint` | `USES_PAYMENT` |
| RefundEvent | `refund_id` | `REQUESTED` |

`SHARES_ADDRESS`, `SHARES_IP` and `SHARES_PAYMENT` are worked out at read time from accounts that point at the same node. A shared identifier suggests a connection. It is not proof of fraud.

- **Exact memory:** accounts and refunds are already structured, so they are written with `cognee.add()` and a custom Cognee pipeline, with no model involved. They are read with `cognee.recall()` using a Cypher query. Loading the same data twice changes nothing.
- **Semantic memory (optional):** support messages can be stored with `cognee.remember()` in a separate dataset and searched by meaning. This never affects a score.
- **Forgetting:** `forget_refunds()` needs a reason and keeps the removed record in an audit log.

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
| `karma.py` | Scoring, plus the hold and release action (stored in SQLite under `state/`) |
| `cognee_client.py` | The Cognee memory layer: remember, recall, improve and forget |
| `ui/app.py` | Streamlit dashboard |
| `tests/` | Tests. The Cognee and dashboard tests use a real Cognee store in a temporary folder. |

## Quick start

The full app was tested with Python 3.14 on macOS. No API key is needed.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python cognee_client.py load               # load both sources into Cognee (the dashboard also does this if memory is empty)
streamlit run ui/app.py
```

Only one process can open the memory at a time, so stop the dashboard before running `cognee_client.py`. After Ctrl+C it can take several seconds to exit.

Other commands:

```bash
python cognee_client.py recall A008        # the evidence behind a score
python cognee_client.py snapshot           # the whole graph as JSON
python data/generate_synthetic.py          # rebuild the data files
python -m unittest discover -s tests       # run the tests (about 2 minutes)
```

Set `KARMA_COGNEE_DIR` to keep the memory in another folder, and `KARMA_ACTIONS_DB` to move the dashboard's record of held orders (a `.db` file inside the project, your home folder or the temp folder). A store created with the earlier refund format (`status` instead of `outcome`) is refused, because it would be scored wrongly.

**Semantic search:** `python cognee_client.py load --tickets`, then `python cognee_client.py search "wrong size"`. Put `LLM_API_KEY` in `.env` first. Without a key, Cognee installs PyTorch and downloads about 1.4 GB of local models. This has been tested with the local models, not yet with an OpenAI key.

## Demo

1. Select **A008: Jamie Black**. Its own refunds would leave it at 82, but it shares an address and a card with A007, so it scores **47, HOLD**. Click **Hold pending orders** to hold O027.
2. Select **A012: Hannah Weiss**: one ordinary return, **98, OK**, no action.
3. Select **A009: J. Blakeley**: no refunds, but it shares a card and an IP address with A007, so it scores **65, WATCH**.
4. Click **Simulate never-arrived claim on O028**. The claim is synthetic, is stored in Cognee as `PENDING`, and the account is recalled and scored again:

   | A009 | Score | Decision |
   |---|---|---|
   | Before | 65 | WATCH |
   | After | 57 | HOLD |

5. Stop the dashboard, start it again and select A009. It still scores 57, because the new claim is in Cognee's stored memory.

To reset A009, stop the dashboard and run:

```bash
python -c "import cognee_client as c; print(c.forget_refunds(['R901'], reason='demo reset'))"
```

This brings A009 back to 65. An order you already held stays listed: `karma.enforce()` can release it, but the dashboard has no button for that yet.

Scores for all accounts right after loading:

| A001 | A002 | A003 | A004 | A005 | A006 | A007 | A008 | A009 | A010 | A011 | A012 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 98 | 96 | 98 | 98 | 98 | 98 | 48 | 47 | 65 | 56 | 59 | 98 |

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
