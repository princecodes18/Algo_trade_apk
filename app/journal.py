"""Trading journal: one entry per trading day, holding that day's trades and screenshots.

Stored locally under <DATA_DIR>/journal (data/ is git-ignored). Nothing here talks to the broker.

Trade fields follow the trading-intelligence trade-journal template
(.claude/skills/trading-intelligence/templates/trade-journal-template.md): trade overview,
higher-timeframe context, setup checklist, planned/actual execution, post-trade review.

The setup checklist is the user's own list (checklist.json). A new day entry copies the list
as it is at that moment, so editing the list later changes new entries only.

Older versions stored one entry per trade; those files are grouped by date into day entries
the first time they are read, after a copy of the original file is kept as entries.v1-backup.json.
"""

from __future__ import annotations

import json
import re
import shutil
import threading
import uuid
from datetime import date, datetime
from pathlib import Path

from app.dhan.auth import IST

MAX_IMAGES_PER_ENTRY = 8  # per trade
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_TRADES_PER_DAY = 20
MAX_CHECKLIST_ITEMS = 20
CHECKLIST_LABEL_MAX = 120
IMAGE_NAME = re.compile(r"^[0-9a-f]{32}\.(png|jpg|webp|gif)$")
CHECK_KEY = re.compile(r"^[a-z0-9_]{1,40}$")

SESSIONS = ("Morning killzone", "Mid-day", "Afternoon killzone", "Other")
DIRECTIONS = ("Long", "Short")
BIASES = ("Bullish", "Bearish", "Neutral")
MARKET_STATES = ("LRLR", "HRLR")
ADHERENCE = ("Yes", "Partial", "No")
CHECKLIST = (  # the starting checklist, until the user saves their own
    ("htf_level", "Price reached HTF key level / liquidity pool"),
    ("purge", "Liquidity purge / stop hunt observed"),
    ("displacement", "Clear displacement with fair value gap"),
    ("mss", "Market structure shift on the execution timeframe"),
    ("killzone", "Killzone / time window active"),
    ("rr", "Risk-to-reward of at least 1:2 verified before entry"),
)
TEXT_FIELDS = {  # name -> max length
    "instrument": 80,
    "strategy": 80,
    "draw_on_liquidity": 200,
    "news": 200,
    "execution_quality": 2000,
    "lessons": 4000,
    "notes": 4000,
}
CHOICE_FIELDS = {
    "session": SESSIONS,
    "direction": DIRECTIONS,
    "bias": BIASES,
    "market_state": MARKET_STATES,
    "rule_adherence": ADHERENCE,
}
NUMBER_FIELDS = ("entry", "stop", "tp1", "tp2", "qty", "exit", "pnl")
NUMBER_LABELS = {
    "tp1": "Take-profit 1",
    "tp2": "Take-profit 2",
    "qty": "Quantity",
    "pnl": "Net P&L",
}


def journal_options() -> dict:
    """Choices for the journal form (single source for the template and validation)."""
    return {
        "sessions": SESSIONS,
        "directions": DIRECTIONS,
        "biases": BIASES,
        "market_states": MARKET_STATES,
        "adherence": ADHERENCE,
        "max_images": MAX_IMAGES_PER_ENTRY,
        "max_trades": MAX_TRADES_PER_DAY,
    }


def default_checklist() -> list[dict]:
    return [{"key": k, "label": label} for k, label in CHECKLIST]


class JournalError(ValueError):
    """A user-facing validation problem."""


class DuplicateDay(JournalError):
    """A day entry for that date already exists."""

    def __init__(self, day: str, entry_id: str) -> None:
        super().__init__(f"{day} already has a journal entry. Open it to add trades.")
        self.entry_id = entry_id


def _sniff_image(head: bytes) -> str | None:
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    return None


def _number(raw, name: str) -> float | None:
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw)
    raw = str(raw or "").strip().replace(",", "").replace("₹", "")
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        label = NUMBER_LABELS.get(name, name.replace("_", " ").title())
        raise JournalError(f"{label} must be a number.") from None


def r_multiple(e: dict) -> float | None:
    """Achieved R = (exit - entry) / (entry - stop), signed by direction."""
    entry, stop, exit_ = e.get("entry"), e.get("stop"), e.get("exit")
    if entry is None or stop is None or exit_ is None or entry == stop:
        return None
    sign = -1.0 if e.get("direction") == "Short" else 1.0
    risk = (entry - stop) * sign
    if risk <= 0:
        return None
    return round((exit_ - entry) * sign / risk, 2)


def _now() -> str:
    return datetime.now(IST).strftime("%Y-%m-%dT%H:%M:%S")


def _trade_order(t: dict) -> tuple:
    return (t.get("time") or "99:99", t.get("trade_id", ""))


def migrate_legacy(items: list[dict]) -> tuple[list[dict], bool]:
    """Group old one-trade-per-entry records by date into day entries (nothing is dropped)."""
    legacy = [x for x in items if isinstance(x, dict) and "trades" not in x]
    if not legacy:
        return items, False
    days = [x for x in items if isinstance(x, dict) and "trades" in x]
    by_date = {d["date"]: d for d in days}
    for e in sorted(legacy, key=lambda x: (x.get("date", ""), x.get("time", ""))):
        day = e.get("date") or ""
        entry = by_date.get(day)
        if entry is None:
            entry = {
                "id": uuid.uuid4().hex[:12],
                "date": day,
                "checklist_items": default_checklist(),
                "trades": [],
                "created": e.get("created", ""),
                "updated": e.get("updated", ""),
            }
            by_date[day] = entry
            days.append(entry)
        trade = {k: v for k, v in e.items() if k not in ("date", "created", "updated", "r")}
        trade.setdefault("images", [])
        trade.setdefault("checklist", [])
        entry["trades"].append(trade)
        if e.get("created") and (not entry["created"] or e["created"] < entry["created"]):
            entry["created"] = e["created"]
        if e.get("updated", "") > entry.get("updated", ""):
            entry["updated"] = e["updated"]
    return days, True


class Journal:
    def __init__(self, data_dir: Path) -> None:
        self.dir = Path(data_dir) / "journal"
        self.img_dir = self.dir / "images"
        self.file = self.dir / "entries.json"
        self.checklist_file = self.dir / "checklist.json"
        self.lock = threading.Lock()

    # ------------------------------------------------------------------ storage
    def _load(self) -> list[dict]:
        try:
            data = json.loads(self.file.read_text("utf-8"))
        except (FileNotFoundError, ValueError):
            return []
        if not isinstance(data, list):
            return []
        days, changed = migrate_legacy(data)
        if changed:
            backup = self.dir / "entries.v1-backup.json"
            if not backup.exists():
                shutil.copy2(self.file, backup)
            self._save(days)
        return days

    def _write_json(self, path: Path, value) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(value, indent=1, ensure_ascii=False), "utf-8")
        tmp.replace(path)

    def _save(self, days: list[dict]) -> None:
        self._write_json(self.file, days)

    # ------------------------------------------------------------------ checklist
    def checklist(self) -> list[dict]:
        """The checklist new day entries start with."""
        try:
            items = json.loads(self.checklist_file.read_text("utf-8"))
            if isinstance(items, list) and all(
                isinstance(i, dict) and CHECK_KEY.match(str(i.get("key", ""))) and i.get("label")
                for i in items
            ):
                return [{"key": i["key"], "label": str(i["label"])} for i in items]
        except (FileNotFoundError, ValueError):
            pass
        return default_checklist()

    def set_checklist(self, items) -> list[dict]:
        """Save the user's checklist. Items are labels or {key, label}; keys are kept when given."""
        if not isinstance(items, list):
            raise JournalError("Send the checklist as a list of items.")
        out: list[dict] = []
        seen: set[str] = set()
        for raw in items:
            key, label = (
                (raw.get("key"), raw.get("label")) if isinstance(raw, dict) else (None, raw)
            )
            label = " ".join(str(label or "").split())[:CHECKLIST_LABEL_MAX]
            if not label:
                continue
            key = str(key or "")
            if not CHECK_KEY.match(key) or key in seen:
                key = "c" + uuid.uuid4().hex[:8]
            seen.add(key)
            out.append({"key": key, "label": label})
        if not out:
            raise JournalError("The checklist needs at least one item.")
        if len(out) > MAX_CHECKLIST_ITEMS:
            raise JournalError(f"Keep the checklist to {MAX_CHECKLIST_ITEMS} items or fewer.")
        with self.lock:
            self._write_json(self.checklist_file, out)
        return out

    # ------------------------------------------------------------------ reads
    @staticmethod
    def _present(day: dict) -> dict:
        """A day entry with its trades in time order and the day's totals."""
        trades = sorted(day.get("trades", []), key=_trade_order)
        for t in trades:
            t["r"] = r_multiple(t)
        pnls = [t["pnl"] for t in trades if t.get("pnl") is not None]
        return {
            **day,
            "trades": trades,
            "trade_count": len(trades),
            "wins": sum(p > 0 for p in pnls),
            "losses": sum(p < 0 for p in pnls),
            "net": round(sum(pnls), 2) if pnls else None,
            "image_count": sum(len(t.get("images", [])) for t in trades),
        }

    def entries(self) -> list[dict]:
        """Day entries, newest day first."""
        with self.lock:
            items = self._load()
        return sorted(
            (self._present(d) for d in items), key=lambda d: d.get("date", ""), reverse=True
        )

    def get(self, entry_id: str) -> dict | None:
        return next((e for e in self.entries() if e["id"] == entry_id), None)

    def summary(self) -> dict:
        days = self.entries()
        trades = [t for d in days for t in d["trades"]]
        nets = [t["pnl"] for t in trades if t.get("pnl") is not None]
        last = days[0] if days else None
        return {
            "count": len(trades),
            "days": len(days),
            "wins": sum(p > 0 for p in nets),
            "losses": sum(p < 0 for p in nets),
            "net": round(sum(nets), 2),
            "last": (
                {"date": last["date"], "trade_count": last["trade_count"], "net": last["net"]}
                if last
                else None
            ),
        }

    # ------------------------------------------------------------------ auto journal
    def imported(self) -> set[str]:
        """Broker trades already journaled once (so a deleted one is not added back)."""
        try:
            return set(json.loads((self.dir / "imported.json").read_text("utf-8")))
        except (FileNotFoundError, ValueError, TypeError):
            return set()

    def add_auto(self, day: str, found: list[dict], again: bool = False) -> int:
        """Add broker trades (app/journal_import.py) to the day's entry; returns how many.

        A trade already typed in by hand (same day, within 5 minutes) is not added twice.
        ``again`` re-adds trades the user removed earlier (the manual import button).
        """

        def minutes(t: str) -> int:
            return int(t[:2]) * 60 + int(t[3:])

        with self.lock:
            items = self._load()
            entry = next((d for d in items if d.get("date") == day), None)
            trades = list(entry["trades"]) if entry else []
            have = {t.get("source_id") for t in trades}
            by_hand = [t for t in trades if not t.get("source_id") and t.get("time")]
            seen = self.imported()
            added = 0
            for f in found:
                sid = f["source_id"]
                if sid in have or (sid in seen and not again):
                    continue
                twin = next(
                    (m for m in by_hand if abs(minutes(m["time"]) - minutes(f["time"])) <= 5), None
                )
                if twin is not None:
                    by_hand.remove(twin)
                elif len(trades) < MAX_TRADES_PER_DAY:
                    blank = {k: "" for k in (*TEXT_FIELDS, *CHOICE_FIELDS)}
                    trades.append(
                        {"id": uuid.uuid4().hex[:12], **blank, **f, "checklist": [], "images": []}
                    )
                    added += 1
                else:
                    continue
                seen.add(sid)
            if added:
                now = _now()
                if entry is None:
                    entry = {
                        "id": uuid.uuid4().hex[:12],
                        "date": day,
                        "checklist_items": self.checklist(),
                        "created": now,
                    }
                    items.append(entry)
                self._assign_trade_ids(day, trades, renumber=False)
                entry["trades"] = trades
                entry["updated"] = now
                self._save(items)
            self._write_json(self.dir / "imported.json", sorted(seen))
        return added

    def image_path(self, name: str) -> Path | None:
        if not IMAGE_NAME.match(name or ""):
            return None
        path = self.img_dir / name
        return path if path.is_file() else None

    # ------------------------------------------------------------------ validation
    @staticmethod
    def _day(payload: dict) -> str:
        try:
            return date.fromisoformat(str(payload.get("date") or "").strip()).isoformat()
        except ValueError:
            raise JournalError("Choose the day you are journaling.") from None

    @staticmethod
    def _trade_fields(t: dict, keys: set[str]) -> dict:
        out: dict = {}
        tm = str(t.get("time") or "").strip()
        if tm and not re.fullmatch(r"\d{2}:\d{2}", tm):
            raise JournalError("Time must look like 09:45.")
        out["time"] = tm
        for name, limit in TEXT_FIELDS.items():
            out[name] = str(t.get(name) or "").strip()[:limit]
        if not out["instrument"]:
            raise JournalError("Enter the instrument (e.g. NIFTY 25200 CE).")
        for name, allowed in CHOICE_FIELDS.items():
            val = str(t.get(name) or "").strip()
            out[name] = val if val in allowed else ""
        for name in NUMBER_FIELDS:
            out[name] = _number(t.get(name), name)
        checked = t.get("checklist") or []
        out["checklist"] = [k for k in checked if isinstance(k, str) and k in keys]
        return out

    @staticmethod
    def _read_images(files) -> list[tuple[str, bytes]]:
        blobs: list[tuple[str, bytes]] = []
        for f in files:
            if not f or not getattr(f, "filename", None):
                continue
            blob = f.read(MAX_IMAGE_BYTES + 1)
            if len(blob) > MAX_IMAGE_BYTES:
                raise JournalError(f"{f.filename}: screenshots must be 10 MB or smaller.")
            kind = _sniff_image(blob[:16])
            if kind is None:
                raise JournalError(f"{f.filename}: only PNG, JPEG, WebP or GIF images are allowed.")
            blobs.append((f"{uuid.uuid4().hex}.{kind}", blob))
        return blobs

    def _write_images(self, blobs: list[tuple[str, bytes]]) -> list[str]:
        if blobs:
            self.img_dir.mkdir(parents=True, exist_ok=True)
        for name, blob in blobs:
            (self.img_dir / name).write_bytes(blob)
        return [name for name, _ in blobs]

    def _prepare(self, payload: dict, files, existing: dict | None, checklist_items: list[dict]):
        """Validate a day payload.

        Returns (date, [(trade fields, kept images, new image blobs, old trade or None)]).
        """
        if not isinstance(payload, dict):
            raise JournalError("The entry could not be read. Reload the page and retry.")
        day = self._day(payload)
        trades = payload.get("trades")
        if not isinstance(trades, list) or not trades:
            raise JournalError("Add at least one trade.")
        if len(trades) > MAX_TRADES_PER_DAY:
            raise JournalError(f"A day entry holds at most {MAX_TRADES_PER_DAY} trades.")
        keys = {c["key"] for c in checklist_items}
        old_by_id = {t["id"]: t for t in (existing or {}).get("trades", [])}
        prepared = []
        for n, t in enumerate(trades, 1):
            if not isinstance(t, dict):
                raise JournalError(f"Trade {n} could not be read.")
            try:
                fields = self._trade_fields(t, keys)
                old = old_by_id.get(str(t.get("id") or ""))
                remove = set(t.get("remove_images") or [])
                kept = [i for i in (old or {}).get("images", []) if i not in remove]
                upload = str(t.get("upload") or "")
                new_files = files(upload) if upload else []
                if (
                    len(kept) + len([f for f in new_files if f and f.filename])
                    > MAX_IMAGES_PER_ENTRY
                ):
                    raise JournalError(
                        f"Attach at most {MAX_IMAGES_PER_ENTRY} screenshots per trade."
                    )
                blobs = self._read_images(new_files)
            except JournalError as exc:
                raise JournalError(f"Trade {n}: {exc}") from None
            prepared.append((fields, kept, blobs, old))
        return day, prepared

    @staticmethod
    def _assign_trade_ids(day: str, trades: list[dict], renumber: bool) -> None:
        prefix = "#" + day.replace("-", "")
        if renumber:
            for t in trades:
                t.pop("trade_id", None)
        used = [
            int(t["trade_id"].rsplit("-", 1)[1])
            for t in trades
            if str(t.get("trade_id", "")).startswith(prefix + "-")
            and t["trade_id"].rsplit("-", 1)[1].isdigit()
        ]
        n = max(used, default=0)
        for t in sorted(trades, key=_trade_order):
            if not str(t.get("trade_id", "")).startswith(prefix + "-"):
                n += 1
                t["trade_id"] = f"{prefix}-{n:02d}"

    @classmethod
    def _join(cls, day: str, auto: list[dict], new: list[dict]) -> list[dict]:
        """Auto trades the writer never saw plus the writer's trades, with unique trade IDs."""
        used = {t.get("trade_id") for t in auto}
        for t in new:
            if t.get("trade_id") in used:
                del t["trade_id"]
        trades = auto + new
        cls._assign_trade_ids(day, trades, renumber=False)
        return trades

    def _build_trades(self, day: str, prepared, renumber: bool) -> list[dict]:
        trades = []
        for fields, kept, blobs, old in prepared:
            trade = {"id": old["id"] if old else uuid.uuid4().hex[:12]}
            if old and old.get("trade_id"):
                trade["trade_id"] = old["trade_id"]
            if old and old.get("source_id"):
                trade["source_id"] = old["source_id"]
            if old and "rules_broken" in old:  # written by the import, not by the form
                trade["rules_broken"] = old["rules_broken"]
            trade.update(fields)
            trade["images"] = kept + self._write_images(blobs)
            trades.append(trade)
        self._assign_trade_ids(day, trades, renumber)
        return trades

    # ------------------------------------------------------------------ writes
    def create(self, payload: dict, files) -> dict:
        """New day entry. ``files(key)`` returns the uploads for a trade's ``upload`` key."""
        checklist_items = self.checklist()
        day, prepared = self._prepare(payload, files, None, checklist_items)
        with self.lock:
            items = self._load()
            clash = next((d for d in items if d.get("date") == day), None)
            if clash is not None and not all(t.get("source_id") for t in clash["trades"]):
                raise DuplicateDay(day, clash["id"])
            now = _now()
            if clash is not None:  # auto-journaled while this entry was being typed: keep both
                new = self._build_trades(day, prepared, renumber=False)
                clash["trades"] = self._join(day, clash["trades"], new)
                clash["updated"] = now
                self._save(items)
                return self._present(clash)
            entry = {
                "id": uuid.uuid4().hex[:12],
                "date": day,
                "checklist_items": checklist_items,
                "trades": self._build_trades(day, prepared, renumber=False),
                "created": now,
                "updated": now,
            }
            items.append(entry)
            self._save(items)
        return self._present(entry)

    def update(self, entry_id: str, payload: dict, files) -> dict:
        with self.lock:
            entry = next((d for d in self._load() if d["id"] == entry_id), None)
        if entry is None:
            raise KeyError(entry_id)
        checklist_items = entry.get("checklist_items") or default_checklist()
        day, prepared = self._prepare(payload, files, entry, checklist_items)
        with self.lock:
            items = self._load()
            entry = next((d for d in items if d["id"] == entry_id), None)
            if entry is None:
                raise KeyError(entry_id)
            clash = next((d for d in items if d.get("date") == day and d["id"] != entry_id), None)
            if clash is not None:
                raise DuplicateDay(day, clash["id"])
            before = {i for t in entry.get("trades", []) for i in t.get("images", [])}
            known = payload.get("known")  # trade ids the form was opened with
            unseen = [
                t
                for t in entry.get("trades", [])
                if isinstance(known, list) and t.get("source_id") and t["id"] not in known
            ]
            entry["trades"] = self._build_trades(day, prepared, renumber=day != entry["date"])
            if unseen:
                entry["trades"] = self._join(day, unseen, entry["trades"])
            entry["date"] = day
            entry["updated"] = _now()
            self._save(items)
        after = {i for t in entry["trades"] for i in t.get("images", [])}
        for name in before - after:
            self._delete_image(name)
        return self._present(entry)

    def delete(self, entry_id: str) -> bool:
        with self.lock:
            items = self._load()
            entry = next((e for e in items if e["id"] == entry_id), None)
            if entry is None:
                return False
            items.remove(entry)
            self._save(items)
        for t in entry.get("trades", []):
            for name in t.get("images", []):
                self._delete_image(name)
        return True

    def _delete_image(self, name: str) -> None:
        path = self.image_path(name)
        if path is not None:
            path.unlink(missing_ok=True)
