"""第三十九轮研究：现货微观结构数据再 10 轮（2026-12-23，TEST-only）。

数据：Binance 现货 4h K 线（含主动买入 taker_buy_quote，新抓取快照
`user_data/data/external/spot_4h_flow.feather`，2021-01-01 → 2024-08-28；
XMR 现货 2024-02-20 后下架，故 XMR 只覆盖到 2024-02-20）。执行仍在
币安 USDT-M 永续 4h 开盘价上，现货数据只做信号/横截面因子。

预注册（先写后跑，门禁沿用 27.2；不跑 VAL、不改在用策略、不写窥视台账）
- 池：TOP10 中有现货 4h 数据的 9 个品种（BTC/ETH/BNB/XRP/SOL/TRX/ZEC/DOGE/XMR）。
- 区间：TEST 20220101–20240828；2021-06 起作暖机。XMR 现货末端自然停更。
- 执行：信号 K 收盘确认 → 下一根 4h 开盘进 → 固定持有后开盘出；
  单腿事件往返成本 0.1%，横截面多空两腿往返成本 0.2%；同品种事件不重叠。
- 滚动分位/均值/标准差一律用 180d（1080 根 4h，至少 360 根），并在阈值上
  `.shift(1)`，信号 bar 自身不参与阈值，避免前视。
- 事件门禁（27.2）：事件日数 ≥60、按日均值 ≥+0.5%（已扣成本）、按日聚类 t ≥2.0、
  品种净正 ≥80%（每品种 n≥8）、剔除最赚 20 笔后总收益仍 >0、有数据年份逐年均值为正。
- 横截面门禁（同一口径折算）：观察数 ≥60、均值 ≥+0.5%（已扣成本）、t ≥2.0、
  剔除最好 5% 观察后均值仍 >0、有数据年份逐年均值为正。
- 10 个假设（先写后跑，全部打印，不挑格）：
  S1  SPOT TAKER EXHAUSTION：24h 现货主动买入占比 ≤p5 → 多、≥p95 → 空，持 24h。
  S2  SPOT TAKER CONTINUATION：同 S1 信号，方向相反（低→空、高→多），持 24h。
  S3  SPOT vs PERP TAKER DIVERGENCE：24h 现货主动买占比 z 减永续主动买占比 z，
      高（z差≥p95）→ 多、低（≤p5）→ 空，持 24h；永续用 futures_metrics.taker_ls。
  S4  WEEKLY XS SPOT TAKER FLOW CHANGE：7d 现货主动买占比减 180d 均值，横截面
      高 2 多 / 低 2 空，周一信号、持 7d。
  S5  WEEKLY XS SPOT VOLUME SHARE CHANGE：7d 现货成交额占比（现货/(现货+永续)）
      减 180d 均值，高 2 多 / 低 2 空，周一信号、持 7d。
  S6  SPOT VOLUME CLIMAX REVERSAL：24h 现货成交额 ≥ 180d p95 且 |24h 收益| ≥5%，
      反向（涨多→空、跌多→多），持 24h。
  S7  SPOT 4H VOLUME SPIKE CONTINUATION：单根 4h 现货成交额 ≥ 180d p99，顺 4h 收益
      方向（涨→多、跌→空），主持 24h；12h 只作敏感性。
  S8  DAILY XS SPOT TAKER BUY SHARE：每日 24h 现货主动买占比横截面，高 2 多 / 低 2 空，
      持 24h。
  S9  DAILY XS SPOT VOLUME SHARE：每日 24h 现货成交额占比，高 2 多 / 低 2 空，持 24h。
  S10 WEEKLY XS SPOT VOLUME SHARE LEVEL：7d 现货成交额占比水平，高 2 多 / 低 2 空，
      周一信号、持 7d。

用法：.venv/Scripts/python.exe user_data/scripts/spotflow_round10.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from research_lib import enable_utf8_console  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent.parent
FUT = ROOT / "user_data" / "data" / "binance" / "futures"
MET = ROOT / "user_data" / "data" / "binance" / "futures_metrics"
SPOT_FILE = ROOT / "user_data" / "data" / "external" / "spot_4h_flow.feather"

SPLIT = pd.Timestamp("2024-08-28", tz="UTC")
START = pd.Timestamp("2022-01-01", tz="UTC")
GRID0 = pd.Timestamp("2021-06-01", tz="UTC")
COST_1 = 0.001
COST_XS = 0.002
WIN = 1080          # 180d @ 4h
MINP = 360          # 60d
PAIRS = ["BTC", "ETH", "BNB", "XRP", "SOL", "TRX", "ZEC", "DOGE", "XMR"]


def tstat(s: pd.Series) -> float:
    s = pd.Series(s).dropna()
    if len(s) < 2:
        return float("nan")
    sd = s.std(ddof=1)
    return float(s.mean() / sd * np.sqrt(len(s))) if sd > 0 else float("nan")


def rolling_q(s: pd.Series, p: float) -> pd.Series:
    # 信号 bar 不参与阈值
    return s.rolling(WIN, min_periods=MINP).quantile(p).shift(1)


def rolling_mean_prev(s: pd.Series) -> pd.Series:
    return s.rolling(WIN, min_periods=MINP).mean().shift(1)


def rolling_z_prev(s: pd.Series) -> pd.Series:
    m = s.rolling(WIN, min_periods=MINP).mean().shift(1)
    sd = s.rolling(WIN, min_periods=MINP).std().shift(1)
    return (s - m) / sd


def load_data():
    spot = pd.read_feather(SPOT_FILE)
    btc = pd.read_feather(FUT / "BTC_USDT_USDT-4h-futures.feather")
    grid = btc.loc[(btc["date"] >= GRID0) & (btc["date"] < SPLIT), "date"].reset_index(drop=True)
    P = {}
    for p in PAIRS:
        kp = FUT / f"{p}_USDT_USDT-4h-futures.feather"
        sp = spot[spot["symbol"] == p].set_index("date").sort_index()
        if not kp.exists() or sp.empty:
            continue
        k = pd.read_feather(kp).set_index("date").sort_index().reindex(grid)
        s = sp.reindex(grid)
        d = pd.DataFrame(index=grid)
        d["open"] = k["open"]
        d["close"] = k["close"]
        d["high"] = k["high"]
        d["low"] = k["low"]
        d["fvol"] = k["volume"]
        d["s_open"] = s["open"]
        d["s_close"] = s["close"]
        d["s_qv"] = s["quote_volume"]
        d["s_tbq"] = s["taker_buy_quote"]
        mp = MET / f"{p}_USDT_USDT-4h-metrics.feather"
        if mp.exists():
            m = pd.read_feather(mp).set_index("date").sort_index()
            d["taker_ls"] = m["taker_ls"].reindex(grid)
        else:
            d["taker_ls"] = np.nan

        # 现货主动买入占比（单根 & 24h）
        d["tb_bar"] = np.where(d["s_qv"] > 0, d["s_tbq"] / d["s_qv"], np.nan)
        tbq6 = d["s_tbq"].rolling(6).sum()
        qv6 = d["s_qv"].rolling(6).sum()
        d["tb24"] = np.where(qv6 > 0, tbq6 / qv6, np.nan)
        d["sret24"] = d["s_close"] / d["s_close"].shift(6) - 1
        d["sret4"] = d["s_close"] / d["s_open"] - 1

        # 24h / 7d 成交额与现货占比
        d["s_qv24"] = d["s_qv"].rolling(6).sum()
        d["f_qv24"] = (d["fvol"] * d["close"]).rolling(6).sum()
        d["spot_share24"] = d["s_qv24"] / (d["s_qv24"] + d["f_qv24"])

        qv42 = d["s_qv"].rolling(42).sum()
        fqv42 = (d["fvol"] * d["close"]).rolling(42).sum()
        d["spot_share7"] = qv42 / (qv42 + fqv42)

        s_tbq42 = d["s_tbq"].rolling(42).sum()
        d["tb7"] = s_tbq42 / d["s_qv"].rolling(42).sum()

        # 永续主动买占比：taker_ls 为多空比，转换为买方占比
        d["ptb_bar"] = d["taker_ls"] / (1.0 + d["taker_ls"])
        d["ptb24"] = d["ptb_bar"].rolling(6).mean()

        # 预计算阈值（全历史滚动，2021 暖机）
        d["tb_p5"] = rolling_q(d["tb24"], 0.05)
        d["tb_p95"] = rolling_q(d["tb24"], 0.95)
        d["tb7_prev"] = rolling_mean_prev(d["tb7"])
        d["share7_prev"] = rolling_mean_prev(d["spot_share7"])

        z_sp = rolling_z_prev(d["tb24"])
        z_pp = rolling_z_prev(d["ptb24"])
        d["div_tb"] = z_sp - z_pp
        d["div_p5"] = rolling_q(d["div_tb"], 0.05)
        d["div_p95"] = rolling_q(d["div_tb"], 0.95)

        d["qv_p95"] = rolling_q(d["s_qv24"], 0.95)
        d["qv_bar_p99"] = rolling_q(d["s_qv"], 0.99)

        d["pair"] = p
        P[p] = d
    return grid, P


GRID, P = load_data()
OPEN = pd.DataFrame({p: d["open"] for p, d in P.items()}, index=GRID)
CLOSE = pd.DataFrame({p: d["close"] for p, d in P.items()}, index=GRID)
FWD: dict[int, pd.DataFrame] = {}
for hold in (3, 6, 42):
    FWD[hold] = OPEN.shift(-(hold + 1)) / OPEN.shift(-1) - 1


def events(mask_by_pair: dict[str, pd.Series], side, hold: int, fee: float = COST_1):
    """非重叠事件；次根开盘进，hold 根后开盘出。side 可为标量或 {pair: Series}。"""
    rows = []
    for p, m in mask_by_pair.items():
        op = OPEN[p].to_numpy()
        last = -1
        for i in np.flatnonzero(np.asarray(m.fillna(False))):
            if GRID.iloc[i] < START:
                continue
            j = i + 1 + hold
            if j >= len(GRID) or GRID.iloc[j] >= SPLIT or i + 1 <= last:
                continue
            sd = side[p].iloc[i] if isinstance(side, dict) else side
            if pd.isna(sd) or sd == 0:
                continue
            r = float(sd) * (op[j] / op[i + 1] - 1) - fee
            rows.append((GRID.iloc[i], p, r))
            last = j
    return pd.DataFrame(rows, columns=["date", "pair", "ret"])


def erep(name: str, ev: pd.DataFrame):
    if ev is None or ev.empty:
        print(f"  {name:44s} 0 笔")
        return None
    per_day = ev.groupby("date")["ret"].mean()
    td = tstat(per_day)
    pp = ev.groupby("pair")["ret"].agg(["mean", "count"])
    qual = pp[pp["count"] >= 8]
    tot = int(len(qual))
    pos = int(((qual["mean"] > 0)).sum()) if tot else 0
    breadth = pos / tot * 100 if tot else float("nan")
    ex20 = ev.sort_values("ret", ascending=False).iloc[20:]
    ex20_sum = float(ex20["ret"].sum())
    by = ev.groupby(ev.date.dt.year)["ret"].mean()
    years_pos = bool((by > 0).all()) if len(by) else False
    gates = (len(ev) >= 60 and len(per_day) >= 60 and ev["ret"].mean() >= 0.005
             and td >= 2.0 and breadth >= 80 and ex20_sum > 0 and years_pos)
    print(f"  {name:44s} 笔={len(ev):4d} 日={len(per_day):3d} 均值={ev.ret.mean()*100:+.3f}% "
          f"t日={td:+.2f} 胜率={(ev.ret > 0).mean()*100:3.0f}% 品种正={pos}/{tot} "
          f"剔20后总={ex20_sum*100:+.0f}pp {'★' if gates else ' '}")
    print(f"      逐年: " + " ".join(f"{y}:{v*100:+.3f}%" for y, v in by.items())
          + f" | 事件日={len(per_day)} 正年={int((by > 0).sum())}/{len(by)}")
    return {"name": name, "n": len(ev), "days": len(per_day), "mean": ev.ret.mean(),
            "td": td, "breadth": breadth, "ex20_sum": ex20_sum, "years_pos": years_pos,
            "pass": gates}


def xs(score: pd.DataFrame, long_high: bool = True, hold: int = 6, freq: str = "daily",
       min_n: int = 6, n_leg: int = 2, cost: float = COST_XS, name: str = ""):
    """横截面多空：每日 00:00 或周一 00:00 K 收盘信号，下一根开盘进，hold 根后出。"""
    fwd = FWD[hold]
    rows = []
    for i, dt in enumerate(GRID):
        if dt < START or dt.second != 0:
            continue
        if freq == "weekly" and not (dt.day_of_week == 0 and dt.hour == 0):
            continue
        if freq == "daily" and dt.hour != 0:
            continue
        if i + 1 + hold >= len(GRID) or GRID.iloc[i + 1 + hold] >= SPLIT:
            continue
        s = score.iloc[i].dropna()
        f = fwd.iloc[i]
        s = s[f.reindex(s.index).notna()]
        if len(s) < min_n:
            continue
        order = s.sort_values()
        lo = order.index[:n_leg]
        hi = order.index[-n_leg:]
        lr, hr = f[lo].mean(), f[hi].mean()
        spread = (hr - lr) if long_high else (lr - hr)
        rows.append((dt, spread - cost, hr if long_high else lr,
                     lr if long_high else hr, len(s)))
    return pd.DataFrame(rows, columns=["date", "spread", "leg_long", "leg_short", "n"])


def xrep(name: str, df: pd.DataFrame, unit: str = "日"):
    if df is None or df.empty:
        print(f"  {name:44s} 样本不足")
        return None
    s = df["spread"]
    n = len(df)
    t = tstat(s)
    k = max(1, int(n * 0.05))
    ex = s.sort_values(ascending=False).iloc[k:].mean()
    by = df.groupby(df.date.dt.year)["spread"].mean()
    years_pos = bool((by > 0).all()) if len(by) else False
    gates = (n >= 60 and s.mean() >= 0.005 and t >= 2.0 and ex > 0 and years_pos)
    print(f"  {name:44s} {unit}={n:3d} 均值={s.mean()*100:+.3f}% "
          f"t={t:+.2f} 胜率={(s > 0).mean()*100:3.0f}% 剔最好5%={ex*100:+.3f}% "
          f"多腿={df.leg_long.mean()*100:+.3f}% 空腿={df.leg_short.mean()*100:+.3f}% "
          f"{'★' if gates else ' '}")
    print("      逐年: " + " ".join(f"{y}:{v*100:+.3f}%" for y, v in by.items())
          + f" | 正年={int((by > 0).sum())}/{len(by)}")
    return {"name": name, "n": n, "mean": s.mean(), "t": t, "ex": ex,
            "years_pos": years_pos, "pass": gates}


def masks_and_sides(pair: str, low_col: str, high_col: str, side_low: float, side_high: float):
    d = P[pair]
    ml = d[low_col]
    mh = d[high_col]
    return ml, mh, side_low, side_high


def split_side_events(fn_low, fn_high, side_low: float, side_high: float, hold: int):
    """把「低分位事件 + 高分位事件」合并成一次非重叠事件流。"""
    masks, sides = {}, {}
    for p, d in P.items():
        ml = fn_low(d).fillna(False)
        mh = fn_high(d).fillna(False)
        m = ml | mh
        s = pd.Series(np.nan, index=d.index)
        s[ml] = side_low
        s[mh] = side_high
        # 极端同时触发（几乎不可能）时优先 low
        masks[p] = m
        sides[p] = s
    return events(masks, sides, hold)


def main():
    enable_utf8_console()
    print(f"池: {len(P)} 品种 ({', '.join(P)}) | 区间 {GRID.iloc[0]} → {GRID.iloc[-1]} | TEST {START.date()} → {SPLIT.date()}")
    print("覆盖率: " + " ".join(
        f"{p}:spot{d.loc[d.index < SPLIT, 's_close'].notna().mean()*100:.0f}%/tk{d.loc[d.index < SPLIT, 'taker_ls'].notna().mean()*100:.0f}%"
        for p, d in P.items()))

    print("\n" + "=" * 88)
    print("[S1] SPOT TAKER EXHAUSTION（24h 现货主动买占比极低多 / 极高空，持 24h）")
    ev = split_side_events(
        lambda d: d["tb24"] <= d["tb_p5"],
        lambda d: d["tb24"] >= d["tb_p95"],
        1.0, -1.0, 6)
    erep("S1 24h 持 24h", ev)

    print("\n" + "=" * 88)
    print("[S2] SPOT TAKER CONTINUATION（同 S1 信号，低空 / 高多，持 24h）")
    ev = split_side_events(
        lambda d: d["tb24"] <= d["tb_p5"],
        lambda d: d["tb24"] >= d["tb_p95"],
        -1.0, 1.0, 6)
    erep("S2 24h 持 24h", ev)

    print("\n" + "=" * 88)
    print("[S3] SPOT vs PERP TAKER DIVERGENCE（z差极端高多 / 低空，持 24h）")
    ev = split_side_events(
        lambda d: d["div_tb"] <= d["div_p5"],
        lambda d: d["div_tb"] >= d["div_p95"],
        -1.0, 1.0, 6)
    erep("S3 z差 持 24h", ev)

    print("\n" + "=" * 88)
    print("[S4] WEEKLY XS SPOT TAKER FLOW CHANGE（tb7 - 180d 均值，高2多/低2空，持 7d）")
    for p in P:
        P[p]["s4"] = P[p]["tb7"] - P[p]["tb7_prev"]
    S4 = pd.DataFrame({p: d["s4"] for p, d in P.items()}, index=GRID)
    xrep("S4 周频横截面", xs(S4, True, 42, "weekly", 6, 2, COST_XS), "周")

    print("\n" + "=" * 88)
    print("[S5] WEEKLY XS SPOT VOLUME SHARE CHANGE（share7 - 180d 均值，高2多/低2空，持 7d）")
    for p in P:
        P[p]["s5"] = P[p]["spot_share7"] - P[p]["share7_prev"]
    S5 = pd.DataFrame({p: d["s5"] for p, d in P.items()}, index=GRID)
    xrep("S5 周频横截面", xs(S5, True, 42, "weekly", 6, 2, COST_XS), "周")

    print("\n" + "=" * 88)
    print("[S6] SPOT VOLUME CLIMAX REVERSAL（24h 现货额≥p95 且 |24h收益|≥5%，反向，持 24h）")
    masks = {}
    sides = {}
    for p, d in P.items():
        m = ((d["s_qv24"] >= d["qv_p95"]) & (d["sret24"].abs() >= 0.05)).fillna(False)
        masks[p] = m
        sides[p] = -np.sign(d["sret24"])
    erep("S6 反向 持 24h", events(masks, sides, 6))

    print("\n" + "=" * 88)
    print("[S7] SPOT 4H VOLUME SPIKE CONTINUATION（单根现货额≥p99，顺 4h 收益方向）")
    masks = {}
    sides = {}
    for p, d in P.items():
        m = (d["s_qv"] >= d["qv_bar_p99"]).fillna(False)
        masks[p] = m
        sides[p] = np.sign(d["sret4"])
    erep("S7 主：持 24h", events(masks, sides, 6))
    erep("S7 敏感性：持 12h", events(masks, sides, 3))

    print("\n" + "=" * 88)
    print("[S8] DAILY XS SPOT TAKER BUY SHARE（tb24 横截面，高2多/低2空，持 24h）")
    S8 = pd.DataFrame({p: d["tb24"] for p, d in P.items()}, index=GRID)
    xrep("S8 日频横截面", xs(S8, True, 6, "daily", 6, 2, COST_XS), "日")

    print("\n" + "=" * 88)
    print("[S9] DAILY XS SPOT VOLUME SHARE（spot_share24 横截面，高2多/低2空，持 24h）")
    S9 = pd.DataFrame({p: d["spot_share24"] for p, d in P.items()}, index=GRID)
    xrep("S9 日频横截面", xs(S9, True, 6, "daily", 6, 2, COST_XS), "日")

    print("\n" + "=" * 88)
    print("[S10] WEEKLY XS SPOT VOLUME SHARE LEVEL（spot_share7 水平，高2多/低2空，持 7d）")
    S10 = pd.DataFrame({p: d["spot_share7"] for p, d in P.items()}, index=GRID)
    xrep("S10 周频横截面", xs(S10, True, 42, "weekly", 6, 2, COST_XS), "周")


if __name__ == "__main__":
    main()
