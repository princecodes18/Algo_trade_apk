"""Trading journal: day entries holding several trades, screenshots per trade, the saved
checklist, the move from one-entry-per-trade files, the JSON API and the dashboard tile."""

import io
import json

import pytest

from app import create_app
from app.config import TestConfig
from app.dhan.client import DhanClient
from app.journal import Journal, r_multiple
from tests.conftest import csrf

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 64


@pytest.fixture
def japp(tmp_path, token_file):
    return create_app(TestConfig, TOKEN_FILE=token_file, DATA_DIR=tmp_path / "data")


@pytest.fixture
def jc(japp):
    return japp.test_client()


def trade(**over):
    base = {
        "time": "09:41",
        "session": "Morning killzone",
        "instrument": "NIFTY 25200 CE",
        "direction": "Long",
        "strategy": "Obsidian",
        "entry": "25210",
        "stop": "25180",
        "exit": "25270",
        "pnl": "1306.50",
        "rule_adherence": "Yes",
        "lessons": "Waited for the CE retest.",
        "checklist": ["purge", "killzone"],
    }
    base.update(over)
    return base


def day(*trades, date="2026-12-04"):
    return {"date": date, "trades": list(trades) or [trade()]}


def post(jc, url, payload, files=()):
    """files: (upload key, file name, bytes)"""
    token = csrf(jc)
    data = {"payload": json.dumps(payload)}
    for key, name, blob in files:
        data.setdefault(f"images-{key}", []).append((io.BytesIO(blob), name))
    return jc.post(
        url, data=data, headers={"X-CSRF-Token": token}, content_type="multipart/form-data"
    )


def test_a_day_entry_holds_several_trades_with_their_screenshots(jc, tmp_path):
    payload = day(
        trade(upload="t0"),
        trade(
            time="10:15",
            instrument="NIFTY 25150 PE",
            direction="Short",
            entry="120",
            stop="140",
            exit="160",
            pnl="-1200",
            checklist=["mss", "nope"],
            upload="t1",
        ),
    )
    r = post(
        jc,
        "/api/journal",
        payload,
        [("t0", "a.png", PNG), ("t1", "b.jpg", JPG), ("t1", "c.png", PNG)],
    )
    assert r.status_code == 201, r.get_json()
    e = r.get_json()["entry"]
    assert e["date"] == "2026-12-04" and e["trade_count"] == 2
    assert e["wins"] == 1 and e["losses"] == 1 and e["net"] == 106.5
    first, second = e["trades"]
    assert first["trade_id"] == "#20261204-01" and second["trade_id"] == "#20261204-02"
    assert first["r"] == 2.0 and second["r"] == -2.0  # short: (120-160)/(140-120)
    assert first["checklist"] == ["purge", "killzone"] and second["checklist"] == [
        "mss"
    ]  # unknown keys dropped
    assert len(first["images"]) == 1 and len(second["images"]) == 2
    img = jc.get(f"/journal/image/{second['images'][0]}")
    assert (
        img.status_code == 200
        and img.data == JPG
        and img.headers["X-Content-Type-Options"] == "nosniff"
    )
    stored = json.loads((tmp_path / "data" / "journal" / "entries.json").read_text("utf-8"))
    assert len(stored) == 1 and len(stored[0]["trades"]) == 2
    listing = jc.get("/api/journal").get_json()
    s = listing["summary"]
    assert s["count"] == 2 and s["days"] == 1 and s["wins"] == 1 and s["losses"] == 1
    assert s["last"] == {"date": "2026-12-04", "trade_count": 2, "net": 106.5}
    assert len(listing["checklist"]) == 6


def test_one_entry_per_day(jc):
    first = post(jc, "/api/journal", day()).get_json()["entry"]
    r = post(jc, "/api/journal", day())
    assert r.status_code == 409 and r.get_json()["id"] == first["id"]
    assert "already has a journal entry" in r.get_json()["error"]
    other = post(jc, "/api/journal", day(date="2026-12-03")).get_json()["entry"]
    # moving a day onto a date that is taken is refused too
    assert post(jc, f"/api/journal/{other['id']}", day(date="2026-12-04")).status_code == 409


def test_writes_need_csrf(jc):
    r = jc.post(
        "/api/journal", data={"payload": json.dumps(day())}, content_type="multipart/form-data"
    )
    assert r.status_code == 400
    assert jc.get("/api/journal").get_json()["entries"] == []


def test_rejects_non_images_and_bad_fields(jc, tmp_path):
    r = post(
        jc,
        "/api/journal",
        day(trade(upload="t0")),
        [("t0", "evil.png", b"<script>alert(1)</script>")],
    )
    assert r.status_code == 400 and "PNG, JPEG, WebP or GIF" in r.get_json()["error"]
    assert not list((tmp_path / "data" / "journal").glob("images/*"))
    bad = post(jc, "/api/journal", day(trade(), trade(instrument="  ")))
    assert bad.status_code == 400 and bad.get_json()["error"].startswith("Trade 2:")
    assert "number" in post(jc, "/api/journal", day(trade(entry="abc"))).get_json()["error"]
    assert post(jc, "/api/journal", day(date="04/12/2026")).status_code == 400
    assert post(jc, "/api/journal", {"date": "2026-12-04", "trades": []}).status_code == 400
    too_many = [("t0", f"s{i}.png", PNG) for i in range(9)]
    assert (
        "at most 8"
        in post(jc, "/api/journal", day(trade(upload="t0")), too_many).get_json()["error"]
    )
    no_payload = jc.post("/api/journal", data={}, headers={"X-CSRF-Token": csrf(jc)})
    assert no_payload.status_code == 400
    assert jc.get("/api/journal").get_json()["entries"] == []
    # unknown choices are dropped, not stored
    e = post(jc, "/api/journal", day(trade(direction="Sideways"))).get_json()["entry"]
    assert e["trades"][0]["direction"] == ""


def test_editing_a_day_adds_changes_and_removes_trades(jc, tmp_path):
    e = post(
        jc,
        "/api/journal",
        day(trade(upload="t0"), trade(time="11:00", upload="t1")),
        [("t0", "a.png", PNG), ("t1", "b.png", PNG)],
    ).get_json()["entry"]
    t1, t2 = e["trades"]
    old_shot, dropped_shot = t1["images"][0], t2["images"][0]
    payload = day(
        trade(id=t1["id"], pnl="-450", exit="25195", remove_images=[old_shot], upload="t0"),
        trade(time="13:40", instrument="NIFTY 25300 CE", pnl="800"),  # new trade; trade 2 left out
    )
    upd = post(jc, f"/api/journal/{e['id']}", payload, [("t0", "c.jpg", JPG)])
    assert upd.status_code == 200, upd.get_json()
    u = upd.get_json()["entry"]
    assert [t["trade_id"] for t in u["trades"]] == ["#20261204-01", "#20261204-02"]
    kept = u["trades"][0]
    assert kept["id"] == t1["id"] and kept["pnl"] == -450 and kept["r"] == -0.5
    assert len(kept["images"]) == 1 and kept["images"][0].endswith(".jpg")
    assert u["net"] == 350 and u["trade_count"] == 2
    for gone in (old_shot, dropped_shot):  # removed screenshot and the removed trade's screenshot
        assert jc.get(f"/journal/image/{gone}").status_code == 404
        assert not (tmp_path / "data" / "journal" / "images" / gone).exists()
    assert post(jc, "/api/journal/doesnotexist", day()).status_code == 404


def test_moving_a_day_renumbers_its_trades(jc):
    e = post(jc, "/api/journal", day(trade(), trade(time="10:00"))).get_json()["entry"]
    payload = day(*[trade(id=t["id"], time=t["time"]) for t in e["trades"]], date="2026-12-03")
    u = post(jc, f"/api/journal/{e['id']}", payload).get_json()["entry"]
    assert [t["trade_id"] for t in u["trades"]] == ["#20261203-01", "#20261203-02"]


def test_delete_removes_the_day_and_its_files(jc, tmp_path):
    e = post(jc, "/api/journal", day(trade(upload="t0")), [("t0", "a.png", PNG)]).get_json()[
        "entry"
    ]
    token = csrf(jc)
    r = jc.post(f"/api/journal/{e['id']}/delete", headers={"X-CSRF-Token": token})
    assert r.status_code == 200 and r.get_json()["summary"]["count"] == 0
    assert not list((tmp_path / "data" / "journal" / "images").glob("*"))
    assert (
        jc.post(f"/api/journal/{e['id']}/delete", headers={"X-CSRF-Token": token}).status_code
        == 404
    )


def test_custom_checklist_is_used_by_new_entries_only(jc):
    old = post(jc, "/api/journal", day(date="2026-12-03")).get_json()["entry"]
    token = csrf(jc)
    items = [
        {"key": "purge", "label": "Stop hunt   seen"},
        {"label": "Bias written down before 09:15"},
        {"label": "  "},
    ]
    r = jc.post("/api/journal/checklist", json={"items": items}, headers={"X-CSRF-Token": token})
    assert r.status_code == 200, r.get_json()
    saved = r.get_json()["checklist"]
    assert [c["label"] for c in saved] == ["Stop hunt seen", "Bias written down before 09:15"]
    assert saved[0]["key"] == "purge" and saved[1]["key"].startswith("c")
    assert jc.get("/api/journal").get_json()["checklist"] == saved  # stays until changed
    new = post(jc, "/api/journal", day(trade(checklist=[saved[1]["key"], "killzone"]))).get_json()[
        "entry"
    ]
    assert new["checklist_items"] == saved
    assert new["trades"][0]["checklist"] == [saved[1]["key"]]  # not on this entry's list
    again = jc.get("/api/journal").get_json()["entries"]
    assert (
        next(d for d in again if d["id"] == old["id"])["checklist_items"][0]["key"] == "htf_level"
    )
    empty = jc.post(
        "/api/journal/checklist", json={"items": [" "]}, headers={"X-CSRF-Token": token}
    )
    assert empty.status_code == 400
    assert jc.post("/api/journal/checklist", json={"items": ["x"]}).status_code == 400  # CSRF


def test_old_one_trade_entries_are_grouped_into_days(tmp_path):
    folder = tmp_path / "journal"
    folder.mkdir()
    legacy = [
        {
            "id": "a1",
            "trade_id": "#20261204-02",
            "date": "2026-12-04",
            "time": "10:30",
            "instrument": "B",
            "pnl": -200.0,
            "entry": None,
            "stop": None,
            "exit": None,
            "checklist": ["mss"],
            "images": ["x.png"],
            "created": "2026-12-04T18:00:00",
            "updated": "2026-12-04T18:05:00",
        },
        {
            "id": "a0",
            "trade_id": "#20261204-01",
            "date": "2026-12-04",
            "time": "09:20",
            "instrument": "A",
            "pnl": 500.0,
            "checklist": [],
            "images": [],
            "created": "2026-12-04T17:00:00",
            "updated": "2026-12-04T17:00:00",
        },
        {
            "id": "b0",
            "trade_id": "#20261203-01",
            "date": "2026-12-03",
            "time": "",
            "instrument": "C",
            "pnl": None,
            "images": [],
            "created": "2026-12-03T17:00:00",
            "updated": "2026-12-03T17:00:00",
        },
    ]
    (folder / "entries.json").write_text(json.dumps(legacy), "utf-8")
    j = Journal(tmp_path)
    days = j.entries()
    assert [d["date"] for d in days] == ["2026-12-04", "2026-12-03"]
    dec4 = days[0]
    assert [t["instrument"] for t in dec4["trades"]] == ["A", "B"]
    assert [t["trade_id"] for t in dec4["trades"]] == ["#20261204-01", "#20261204-02"]
    assert dec4["trades"][1]["images"] == ["x.png"] and dec4["trades"][1]["checklist"] == ["mss"]
    assert dec4["net"] == 300 and dec4["created"] == "2026-12-04T17:00:00"
    assert [c["key"] for c in dec4["checklist_items"]][:2] == ["htf_level", "purge"]
    assert days[1]["net"] is None
    assert json.loads((folder / "entries.v1-backup.json").read_text("utf-8")) == legacy
    rewritten = json.loads((folder / "entries.json").read_text("utf-8"))
    assert all("trades" in d for d in rewritten) and sum(len(d["trades"]) for d in rewritten) == 3
    assert j.summary()["count"] == 3 and j.summary()["days"] == 2


def test_image_route_only_serves_journal_files(jc):
    post(jc, "/api/journal", day(trade(upload="t0")), [("t0", "a.png", PNG)])
    for name in ("..%2Fentries.json", "entries.json", "../journal/entries.json", "a" * 32 + ".exe"):
        assert jc.get(f"/journal/image/{name}").status_code == 404, name


def test_r_multiple_for_shorts_and_missing_values():
    assert r_multiple({"direction": "Short", "entry": 100, "stop": 110, "exit": 80}) == 2.0
    assert r_multiple({"direction": "Long", "entry": 100, "stop": 100, "exit": 120}) is None
    assert r_multiple({"direction": "Long", "entry": 100, "stop": None, "exit": 120}) is None
    assert r_multiple({"direction": "Long", "entry": 100, "stop": 110, "exit": 120}) is None


def test_dashboard_shows_the_journal_tile(jc, logged_in, monkeypatch):
    monkeypatch.setattr(DhanClient, "get_profile", lambda self: {})
    monkeypatch.setattr(DhanClient, "get_fund_limits", lambda self: {"availabelBalance": 1000.0})
    monkeypatch.setattr(DhanClient, "get_holdings", lambda self: [])
    monkeypatch.setattr(DhanClient, "get_positions", lambda self: [])
    post(jc, "/api/journal", day(trade(), trade(time="10:00", pnl="-306.5")))
    html = jc.get("/").get_data(as_text=True)
    assert 'id="journal-tile"' in html and 'id="journal-dialog"' in html
    assert 'id="jt-count">2<' in html and "Last: 2026-12-04 · 2 trades" in html
    assert "journal.js" in html and 'id="jd-start-tpl"' in html and 'id="jd-trade-tpl"' in html
