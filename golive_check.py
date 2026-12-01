"""
Go-live check (added 2026-12-01): is the paper bot ready to trade real money?

    python3 golive_check.py [--runs runs.json] [--open-alerts N] [--out golive_report.md]

Compares the paper trades of the current strategy (exit plan B, entries whose
trigger says "exit B:") with what the backtest expects, and checks that the
bot itself ran reliably. Started by the "Go-live check" workflow (Saturday
evening, or by hand), which posts the report as a GitHub issue.

A short paper period can't prove the edge (the backtest needs hundreds of
trades for that). What it CAN show: the bot runs every cycle, the paper
trades behave like the backtest's trades, and no trade lost more than it
was supposed to. Those are the hard checks; the rest is shown for context.
"""
import argparse
import datetime
import json
import os

from guards import trade_results

# --- the bar (backtest, exit plan B 1h, 2024-04 -> 2026-12: win 27%, avg R +0.07,
#     max DD 23% at 2% risk; RESEARCH_NOTES.md section 5) ---
MIN_TRADES = 15            # closed plan-B paper trades
MIN_AVG_R = -0.10          # backtest +0.07; a small sample can sit below it
WIN_RATE = (0.15, 0.50)    # backtest 27%
MAX_PAPER_DD = 0.15        # realized paper drawdown
WORST_R = -1.3             # a trade should never lose much more than its stop (-1R)
MAX_GAP_MIN = 60           # longest gap between two bot runs, last 7 days
MIN_SUCCESS = 0.95         # share of successful bot runs, last 7 days


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--journal", default="data/trades.csv")
    ap.add_argument("--state", default="data/state.json")
    ap.add_argument("--runs", help="JSON from the Actions API: workflow runs of bot.yml")
    ap.add_argument("--open-alerts", type=int, default=0, help="open 'Bot alert' issues")
    ap.add_argument("--out", default="golive_report.md")
    a = ap.parse_args()

    now = datetime.datetime.now(datetime.timezone.utc)
    checks = []   # (passed: bool | None, name, detail)  None = info only

    # ---- 1. paper results of the current strategy
    trades = [t for t in trade_results(a.journal, mode="DRY_RUN") if t["plan_b"]]
    n = len(trades)
    rs = [t["r"] for t in trades]
    wins = sum(r > 0 for r in rs)
    avg_r = sum(rs) / n if n else 0.0
    eq0 = trades[0]["equity_in"] if trades and trades[0]["equity_in"] else 150.0
    eq, peak, dd = eq0, eq0, 0.0
    for t in trades:
        eq += t["pnl"]
        peak = max(peak, eq)
        dd = max(dd, 1 - eq / peak)
    pnl = sum(t["pnl"] for t in trades)
    checks.append((n >= MIN_TRADES, "Enough paper trades", f"{n} closed (need {MIN_TRADES})"))
    checks.append((n > 0 and avg_r >= MIN_AVG_R, "Average result per trade",
                   f"{avg_r:+.2f}R (need >= {MIN_AVG_R:+.2f}R; backtest +0.07R)"))
    checks.append((n > 0 and WIN_RATE[0] <= wins / n <= WIN_RATE[1], "Win rate",
                   f"{wins}/{n} = {wins / n:.0%} (expected {WIN_RATE[0]:.0%}-{WIN_RATE[1]:.0%}; backtest 27%)" if n else "no trades"))
    checks.append((dd <= MAX_PAPER_DD, "Paper drawdown", f"{dd:.1%} (limit {MAX_PAPER_DD:.0%})"))
    worst = min(trades, key=lambda t: t["r"]) if trades else None
    checks.append((worst is None or worst["r"] >= WORST_R, "No trade lost more than its stop",
                   f"worst {worst['r']:+.2f}R ({worst['symbol'].split('/')[0]}, {worst['reason']})" if worst else "no trades"))

    # ---- 2. bot reliability
    if a.runs and os.path.exists(a.runs):
        runs = json.load(open(a.runs)).get("workflow_runs", [])
        since = now - datetime.timedelta(days=7)
        rr = sorted([r for r in runs if r.get("created_at") and
                     datetime.datetime.fromisoformat(r["created_at"].replace("Z", "+00:00")) >= since],
                    key=lambda r: r["created_at"])
        done = [r for r in rr if r.get("status") == "completed"]
        ok = sum(r.get("conclusion") == "success" for r in done)
        times = [datetime.datetime.fromisoformat(r["created_at"].replace("Z", "+00:00")) for r in rr] + [now]
        gap = max(((b - x).total_seconds() / 60 for x, b in zip(times, times[1:])), default=9999)
        checks.append((bool(done) and ok / len(done) >= MIN_SUCCESS, "Bot runs succeed",
                       f"{ok}/{len(done)} successful in the last 7 days (need {MIN_SUCCESS:.0%})"))
        checks.append((gap <= MAX_GAP_MIN, "No missed runs", f"longest gap {gap:.0f} min (limit {MAX_GAP_MIN})"))
    else:
        checks.append((False, "Bot runs succeed", "run history not available"))
    checks.append((a.open_alerts == 0, "No open bot alerts", f"{a.open_alerts} open 'Bot alert' issue(s)"))

    # ---- 3. info: open trades, targets
    state = json.load(open(a.state)) if os.path.exists(a.state) else {}
    open_paper = state.get("open_dry_run_trades", [])
    bad_tp = [t["symbol"].split("/")[0] for t in open_paper for tp in (t.get("tps") or []) if tp["price"] <= 0]
    checks.append((None, "Open paper trades", ", ".join(
        f"{t['symbol'].split('/')[0]} {t['position_side'].lower()}" for t in open_paper) or "none"))
    if bad_tp:
        checks.append((None, "Old invalid targets", f"{', '.join(bad_tp)} paper trade(s) opened before the 50% "
                                                    "target guard still carry a target at or below zero (paper only)."))

    hard = [c for c in checks if c[0] is not None]
    passed = all(c[0] for c in hard)
    verdict = "PASS -- OK to go live" if passed else "FAIL -- don't go live yet"
    lines = [f"# Go-live check {now:%Y-%m-%d %H:%M} UTC: **{verdict}**", "",
             f"Paper trades of the current strategy (exit plan B), {trades[0]['t_in'][:10] if trades else '-'} to now: "
             f"{n} closed, P/L ${pnl:+.2f} on ~${eq0:.0f} ({pnl / eq0:+.1%}).", "",
             "| | Check | Result |", "|---|---|---|"]
    for p, name, detail in checks:
        lines.append(f"| {'✅' if p else ('❌' if p is False else 'ℹ️')} | {name} | {detail} |")
    lines += ["", "A few weeks of paper trading can't prove the strategy's edge -- that rests on the backtest. "
              "These checks show the bot runs reliably and its trades behave like the backtest's.",
              "", "**Going live:** set the repo Variable `DRY_RUN` to `false` (Settings -> Secrets and variables -> "
              "Actions -> Variables). Suggested start: `RISK_PCT_PER_TRADE` 1 in bot.yml for the first weeks, then 2. "
              "Kill switch: no new entries once equity is `MAX_DRAWDOWN_PCT` (35%) below its peak; "
              "set `KILL_SWITCH_RESET` to a new value to resume."]
    open(a.out, "w").write("\n".join(lines) + "\n")
    print("\n".join(lines))
    with open(os.environ.get("GITHUB_OUTPUT", os.devnull), "a") as f:
        f.write(f"verdict={'PASS' if passed else 'FAIL'}\n")


if __name__ == "__main__":
    main()
