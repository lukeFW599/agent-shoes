"""
Step 1: Can I see?

I'm an agent. I just woke up. Before anything else,
I need to know if the data pipeline is serving me data.

Tests:
  - Is the API alive?
  - Can I get context for each ticker in my universe?
  - Is the data trusted (not stale)?
  - What sections am I getting vs missing?
"""

import requests
import sys
import json

API = "http://192.168.1.144:8000"

# ShortSeller universe
UNIVERSE = ["RHI", "CNXC", "FVRR", "MAN", "KELYA", "TBI", "KFRC", "NSP"]

def check_health():
    try:
        r = requests.get(f"{API}/health", timeout=5)
        data = r.json()
        print(f"API health: {data.get('status')}")
        print(f"  Redis: {'UP' if data.get('redis_available') else 'DOWN'}")
        print(f"  DB: {data.get('db_backend', '?')}")
        return r.status_code == 200
    except Exception as e:
        print(f"API DEAD: {e}")
        return False

def check_context(ticker):
    try:
        r = requests.get(f"{API}/context/{ticker}", timeout=15)
        if r.status_code != 200:
            print(f"  {ticker}: HTTP {r.status_code}")
            return None
        data = r.json()
        trusted = data.get("data_trusted", False)
        sources = data.get("sources_used", [])
        stale = data.get("stale_core_sources", [])
        missing = data.get("missing_required_domains", [])

        status = "TRUSTED" if trusted else "NOT TRUSTED"
        print(f"  {ticker}: {status} | {len(sources)} sources | stale: {stale or 'none'} | missing: {missing or 'none'}")
        return data
    except Exception as e:
        print(f"  {ticker}: FAILED - {e}")
        return None

def check_pulse(agent):
    try:
        r = requests.get(f"{API}/pulse/{agent}", timeout=15)
        if r.status_code != 200:
            print(f"Pulse {agent}: HTTP {r.status_code}")
            return None
        data = r.json()
        print(f"Pulse {agent}: {len(data)} sections")
        for key in list(data.keys())[:10]:
            val = data[key]
            if isinstance(val, dict):
                print(f"  {key}: {len(val)} entries")
            elif isinstance(val, str):
                print(f"  {key}: {val[:80]}")
            else:
                print(f"  {key}: {val}")
        return data
    except Exception as e:
        print(f"Pulse {agent}: FAILED - {e}")
        return None


if __name__ == "__main__":
    print("=" * 60)
    print("STEP 1: CAN I SEE?")
    print("=" * 60)

    if not check_health():
        print("\nAPI is down. Nothing else to test.")
        sys.exit(1)

    print(f"\nContext check for {len(UNIVERSE)} tickers:")
    results = {}
    for ticker in UNIVERSE:
        results[ticker] = check_context(ticker)

    trusted = sum(1 for v in results.values() if v and v.get("data_trusted"))
    print(f"\nScore: {trusted}/{len(UNIVERSE)} tickers trusted")

    print(f"\nPulse check:")
    check_pulse("shortseller")

    if trusted == len(UNIVERSE):
        print("\nVERDICT: I can see. Ready for step 2.")
    else:
        print(f"\nVERDICT: Partial vision. {len(UNIVERSE) - trusted} tickers have gaps.")
