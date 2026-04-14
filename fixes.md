# Repair Ledger

Every fix, in order. Check this before touching anything — if it's been fixed before, the fix didn't hold and we need a different approach.

## 2026-04-13

### FIX-001: market_briefing empty — brain standing down
- **Symptom:** Brain sees `market_briefing: MISSING`, refuses to compose
- **Root cause:** `bw_tools.py` called `/pulse/shortseller/summary` and `/brief` which do 11 full context builds without semaphore, timeout at 10s
- **Fix:** Removed pulse calls, build market_briefing from per-ticker `/context/` data already being fetched
- **File:** `bw_tools.py` (commit efd2338 on stabilize/shortseller-trace)
- **Deployed to:** luke (pulled), brian (blocked by config.json conflict)
- **Status:** WORKS when API is up. Breaks when API deadlocks (see FIX-002)

### FIX-002: API deadlock — /context/ endpoints hang
- **Symptom:** `/health` returns 200 but `/context/*` returns HTTP 000 (timeout)
- **Root cause:** `cache.py get_all_latest()` did blocking Redis PING on every call. 88 sources × N tickers = thousands of PINGs competing for connection pool lock
- **Fix (attempt 1, by data_collectors Claude):** Skip per-call PING in get_all_latest, batch GETs via pipeline, add Semaphore(4) to api_server.py, make /health async
- **Fix (attempt 2, by data_collectors Claude):** Add socket_timeout=5s + socket_connect_timeout=5s + retry_on_timeout to Redis client
- **Files:** `data_collectors/infrastructure/cache.py`, `data_collectors/infrastructure/api_server.py`
- **Status:** PARTIALLY HOLDS — deadlocked again later in the day. Root fix is materialized context (see PLANNED below)
- **Times broken today:** 3 (fixed twice, broke again after each)

### FIX-003: Weekly retrain timeout
- **Symptom:** Sunday night retrain cron timed out, models stuck at April 9
- **Root cause:** Script aggregates OHLC from 7.6B raw tick rows when pre-aggregated daily bars exist
- **Fix:** Not applied — Max is handling
- **File:** `scripts/weekly_retrain.sh`
- **Status:** UNFIXED

## Identified but not yet fixed

### DESIGN-001: No direction mandate enforcement
- **Symptom:** ShortSeller body placed 3 long trades (MAN, KELYA, KFRC)
- **Root cause:** No machine-readable field anywhere says "shortseller can only short." Strategy has momentum primitives that score positive → BUY. Body derives `buy_to_open`, Governor validates form (correct), Alpaca fills. Every component works. The system is wrong.
- **Fix planned:** `mandate.allowed_directions` in config.json + strategy.json v4. Body and Governor both check independently.

### DESIGN-002: Brain can't clear stale strategy
- **Symptom:** 67-hour-old strategy kept executing after brain stood down
- **Root cause:** strategy.json has no expiry, no intent field, no clear command
- **Fix planned:** `lifecycle.expires_at` + `intent: active|stand_down|flatten` in strategy.json v4

### DESIGN-003: conviction.json defaults unlisted tickers to NORMAL
- **Symptom:** MAN/KELYA/KFRC not in conviction.json → default NORMAL → trades execute
- **Root cause:** Conviction is an override layer (opt-out). Should be a whitelist (opt-in).
- **Fix planned:** Merge conviction into strategy.json book (whitelist). Not in book = not tradeable. Staged: first flip default to SKIP, then merge into book.

### DESIGN-004: Temporal mismatch
- **Symptom:** Brain cycles every 30min (mostly standing down, burning tokens). Body cycles every 120s (re-entering same positions).
- **Fix planned:** Brain → 5 session gates + 5-min watchdog. Body → manage pass (every 120s) + gated entry pass (only during entry_windows, consumed per cycle_id).

### DESIGN-005: API deadlock by design
- **Symptom:** /context/ endpoint assembles context on-demand from 88+ Redis lookups per ticker
- **Fix planned:** Materialize context in Redis. Collectors publish updates, context-maintainer thread rebuilds affected assets. /context/{asset} becomes single GET.

### DESIGN-006: Portfolio command hangs from Mac Minis
- **Symptom:** `bw_tools.py portfolio shortseller` hangs on luke, killed after 180s
- **Root cause:** Brain's bw_tools uses a different path to Governor than the body's GovernorClient
- **Status:** Not yet investigated

### DESIGN-007: ShortSeller not registered on Redis bus
- **Symptom:** `heartbeat:shortseller = None`, `bw:cmd:shortseller` not in active channels
- **Root cause:** Body sends orders (request/response works) but isn't subscribed for commands
- **Status:** Not yet investigated

### DESIGN-008: Log deduplication broken
- **Symptom:** Every log line appears twice in agent.log
- **Root cause:** Probably dual logging handlers (StreamHandler + FileHandler both capturing)
- **Status:** Low priority, cosmetic
