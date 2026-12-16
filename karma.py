"""Karma scoring and the low-karma action for Karma Fraud-Guard.

Owner: Person C.

What this module does
---------------------
1. compute_karma(evidence) turns the evidence recalled from Cognee for one
   account into a karma score from 0 to 100, with an itemised breakdown.
2. enforce(result) takes the action: below ACTION_THRESHOLD it flags the
   account and writes a held_orders record for each pending order; when a
   flagged account recovers, it unflags it and releases its held orders.
   Records go to a SQLite file (state/actions.db, or $KARMA_ACTIONS_DB). A
   path given on the command line or in the environment must be inside the
   project, home or temp folder (checked_path).

What it must never do (hackathon rules 2 and 5)
-----------------------------------------------
It scores only the evidence passed in, which must come from a Cognee recall
at runtime. It never reads data/*.json, and it never reads its own action
store back as scoring input. Without Cognee there is no evidence, every
account scores 100 and nothing is held, so memory stays load-bearing.

Input contract: what cognee_client.recall(account_id) should return
-------------------------------------------------------------------
A dict (or AccountEvidence) shaped like this:

    {
      "account_id": "A008",
      "refunds": [                                # this account's refunds
        {"refund_id": "R012", "reason": "Item never arrived",
         "outcome": "APPROVED", "timestamp": "2026-09-06",
         "order_id": "O024", "amount": 110.0}
      ],
      "pending_order_ids": ["O027"],              # orders the action can hold
      "linked_accounts": [                        # accounts sharing a node
        {"account_id": "A007",
         "shared": ["address", "payment"],        # or SHARES_ADDRESS, ...
         "refunds": [ ...A007's refunds, same shape... ]}
      ]
    }

Field names follow the team's accounts.json and refunds.json formats.
"pending_order_ids" are the account's orders whose status is "pending".
reason and outcome are matched ignoring case, spaces and hyphens, so
"Item never arrived" and "item_never_arrived" are the same reason.

Required: account_id; refund_id and reason on each refund; account_id and a
non-empty shared on each linked account. timestamp (ISO date) is needed to
detect a never-arrived cluster; refunds without it still count individually. Duplicate
refunds (same refund_id) and repeated linked accounts are merged, so a recall
that returns the same node twice does not double-count.

Formula (PROPOSED: the karma formula is still an open team question)
--------------------------------------------------------------------
Refund karma, from the account's own refunds, starting at 100:
    -8   each "Item never arrived" claim
    -2   each other refund (Damaged, Wrong item, Not as described, ...)
    -5   extra for each claim with outcome CONFIRMED_ABUSE
    -15  once, if 3+ never-arrived claims fall within 30 days

Linkage, applied for each linked account that is "risky": its own refund
karma is below 80 and lower than this account's refund karma. Neighbours are
scored on their refunds only, so the score never depends on itself.
    -10  shares an address
    -10  shares an IP address
    -25  shares a payment method
    total linkage penalty capped at 40

Bands: hold below 60 (ACTION_THRESHOLD), watch below 80, ok otherwise.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import tempfile
from contextlib import closing
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

# ---------------------------------------------------------------------------
# Formula constants (PROPOSED: confirm with the team)
# ---------------------------------------------------------------------------
START_SCORE = 100
INR_PENALTY = 8
OTHER_REFUND_PENALTY = 2
CONFIRMED_ABUSE_PENALTY = 5
CLUSTER_MIN_CLAIMS = 3
CLUSTER_WINDOW_DAYS = 30
CLUSTER_PENALTY = 15
LINK_PENALTY = {"address": 10, "ip": 10, "payment": 25}
LINK_PENALTY_CAP = 40
RISKY_NEIGHBOR_BELOW = 80
WATCH_BELOW = 80
ACTION_THRESHOLD = 60

# Normalised forms of the team's values (see _norm)
INR = "item_never_arrived"            # reason "Item never arrived"
CONFIRMED_ABUSE = "confirmed_abuse"   # outcome "CONFIRMED_ABUSE"

BAND_OK = "ok"
BAND_WATCH = "watch"
BAND_HOLD = "hold"

SHARE_KINDS = ("address", "ip", "payment")
_SHARE_ALIASES = {
    "address": "address", "shares_address": "address", "uses_address": "address",
    "ip": "ip", "ip_address": "ip", "ipaddress": "ip",
    "shares_ip": "ip", "uses_ip": "ip",
    "payment": "payment", "payment_method": "payment", "paymentmethod": "payment",
    "shares_payment": "payment", "uses_payment": "payment",
}
_SHARE_LABELS = {"address": "an address", "ip": "an IP address", "payment": "a payment method"}


# ---------------------------------------------------------------------------
# Evidence (input)
# ---------------------------------------------------------------------------
def _norm(value: Any, default: str) -> str:
    if value is None or str(value).strip() == "":
        return default
    return str(value).strip().lower().replace("-", "_").replace(" ", "_")


def _parse_date(value: Any) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text).date()
    except ValueError:
        raise ValueError(f"unrecognised date {value!r}; expected ISO 8601 like 2026-11-03") from None


def _require(d: Mapping[str, Any], key: str, what: str) -> Any:
    value = d.get(key)
    if value is None or value == "":
        raise ValueError(f"{what} is missing required field {key!r}: {dict(d)!r}")
    return value


@dataclass(frozen=True)
class Refund:
    refund_id: str
    reason: str
    outcome: str = "unknown"
    timestamp: date | None = None
    order_id: str | None = None
    amount: float | None = None

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> Refund:
        if isinstance(d, Refund):
            return d
        amount = d.get("amount")
        return cls(
            refund_id=str(_require(d, "refund_id", "refund")),
            reason=_norm(_require(d, "reason", "refund"), "unknown"),
            outcome=_norm(d.get("outcome"), "unknown"),
            timestamp=_parse_date(d.get("timestamp")),
            order_id=d.get("order_id"),
            amount=float(amount) if amount is not None else None,
        )


def _unique_refunds(refunds: Iterable[Mapping[str, Any] | Refund]) -> tuple[Refund, ...]:
    seen: dict[str, Refund] = {}
    for r in refunds:
        refund = Refund.from_dict(r)
        seen.setdefault(refund.refund_id, refund)
    return tuple(seen.values())


def _share_kind(value: Any) -> str:
    kind = _SHARE_ALIASES.get(_norm(value, ""))
    if kind is None:
        raise ValueError(f"unknown shared identifier {value!r}; expected one of {SHARE_KINDS} "
                         "or SHARES_ADDRESS / SHARES_IP / SHARES_PAYMENT")
    return kind


@dataclass(frozen=True)
class LinkedAccount:
    account_id: str
    shared: frozenset[str]
    refunds: tuple[Refund, ...] = ()

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> LinkedAccount:
        if isinstance(d, LinkedAccount):
            return d
        shared = d.get("shared")
        if isinstance(shared, str):
            shared = [shared]
        if not shared:
            raise ValueError(f"linked account is missing required field 'shared': {dict(d)!r}")
        return cls(
            account_id=str(_require(d, "account_id", "linked account")),
            shared=frozenset(_share_kind(s) for s in shared),
            refunds=_unique_refunds(d.get("refunds") or ()),
        )


@dataclass(frozen=True)
class AccountEvidence:
    account_id: str
    refunds: tuple[Refund, ...] = ()
    linked_accounts: tuple[LinkedAccount, ...] = ()
    pending_order_ids: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> AccountEvidence:
        if isinstance(d, AccountEvidence):
            return d
        account_id = str(_require(d, "account_id", "evidence"))
        merged: dict[str, LinkedAccount] = {}
        for raw in d.get("linked_accounts") or ():
            link = LinkedAccount.from_dict(raw)
            if link.account_id == account_id:
                continue
            if link.account_id in merged:
                prev = merged[link.account_id]
                link = LinkedAccount(link.account_id, prev.shared | link.shared,
                                     _unique_refunds(prev.refunds + link.refunds))
            merged[link.account_id] = link
        pending = d.get("pending_order_ids") or ()
        return cls(
            account_id=account_id,
            refunds=_unique_refunds(d.get("refunds") or ()),
            linked_accounts=tuple(merged[k] for k in sorted(merged)),
            pending_order_ids=tuple(dict.fromkeys(str(o) for o in pending)),
        )


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Deduction:
    code: str      # refund_inr, refund_other, confirmed_abuse, inr_cluster, link_*, link_cap
    points: int    # subtracted from the score; negative for link_cap (points given back)
    detail: str    # human-readable reason, safe to show in the UI


@dataclass(frozen=True)
class KarmaResult:
    account_id: str
    score: int
    refund_score: int
    band: str
    deductions: tuple[Deduction, ...]
    pending_order_ids: tuple[str, ...] = ()

    @property
    def should_hold(self) -> bool:
        return self.band == BAND_HOLD

    def to_dict(self) -> dict[str, Any]:
        return {
            "account_id": self.account_id,
            "score": self.score,
            "refund_score": self.refund_score,
            "band": self.band,
            "deductions": [{"code": d.code, "points": d.points, "detail": d.detail}
                           for d in self.deductions],
            "pending_order_ids": list(self.pending_order_ids),
        }

    def explain(self) -> str:
        lines = [f"{self.account_id}  karma {self.score}  [{self.band.upper()}]",
                 f"  refund karma {self.refund_score}"]
        for d in self.deductions:
            sign = "-" if d.points >= 0 else "+"
            lines.append(f"  {sign}{abs(d.points):<3} {d.detail}")
        return "\n".join(lines)


def _clamp(score: int) -> int:
    return max(0, min(START_SCORE, score))


def band_for(score: int) -> str:
    if score < ACTION_THRESHOLD:
        return BAND_HOLD
    if score < WATCH_BELOW:
        return BAND_WATCH
    return BAND_OK


def _inr_cluster(refunds: Iterable[Refund]) -> list[Refund]:
    """The largest set of never-arrived claims inside one CLUSTER_WINDOW_DAYS window."""
    dated = sorted((r for r in refunds if r.reason == INR and r.timestamp),
                   key=lambda r: (r.timestamp, r.refund_id))
    best: list[Refund] = []
    start = 0
    for end in range(len(dated)):
        while (dated[end].timestamp - dated[start].timestamp).days > CLUSTER_WINDOW_DAYS:
            start += 1
        if end - start + 1 > len(best):
            best = dated[start:end + 1]
    return best if len(best) >= CLUSTER_MIN_CLAIMS else []


def refund_karma(refunds: Iterable[Mapping[str, Any] | Refund]) -> tuple[int, list[Deduction]]:
    """Score from an account's own refunds only (no linkage)."""
    refunds = _unique_refunds(refunds)
    deductions: list[Deduction] = []
    for r in sorted(refunds, key=lambda r: (r.timestamp or date.min, r.refund_id)):
        if r.reason == INR:
            deductions.append(Deduction("refund_inr", INR_PENALTY,
                                        f"{r.refund_id}: item-never-arrived claim"))
        else:
            deductions.append(Deduction("refund_other", OTHER_REFUND_PENALTY,
                                        f"{r.refund_id}: refund ({r.reason.replace('_', ' ')})"))
        if r.outcome == CONFIRMED_ABUSE:
            deductions.append(Deduction("confirmed_abuse", CONFIRMED_ABUSE_PENALTY,
                                        f"{r.refund_id}: claim confirmed as abuse"))
    cluster = _inr_cluster(refunds)
    if cluster:
        span = (cluster[-1].timestamp - cluster[0].timestamp).days
        ids = ", ".join(r.refund_id for r in cluster)
        deductions.append(Deduction(
            "inr_cluster", CLUSTER_PENALTY,
            f"{len(cluster)} item-never-arrived claims within {span} days ({ids})"))
    return _clamp(START_SCORE - sum(d.points for d in deductions)), deductions


def compute_karma(evidence: Mapping[str, Any] | AccountEvidence) -> KarmaResult:
    """Score one account from evidence recalled from Cognee (see the module docstring)."""
    ev = AccountEvidence.from_dict(evidence)
    own, deductions = refund_karma(ev.refunds)

    link_deductions: list[Deduction] = []
    for link in ev.linked_accounts:
        neighbour, _ = refund_karma(link.refunds)
        if neighbour >= RISKY_NEIGHBOR_BELOW or neighbour >= own:
            continue
        for kind in SHARE_KINDS:
            if kind in link.shared:
                link_deductions.append(Deduction(
                    f"link_{kind}", LINK_PENALTY[kind],
                    f"shares {_SHARE_LABELS[kind]} with {link.account_id} "
                    f"(its refund karma is {neighbour})"))
    link_total = sum(d.points for d in link_deductions)
    if link_total > LINK_PENALTY_CAP:
        link_deductions.append(Deduction(
            "link_cap", LINK_PENALTY_CAP - link_total,
            f"linkage penalty capped at {LINK_PENALTY_CAP}"))
    deductions.extend(link_deductions)

    score = _clamp(START_SCORE - sum(d.points for d in deductions))
    return KarmaResult(ev.account_id, score, own, band_for(score), tuple(deductions),
                       ev.pending_order_ids)


# ---------------------------------------------------------------------------
# Action store (output only: never read back as scoring input)
# ---------------------------------------------------------------------------
_SCHEMA = """
CREATE TABLE IF NOT EXISTS account_flags (
    account_id TEXT PRIMARY KEY,
    flagged    INTEGER NOT NULL,
    karma      INTEGER NOT NULL,
    reasons    TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS held_orders (
    order_id    TEXT PRIMARY KEY,
    account_id  TEXT NOT NULL,
    karma       INTEGER NOT NULL,
    reasons     TEXT NOT NULL,
    held_at     TEXT NOT NULL,
    released_at TEXT
);
"""


@dataclass(frozen=True)
class Action:
    kind: str                 # "hold", "release" or "none"
    account_id: str
    karma: int
    order_ids: tuple[str, ...] = field(default=())


PROJECT_DIR = Path(__file__).resolve().parent


def allowed_roots() -> tuple[str, ...]:
    """Folders that a path from the command line or the environment may point into."""
    return tuple(os.path.realpath(p) for p in (PROJECT_DIR, Path.home(), tempfile.gettempdir()))


def _under(real: str, root: str) -> Path | None:
    """The resolved path `real` rebuilt as root plus one plain name per level,
    or None if it is not inside root. The rebuild (not just the prefix check)
    is what lets Snyk Code see the path as sanitized; keep it."""
    prefix = os.path.join(root, "")
    if not real.startswith(prefix):
        return None
    path = root
    for part in real[len(prefix):].split(os.sep):
        path = os.path.join(path, os.path.basename(part))
    return Path(path)


def checked_path(raw: Path | str, suffix: str) -> Path:
    """Resolve raw (following symlinks) and refuse it unless it is a `suffix`
    file inside the project, home or temp folder. Guards against path traversal."""
    real = os.path.realpath(raw)
    if not real.lower().endswith(suffix):
        raise ValueError(f"{raw}: expected a {suffix} file")
    for root in allowed_roots():
        path = _under(real, root)
        if path is not None:
            return path
    raise ValueError(f"{raw}: must be inside the project, home or temp folder")


def default_db_path() -> Path:
    env = os.environ.get("KARMA_ACTIONS_DB")
    return Path(env) if env else PROJECT_DIR / "state" / "actions.db"


def _connect(db_path: Path | str | None) -> sqlite3.Connection:
    path = checked_path(db_path or default_db_path(), ".db")
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    return conn


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def enforce(result: KarmaResult, db_path: Path | str | None = None) -> Action:
    """Hold and flag below ACTION_THRESHOLD; release a flagged account that recovered.

    Idempotent: running it again with the same result changes nothing.
    """
    now = _now()
    reasons = json.dumps([d.detail for d in result.deductions])
    with closing(_connect(db_path)) as conn:
        with conn:
            if result.should_hold:
                conn.execute(
                    "INSERT INTO account_flags (account_id, flagged, karma, reasons, updated_at) "
                    "VALUES (?, 1, ?, ?, ?) ON CONFLICT(account_id) DO UPDATE SET "
                    "flagged = 1, karma = excluded.karma, reasons = excluded.reasons, "
                    "updated_at = excluded.updated_at",
                    (result.account_id, result.score, reasons, now))
                for order_id in result.pending_order_ids:
                    conn.execute(
                        "INSERT INTO held_orders "
                        "(order_id, account_id, karma, reasons, held_at, released_at) "
                        "VALUES (?, ?, ?, ?, ?, NULL) ON CONFLICT(order_id) DO UPDATE SET "
                        "karma = excluded.karma, reasons = excluded.reasons, "
                        "held_at = CASE WHEN held_orders.released_at IS NULL "
                        "THEN held_orders.held_at ELSE excluded.held_at END, "
                        "released_at = NULL",
                        (order_id, result.account_id, result.score, reasons, now))
                return Action("hold", result.account_id, result.score, result.pending_order_ids)

            row = conn.execute("SELECT flagged FROM account_flags WHERE account_id = ?",
                               (result.account_id,)).fetchone()
            if row is None or not row["flagged"]:
                return Action("none", result.account_id, result.score)
            conn.execute(
                "UPDATE account_flags SET flagged = 0, karma = ?, reasons = ?, updated_at = ? "
                "WHERE account_id = ?",
                (result.score, reasons, now, result.account_id))
            released = tuple(r["order_id"] for r in conn.execute(
                "SELECT order_id FROM held_orders WHERE account_id = ? AND released_at IS NULL "
                "ORDER BY order_id", (result.account_id,)))
            conn.execute(
                "UPDATE held_orders SET released_at = ? WHERE account_id = ? AND released_at IS NULL",
                (now, result.account_id))
            return Action("release", result.account_id, result.score, released)


def list_held_orders(db_path: Path | str | None = None,
                     include_released: bool = False) -> list[dict[str, Any]]:
    """Held orders for the UI. Display only: never feed these back into scoring."""
    query = "SELECT * FROM held_orders"
    if not include_released:
        query += " WHERE released_at IS NULL"
    with closing(_connect(db_path)) as conn:
        rows = conn.execute(query + " ORDER BY account_id, order_id").fetchall()
    return [{**dict(r), "reasons": json.loads(r["reasons"])} for r in rows]


def list_flagged_accounts(db_path: Path | str | None = None) -> list[dict[str, Any]]:
    """Currently flagged accounts for the UI. Display only."""
    with closing(_connect(db_path)) as conn:
        rows = conn.execute(
            "SELECT * FROM account_flags WHERE flagged = 1 ORDER BY account_id").fetchall()
    return [{**dict(r), "reasons": json.loads(r["reasons"])} for r in rows]


# ---------------------------------------------------------------------------
# CLI: score evidence saved from a recall, e.g. python karma.py evidence.json
# ---------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Score accounts from recalled evidence (one JSON object or a list).")
    parser.add_argument("evidence", help="evidence JSON file, or - for stdin")
    parser.add_argument("--enforce", action="store_true",
                        help="also hold or release orders in the action store")
    parser.add_argument("--db", help="action store, a .db file (default: state/actions.db "
                                     "or $KARMA_ACTIONS_DB)")
    parser.add_argument("--json", action="store_true", help="print results as JSON")
    args = parser.parse_args(argv)

    # Paths must be inside the project, home or temp folder (see checked_path).
    try:
        evidence = None if args.evidence == "-" else checked_path(args.evidence, ".json")
        db_path = checked_path(args.db, ".db") if args.db else None
    except ValueError as e:
        parser.error(str(e))

    if evidence is None:
        raw = json.load(sys.stdin)
    else:
        raw = json.loads(evidence.read_text(encoding="utf-8"))
    items = raw if isinstance(raw, list) else [raw]

    output = []
    for item in items:
        result = compute_karma(item)
        action = enforce(result, db_path) if args.enforce else None
        if args.json:
            entry = result.to_dict()
            if action:
                entry["action"] = {"kind": action.kind, "order_ids": list(action.order_ids)}
            output.append(entry)
        else:
            print(result.explain())
            if action and action.kind != "none":
                ids = ", ".join(action.order_ids) or "no pending orders"
                print(f"  action: {action.kind} ({ids})")
            print()
    if args.json:
        print(json.dumps(output, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
