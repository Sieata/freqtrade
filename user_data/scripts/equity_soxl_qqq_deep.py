"""SOXL / QQQ 隔夜反转线索的第三阶段深度验证（2026-12-23，探索性）。

前两阶段：RESEARCH 41（V9 单资产扫描发现 QQQ/SOXL z 反转）、43（100 轮迭代 + 主样本
稳健性复核）。本脚本不再对主样本调参，专门补三类之前缺失的证据：

1. 收益时点分解：16:00 ET → 次日 10:00 ET 的 1h 分段，区分「收盘后立刻反转」vs「盘前/开盘」。
2. 跨标的复制（尤其新上线杠杆/反向 ETF）：
   TQQQ / SQQQ（3x/反向 QQQ，2026-06-29 上线）、SOXS（反向 SOXL，07-16）、
   SMH / SOXX（半导体 ETF）、NVDL / TSLL / AMDL（2x 单股，09-02 后）等；
   以及 215 个品种的单资产 z 反转全扫描与新上线 cohort。
3. 时间外与统计推断：
   - 2026-01-02 → 05-15 早期品种（TSLA/INTC/HOOD/MSTR/COIN/PLTR/NVDA/QQQ 等）单资产
     z 反转是否在发现期之前就存在；
   - SOXL z vs QQQ z 事件重叠/独立增量（SOXL-only、QQQ-only、交集日分别表现）；
   - 多空腿、bootstrap CI、符号翻转置换检验、留一法、月度/regime 条件、极端事件核对。

仍为 2026 单年 Binance TradFi 美股永续数据；不碰加密 TEST/VAL、不写 VAL 台账。

用法：.venv/Scripts/python.exe user_data/scripts/equity_soxl_qqq_deep.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
from pandas.tseries.holiday import USFederalHolidayCalendar

sys.path.insert(0, str(Path(__file__).resolve().parent))
from research_lib import enable_utf8_console  # noqa: E402
from equity_e9_validate import load_all  # noqa: E402
from equity_iter100 import Engine, build_panels, tstat, trading_days, COST_1  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent.parent
SEMIS = ["NVDA", "AMD", "MU", "INTC", "MRVL", "QCOM"]
LEV_NAMES = ["QQQ", "SPY", "SOXL", "SOXS", "TQQQ", "SQQQ", "NVDL", "TSLL", "AMDL",
             "SMH", "SOXX", "IWM", "UVXY", "TZA", "KORU", "NVDA", "TSLA"]
rng = np.random.default_rng(20261223)


def _stats(x):
    x = pd.Series(x).replace([np.inf, -np.inf], np.nan).dropna()
    if len(x) < 2:
        return dict(n=len(x), mean=np.nan, t=np.nan, win=np.nan, trim5=np.nan,
                    maxdd=np.nan, sharpe=np.nan)
    mu, sd = x.mean(), x.std(ddof=1)
    eq = (1 + x).cumprod()
    dd = (eq / eq.cummax() - 1).min()
    k = max(1, int(len(x) * .05))
    trim = x.sort_values(ascending=False).iloc[k:].mean() if len(x) > k else np.nan
    return dict(n=len(x), mean=mu, t=tstat(x), win=(x > 0).mean(), trim5=trim,
                maxdd=dd, sharpe=mu / sd * np.sqrt(252) if sd else np.nan)


def _line(name, x, extra=""):
    s = _stats(x)
    print(f"  {name:42s} n={s['n']:3d} 均={s['mean']*100:+.3f}% t={s['t']:+.2f} "
          f"胜={s['win']*100:3.0f}% 剔5%={s['trim5']*100:+.3f}% 回撤={s['maxdd']*100:+.0f}% {extra}")
    return s


def _make_series(opens, base, tdays):
    op = opens[base].copy()
    op.index = pd.to_datetime(op.index)
    O = {h: (op[h].reindex(tdays) if h in op.columns else pd.Series(np.nan, index=tdays))
         for h in (0, 9, 10, 15, 16, 17, 18, 20)}
    sig = O[16] / O[15] - 1
    fwd = O[10].shift(-1) / O[16] - 1
    return op, O, sig, fwd


def _z(s, win=20, min_p=10):
    return s / s.rolling(win, min_periods=min_p).std().shift(1)


def _pos_z(z, th):
    return (z <= -th).astype(float) - (z >= th).astype(float)


def _events(pos, fwd, cost=COST_1, start=None, end=None):
    rows = []
    for d in fwd.index:
        if start is not None and d < start:
            continue
        if end is not None and d > end:
            continue
        p = pos.get(d, np.nan)
        f = fwd.get(d, np.nan)
        if pd.isna(p) or p == 0 or pd.isna(f):
            continue
        rows.append((d, float(p), float(p * f - cost), float(p * f)))
    return pd.DataFrame(rows, columns=["date", "pos", "net", "gross"]).set_index("date")


def _bootstrap(x, n_boot=10000):
    x = np.asarray(pd.Series(x).dropna(), dtype=float)
    if len(x) < 3:
        return np.nan, np.nan, np.nan
    idx = rng.integers(0, len(x), size=(n_boot, len(x)))
    boots = x[idx].mean(axis=1)
    lo, hi = np.percentile(boots, [2.5, 97.5])
    # 符号翻转置换：原假设「信号方向无预测力」，随机给每个事件的正负号
    signs = rng.choice([-1.0, 1.0], size=(n_boot, len(x)))
    perm = (np.abs(x) * signs).mean(axis=1)
    p_one = float((perm >= x.mean()).mean())
    return float(lo), float(hi), p_one


def main():
    enable_utf8_console()
    meta, onboard, opens, qvs = load_all()
    tdays = trading_days(pd.Timestamp("2026-01-02"), pd.Timestamp("2026-12-22"))
    tmain = trading_days(pd.Timestamp("2026-05-18"), pd.Timestamp("2026-12-22"))
    main_syms = sorted([b for b, ob in onboard.items()
                        if ob <= pd.Timestamp("2026-05-18 23:59", tz="UTC")])
    bases = [m["base"] for m in meta if m["base"] in opens]

    # 先构造主样本的 Engine（已含 42 品种、交易日序列）
    syms42, M42, all_dates42 = build_panels()
    E = Engine(syms42, M42, all_dates42)
    semis = [p for p in SEMIS if p in syms42]
    f16 = E.fwd[(16, 10)]
    sem_sig = E.sig1[semis].mean(axis=1)
    sem_z = sem_sig / sem_sig.rolling(20, min_periods=10).std().shift(1)
    sem_basket_fwd = f16[semis].mean(axis=1)

    print("=" * 104)
    print("一、收益时点分解（事件日 16:00 ET → 17/18/20 ET → 次日 09/10 ET；每段 signed 毛收益）")
    print("=" * 104)

    def _segments(sym, ev):
        op = opens[sym].copy()
        op.index = pd.to_datetime(op.index)
        nxt = {tmain[i]: tmain[i + 1] for i in range(len(tmain) - 1)}
        names = ["16-17", "17-18", "18-20", "20-次日09", "次日09-10", "次日10-16"]
        rows = []
        for d, row in ev.iterrows():
            nd = nxt.get(d)
            if nd is None:
                continue
            p = row["pos"]
            try:
                a16 = op.loc[d, 16]; a17 = op.loc[d, 17]; a18 = op.loc[d, 18]
                a20 = op.loc[d, 20]; n9 = op.loc[nd, 9]; n10 = op.loc[nd, 10]
                n16 = op.loc[nd, 16]
                if any(pd.isna(v) for v in [a16, a17, a18, a20, n9, n10, n16]):
                    continue
                segs = [a17 / a16 - 1, a18 / a17 - 1, a20 / a18 - 1,
                        n9 / a20 - 1, n10 / n9 - 1, n16 / n10 - 1]
                rows.append([p * s for s in segs] + [p * (n10 / a16 - 1)])
            except KeyError:
                continue
        z = pd.DataFrame(rows, columns=names + ["total"])
        print(f"  [{sym}] n={len(z)}")
        for c in names + ["total"]:
            print(f"    {c:10s} 均={z[c].mean()*100:+.3f}%  贡献占总={z[c].mean()/z['total'].mean()*100 if z['total'].mean() else np.nan:+.0f}%")
        return z

    pos_soxl = _pos_z(E.z_SOXL, 1)
    pos_qqq = _pos_z(E.qqq_z, 1)
    ev_soxl = _events(pos_soxl, f16["SOXL"])
    ev_qqq = _events(pos_qqq, f16["QQQ"])
    _segments("SOXL", ev_soxl)
    _segments("QQQ", ev_qqq)

    print("\n" + "=" * 104)
    print("二、跨标的复制：新上线杠杆/反向 ETF 与单资产 z 反转全扫描（th=1.0 / 0.5）")
    print("=" * 104)
    # 缓存每个 symbol 的序列
    cache = {}

    def get_base(base):
        if base not in cache:
            op, O, sig, fwd = _make_series(opens, base, tdays)
            cache[base] = (op, O, sig, fwd, _z(sig))
        return cache[base]

    # 诊断表：指定品种
    print("  -- 指定 ETF/杠杆/反向品种（th=1.0，成本 0.1%） --")
    print(f"  {'base':6s} {'上线':10s} {'开始z':10s} {'n':>3s} {'净均':>8s} {'t':>6s} {'胜率':>4s} {'回撤':>6s} {'剔5%':>7s}")
    for base in LEV_NAMES:
        if base not in opens:
            continue
        op, O, sig, fwd, z = get_base(base)
        ev = _events(_pos_z(z, 1.0), fwd)
        if len(ev) == 0:
            print(f"  {base:6s} {str(onboard[base])[:10]:10s} {'-':10s} n=0")
            continue
        s = _stats(ev["net"])
        zfirst = z.first_valid_index()
        print(f"  {base:6s} {str(onboard[base])[:10]:10s} {str(zfirst)[:10] if zfirst is not None else '-':10s} "
              f"{s['n']:3d} {s['mean']*100:+7.2f}% {s['t']:+6.2f} {s['win']*100:3.0f}% "
              f"{s['maxdd']*100:+5.0f}% {s['trim5']*100:+6.2f}%")

    # 跨信号矩阵（事件日仅取 th1）
    print("\n  -- 跨信号复制（同一 z 信号换标的；成本 0.1%，主样本交易日 5-18 起） --")
    def _main_eval(sig_base, trade_base, th=1.0, start=pd.Timestamp("2026-05-18")):
        _, _, sig, _, z = get_base(sig_base)
        _, _, _, fwd, _ = get_base(trade_base)
        ev = _events(_pos_z(z, th), fwd, start=start)
        s = _stats(ev["net"])
        print(f"    {sig_base:5s} z(th{th}) -> {trade_base:5s}  n={s['n']:3d} 均={s['mean']*100:+.3f}% "
              f"t={s['t']:+.2f} 胜={s['win']*100:3.0f}% 剔5%={s['trim5']*100:+.3f}%")
        return ev

    for sb, tb in [
        ("QQQ", "QQQ"), ("QQQ", "TQQQ"), ("TQQQ", "TQQQ"), ("TQQQ", "QQQ"),
        ("QQQ", "SQQQ"), ("SQQQ", "SQQQ"),
        ("SOXL", "SOXL"), ("SOXL", "SOXS"), ("SOXS", "SOXS"), ("SOXS", "SOXL"),
        ("SOXL", "QCOM"), ("QQQ", "SOXL"),
        ("NVDA", "NVDL"), ("TSLA", "TSLL"), ("AMD", "AMDL"),
    ]:
        if sb in opens and tb in opens:
            _main_eval(sb, tb)

    # 半导体篮子 z -> SMH / SOXX / SOXL（用主样本 semis）
    for tb in ("SMH", "SOXX", "SOXL", "QQQ"):
        if tb not in opens:
            continue
        _, _, _, fwd, _ = get_base(tb)
        ev = _events(_pos_z(sem_z, 1.0), fwd, start=pd.Timestamp("2026-05-18"))
        s = _stats(ev["net"])
        print(f"    半导体篮子 z(th1) -> {tb:5s}  n={s['n']:3d} 均={s['mean']*100:+.3f}% "
              f"t={s['t']:+.2f} 胜={s['win']*100:3.0f}% 剔5%={s['trim5']*100:+.3f}%")

    # 全 215 品种单资产 z 反转扫描
    print("\n  -- 全 215 品种单资产 z(th1) 扫描 --")
    recs = []
    ev_all = []
    for base in bases:
        if base not in opens:
            continue
        op, O, sig, fwd, z = get_base(base)
        ev = _events(_pos_z(z, 1.0), fwd)
        if len(ev) == 0:
            continue
        s = _stats(ev["net"])
        recs.append({"base": base, "onboard": str(onboard[base])[:10], "n": s["n"],
                     "mean": s["mean"], "t": s["t"], "win": s["win"], "trim5": s["trim5"],
                     "first_z": str(z.first_valid_index())[:10] if z.first_valid_index() is not None else ""})
        ev_all.append(ev.assign(base=base))
    scan = pd.DataFrame(recs)
    scan.to_csv(ROOT / "user_data" / "paper" / "equity_single_asset_scan.csv", index=False, encoding="utf-8")
    pool = pd.concat(ev_all) if ev_all else pd.DataFrame()
    print(f"  有事件品种数={len(scan)} / {len(bases)}；事件总数={len(pool)}；"
          f"品种层面均值中位={scan['mean'].median()*100:+.3f}%，正收益品种占比={(scan['mean']>0).mean()*100:.0f}%，"
          f"中位 t={scan['t'].median():+.2f}")
    _line("全品种事件池（等权事件，含重复日）", pool["net"])
    big = scan[scan["n"] >= 15].sort_values("t", ascending=False)
    print(f"  n>=15 品种 {len(big)} 个；按 t 前 15：")
    print(big.head(15)[["base", "onboard", "n", "mean", "t", "win", "trim5"]].to_string(index=False,
          formatters={"mean": lambda v: f"{v*100:+.2f}%", "t": lambda v: f"{v:+.2f}",
                      "win": lambda v: f"{v*100:.0f}%", "trim5": lambda v: f"{v*100:+.2f}%"}))
    print("  按 t 后 8：")
    print(big.tail(8)[["base", "onboard", "n", "mean", "t", "win", "trim5"]].to_string(index=False,
          formatters={"mean": lambda v: f"{v*100:+.2f}%", "t": lambda v: f"{v:+.2f}",
                      "win": lambda v: f"{v*100:.0f}%", "trim5": lambda v: f"{v*100:+.2f}%"}))

    # 新上线（5-19 后）cohort
    print("\n  -- 新上线品种（onboard > 2026-05-19）单资产 z(th1) 复制 --")
    new_bases = [b for b in bases if onboard[b] > pd.Timestamp("2026-05-19", tz="UTC")]
    new_ev = pool[pool["base"].isin(new_bases)] if not pool.empty else pd.DataFrame()
    if len(new_ev):
        _line("新上线全部事件", new_ev["net"])
        # 按上市月份分组
        ne = new_ev.copy()
        ne["month"] = ne.index.strftime("%Y-%m")
        for ym, g in ne.groupby("month"):
            if len(g) >= 20:
                _line(f"  新上线 {ym}", g["net"])
    print("  （注：新上线 cohort 的时间段与主样本重叠，且各品种上市时间不同；这是跨品种/跨上市批次")
    print("   复制，不是独立时间段。）")

    print("\n" + "=" * 104)
    print("三、早期时间外：2026-01-02 → 05-15（发现期之前）单资产 z 反转")
    print("=" * 104)
    early_bases = [b for b in bases if onboard[b] <= pd.Timestamp("2026-05-18 23:59", tz="UTC")]
    early_rows = []
    early_pool = []
    for base in early_bases:
        op, O, sig, fwd, z = get_base(base)
        ev = _events(_pos_z(z, 1.0), fwd, end=pd.Timestamp("2026-05-15"))
        if len(ev) == 0:
            continue
        s = _stats(ev["net"])
        early_rows.append({"base": base, "n": s["n"], "mean": s["mean"], "t": s["t"], "win": s["win"]})
        early_pool.append(ev.assign(base=base))
    edf = pd.DataFrame(early_rows).sort_values("t", ascending=False)
    print(edf.to_string(index=False, formatters={"mean": lambda v: f"{v*100:+.2f}%",
                                                  "t": lambda v: f"{v:+.2f}", "win": lambda v: f"{v*100:.0f}%"}))
    if early_pool:
        ep = pd.concat(early_pool)
        _line("早期品种事件池（全部）", ep["net"])
        print(f"  早期品种数={len(edf)}，事件数={len(ep)}，正收益品种占比={(edf['mean']>0).mean()*100:.0f}%，"
              f"中位 t={edf['t'].median():+.2f}")
        # 剔除首日/低流动性? 简单按品种 n>=3 汇总
        sub = edf[edf["n"] >= 3]
        if len(sub):
            print(f"  n>=3 品种 {len(sub)} 个，事件池：")
            _line("早期品种事件池（n>=3）", ep[ep["base"].isin(sub["base"])]["net"])

    print("\n" + "=" * 104)
    print("四、SOXL z 与 QQQ z：事件重叠、独立增量与长短期腿")
    print("=" * 104)
    pos_s = pos_soxl.reindex(E.days)
    pos_q = pos_qqq.reindex(E.days)
    ev_s_days = set(E.days[(pos_s != 0) & E.z_SOXL.reindex(E.days).notna()])
    ev_q_days = set(E.days[(pos_q != 0) & E.qqq_z.reindex(E.days).notna()])
    sets = {
        "SOXL-only": sorted(ev_s_days - ev_q_days),
        "QQQ-only": sorted(ev_q_days - ev_s_days),
        "交集(同向/反向)": sorted(ev_s_days & ev_q_days),
    }
    # 方向一致性
    both = sorted(ev_s_days & ev_q_days)
    agree = sum(1 for d in both if pos_s[d] == pos_q[d])
    print(f"  事件日: SOXL={len(ev_s_days)} QQQ={len(ev_q_days)} 交集={len(both)} "
          f"(交集方向一致={agree}/{len(both)}) SOXL-only={len(sets['SOXL-only'])} QQQ-only={len(sets['QQQ-only'])}")
    for lab, ds in sets.items():
        for trade in ("SOXL", "QQQ"):
            rows = []
            for d in ds:
                # 用各自信号方向？这里按该子集对应信号方向：SOXL-only 用 SOXL 方向，QQQ-only 用 QQQ 方向，交集用 SOXL 方向
                src = pos_q[d] if lab == "QQQ-only" else pos_s[d]
                f = f16[trade].get(d, np.nan)
                if pd.isna(f):
                    continue
                rows.append(src * f - COST_1)
            _line(f"{lab:12s} 方向 -> {trade}", rows)
    print("  z 信号相关（交易日）：", round(E.z_SOXL.corr(E.qqq_z), 3),
          "；事件方向不一致日期：", [str(d.date()) for d in both if pos_s[d] != pos_q[d]])

    print("\n  -- 多空腿（毛收益，成本按单腿 0.1%） --")
    for lab, pos, f in [("D10 SOXL z->SOXL", pos_s, f16["SOXL"]),
                        ("D08 QQQ z->QQQ", pos_q, f16["QQQ"]),
                        ("H04 semis z->SOXL", _pos_z(sem_z, 1), f16["SOXL"])]:
        for leg, sign in (("多", 1.0), ("空", -1.0)):
            vals = []
            for d in E.days:
                p = pos.get(d, np.nan)
                fv = f.get(d, np.nan)
                if pd.isna(p) or p != sign or pd.isna(fv):
                    continue
                vals.append(sign * fv - COST_1)
            _line(f"{lab} {leg}腿", vals)

    print("\n  -- 统计推断（事件级净收益） --")
    for lab, ev in [("D10 SOXL", ev_soxl), ("D08 QQQ", ev_qqq)]:
        x = ev["net"].to_numpy()
        lo, hi, p = _bootstrap(x)
        print(f"  [{lab}] n={len(x)} 均={x.mean()*100:+.3f}% bootstrap95%=[{lo*100:+.3f}%, {hi*100:+.3f}%] "
              f"符号置换单侧p={p:.4f}")
        # 留一法：依次剔除最好 1/2/3/5 个事件
        y = ev.sort_values("net", ascending=False)
        for k in (1, 2, 3, 5):
            if len(y) > k:
                z = y.iloc[k:]
                print(f"    剔最好{k}个: n={len(z)} 均={z.net.mean()*100:+.3f}% t={tstat(z.net):+.2f}")
        # 月度聚合 t
        m = ev["net"].groupby(ev.index.strftime("%Y-%m")).mean()
        print(f"    月度聚合 {len(m)} 个月: 均={m.mean()*100:+.3f}% t={tstat(m):+.2f} 正={int((m>0).sum())}/{len(m)}")

    print("\n" + "=" * 104)
    print("五、条件/regime 与极端事件核对")
    print("=" * 104)
    # 构造条件变量（交易日）
    mom5 = E.sig1["QQQ"] / E.sig1["QQQ"].shift(5) - 1
    def _aux(sym):
        qv15 = qvs[sym][15].reindex(E.days_all) if 15 in qvs[sym].columns else pd.Series(np.nan, index=E.days_all)
        return qv15
    qv_s = _aux("SOXL"); qv_q = _aux("QQQ")
    vsh_s = qv_s / qv_s.rolling(20, min_periods=10).median().shift(1)
    vsh_q = qv_q / qv_q.rolling(20, min_periods=10).median().shift(1)
    cond = {
        "信号绝对值 |z|>=1.5 vs <1.5": (E.z_SOXL.abs() >= 1.5, E.qqq_z.abs() >= 1.5),
        "QQQ 5日动量>0 vs <0": (mom5 > 0, mom5 > 0),
        "量 shock 高于中位 vs 低": (vsh_s >= vsh_s.reindex(E.days).median(), vsh_q >= vsh_q.reindex(E.days).median()),
        "高离散日 vs 低离散日": (E.high_disp.reindex(E.days).fillna(False), E.high_disp.reindex(E.days).fillna(False)),
    }
    for lab, (cond_s, cond_q) in cond.items():
        print(f"  [{lab}]")
        for tag, cond_d, pos, f, nm in [("SOXL", cond_s, pos_s, f16["SOXL"], "D10"),
                                         ("QQQ", cond_q, pos_q, f16["QQQ"], "D08")]:
            for side, ok in (("True", True), ("False", False)):
                vals = []
                for d in E.days:
                    p = pos.get(d, np.nan); fv = f.get(d, np.nan)
                    c = cond_d.get(d, np.nan) if hasattr(cond_d, "get") else np.nan
                    if pd.isna(p) or p == 0 or pd.isna(fv) or pd.isna(c) or bool(c) != ok:
                        continue
                    vals.append(p * fv - COST_1)
                _line(f"{tag} {side}", vals)

    # 极端事件核对
    print("\n  -- 事件明细（Top 8 / Bottom 3，D10 SOXL z -> SOXL，含 QQQ 与半导体篮子当日隔夜） --")
    sem_b = sem_basket_fwd
    qq = f16["QQQ"]
    det = pd.DataFrame({
        "pos": [int(pos_s.get(d, 0)) for d in ev_soxl.index],
        "SOXL": ev_soxl["gross"].values,
        "QQQ": [qq.get(d, np.nan) for d in ev_soxl.index],
        "semis": [sem_b.get(d, np.nan) for d in ev_soxl.index],
    }, index=ev_soxl.index)
    print(det.sort_values("SOXL", ascending=False).head(8).to_string(
        formatters={c: lambda v: f"{v*100:+.2f}%" for c in ("SOXL", "QQQ", "semis")}))
    print("  最差 3 个：")
    print(det.sort_values("SOXL").head(3).to_string(
        formatters={c: lambda v: f"{v*100:+.2f}%" for c in ("SOXL", "QQQ", "semis")}))

    print("\n" + "=" * 104)
    print("六、1m 执行核查（抽样事件日：16:00 ET 入场 / 次日 10:00 ET 出场整点连续性）")
    print("=" * 104)
    try:
        from fetch_equity_klines import get_bytes, parse_zip_1h, VISION
        nxt_map = {tmain[i]: tmain[i + 1] for i in range(len(tmain) - 1)}

        def _minute_frame(sym, day):
            url = f"{VISION}/daily/klines/{sym}USDT/1m/{sym}USDT-1m-{day:%Y-%m-%d}.zip"
            d = parse_zip_1h(get_bytes(url))
            return d

        sample_sets = [
            ("SOXL", ev_soxl, ["2026-11-20", "2026-07-29", "2026-11-04", "2026-06-04", "2026-09-18"]),
            ("QQQ", ev_qqq, None),
        ]
        for label, ev, dates in sample_sets:
            if dates is None:
                order = ev.sort_values("net", ascending=False)
                dates = [str(d.date()) for d in list(order.index[:3]) + list(order.index[-2:])]
            print(f"  [{label}] 抽样事件 {dates}")
            cache_m = {}
            for ds in dates:
                d = pd.Timestamp(ds)
                nd = nxt_map.get(d)
                if nd is None:
                    continue
                try:
                    for dd in (d, nd):
                        if (label, dd.date()) not in cache_m:
                            cache_m[(label, dd.date())] = _minute_frame(label, dd)
                    md = cache_m[(label, d.date())]
                    mn = cache_m[(label, nd.date())]
                    ent = pd.Timestamp(d).tz_localize("America/New_York").replace(hour=16).tz_convert("UTC")
                    ext = pd.Timestamp(nd).tz_localize("America/New_York").replace(hour=10).tz_convert("UTC")
                    ed = md.set_index("date"); xd = mn.set_index("date")
                    o_ent = ed.loc[ent, "open"] if ent in ed.index else np.nan
                    c_prev = ed.loc[ent - pd.Timedelta(minutes=1), "close"] if (ent - pd.Timedelta(minutes=1)) in ed.index else np.nan
                    o_ext = xd.loc[ext, "open"] if ext in xd.index else np.nan
                    c_prev_x = xd.loc[ext - pd.Timedelta(minutes=1), "close"] if (ext - pd.Timedelta(minutes=1)) in xd.index else np.nan
                    # 首 5 分钟成交额与振幅
                    win_e = ed[(ed.index >= ent) & (ed.index < ent + pd.Timedelta(minutes=5))]
                    win_x = xd[(xd.index >= ext) & (xd.index < ext + pd.Timedelta(minutes=5))]
                    qv_e = win_e["quote_volume"].sum() if len(win_e) else np.nan
                    qv_x = win_x["quote_volume"].sum() if len(win_x) else np.nan
                    rng_e = ((win_e["high"].max() - win_e["low"].min()) / o_ent * 100) if len(win_e) and pd.notna(o_ent) else np.nan
                    rng_x = ((win_x["high"].max() - win_x["low"].min()) / o_ext * 100) if len(win_x) and pd.notna(o_ext) else np.nan
                    # 分钟覆盖：只核查已抓取的入场日/出场日（跨周末的中间日未抓，不计入）
                    idx_all = pd.concat([md["date"], mn["date"]])
                    need = pd.date_range(ent, ext, freq="1min", tz="UTC")
                    fetched_days = {d.date(), nd.date()}
                    need = [t for t in need if t.date() in fetched_days]
                    got = set(idx_all)
                    miss = sum(1 for t in need if t not in got)
                    gap_e = (o_ent / c_prev - 1) * 1e4 if pd.notna(c_prev) and pd.notna(o_ent) else np.nan
                    gap_x = (o_ext / c_prev_x - 1) * 1e4 if pd.notna(c_prev_x) and pd.notna(o_ext) else np.nan
                    print(f"    {ds}→{nd.date()} 入{o_ent:.2f} 出{o_ext:.2f} | 入点整分钟跳={gap_e:+.1f}bp "
                          f"出点整分钟跳={gap_x:+.1f}bp | 首5m额 入${qv_e/1e6:.2f}M 出${qv_x/1e6:.2f}M | "
                          f"首5m振幅 入{rng_e:.2f}% 出{rng_x:.2f}% | 缺分钟={miss}/{len(need)}")
                except Exception as e:  # noqa: BLE001
                    print(f"    {ds}->{nd.date()} [skip] {type(e).__name__}: {e}")
    except Exception as e:  # noqa: BLE001
        print(f"  [1m-skip] {type(e).__name__}: {e}")

    print("\n完成。")


if __name__ == "__main__":
    main()
