"""E9 反转线索深度验证（2026-12-23，探索性，2026 单年样本）。

背景：equity_round10.py 预注册 E9（收盘前 1h 强→隔夜延续）为负，反向即
「15–16 ET 跌多 → 16:00 ET 买、次日 10:00 ET 卖；15–16 ET 涨多 → 做空」，
全宇宙 42 品种扣 0.2% 后 +0.451%/日、t +1.59，但稳健性核查显示尾部依赖、
8–9 月为负、纯股票弱、收益集中在 ETF/高波动名。本脚本从以下角度继续验证：

  V1 执行时点：16:00 入场是否可成交，延迟 1–5 小时入场 / 9、10、11 ET 出场
  V2 收益来源：16→17、17→18、18→20、20→00、00→09、09→10、10→11 分段
  V3 盘口代理：16–17 ET 与 10–11 ET 的 1h 振幅/成交额对比（收盘时点流动性）
  V4 方案稳健性：分位 10/20/25%、多空腿数、逆波动率权重、市场 beta 对冲
  V5 样本外品种：2026-05-19 后新上线的 173 个美股永续（冷却 15 个交易日后）
     与全 215 品种动态截面，作为「新品种样本外」检验
  V6 统计推断：周聚合 t、5 日移动块 bootstrap、逐日分布/回撤/月度
  V7 极端信号条件：|last1h| 分组、事件窗仅高波动日，检查是否由少数极端日驱动

用法：.venv/Scripts/python.exe user_data/scripts/equity_e9_validate.py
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
COST_XS = 0.002
START = pd.Timestamp("2026-05-18")
END = pd.Timestamp("2026-12-22")
LATE_CUT = pd.Timestamp("2026-05-19", tz="UTC")
SEASON_DAYS = 15
ETFS = {"EWY", "EWJ", "QQQ", "SPY", "SOXL"}


def tstat(s):
    s = pd.Series(s).replace([np.inf, -np.inf], np.nan).dropna()
    if len(s) < 2 or s.std(ddof=1) == 0:
        return float("nan")
    return float(s.mean() / s.std(ddof=1) * np.sqrt(len(s)))


def trading_days(start, end):
    cow = pd.bdate_range(start, end)
    hol = USFederalHolidayCalendar().holidays(start=start, end=end)
    return cow[~cow.isin(hol)]


def load_all():
    meta = json.loads((EQ / "meta.json").read_text(encoding="utf-8"))
    onboard = {m["base"]: pd.Timestamp(m["onboard_utc"]) for m in meta}
    opens, qvs = {}, {}
    for m in meta:
        base = m["base"]
        d = pd.read_feather(EQ / f"{m['symbol']}-1h.feather")
        d = d[(d["date"] >= pd.Timestamp("2026-01-01", tz="UTC")) &
              (d["date"] <= pd.Timestamp("2026-12-22 23:00", tz="UTC"))]
        loc = d["date"].dt.tz_convert("America/New_York")
        d = d.assign(ld=loc.dt.date, lh=loc.dt.hour, lm=loc.dt.minute)
        d = d[d["lm"] == 0]
        op = d.pivot_table(index="ld", columns="lh", values="open", aggfunc="first")
        qv = d.pivot_table(index="ld", columns="lh", values="quote_volume", aggfunc="first")
        op.index = pd.to_datetime(op.index)
        qv.index = pd.to_datetime(qv.index)
        opens[base] = op
        qvs[base] = qv
    return meta, onboard, opens, qvs


def open_matrix(opens, syms, dates, hour):
    cols = {}
    for p in syms:
        op = opens[p]
        cols[p] = op[hour].reindex(dates) if hour in op.columns else np.nan
    return pd.DataFrame(cols, index=dates)


def spread_day(sig_row, fwd_row, q=0.2, mode="ew"):
    s = sig_row.dropna()
    f = fwd_row.dropna()
    s, f = s.align(f, join="inner")
    if len(s) < 8:
        return None
    n = max(1, int(len(s) * q))
    order = s.sort_values()
    lo, hi = order.index[:n], order.index[-n:]
    if mode == "ew":
        return f[lo].mean() - f[hi].mean(), len(lo), len(hi)
    return np.nan, len(lo), len(hi)


def stats_line(name, df, cost=COST_XS):
    x = df["spread"]
    mu, sd = x.mean(), x.std(ddof=1)
    t = tstat(x)
    eq = (1 + x).cumprod()
    dd = (eq / eq.cummax() - 1).min()
    ex = x.sort_values(ascending=False).iloc[max(1, int(len(x) * .05)):].mean()
    win = (x > 0).mean()
    print(f"  {name:30s} n={len(x):3d} 净均={mu*100:+.3f}% t={t:+.2f} 胜率={win*100:.0f}% "
          f"Sharpe={mu/sd*np.sqrt(252) if sd else np.nan:+.2f} 回撤={dd*100:+.1f}% 剔5%={ex*100:+.3f}%")
    return dict(n=len(x), mean=mu, t=t, win=win, sharpe=mu / sd * np.sqrt(252) if sd else np.nan,
                dd=dd, trim=ex)


def main():
    enable_utf8_console()
    meta, onboard, opens, qvs = load_all()
    tdays = trading_days(START, END)
    all_dates = pd.date_range("2026-01-02", "2026-12-22", freq="D")
    main_syms = sorted([b for b, ob in onboard.items() if ob <= pd.Timestamp("2026-05-18 23:59", tz="UTC")])
    print(f"全部品种 {len(meta)} | 主宇宙 42? {len(main_syms)} | 新上线(>05-19) {len(meta)-len(main_syms)}")

    # 基础面板
    O = {h: open_matrix(opens, main_syms, all_dates, h) for h in
         (9, 10, 11, 15, 16, 17, 18, 19, 20, 21, 0)}
    qv16 = open_matrix(qvs, main_syms, all_dates, 16)
    qv10 = open_matrix(qvs, main_syms, all_dates, 10)
    # 以交易日为信号日；次日 = 下一个交易日
    next_tday = {tdays[i]: tdays[i + 1] for i in range(len(tdays) - 1)}
    sig = pd.DataFrame({p: O[16].loc[tdays, p] / O[15].loc[tdays, p] - 1 for p in main_syms})
    # 主口径 forward
    fwd = pd.DataFrame(index=tdays[:-1], columns=main_syms, dtype=float)
    for p in main_syms:
        fwd[p] = [O[10].loc[next_tday[d], p] / O[16].loc[d, p] - 1 for d in tdays[:-1]]

    base = []
    for d in tdays[:-1]:
        r = spread_day(sig.loc[d], fwd.loc[d])
        if r:
            base.append((d, r[0] - COST_XS, r[0], r[1], r[2]))
    base = pd.DataFrame(base, columns=["date", "spread", "gross", "nlo", "nhi"]).set_index("date")
    print("\n== 基线（主 42 宇宙，15–16 ET 反转，16:00 进 / 次日 10:00 出，扣 0.2%） ==")
    stats_line("基线 all42", base)

    print("\n== V1 执行时点敏感性（同信号，改变入场/出场小时；扣 0.2%） ==")
    vals = {}
    for ent in (16, 17, 18, 19, 20, 21):
        for ext in (9, 10, 11):
            rows = []
            for d in tdays[:-1]:
                nd = next_tday[d]
                fv = pd.Series({p: O[ext].loc[nd, p] / O[ent].loc[d, p] - 1 for p in main_syms})
                r = spread_day(sig.loc[d], fv)
                if r:
                    rows.append((d, r[0] - COST_XS))
            df = pd.DataFrame(rows, columns=["date", "spread"])
            mu, t = df.spread.mean(), tstat(df.spread)
            vals[(ent, ext)] = (mu, t)
            if ext == 10 or ent == 16:
                print(f"  入 {ent:02d}:00 ET → 出 {ext:02d}:00 ET: 净均={mu*100:+.3f}% t={t:+.2f} n={len(df)}")
    print("  汇总矩阵(净均%, 上=入场小时, 列=出场小时 09/10/11):")
    for ent in (16, 17, 18, 19, 20, 21):
        print(f"   入 {ent:02d}: " + "  ".join(f"{vals[(ent, e)][0]*100:+.3f}% (t {vals[(ent, e)][1]:+.2f})" for e in (9, 10, 11)))

    print("\n== V2 隔夜收益分段（仅周一至周四信号；多头低20% - 空头高20%，毛均值；各段相加≈总隔夜） ==")
    for label, d in [("全部", tdays[:-1]), ("周一至周四", [d for d in tdays[:-1] if d.day_of_week < 4]),
                     ("周五", [d for d in tdays[:-1] if d.day_of_week == 4])]:
        rows = []
        for dt in d:
            s = sig.loc[dt].dropna()
            if len(s) < 8:
                continue
            n = max(1, int(len(s) * 0.2))
            o = s.sort_values(); lo, hi = o.index[:n], o.index[-n:]
            # 只用同日到次日 10 的连续日历时间（周一至四，以及周五跨周末的近似）
            if dt.day_of_week < 4:
                nd = dt + pd.Timedelta(days=1)
                pts = [(16, dt), (17, dt), (18, dt), (20, dt), (0, nd), (9, nd), (10, nd)]
                segs = [("16-17", 16, dt, 17, dt), ("17-18", 17, dt, 18, dt), ("18-20", 18, dt, 20, dt),
                        ("20-00", 20, dt, 0, nd), ("00-09", 0, nd, 9, nd), ("09-10", 9, nd, 10, nd)]
            else:
                # 周五：16-17, 17-18, 18-20, 20-周五24 → 周一09, 周一09-10（含周末）
                nd = next_tday[dt]
                segs = [("16-17", 16, dt, 17, dt), ("17-18", 17, dt, 18, dt), ("18-20", 18, dt, 20, dt),
                        ("20-周一09", 20, dt, 9, nd), ("周一09-10", 9, nd, 10, nd)]
            r = pd.Series({p: O[10].loc[next_tday[dt], p] / O[16].loc[dt, p] - 1 for p in main_syms})
            rec = {}
            for nm, h1, d1, h2, d2 in segs:
                rr = pd.Series({p: O[h2].loc[d2, p] / O[h1].loc[d1, p] - 1 for p in main_syms})
                rec[nm] = rr[lo].mean() - rr[hi].mean()
            rec["total"] = r[lo].mean() - r[hi].mean()
            rows.append(rec)
        df = pd.DataFrame(rows)
        print(f"  [{label}] n={len(df)} 各段毛均值: " + ", ".join(f"{c}={df[c].mean()*100:+.3f}%" for c in df.columns))

    print("\n== V3 盘口代理：16–17 ET vs 15–16 ET vs 10–11 ET 的 1h 振幅(high-low)/成交额（主宇宙，5–12月） ==")
    for hour, label in [(15, "15-16 ET"), (16, "16-17 ET"), (17, "17-18 ET"), (10, "10-11 ET")]:
        amps, qvs_ = [], []
        for p in main_syms:
            d = pd.read_feather(EQ / f"{p}USDT-1h.feather")
            d = d[(d["date"] >= pd.Timestamp("2026-05-18", tz="UTC"))]
            loc = d["date"].dt.tz_convert("America/New_York")
            d = d.assign(lh=loc.dt.hour, lm=loc.dt.minute)
            d = d[(d["lm"] == 0) & (d["lh"] == hour)]
            if len(d):
                amps.append(((d["high"] - d["low"]) / d["open"]).median())
                qvs_.append(d["quote_volume"].median())
        print(f"  {label}: 全宇宙中位振幅={np.median(amps)*100:.3f}% | 中位小时成交额=${np.median(qvs_):,.0f}")

    print("\n== V4 方案稳健性（主 42，扣 0.2%） ==")
    for q in (0.10, 0.15, 0.20, 0.25, 0.30):
        rows = []
        for d in tdays[:-1]:
            r = spread_day(sig.loc[d], fwd.loc[d], q=q)
            if r:
                rows.append((d, r[0] - COST_XS))
        df = pd.DataFrame(rows, columns=["date", "spread"])
        mu, t = df.spread.mean(), tstat(df.spread)
        print(f"  分位 {q*100:2.0f}%: n={len(df)} 净均={mu*100:+.3f}% t={t:+.2f} 胜率={(df.spread>0).mean()*100:.0f}% "
              f"剔5%={df.spread.sort_values(ascending=False).iloc[max(1,int(len(df)*.05)):].mean()*100:+.3f}%")
    # beta 对冲：spread 对等权隔夜收益回归后的残差 alpha（日频）
    ew = pd.Series({d: fwd.loc[d].mean() for d in base.index})
    m = pd.DataFrame({"y": base["spread"], "m": ew}).dropna()
    beta, alpha = np.polyfit(m["m"], m["y"], 1)
    resid = m["y"] - (alpha + beta * m["m"])
    print(f"  beta 回归: beta={beta:+.2f} alpha={alpha*100:+.3f}%/日 t_alpha={alpha/(resid.std(ddof=1)/np.sqrt(len(m))):+.2f} 相关={m['y'].corr(m['m']):+.2f}")
    # 逆波动率加权（用过去 20 日 close-to-close 日收益的 std，需从 opens16 算）
    c2c = pd.DataFrame({p: O[16].loc[all_dates, p].pct_change() for p in main_syms})
    vol = c2c.rolling(20, min_periods=10).std().shift(1)
    rows = []
    for d in tdays[:-1]:
        s = sig.loc[d].dropna(); f = fwd.loc[d].dropna(); s, f = s.align(f, join="inner")
        if len(s) < 8:
            continue
        v = vol.loc[d].reindex(s.index)
        ok = v.notna()
        s, f, v = s[ok], f[ok], v[ok]
        if len(s) < 8:
            continue
        n = max(1, int(len(s) * 0.2))
        o = (s / v).sort_values()  # 波动率调整后的信号排序
        lo, hi = o.index[:n], o.index[-n:]
        w_lo = (1 / v[lo]); w_lo = w_lo / w_lo.sum()
        w_hi = (1 / v[hi]); w_hi = w_hi / w_hi.sum()
        rows.append((d, (f[lo] * w_lo).sum() - (f[hi] * w_hi).sum() - COST_XS))
    df = pd.DataFrame(rows, columns=["date", "spread"])
    print(f"  逆波动率加权: n={len(df)} 净均={df.spread.mean()*100:+.3f}% t={tstat(df.spread):+.2f}")

    print("\n== V5 新上线品种样本外（2026-05-19 后上线，冷却 15 个交易日后纳入动态截面，扣 0.2%） ==")
    # 为所有 215 品种建立 open10/15/16 面板（按日期）
    sp = [b for b in onboard if b not in main_syms]
    Oall = {}
    for h in (10, 15, 16):
        cols = {}
        for b in sp:
            op = opens[b]
            cols[b] = op[h].reindex(all_dates) if h in op.columns else np.nan
        Oall[h] = pd.DataFrame(cols, index=all_dates)
    # first valid signal date per symbol
    valid = Oall[16].notna() & Oall[15].notna()
    first_valid = valid.idxmax()
    # 动态截面：对每个交易日 d，纳入 first_valid 后已过 SEASON_DAYS 个交易日且 onboard<=d 的品种
    def dynamic_spread(sym_list, start_eval, min_names=8):
        rows = []
        eval_days = [d for d in tdays[:-1] if d >= start_eval]
        for dt in eval_days:
            nd = next_tday[dt]
            act = []
            for p in sym_list:
                if p not in first_valid.index or pd.isna(first_valid[p]):
                    continue
                # 用交易日序号判断冷却
                fv = first_valid[p]
                if fv > dt:
                    continue
                elapsed = sum(1 for x in tdays if fv <= x <= dt)
                if elapsed < SEASON_DAYS:
                    continue
                if pd.isna(Oall[16].loc[dt, p]) or pd.isna(Oall[10].loc[nd, p]):
                    continue
                act.append(p)
            if len(act) < min_names:
                continue
            s = pd.Series({p: Oall[16].loc[dt, p] / Oall[15].loc[dt, p] - 1 for p in act})
            f = pd.Series({p: Oall[10].loc[nd, p] / Oall[16].loc[dt, p] - 1 for p in act})
            r = spread_day(s, f)
            if r:
                rows.append((dt, r[0] - COST_XS))
        return pd.DataFrame(rows, columns=["date", "spread"])
    for nm, syms_, st in [("仅新上线173", sp, pd.Timestamp("2026-08-01")),
                          ("新上线(自09-01)", sp, pd.Timestamp("2026-09-01")),
                          ("全215动态截面", list(onboard.keys()), pd.Timestamp("2026-06-15"))]:
        df = dynamic_spread(syms_, st)
        if len(df):
            stats_line(nm, df)
        else:
            print(f"  {nm}: 0 日满足条件")

    print("\n== V6 统计推断（主42基线） ==")
    x = base["spread"]
    # 周聚合
    wk = x.groupby(x.index.to_period("W")).mean()
    print(f"  周聚合: 周数={len(wk)} 净均={wk.mean()*100:+.3f}%/周 t={tstat(wk):+.2f} 正周={((wk>0).sum())}/{len(wk)}")
    # 移动块 bootstrap 5日块，1000次
    rng = np.random.default_rng(20261223)
    arr = x.values; L = 5; nb = len(arr) // L; reps = []
    for _ in range(1000):
        starts = rng.integers(0, len(arr) - L + 1, nb)
        samp = np.concatenate([arr[s:s + L] for s in starts])
        reps.append(samp.mean())
    q95, q05 = np.percentile(reps, [97.5, 2.5])
    print(f"  5日块bootstrap 95%CI: [{q05*100:+.3f}%, {q95*100:+.3f}%] P(mean>0)={np.mean(np.array(reps)>0):.2f}")
    # 分位/分布
    print(f"  日收益中位={x.median()*100:+.3f}% 均值={x.mean()*100:+.3f}% 标准差={x.std()*100:.2f}% "
          f"最差={x.min()*100:+.2f}% 最好={x.max()*100:+.2f}%")
    # 连续回撤天数/最长水下
    eq = (1 + x).cumprod(); under = (eq / eq.cummax() - 1)
    print(f"  累计净值={eq.iloc[-1]:.2f} 最大回撤={under.min()*100:+.1f}% 最长回撤持续={(under < 0).astype(int).groupby((under >= 0).cumsum()).sum().max()}日")

    print("\n== V7 条件/极端日敏感性（主42，扣0.2%） ==")
    # 按每日横截面 last1h 离散度(中位绝对偏差)分高低，或按当日最大|last1h|分
    rows = []
    for d in tdays[:-1]:
        s = sig.loc[d].dropna()
        if len(s) < 8:
            continue
        disp = s.abs().mean()
        f = fwd.loc[d]
        r = spread_day(s, f)
        if r:
            rows.append((d, r[0] - COST_XS, disp))
    dd = pd.DataFrame(rows, columns=["date", "spread", "disp"]).set_index("date")
    med = dd.disp.median()
    for nm, mask in [("高离散日", dd.disp >= med), ("低离散日", dd.disp < med)]:
        stats_line(nm, dd[mask])
    # 跳过最好的 10% 天 / 最好的 5 天
    for k in (5, 10, 15):
        ex = x.sort_values(ascending=False).iloc[k:]
        print(f"  剔除最好 {k:2d} 天: 净均={ex.mean()*100:+.3f}% t={tstat(ex):+.2f}")
    # 只做极端 |signal|? 这里按每个品种自身 |last1h| 是否超过阈值，重新构造组合太复杂，略
    # 月度/周内
    print("  月度:", ", ".join(f"{ym}:{g.mean()*100:+.2f}%" for ym, g in x.groupby(x.index.strftime('%Y-%m'))))
    print("  周内:", ", ".join(f"{int(wd)}:{g.mean()*100:+.2f}%" for wd, g in x.groupby(x.index.day_of_week)))
    # 分品种贡献（毛）
    contrib = {}
    for p in main_syms:
        vals = []
        for d in tdays[:-1]:
            s = sig.loc[d].dropna(); f = fwd.loc[d].dropna(); s, f = s.align(f, join="inner")
            if len(s) < 8 or p not in s.index:
                continue
            n = max(1, int(len(s) * 0.2)); o = s.sort_values()
            if p in o.index[:n]:
                vals.append(f[p])
            elif p in o.index[-n:]:
                vals.append(-f[p])
        if vals:
            contrib[p] = np.mean(vals) * 100
    cs = pd.Series(contrib).sort_values(ascending=False)
    print("  贡献前5:", ", ".join(f"{k}:{v:+.3f}%" for k, v in cs.head(5).items()))
    print("  贡献后5:", ", ".join(f"{k}:{v:+.3f}%" for k, v in cs.tail(5).items()))

    # ---------------- V8 高离散过滤（二次发现，事后假设） ----------------
    print("\n== V8 高离散过滤条件化（二次假设；高离散=当日 mean|last1h| > 过去20日中位，无前视） ==")
    def daily_spreads(sym_sub, q=0.1, ent=16, ext=10):
        rows = []
        for d in tdays[:-1]:
            nd = next_tday[d]
            s = sig.loc[d, sym_sub].dropna()
            f = pd.Series({p: O[ext].loc[nd, p] / O[ent].loc[d, p] - 1 for p in sym_sub})
            s, f = s.align(f, join="inner"); f = f.dropna(); s = s.reindex(f.index)
            if len(s) < 8:
                continue
            n = max(1, int(len(s) * q)); o = s.sort_values()
            lo, hi = o.index[:n], o.index[-n:]
            rows.append((d, f[lo].mean() - f[hi].mean() - COST_XS, s.abs().mean(),
                         s.mean(), f.mean(), f[lo].mean(), f[hi].mean()))
        return pd.DataFrame(rows, columns=["date", "spread", "disp", "ews", "ewf", "lo", "hi"]).set_index("date")

    d10 = daily_spreads(main_syms, 0.1)
    d10["rmed"] = d10.disp.rolling(20, min_periods=10).median().shift(1)
    d10["high"] = d10.disp > d10.rmed
    valid = d10.rmed.notna()
    print("  [主口径 q10% / 16:00 进 / 10:00 出 / 0.2%]")
    stats_line("全样本", d10)
    stats_line("高离散日", d10[d10.high == True])
    stats_line("低离散日", d10[valid & (d10.high == False)])
    h10 = d10[d10.high == True]
    print("  高离散日月度:", ", ".join(f"{ym}:{g['spread'].mean()*100:+.2f}%(n{len(g)})" for ym, g in h10.groupby(h10.index.strftime('%Y-%m'))))
    for k in (5, 10, 15):
        ex = h10.spread.sort_values(ascending=False).iloc[k:]
        print(f"  高离散日剔除最好 {k:2d} 天: 均={ex.mean()*100:+.3f}% t={tstat(ex):+.2f}")

    print("  [阈值敏感性：分位 q × 滚动窗口，高离散日均值与 t]")
    for q in (0.05, 0.10, 0.15, 0.20, 0.25):
        dq = daily_spreads(main_syms, q)
        for win in (10, 20, 30):
            rm = dq.disp.rolling(win, min_periods=max(5, win // 2)).median().shift(1)
            hi = dq.loc[dq.disp > rm, "spread"]
            ex = hi.sort_values(ascending=False).iloc[max(1, int(len(hi) * .05)):].mean()
            print(f"    q={q*100:2.0f}% win={win:2d}: n={len(hi):2d} 均={hi.mean()*100:+.3f}% t={tstat(hi):+.2f} "
                  f"胜率={(hi>0).mean()*100:.0f}% 剔5%={ex*100:+.3f}%")

    print("  [时点/成本敏感性（q10% 高离散）]")
    for ent, ext in ((16, 10), (16, 11), (17, 10), (17, 11), (18, 10), (16, 9)):
        dd = daily_spreads(main_syms, 0.1, ent, ext)
        rm = dd.disp.rolling(20, min_periods=10).median().shift(1)
        hi = dd.loc[dd.disp > rm, "spread"]
        print(f"    入{ent:02d} 出{ext:02d}: n={len(hi)} 均={hi.mean()*100:+.3f}% t={tstat(hi):+.2f}")
    for c in (0.001, 0.002, 0.003, 0.005, 0.01):
        x = (h10.spread + COST_XS - c)
        ex = x.sort_values(ascending=False).iloc[max(1, int(len(x) * .05)):].mean()
        print(f"    成本 {c*100:.1f}%: n={len(x)} 均={x.mean()*100:+.3f}% t={tstat(x):+.2f} 剔5%={ex*100:+.3f}%")

    print("  [子宇宙（q10% 高离散）]")
    qv_tot = {p: qvs[p][16].sum() for p in main_syms}
    top15 = [p for p, _ in sorted(qv_tot.items(), key=lambda x: -x[1])[:15]]
    etfs = {"EWY", "EWJ", "QQQ", "SPY", "SOXL"}
    for nm, sub in [("all42", main_syms), ("top15", top15),
                    ("pure37", [p for p in main_syms if p not in etfs]),
                    ("exSOXL", [p for p in main_syms if p != "SOXL"]),
                    ("top15exETF", [p for p in top15 if p not in etfs])]:
        dd = daily_spreads(sub, 0.1)
        rm = dd.disp.rolling(20, min_periods=10).median().shift(1)
        hi = dd.loc[dd.disp > rm, "spread"]
        print(f"    {nm:12s} 全: n={len(dd)} 均={dd.spread.mean()*100:+.3f}% t={tstat(dd.spread):+.2f} | "
              f"高离散: n={len(hi)} 均={hi.mean()*100:+.3f}% t={tstat(hi):+.2f}")

    print("  [市场 beta / 条件收益（q10% 高离散）]")
    b, a = np.polyfit(h10.ewf, h10.spread, 1)
    resid = h10.spread - (a + b * h10.ewf)
    print(f"    beta={b:+.2f} alpha={a*100:+.3f}%/日 t_alpha={a/(resid.std(ddof=1)/np.sqrt(len(h10))):+.2f} "
          f"corr={h10.spread.corr(h10.ewf):+.2f}")
    for col, lab in [("ews", "市场 last1h"), ("ewf", "市场隔夜")]:
        pos, neg = h10[h10[col] > 0], h10[h10[col] <= 0]
        print(f"    {lab}: 上涨夜 n={len(pos)} 均={pos.spread.mean()*100:+.3f}% t={tstat(pos.spread):+.2f} | "
              f"下跌夜 n={len(neg)} 均={neg.spread.mean()*100:+.3f}% t={tstat(neg.spread):+.2f}")

    print("  [新上线品种动态截面 q10% 高离散]")
    sp = [b for b in onboard if b not in main_syms]
    Oall = {h: pd.DataFrame({p: opens[p][h].reindex(all_dates) if h in opens[p].columns else np.nan
                             for p in sp}, index=all_dates) for h in (10, 15, 16)}
    valid_sig = Oall[16].notna() & Oall[15].notna()
    first_valid = valid_sig.idxmax()
    def dyn(start_eval):
        rows = []
        for dt in tdays[:-1]:
            if dt < pd.Timestamp(start_eval):
                continue
            nd = next_tday[dt]; act = []
            for p in sp:
                fv = first_valid.get(p, pd.NaT)
                if pd.isna(fv) or fv > dt:
                    continue
                if sum(1 for x in tdays if fv <= x <= dt) < SEASON_DAYS:
                    continue
                if pd.isna(Oall[16].loc[dt, p]) or pd.isna(Oall[10].loc[nd, p]):
                    continue
                act.append(p)
            if len(act) < 10:
                continue
            s = pd.Series({p: Oall[16].loc[dt, p] / Oall[15].loc[dt, p] - 1 for p in act})
            f = pd.Series({p: Oall[10].loc[nd, p] / Oall[16].loc[dt, p] - 1 for p in act})
            s = s.dropna(); f = f.reindex(s.index)
            n = max(1, int(len(s) * 0.1)); o = s.sort_values(); lo, hi = o.index[:n], o.index[-n:]
            rows.append((dt, f[lo].mean() - f[hi].mean() - COST_XS, s.abs().mean()))
        dd = pd.DataFrame(rows, columns=["date", "spread", "disp"]).set_index("date")
        dd["rmed"] = dd.disp.rolling(20, min_periods=10).median().shift(1)
        dd["high"] = dd.disp > dd.rmed
        return dd
    for st in ("2026-08-01", "2026-09-01"):
        dd = dyn(st)
        stats_line(f"新上线自{st} 全", dd)
        stats_line(f"新上线自{st} 高离散", dd[dd.high == True])

    # ---------------- V9 单资产时序 ----------------
    print("\n== V9 单资产时序：last1h rolling20 z-score → 隔夜（单腿成本 0.1%，仅持仓日计） ==")
    for p in ("SPY", "QQQ", "NVDA", "SOXL", "AAPL", "META"):
        s = sig[p].reindex(fwd.index); f = fwd[p]
        sd = s.rolling(20, min_periods=10).std().shift(1); z = s / sd
        for th in (0.5, 1.0):
            pos = np.where(z < -th, 1, np.where(z > th, -1, 0))
            pnl = pd.Series(pos * f.values, index=z.index)
            act = pnl[(pos != 0) & z.notna()] - 0.001
            print(f"  {p:5s} th={th:.1f}: n={len(act):2d} 净均={act.mean()*100:+.3f}% t={tstat(act):+.2f} "
                  f"胜率={(act>0).mean()*100:.0f}% | 日均含空仓={pnl.mean()*100:+.3f}%")

    # ---------------- V10 发现期之前的时间外样本（2026-01-02 → 2026-05-15，动态截面） ----------------
    print("\n== V10 时间外样本：2026-01 至 2026-05-15（E9 发现于 5-18 之后的 42 品种主样本） ==")
    early = [p for p in onboard if onboard[p] <= pd.Timestamp("2026-05-18 23:59", tz="UTC")]
    tdays_e = trading_days(pd.Timestamp("2026-01-02"), pd.Timestamp("2026-05-15"))
    nxt_e = {tdays_e[i]: tdays_e[i + 1] for i in range(len(tdays_e) - 1)}
    Oe = {h: pd.DataFrame({p: opens[p][h].reindex(all_dates) if h in opens[p].columns else np.nan
                           for p in early}, index=all_dates) for h in (10, 15, 16)}
    ve = Oe[16].notna() & Oe[15].notna()
    fv_e = ve.idxmax()
    for q in (0.1, 0.2):
        rows = []
        for d in tdays_e[:-1]:
            nd = nxt_e[d]; act = []
            for p in early:
                fv = fv_e[p]
                if pd.isna(fv) or fv > d:
                    continue
                if sum(1 for x in tdays_e if fv <= x <= d) < 10:
                    continue
                if pd.isna(Oe[16].loc[d, p]) or pd.isna(Oe[10].loc[nd, p]):
                    continue
                act.append(p)
            if len(act) < 8:
                continue
            s = pd.Series({p: Oe[16].loc[d, p] / Oe[15].loc[d, p] - 1 for p in act})
            f = pd.Series({p: Oe[10].loc[nd, p] / Oe[16].loc[d, p] - 1 for p in act})
            s = s.dropna(); f = f.reindex(s.index)
            n = max(1, int(len(s) * q)); o = s.sort_values(); lo, hi = o.index[:n], o.index[-n:]
            rows.append((d, f[lo].mean() - f[hi].mean() - COST_XS, s.abs().mean(), len(act)))
        de = pd.DataFrame(rows, columns=["date", "spread", "disp", "k"]).set_index("date")
        de["rmed"] = de.disp.rolling(20, min_periods=8).median().shift(1)
        de["high"] = de.disp > de.rmed
        print(f"  [q={q*100:.0f}% 早段动态 n={len(de)} 品种数中位={de.k.median():.0f} 范围={de.k.min()}-{de.k.max()}]")
        stats_line(f"q{q*100:.0f}% 全", de)
        stats_line(f"q{q*100:.0f}% 高离散", de[de.high == True])
        stats_line(f"q{q*100:.0f}% 低离散", de[de.rmed.notna() & (de.high == False)])
        print("    月度:", ", ".join(f"{ym}:{len(g)}日:{g['spread'].mean()*100:+.2f}%" for ym, g in de.groupby(de.index.strftime('%Y-%m'))))


if __name__ == "__main__":
    main()
