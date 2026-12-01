"""
Safety rails (added 2026-12-01, before going live):

alert()            -- record a problem for notify.py, which posts it to the
                      repo's "Bot alert" GitHub issue (you get an email /
                      GitHub app notification).
kill_switch()      -- LIVE only: stop NEW entries once account equity is more
                      than MAX_DRAWDOWN_PCT below its peak. Open trades keep
                      being managed. Stays halted until you set the repo
                      Variable KILL_SWITCH_RESET to a new value (any text, e.g.
                      today's date) -- that also restarts the peak from the
                      current equity (do the same after a deposit/withdrawal).
trade_results()    -- per-trade results in R from the journal (shared with
                      golive_check.py).
execution_check()  -- LIVE only: alert when a closed trade lost clearly more
                      than its planned risk (slippage, a stop that wasn't on
                      the exchange, a missed exit).
"""
import csv
import datetime
import json
import os

ALERTS_FILE = os.environ.get("ALERTS_FILE", "alerts_out.txt")


def alert(kind: str, message: str):
    print(f"[ALERT:{kind}] {message}")
    try:
        with open(ALERTS_FILE, "a") as f:
            f.write(json.dumps({"kind": kind, "message": message}) + "\n")
    except OSError:
        pass


# --------------------------------------------------------------------------
def kill_switch(state: dict, equity: float, cfg) -> bool:
    """Updates the peak / halt in `state` (caller saves it). True = no new entries."""
    if cfg.dry_run:
        # paper trading doesn't move the real balance: start the peak fresh on go-live
        state.pop("peak_equity", None)
        return False
    token = (cfg.kill_switch_reset or "").strip()
    if token and token != state.get("kill_reset_token"):
        state["kill_reset_token"] = token
        state.pop("halted", None)
        state["peak_equity"] = equity
        print(f"[guard] KILL_SWITCH_RESET={token!r}: halt cleared, peak restarted at ${equity:.2f}.")
    peak = max(float(state.get("peak_equity") or equity), equity)
    state["peak_equity"] = peak
    halted = state.get("halted")
    if halted:
        print(f"[guard] Kill switch is ON since {halted['since']} ({halted['reason']}). "
              "No new entries; open trades are still managed. Set KILL_SWITCH_RESET to resume.")
        return True
    limit = cfg.max_drawdown_pct / 100
    if limit > 0 and equity < peak * (1 - limit):
        dd = 1 - equity / peak
        state["halted"] = {
            "since": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="minutes"),
            "reason": f"equity ${equity:.2f} is {dd:.1%} below its peak ${peak:.2f} (limit {cfg.max_drawdown_pct:g}%)",
        }
        alert("kill_switch", "Kill switch tripped: " + state["halted"]["reason"]
              + ". New entries stopped, open trades still managed. Review, then set the repo Variable "
              "KILL_SWITCH_RESET to a new value to resume.")
        return True
    return False


# --------------------------------------------------------------------------
def trade_results(journal_path: str, mode: str | None = None) -> list:
    """Closed trades from the journal: [{trade_id, symbol, mode, t_in, t_out,
    risk_usd, pnl, r, reason, plan_b, equity_in}] in exit order. Partial
    exits are summed into their trade. R = pnl / (|entry - stop| x qty)."""
    if not os.path.exists(journal_path):
        return []
    entries, pnl, exits = {}, {}, {}
    with open(journal_path, newline="") as f:
        for row in csv.DictReader(f):
            tid = row["trade_id"]
            if mode and row["mode"] != mode:
                continue
            if row["event"] == "ENTRY":
                try:
                    risk = abs(float(row["price"]) - float(row["stop_loss"])) * float(row["qty"])
                except (TypeError, ValueError):
                    continue
                entries[tid] = {"trade_id": tid, "symbol": row["symbol"], "mode": row["mode"],
                                "t_in": row["timestamp_utc"], "risk_usd": risk,
                                "plan_b": "exit B:" in (row.get("trigger") or ""),
                                "equity_in": float(row["equity"]) if row.get("equity") else None}
            elif row["event"] in ("EXIT", "PARTIAL_EXIT"):
                try:
                    pnl[tid] = pnl.get(tid, 0.0) + float(row["pnl"] or 0)
                except ValueError:
                    pass
                if row["event"] == "EXIT":
                    exits[tid] = (row["timestamp_utc"], row.get("trigger") or "")
    out = []
    for tid, (t_out, reason) in exits.items():
        e = entries.get(tid)
        if not e or e["risk_usd"] <= 0:
            continue
        out.append({**e, "t_out": t_out, "pnl": pnl.get(tid, 0.0),
                    "r": pnl.get(tid, 0.0) / e["risk_usd"], "reason": reason})
    return sorted(out, key=lambda t: t["t_out"])


def execution_check(state: dict, journal_path: str, max_loss_r: float = 1.3):
    """Alerts once per LIVE trade that lost more than max_loss_r x its planned risk."""
    done = list(state.get("exec_checked", []))
    seen = set(done)
    for t in trade_results(journal_path, mode="LIVE"):
        if t["trade_id"] in seen:
            continue
        seen.add(t["trade_id"])
        done.append(t["trade_id"])
        if t["r"] < -max_loss_r:
            alert("execution", f"{t['symbol']} trade {t['trade_id']} lost {t['r']:.2f}R (${t['pnl']:.2f} vs "
                               f"${t['risk_usd']:.2f} planned risk) -- exit '{t['reason']}'. Check fills/slippage on BingX.")
    state["exec_checked"] = done[-300:]
