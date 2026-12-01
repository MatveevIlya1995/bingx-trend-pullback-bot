"""
Configuration for the BingX trend-pullback futures bot.

All values are read from environment variables so no secrets ever live in
the code itself. Copy .env.example to .env, fill it in, and make sure your
run environment loads it (the included run.sh does this, or you can
`export $(cat .env | xargs)` before running).
"""
import os
from dataclasses import dataclass, field


def _env(env_key: str, default: str) -> str:
    """Like os.getenv, but also falls back to `default` when the variable
    is set to an empty string. GitHub Actions' `${{ vars.X }}` syntax
    always defines the env var, substituting "" when the repo Variable
    was never created -- plain os.getenv(key, default) would miss that
    and pass an empty string straight through to int()/float()."""
    val = os.getenv(env_key)
    if val is None or val.strip() == "":
        return default
    return val


def _bool(env_key: str, default: bool) -> bool:
    val = os.getenv(env_key)
    if val is None or val.strip() == "":
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")


def _env_list(env_key: str, default_csv: str) -> list[str]:
    """Comma-separated list env var -> list of stripped strings."""
    val = _env(env_key, default_csv)
    return [s.strip() for s in val.split(",") if s.strip()]


# Same curated ~15-symbol basket of liquid BingX USDT-M perpetuals used by
# the order-block bot -- not "every symbol BingX lists" on purpose, since
# thin/illiquid pairs carry much higher slippage and manipulation risk.
# Override with the SYMBOLS repo variable (comma-separated).
DEFAULT_SYMBOLS = (
    "BTC/USDT:USDT,ETH/USDT:USDT,SOL/USDT:USDT,BNB/USDT:USDT,XRP/USDT:USDT,"
    "DOGE/USDT:USDT,ADA/USDT:USDT,AVAX/USDT:USDT,LINK/USDT:USDT,LTC/USDT:USDT,"
    "DOT/USDT:USDT,TRX/USDT:USDT,NEAR/USDT:USDT,ATOM/USDT:USDT,APT/USDT:USDT"
)


@dataclass
class Config:
    # --- credentials ---
    api_key: str = field(default_factory=lambda: _env("BINGX_API_KEY", ""))
    api_secret: str = field(default_factory=lambda: _env("BINGX_API_SECRET", ""))

    # --- market ---
    symbols: list = field(default_factory=lambda: _env_list("SYMBOLS", DEFAULT_SYMBOLS))

    # --- timeframes: daily trend filter (optional) and the entry/stop timeframe ---
    daily_timeframe: str = field(default_factory=lambda: _env("DAILY_TIMEFRAME", "1d"))
    entry_timeframe: str = field(default_factory=lambda: _env("ENTRY_TIMEFRAME", "1d"))
    daily_candle_limit: int = field(default_factory=lambda: int(_env("DAILY_CANDLE_LIMIT", "200")))
    entry_candle_limit: int = field(default_factory=lambda: int(_env("ENTRY_CANDLE_LIMIT", "300")))

    # --- optional daily trend filter (strategy.detect_trend) ---
    # When on: longs only when the daily close is above a rising EMA of
    # this period, shorts only below a falling one; neutral = no trade.
    # Off by default: the tested rule has no trend filter.
    trend_filter: bool = field(default_factory=lambda: _bool("TREND_FILTER", False))
    trend_ema_period: int = field(default_factory=lambda: int(_env("TREND_EMA_PERIOD", "50")))

    # --- breakout entry (strategy.donchian_breakout) ---
    # A close beyond the highest high / lowest low of this many previous
    # entry-timeframe candles (55 daily candles by default).
    breakout_lookback: int = field(default_factory=lambda: int(_env("BREAKOUT_LOOKBACK", "55")))
    # true = only the first close outside the channel; false (tested) =
    # a flat symbol still beyond the channel is entered again.
    breakout_edge_only: bool = field(default_factory=lambda: _bool("BREAKOUT_EDGE_ONLY", False))
    # Trailing exit channel: lowest low (long) / highest high (short) of
    # this many candles. 0 = old chandelier trail only.
    exit_lookback: int = field(default_factory=lambda: int(_env("EXIT_LOOKBACK", "20")))

    # --- exit plan ---
    # "structure" (plan B, chosen 2026-11-10, see RESEARCH_NOTES.md section 4):
    #   TP1 at TP1_R x risk closes TP1_FRACTION, TP2 at TP2_R closes TP2_FRACTION,
    #   stop to entry at the first 1h BOS, then to the last swing at every BOS,
    #   runner until the 1h CHoCH (strategy.structure_step).
    # "channel" (plan A, the old exit): whole position, 20-day channel /
    #   close - 2 ATR trail after each daily close, no take-profit.
    # Only NEW trades use this; open trades keep the exit they were opened with.
    exit_plan: str = field(default_factory=lambda: _env("EXIT_PLAN", "structure").strip().lower())
    structure_timeframe: str = field(default_factory=lambda: _env("STRUCTURE_TIMEFRAME", "1h"))
    structure_candle_limit: int = field(default_factory=lambda: int(_env("STRUCTURE_CANDLE_LIMIT", "500")))
    fractal_n: int = field(default_factory=lambda: int(_env("FRACTAL_N", "2")))
    tp1_r: float = field(default_factory=lambda: float(_env("TP1_R", "3")))
    tp2_r: float = field(default_factory=lambda: float(_env("TP2_R", "5")))
    tp1_fraction: float = field(default_factory=lambda: float(_env("TP1_FRACTION", str(1 / 3))))
    tp2_fraction: float = field(default_factory=lambda: float(_env("TP2_FRACTION", str(1 / 3))))
    # Guard: no take-profit further than this % from the entry (a wide ATR
    # stop would otherwise put 5R at a zero / negative price for a short).
    tp_max_move_pct: float = field(default_factory=lambda: float(_env("TP_MAX_MOVE_PCT", "50")))

    # --- kill switch (guards.py, LIVE only) ---
    # No new entries once equity is this % below its peak; open trades are
    # still managed. Set KILL_SWITCH_RESET to a new value to clear a halt.
    max_drawdown_pct: float = field(default_factory=lambda: float(_env("MAX_DRAWDOWN_PCT", "35")))
    kill_switch_reset: str = field(default_factory=lambda: _env("KILL_SWITCH_RESET", ""))

    # --- ATR stops (strategy.build_trend_entry) ---
    atr_period: int = field(default_factory=lambda: int(_env("ATR_PERIOD", "20")))
    # Initial stop distance from entry, in ATRs of the entry timeframe.
    stop_atr_mult: float = field(default_factory=lambda: float(_env("STOP_ATR_MULT", "2")))
    # Trailing stop: the latest close minus this many (current) ATRs, or
    # the exit channel, whichever is tighter. No take-profit.
    trail_atr_mult: float = field(default_factory=lambda: float(_env("TRAIL_ATR_MULT", "2")))

    # --- optional cross-sectional momentum filter (bot.py) ---
    # When on, longs are only taken in the top MOMENTUM_TOP_FRACTION of
    # watched symbols by MOMENTUM_LOOKBACK_DAYS return, shorts only in the
    # bottom fraction.
    momentum_filter: bool = field(default_factory=lambda: _bool("MOMENTUM_FILTER", False))
    momentum_lookback_days: int = field(default_factory=lambda: int(_env("MOMENTUM_LOOKBACK_DAYS", "30")))
    momentum_top_fraction: float = field(
        default_factory=lambda: float(_env("MOMENTUM_TOP_FRACTION", "0.5"))
    )

    # --- risk management: fixed margin per trade, leverage flexes to cap risk ---
    # Target risk, as % of equity, that position_size() solves each
    # trade's leverage for. Defaults to the hard cap itself (3%) -- i.e.
    # every trade targets the maximum allowed risk given its own
    # stop-loss distance. Lower this if you want trades to risk less
    # than the 3% ceiling.
    risk_pct_per_trade: float = field(
        default_factory=lambda: float(_env("RISK_PCT_PER_TRADE", "3")) / 100
    )
    max_risk_pct_per_trade_hard_cap: float = 0.03
    margin_per_trade_usdt: float = field(
        default_factory=lambda: float(_env("MARGIN_PER_TRADE_USDT", "50"))
    )
    max_leverage_hard_cap: int = 10
    # All open positions together never exceed this many times equity in
    # notional (3x as tested).
    max_total_notional_x: float = field(
        default_factory=lambda: float(_env("MAX_TOTAL_NOTIONAL_X", "3"))
    )
    max_margin_utilization_pct: float = field(
        default_factory=lambda: float(_env("MAX_MARGIN_UTILIZATION_PCT", "50")) / 100
    )
    max_daily_loss_pct: float = field(
        default_factory=lambda: float(_env("MAX_DAILY_LOSS_PCT", "3")) / 100
    )
    max_concurrent_positions: int = field(
        default_factory=lambda: int(_env("MAX_CONCURRENT_POSITIONS", "1"))
    )
    min_notional_usdt: float = field(
        default_factory=lambda: float(_env("MIN_NOTIONAL_USDT", "10"))
    )

    # --- cost modeling ---
    dry_run_fee_pct_per_side: float = field(
        default_factory=lambda: float(_env("DRY_RUN_FEE_PCT_PER_SIDE", "0.05")) / 100
    )

    # --- safety ---
    # Defaults to True on purpose. You must consciously set DRY_RUN=false
    # to let the bot place real orders.
    dry_run: bool = field(default_factory=lambda: _bool("DRY_RUN", True))

    # --- paths ---
    state_path: str = field(default_factory=lambda: _env("STATE_PATH", "data/state.json"))
    log_path: str = field(default_factory=lambda: _env("LOG_PATH", "data/trades.log"))
    trades_csv_path: str = field(default_factory=lambda: _env("TRADES_CSV_PATH", "data/trades.csv"))


def load_config() -> Config:
    cfg = Config()
    if cfg.margin_per_trade_usdt <= 0:
        print(
            f"[config] MARGIN_PER_TRADE_USDT={cfg.margin_per_trade_usdt} is not positive; "
            f"clamping to 50."
        )
        cfg.margin_per_trade_usdt = 50.0
    if cfg.risk_pct_per_trade > cfg.max_risk_pct_per_trade_hard_cap:
        print(
            f"[config] RISK_PCT_PER_TRADE={cfg.risk_pct_per_trade * 100:.2f}% exceeds hard cap "
            f"({cfg.max_risk_pct_per_trade_hard_cap * 100:.0f}%); clamping."
        )
        cfg.risk_pct_per_trade = cfg.max_risk_pct_per_trade_hard_cap
    if not (0.0 < cfg.max_margin_utilization_pct <= 1.0):
        print(
            f"[config] MAX_MARGIN_UTILIZATION_PCT={cfg.max_margin_utilization_pct * 100:.0f}% "
            f"is out of range (0-100]; clamping to 50%."
        )
        cfg.max_margin_utilization_pct = 0.5
    if cfg.min_notional_usdt < 0:
        print(f"[config] MIN_NOTIONAL_USDT={cfg.min_notional_usdt} is negative; clamping to 0.")
        cfg.min_notional_usdt = 0.0
    for name in ("stop_atr_mult", "trail_atr_mult"):
        if getattr(cfg, name) <= 0:
            print(f"[config] {name.upper()}={getattr(cfg, name)} must be positive; using 3.")
            setattr(cfg, name, 3.0)
    if cfg.exit_plan not in ("structure", "channel"):
        print(f"[config] EXIT_PLAN={cfg.exit_plan!r} unknown; using 'structure'.")
        cfg.exit_plan = "structure"
    if cfg.tp1_fraction < 0 or cfg.tp2_fraction < 0 or cfg.tp1_fraction + cfg.tp2_fraction >= 1:
        print("[config] TP1_FRACTION + TP2_FRACTION must leave a runner; using 1/3 + 1/3.")
        cfg.tp1_fraction = cfg.tp2_fraction = 1 / 3
    if cfg.breakout_lookback < 2:
        print(f"[config] BREAKOUT_LOOKBACK={cfg.breakout_lookback} too small; using 20.")
        cfg.breakout_lookback = 20
    if not (0.0 < cfg.momentum_top_fraction <= 1.0):
        print(f"[config] MOMENTUM_TOP_FRACTION={cfg.momentum_top_fraction} out of (0, 1]; using 0.5.")
        cfg.momentum_top_fraction = 0.5
    return cfg
