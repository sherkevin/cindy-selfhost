"""Local simulated credit and gift-card ledger for the self-hosted billing panel (M07).

The ledger mirrors the shapes the existing Desktop billing projection already
expects from the model-access service:

* ``balance``: ``scale: 9`` decimal strings ``planCredits``/``purchasedCredits``
  /``promotionalCredits``/``available`` and an RFC 3339 ``observedAt``;
* ``gift card``: the ``AVAILABLE``/``CLAIMED_BY_YOU`` card shape and an
  ``APPLIED`` credit with an optional expiry;
* ``credit usage``: per-pool ``remaining``/``used``/``total`` plus promotional
  grant rows.

Everything is synthetic.  Gift codes are caller-supplied test codes, amounts
and accounts are synthetic, and this module has no payment, network, model or
credential path at all: it only reads and writes one explicit SQLite file.

Repeated redemption of the same code is idempotent for the same account: the
unique entry key means the balance and the detail list change once.  A second
account redeeming the same code gets ``GIFT_CARD_ALREADY_CLAIMED`` and is not
credited.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

BILLING_SCHEMA_VERSION = 1
BILLING_INTERFACE_VERSION = 1
SECONDS_SCALE = 1_000_000_000
MAX_AMOUNT_INTEGER_DIGITS = 12
MAX_LIST_ENTRIES = 10000
MAX_ID_LENGTH = 128
MAX_SENDER_LENGTH = 80
MAX_MESSAGE_LENGTH = 240
MAX_VALIDITY_DAYS = 3650

ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,127}$")
CODE_RE = re.compile(r"^[0-9A-HJKMNP-TV-Z]{16}$")
MONEY_RE = re.compile(r"^(?:0|[1-9]\d{0,11})(?:\.\d{1,2})?$")
DECIMAL_RE = re.compile(r"^(?:0|[1-9]\d{0,11})(?:\.\d{1,9})?$")
FACE_CODE_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
CURRENCIES = frozenset({"CNY", "USD"})
POOLS = ("plan", "purchased", "promotional")
DESTINATIONS = {"PROMOTIONAL": "promotional", "PURCHASED": "purchased"}


class BillingError(Exception):
    """A billing input/state error with a stable code and HTTP hint."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        category: str = "billing_invalid",
        status: int = 400,
        detail: str | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.category = category
        self.status = status
        self.detail = detail
        self.retryable = retryable

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": str(self),
            "category": self.category,
            "status": self.status,
            "detail": self.detail,
            "retryable": self.retryable,
        }


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_time(value: Any, label: str) -> str | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        seconds = float(value)
        if seconds > 10_000_000_000:
            seconds /= 1000.0
        try:
            return _iso(datetime.fromtimestamp(seconds, timezone.utc))
        except (OverflowError, OSError, ValueError):
            raise BillingError("CARD_INVALID", f"{label} is invalid", status=400) from None
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            raise BillingError("CARD_INVALID", f"{label} is invalid", status=400) from None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return _iso(parsed)
    raise BillingError("CARD_INVALID", f"{label} is invalid", status=400)


def _safe_id(value: Any, label: str) -> str:
    if not isinstance(value, str) or not ID_RE.fullmatch(value):
        raise BillingError("INVALID_ACCOUNT", f"{label} is invalid", status=400)
    return value


def normalize_code(value: Any) -> str | None:
    """Normalize a test gift code like the shared client rules (no I/L/O/U)."""
    if not isinstance(value, str):
        return None
    compact = re.sub(r"[\s-]", "", value).upper().replace("O", "0").replace("I", "1").replace("L", "1")
    return compact if CODE_RE.fullmatch(compact) else None


def format_code(code: str) -> str:
    return re.sub(r"(.{4})(?=.)", r"\1-", code)


def _require_code(value: Any) -> str:
    code = normalize_code(value)
    if code is None:
        raise BillingError("GIFT_CARD_NOT_FOUND", "gift card was not found", status=404)
    return code


def _scaled_money(value: Any, label: str, *, maximum: int | None = None) -> int:
    if isinstance(value, bool):
        raise BillingError("CARD_INVALID", f"{label} is invalid", status=400)
    text = str(value) if isinstance(value, (int, str)) else None
    if text is None or not MONEY_RE.fullmatch(text):
        raise BillingError("CARD_INVALID", f"{label} is invalid", status=400)
    whole, _, fraction = text.partition(".")
    scaled = int(whole) * SECONDS_SCALE + int((fraction or "").ljust(9, "0") or "0")
    if scaled <= 0:
        raise BillingError("CARD_INVALID", f"{label} must be greater than zero", status=400)
    if maximum is not None and scaled > maximum:
        raise BillingError("CARD_INVALID", f"{label} is too large", status=400)
    return scaled


def _scaled_from_decimal(value: Any, label: str) -> int:
    if isinstance(value, bool):
        raise BillingError("CHARGE_INVALID", f"{label} is invalid", status=400)
    if isinstance(value, int):
        text = str(value)
    elif isinstance(value, float) and math.isfinite(value):
        text = format(value, ".9f").rstrip("0").rstrip(".")
    elif isinstance(value, str):
        text = value
    else:
        raise BillingError("CHARGE_INVALID", f"{label} is invalid", status=400)
    if not DECIMAL_RE.fullmatch(text):
        raise BillingError("CHARGE_INVALID", f"{label} is invalid", status=400)
    whole, _, fraction = text.partition(".")
    scaled = int(whole) * SECONDS_SCALE + int((fraction or "").ljust(9, "0") or "0")
    if scaled <= 0:
        raise BillingError("CHARGE_INVALID", f"{label} must be greater than zero", status=400)
    return scaled


def _decimal_text(scaled: int, *, places: int = 9) -> str:
    sign = "-" if scaled < 0 else ""
    whole, fraction = divmod(abs(scaled), SECONDS_SCALE)
    if fraction == 0:
        return f"{sign}{whole}"
    digits = f"{fraction:09d}"[:places].rstrip("0")
    return f"{sign}{whole}.{digits}" if digits else f"{sign}{whole}"


def _card_amount_text(scaled: int) -> str:
    return _decimal_text(scaled, places=2)


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _open(path: str | os.PathLike[str], *, create: bool) -> sqlite3.Connection | None:
    target = Path(path).expanduser()
    if target.exists() and target.is_symlink():
        raise BillingError("BILLING_LEDGER_INVALID", "ledger must not be a symlink", category="billing_ledger_invalid")
    if not target.exists():
        if not create:
            return None
        parent = target.parent
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            os.chmod(parent, 0o700)
        except OSError:
            pass
    try:
        connection = sqlite3.connect(str(target), timeout=30.0, isolation_level=None)
    except sqlite3.Error:
        raise BillingError("BILLING_LEDGER_INVALID", "billing ledger is unreadable", category="billing_ledger_invalid") from None
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA busy_timeout=30000")
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA journal_mode=DELETE")
        connection.execute("PRAGMA synchronous=FULL")
        if create:
            _ensure_schema(connection)
            os.chmod(target, 0o600)
        else:
            _check_schema(connection)
    except sqlite3.Error:
        connection.close()
        raise BillingError("BILLING_LEDGER_INVALID", "billing ledger schema is invalid", category="billing_ledger_invalid") from None
    return connection


def _ensure_schema(connection: sqlite3.Connection) -> None:
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS billing_meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS gift_cards (
            code TEXT PRIMARY KEY,
            card_id TEXT NOT NULL UNIQUE,
            amount_scaled INTEGER NOT NULL,
            currency TEXT NOT NULL,
            face_code TEXT NOT NULL,
            sender_name TEXT NOT NULL,
            message TEXT,
            destination TEXT NOT NULL,
            claim_deadline TEXT,
            validity_days INTEGER,
            status TEXT NOT NULL,
            claimed_by TEXT,
            claimed_at TEXT,
            created_at TEXT NOT NULL,
            content_hash TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS billing_entries (
            entry_id TEXT PRIMARY KEY,
            account_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            pool TEXT NOT NULL,
            amount_scaled INTEGER NOT NULL,
            currency TEXT NOT NULL,
            source_id TEXT NOT NULL UNIQUE,
            occurred_at TEXT NOT NULL,
            detail_json TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS billing_entries_account_idx
            ON billing_entries(account_id, occurred_at);
        """
    )
    connection.execute(
        "INSERT OR IGNORE INTO billing_meta(key, value) VALUES('schemaVersion', ?)",
        (str(BILLING_SCHEMA_VERSION),),
    )


def _check_schema(connection: sqlite3.Connection) -> None:
    try:
        row = connection.execute("SELECT value FROM billing_meta WHERE key='schemaVersion'").fetchone()
        if row is None or str(row[0]) != str(BILLING_SCHEMA_VERSION):
            raise sqlite3.DatabaseError("unsupported billing schema")
        connection.execute("SELECT entry_id FROM billing_entries LIMIT 0")
    except sqlite3.DatabaseError:
        raise BillingError("BILLING_LEDGER_INVALID", "billing ledger schema is unsupported", category="billing_ledger_invalid") from None


def _billing_currency(connection: sqlite3.Connection) -> str:
    row = connection.execute("SELECT value FROM billing_meta WHERE key='currency'").fetchone()
    return str(row[0]) if row else "CNY"


def _set_currency(connection: sqlite3.Connection, currency: str) -> None:
    existing = _billing_currency(connection)
    if existing != currency:
        if connection.execute("SELECT 1 FROM gift_cards LIMIT 1").fetchone():
            raise BillingError("CARD_CURRENCY_MISMATCH", "gift card currency differs from the ledger currency", status=400)
    connection.execute(
        "INSERT INTO billing_meta(key, value) VALUES('currency', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (currency,),
    )


def _card_text(value: Any, label: str, max_length: int) -> str:
    if not isinstance(value, str):
        raise BillingError("CARD_INVALID", f"{label} is invalid", status=400)
    text = value.strip()
    if not text or len(text) > max_length:
        raise BillingError("CARD_INVALID", f"{label} is invalid", status=400)
    return text


def _card_document(raw: Mapping[str, Any]) -> dict[str, Any]:
    code = normalize_code(raw.get("code"))
    if code is None:
        raise BillingError("CARD_INVALID", "card code is not a synthetic gift code", status=400)
    currency = raw.get("currency") or "CNY"
    if currency not in CURRENCIES:
        raise BillingError("CARD_INVALID", "card currency is invalid", status=400)
    amount_scaled = _scaled_money(raw.get("amount"), "amount")
    face_code = raw.get("faceCode") or "warm"
    if not isinstance(face_code, str) or not FACE_CODE_RE.fullmatch(face_code):
        raise BillingError("CARD_INVALID", "faceCode is invalid", status=400)
    sender = _card_text(raw.get("senderName"), "senderName", MAX_SENDER_LENGTH)
    message = raw.get("message")
    if message is not None:
        if not isinstance(message, str) or len(message) > MAX_MESSAGE_LENGTH:
            raise BillingError("CARD_INVALID", "message is invalid", status=400)
        message = message.strip() or None
    destination = raw.get("destination") or "PROMOTIONAL"
    if destination not in DESTINATIONS:
        raise BillingError("CARD_INVALID", "destination is invalid", status=400)
    claim_deadline = _parse_time(raw.get("claimDeadline"), "claimDeadline")
    validity_days = raw.get("validityDays")
    if validity_days is not None and (
        isinstance(validity_days, bool) or not isinstance(validity_days, int)
        or validity_days < 1 or validity_days > MAX_VALIDITY_DAYS
    ):
        raise BillingError("CARD_INVALID", "validityDays is invalid", status=400)
    if destination == "PROMOTIONAL":
        if claim_deadline is None or validity_days is None:
            raise BillingError("CARD_INVALID", "promotional cards need claimDeadline and validityDays", status=400)
    elif claim_deadline is not None or validity_days is not None:
        raise BillingError("CARD_INVALID", "purchased cards are permanent and carry no claim terms", status=400)
    document = {
        "code": code,
        "amount": _card_amount_text(amount_scaled),
        "currency": currency,
        "faceCode": face_code,
        "senderName": sender,
        "message": message,
        "destination": destination,
        "claimDeadline": claim_deadline,
        "validityDays": validity_days,
    }
    document["amountScaled"] = amount_scaled
    document["contentHash"] = hashlib.sha256(_json(document).encode()).hexdigest()
    return document


def seed_cards(ledger_path: str | os.PathLike[str], cards: Sequence[Mapping[str, Any]], *, now: datetime | None = None) -> dict[str, Any]:
    """Seed synthetic cards. Re-seeding the same code/content is a duplicate."""
    if not cards:
        raise BillingError("CARD_INVALID", "no gift cards were supplied", status=400)
    documents = [_card_document(raw) for raw in cards]
    connection = _open(ledger_path, create=True)
    assert connection is not None
    result = {"ok": True, "received": len(documents), "seeded": 0, "duplicates": 0, "codes": []}
    try:
        connection.execute("BEGIN IMMEDIATE")
        for document in documents:
            _set_currency(connection, document["currency"])
            existing = connection.execute("SELECT content_hash FROM gift_cards WHERE code=?", (document["code"],)).fetchone()
            if existing is not None:
                if existing["content_hash"] != document["contentHash"]:
                    raise BillingError("CARD_CONFLICT", "gift code was reused with different content", status=409)
                result["duplicates"] += 1
                result["codes"].append(format_code(document["code"]))
                continue
            connection.execute(
                """INSERT INTO gift_cards(
                    code, card_id, amount_scaled, currency, face_code, sender_name, message,
                    destination, claim_deadline, validity_days, status, claimed_by, claimed_at,
                    created_at, content_hash
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    document["code"], "gift-" + document["contentHash"][:16], document["amountScaled"],
                    document["currency"], document["faceCode"], document["senderName"], document["message"],
                    document["destination"], document["claimDeadline"], document["validityDays"],
                    "AVAILABLE", None, None, _iso(now or _utcnow()), document["contentHash"],
                ),
            )
            result["seeded"] += 1
            result["codes"].append(format_code(document["code"]))
        connection.execute("COMMIT")
    except Exception:
        connection.execute("ROLLBACK")
        raise
    finally:
        connection.close()
    return result


def _card_status(row: Mapping[str, Any], account: str | None, now: datetime) -> str:
    if row["status"] == "VOIDED":
        return "VOIDED"
    if row["status"] == "CLAIMED":
        return "CLAIMED_BY_YOU" if row["claimed_by"] == account else "CLAIMED"
    deadline = row["claim_deadline"]
    if deadline is not None and _iso(now) > deadline:
        return "EXPIRED"
    return "AVAILABLE"


def _card_projection(row: Mapping[str, Any], account: str | None, now: datetime) -> dict[str, Any]:
    return {
        "status": _card_status(row, account, now),
        "amount": _card_amount_text(int(row["amount_scaled"])),
        "faceCode": row["face_code"],
        "face": None,
        "senderName": row["sender_name"],
        "message": row["message"],
        "destination": row["destination"],
        "claimDeadline": row["claim_deadline"],
        "validityDays": row["validity_days"],
        "claimedAt": row["claimed_at"],
    }


def preview_card(ledger_path: str | os.PathLike[str], code_value: Any, *, account: str | None = None,
                 now: datetime | None = None) -> dict[str, Any]:
    code = _require_code(code_value)
    connection = _open(ledger_path, create=False)
    if connection is None:
        raise BillingError("GIFT_CARD_NOT_FOUND", "gift card was not found", status=404)
    try:
        row = connection.execute("SELECT * FROM gift_cards WHERE code=?", (code,)).fetchone()
        if row is None:
            raise BillingError("GIFT_CARD_NOT_FOUND", "gift card was not found", status=404)
        return {"ok": True, "card": _card_projection(row, _safe_id(account, "account") if account else None, now or _utcnow())}
    finally:
        connection.close()


def _entry_projection(row: Mapping[str, Any]) -> dict[str, Any]:
    detail = json.loads(row["detail_json"] or "{}")
    return {
        "entryId": row["entry_id"],
        "accountId": row["account_id"],
        "kind": row["kind"],
        "pool": row["pool"],
        "amount": _decimal_text(int(row["amount_scaled"])),
        "currency": row["currency"],
        "sourceId": row["source_id"],
        "occurredAt": row["occurred_at"],
        "detail": detail,
    }


def list_entries(ledger_path: str | os.PathLike[str], account: str, *, limit: int = 100) -> dict[str, Any]:
    account = _safe_id(account, "account")
    limit = max(1, min(int(limit), MAX_LIST_ENTRIES))
    connection = _open(ledger_path, create=False)
    if connection is None:
        return {"ok": True, "count": 0, "entries": [], "ledgerExists": False}
    try:
        rows = connection.execute(
            "SELECT * FROM billing_entries WHERE account_id=? ORDER BY occurred_at DESC, entry_id LIMIT ?",
            (account, limit),
        ).fetchall()
        return {"ok": True, "count": len(rows), "entries": [_entry_projection(row) for row in rows], "ledgerExists": True}
    finally:
        connection.close()


def _pool_totals(connection: sqlite3.Connection, account: str) -> dict[str, int]:
    totals = {pool: 0 for pool in POOLS}
    used = {pool: 0 for pool in POOLS}
    for row in connection.execute(
        "SELECT pool, SUM(amount_scaled) AS total, SUM(CASE WHEN amount_scaled < 0 THEN -amount_scaled ELSE 0 END) AS used "
        "FROM billing_entries WHERE account_id=? GROUP BY pool",
        (account,),
    ):
        if row["pool"] in totals:
            totals[row["pool"]] = int(row["total"] or 0)
            used[row["pool"]] = int(row["used"] or 0)
    return {pool: totals[pool] for pool in POOLS} | {"_used": used}


def balance(ledger_path: str | os.PathLike[str], account: str, *, now: datetime | None = None) -> dict[str, Any]:
    account = _safe_id(account, "account")
    connection = _open(ledger_path, create=False)
    if connection is None:
        totals = {pool: 0 for pool in POOLS}
    else:
        try:
            totals = _pool_totals(connection, account)
            totals = {pool: totals[pool] for pool in POOLS}
        finally:
            connection.close()
    available = sum(totals.values())
    return {
        "ok": True,
        "scale": 9,
        "planCredits": _decimal_text(totals["plan"]),
        "purchasedCredits": _decimal_text(totals["purchased"]),
        "promotionalCredits": _decimal_text(totals["promotional"]),
        "available": _decimal_text(available),
        "observedAt": _iso(now or _utcnow()),
    }


def credit_usage(ledger_path: str | os.PathLike[str], account: str, *, now: datetime | None = None) -> dict[str, Any]:
    account = _safe_id(account, "account")
    connection = _open(ledger_path, create=False)
    if connection is None:
        totals = {pool: 0 for pool in POOLS} | {"_used": {pool: 0 for pool in POOLS}}
        grants: list[dict[str, Any]] = []
    else:
        try:
            totals = _pool_totals(connection, account)
            usage_used = {pool: totals["_used"][pool] for pool in POOLS}
            grants = []
            for row in connection.execute(
                "SELECT * FROM billing_entries WHERE account_id=? AND kind='gift_card' ORDER BY occurred_at, entry_id",
                (account,),
            ):
                detail = json.loads(row["detail_json"] or "{}")
                original = int(detail.get("amountScaled") or row["amount_scaled"])
                allocated = min(original, usage_used.get(row["pool"], 0))
                usage_used[row["pool"]] = usage_used.get(row["pool"], 0) - allocated
                remaining = original - allocated
                grants.append({
                    "grantId": row["entry_id"],
                    "displayName": detail.get("senderName"),
                    "source": {"type": "gift_card", "senderName": detail.get("senderName")},
                    "originalAmount": _decimal_text(original),
                    "usedAmount": _decimal_text(allocated),
                    "remainingAmount": _decimal_text(remaining),
                    "expiresAt": detail.get("expiresAt"),
                    "state": "active" if remaining > 0 else "depleted",
                })
        finally:
            connection.close()
    available = sum(totals[pool] for pool in POOLS)
    remaining = {pool: _decimal_text(totals[pool]) for pool in POOLS}
    used_text = {pool: _decimal_text(totals["_used"][pool]) for pool in POOLS}
    return {
        "ok": True,
        "scale": 9,
        "available": _decimal_text(available),
        "plan": {"remaining": remaining["plan"], "used": None, "total": None},
        "purchased": {
            "remaining": remaining["purchased"],
            "used": used_text["purchased"],
            "total": _decimal_text(totals["purchased"] + totals["_used"]["purchased"]),
        },
        "promotional": {
            "remaining": remaining["promotional"],
            "used": used_text["promotional"],
            "total": _decimal_text(totals["promotional"] + totals["_used"]["promotional"]),
        },
        "promotionalGrants": grants,
        "promotionalGrantsComplete": True,
        "promotionalGrantConsistency": "OBSERVED",
        "ledgerUpdatedAt": None,
        "observedAt": _iso(now or _utcnow()),
    }


def redeem_card(ledger_path: str | os.PathLike[str], code_value: Any, account: str,
                *, now: datetime | None = None) -> dict[str, Any]:
    """Redeem once per code. The same account repeating it is a duplicate."""
    code = _require_code(code_value)
    account = _safe_id(account, "account")
    moment = now or _utcnow()
    connection = _open(ledger_path, create=True)
    assert connection is not None
    try:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute("SELECT * FROM gift_cards WHERE code=?", (code,)).fetchone()
        if row is None:
            raise BillingError("GIFT_CARD_NOT_FOUND", "gift card was not found", status=404)
        status = _card_status(row, account, moment)
        if status == "VOIDED":
            raise BillingError("GIFT_CARD_VOIDED", "gift card is no longer available", status=409)
        if status == "EXPIRED":
            raise BillingError("GIFT_CARD_EXPIRED", "gift card has expired", status=409)
        if status == "CLAIMED":
            raise BillingError("GIFT_CARD_ALREADY_CLAIMED", "gift card was already claimed", status=409)
        duplicate = status == "CLAIMED_BY_YOU"
        if duplicate:
            entry = connection.execute(
                "SELECT * FROM billing_entries WHERE source_id=?", ("gift:" + code,)
            ).fetchone()
            if entry is None:  # claimed without an entry is inconsistent; fail closed.
                raise BillingError("BILLING_LEDGER_INVALID", "claimed card has no credit entry", category="billing_ledger_invalid")
        else:
            claimed_at = _iso(moment)
            expires_at = None
            if row["destination"] == "PROMOTIONAL":
                expires_at = _iso(moment + timedelta(days=int(row["validity_days"])))
            detail = {
                "cardId": row["card_id"],
                "code": format_code(code),
                "faceCode": row["face_code"],
                "senderName": row["sender_name"],
                "amountScaled": int(row["amount_scaled"]),
                "expiresAt": expires_at,
                "noRealPayment": True,
            }
            entry_id = "entry-" + hashlib.sha256(("gift:" + code).encode()).hexdigest()[:16]
            connection.execute(
                """INSERT INTO billing_entries(
                    entry_id, account_id, kind, pool, amount_scaled, currency, source_id, occurred_at, detail_json
                ) VALUES(?,?,?,?,?,?,?,?,?)""",
                (
                    entry_id, account, "gift_card", DESTINATIONS[row["destination"]],
                    int(row["amount_scaled"]), row["currency"], "gift:" + code, claimed_at, _json(detail),
                ),
            )
            connection.execute(
                "UPDATE gift_cards SET status='CLAIMED', claimed_by=?, claimed_at=? WHERE code=?",
                (account, claimed_at, code),
            )
            entry = connection.execute("SELECT * FROM billing_entries WHERE entry_id=?", (entry_id,)).fetchone()
        totals = _pool_totals(connection, account)
        connection.execute("COMMIT")
    except Exception:
        connection.execute("ROLLBACK")
        raise
    finally:
        connection.close()
    detail = json.loads(entry["detail_json"] or "{}")
    card = _card_projection(row, account, moment)
    card["status"] = "CLAIMED_BY_YOU"
    card["claimedAt"] = card["claimedAt"] or entry["occurred_at"]
    available = sum(totals[pool] for pool in POOLS)
    return {
        "ok": True,
        "duplicate": duplicate,
        "card": card,
        "credit": {
            "state": "APPLIED",
            "amount": _decimal_text(int(entry["amount_scaled"])),
            "expiresAt": detail.get("expiresAt"),
        },
        "entry": _entry_projection(entry),
        "balance": {
            "ok": True,
            "scale": 9,
            "planCredits": _decimal_text(totals["plan"]),
            "purchasedCredits": _decimal_text(totals["purchased"]),
            "promotionalCredits": _decimal_text(totals["promotional"]),
            "available": _decimal_text(available),
            "observedAt": _iso(moment),
        },
    }


def charge_usage(ledger_path: str | os.PathLike[str], account: str, amount: Any, *,
                 pool: str = "purchased", source_id: str, now: datetime | None = None) -> dict[str, Any]:
    """Record one synthetic usage debit; the source id is the idempotency key."""
    account = _safe_id(account, "account")
    if pool not in POOLS:
        raise BillingError("CHARGE_INVALID", "pool is invalid", status=400)
    source_id = _safe_id(source_id, "source id")
    scaled = _scaled_from_decimal(amount, "amount")
    moment = now or _utcnow()
    entry_source = "usage:" + source_id
    connection = _open(ledger_path, create=True)
    assert connection is not None
    try:
        connection.execute("BEGIN IMMEDIATE")
        existing = connection.execute("SELECT * FROM billing_entries WHERE source_id=?", (entry_source,)).fetchone()
        if existing is not None:
            if existing["account_id"] != account or existing["pool"] != pool or int(existing["amount_scaled"]) != -scaled:
                raise BillingError("CHARGE_CONFLICT", "source id was reused with different content", status=409)
            totals = _pool_totals(connection, account)
            connection.execute("COMMIT")
            return {"ok": True, "duplicate": True, "entry": _entry_projection(existing),
                    "balance": _balance_from_totals(totals, moment)}
        totals = _pool_totals(connection, account)
        if pool in {"plan", "promotional"} and totals[pool] - scaled < 0:
            raise BillingError("INSUFFICIENT_CREDITS", "usage exceeds the available credit pool", status=409)
        entry_id = "entry-" + hashlib.sha256(("usage:" + source_id).encode()).hexdigest()[:16]
        detail = {"noRealPayment": True}
        connection.execute(
            """INSERT INTO billing_entries(
                entry_id, account_id, kind, pool, amount_scaled, currency, source_id, occurred_at, detail_json
            ) VALUES(?,?,?,?,?,?,?,?,?)""",
            (
                entry_id, account, "usage", pool, -scaled, _billing_currency(connection),
                entry_source, _iso(moment), _json(detail),
            ),
        )
        totals[pool] -= scaled
        totals["_used"][pool] += scaled
        entry = connection.execute("SELECT * FROM billing_entries WHERE entry_id=?", (entry_id,)).fetchone()
        connection.execute("COMMIT")
    except Exception:
        connection.execute("ROLLBACK")
        raise
    finally:
        connection.close()
    return {"ok": True, "duplicate": False, "entry": _entry_projection(entry),
            "balance": _balance_from_totals(totals, moment)}


def _balance_from_totals(totals: Mapping[str, Any], moment: datetime) -> dict[str, Any]:
    available = sum(totals[pool] for pool in POOLS)
    return {
        "ok": True,
        "scale": 9,
        "planCredits": _decimal_text(totals["plan"]),
        "purchasedCredits": _decimal_text(totals["purchased"]),
        "promotionalCredits": _decimal_text(totals["promotional"]),
        "available": _decimal_text(available),
        "observedAt": _iso(moment),
    }
