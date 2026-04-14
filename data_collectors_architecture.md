# Data Collectors System Architecture

## The Data Plane

```
    SOURCES (internet)                   DATA PLANE (Big PC 192.168.1.144)         CONSUMERS (Mac Minis)
    ──────────────────                   ─────────────────────────────────          ─────────────────────
    Alpaca Markets API                   94 enabled collectors (of 202)             10 BotWatch agents
    FRED / Treasury / BLS                APScheduler (25-thread pool)               fetch via HTTP :8000
    CBOE / Finnhub / SEC                 TimescaleDB (time_series, events,          every collect cycle
    CoinGecko / Binance / Etherscan        snapshots, collector_runs)
    Reddit / StockTwits / AAII           Redis (latest values, 24h TTL)             Research snapshot
    Options chains / Earnings            FastAPI :8000 (context, pulse)             generators (launchd)
    World Bank / IMF / BIS / OECD        Health watchdog (60s freshness)            on each Mac Mini
    60+ more APIs
```

## Collection Architecture

```
┌──────────────────────────────────────────────────────────────────────┐
│                        ORCHESTRATOR                                  │
│                  infrastructure/orchestrator.py                       │
│                                                                      │
│  Singleton Lock (.orchestrator.lock)                                 │
│  ├── msvcrt on Windows, fcntl on Linux                               │
│  ├── Writes PID, atexit cleanup                                      │
│  └── Second instance → FATAL exit                                    │
│                                                                      │
│  APScheduler (BackgroundScheduler)                                   │
│  ├── ThreadPoolExecutor: 25 workers                                  │
│  ├── Per-thread DB connections (threading.local)                     │
│  ├── Coalesce: true, max_instances: 1 per collector                  │
│  └── Staggered startup: REALTIME immediate, others spread over 2min  │
│                                                                      │
│  For each enabled collector:                                         │
│  ┌──────────────────────────────────────────────────────────┐       │
│  │ _run_collector(name)                                      │       │
│  │   1. Load module (cached)                                 │       │
│  │   2. Call collect() → list[dict]                          │       │
│  │   3. INSERT records → TimescaleDB (UPSERT, thread-local)  │       │
│  │   4. Update Redis cache (_update_cache)                   │       │
│  │   5. Update freshness (freshness:{source})                │       │
│  │   6. Track run (collector_runs table)                     │       │
│  └──────────────────────────────────────────────────────────┘       │
│                                                                      │
│  Health Watchdog (daemon thread, every 60s)                          │
│  ├── Checks freshness for each source vs 3× interval                 │
│  ├── Stale → remove + re-add APScheduler job                         │
│  └── Prevents silent deadlock that plagued early versions             │
│                                                                      │
│  Cache Backfill (on startup)                                         │
│  ├── For each enabled source with stale/missing Redis data           │
│  ├── Query latest 100 records from TimescaleDB                       │
│  └── Write to Redis so agents get data before first collect          │
│                                                                      │
└──────────────────────────────────────────────────────────────────────┘
```

## Collector Pattern

```
┌──────────────────────────────────────────────────────────────────────┐
│                     COLLECTOR MODULE                                  │
│              e.g. 59_alpaca_market.py                                 │
│                                                                      │
│  def collect() → list[dict]:                                         │
│      # Fetch from external API                                       │
│      # Return normalized records via helpers:                        │
│                                                                      │
│  Three output types:                                                 │
│  ┌────────────────────────────────────────────────────────────┐     │
│  │ make_time_series(source, series_id, timestamp, value, meta) │     │
│  │   → periodic numeric data (prices, rates, indicators)       │     │
│  │   → UPSERT on (source, series_id, timestamp)               │     │
│  │   → Redis: latest:{source}:{series_id} = value             │     │
│  ├────────────────────────────────────────────────────────────┤     │
│  │ make_event(source, event_type, timestamp, payload)          │     │
│  │   → discrete occurrences (earnings, filings, news)          │     │
│  │   → Redis: latest:{source}:event_count                      │     │
│  │   →        latest:{source}:latest_event = payload           │     │
│  │   →        latest:{source}:latest_event_{SYMBOL} (per-sym)  │     │
│  ├────────────────────────────────────────────────────────────┤     │
│  │ make_snapshot(source, snapshot_type, data)                   │     │
│  │   → point-in-time state dumps (quotes, positions)           │     │
│  │   → Redis: latest:{source}:{SYMBOL} = {full dict}          │     │
│  └────────────────────────────────────────────────────────────┘     │
│                                                                      │
│  Registration (collector_registry.py):                               │
│  CollectorConfig(                                                    │
│    name, module, source_id,                                          │
│    schedule_tier=ScheduleTier.NEAR_REALTIME,                         │
│    output_type=OutputType.SNAPSHOTS,                                 │
│    enabled=True,                                                     │
│    requires_api_key=True, api_key_env="..."                          │
│  )                                                                   │
│                                                                      │
└──────────────────────────────────────────────────────────────────────┘
```

## Schedule Tiers

```
  TIER              INTERVAL    COUNT   EXAMPLES
  ───────────────── ────────── ─────── ─────────────────────────────────────
  REALTIME          30s         7       coingecko, binance_futures, etherscan,
                                        blockchain_btc, mempool_space,
                                        fear_greed_crypto, defi_llama

  NEAR_REALTIME     5min        12      alpaca_market, cboe_vix, cnn_fear_greed,
                                        options_chain, news_sentiment,
                                        social_sentiment, reddit_sentiment,
                                        gdelt, google_trends, gridstatus,
                                        whale_alert, cloudflare_radar

  HOURLY            1hr         16      fred_economic, treasury_gov, finnhub_news,
                                        finnhub_earnings, sec_financials,
                                        sec_edgar, earnings_calendar,
                                        yahoo_bars, wikipedia_pageviews,
                                        cfpb_complaints, stocktwits,
                                        defillama_stablecoin_pegs,
                                        defillama_yields, defillama_bridges,
                                        hackernews, sec_insider

  PERIODIC          6hr         10      aaii_sentiment, polymarket,
                                        baker_hughes_rigs, fed_balance_sheet,
                                        usgs_earthquakes, noaa_climate,
                                        cftc_cot, l2beat, fdic_quarterly,
                                        google_trends_brands

  DAILY             24hr        49      world_bank, imf_data, eurostat, oecd,
                                        bank_of_canada, bank_of_japan,
                                        brazil_bcb, india_rbi,
                                        bis_credit_gap, bis_property_prices,
                                        bis_total_credit, oecd_cli,
                                        ny_fed_rrp, freddie_mac,
                                        atlanta_fed_gdpnow, ny_fed_sofr,
                                        treasury_fiscal_debt, treasury_dts,
                                        fred_consumer_spending, bls_labor,
                                        warn_layoffs, finra_short_volume,
                                        senate_stock_watcher, + 26 more
```

## Storage Layer

```
┌──────────────────────────────────────────────────────────────────────┐
│                         TIMESCALEDB                                  │
│              postgresql://localhost:5432/botwatch_data                │
│                                                                      │
│  Hypertables:                                                        │
│  ┌────────────────────────────────────────────────────────────┐     │
│  │ time_series     (1.8M rows)                                 │     │
│  │   source, series_id, timestamp, value, collected_at, meta   │     │
│  │   UNIQUE(source, series_id, timestamp) → UPSERT             │     │
│  │   Chunk interval: 7 days                                    │     │
│  │   Compression: automatic policy (⚠ can block — see below)   │     │
│  ├────────────────────────────────────────────────────────────┤     │
│  │ events          (2.9M rows)                                 │     │
│  │   source, event_type, timestamp, payload, embedding         │     │
│  │   Optional: pgvector embedding for semantic search          │     │
│  ├────────────────────────────────────────────────────────────┤     │
│  │ snapshots       (256K rows)                                 │     │
│  │   source, snapshot_type, timestamp, data                    │     │
│  │   UNIQUE(source, snapshot_type, timestamp) → UPSERT         │     │
│  ├────────────────────────────────────────────────────────────┤     │
│  │ collector_runs   (tracking)                                 │     │
│  │   source, started_at, finished_at, records, status, error   │     │
│  └────────────────────────────────────────────────────────────┘     │
│                                                                      │
│  ⚠ Known issue: compression policy_compression() requires           │
│    AccessExclusiveLock on chunks. Under steady write load,           │
│    compression starves and blocks for days. Killed manually          │
│    2026-04-13 after 2-day hang on _hyper_1_10341_chunk.              │
│                                                                      │
└──────────────────────────────────────────────────────────────────────┘

┌──────────────────────────────────────────────────────────────────────┐
│                            REDIS                                     │
│              redis://:botwatch_redis_secret@localhost:6379/0          │
│                                                                      │
│  Key patterns:                                                       │
│  ├── latest:{source}:{key}         value + updated_at (TTL 24h)      │
│  ├── freshness:{source}            last_updated + records_count      │
│  └── stream:{source}               Redis Streams (push notifications)│
│                                                                      │
│  ~2,200+ keys, ~5MB memory (growing as 94 collectors populate)                                           │
│  socket_timeout=5s, retry_on_timeout=True (after 2026-04-13 fix)    │
│                                                                      │
│  Cache is ephemeral — orchestrator backfills from DB on startup.     │
│  Full repopulation takes ~2-3 minutes (first collection cycle).      │
│                                                                      │
└──────────────────────────────────────────────────────────────────────┘
```

## Context Assembly (the graph)

```
┌──────────────────────────────────────────────────────────────────────┐
│                     RELEVANCE GRAPH                                   │
│             relevance_graph.py + relevance_tags.py                    │
│                                                                      │
│  BFS resolution: asset → asset_classes → categories → sources        │
│                                                                      │
│  Step 0: Ticker Universe (ticker_universe.py)                        │
│  ┌──────────────────────────────────────────────────────────┐       │
│  │ "RHI" → TickerInfo(asset_classes=("equities",),           │       │
│  │                     sectors=("staffing",),                 │       │
│  │                     exchange_region="US")                  │       │
│  │                                                           │       │
│  │ Sources: PyTickerSymbols (S&P 500/NASDAQ/etc)             │       │
│  │          + hardcoded crypto/forex/commodities/bonds/ETFs   │       │
│  │          + HuggingFace OHLCV tickers (54K US equities)    │       │
│  └──────────────────────────────────────────────────────────┘       │
│                                                                      │
│  Step 1: Asset Class → Categories                                    │
│  ┌──────────────────────────────────────────────────────────┐       │
│  │ "equities" → equity_price, equity_sentiment,              │       │
│  │              equity_regulatory_base, macro_rates,          │       │
│  │              macro_labor, macro_global, macro_activity,    │       │
│  │              banking_health, geopolitical,                 │       │
│  │              prediction_markets, liquidity_indicators,     │       │
│  │              em_macro, consumer_spending                   │       │
│  └──────────────────────────────────────────────────────────┘       │
│                                                                      │
│  Step 2: Sector Cross-Domain Chains                                  │
│  ┌──────────────────────────────────────────────────────────┐       │
│  │ "software" → tech_dev_activity, tech_innovation,          │       │
│  │              crypto_adoption                               │       │
│  │ "banking"  → equity_regulatory_finance, bond_rates,       │       │
│  │              housing_data, banking_health, ...             │       │
│  │ "staffing" → (none — not yet wired)                       │       │
│  └──────────────────────────────────────────────────────────┘       │
│                                                                      │
│  Step 3: Categories → Sources (with relevance tiers)                 │
│  ┌──────────────────────────────────────────────────────────┐       │
│  │ "equity_price" → cboe_vix, options_chain, finnhub_earnings│       │
│  │                   sec_financials, earnings_calendar,       │       │
│  │                   yahoo_bars, vix_term_structure, ...      │       │
│  │                                                           │       │
│  │ Each source has: relevance_tier (core/context/background)  │       │
│  │                  domains (price/sentiment/macro/...)        │       │
│  │                  tickers (specific or all in asset class)   │       │
│  └──────────────────────────────────────────────────────────┘       │
│                                                                      │
│  Result for RHI: 8 core + 80 context + 15 background = 103 sources  │
│                                                                      │
└──────────────────────────────────────────────────────────────────────┘

┌──────────────────────────────────────────────────────────────────────┐
│                    CONTEXT BUILDER                                    │
│                  context_builder.py                                   │
│                                                                      │
│  For each resolved source:                                           │
│    1. Map source name → Redis source_id (_SOURCE_ID_MAP)             │
│    2. Fetch from Redis: cache.get_all_latest(source_id)              │
│    3. Filter ticker-keyed sources to this asset                      │
│    4. Check freshness (stale if age > 600s)                          │
│    5. Group into domain buckets:                                     │
│                                                                      │
│  AssetContext:                                                        │
│  ├── price:         {alpaca_market: {RHI: {close, vol, ...}}}        │
│  ├── sentiment:     {cnn_fear_greed: {score: 39}, aaii: {...}}       │
│  ├── macro:         {fred_economic: {FEDFUNDS, DGS10, ...}}         │
│  ├── on_chain:      (crypto only)                                    │
│  ├── regulatory:    {sec_edgar: {...}, sec_insider: {...}}            │
│  ├── supply_chain:  (sector-dependent)                               │
│  ├── geopolitical:  {gdelt: {...}}                                   │
│  ├── tech_adoption: (tech sector only)                               │
│  ├── short_interest:{finra_short_volume: {...}}                      │
│  ├── signals:       {market_fear_greed_value: 39.4, ...}             │
│  ├── sources_used:  [45 sources]                                     │
│  └── stale_sources: [sources older than 10min]                       │
│                                                                      │
└──────────────────────────────────────────────────────────────────────┘
```

## API Layer

```
┌──────────────────────────────────────────────────────────────────────┐
│                     FASTAPI :8000                                    │
│               infrastructure/api_server.py                           │
│                                                                      │
│  LIGHTWEIGHT (Redis-only, sub-ms):                                   │
│  ├── GET /health                 async, never blocks                 │
│  ├── GET /health/detailed        per-source freshness + critical     │
│  ├── GET /latest/{source}/{key}  single Redis key                    │
│  ├── GET /latest/{source}        all keys for source (SCAN)          │
│  ├── GET /freshness/{source}     Redis + DB freshness                │
│  └── GET /freshness              all sources                         │
│                                                                      │
│  HEAVYWEIGHT (context assembly, semaphore-gated):                    │
│  ├── GET /context/{asset}        build AssetContext, 30s cache       │
│  │   ├── ?strict=true            503 if core sources stale           │
│  │   ├── ?explain=true           include traversal paths             │
│  │   └── Semaphore(4) + 15s timeout                                 │
│  ├── GET /pulse/{agent}          merge contexts for all focus tickers│
│  │   └── Semaphore(4) + 30s timeout                                 │
│  ├── GET /pulse/{agent}/summary  one-line summary                    │
│  └── GET /pulse/{agent}/brief    structured briefing (shortseller)   │
│                                                                      │
│  DB-BACKED (TimescaleDB, slower):                                    │
│  ├── GET /series/{source}/{id}   time series query                   │
│  ├── GET /events/{source}        events query                        │
│  ├── GET /snapshots/{source}     snapshots query                     │
│  ├── GET /bars/{ticker}          1-min OHLCV bars                    │
│  ├── GET /daily_bars/{ticker}    daily bars + trust metadata         │
│  └── GET /daily_bars             coverage summary (all tickers)      │
│                                                                      │
│  Trust model:                                                        │
│  ├── data_trusted = no stale core sources AND price domain non-empty │
│  ├── CORE_SOURCES = {alpaca_market, cboe_vix, cnn_fear_greed,        │
│  │                   options_chain, news_sentiment}                   │
│  └── REQUIRED_DOMAINS = {price}                                      │
│                                                                      │
│  Concurrency protection (added 2026-04-13):                          │
│  ├── threading.Semaphore(4) on /context and /pulse builds            │
│  ├── async /health so it never blocks on full threadpool             │
│  ├── Redis socket_timeout=5s prevents infinite hangs                 │
│  └── Pipeline + context manager for connection safety                │
│                                                                      │
└──────────────────────────────────────────────────────────────────────┘
```

## Data Flow: End to End

```
  INTERNET                BIG PC                              MAC MINIS
  ─────────               ──────                              ─────────

  Alpaca API ──────┐
  FRED API ────────┤
  CBOE API ────────┤   ┌──────────────┐     ┌──────────┐
  CoinGecko API ───┤──▶│ 94 Collectors │────▶│TimescaleDB│
  Finnhub API ─────┤   │ (APScheduler) │     │ 4.8M rows │
  SEC / IMF / BIS ─┤   └──────┬───────┘     └──────────┘
  60+ more ────────┘          │
                              │ set_latest / publish
                              ▼
                       ┌──────────┐       ┌───────────┐
                       │  Redis    │──────▶│ FastAPI   │
                       │  ~2200    │       │ :8000     │
                       │  keys     │       └─────┬─────┘
                       └──────────┘             │
                                                │ HTTP
                              ┌─────────────────┼─────────────────┐
                              ▼                 ▼                 ▼
                       ┌────────────┐   ┌────────────┐   ┌────────────┐
                       │ Hawkeye    │   │ ShortSeller│   │ Macro      │
                       │ (luke)     │   │ (luke)     │   │ (tej)      │
                       │            │   │            │   │            │
                       │ /latest/*  │   │ /context/* │   │ /latest/*  │
                       │ /context/* │   │ per-ticker │   │ /context/* │
                       └────────────┘   └────────────┘   └────────────┘
                                               │
                                               ▼
                                    /tmp/shortseller_research.json
                                    ├── market_briefing
                                    ├── ticker_world_context
                                    └── context_freshness
                                               │
                                               ▼
                                        OpenClaw Brain
                                        (LLM on luke)
```

## Agent Focus Assets

```
  AGENT         TICKERS                                          CRITICAL SOURCES
  ──────────── ──────────────────────────────────────────────── ──────────────────────
  sentinel      SPY, QQQ                                         alpaca_market
  hawkeye       SPY, QQQ, TSLA, NVDA, AAPL                      alpaca_market, cboe_vix,
                                                                 news_sentiment, options_chain
  quant         SPY, QQQ, TSLA, NVDA                             alpaca_market, cboe_vix,
                                                                 earnings_calendar, options_chain
  macro         UST10Y, OIL, GOLD, DXY, WHEAT, CORN             fred_economic, treasury_gov,
                                                                 cboe_vix, atl_fed_gdpnow
  shortseller   RHI, MAN, KFRC, KELYA, NSP, TBI, FVRR, CNXC,   alpaca_market, cboe_vix,
                XLK, XLRE, XLY                                   sec_financials, finnhub_earnings
  archivist     SPY                                              alpaca_market
```

## Known Issues & Gaps (as of 2026-04-13)

```
  ISSUE                                     STATUS
  ────────────────────────────────────────── ──────────────
  API server deadlock under concurrency      FIXED — semaphore + socket timeout + pipeline (fe59dd6)
  TimescaleDB compression policy blocks      KILLED — needs policy tuning or scheduling
  Duplicate orchestrator instances            MISSING — lock code in cdd52ae not merged (merge
                                              bc8a293 stopped at b411d30, missed tip commit)
  Thread-unsafe shared DB connections         FIXED — threading.local() per worker
  "staffing" sector not in CROSS_DOMAIN      GAP — ShortSeller tickers miss sector chains
  XLRE missing from ETF definitions          GAP — resolves via HF tickers, no sectors
  8 aliased sources (BotWatch reads stale)   GAP — needs SOURCE_ALIAS on BotWatch side
  16 disabled collectors (100 features)      DONE — enabled and firing as of 2026-04-13
  6 code-broken collectors                   freddie_mac fixed (48b95c3), others remain
  7 source_id mismatches                     GAP — freshness monitoring blind spots
  ~35 scheduler drops                        NEEDS INVESTIGATION — likely misclassified
  /api/latest/cboe_vix 404 poller            NOISE — something on localhost hitting wrong path

  RUNTIME (as of 2026-04-13 19:13 UTC)
  ────────────────────────────────────────── ──────────────
  Orchestrator PID                           29708 (94 collectors, fix/data-pipeline-rebuild)
  API Server PID                             running (fix/data-pipeline-rebuild + deadlock fix)
  Collectors firing                          94 enabled, 146 sources with freshness data
  Redis                                      2200+ keys, ~50 clients, 5MB
  PostgreSQL                                 30 connections, compression killed
  Git branch on disk                         fix/data-pipeline-rebuild @ fe59dd6
```
