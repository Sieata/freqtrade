"""抓取 Binance USDT-M TradFi 美股永续合约 K 线（1h/4h/1d），供美股合约策略研究。

数据源：Binance fapi 公开 REST /fapi/v1/exchangeInfo（合约元信息）+
  Binance Vision 历史包 data.binance.vision（期货 um/klines，月度/日度 zip，避开 API 限流）。
筛选：underlyingType=EQUITY 且 quoteAsset=USDT 的 TRADIFI_PERPETUAL（当前约 215 个）。
输出：user_data/data/external/equity/
  meta.json                       合约元信息（symbol/onboardDate/status/filters）
  {SYM}-1h.feather / -4h / -1d    列：date,open,high,low,close,volume,
                                  quote_volume,trades,taker_buy_base,taker_buy_quote
  （4h/1d 由 1h 聚合：开=首、高=max、低=min、收=末、量/额/笔数/主动买=求和）
区间：各合约 onboardDate → 最近一个已收盘 UTC 日（默认昨日）。
用法：.venv/Scripts/python.exe user_data/scripts/fetch_equity_klines.py
"""
from __future__ import annotations

import io
import json
import sys
import time
import urllib.error
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import pandas as pd

sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parent.parent.parent
OUT = ROOT / "user_data" / "data" / "external" / "equity"
PROXY = "http://127.0.0.1:7897"
FAPI = "https://fapi.binance.com"
VISION = "https://data.binance.vision/data/futures/um"
UA = {"User-Agent": "Mozilla/5.0 (research)"}


def _open(url: str, proxy: str | None, timeout: int = 30):
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({} if proxy is None
                                    else {"http": proxy, "https": proxy}))
    return opener.open(urllib.request.Request(url, headers=UA), timeout=timeout)


def get_bytes(url: str, tries: int = 4):
    """先直连（vision CDN 国内可直连），失败再试代理；404 不重试。"""
    last = None
    for k in range(tries):
        for proxy in (None, PROXY):
            try:
                with _open(url, proxy) as r:
                    return r.read()
            except urllib.error.HTTPError as e:
                last = e
                if e.code == 404:
                    raise
            except Exception as e:  # noqa: BLE001
                last = e
        time.sleep(0.5 * (k + 1))
    raise RuntimeError(f"GET failed {url}: {last}")


def get_json(url: str):
    return json.loads(get_bytes(url).decode("utf-8"))


def parse_zip_1h(raw: bytes) -> pd.DataFrame:
    z = zipfile.ZipFile(io.BytesIO(raw))
    txt = z.read(z.namelist()[0]).decode("utf-8")
    df = pd.read_csv(io.StringIO(txt))
    # 兼容无表头旧文件（若首列不是 open_time 则按位置重命名）
    if "open_time" not in df.columns:
        df.columns = ["open_time", "open", "high", "low", "close", "volume", "close_time",
                      "quote_volume", "count", "taker_buy_volume",
                      "taker_buy_quote_volume", "ignore"][:len(df.columns)]
    out = pd.DataFrame({
        "date": pd.to_datetime(df["open_time"].astype("int64"), unit="ms", utc=True),
        "open": df["open"].astype(float), "high": df["high"].astype(float),
        "low": df["low"].astype(float), "close": df["close"].astype(float),
        "volume": df["volume"].astype(float),
        "quote_volume": df["quote_volume"].astype(float),
        "trades": df["count"].astype("int64"),
        "taker_buy_base": df["taker_buy_volume"].astype(float),
        "taker_buy_quote": df["taker_buy_quote_volume"].astype(float),
    })
    return out


def fetch_1h_vision(sym: str, onboard_ms: int, end_day: pd.Timestamp) -> pd.DataFrame:
    start = pd.Timestamp(onboard_ms, unit="ms", tz="UTC").floor("D")
    frames = []
    # 逐月：优先月包；月包缺失（含当月）则退化为日包
    m = start.to_period("M")
    last_m = end_day.to_period("M")
    while m <= last_m:
        m_start = m.start_time.tz_localize("UTC")
        m_end = min(m.end_time.tz_localize("UTC").floor("D"), end_day)
        if m_start > end_day:
            break
        got = False
        if m_end == m.end_time.tz_localize("UTC").floor("D"):
            url = f"{VISION}/monthly/klines/{sym}/1h/{sym}-1h-{m}.zip"
            try:
                frames.append(parse_zip_1h(get_bytes(url)))
                got = True
            except Exception:  # noqa: BLE001
                got = False
        if not got:
            d0 = max(m_start, start)
            d = d0
            while d <= m_end:
                url = f"{VISION}/daily/klines/{sym}/1h/{sym}-1h-{d:%Y-%m-%d}.zip"
                try:
                    frames.append(parse_zip_1h(get_bytes(url)))
                except urllib.error.HTTPError as e:
                    if e.code != 404:
                        raise
                d += pd.Timedelta(days=1)
        m += 1
    if not frames:
        return pd.DataFrame()
    df = pd.concat(frames, ignore_index=True).drop_duplicates("date").sort_values("date")
    df = df[df["date"] <= end_day + pd.Timedelta(hours=23)]
    # 月包可能包含该 ticker 在 TradFi 合约上线前的旧历史（如 MDT 曾为加密币）或上线前空 bar
    df = df[df["date"] >= pd.Timestamp(onboard_ms, unit="ms", tz="UTC").floor("h")]
    return df.reset_index(drop=True)


def resample_ohlcv(h1: pd.DataFrame, rule: str) -> pd.DataFrame:
    x = h1.set_index("date")
    g = x.resample(rule, label="left", closed="left")
    out = pd.DataFrame({
        "open": g["open"].first(), "high": g["high"].max(), "low": g["low"].min(),
        "close": g["close"].last(), "volume": g["volume"].sum(),
        "quote_volume": g["quote_volume"].sum(), "trades": g["trades"].sum(),
        "taker_buy_base": g["taker_buy_base"].sum(),
        "taker_buy_quote": g["taker_buy_quote"].sum(),
    }).dropna(subset=["open"]).reset_index()
    return out


def latest_end_day():
    return (pd.Timestamp.now(tz="UTC").floor("D") - pd.Timedelta(days=1))


def is_complete(path: Path, end_day: pd.Timestamp, tf: str) -> bool:
    if not path.exists():
        return False
    try:
        d = pd.read_feather(path, columns=["date"])
    except Exception:  # noqa: BLE001
        return False
    if d.empty:
        return False
    if tf == "1h":
        need = end_day + pd.Timedelta(hours=23)
    elif tf == "4h":
        need = end_day + pd.Timedelta(hours=20)
    else:
        need = end_day
    return d["date"].max() >= need


def fetch_symbol(sym: str, onboard_ms: int, end_day: pd.Timestamp):
    paths = {tf: OUT / f"{sym}-tf_{tf}.feather".replace("tf_", "")
             for tf in ("1h", "4h", "1d")}
    if all(is_complete(paths[tf], end_day, tf) for tf in ("1h", "4h", "1d")):
        return sym, "skip", {tf: len(pd.read_feather(paths[tf], columns=["date"])) for tf in paths}
    h1 = fetch_1h_vision(sym, onboard_ms, end_day)
    if h1.empty:
        return sym, "empty", {}
    h1["date"] = h1["date"].astype("datetime64[ms, UTC]")
    h4 = resample_ohlcv(h1, "4h")
    h4["date"] = h4["date"].astype("datetime64[ms, UTC]")
    d1 = resample_ohlcv(h1, "1D")
    d1["date"] = d1["date"].astype("datetime64[ms, UTC]")
    h1.to_feather(paths["1h"])
    h4.to_feather(paths["4h"])
    d1.to_feather(paths["1d"])
    return sym, "ok", {"1h": len(h1), "4h": len(h4), "1d": len(d1)}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    meta_path = OUT / "meta.json"
    if meta_path.exists():
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    else:
        info = get_json(f"{FAPI}/fapi/v1/exchangeInfo")
        eq = [s for s in info["symbols"]
              if s.get("underlyingType") == "EQUITY" and s.get("quoteAsset") == "USDT"
              and s.get("contractType") == "TRADIFI_PERPETUAL"]
        meta = [{
            "symbol": s["symbol"], "base": s.get("baseAsset"),
            "onboardDate": s.get("onboardDate"), "status": s.get("status"),
            "contractType": s.get("contractType"),
            "onboard_utc": str(pd.to_datetime(s.get("onboardDate"), unit="ms", utc=True)),
            "pricePrecision": s.get("pricePrecision"),
            "quantityPrecision": s.get("quantityPrecision"),
            "filters": s.get("filters"),
        } for s in sorted(eq, key=lambda x: x.get("onboardDate", 0))]
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    end_day = latest_end_day()
    print(f"EQUITY USDT perps: {len(meta)} | 数据截止 {end_day.date()} (UTC)", flush=True)
    t0 = time.time()
    done = 0
    ok = skip = empty = 0
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = [ex.submit(fetch_symbol, s["symbol"], int(s["onboardDate"]), end_day) for s in meta]
        for fut in as_completed(futs):
            sym, status, cnt = fut.result()
            done += 1
            ok += status == "ok"
            skip += status == "skip"
            empty += status == "empty"
            if status == "empty":
                print(f"  [empty] {sym}", flush=True)
            if done % 25 == 0 or done == len(meta):
                print(f"[{done}/{len(meta)}] ok={ok} skip={skip} empty={empty} "
                      f"({time.time()-t0:.0f}s)", flush=True)
    print(f"done in {time.time()-t0:.0f}s -> {OUT}", flush=True)


if __name__ == "__main__":
    main()
