"""美股合约策略研究：Binance USDT-M TradFi 美股永续 10 假设筛查（2026-12-23，探索性）。

背景（2026-12-23 用户主线：TOP10 币 + 美股合约，垃圾币不再投入时间）：
Binance 于 2026 年起上线 TradFi 美股永续（underlyingType=EQUITY，USDT 保证金），
本脚本用其 1h K 线（现货式 24/7 交易，但成交量集中在美股时段）做第一轮系统筛查。
数据：user_data/data/external/equity/{SYM}-1h.feather（fetch_equity_klines.py 抓取，
2026-01→2026-12-22 UTC）。样本不足 1 年，全部结果均为**探索性**，不能等同于旧
20220101–20240828 TEST/VAL 纪律下的正式证据；不写 VAL 台账、不改任何在用策略。

研究设计（先写后跑）
- 宇宙：2026-05-18 及之前上线的 42 个 USDT 美股/ETF 永续（避免样本中途新增造成的
  成分漂移；含 TSLA/NVDA/AAPL/MSFT/AMZN/META/GOOGL/AVGO/AMD/TSM/QQQ/SPY 等）。
- 时间：数据截至 2026-12-22 23:00 UTC（完整日）；美股交易时段用 America/New_York
  本地时间并剔除联邦假日。1h bar 只能对齐整点，故用 **10:00–16:00 ET** 作为
  「美股时段」代理（10:00 ET 开盘、16:00 ET 收盘；覆盖成交量最高的开盘 1-2 小时），
  信号/入场/出场都在 1h bar 开盘价；跨日/隔夜用 prev 16:00 ET → next 10:00 ET。
- 成本：单腿事件往返 0.1%，横截面多空两腿合计 0.2%（保守，未计滑点/资金费）。
- 口径：事件以「按日聚类 t」为主（横截面同日相关）；横截面按周/日 spread 的
  时间序列 t。所有假设预先固定参数，不挑格。
- 晋级参考线（仅作筛查，样本短只能当线索）：
  事件类：n≥300、日数≥60、净均值≥+0.10%/笔、t日≥2.0、品种正≥60%、剔最好 5% 仍>0、
          前后半段（2026-09-15 切分）均正；
  横截面周频：周数≥20、净均值≥+0.30%/周、t≥2.0、剔最好 5% 仍>0、前后半段均正；
  横截面日频：日数≥60、净均值≥+0.05%/日、t≥2.0、剔最好 5% 仍>0、前后半段均正。

10 个假设（全部先写后跑）
  E1  OPEN-MOM    美股开盘首小时（10-11 ET）方向 → 11-16 ET 同向延续
  E2  GAP-CONT    隔夜跳空 |gap|≥2% → 当日 10-16 ET 顺跳空方向
  E3  OVERNIGHT   隔夜多头：每日 16:00 ET → 次日 10:00 ET 买入持有（扣往返）
  E4  WKND-REV    周末收益横截面：周一开盘做空周末涨多/做多跌多，持到周一收盘
  E5  XS-1W-REV   周频横截面：过去 1 周跌多/涨多 → 下周多空反转
  E6  XS-1M-MOM   周频横截面：过去 4 周动量高→多、低→空
  E7  XS-LOWVOL   周频横截面：过去 20 日波动率低→多、高→空
  E8  XS-TAKER    周频横截面：过去 5 日主动买占比高→多、低→空
  E9  LASTHR-ON   收盘前 1 小时（15-16 ET）收益横截面高→多/低→空，持隔夜到次日 10 ET
  E10 OPEN-VBREAK 开盘首小时相对成交量≥2×20 日同小时中位且 |收益|≥1% → 顺向持有 11-16 ET

用法：.venv/Scripts/python.exe user_data/scripts/equity_round10.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from pandas.tseries.holiday import USFederalHolidayCalendar

sys.path.insert(0, str(Path(__file__).resolve().parent))
from research_lib import enable_utf8_console  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent.parent
EQ = ROOT / "user_data" / "data" / "external" / "equity"
START_U = pd.Timestamp("2026-05-18", tz="UTC")
UNIVERSE_CUT = pd.Timestamp("2026-05-19", tz="UTC")  # 含 5-18 上线品种
END_U = pd.Timestamp("2026-12-22 23:00", tz="UTC")
SPLIT_SAMPLE = pd.Timestamp("2026-09-15")
COST_1 = 0.001
COST_XS = 0.002


def tstat(s):
    s = pd.Series(s).replace([np.inf, -np.inf], np.nan).dropna()
    if len(s) < 2 or s.std(ddof=1) == 0:
        return float("nan")
    return float(s.mean() / s.std(ddof=1) * np.sqrt(len(s)))


def load_universe():
    meta = json.loads((EQ / "meta.json").read_text(encoding="utf-8"))
    cut = int(UNIVERSE_CUT.timestamp() * 1000)
    sel = [m for m in meta if m["onboardDate"] <= cut]
    return sel


def build_symbol(sym: str):
    d = pd.read_feather(EQ / f"{sym}-1h.feather")
    d = d[(d["date"] <= END_U) & (d["date"] >= pd.Timestamp("2026-01-01", tz="UTC"))]
    d = d.set_index("date").sort_index()
    loc = d.index.tz_convert("America/New_York")
    d["ld"] = loc.date
    d["lh"] = loc.hour
    d["lmin"] = loc.minute
    d = d[d["lmin"] == 0]
    # 10:00 / 11:00 / 15:00 / 16:00 ET 的 bar 开盘价（16:00 开盘 = 收盘价）
    op = d[d["lh"].isin([10, 11, 13, 14, 15, 16])].pivot_table(
        index="ld", columns="lh", values="open", aggfunc="first")
    op = op.rename(columns={10: "open10", 11: "open11", 13: "open13",
                            14: "open14", 15: "open15", 16: "open16"})
    qv = d[d["lh"] == 10].groupby("ld")["quote_volume"].first().rename("qv10")
    tb = d.groupby("ld")["taker_buy_quote"].sum() / d.groupby("ld")["quote_volume"].sum()
    tb = tb.rename("tb_daily")
    p = op.join(qv).join(tb)
    p.index = pd.to_datetime(p.index)
    return p


def trading_days(start, end):
    cow = pd.bdate_range(start, end)
    hol = USFederalHolidayCalendar().holidays(start=start, end=end)
    return cow[~cow.isin(hol)]


def main():
    enable_utf8_console()
    sel = load_universe()
    syms = [m["base"] for m in sel]
    print(f"宇宙: {len(syms)} 个美股/ETF 永续（onboard ≤ 2026-05-18）: {', '.join(syms)}")
    tdays = trading_days(pd.Timestamp("2026-01-02"), pd.Timestamp("2026-12-22"))
    eval_days = tdays[(tdays >= pd.Timestamp("2026-05-18"))]

    daily = {}
    for m in sel:
        p = build_symbol(m["symbol"])
        p = p.reindex(tdays)
        p["open_h"] = p["open11"] / p["open10"] - 1
        p["rest"] = p["open16"] / p["open11"] - 1
        p["sess"] = p["open16"] / p["open10"] - 1
        p["last_h"] = p["open16"] / p["open15"] - 1
        p["overnight"] = p["open10"] / p["open16"].shift(1) - 1
        p["overnight_next"] = p["open10"].shift(-1) / p["open16"] - 1
        p["c2c"] = p["open16"] / p["open16"].shift(1) - 1
        p["vol20"] = p["c2c"].rolling(20).std()
        p["tb5"] = p["tb_daily"].rolling(5).mean()
        p["qv10_med20"] = p["qv10"].rolling(20, min_periods=10).median().shift(1)
        daily[m["base"]] = p

    # ---------- 预注册统计工具 ----------
    def erep(name, ev):
        if ev is None or ev.empty:
            print(f"  {name:22s} 0 笔")
            return
        ev = ev.dropna(subset=["ret"])
        if ev.empty:
            print(f"  {name:22s} 0 笔")
            return
        per_day = ev.groupby("date")["ret"].mean()
        td = tstat(per_day)
        pp = ev.groupby("pair")["ret"].agg(["mean", "count"])
        qual = pp[pp["count"] >= 10]
        breadth = float((qual["mean"] > 0).mean()) if len(qual) else float("nan")
        ex = ev.sort_values("ret", ascending=False)
        ex5 = ex["ret"].iloc[max(1, int(len(ex) * 0.05)):].mean()
        h1 = ev.loc[ev["date"] < SPLIT_SAMPLE, "ret"].mean()
        h2 = ev.loc[ev["date"] >= SPLIT_SAMPLE, "ret"].mean()
        ok = (len(ev) >= 300 and len(per_day) >= 60 and ev["ret"].mean() >= 0.001
              and td >= 2.0 and breadth >= 0.60 and ex5 > 0 and h1 > 0 and h2 > 0)
        print(f"  {name:22s} 笔={len(ev):5d} 日={len(per_day):3d} 净均={ev.ret.mean()*100:+.3f}% "
              f"t日={td:+.2f} 胜率={(ev.ret>0).mean()*100:3.0f}% 品种正={breadth*100:3.0f}% "
              f"剔5%={ex5*100:+.3f}% 前半={h1*100:+.3f}% 后半={h2*100:+.3f}% {'★' if ok else ' '}")

    def xrep(name, dfx, unit, gate_mean, min_obs):
        s = dfx["spread"].dropna()
        if len(s) == 0:
            print(f"  {name:22s} 0 观察")
            return
        t = tstat(s)
        ex = s.sort_values(ascending=False)
        ex5 = ex.iloc[max(1, int(len(ex) * 0.05)):].mean()
        h1 = dfx.loc[dfx["date"] < SPLIT_SAMPLE, "spread"].mean()
        h2 = dfx.loc[dfx["date"] >= SPLIT_SAMPLE, "spread"].mean()
        legs = ""
        if "leg_long" in dfx:
            legs = (f" 多腿={dfx.leg_long.mean()*100:+.3f}% "
                    f"空腿={dfx.leg_short.mean()*100:+.3f}%")
        ok = (len(s) >= min_obs and s.mean() >= gate_mean and t >= 2.0
              and ex5 > 0 and h1 > 0 and h2 > 0)
        print(f"  {name:22s} {unit}={len(s):3d} 净均={s.mean()*100:+.3f}% t={t:+.2f} "
              f"胜率={(s>0).mean()*100:3.0f}% 剔5%={ex5*100:+.3f}% "
              f"前半={h1*100:+.3f}% 后半={h2*100:+.3f}%{legs} {'★' if ok else ' '}")

    def panel(col):
        return pd.DataFrame({p: daily[p][col] for p in syms}, index=tdays)

    OPENH, REST, SESS = panel("open_h"), panel("rest"), panel("sess")
    LASTH, ON = panel("last_h"), panel("overnight")
    ONNEXT, OV20 = panel("overnight_next"), panel("vol20")
    QV10, QVMED = panel("qv10"), panel("qv10_med20")
    OPEN16, OPEN10, CLOSE16 = panel("open16"), panel("open10"), panel("open16")

    print("\n" + "=" * 96)
    print("[E1] OPEN-MOM：开盘首小时方向 → 11-16 ET 同向")
    ev = []
    for p in syms:
        x = daily[p].reindex(eval_days)
        m = x["open_h"].notna() & (x["open_h"] != 0) & x["rest"].notna()
        for dt, r in x.loc[m, ["open_h", "rest"]].iterrows():
            ev.append((dt, p, float(np.sign(r["open_h"]) * r["rest"] - COST_1)))
    erep("E1 OPEN-MOM", pd.DataFrame(ev, columns=["date", "pair", "ret"]))

    print("\n" + "=" * 96)
    print("[E2] GAP-CONT：隔夜 |gap|≥2% → 当日 10-16 ET 顺向")
    ev = []
    for p in syms:
        x = daily[p].reindex(eval_days)
        m = x["overnight"].notna() & (x["overnight"].abs() >= 0.02) & x["sess"].notna()
        for dt, r in x.loc[m, ["overnight", "sess"]].iterrows():
            ev.append((dt, p, float(np.sign(r["overnight"]) * r["sess"] - COST_1)))
    erep("E2 GAP-CONT", pd.DataFrame(ev, columns=["date", "pair", "ret"]))

    print("\n" + "=" * 96)
    print("[E3] OVERNIGHT：16:00 ET → 次日 10:00 ET 隔夜多头（单腿扣 0.1%）")
    ev = []
    for p in syms:
        x = daily[p].reindex(eval_days)
        m = x["overnight"].notna()
        for dt, r in x.loc[m, ["overnight"]].iterrows():
            ev.append((dt, p, float(r["overnight"] - COST_1)))
    erep("E3 OVERNIGHT", pd.DataFrame(ev, columns=["date", "pair", "ret"]))

    print("\n" + "=" * 96)
    print("[E4] WKND-REV：周一开盘横截面周末收益反转，持周一 10-16 ET")
    rows = []
    for dt in eval_days:
        if dt.weekday() != 0:
            continue
        s = ON.loc[dt].dropna()
        f = SESS.loc[dt]
        s, f = s.align(f, join="inner")
        if len(s) < 10:
            continue
        n = max(1, int(len(s) * 0.2))
        order = s.sort_values()
        lo, hi = order.index[:n], order.index[-n:]
        # 反转：周末跌多→多，涨多→空
        rows.append((dt, f[lo].mean() - f[hi].mean() - COST_XS,
                     f[lo].mean(), f[hi].mean()))
    xrep("E4 WKND-REV", pd.DataFrame(rows, columns=["date", "spread", "leg_long", "leg_short"]),
         "周一", 0.001, 20)

    # ---------- 周频横截面 ----------
    print("\n" + "=" * 96)
    print("[E5-E8] 周频横截面（周开盘 10 ET 进 → 周收盘 16 ET 出；信号用上周五及之前数据）")
    wopen, wclose, wret5, wret20, wvol, wtb = {}, {}, {}, {}, {}, {}
    for p in syms:
        x = daily[p]
        idx = pd.Series(x.index, index=x.index)
        wk = idx - pd.to_timedelta(idx.dt.day_of_week, unit="D")
        x = x.assign(week=wk)
        g = x.groupby("week")
        # 只保留含周一开盘与周五收盘的完整周
        wd = g["open10"].apply(lambda s: s.notna().sum())
        g2 = g.agg(first_day=("open10", lambda s: s.index[0] if len(s) else pd.NaT),
                   open10_w=("open10", "first"), close16_w=("open16", "last"),
                   vol_last=("vol20", "last"), tb5_last=("tb5", "last"))
        g2["first_wd"] = pd.to_datetime(g2["first_day"]).dt.day_of_week
        # 用每周最后一个交易日判断周五（weekday=4）
        last_idx = g.apply(lambda d: d.index[-1].weekday() if len(d) else np.nan)
        g2["last_wd"] = last_idx.reindex(g2.index)
        g2 = g2[(g2["first_wd"] == 0) & (g2["last_wd"] == 4)]
        wopen[p] = g2["open10_w"]
        wclose[p] = g2["close16_w"]
        wret5[p] = g2["close16_w"].shift(1) / g2["close16_w"].shift(2) - 1
        wret20[p] = g2["close16_w"].shift(1) / g2["close16_w"].shift(5) - 1
        wvol[p] = g2["vol_last"].shift(1)
        wtb[p] = g2["tb5_last"].shift(1)
    WO = pd.DataFrame(wopen).sort_index()
    WC = pd.DataFrame(wclose).sort_index()
    FWDW = WC / WO - 1
    weeks = FWDW.index[(FWDW.index >= pd.Timestamp("2026-05-18")) &
                       (FWDW.index + pd.Timedelta(days=4) <= pd.Timestamp("2026-12-22"))]

    def xsw(score_df, long_high, name):
        rows = []
        for w in weeks:
            if w not in score_df.index or w not in FWDW.index:
                continue
            s = score_df.loc[w].dropna()
            f = FWDW.loc[w]
            s, f = s.align(f, join="inner")
            if len(s) < 10:
                continue
            n = max(1, int(len(s) * 0.2))
            order = s.sort_values()
            lo, hi = order.index[:n], order.index[-n:]
            lr, hr = f[lo].mean(), f[hi].mean()
            spread = (hr - lr) if long_high else (lr - hr)
            rows.append((w, spread - COST_XS, hr if long_high else lr,
                         lr if long_high else hr, len(s)))
        xrep(name, pd.DataFrame(rows, columns=["date", "spread", "leg_long", "leg_short", "n"]),
             "周", 0.003, 20)

    xsw(pd.DataFrame(wret5), False, "E5 XS-1W-REV")
    xsw(pd.DataFrame(wret20), True, "E6 XS-1M-MOM")
    xsw(pd.DataFrame(wvol), False, "E7 XS-LOWVOL")
    xsw(pd.DataFrame(wtb), True, "E8 XS-TAKER")

    print("\n" + "=" * 96)
    print("[E9] LASTHR-ON：收盘前 1h 收益横截面，高多/低空，持 16:00 ET → 次日 10:00 ET")
    rows = []
    for dt in eval_days:
        s = LASTH.loc[dt].dropna()
        f = ONNEXT.loc[dt]
        s, f = s.align(f, join="inner")
        if len(s) < 10:
            continue
        n = max(1, int(len(s) * 0.2))
        order = s.sort_values()
        lo, hi = order.index[:n], order.index[-n:]
        rows.append((dt, f[hi].mean() - f[lo].mean() - COST_XS,
                     f[hi].mean(), f[lo].mean(), len(s)))
    xrep("E9 LASTHR-ON", pd.DataFrame(rows, columns=["date", "spread", "leg_long", "leg_short", "n"]),
         "日", 0.0005, 60)

    print("\n" + "=" * 96)
    print("[E10] OPEN-VBREAK：开盘首小时量≥2×20日同小时中位 且 |收益|≥1% → 顺向持有 11-16 ET")
    ev = []
    for p in syms:
        x = daily[p].reindex(eval_days)
        m = (x["qv10"] >= 2.0 * x["qv10_med20"]) & (x["open_h"].abs() >= 0.01) & x["rest"].notna()
        for dt, r in x.loc[m, ["open_h", "rest"]].iterrows():
            ev.append((dt, p, float(np.sign(r["open_h"]) * r["rest"] - COST_1)))
    erep("E10 OPEN-VBREAK", pd.DataFrame(ev, columns=["date", "pair", "ret"]))


if __name__ == "__main__":
    main()
