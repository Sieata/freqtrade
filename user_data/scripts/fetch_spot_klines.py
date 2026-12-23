"""抓取 Binance 现货 4h K 线（含 taker buy volume），供 spot-flow 10 轮 TEST-only 研究使用。

数据源：Binance 公开 REST /api/v3/klines（无需 key，经本地代理）。
覆盖：TOP10 中在 TEST 期（2022-01~2024-08）有连续数据的 9 个现货品种；
区间：2021-01-01 → 2024-08-28 UTC（暖机+TEST），不抓 VAL 之后的数据。
输出：user_data/data/external/spot_4h_flow.feather（长表：symbol/date/OHLCV/
volume/quote_volume/trades/taker_buy_base/...）。
"""
import json
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

import pandas as pd

sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parent.parent.parent
OUT = ROOT / "user_data" / "data" / "external" / "spot_4h_flow.feather"
PROXY = "http://127.0.0.1:7897"
BASE = "https://api.binance.com/api/v3/klines"
SYMBOLS = ["BTCUSDT", "ETHUSDT", "BNBUSDT", "XRPUSDT", "SOLUSDT",
           "TRXUSDT", "ZECUSDT", "DOGEUSDT", "XMRUSDT"]
START_MS = 1609459200000  # 2021-01-01 00:00 UTC
END_MS = 1724803200000    # 2024-08-28 00:00 UTC


def get(url):
    for proxy in (PROXY, None):
        try:
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({} if proxy is None
                                            else {"http": proxy, "https": proxy}))
            with opener.open(urllib.request.Request(
                    url, headers={"User-Agent": "Mozilla/5.0 (research)"}), timeout=30) as r:
                return r.read()
        except Exception:  # noqa: BLE001
            continue
    raise RuntimeError(f"fetch failed: {url}")


def fetch_symbol(sym):
    rows = []
    start = START_MS
    while True:
        q = urllib.parse.urlencode({"symbol": sym, "interval": "4h",
                                    "startTime": start, "endTime": END_MS, "limit": 1000})
        data = pd.DataFrame(json.loads(get(BASE + "?" + q)))
        if data.empty:
            break
        rows.append(data)
        last = int(data.iloc[-1, 0])
        if last + 1 >= END_MS or len(data) < 1000:
            break
        start = last + 1
        time.sleep(0.15)
    d = pd.concat(rows, ignore_index=True)
    d = pd.DataFrame({
        "symbol": sym.replace("USDT", ""),
        "date": pd.to_datetime(d[0].astype("int64"), unit="ms", utc=True),
        "open": d[1].astype(float), "high": d[2].astype(float),
        "low": d[3].astype(float), "close": d[4].astype(float),
        "volume": d[5].astype(float), "quote_volume": d[7].astype(float),
        "trades": d[8].astype("int64"), "taker_buy_base": d[9].astype(float),
        "taker_buy_quote": d[10].astype(float),
    }).drop_duplicates("date").sort_values("date").reset_index(drop=True)
    return d


all_rows = []
for sym in SYMBOLS:
    d = fetch_symbol(sym)
    all_rows.append(d)
    print(f"{sym:10s} {len(d):5d} 行  {d.date.min()} → {d.date.max()}")
out = pd.concat(all_rows, ignore_index=True)
OUT.parent.mkdir(parents=True, exist_ok=True)
out.to_feather(OUT)
print(f"写入 {OUT} 共 {len(out)} 行")
