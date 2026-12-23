"""100 轮迭代（RESEARCH 43）的深度复核：不做新搜参，只验证已晋级簇。

内容：
1. 主样本（2026-05-18 → 12-22，主 42 宇宙）上对最强簇做稳健性核查：
   - SOXL/半导体隔夜反转簇（D10/H01/H04/H05/H07/H10）
     阈值、z 窗口、入场/出场时点、成本梯度、多空腿、月度、市场 beta、
     SOXL 相对半导体篮子的杠杆放大、与 E9 高离散簇的相关性、盘口代理
   - QQQ/SPY 单资产 z 反转簇（D07/D08/D09/J08/J09）
2. 2026-01 → 05-15 早段时间外（主 42 按上市日期动态截面）：
   - E9 高离散 q10 及迭代增强版（D06 市场 last1h<0、E08 高波动、E09 top15 流动性、
     C03/C04 晚出）
   - QQQ/SPY z（QQQ/SPY 2026-04-06 才上市，可用窗口很短）
   - 半导体篮子 z（SOXL 2026-05-15 才上市，早期只能用篮子/QQQ 代理）

用法：.venv/Scripts/python.exe user_data/scripts/equity_iter100_validate.py
"""
from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from research_lib import enable_utf8_console  # noqa: E402
from equity_iter100 import (  # noqa: E402
    COST_1, COST_XS, ETFS, Engine, build_panels, load_universe, tstat, trading_days,
)
from equity_e9_validate import load_all  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent.parent
EQ = ROOT / "user_data" / "data" / "external" / "equity"
SEMIS = ["NVDA", "AMD", "MU", "INTC", "MRVL", "QCOM"]


def _stats(x, cost_note=""):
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
    print(f"  {name:44s} n={s['n']:3d} 均={s['mean']*100:+.3f}% t={s['t']:+.2f} "
          f"胜={s['win']*100:3.0f}% 剔5%={s['trim5']*100:+.3f}% 回撤={s['maxdd']*100:+.0f}% {extra}")
    return s


def _monthly(name, x):
    x = pd.Series(x).dropna()
    if x.empty:
        return
    by = x.groupby(x.index.strftime("%Y-%m"))
    print(f"  [{name} 月度] " + ", ".join(
        f"{ym}:n{len(g)}:{g.mean()*100:+.2f}%({tstat(g):+.1f})" for ym, g in by))


def _pos_z(z, th):
    return (z <= -th).astype(float) - (z >= th).astype(float)


def _legs(pos, f, cost):
    pos = pd.Series(pos).reindex(f.index)
    out = {}
    for lab, p in (("多", 1.0), ("空", -1.0)):
        rows = []
        for d in f.index:
            if pos.get(d, 0) != p or pd.isna(f.get(d, np.nan)):
                continue
            rows.append(p * f[d] - cost)
        out[lab] = pd.Series(rows)
    return out


def _cost_ladder(name, gross, costs=(0.0005, 0.001, 0.002, 0.005, 0.01)):
    gross = pd.Series(gross).dropna()
    parts = []
    for c in costs:
        x = gross - c
        parts.append(f"{c*100:.2f}%:均{x.mean()*100:+.2f}%/t{tstat(x):+.2f}")
    print(f"  [{name} 成本梯度] " + " | ".join(parts))


def _beta(name, g, mkt):
    g = pd.Series(g).dropna()
    m = pd.Series(mkt).reindex(g.index)
    both = pd.concat([g, m], axis=1).dropna()
    both.columns = ["y", "x"]
    if len(both) < 5:
        return
    X = np.column_stack([np.ones(len(both)), both["x"].to_numpy()])
    y = both["y"].to_numpy()
    coef, *_ = np.linalg.lstsq(X, y, rcond=None)
    resid = y - X @ coef
    s2 = np.sum(resid ** 2) / max(1, len(y) - 2)
    cov = s2 * np.linalg.inv(X.T @ X)
    se_alpha, se_beta = np.sqrt(np.maximum(cov[0, 0], 0)), np.sqrt(np.maximum(cov[1, 1], 0))
    r2 = 1 - np.sum(resid ** 2) / np.sum((y - y.mean()) ** 2)
    print(f"  [{name} 对等权隔夜 beta] beta={coef[1]:+.2f}(t{coef[1]/se_beta:+.2f}) "
          f"alpha={coef[0]*100:+.3f}%/日(t{coef[0]/se_alpha:+.2f}) R2={r2:.2f}")


def main():
    enable_utf8_console()
    syms, M, all_dates = build_panels()
    E = Engine(syms, M, all_dates)
    semis = [p for p in SEMIS if p in syms]
    sig1 = E.sig1
    f16 = E.fwd[(16, 10)]
    sem_sig = sig1[semis].mean(axis=1)
    sem_z = sem_sig / sem_sig.rolling(20, min_periods=10).std().shift(1)
    div = sig1["SOXL"] - sem_sig
    div_z = div / div.rolling(20, min_periods=10).std().shift(1)
    soxl_q10 = sig1["SOXL"].rolling(60, min_periods=20).quantile(.1).shift(1)
    soxl_q90 = sig1["SOXL"].rolling(60, min_periods=20).quantile(.9).shift(1)
    sem_basket_fwd = f16[semis].mean(axis=1)

    print("=" * 100)
    print("一、主样本稳健性：SOXL / 半导体隔夜反转簇")
    print("=" * 100)
    rules = {}
    for code, desc, pos, f in [
        ("D10", "SOXL z th1 -> SOXL", _pos_z(E.z_SOXL, 1), f16["SOXL"]),
        ("H01", "SOXL z th1 -> 半导体篮子", _pos_z(E.z_SOXL, 1), sem_basket_fwd),
        ("H04", "半导体篮子 z th1 -> SOXL", _pos_z(sem_z, 1), f16["SOXL"]),
        ("H05", "SOXL相对篮子背离 z th1 -> SOXL", _pos_z(div_z, 1), f16["SOXL"]),
        ("H07", "SOXL q10/q90 -> 半导体篮子", (sig1["SOXL"] <= soxl_q10).astype(float) - (sig1["SOXL"] >= soxl_q90).astype(float), sem_basket_fwd),
        ("H10", "SOXL z th1.5 -> 半导体篮子", _pos_z(E.z_SOXL, 1.5), sem_basket_fwd),
    ]:
        rows = []
        for dt in E.days:
            p = pos.get(dt, np.nan)
            ff = f.get(dt, np.nan)
            if pd.isna(p) or p == 0 or pd.isna(ff):
                continue
            rows.append((dt, p * ff, p * ff - COST_1))
        tmp = pd.DataFrame(rows, columns=["date", "gross", "net"]).set_index("date")
        rules[code] = tmp
        _line(f"{code} {desc}", tmp["net"])
        _monthly(code, tmp["net"])
        legs = _legs(pos, f, COST_1)
        print(f"    多腿 n={len(legs['多'])} 均={legs['多'].mean()*100:+.2f}% | "
              f"空腿 n={len(legs['空'])} 均={legs['空'].mean()*100:+.2f}% | "
              f"毛均值={tmp['gross'].mean()*100:+.3f}%")
        _cost_ladder(code, tmp["gross"])
        _beta(code, tmp["gross"], E.fwd[(16, 10)].mean(axis=1))

    print("\n-- 阈值敏感性（净均值%/t，成本 0.1%） --")
    for label, z, f in [("SOXL z -> SOXL", E.z_SOXL, f16["SOXL"]),
                        ("半导体 z -> SOXL", sem_z, f16["SOXL"]),
                        ("背离 z -> SOXL", div_z, f16["SOXL"]),
                        ("SOXL z -> 半导体篮子", E.z_SOXL, sem_basket_fwd)]:
        cells = []
        for th in (0.5, 0.75, 1.0, 1.25, 1.5, 2.0):
            d, x, g = E.ts(_pos_z(z, th), f)
            cells.append(f"{th}:n{len(x)}/{x.mean()*100:+.2f}%/t{tstat(x):+.2f}")
        print(f"  [{label}] " + " | ".join(cells))

    print("\n-- z 窗口敏感性（th=1，净均值%/t） --")
    for label, s, f in [("SOXL -> SOXL", sig1["SOXL"], f16["SOXL"]),
                        ("半导体 -> SOXL", sem_sig, f16["SOXL"]),
                        ("背离 -> SOXL", div, f16["SOXL"])]:
        cells = []
        for win in (10, 20, 30, 40):
            z = s / s.rolling(win, min_periods=max(5, win // 2)).std().shift(1)
            d, x, g = E.ts(_pos_z(z, 1), f)
            cells.append(f"w{win}:n{len(x)}/{x.mean()*100:+.2f}%/t{tstat(x):+.2f}")
        print(f"  [{label}] " + " | ".join(cells))

    def _basket_fwd(ent, ext):
        out = []
        for d in E.days:
            nd = E.nxt[d]
            vals = [M[f"open{ext}"].loc[nd, p] / M[f"open{ent}"].loc[d, p] - 1 for p in semis]
            out.append(np.nanmean(vals))
        return pd.Series(out, index=E.days)

    print("\n-- 入场/出场时点敏感性（净均值%/t；行=入场小时，列=出场小时） --")
    for code, pos in [("D10", _pos_z(E.z_SOXL, 1)),
                      ("H04", _pos_z(sem_z, 1)),
                      ("H05", _pos_z(div_z, 1)),
                      ("H01", _pos_z(E.z_SOXL, 1))]:
        print(f"  [{code}]")
        for ent in (16, 17, 18):
            cells = []
            for ext in (9, 10, 11, 12, 14, 16):
                f = _basket_fwd(ent, ext) if code == "H01" else E.fwd[(ent, ext)]["SOXL"]
                d, x, g = E.ts(pos, f)
                cells.append(f"{ext:02d}:{x.mean()*100:+.2f}%/t{tstat(x):+.2f}")
            print(f"    入{ent:02d}  " + " | ".join(cells))

    print("\n-- 机制核查：信号来源交叉（同一规则换标的）与事件重叠 --")
    pos_soxl = _pos_z(E.z_SOXL, 1)
    pos_qqq = _pos_z(E.qqq_z, 1)
    pos_sem = _pos_z(sem_z, 1)
    for lab, pos, f in [
        ("SOXL z -> SOXL", pos_soxl, f16["SOXL"]),
        ("SOXL z -> 半导体篮子", pos_soxl, sem_basket_fwd),
        ("SOXL z -> QQQ", pos_soxl, f16["QQQ"]),
        ("半导体 z -> SOXL", pos_sem, f16["SOXL"]),
        ("半导体 z -> 半导体篮子", pos_sem, sem_basket_fwd),
        ("半导体 z -> QQQ", pos_sem, f16["QQQ"]),
        ("QQQ z -> SOXL", pos_qqq, f16["SOXL"]),
        ("QQQ z -> QQQ", pos_qqq, f16["QQQ"]),
        ("QQQ z -> 半导体篮子", pos_qqq, sem_basket_fwd),
    ]:
        d, x, g = E.ts(pos, f)
        _line(lab, x)
    ev_s = set(E.days[(pos_soxl.reindex(E.days) != 0) & E.z_SOXL.reindex(E.days).notna()])
    ev_q = set(E.days[(pos_qqq.reindex(E.days) != 0) & E.qqq_z.reindex(E.days).notna()])
    ev_m = set(E.days[(pos_sem.reindex(E.days) != 0) & sem_z.reindex(E.days).notna()])
    print(f"  事件日数: SOXL z={len(ev_s)} QQQ z={len(ev_q)} 半导体 z={len(ev_m)} | "
          f"SOXL∩QQQ={len(ev_s & ev_q)} SOXL∩半导体={len(ev_s & ev_m)} 三者∩={len(ev_s & ev_q & ev_m)}")
    print("  SOXL z -> 半导体篮子 vs 半导体系数（放大机制）:")
    for code, pos in [("D10", pos_soxl), ("H04", pos_sem), ("H05", _pos_z(div_z, 1))]:
        rows = []
        for dt in E.days:
            p = pos.get(dt, np.nan)
            if pd.isna(p) or p == 0:
                continue
            sb, sx = sem_basket_fwd.get(dt, np.nan), f16["SOXL"].get(dt, np.nan)
            if pd.isna(sb) or pd.isna(sx):
                continue
            rows.append((p * sb, p * sx))
        z = pd.DataFrame(rows, columns=["semis", "soxl"])
        beta = np.polyfit(z["semis"], z["soxl"], 1)[0] if len(z) > 2 else np.nan
        corr = z["semis"].corr(z["soxl"])
        print(f"  [{code}] n={len(z)} 篮子均={z.semis.mean()*100:+.2f}% SOXL均={z.soxl.mean()*100:+.2f}% "
              f"放大倍数={z.soxl.mean()/z.semis.mean() if z.semis.mean() else np.nan:.2f}x 回归beta={beta:+.2f} corr={corr:.2f}")

    print("\n-- 与 E9 高离散簇的相关性（共同日期日收益相关） --")
    hd = E.disp_mask()
    d, ea_x, ea_g = E.xs(E.sig1, f16, q=0.10, mask=hd)
    a05 = ea_x
    d, q_x, q_g = E.ts(_pos_z(E.qqq_z, 1), f16["QQQ"])
    series = {"D10": rules["D10"]["net"], "H04": rules["H04"]["net"],
              "H05": rules["H05"]["net"], "H01": rules["H01"]["net"],
              "A05": a05, "QQQZ1": q_x}
    names = list(series)
    mat = pd.DataFrame({k: v for k, v in series.items()})
    print(mat.corr().round(2).to_string())

    print("\n-- 盘口代理：关键品种各 ET 小时 1h 振幅 / 成交额（主样本中位） --")
    for p in ["SOXL", "QQQ", "SPY", "NVDA", "AMD", "MU", "INTC"]:
        fp = EQ / f"{p}USDT-1h.feather"
        if not fp.exists():
            continue
        d = pd.read_feather(fp)
        d["date"] = pd.to_datetime(d["date"], utc=True)
        d = d[d["date"] >= pd.Timestamp("2026-05-18", tz="UTC")]
        loc = d["date"].dt.tz_convert("America/New_York")
        d = d.assign(lh=loc.dt.hour, lm=loc.dt.minute)
        d = d[d["lm"] == 0]
        cells = []
        for h in (10, 15, 16, 17):
            hh = d[d["lh"] == h]
            amp = ((hh["high"] - hh["low"]) / hh["open"]).median()
            qv = hh["quote_volume"].median()
            cells.append(f"{h:02d}h:amp{amp*100:.3f}%/qv${qv/1e6:.1f}M")
        print(f"  {p:5s} " + " | ".join(cells))

    print("\n" + "=" * 100)
    print("二、主样本稳健性：QQQ / SPY 单资产 z 反转簇")
    print("=" * 100)
    for code, z, sym, f in [
        ("D07", E.qqq_z, "QQQ", f16["QQQ"]),
        ("D08", E.qqq_z, "QQQ", f16["QQQ"]),
        ("D09", E.z_SPY, "SPY", f16["SPY"]),
    ]:
        th = 0.5 if code == "D07" else 1.0
        d, x, g = E.ts(_pos_z(z, th), f)
        _line(f"{code} {sym} z th{th}", x)
        _monthly(code, x)
        legs = _legs(_pos_z(z, th), f, COST_1)
        print(f"    多腿 n={len(legs['多'])} 均={legs['多'].mean()*100:+.2f}% | "
              f"空腿 n={len(legs['空'])} 均={legs['空'].mean()*100:+.2f}% | 毛均={g.mean()*100:+.3f}%")
        _cost_ladder(code, g)
        _beta(code, g, E.fwd[(16, 10)].mean(axis=1))
    print("\n-- QQQ z 阈值 / 窗口敏感性（净均值%/t） --")
    cells = []
    for th in (0.5, 0.75, 1.0, 1.25, 1.5):
        d, x, g = E.ts(_pos_z(E.qqq_z, th), f16["QQQ"])
        cells.append(f"{th}:n{len(x)}/{x.mean()*100:+.2f}%/t{tstat(x):+.2f}")
    print("  [阈值] " + " | ".join(cells))
    cells = []
    for win in (10, 20, 30, 40):
        z = sig1["QQQ"] / sig1["QQQ"].rolling(win, min_periods=max(5, win // 2)).std().shift(1)
        d, x, g = E.ts(_pos_z(z, 1), f16["QQQ"])
        cells.append(f"w{win}:n{len(x)}/{x.mean()*100:+.2f}%/t{tstat(x):+.2f}")
    print("  [窗口] " + " | ".join(cells))
    print("  [时点] 行=入, 列=出")
    for ent in (16, 17, 18):
        cells = []
        for ext in (9, 10, 11, 12, 14, 16):
            d, x, g = E.ts(_pos_z(E.qqq_z, 1), E.fwd[(ent, ext)]["QQQ"])
            cells.append(f"{ext:02d}:{x.mean()*100:+.2f}%/t{tstat(x):+.2f}")
        print(f"    入{ent:02d}  " + " | ".join(cells))

    print("\n" + "=" * 100)
    print("三、早段时间外（2026-01-02 → 2026-05-15，主 42 按上市动态截面）")
    print("=" * 100)
    meta, onboard, opens, qvs = load_all()
    ad = pd.date_range("2026-01-02", "2026-12-22", freq="D")
    tdays_e = trading_days(pd.Timestamp("2026-01-02"), pd.Timestamp("2026-05-15"))
    nxt_e = {tdays_e[i]: tdays_e[i + 1] for i in range(len(tdays_e) - 1)}
    main_syms = sorted([b for b, ob in onboard.items()
                        if ob <= pd.Timestamp("2026-05-18 23:59", tz="UTC")])
    O = {h: pd.DataFrame({p: (opens[p][h].reindex(ad) if h in opens[p].columns else np.nan)
                          for p in main_syms}, index=ad) for h in (10, 12, 15, 16)}
    qvday = pd.DataFrame({p: qvs[p].sum(axis=1).reindex(ad)
                          for p in main_syms}, index=ad)
    qv15 = pd.DataFrame({p: (qvs[p][15].reindex(ad) if 15 in qvs[p].columns else np.nan)
                         for p in main_syms}, index=ad)
    sig_e = (O[16] / O[15] - 1).reindex(tdays_e)
    c2c_e = (O[16] / O[16].shift(1) - 1).reindex(tdays_e)
    rv20_e = c2c_e.rolling(20, min_periods=10).std().shift(1)
    qv15_e = qv15.reindex(tdays_e)
    vshock_e = qv15_e / qv15_e.rolling(20, min_periods=10).median().shift(1)
    qvday_e = qvday.reindex(tdays_e)
    liq_e = qvday_e.rolling(20, min_periods=10).mean().shift(1)
    valid_sig = O[16].notna() & O[15].notna()
    fv = valid_sig.idxmax()
    has = valid_sig.any()
    # forward 矩阵：index=tdays_e[:-1]
    fwd10_e = O[10].reindex(tdays_e[1:]).to_numpy() / O[16].reindex(tdays_e[:-1]).to_numpy() - 1
    fwd12_e = O[12].reindex(tdays_e[1:]).to_numpy() / O[16].reindex(tdays_e[:-1]).to_numpy() - 1
    fwd16_e = O[16].reindex(tdays_e[1:]).to_numpy() / O[16].reindex(tdays_e[:-1]).to_numpy() - 1
    fwd10_e = pd.DataFrame(fwd10_e, index=tdays_e[:-1], columns=main_syms)
    fwd12_e = pd.DataFrame(fwd12_e, index=tdays_e[:-1], columns=main_syms)
    fwd16_e = pd.DataFrame(fwd16_e, index=tdays_e[:-1], columns=main_syms)

    def q10_spread(s, f, q=0.10, min_names=8):
        s = s.dropna()
        f = f.reindex(s.index).dropna()
        s = s.reindex(f.index)
        if len(s) < min_names:
            return np.nan
        n = max(1, int(len(s) * q))
        o = s.sort_values()
        lo, hi = o.index[:n], o.index[-n:]
        return f[lo].mean() - f[hi].mean() - COST_XS

    rows = []
    for d in tdays_e[:-1]:
        nd = nxt_e[d]
        act = []
        for p in main_syms:
            if not bool(has.get(p, False)):
                continue
            if pd.isna(fv.get(p)) or fv[p] > d:
                continue
            if sum(1 for x in tdays_e if fv[p] <= x <= d) < 10:
                continue
            if pd.isna(O[16].loc[d, p]) or pd.isna(O[10].loc[nd, p]):
                continue
            act.append(p)
        if len(act) < 8:
            continue
        s = sig_e.loc[d, act].copy()
        f10 = fwd10_e.loc[d, act]
        rec = {"date": d, "k": len(act)}
        rec["q10_all"] = q10_spread(s, f10)
        rec["disp"] = s.abs().mean()
        rec["mkt"] = s.mean()
        rec["breadth"] = (s > 0).mean()
        # 高波动半区
        rv = rv20_e.loc[d, act]
        med_rv = rv.median()
        rec["q10_hivol"] = q10_spread(s.where(rv >= med_rv), f10)
        # top15 流动性（前20交易日均额）
        lq = liq_e.loc[d, act]
        top = lq.sort_values(ascending=False).head(15).index
        rec["q10_top15liq"] = q10_spread(s.reindex(top), f10.reindex(top))
        # 晚出
        rec["q10_12"] = q10_spread(s, fwd12_e.loc[d, act])
        rec["q10_16"] = q10_spread(s, fwd16_e.loc[d, act])
        # 市场量 shock
        rec["vshock"] = vshock_e.loc[d, act].mean()
        rows.append(rec)
    de = pd.DataFrame(rows).set_index("date")
    de["rmed"] = de.disp.rolling(20, min_periods=10).median().shift(1)
    de["high"] = de.disp > de.rmed
    de["vshock_med_prev"] = de.vshock.rolling(20, min_periods=5).median().shift(1)
    hd_e = de["high"] == True
    print(f"早段交易日 {len(de)} | 品种数中位 {int(de.k.median())} 范围 {int(de.k.min())}-{int(de.k.max())} | 高离散 {int(hd_e.sum())} 天")
    _line("A05 q10 高离散 (早段复现)", de.loc[hd_e, "q10_all"])
    _line("A02 q10 全交易日 (早段对照)", de["q10_all"])
    _line("D06 高离散 & 市场last1h<0", de.loc[hd_e & (de.mkt < 0), "q10_all"])
    _line("E08 高离散 & 高波动半区", de.loc[hd_e, "q10_hivol"])
    _line("E09 高离散 & top15流动性", de.loc[hd_e, "q10_top15liq"])
    _line("E01 高离散 & 市场量shock≥前20日中位", de.loc[hd_e & (de.vshock >= de.vshock_med_prev), "q10_all"])
    _line("C03 高离散 16→次日12", de.loc[hd_e, "q10_12"])
    _line("C04 高离散 16→次日16", de.loc[hd_e, "q10_16"])
    _monthly("A05早段", de.loc[hd_e, "q10_all"])
    print("  [早段变体均值] 高离散日: 原始 %.3f%% | 高波动 %.3f%% | top15liq %.3f%%" % (
        de.loc[hd_e, "q10_all"].mean() * 100, de.loc[hd_e, "q10_hivol"].mean() * 100,
        de.loc[hd_e, "q10_top15liq"].mean() * 100))

    # 早段 QQQ / SPY z（2026-04-06 上市，滚动20 min10 后可用窗口很短）
    print("\n-- 早段 QQQ/SPY 单资产 z 反转 --")
    for p in ("QQQ", "SPY"):
        if p not in main_syms:
            continue
        s = sig_e[p]
        z = s / s.rolling(20, min_periods=10).std().shift(1)
        f = fwd10_e[p]
        for th in (0.5, 1.0):
            pos = _pos_z(z, th)
            rets = []
            for d in f.index:
                pv = pos.get(d, np.nan)
                fv_ = f.get(d, np.nan)
                if pd.isna(pv) or pv == 0 or pd.isna(fv_):
                    continue
                rets.append(pv * fv_ - COST_1)
            _line(f"早段 {p} z th{th}", pd.Series(rets))
        print(f"  [{p} 早段有信号日数] sig非空={int(s.notna().sum())} z非空={int(z.notna().sum())}")

    # 早段半导体篮子（SOXL 05-15 才上市，无法回测 SOXL；用篮子/QQQ 代理）
    print("\n-- 早段半导体篮子 z 反转（SOXL 无早期数据） --")
    sem_early = [p for p in SEMIS if p in main_syms]
    sem_s = sig_e[sem_early].mean(axis=1)
    sem_cnt = sig_e[sem_early].notna().sum(axis=1)
    sem_s = sem_s.where(sem_cnt >= 3)
    sem_ze = sem_s / sem_s.rolling(20, min_periods=10).std().shift(1)
    basket_f = fwd10_e[sem_early].mean(axis=1)
    for label, f in [("半导体篮子", basket_f), ("QQQ", fwd10_e["QQQ"]), ("SPY", fwd10_e["SPY"])]:
        rets = []
        for d in f.index:
            pv = _pos_z(sem_ze, 1).get(d, np.nan)
            fv_ = f.get(d, np.nan)
            if pd.isna(pv) or pv == 0 or pd.isna(fv_):
                continue
            rets.append(pv * fv_ - COST_1)
        _line(f"早段 半导体z th1 -> {label}", pd.Series(rets))
    print(f"  早段半导体z可用日数={int(sem_ze.notna().sum())}（首个有效日 {sem_s.first_valid_index()}）")

    # 资金费：持仓 16:00 ET → 次日 10:00 ET 之间实际经过的 Binance funding 时点
    print("\n" + "=" * 100)
    print("四、资金费核查（Binance fapi fundingRate 历史；2026-05-18 → 12-22 事件日）")
    print("=" * 100)

    def _fetch_funding(sym):
        out, start = [], 1
        while True:
            url = (f"https://fapi.binance.com/fapi/v1/fundingRate?symbol={sym}USDT"
                   f"&startTime={start}&limit=1000")
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=15) as r:
                data = json.loads(r.read().decode())
            if not data:
                break
            out += data
            if len(data) < 1000:
                break
            start = data[-1]["fundingTime"] + 1
        df = pd.DataFrame(out)
        if df.empty:
            return pd.Series(dtype=float)
        df["ts"] = pd.to_datetime(df["fundingTime"], unit="ms", utc=True)
        df["rate"] = df["fundingRate"].astype(float)
        return df.set_index("ts")["rate"].sort_index()

    try:
        need_f = ["SOXL", "QQQ", "SPY"] + semis
        fr = {p: _fetch_funding(p) for p in need_f}
        for p, s in fr.items():
            print(f"  [funding] {p:5s} n={len(s)} mean={s.mean()*100:+.4f}%/8h "
                  f"{s.index.min().date()}→{s.index.max().date()}")

        def _fund_eval(label, pos, f, symbols_funding):
            rows = []
            for d in E.days:
                p = pos.get(d, np.nan)
                if pd.isna(p) or p == 0:
                    continue
                nd = E.nxt[d]
                ent = pd.Timestamp(d).tz_localize("America/New_York").replace(hour=16).tz_convert("UTC")
                ext = pd.Timestamp(nd).tz_localize("America/New_York").replace(hour=10).tz_convert("UTC")
                fps = []
                for s in symbols_funding:
                    r = fr[s]
                    m = (r.index > ent) & (r.index <= ext)
                    fps.append(-p * r[m].sum())
                fp = float(np.nanmean(fps))
                fv = f.get(d, np.nan)
                if pd.isna(fv):
                    continue
                rows.append((p * fv - COST_1, p * fv - COST_1 + fp, fp))
            z = pd.DataFrame(rows, columns=["net0", "net1", "fund"])
            print(f"  {label:25s} n={len(z):2d} 未计资金费={z.net0.mean()*100:+.3f}%(t{tstat(z.net0):+.2f}) "
                  f"计资金费={z.net1.mean()*100:+.3f}%(t{tstat(z.net1):+.2f}) "
                  f"事件平均资金费={z.fund.mean()*100:+.4f}%")

        _fund_eval("D10 SOXL z->SOXL", pos_soxl, f16["SOXL"], ["SOXL"])
        _fund_eval("D08 QQQ z->QQQ", pos_qqq, f16["QQQ"], ["QQQ"])
        _fund_eval("H01 SOXL z->半导体篮子", pos_soxl, sem_basket_fwd, semis)
        _fund_eval("H04 半导体 z->SOXL", pos_sem, f16["SOXL"], ["SOXL"])
    except Exception as e:  # noqa: BLE001
        print(f"  [funding-skip] {type(e).__name__}: {e}")

    print("\n完成。")


if __name__ == "__main__":
    main()
