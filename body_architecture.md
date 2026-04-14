# ShortSeller Body Architecture

## The Body Loop

```
    BODY (run_agent.py on luke, PID 68002)
    ───────────────────────────────────────
    Python 3.9, running since Thu Apr 10
    Two threads: collect (300s), predict (120s)
    Plus: heartbeat, bus listener
    Node: mini-6, agent: shortseller
    Big PC: 192.168.1.144 (Redis 6379, API 8000)
```

## Startup Sequence

```
┌──────────────────────────────────────────────────────────────────────┐
│                     STARTUP (run_agent.py)                           │
│                                                                      │
│  1. Load node.json                                                   │
│     └── agent: "shortseller", big_pc: 192.168.1.144                 │
│                                                                      │
│  2. Load config.json                                                 │
│     └── agent config, governor limits, data_sources, universe        │
│                                                                      │
│  3. Connect Redis message bus                                        │
│     └── 192.168.1.144:6379 (password: botwatch_redis_secret)        │
│     └── FAIL → sys.exit(1)                                          │
│                                                                      │
│  4. Create GovernorClient(bus, config)                               │
│     └── proxy, talks to Governor on Big PC via Redis pub/sub        │
│     └── max_exposure, max_per_ticker_pct from config                │
│                                                                      │
│  5. Create DataStore(api_url, bus)                                   │
│     └── HTTP to 192.168.1.144:8000 for /latest/{source}            │
│                                                                      │
│  6. Instantiate ShortSellerAgent(governor, store, bus)               │
│     └── AgentBase.__init__: load safety, sizer, config              │
│     └── Universe: [RHI, CNXC, FVRR, MAN, KELYA, TBI, KFRC, NSP]   │
│     └── stop_loss_pct: 2.5%, take_profit_pct: 6%                   │
│                                                                      │
│  7. agent.start()                                                    │
│     ├── Init Redis working memory (AgentMemory)                      │
│     ├── Load model from models/shortseller/model.pkl (if exists)     │
│     ├── Load strategy from models/shortseller/strategy.json          │
│     ├── Load custom features from models/shortseller/features.json   │
│     ├── Load historical training data                                │
│     ├── Start collect_loop thread (daemon)                           │
│     ├── Start predict_loop thread (daemon)                           │
│     ├── Start bus_listener thread (daemon)                           │
│     └── Start heartbeat_loop thread (daemon)                         │
│                                                                      │
│  Currently loaded:                                                   │
│  ├── Working memory: initialized                                     │
│  ├── Strategy: 3 stale strategies (created Mar 14, 67+ hours old)   │
│  ├── Custom features: 4 loaded                                       │
│  ├── TraceLogger: active for RHI                                     │
│  └── Shadow mode: false (LIVE TRADING)                               │
│                                                                      │
└──────────────────────────────────────────────────────────────────────┘
```

## Collect Loop (Thread 1, every 300s)

```
┌──────────────────────────────────────────────────────────────────────┐
│                      COLLECT LOOP                                    │
│                                                                      │
│  For each source in config.data_sources:                             │
│    store.get_latest(source) → HTTP GET /latest/{source}              │
│    └── 5s timeout, circuit breaker (block 300s after 5 failures)    │
│                                                                      │
│  For each ticker in universe + sector_etfs:                          │
│    _get_bars(ticker, "1Day", 252)                                    │
│    ├── Try: Data API /daily_bars/{ticker} (first choice)            │
│    ├── Fallback: Governor.get_bars() → Alpaca bars API              │
│    └── Fallback: yfinance                                            │
│                                                                      │
│  For SPY, IWM (benchmarks):                                         │
│    _get_bars(sym, "1Day", 253)                                       │
│                                                                      │
│  For each equity ticker (microstructure):                            │
│    Governor.get_bars(ticker, "1Min", 390)                            │
│    → compute_live_microstructure(bars_1min)                          │
│    → vwap_deviation, opening_range, volume_skew, intraday_rv        │
│                                                                      │
│  CURRENT STATE:                                                      │
│  ├── 7+ sources at age_s=inf (never received fresh data)            │
│  │   alpaca_market, databento_opra, finnhub_news, cboe_vix,         │
│  │   vix_term_structure, cnn_fear_greed, sec_financials             │
│  ├── Some sources timeout against data API                           │
│  ├── 1-min bars timeout for some tickers                             │
│  └── Daily bars from Alpaca work via Governor fallback               │
│                                                                      │
└──────────────────────────────────────────────────────────────────────┘
```

## Predict Loop (Thread 2, every 120s)

```
┌──────────────────────────────────────────────────────────────────────┐
│                     PREDICT LOOP                                     │
│                                                                      │
│  ┌─── GATE 1: Market Hours ───────────────────────────────────────┐ │
│  │ Skip equity predict outside 9:30-16:00 ET (M-F)                │ │
│  │ Exception: trace-enabled agents bypass for debugging            │ │
│  │ STATUS: WORKS                                                   │ │
│  └─────────────────────────────────────────────────────────────────┘ │
│                 │                                                    │
│                 ▼                                                    │
│  ┌─── Config Override Poll ───────────────────────────────────────┐ │
│  │ Poll Redis for runtime config changes (interval, thresholds)    │ │
│  │ STATUS: WORKS                                                   │ │
│  └─────────────────────────────────────────────────────────────────┘ │
│                 │                                                    │
│                 ▼                                                    │
│  ┌─── Hot Reload ─────────────────────────────────────────────────┐ │
│  │ _load_strategy() — re-read models/{agent}/strategy.json         │ │
│  │ _load_features() — re-read models/{agent}/features.json         │ │
│  │ STATUS: WORKS — but no strategy expiry check                    │ │
│  └─────────────────────────────────────────────────────────────────┘ │
│                 │                                                    │
│                 ▼                                                    │
│  ┌─── Self-Diagnostic ────────────────────────────────────────────┐ │
│  │ _run_self_diagnostic():                                         │ │
│  │   data_freshness — WARN if sources stale                        │ │
│  │   strategy — age in hours, loaded status                        │ │
│  │   signal_quality — avg confidence, sample count                 │ │
│  │   governor — reachable check                                    │ │
│  │   dependencies — degraded deps                                  │ │
│  │ _track_dependencies()                                           │ │
│  │ _detect_degradation()                                           │ │
│  │ STATUS: WORKS but ADVISORY ONLY — does not block trading        │ │
│  │         Traded with status=DEGRADED, 15 stale sources,          │ │
│  │         avg_confidence=0.0, strategy age 67h                    │ │
│  └─────────────────────────────────────────────────────────────────┘ │
│                 │                                                    │
│                 ▼                                                    │
│  ┌─── Working Memory ─────────────────────────────────────────────┐ │
│  │ Read AgentMemory from Redis (observations, context, pending)    │ │
│  │ Consume buffered events                                         │ │
│  │ STATUS: WORKS                                                   │ │
│  └─────────────────────────────────────────────────────────────────┘ │
│                 │                                                    │
│                 ▼                                                    │
│  ┌─── TraceLogger Layer 0: Cycle Timing ──────────────────────────┐ │
│  │ Log cycle start, strategy mtime, reload status                  │ │
│  │ STATUS: WORKS — active for RHI                                  │ │
│  └─────────────────────────────────────────────────────────────────┘ │
│                 │                                                    │
│                 ▼                                                    │
│  ┌─── Use Cached Data ────────────────────────────────────────────┐ │
│  │ Use _last_raw from collect loop (avoid duplicate HTTP calls)    │ │
│  │ Fall back to collect() if cache empty (first cycle)             │ │
│  │ TraceLogger Layer 1: Data fetch logging                         │ │
│  │ STATUS: WORKS                                                   │ │
│  └─────────────────────────────────────────────────────────────────┘ │
│                 │                                                    │
│                 ▼                                                    │
│  ┌─── GATE 2: Freshness ─────────────────────────────────────────┐ │
│  │ _check_freshness():                                             │ │
│  │   Critical sources stale → BLOCK cycle                          │ │
│  │   Supplementary sources stale → WARN, continue trading          │ │
│  │ STATUS: PARTIAL — warns but still trades with bad data          │ │
│  └─────────────────────────────────────────────────────────────────┘ │
│                 │                                                    │
│                 ▼                                                    │
│  ┌─── Build Features ─────────────────────────────────────────────┐ │
│  │ ShortSellerAgent.build_features(raw_data):                      │ │
│  │   extract_global_alt_features() — VIX, F&G, AAII, FRED, etc    │ │
│  │   Per-ticker: price, returns, zscore, vol, vol_ratio,           │ │
│  │     squeeze_prob, disruption_score, sector_relative,            │ │
│  │     relative_weakness, hedge_ratio, mgmt_response,              │ │
│  │     RSI, consecutive_up, close_location, overnight_gap,         │ │
│  │     range_pct, microstructure (vwap_dev, opening_range),        │ │
│  │     FINRA short volume, options data                            │ │
│  │   _compute_custom_features() — from features.json (4 custom)   │ │
│  │   _inject_narrative_sentiment() — from Narrative agent via Redis│ │
│  │   _read_feature_whiteboard() — sub-agent features from Redis   │ │
│  │   TraceLogger Layer 2: Feature count + key values               │ │
│  │   Strip None/NaN values                                         │ │
│  │ STATUS: WORKS — ~244 features per ticker                        │ │
│  └─────────────────────────────────────────────────────────────────┘ │
│                 │                                                    │
│                 ▼                                                    │
│  ┌─── GATE 3: Safety ─────────────────────────────────────────────┐ │
│  │ self.safety.check(features)                                     │ │
│  │ STATUS: WORKS — no blocks seen in recent logs                   │ │
│  └─────────────────────────────────────────────────────────────────┘ │
│                 │                                                    │
│                 ▼                                                    │
│  ┌─── Position Management ────────────────────────────────────────┐ │
│  │ _manage_positions():                                            │ │
│  │   _manage_option_positions() — expiration tracking              │ │
│  │   governor.get_positions() via Redis                            │ │
│  │   _reconcile_external_liquidations() — detect manual closes     │ │
│  │   _sync_position_states() — update local state machine          │ │
│  │   For each position in universe:                                │ │
│  │     Check stop-loss (2.5%) → close                              │ │
│  │     Check take-profit (6%) → close                              │ │
│  │   Uses position_effect="close" for exit orders                  │ │
│  │ STATUS: WORKS — TBI take-profit fired (6.3%)                    │ │
│  │         BUT: exit retry spams when 403 Forbidden                │ │
│  │         External liquidation reconciliation WORKS (Apr 9 logs)  │ │
│  └─────────────────────────────────────────────────────────────────┘ │
│                 │                                                    │
│                 ▼                                                    │
│  ┌─── Signal Generation ──────────────────────────────────────────┐ │
│  │                                                                 │ │
│  │  IF strategy loaded (strategy.json has strategies):             │ │
│  │    strategy.to_signals_per_strategy(features, universe)         │ │
│  │    ├── For each strategy (3 currently):                         │ │
│  │    │   For each primitive: score(features) → [-1, +1]           │ │
│  │    │   Blend scores using weights → composite_score             │ │
│  │    │   If |composite| > threshold (0.15):                       │ │
│  │    │     composite > 0 → BUY signal                             │ │
│  │    │     composite < 0 → SELL signal                            │ │
│  │    │   Else → HOLD                                              │ │
│  │    └── TraceLogger Layer 3: per-primitive scores                │ │
│  │                                                                 │ │
│  │  IF no strategy:                                                │ │
│  │    ShortSellerAgent.predict(features) — hardcoded fallback      │ │
│  │    ├── disruption > 0.3 AND squeeze < 0.35 → SELL              │ │
│  │    ├── squeeze > 0.5 → BUY (cover)                             │ │
│  │    └── else → HOLD                                              │ │
│  │                                                                 │ │
│  │  CURRENT: 3 strategies, 10-12 actionable signals per cycle     │ │
│  │  *** Momentum primitives score positive → BUY signals ***      │ │
│  │  *** No direction mandate check ***                             │ │
│  │                                                                 │ │
│  │  STATUS: BROKEN BY DESIGN — generates BUY for short-only agent │ │
│  └─────────────────────────────────────────────────────────────────┘ │
│                 │                                                    │
│                 ▼                                                    │
│  ┌─── CLOSE PASS (exit positions where strategy REVERSED) ────────┐ │
│  │ For each open position:                                         │ │
│  │   Check composite_score vs exit_threshold (0.10)                │ │
│  │   Long: close if composite < exit_threshold                     │ │
│  │   Short: close if composite > -exit_threshold                   │ │
│  │   Hysteresis: HOLD does NOT trigger exit                        │ │
│  │   Exit confirmation: N cycles must confirm before close         │ │
│  │   Minimum hold time enforced                                    │ │
│  │   derive_intent(close_side, "close", "equity")                  │ │
│  │ STATUS: WORKS                                                   │ │
│  └─────────────────────────────────────────────────────────────────┘ │
│                 │                                                    │
│                 ▼                                                    │
│  ┌─── ENTRY PASS (open new positions) ────────────────────────────┐ │
│  │ For each actionable signal (not HOLD, not just-closed):         │ │
│  │                                                                 │ │
│  │  1. Entry confirmation (hysteresis)                             │ │
│  │     └── N consecutive cycles must agree before entry            │ │
│  │                                                                 │ │
│  │  2. Derive intent                                               │ │
│  │     entry_side = "buy" if BUY else "sell"                       │ │
│  │     derive_intent(entry_side, "open", "equity")                 │ │
│  │     → position_direction: "long/open" or "short/open"           │ │
│  │     → meta: side, position_effect, asset_class, schema_version  │ │
│  │                                                                 │ │
│  │  3. Agent-side pile-on filter                                   │ │
│  │     Already long? → skip BUY                                    │ │
│  │     Already short? → skip SELL                                  │ │
│  │     STATUS: WORKS                                               │ │
│  │                                                                 │ │
│  │  4. Options routing                                             │ │
│  │     If signal.asset_class == "option" → _execute_option_signal  │ │
│  │     STATUS: EXISTS but no options signals generated currently   │ │
│  │                                                                 │ │
│  │  5. Kelly Sizing                                                │ │
│  │     SizingContext(equity, price, confidence, volatility,        │ │
│  │                   current_exposure, max_exposure, etc.)         │ │
│  │     qty = sizer.calculate(ctx)                                  │ │
│  │     STATUS: WORKS                                               │ │
│  │                                                                 │ │
│  │  6. Conviction Tier Sizing                                      │ │
│  │     Read models/{agent}/conviction.json                         │ │
│  │     SKIP → qty = 0 (no trade)                                   │ │
│  │     PROBE → qty × 0.25                                          │ │
│  │     NORMAL → qty × 1.0                                          │ │
│  │     HIGH_CONVICTION → qty × 2.0                                 │ │
│  │     *** Tickers NOT in conviction.json default to NORMAL ***    │ │
│  │     STATUS: PARTIAL — SKIP works for TBI/NSP, but MAN/KELYA/   │ │
│  │             KFRC have no entry → default NORMAL → trades go     │ │
│  │                                                                 │ │
│  │  7. Duplicate order cooldown                                    │ │
│  │     Skip if order submitted for this ticker within cooldown_s   │ │
│  │     STATUS: WORKS                                               │ │
│  │                                                                 │ │
│  │  8. Risk halt check                                             │ │
│  │     If Sentinel flagged via bus → block all entries              │ │
│  │     STATUS: WORKS (no halts active currently)                   │ │
│  │                                                                 │ │
│  │  9. Shadow mode check                                           │ │
│  │     Shadow → log only, no real order                            │ │
│  │     STATUS: OFF — live trading                                  │ │
│  │                                                                 │ │
│  └─────────────────────────────────────────────────────────────────┘ │
│                 │                                                    │
│                 ▼                                                    │
│  ┌─── Expression Lab Logging ─────────────────────────────────────┐ │
│  │ For each signal: log expression type + conviction + outcome     │ │
│  │ Join with brain decision_id from conviction.json                │ │
│  │ EQUITY_LONG on MAN — logged every cycle (audit trail)           │ │
│  │ NO_TRADE on TBI — logged every cycle                            │ │
│  │ STATUS: WORKS — audit only, does NOT gate execution             │ │
│  └─────────────────────────────────────────────────────────────────┘ │
│                 │                                                    │
│                 ▼                                                    │
│  ┌─── Working Memory Write ───────────────────────────────────────┐ │
│  │ Write cycle observations, signal summary, degradation score     │ │
│  │ STATUS: WORKS                                                   │ │
│  └─────────────────────────────────────────────────────────────────┘ │
│                 │                                                    │
│                 ▼                                                    │
│  ┌─── Position File Write ────────────────────────────────────────┐ │
│  │ _write_open_positions_file()                                    │ │
│  │ → /tmp/shortseller_open_positions.json                          │ │
│  │ Brain reads this to know what body is holding                   │ │
│  │ STATUS: WORKS                                                   │ │
│  └─────────────────────────────────────────────────────────────────┘ │
│                                                                      │
│  sleep(predict_interval_s=120) → next cycle                         │
│                                                                      │
└──────────────────────────────────────────────────────────────────────┘
```

## Order Path: luke → Big PC → Alpaca

```
┌──────────────────────────────────────────────────────────────────────┐
│                                                                      │
│   LUKE (Mac Mini .215)                  BIG PC (.144)               │
│                                                                      │
│   AgentBase._execute_signals()                                       │
│       │                                                              │
│       │ Build meta:                                                  │
│       │   side = "buy"                                               │
│       │   position_effect = "open"                                   │
│       │   asset_class = "equity"                                     │
│       │   schema_version = 1                                         │
│       │   intent_id = "bw-shortseller-MAN-buy-open-..."             │
│       │   position_direction = "long/open"                           │
│       │   intent = "buy_to_open"                                     │
│       │                                                              │
│       ▼                                                              │
│   GovernorClient.submit_order(                                       │
│       agent="shortseller",                                           │
│       ticker="MAN",                                                  │
│       action="BUY",                                                  │
│       qty=104,                                                       │
│       meta={...}                                                     │
│   )                                                                  │
│       │                                                              │
│       │ Redis pub/sub                                                │
│       │ channel: bw:governor                                         │
│       │ TTL: 10s (fail-closed on timeout)                            │
│       │                                                              │
│       ▼                                                              │
│   ─── network ──────────────────────▶  Governor Service              │
│                                        (governor_service.py)         │
│                                            │                         │
│                                            ▼                         │
│                                        Governor.submit_order()       │
│                                        ┌───────────────────────┐    │
│                                        │ VALIDATION CHECKS:    │    │
│                                        │                       │    │
│                                        │ 1. position_effect    │    │
│                                        │    present? (required) │    │
│                                        │                       │    │
│                                        │ 2. derive_intent()    │    │
│                                        │    → position_direction│    │
│                                        │                       │    │
│                                        │ 3. validate_intent()  │    │
│                                        │    schema, side, qty   │    │
│                                        │                       │    │
│                                        │ 4. Closes-only halt?  │    │
│                                        │    If halted, only     │    │
│                                        │    close orders pass   │    │
│                                        │                       │    │
│                                        │ 5. Throttle check     │    │
│                                        │    cooldown per combo  │    │
│                                        │                       │    │
│                                        │ 6. Direction checks:  │    │
│                                        │  long/open:           │    │
│                                        │    pile-on → block    │    │
│                                        │  short/open:          │    │
│                                        │    pile-on → block    │    │
│                                        │    short_enabled_agents│    │
│                                        │    check → block if   │    │
│                                        │    agent not allowed   │    │
│                                        │  *** NO CHECK FOR:    │    │
│                                        │  "should this agent   │    │
│                                        │   be going long at    │    │
│                                        │   all?" ***           │    │
│                                        │                       │    │
│                                        │ 7. Max positions (30) │    │
│                                        │                       │    │
│                                        │ 8. Duplicate order    │    │
│                                        │    (open orders check) │    │
│                                        │                       │    │
│                                        │ 9. Time-based dedup   │    │
│                                        │                       │    │
│                                        │ 10. Daily loss limit  │    │
│                                        │     ($2000)           │    │
│                                        │                       │    │
│                                        │ 11. Exposure limit    │    │
│                                        │     ($80K gross)      │    │
│                                        │                       │    │
│                                        │ 12. Per-ticker limit  │    │
│                                        │     (25% of equity)   │    │
│                                        │                       │    │
│                                        └───────────┬───────────┘    │
│                                                    │ ALL PASS       │
│                                                    ▼                │
│                                        Executor.execute_order()     │
│                                        ┌───────────────────────┐    │
│                                        │ 1. Submit IOC limit   │    │
│                                        │    (price + 10bps)    │    │
│                                        │                       │    │
│                                        │ 2. Poll 3x700ms for  │    │
│                                        │    fill status        │    │
│                                        │                       │    │
│                                        │ 3. If IOC canceled    │    │
│                                        │    with 0 fills:      │    │
│                                        │    retry as market    │    │
│                                        │                       │    │
│                                        │ 4. Return order dict  │    │
│                                        └───────────┬───────────┘    │
│                                                    │                │
│                                                    ▼                │
│                                        Alpaca Paper API             │
│                                        paper-api.alpaca.markets     │
│                                        ├── /v2/orders (submit)      │
│                                        ├── /v2/positions (check)    │
│                                        ├── /v2/account (equity)     │
│                                        └── /v2/orders/{id} (poll)   │
│                                                    │                │
│                                                    ▼                │
│                                        Fill confirmed               │
│                                        ├── Trade logged             │
│                                        ├── Expression Lab updated   │
│                                        └── SQLite state updated     │
│                                                                      │
│   ◀────────── Redis response ──────────────────────┘                │
│   │                                                                  │
│   ▼                                                                  │
│   Log: "EXECUTED: BUY 104 MAN order_id=..."                        │
│   _mark_position_open("MAN", "long")                                │
│   _log_trade_with_fill(...)                                          │
│                                                                      │
└──────────────────────────────────────────────────────────────────────┘
```

## Governor Service State (Big PC)

```
┌──────────────────────────────────────────────────────────────────────┐
│                    GOVERNOR SERVICE                                   │
│            governor_service.py on Big PC (.144)                      │
│                                                                      │
│  Process: running (confirmed executing orders today)                 │
│  Log: 153K lines (14.9K pumpfun noise, 4.8K unicode errors)        │
│                                                                      │
│  SQLite State (governor_state.db):                                   │
│  ├── recent_submissions: 0 rows (cleared)                            │
│  ├── halt_state: 0 rows (no halts active)                            │
│  ├── inflight_exposure: 0 rows                                       │
│  ├── agent_pnl: 7 rows (P&L tracking per agent)                    │
│  ├── trade_map: 7 rows (FIFO lot matching)                          │
│  └── WAL file: 4MB (⚠ may need checkpoint)                          │
│                                                                      │
│  Executor:                                                           │
│  ├── Alpaca paper API keys from env vars                             │
│  ├── 2s TTL cache for positions/account reads                        │
│  ├── IOC + market fallback order flow                                │
│  └── Alpaca data API: DEGRADED — timeouts for PLTR, MSTR, SPY bars │
│                                                                      │
│  Alpaca connection issues:                                           │
│  ├── 403 Forbidden on some tickers (NSP, TBI, KELYA short exits)    │
│  ├── data.alpaca.markets timeouts for bar fetches                    │
│  └── Repeated exit attempts retry every cycle                        │
│                                                                      │
└──────────────────────────────────────────────────────────────────────┘
```

## Bus & Heartbeat Layer

```
┌──────────────────────────────────────────────────────────────────────┐
│                   REDIS MESSAGE BUS                                  │
│                                                                      │
│  Redis at 192.168.1.144:6379                                        │
│  Connected: True from luke                                           │
│                                                                      │
│  Channels:                                                           │
│  ├── bw:governor     — order submission (request/response)           │
│  ├── bw:risk         — risk alerts (Sentinel → all agents)          │
│  ├── bw:cmd:{agent}  — per-agent command channel                    │
│  └── bw:feature:{key}— feature whiteboard (sub-agents → agents)    │
│                                                                      │
│  CURRENT STATE:                                                      │
│  ├── bw:cmd:shortseller NOT in active channels list                 │
│  ├── heartbeat:shortseller = None (no heartbeat registered)          │
│  ├── Order submission via bw:governor: WORKS                         │
│  └── Risk channel: no active alerts                                  │
│                                                                      │
│  ⚠ ShortSeller body is trading but NOT registered on the bus        │
│    for commands or heartbeat. It can SEND orders but cannot          │
│    RECEIVE commands (halt, config override, etc.)                    │
│                                                                      │
└──────────────────────────────────────────────────────────────────────┘
```

## Options Execution Path

```
┌──────────────────────────────────────────────────────────────────────┐
│                   OPTIONS PATH                                       │
│                                                                      │
│  Brain wants: LONG_PUT on RHI                                        │
│                                                                      │
│  Path exists in code:                                                │
│  ├── _execute_option_signal() in agent_base.py (line 1784)          │
│  ├── OptionSizingContext + sizer.calculate_options()                 │
│  ├── derive_intent(side, "open", "option")                           │
│  ├── Governor validates asset_class="option"                         │
│  ├── validate_intent checks contract_symbol present                  │
│  └── Executor submits to Alpaca options endpoint                     │
│                                                                      │
│  BUT: strategy.json primitives don't produce options signals         │
│       The signal.asset_class is always "equity"                      │
│       So _execute_option_signal() is never reached                   │
│                                                                      │
│  STATUS: CODE EXISTS, NEVER FIRES                                    │
│  GAP: No primitive produces options signals. Brain says LONG_PUT     │
│       but the body has no mechanism to act on that expression.       │
│                                                                      │
└──────────────────────────────────────────────────────────────────────┘
```

## Complete Broken Pipes Summary

```
  BODY LAYER                              STATUS
  ─────────────────────────────────────── ────────────────────────
  Process alive                           WORKS (since Apr 10)
  Node identity                           WORKS
  Redis message bus connection            WORKS (send), BROKEN (receive)
  GovernorClient via Redis                WORKS
  DataStore via HTTP                      DEGRADED (7+ sources inf age)
  Working memory                          WORKS
  Custom features                         WORKS (4 loaded)
  TraceLogger                             WORKS (active for RHI)

  COLLECT
  ─────────────────────────────────────── ────────────────────────
  /latest/{source} fetching               DEGRADED — timeouts, circuit breaker
  Daily bars (Data API → Alpaca fallback) WORKS
  1-min microstructure bars               PARTIAL — some tickers timeout
  Benchmark bars (SPY, IWM)               WORKS

  PREDICT
  ─────────────────────────────────────── ────────────────────────
  Market hours gate                       WORKS
  Strategy hot-reload                     WORKS (no expiry check)
  Self-diagnostic                         WORKS but ADVISORY ONLY
  Freshness gate                          PARTIAL — warns, doesn't block
  Safety gate                             WORKS
  build_features()                        WORKS (244 features)
  Narrative sentiment injection           WORKS
  Feature whiteboard                      WORKS
  to_signals_per_strategy()               WORKS mechanically, WRONG outputs
  Entry hysteresis confirmation           WORKS
  Exit hysteresis confirmation            WORKS
  Minimum hold time                       EXISTS in code

  DIRECTION & CONVICTION
  ─────────────────────────────────────── ────────────────────────
  Agent direction mandate                 MISSING — no short-only enforcement
  Strategy expiry                         MISSING — 67h strategy accepted
  Conviction tier sizing                  PARTIAL — works for listed tickers,
                                          unlisted default to NORMAL
  Expression→signal translation           MISSING — brain says LONG_PUT,
                                          body has no options primitive path
  Strategy clear command                  MISSING — brain can't empty strategy

  SEMANTICS & EXECUTION
  ─────────────────────────────────────── ────────────────────────
  order_intent.py derive/validate         WORKS — correct form enforcement
  Agent pile-on filter                    WORKS
  Governor pile-on check                  WORKS
  Governor short gating                   WORKS (only blocks short/open)
  Governor long gating for short agents   MISSING — long/open passes for all
  IOC order flow                          WORKS
  IOC → market fallback                   WORKS
  Fill tracking                           WORKS
  Duplicate order prevention              WORKS (agent + governor level)
  Daily loss limit                        WORKS
  Exposure limit                          WORKS
  Position management (SL/TP)             WORKS (exit retry spam on 403)

  LOGGING & FEEDBACK
  ─────────────────────────────────────── ────────────────────────
  Expression Lab                          WORKS — audit only, no gating
  Position file (/tmp)                    WORKS — brain reads it
  Trade log                               WORKS
  External liquidation reconciliation     WORKS (detected Apr 9 closes)
  Log deduplication                        BROKEN — every line logged twice
  Heartbeat to Redis                      BROKEN — null
  Bus command channel                     BROKEN — not subscribed

  GOVERNOR SERVICE
  ─────────────────────────────────────── ────────────────────────
  Process                                 WORKS
  SQLite state                            WORKS (WAL 4MB — needs checkpoint)
  Alpaca API connection                   DEGRADED — 403s, bar timeouts
  Governor log                            NOISY — 153K lines, pumpfun spam
```
