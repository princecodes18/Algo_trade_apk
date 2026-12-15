"""Contracts, collector and session calendar for ict_transfer_nse_index (N-R01, N-R12, N-R22)."""

import json
from datetime import date, datetime, time

import responses

from app.dhan.auth import IST, DhanSession
from app.dhan.client import DhanClient
from app.dhan.contracts import (
    Contract,
    lot_size,
    near_month,
    parse_futures,
    weekly_expiry_weekday,
)
from app.market.calendar import session_rules
from app.strategy.ict_transfer.collect import collect, read_rows
from tests.conftest import API

HEAD = (
    "SEM_EXM_EXCH_ID,SEM_SMST_SECURITY_ID,SEM_INSTRUMENT_NAME,SEM_TRADING_SYMBOL,"
    "SEM_LOT_UNITS,SEM_EXPIRY_DATE,SEM_TICK_SIZE"
)
MASTER = [
    HEAD,
    "NSE,58875,FUTIDX,NIFTY-Dec2026-FUT,65.0,2026-12-29 14:30:00,10.0000",
    "NSE,60000,FUTIDX,NIFTY-Jan2027-FUT,65.0,2027-01-26 14:30:00,10.0000",
    "NSE,70000,FUTIDX,NIFTYNXT50-Dec2026-FUT,25.0,2026-12-29 14:30:00,5.0000",
    "BSE,80000,FUTIDX,SENSEX-Dec2026-FUT,20.0,2026-12-31 14:30:00,5.0000",
]


def _weekday(d):
    return d.weekday() < 5


def test_parse_futures_keeps_only_our_underlyings():
    got = parse_futures(MASTER)
    assert [c.sid for c in got] == ["58875", "60000"]
    assert got[0] == Contract("NIFTY", "58875", date(2026, 12, 29), 65, 0.1)


def test_nt06_contract_terms_by_date():
    old, new = date(2025, 2, 27), date(2026, 2, 3)
    assert (lot_size("NIFTY", old), weekly_expiry_weekday(old)) == (75, 3)
    assert (lot_size("NIFTY", new), weekly_expiry_weekday(new)) == (65, 1)


def test_nr22_roll():
    dec, jan = parse_futures(MASTER)
    both = [dec, jan]
    assert near_month(both, date(2026, 12, 23), {}, _weekday) == dec  # 4 sessions left
    assert near_month(both, date(2026, 12, 25), {}, _weekday) == jan  # T-2
    assert near_month(both, date(2026, 12, 29), {}, _weekday) == jan  # expiry day
    oi = {dec.expiry: 10, jan.expiry: 11}
    assert near_month(both, date(2026, 12, 10), oi, _weekday) == jan
    # in October the near month was a contract we never collected: do not trade December
    assert near_month(both, date(2026, 10, 15), {}, _weekday) is None


def test_nr01_session_regimes():
    assert session_rules(date(2025, 12, 5))["name"] == "VWAP"
    assert session_rules(date(2025, 12, 8))["futures_pre_open"] is True
    assert session_rules(date(2026, 8, 3))["name"] == "CAS1"
    assert session_rules(date(2026, 12, 4))["fo_close"] == time(15, 40)
    assert session_rules(date(2026, 12, 7))["fo_close"] == time(15, 45)
    assert session_rules(date(2026, 11, 8))["special"] == "muhurat"
    assert session_rules(date(2026, 2, 1))["special"] == "budget"


def _candles(t: datetime, oi=None) -> dict:
    body = {k: [100.0] for k in ("open", "high", "low", "close")}
    body["timestamp"] = [int(t.replace(tzinfo=IST).timestamp())]
    if oi is not None:
        body["open_interest"] = [oi]
    return body


@responses.activate
def test_collect_merges_and_survives_a_failure(tmp_path):
    def reply(request):
        body = json.loads(request.body)
        if body["securityId"] == "60000":
            return 400, {}, json.dumps({"errorCode": "DH-905", "errorMessage": "no"})
        oi = 5 if body.get("oi") else None
        return 200, {}, json.dumps(_candles(datetime(2026, 12, 10, 9, 15), oi))

    for path in ("/charts/intraday", "/charts/historical"):
        responses.add_callback(responses.POST, API + path, callback=reply)
    client = DhanClient(DhanSession("1", "t", "u", "tok", "2030-01-01T00:00:00+05:30"))
    for _ in range(2):  # a second run must not duplicate rows
        failed = collect(client, tmp_path, parse_futures(MASTER), date(2026, 12, 11), pause=0)
    assert len(failed) == 1 and "NIFTY_2027-01-26" in failed[0]
    rows = read_rows(tmp_path / "bars" / "NIFTY_2026-12-29.csv")
    assert rows == [["2026-12-10T09:15:00", "100.0", "100.0", "100.0", "100.0", "5"]]
    assert (tmp_path / "daily" / "INDIAVIX.csv").exists()
    assert "NIFTY_2026-12-29" in json.loads((tmp_path / "contracts.json").read_text())
