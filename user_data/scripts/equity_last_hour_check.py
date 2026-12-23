"""E9 收盘前 1h → 隔夜反转的稳健性核查（2026-12-23，探索性，样本仅 7 个月）。

主筛查 equity_round10.py 预注册 E9 为「收盘前 1h 强 → 隔夜延续」，结果显著为负
（42 品种、149 日、t=-3.00）→ 反向（收盘前 1h 强 → 隔夜空 / 弱 → 隔夜多）看起来很强。
本脚本只做稳健性体检，不改变预注册结论、不碰 VAL、不写台账：
  - 分位数单调性、分月/前半后半、Sharpe/DD、剔除最好 5% 天
  - 换手成本阶梯 0 / 0.1 / 0.2 / 0.3 / 0.5%
  - 流动性子集（按成交额 top10/top15/top20 与纯股票剔除 ETF）
  - 逐品种剔除与贡献、单品种集中度
  - 市场 beta 分解（对等权隔夜收益回归）
  - 邻域：最后 1h / 2h / 3h / 全日段 / 首小时 的横截面反转
用法：.venv/Scripts/python.exe user_data/scripts/equity_last_hour_check.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from equity_round10 import (  # noqa: E402
    COST_XS, enable_utf8_console, load_universe, build_symbol, trading_days,
)

ETFS = {"EWY", "EWJ", "QQQ", "SPY", "SOXL"}


def stats(s: pd.Series):
    s = s.dropna()
    mu, sd = s.mean(), s.std(ddof=1)
    t = mu / sd * np.sqrt(len(s)) if sd > 0 else np.nan
    eq = (1 + s).cumprod()
    dd = (eq / eq.cummax() - 1).min()
    ex = s.sort_values(ascending=False).iloc[max(1, int(len(s) * .05)):].mean()
    return mu, t, (s > 0).mean(), s.mean() / sd * np.sqrt(252) if sd > 0 else np.nan, dd, ex


def xs_spread(score: pd.DataFrame, fwd: pd.DataFrame, days, syms_sub, long_low=True,
              cost=COST_XS):
    rows = []
    for dt in days:
        if dt not in score.index or dt not in fwd.index:
            continue
        s = score.loc[dt, syms_sub].dropna()
        f = fwd.loc[dt, syms_sub]
        s, f = s.align(f, join="inner")
        f = f.dropna()
        s = s.reindex(f.index)
        if len(s) < 8:
            continue
        n = max(1, int(len(s) * 0.2))
        order = s.sort_values()
        lo, hi = order.index[:n], order.index[-n:]
        lr, hr = f[lo].mean(), f[hi].mean()
        spread = (lr - hr) if long_low else (hr - lr)
        rows.append((dt, spread - cost, lr, hr, n))
    return pd.DataFrame(rows, columns=["date", "spread", "leg_low", "leg_high", "n"])


def main():
    enable_utf8_console()
    sel = load_universe()
    syms = [m["base"] for m in sel]
    tdays = trading_days(pd.Timestamp("2026-01-02"), pd.Timestamp("2026-12-22"))
    eval_days = tdays[tdays >= pd.Timestamp("2026-05-18")]
    cols = {}
    for m in sel:
        p = build_symbol(m["symbol"]).reindex(tdays)
        cols[m["base"]] = p
    O = {k: pd.DataFrame({p: cols[p][k] for p in syms}, index=tdays)
         for k in ("open10", "open11", "open13", "open14", "open15", "open16", "qv10")}
    ONNEXT = O["open10"].shift(-1) / O["open16"] - 1
    SCORES = {
        "last1h 15-16": O["open16"] / O["open15"] - 1,
        "last2h 14-16": O["open16"] / O["open14"] - 1,
        "last3h 13-16": O["open16"] / O["open13"] - 1,
        "sess 10-16": O["open16"] / O["open10"] - 1,
        "first1h 10-11": O["open11"] / O["open10"] - 1,
    }
    days = eval_days

    print(f"宇宙 {len(syms)} | eval_days {len(days)} | {syms}")
    print("\n== 1) 主口径：last1h 反转（多头=last1h 最低 20%，空头=最高 20%，扣 0.2%） ==")
    main = xs_spread(SCORES["last1h 15-16"], ONNEXT, days, syms, True, COST_XS)
    mu, t, win, sharpe, dd, ex = stats(main["spread"])
    print(f"日数={len(main)} 净均={mu*100:+.3f}% t={t:+.2f} 胜率={win*100:.0f}% "
          f"Sharpe(年化)={sharpe:+.2f} 最大回撤(累计spread)={dd*100:+.1f}% 剔最好5%={ex*100:+.3f}%")
    for h, lab in [((main.date < "2026-09-15"), "前半"), ((main.date >= "2026-09-15"), "后半")]:
        x = main.loc[h, "spread"]
        print(f"  {lab}: n={len(x)} 均={x.mean()*100:+.3f}% t={x.mean()/x.std(ddof=1)*np.sqrt(len(x)):+.2f}")
    print("  分月:")
    for ym, g in main.groupby(main.date.dt.strftime("%Y-%m")):
        print(f"    {ym}: n={len(g)} 均={g.spread.mean()*100:+.3f}%")
    print("  分星期:")
    for wd, g in main.groupby(main.date.dt.day_of_week):
        print(f"    {wd}: n={len(g)} 均={g.spread.mean()*100:+.3f}%")

    print("\n== 2) 分位数单调性（全宇宙每日 last1h 五分位 → 次日隔夜收益均值，毛） ==")
    qmeans = {q: [] for q in range(1, 6)}
    for dt in days:
        if dt not in SCORES["last1h 15-16"].index or dt not in ONNEXT.index:
            continue
        s = SCORES["last1h 15-16"].loc[dt].dropna()
        f = ONNEXT.loc[dt]
        s, f = s.align(f, join="inner")
        if len(s) < 10:
            continue
        q = pd.qcut(s.rank(method="first"), 5, labels=False) + 1
        for k in range(1, 6):
            qmeans[k].append(f[q == k].mean())
    for k in range(1, 6):
        arr = pd.Series(qmeans[k])
        print(f"  Q{k}: 均={arr.mean()*100:+.3f}% t={arr.mean()/arr.std(ddof=1)*np.sqrt(len(arr)):+.2f}")

    print("\n== 3) 成本阶梯（两腿合计，spread 毛均值 = %.3f%%） ==" % (main["leg_low"].mean() * 100 - main["leg_high"].mean() * 100))
    gross = main["leg_low"] - main["leg_high"]
    for c in (0.0, 0.001, 0.002, 0.003, 0.005):
        print(f"  cost={c*100:.1f}%: 净均={(gross.mean()-c)*100:+.3f}%/日 "
              f"t={(gross.mean()-c)/gross.std(ddof=1)*np.sqrt(len(gross)):+.2f}")

    print("\n== 4) 流动性子集 & 剔除 ETF ==")
    qv_tot = O["qv10"].loc[eval_days].sum().sort_values(ascending=False)
    print("  成交额 top15:", ", ".join(qv_tot.index[:15]))
    subsets = {"all42": syms}
    for n in (10, 15, 20, 30):
        subsets[f"top{n}qv"] = list(qv_tot.index[:n])
    pure = [p for p in syms if p not in ETFS]
    subsets["pure_stock37"] = pure
    for name, sub in subsets.items():
        df = xs_spread(SCORES["last1h 15-16"], ONNEXT, days, sub, True, COST_XS)
        mu, t, win, sharpe, dd, ex = stats(df["spread"])
        print(f"  {name:16s} n={len(df):3d} 净均={mu*100:+.3f}% t={t:+.2f} 胜率={win*100:.0f}% "
              f"Sharpe={sharpe:+.2f} 剔5%={ex*100:+.3f}%")

    print("\n== 5) 逐品种剔除（all42，扣0.2%） ==")
    res = []
    for drop in syms:
        sub = [p for p in syms if p != drop]
        df = xs_spread(SCORES["last1h 15-16"], ONNEXT, days, sub, True, COST_XS)
        res.append((drop, df.spread.mean() * 100, df.spread.mean() / df.spread.std(ddof=1) * np.sqrt(len(df))))
    rdf = pd.DataFrame(res, columns=["drop", "mean", "t"]).sort_values("mean")
    print("  剔除后最差 5 个品种:", rdf.head(5).to_dict("records"))
    # 品种贡献：出现在 low/high 时的次日隔夜平均收益（毛）
    contrib = []
    n = max(1, int(len(syms) * 0.2))
    for p in syms:
        lo_rets, hi_rets, cnt = [], [], 0
        for dt in days:
            s = SCORES["last1h 15-16"].loc[dt].dropna()
            f = ONNEXT.loc[dt].dropna()
            s, f = s.align(f, join="inner")
            if len(s) < 8 or p not in s.index:
                continue
            order = s.sort_values()
            lo, hi = set(order.index[:n]), set(order.index[-n:])
            if p in lo:
                lo_rets.append(f[p]); cnt += 1
            elif p in hi:
                hi_rets.append(f[p]); cnt += 1
        if cnt:
            lr = np.mean(lo_rets) if lo_rets else np.nan
            hr = np.mean(hi_rets) if hi_rets else np.nan
            contrib.append((p, len(lo_rets), len(hi_rets),
                            np.nanmean([lr, -hr])))
    cdf = pd.DataFrame(contrib, columns=["sym", "n_low", "n_high", "avg_leg_ret"]).sort_values("avg_leg_ret", ascending=False)
    print("  品种贡献 top5:", cdf.head(5).round(4).to_dict("records"))
    print("  品种贡献 bottom5:", cdf.tail(5).round(4).to_dict("records"))

    print("\n== 6) 市场 beta 分解（spread 对等权隔夜收益 EW 回归） ==")
    ew = ONNEXT.loc[days].mean(axis=1)
    x = main.set_index("date")["spread"].reindex(ew.index)
    m = pd.DataFrame({"y": x, "m": ew}).dropna()
    beta, alpha = np.polyfit(m["m"], m["y"], 1)
    resid = m["y"] - (alpha + beta * m["m"])
    se = resid.std(ddof=1) / np.sqrt(m["m"].var(ddof=1) * len(m))
    print(f"  市场隔夜等权均={m['m'].mean()*100:+.3f}%/日 | spread 均={m['y'].mean()*100:+.3f}% "
          f"beta={beta:+.2f} alpha={alpha*100:+.3f}%/日 (t_alpha={alpha/(resid.std(ddof=1)/np.sqrt(len(m))):+.2f})")
    print(f"  spread 与 EW 市场相关={m['y'].corr(m['m']):+.2f}")

    print("\n== 7) 邻域：不同形成窗口的横截面隔夜反转（多头低分位空头高分位，扣0.2%） ==")
    for name, sc in SCORES.items():
        df = xs_spread(sc, ONNEXT, days, syms, True, COST_XS)
        mu, t, win, sharpe, dd, ex = stats(df["spread"])
        print(f"  {name:16s} n={len(df):3d} 净均={mu*100:+.3f}% t={t:+.2f} 胜率={win*100:.0f}% "
              f"Sharpe={sharpe:+.2f} 剔5%={ex*100:+.3f}%")


if __name__ == "__main__":
    main()
