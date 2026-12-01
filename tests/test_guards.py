import json
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import guards  # noqa: E402


def _cfg(**kw):
    base = {"dry_run": False, "kill_switch_reset": "", "max_drawdown_pct": 35.0}
    return SimpleNamespace(**{**base, **kw})


def test_kill_switch_trips_at_drawdown_and_stays_until_reset(tmp_path, monkeypatch):
    monkeypatch.setattr(guards, "ALERTS_FILE", str(tmp_path / "a.jsonl"))
    st = {}
    assert not guards.kill_switch(st, 200, _cfg())
    assert not guards.kill_switch(st, 140, _cfg())          # -30%: still trading
    assert guards.kill_switch(st, 129, _cfg())              # -35.5%: halted
    assert "halted" in st
    assert json.loads(open(tmp_path / "a.jsonl").readline())["kind"] == "kill_switch"
    assert guards.kill_switch(st, 210, _cfg())              # stays halted even after a recovery
    assert not guards.kill_switch(st, 130, _cfg(kill_switch_reset="2026-12-06"))   # reset: peak = 130
    assert st["peak_equity"] == 130 and "halted" not in st
    assert not guards.kill_switch(st, 130, _cfg(kill_switch_reset="2026-12-06"))   # same token: no re-reset


def test_kill_switch_off_in_dry_run():
    st = {"peak_equity": 500}
    assert not guards.kill_switch(st, 100, _cfg(dry_run=True))
    assert "peak_equity" not in st                           # going live starts a fresh peak


def test_trade_results_and_execution_check(tmp_path, monkeypatch):
    monkeypatch.setattr(guards, "ALERTS_FILE", str(tmp_path / "a.jsonl"))
    j = tmp_path / "t.csv"
    j.write_text(
        "event,trade_id,timestamp_utc,mode,symbol,side,position_side,qty,price,stop_loss,take_profit,equity,trigger,pnl,duration_minutes\n"
        "ENTRY,a,2026-12-07T00:00:00,LIVE,BTC/USDT:USDT,SELL,SHORT,1,100,110,,150,exit B: x,,\n"
        "PARTIAL_EXIT,a,2026-12-08T00:00:00,LIVE,BTC/USDT:USDT,SELL,SHORT,0.33,70,100,,,TP1,9.9,\n"
        "EXIT,a,2026-12-09T00:00:00,LIVE,BTC/USDT:USDT,SELL,SHORT,0.67,100,100,,,breakeven,0.1,\n"
        "ENTRY,b,2026-12-07T00:00:00,LIVE,ETH/USDT:USDT,BUY,LONG,2,50,45,,150,exit B: x,,\n"
        "EXIT,b,2026-12-10T00:00:00,LIVE,ETH/USDT:USDT,BUY,LONG,2,42,45,,,stop,-16,\n")
    res = guards.trade_results(str(j))
    assert [t["trade_id"] for t in res] == ["a", "b"]
    assert abs(res[0]["r"] - 1.0) < 1e-9 and abs(res[1]["r"] + 1.6) < 1e-9
    st = {}
    guards.execution_check(st, str(j))
    lines = open(tmp_path / "a.jsonl").read().splitlines()
    assert len(lines) == 1 and "ETH" in lines[0]            # only the -1.6R trade
    guards.execution_check(st, str(j))
    assert len(open(tmp_path / "a.jsonl").read().splitlines()) == 1   # alerted once
