"""
Entry point. Run ONCE PER CYCLE by a scheduler (GitHub Actions /
cron-job.org every 15 minutes). The strategy works on CLOSED daily
candles, so most runs only check open trades; a new daily candle closes
at 00:00 UTC and the first run after it looks for entries.

Each run:
1. reads account equity and open positions
2. reconciles LIVE trades that have closed on the exchange (EXIT rows)
3. manages every open trade (LIVE or DRY_RUN paper):
   - exit plan B ("structure", EXIT_PLAN default since 2026-11-10): on
     closed 1h candles, TP1 at 3R closes 1/3, TP2 at 5R closes 1/3, stop to
     entry at the first 1h BOS, then to the last swing at every BOS, the
     last 1/3 runs until the 1h CHoCH (strategy.structure_step)
   - exit plan A ("channel", trades opened before the switch): with the
     last closed daily candle, the trailing stop moves to the tighter of
     the 20-day exit channel and close - 2 ATR (strategy.trail_levels)
4. checks the daily-loss circuit breaker
5. scans the watched symbols for new entries (see strategy.py): a close
   beyond the 55-day Donchian channel; optional daily EMA trend filter
   (TREND_FILTER) and momentum filter (MOMENTUM_FILTER), both off by
   default. When more signals fire than free slots, the strongest
   momentum in the trade's direction goes first (when the filter is on).
6. builds entry / ATR stop (+ TP1/TP2 with exit plan B)
7. sizes so a stop-out risks RISK_PCT_PER_TRADE of equity
   (risk_manager.position_size)
8. DRY_RUN=true (default): journals the trade and tracks it on paper
9. DRY_RUN=false: sets leverage, sends a market entry plus a reduce-only
   stop (and, plan B, reduce-only TP1/TP2 orders); the stop is then moved
   on later runs
"""
import datetime
import sys
import traceback

from config import load_config
from exchange_client import ExchangeClient
from strategy import (
    ohlcv_to_df,
    drop_incomplete_last_candle,
    detect_trend,
    donchian_breakout,
    momentum_return,
    build_trend_entry,
    trail_levels,
    structure_targets,
)
from risk_manager import RiskManager


from guards import alert, kill_switch, execution_check  # noqa: E402


def _fetch(client, cfg, symbol, timeframe, limit):
    raw = client.fetch_ohlcv(symbol, timeframe=timeframe, limit=limit)
    return drop_incomplete_last_candle(ohlcv_to_df(raw), timeframe)


def _manage_open_trades(client, risk, cfg, symbol, live_sizes=None):
    """Uses the symbol's last CLOSED entry-timeframe candle to resolve /
    trail its open trades. Returns the dataframe for reuse, or None on
    fetch failure."""
    try:
        df = _fetch(client, cfg, symbol, cfg.entry_timeframe, cfg.entry_candle_limit)
    except Exception as e:
        print(f"[bot] {symbol}: could not fetch {cfg.entry_timeframe} candles for trade management ({e}).")
        return None
    if df.empty:
        return df
    last = df.iloc[-1]
    high, low, ts = float(last["high"]), float(last["low"]), last["ts"].isoformat()
    levels = trail_levels(df, cfg.exit_lookback, cfg.atr_period, cfg.trail_atr_mult) if cfg.exit_lookback > 0 else None

    closed = risk.reconcile_dry_run_exits(symbol, high=high, low=low, candle_ts=ts, levels=levels)
    if closed:
        print(f"[bot] {symbol}: closed {len(closed)} DRY_RUN paper trade(s), logged EXIT row(s).")
    risk.trail_live_stops(symbol, high=high, low=low, exchange_client=client, candle_ts=ts, levels=levels)

    if risk.has_structure_trade(symbol):
        try:
            h1 = _fetch(client, cfg, symbol, cfg.structure_timeframe, cfg.structure_candle_limit)
        except Exception as e:
            print(f"[bot] {symbol}: could not fetch {cfg.structure_timeframe} candles for the structure exit ({e}).")
            h1 = None
        if h1 is not None and not h1.empty:
            closed = risk.manage_structure_trades(symbol, h1, exchange_client=client, live_sizes=live_sizes)
            if closed:
                print(f"[bot] {symbol}: closed {len(closed)} DRY_RUN paper trade(s) (structure exit).")
    return df


def _momentum_ranks(client, cfg, daily_cache):
    """Returns {symbol: momentum return} for every symbol with enough
    daily history, fetching daily candles into daily_cache."""
    scores = {}
    for symbol in cfg.symbols:
        daily = daily_cache.get(symbol)
        if daily is None:
            try:
                daily = _fetch(client, cfg, symbol, cfg.daily_timeframe, cfg.daily_candle_limit)
            except Exception as e:
                print(f"[bot] {symbol}: could not fetch daily candles ({e}).")
                continue
            daily_cache[symbol] = daily
        m = momentum_return(daily, cfg.momentum_lookback_days)
        if m is not None:
            scores[symbol] = m
    return scores


def _momentum_allows(symbol, direction, scores, cfg):
    """Cross-sectional filter: longs in the top fraction, shorts in the
    bottom fraction of watched symbols by momentum."""
    if not cfg.momentum_filter:
        return True, ""
    if symbol not in scores:
        return False, "no momentum score"
    ordered = sorted(scores, key=scores.get, reverse=True)
    k = max(1, int(round(len(ordered) * cfg.momentum_top_fraction)))
    rank = ordered.index(symbol) + 1
    if direction == "bullish" and symbol in ordered[:k]:
        return True, f"momentum rank {rank}/{len(ordered)}"
    if direction == "bearish" and symbol in ordered[-k:]:
        return True, f"momentum rank {rank}/{len(ordered)}"
    return False, f"momentum rank {rank}/{len(ordered)} outside the {'top' if direction == 'bullish' else 'bottom'} {k}"


def _find_candidate(client, cfg, symbol, df_cache, daily_cache, scores, risk=None):
    daily = daily_cache.get(symbol)
    if daily is None and cfg.trend_filter:
        try:
            daily = _fetch(client, cfg, symbol, cfg.daily_timeframe, cfg.daily_candle_limit)
        except Exception as e:
            print(f"[bot] {symbol}: could not fetch daily candles ({e}). Skipping.")
            return None
        daily_cache[symbol] = daily

    trend = detect_trend(daily, ema_period=cfg.trend_ema_period) if cfg.trend_filter else None
    if trend == "neutral":
        print(f"[bot] {symbol}: daily trend neutral -- no trade.")
        return None

    df = df_cache.get(symbol)
    if df is None:
        try:
            df = _fetch(client, cfg, symbol, cfg.entry_timeframe, cfg.entry_candle_limit)
        except Exception as e:
            print(f"[bot] {symbol}: could not fetch {cfg.entry_timeframe} candles ({e}). Skipping.")
            return None
        df_cache[symbol] = df

    breakout = donchian_breakout(df, lookback=cfg.breakout_lookback, edge_only=cfg.breakout_edge_only)
    if breakout is None:
        print(f"[bot] {symbol}: no {cfg.breakout_lookback}-candle {cfg.entry_timeframe} breakout on the last closed candle.")
        return None
    if trend is not None and breakout != trend:
        print(f"[bot] {symbol}: {breakout} breakout against the daily trend ({trend}) -- no trade.")
        return None
    trend = breakout

    ok, mom_desc = _momentum_allows(symbol, trend, scores, cfg)
    if not ok:
        print(f"[bot] {symbol}: {trend} breakout skipped by momentum filter ({mom_desc}).")
        return None

    entry = build_trend_entry(
        df, trend,
        atr_period=cfg.atr_period,
        stop_atr_mult=cfg.stop_atr_mult,
        trail_atr_mult=cfg.trail_atr_mult,
    )
    if entry is None:
        print(f"[bot] {symbol}: breakout fired but ATR could not be computed. Skipping.")
        return None
    if risk is not None and risk.breakout_already_traded(symbol, trend, entry["entry_candle_ts"]):
        print(f"[bot] {symbol}: this {trend} breakout ({entry['entry_candle_ts']}) was already traded -- "
              "waiting for a new one.")
        return None

    trigger_desc = (
        f"trend following {trend}: "
        + (f"daily close vs EMA{cfg.trend_ema_period} = {trend} | " if cfg.trend_filter else "")
        + f"{cfg.entry_timeframe} close {entry['entry']:.6g} broke the {cfg.breakout_lookback}-candle "
        f"{'high' if trend == 'bullish' else 'low'} | ATR{cfg.atr_period}={entry['atr']:.6g}, "
        f"stop {cfg.stop_atr_mult:g} ATR, "
        + (f"exit B: TP1 {cfg.tp1_r:g}R ({cfg.tp1_fraction:.0%}), TP2 {cfg.tp2_r:g}R ({cfg.tp2_fraction:.0%}), "
           f"stop to entry at the 1st {cfg.structure_timeframe} BOS then to the last swing, runner to the CHoCH"
           if cfg.exit_plan == "structure" else
           f"trail: {cfg.exit_lookback}-candle channel or close - {cfg.trail_atr_mult:g} ATR, no take-profit")
        + (f" | {mom_desc}" if mom_desc else "")
    )
    strength = scores.get(symbol, 0.0) * (1 if trend == "bullish" else -1)
    return {"symbol": symbol, "direction": trend, "trigger_desc": trigger_desc,
            "entry": entry, "strength": strength}


def _try_open_candidate(client, risk, cfg, candidate, equity):
    symbol, entry, trigger_desc = candidate["symbol"], candidate["entry"], candidate["trigger_desc"]

    qty, leverage = risk.position_size(
        equity, entry["entry"], entry["stop_loss"], existing_notional=risk.total_open_notional(),
    )
    if qty <= 0:
        print(f"[bot] {symbol}: no leverage keeps a stop-out within the risk cap for this stop -- skipping.")
        return False
    notional = qty * entry["entry"]
    if notional < cfg.min_notional_usdt:
        print(f"[bot] {symbol}: size ~${notional:.2f} is below MIN_NOTIONAL_USDT -- skipping.")
        return False

    print(
        f"[bot] {symbol}: signal {entry['side'].upper()} qty~{qty:.6f} entry~{entry['entry']:.6g} "
        f"SL={entry['stop_loss']:.6g} trail={entry['trail_distance']:.6g} lev={leverage}x "
        f"margin~${notional / leverage:.2f}"
    )

    trade_id = risk.new_trade_id()
    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
    mode = "DRY_RUN" if cfg.dry_run else "LIVE"

    risk_row = {
        "trade_id": trade_id, "timestamp_utc": now_iso, "mode": mode, "symbol": symbol,
        "side": entry["side"].upper(), "position_side": entry["position_side"],
        "qty": round(qty, 6), "price": round(entry["entry"], 6),
        "stop_loss": round(entry["stop_loss"], 6), "take_profit": "",
        "equity": round(equity, 2), "trigger": trigger_desc,
    }
    structure = cfg.exit_plan == "structure"
    tps = structure_targets(entry["entry"], entry["stop_loss"], qty, cfg.tp1_r, cfg.tp2_r,
                            cfg.tp1_fraction, cfg.tp2_fraction, cfg.tp_max_move_pct) if structure else []
    if structure:
        risk_row["take_profit"] = round(tps[0]["price"], 6)
        nxt = (datetime.datetime.now(datetime.timezone.utc).replace(minute=0, second=0, microsecond=0)
               + datetime.timedelta(hours=1))
    tracked = {
        "trade_id": trade_id, "entry_time_utc": now_iso, "mode": mode, "symbol": symbol,
        "side": entry["side"].upper(), "position_side": entry["position_side"],
        "qty": round(qty, 6), "entry_price": round(entry["entry"], 6),
        "stop_loss": round(entry["stop_loss"], 6), "take_profit": None,
        "trail_distance": entry["trail_distance"], "entry_candle_ts": entry["entry_candle_ts"],
        "exit_mode": "structure" if structure else ("channel" if cfg.exit_lookback > 0 else "chandelier"),
        "trigger": trigger_desc,
    }
    if structure:
        # 1h candles from the first full hour after the entry are managed
        tracked.update({"tps": tps, "structure_from_ts": nxt.replace(tzinfo=None).isoformat(),
                        "bos_count": 0, "ref_swing": None, "last_structure_ts": None})

    risk.remember_breakout_trade(symbol, candidate["direction"], entry["entry_candle_ts"])
    if cfg.dry_run:
        risk.log_trade(risk_row)
        risk.track_dry_run_trade(tracked)
        print(f"[bot] {symbol}: DRY_RUN is on -- no order sent (logged to trade journal).")
        return True

    client.set_leverage(symbol, leverage)
    client.create_market_order_with_stops(
        symbol=symbol, side=entry["side"], amount=qty,
        stop_loss_price=entry["stop_loss"], take_profit_price=None,
        position_side=entry["position_side"],
    )
    if structure:
        close_side = "sell" if entry["side"] == "buy" else "buy"
        placed = []
        for tp in tps:
            try:
                if client.place_take_profit(symbol, close_side, tp["qty"], tp["price"], entry["position_side"]):
                    placed.append(tp)
                else:
                    print(f"[bot] {symbol}: {tp['label']} size rounds to zero -- no order, that part runs.")
            except Exception as e:
                print(f"[bot] {symbol}: could not place {tp['label']} ({e}) -- that part runs on the stop.")
                alert("order", f"{symbol}: BingX rejected the {tp['label']} order at {tp['price']:.6g} ({e}). "
                               "That part of the position runs on the stop instead.")
        tracked["tps"] = placed
    risk.log_trade(risk_row)
    risk.track_open_trade(tracked)
    print(f"[bot] {symbol}: order submitted with a reduce-only stop, logged.")
    return True


def run_once():
    cfg = load_config()
    if not cfg.api_key or not cfg.api_secret:
        print("[bot] BINGX_API_KEY / BINGX_API_SECRET are not set. Nothing to do.")
        return

    client = ExchangeClient(cfg)
    risk = RiskManager(cfg)

    equity = client.fetch_balance_usdt()
    if equity <= 0:
        print("[bot] Could not read a positive USDT balance -- aborting this cycle.")
        alert("balance", "Could not read a positive USDT balance from BingX -- cycle aborted (API key, permissions or BingX outage?).")
        return
    warning = risk.check_equity_jump(equity)
    if warning:
        print(f"[bot] WARNING: {warning}")
        alert("equity_jump", warning)

    open_positions = client.fetch_open_positions()
    exchange_open_symbols = {p.get("symbol") for p in open_positions}
    closed = risk.reconcile_closed_trades(open_positions, client)
    if closed:
        print(f"[bot] Reconciled {len(closed)} closed trade(s), logged EXIT row(s).")
    execution_check(risk.state, cfg.trades_csv_path)

    # positions on BingX that the bot isn't tracking (manual trade, lost state)
    tracked_live = {t.get("symbol") for t in risk.state.get("open_trades", [])}
    untracked = sorted(s for s in exchange_open_symbols - tracked_live if s)
    if untracked:
        alert("mismatch", f"Open BingX position(s) the bot is not tracking: {', '.join(untracked)}. "
                          "The bot will not manage their stops or targets -- close them or check data/state.json.")

    live_sizes = {}
    for p in open_positions:
        side = (p.get("side") or p.get("positionSide") or "").upper()
        try:
            live_sizes[(p.get("symbol"), side)] = float(p.get("contracts") or 0)
        except (TypeError, ValueError):
            pass

    df_cache, daily_cache = {}, {}
    for symbol in sorted(risk.occupied_symbols()):
        df_cache[symbol] = _manage_open_trades(client, risk, cfg, symbol, live_sizes)

    halted = kill_switch(risk.state, equity, cfg)
    risk._save_state()
    if halted:
        return

    if risk.circuit_breaker_tripped(equity):
        print("[bot] Daily loss circuit breaker is tripped. No new entries today.")
        return

    occupied = risk.occupied_symbols() | exchange_open_symbols
    print(
        f"[bot] Equity=${equity:.2f} | {len(occupied)}/{cfg.max_concurrent_positions} positions open "
        f"({sorted(occupied) or 'none'}) | watching {len(cfg.symbols)} symbols"
    )
    if len(occupied) >= cfg.max_concurrent_positions:
        print("[bot] Already at max concurrent positions. Skipping scan this cycle.")
        return

    scores = _momentum_ranks(client, cfg, daily_cache) if cfg.momentum_filter else {}

    candidates = []
    for symbol in cfg.symbols:
        if symbol in occupied:
            print(f"[bot] {symbol}: already have an open position, skipping.")
            continue
        c = _find_candidate(client, cfg, symbol, df_cache, daily_cache, scores, risk)
        if c:
            candidates.append(c)

    candidates.sort(key=lambda c: c["strength"], reverse=True)
    open_count = len(occupied)
    for c in candidates:
        if open_count >= cfg.max_concurrent_positions:
            print(f"[bot] {c['symbol']}: signal skipped, max concurrent positions reached.")
            continue
        if _try_open_candidate(client, risk, cfg, c, equity):
            open_count += 1


if __name__ == "__main__":
    try:
        run_once()
    except Exception:
        print("[bot] Unhandled exception:", file=sys.stderr)
        traceback.print_exc()
        alert("crash", "Bot cycle crashed: " + traceback.format_exc().strip().splitlines()[-1])
        sys.exit(1)
