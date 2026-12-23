"""SOXL/QQQ 隔夜反转第四阶段：入场/出场时间点、信号形成时点与持有期扫描（2026-12-23，探索性）。

背景：RESEARCH 43/44。主口径为「15–16 ET 最后一小时急跌/急涨 → 16:00 ET 反向开仓 →
下一交易日 10:00 ET 平仓」，z 为交易日滚动 20 日、th=1、单腿成本 0.1%。
44 节时点分解显示 80% 收益在 20:00→次日 09:00，且次日 10–16 仍同向延续。本脚本在
**不改变主样本、不碰旧加密 TEST/VAL** 的前提下，系统扫描可提升的时点/持有期：

  一、入场时点（信号固定 15–16，exit 固定次日 10）：16/17/18/19/20/21/22/23 ET 同日晚些
      入场，以及次日 0/6/9 ET 入场；同时给出各小时中位成交额（流动性）。
  二、出场时点（信号固定 15–16，entry 固定 16）：下一交易日 0..23 ET 各整点。
  三、持有期（entry 16）：T+1/2/3/4/5/7/10/15/20 交易日，分别于 10:00 / 16:00 ET 出场；
      另给共同子样本对照、多空腿拆分。
  四、信号形成时点/窗口：不同最后一小时（10–23 ET 各 h−1→h）、不同回看窗口
      （1/2/3/4/6 小时）、不同阈值；观察是否其它时点信号更强。
  五、改进候选的成对检验（相对基线 16→次日10 的配对差值 t、bootstrap CI、前后半段）、
      成本敏感性（0.1/0.2/0.5/1.0%）、跨标的交叉复核（QQQ/SOXL/SOXS/TQQQ/SMH/SPY/
      NVDA/AMD/MRVL）与多空腿。

纪律：全样本 2026-01-02 → 2026-12-22；SOXL 2026-05-15 才上市，无可用的早期时间外；
QQQ 2026-04-06 上市。所有网格都是探索性，不把单格最优当结论，重点看「SOXL 与 QQQ
同时改善 + 前后半段一致 + 成对差值显著 + 跨标的复核」的候选；下一阶段仍以 42 节
R1–R6 冻结虚拟前向账本为准。

用法：.venv/Scripts/python.exe user_data/scripts/equity_timing_holding.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from research_lib import enable_utf8_console  # noqa: E402
from equity_e9_validate import load_all  # noqa: E402
from equity_iter100 import tstat, trading_days  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent.parent
OUT_CSV = ROOT / "user_data" / "paper" / "equity_timing_holding_results.csv"
SPLIT = pd.Timestamp("2026-09-15")
COST = 0.001
TH = 1.0
rng = np.random.default_rng(20261223)

# 常见相关标的（交叉复核用；多数 05-19 后上市）
CROSS = ["SOXL", "QQQ", "SOXS", "TQQQ", "SQQQ", "SMH", "SPY", "NVDA", "AMD", "MRVL", "TXN"]


def _stats(ev):
    if ev is None or len(ev) == 0:
        return dict(n=0, mean=np.nan, t=np.nan, win=np.nan, trim5=np.nan, maxdd=np.nan,
                    worst=np.nan, h1=np.nan, h2=np.nan)
    x = ev["net"].replace([np.inf, -np.inf], np.nan).dropna()
    if len(x) < 2:
        return dict(n=len(x), mean=x.mean() if len(x) else np.nan, t=np.nan, win=np.nan,
                    trim5=np.nan, maxdd=np.nan, worst=x.min() if len(x) else np.nan,
                    h1=np.nan, h2=np.nan)
    mu, sd = x.mean(), x.std(ddof=1)
    eq = (1 + x).cumprod()
    dd = (eq / eq.cummax() - 1).min()
    k = max(1, int(len(x) * .05))
    trim = x.sort_values(ascending=False).iloc[k:].mean() if len(x) > k else np.nan
    h1 = x[x.index < SPLIT]
    h2 = x[x.index >= SPLIT]
    return dict(n=len(x), mean=mu, t=tstat(x), win=(x > 0).mean(), trim5=trim,
                maxdd=dd, worst=x.min(), h1=h1.mean() if len(h1) else np.nan,
                h2=h2.mean() if len(h2) else np.nan)


def _fmt(s):
    return (f"n={s['n']:3d} 均={s['mean']*100:+7.3f}% t={s['t']:+6.2f} 胜={s['win']*100:3.0f}% "
            f"剔5%={s['trim5']*100:+6.3f}% 回撤={s['maxdd']*100:+5.0f}% "
            f"最差={s['worst']*100:+6.2f}% H1={s['h1']*100:+6.2f}% H2={s['h2']*100:+6.2f}%")


class Data:
    def __init__(self):
        self.meta, self.onboard, opens, qvs = load_all()
        self.tdays = trading_days(pd.Timestamp("2026-01-02"), pd.Timestamp("2026-12-22"))
        self.n = len(self.tdays)
        self.opens = opens
        self.qvs = qvs
        self.arr = {}
        self.qarr = {}
        self.z_cache = {}

    def arrays(self, base):
        if base not in self.arr:
            op = self.opens[base].reindex(self.tdays)
            qv = self.qvs[base].reindex(self.tdays)
            a = np.full((self.n, 24), np.nan)
            q = np.full((self.n, 24), np.nan)
            for h in range(24):
                if h in op.columns:
                    a[:, h] = op[h].to_numpy(dtype=float)
                if h in qv.columns:
                    q[:, h] = qv[h].to_numpy(dtype=float)
            self.arr[base] = a
            self.qarr[base] = q
        return self.arr[base], self.qarr[base]

    def sig_z(self, base, start_h, end_h, win=20, min_p=10):
        """信号 = open[end_h]/open[start_h]-1；z 在交易日序列上滚动。"""
        key = (base, start_h, end_h, win, min_p)
        if key not in self.z_cache:
            a, _ = self.arrays(base)
            sig = a[:, end_h] / a[:, start_h] - 1
            s = pd.Series(sig, index=self.tdays)
            z = s / s.rolling(win, min_periods=min_p).std().shift(1)
            self.z_cache[key] = (s, z)
        return self.z_cache[key]

    def events(self, base, z, ent_day=0, ent_h=16, ext_day=1, ext_h=10, th=TH,
               cost=COST, start=None, end=None):
        """信号日 d 的 z；入场在 d+ent_day 交易日 ent_h，出场在 d+ext_day 交易日 ext_h。"""
        a, _ = self.arrays(base)
        zz = z.to_numpy(dtype=float)
        rows = []
        for i in range(self.n):
            d = self.tdays[i]
            if start is not None and d < start:
                continue
            if end is not None and d > end:
                continue
            zi = zz[i]
            if not np.isfinite(zi):
                continue
            pos = 1.0 if zi <= -th else (-1.0 if zi >= th else 0.0)
            if pos == 0:
                continue
            i_e = i + ent_day
            i_x = i + ext_day
            if i_e >= self.n or i_x >= self.n:
                continue
            if i_x < i_e or (i_x == i_e and ext_h <= ent_h):
                continue
            p_e = a[i_e, ent_h]
            p_x = a[i_x, ext_h]
            if not (np.isfinite(p_e) and np.isfinite(p_x) and p_e > 0 and p_x > 0):
                continue
            gr = pos * (p_x / p_e - 1)
            rows.append((d, pos, gr, gr - cost))
        ev = pd.DataFrame(rows, columns=["date", "pos", "gross", "net"]).set_index("date")
        return ev


def _bootstrap_ci(x, n_boot=10000):
    x = np.asarray(pd.Series(x).dropna(), dtype=float)
    if len(x) < 3:
        return np.nan, np.nan, np.nan
    idx = rng.integers(0, len(x), size=(n_boot, len(x)))
    bs = x[idx].mean(axis=1)
    lo, hi = np.percentile(bs, [2.5, 97.5])
    signs = rng.choice([-1.0, 1.0], size=(n_boot, len(x)))
    perm = (np.abs(x) * signs).mean(axis=1)
    p_one = float((perm >= x.mean()).mean())
    return float(lo), float(hi), p_one


def _paired(base_ev, alt_ev, label, out_records=None, kind=""):
    if base_ev is None or alt_ev is None or len(base_ev) == 0 or len(alt_ev) == 0:
        print(f"  [paired] {label:34s} 无共同事件")
        return None
    j = pd.concat([base_ev[["net"]].rename(columns={"net": "base"}),
                   alt_ev[["net"]].rename(columns={"net": "alt"})], axis=1, join="inner")
    if len(j) < 2:
        print(f"  [paired] {label:34s} 共同事件不足 n={len(j)}")
        return None
    d = j["alt"] - j["base"]
    lo, hi, p = _bootstrap_ci(d)
    h1 = d[d.index < SPLIT]
    h2 = d[d.index >= SPLIT]
    print(f"  [成对] {label:34s} n={len(j):3d} 基线={j.base.mean()*100:+7.3f}% 候选={j.alt.mean()*100:+7.3f}% "
          f"Δ={d.mean()*100:+7.3f}% tΔ={tstat(d):+5.2f} Δ>0={(d>0).mean()*100:3.0f}% "
          f"Δ95%=[{lo*100:+.3f}%,{hi*100:+.3f}%] p={p:.4f} "
          f"H1Δ={h1.mean()*100:+6.2f}%(t{tstat(h1):+.2f}) H2Δ={h2.mean()*100:+6.2f}%(t{tstat(h2):+.2f})")
    rec = {"scan": kind, "base": label, "n": len(j), "base_mean": j.base.mean(),
           "alt_mean": j.alt.mean(), "delta": d.mean(), "t_delta": tstat(d),
           "p_perm": p, "b_lo": lo, "b_hi": hi,
           "h1_delta": h1.mean() if len(h1) else np.nan,
           "h2_delta": h2.mean() if len(h2) else np.nan,
           "base_win": (j.base > 0).mean(), "alt_win": (j.alt > 0).mean()}
    if out_records is not None:
        out_records.append(rec)
    return j


def _add_rec(records, scan, base, label, ev, extra=None):
    s = _stats(ev)
    rec = {"scan": scan, "base": base, "label": label, **s}
    if extra:
        rec.update(extra)
    records.append(rec)
    return s


def main():
    enable_utf8_console()
    D = Data()
    records = []
    syms_focus = ["SOXL", "QQQ"]
    print(f"交易日 {D.tdays[0].date()} → {D.tdays[-1].date()}，共 {D.n} 天；成本={COST*100:.1f}%，th={TH}")

    # 预计算主信号 15→16 的 z
    z15 = {}
    for b in syms_focus:
        z15[b] = D.sig_z(b, 15, 16)[1]
    base_ev16_10 = {b: D.events(b, z15[b], ent_day=0, ent_h=16, ext_day=1, ext_h=10) for b in syms_focus}
    base_ev16_16 = {b: D.events(b, z15[b], ent_day=0, ent_h=16, ext_day=1, ext_h=16) for b in syms_focus}

    # ------------------------------------------------------------------
    print("\n" + "=" * 110)
    print("一、入场时点（信号固定 15–16 z th1；出场固定下一交易日 10:00 ET；单腿成本 0.1%）")
    print("=" * 110)
    for b in syms_focus:
        print(f"\n  [{b}] 基线 16:00 → 次日 10:00: {_fmt(_stats(base_ev16_10[b]))}")
        print(f"  {'入场时点':22s} {'n':>3s} {'净均':>8s} {'t':>6s} {'胜率':>4s} {'剔5%':>8s} {'回撤':>6s} {'最差':>7s}   {'成交额中位(日)':>12s}")
        entries = [("当日 16", 0, 16), ("当日 17", 0, 17), ("当日 18", 0, 18), ("当日 19", 0, 19),
                   ("当日 20", 0, 20), ("当日 21", 0, 21), ("当日 22", 0, 22), ("当日 23", 0, 23),
                   ("次日 00", 1, 0), ("次日 06", 1, 6), ("次日 09", 1, 9)]
        for lab, ed, eh in entries:
            ev = D.events(b, z15[b], ent_day=ed, ent_h=eh, ext_day=1, ext_h=10)
            s = _stats(ev)
            qa = D.qarr[b]
            # 该入场时点的日成交额中位数：用信号日 z 有效且触发的事件对应入场日
            idx = [D.tdays.get_loc(d) + ed for d in ev.index if D.tdays.get_loc(d) + ed < D.n]
            medq = np.nanmedian(qa[idx, eh]) if idx else np.nan
            print(f"  {lab:22s} {s['n']:3d} {s['mean']*100:+7.2f}% {s['t']:+6.2f} {s['win']*100:3.0f}% "
                  f"{s['trim5']*100:+7.2f}% {s['maxdd']*100:+5.0f}% {s['worst']*100:+6.2f}%   "
                  f"${medq/1e6 if np.isfinite(medq) else np.nan:10.2f}M")
            _add_rec(records, "entry_time_exit10", b, lab, ev, {"entry_day": ed, "entry_hour": eh,
                                                                 "exit_hour": 10, "hold_days": 1})
        print(f"  -- {b} 相对基线（当日 16）的成对差值 --")
        for lab, ed, eh in entries[1:]:
            ev = D.events(b, z15[b], ent_day=ed, ent_h=eh, ext_day=1, ext_h=10)
            _paired(base_ev16_10[b], ev, f"{b} {lab}→次日10", records, "entry_time_exit10_paired")

    print("\n  -- 入场时点（若出场改为下一交易日 16:00 ET，看延迟入场是否仍保留延续段） --")
    for b in syms_focus:
        print(f"  [{b}] 基线 16→次日16: {_fmt(_stats(base_ev16_16[b]))}")
        for lab, ed, eh in entries:
            ev = D.events(b, z15[b], ent_day=ed, ent_h=eh, ext_day=1, ext_h=16)
            s = _stats(ev)
            print(f"    {lab:16s} {_fmt(s)}")
            _add_rec(records, "entry_time_exit16", b, lab, ev, {"entry_day": ed, "entry_hour": eh,
                                                                  "exit_hour": 16, "hold_days": 1})

    # 各小时中位成交额（全交易日），解释流动性
    print("\n  -- 各整点 ETF 自身 1h 成交额中位数（所有数据日，美元） --")
    print("  小时: " + " ".join(f"{h:>7d}" for h in (0, 6, 9, 10, 15, 16, 17, 18, 19, 20, 21, 22, 23)))
    for b in syms_focus:
        qa = D.qarr[b]
        vals = []
        for h in (0, 6, 9, 10, 15, 16, 17, 18, 19, 20, 21, 22, 23):
            col = qa[:, h]
            med = np.nanmedian(col)
            vals.append(f"{med/1e6:6.1f}M" if np.isfinite(med) else f"{'-':>7s}")
        print(f"  {b:4s}: " + " ".join(vals))

    # ------------------------------------------------------------------
    print("\n" + "=" * 110)
    print("二、出场时点（信号固定 15–16，入场固定当日 16:00 ET；下一交易日各整点 ET）")
    print("=" * 110)
    exit_hours = list(range(0, 24))
    for b in syms_focus:
        print(f"\n  [{b}] 基线 exit=次日10: {_fmt(_stats(base_ev16_10[b]))}")
        rows = []
        for h in exit_hours:
            ev = D.events(b, z15[b], ent_day=0, ent_h=16, ext_day=1, ext_h=h)
            s = _stats(ev)
            rows.append((h, ev, s))
            _add_rec(records, "exit_time", b, f"exit_{h:02d}", ev, {"entry_hour": 16, "exit_hour": h})
        print("  小时   " + "  ".join(f"{h:02d}" for h, _, _ in rows if h in (0, 2, 4, 6, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 20, 23)))
        print("  净均%  " + "  ".join(f"{s['mean']*100:+.2f}" for h, _, s in rows if h in (0, 2, 4, 6, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 20, 23)))
        print("  t      " + "  ".join(f"{s['t']:+.2f}" for h, _, s in rows if h in (0, 2, 4, 6, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 20, 23)))
        print("  胜率%  " + "  ".join(f"{s['win']*100:+.0f}" for h, _, s in rows if h in (0, 2, 4, 6, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 20, 23)))
        print("  剔5%   " + "  ".join(f"{s['trim5']*100:+.2f}" for h, _, s in rows if h in (0, 2, 4, 6, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 20, 23)))
        # 完整的小时表（全部 24 行）打印
        print("  -- 全部整点 --")
        for h, _, s in rows:
            print(f"    exit {h:02d}: {_fmt(s)}")
        # 成对差值 vs exit10
        print(f"  -- {b} 相对 exit=次日10 的成对差值（列出 9/11/12/14/16/20） --")
        for h in (9, 11, 12, 14, 16, 20):
            ev = D.events(b, z15[b], ent_day=0, ent_h=16, ext_day=1, ext_h=h)
            _paired(base_ev16_10[b], ev, f"{b} exit {h:02d} vs 10", records, "exit_time_paired")

    # ------------------------------------------------------------------
    print("\n" + "=" * 110)
    print("三、持有期（信号固定 15–16，入场固定当日 16:00 ET；T+k 交易日于 10:00 / 16:00 ET 出场）")
    print("=" * 110)
    ks = [1, 2, 3, 4, 5, 7, 10, 15, 20]
    for b in syms_focus:
        print(f"\n  [{b}]")
        for ext_h in (10, 16):
            print(f"  出场小时={ext_h:02d}:00 ET：")
            evs = {}
            for k in ks:
                ev = D.events(b, z15[b], ent_day=0, ent_h=16, ext_day=k, ext_h=ext_h)
                evs[k] = ev
                s = _stats(ev)
                print(f"    T+{k:2d}: {_fmt(s)}")
                _add_rec(records, "holding", b, f"T+{k}_exit{ext_h}", ev, {"hold_days": k, "exit_hour": ext_h})
            # 共同子样本（能持有到 T+10 的事件）比较 k=1..10
            common_dates = set(evs[10].index) if len(evs[10]) else set()
            if common_dates:
                print(f"    共同子样本（可到 T+10，n={len(common_dates)}）:")
                for k in [1, 2, 3, 5, 10]:
                    sub = evs[k][evs[k].index.isin(common_dates)]
                    print(f"      T+{k:2d}: {_fmt(_stats(sub))}")
                print("    成对差值 vs T+1（同一共同子样本）:")
                for k in [2, 3, 5, 10]:
                    _paired(evs[1], evs[k], f"{b} T+{k} exit{ext_h} vs T+1", records, "holding_paired")
        # 多空腿：T+1 与 T+5 / T+10（exit 10/16）
        print("  多空腿（net，exit=10 与 exit=16）:")
        for k in (1, 3, 5, 10):
            for ext_h in (10, 16):
                ev = D.events(b, z15[b], ent_day=0, ent_h=16, ext_day=k, ext_h=ext_h)
                for side, sign in (("多", 1.0), ("空", -1.0)):
                    sub = ev[ev["pos"] == sign]
                    s = _stats(sub)
                    print(f"    T+{k:2d} exit{ext_h:02d} {side}腿: {_fmt(s)}")

    # ------------------------------------------------------------------
    print("\n" + "=" * 110)
    print("四、信号形成时点/窗口扫描（entry 在信号末端时点或固定 16:00；exit 次日 10 / 次日 16 ET）")
    print("=" * 110)
    print("\n  -- 4a. 各小时最后一小时信号 h−1→h（在 h 时点入场；exit=次日10:00） --")
    for b in syms_focus:
        print(f"\n  [{b}]")
        print("  信号末端 h  (入场h)   n    净均      t    胜率    剔5%    最差    H1      H2")
        for h in range(10, 24):
            s_, z_ = D.sig_z(b, h - 1, h)
            ev10 = D.events(b, z_, ent_day=0, ent_h=h, ext_day=1, ext_h=10)
            ev16 = D.events(b, z_, ent_day=0, ent_h=h, ext_day=1, ext_h=16)
            s10 = _stats(ev10); s16 = _stats(ev16)
            print(f"  h={h:02d} ({h-1:02d}→{h:02d}) {s10['n']:3d} {s10['mean']*100:+7.2f}% {s10['t']:+6.2f} "
                  f"{s10['win']*100:3.0f}% {s10['trim5']*100:+6.2f}% {s10['worst']*100:+6.2f}% "
                  f"{s10['h1']*100:+6.2f}% {s10['h2']*100:+6.2f}%  | exit16: n={s16['n']:3d} {s16['mean']*100:+7.2f}% t={s16['t']:+6.2f}")
            _add_rec(records, "signal_hour_exit10", b, f"h{h-1}->{h}", ev10, {"signal_end": h, "exit_hour": 10})
            _add_rec(records, "signal_hour_exit16", b, f"h{h-1}->{h}", ev16, {"signal_end": h, "exit_hour": 16})

    print("\n  -- 4b. 回看窗口（末端固定 16:00 ET；entry 16，exit 次日10 / 次日16） --")
    for b in syms_focus:
        print(f"\n  [{b}]")
        for lab, st in [("1h 15→16", 15), ("2h 14→16", 14), ("3h 13→16", 13), ("4h 12→16", 12), ("6h 10→16", 10)]:
            _, z_ = D.sig_z(b, st, 16)
            for ext_h in (10, 16):
                ev = D.events(b, z_, ent_day=0, ent_h=16, ext_day=1, ext_h=ext_h)
                s = _stats(ev)
                print(f"    {lab:10s} exit{ext_h:02d}: {_fmt(s)}")
                _add_rec(records, f"window_exit{ext_h}", b, lab, ev, {"lookback_h": 16 - st, "exit_hour": ext_h})

    print("\n  -- 4c. 阈值敏感性（15→16 信号，entry 16，exit 次日10 / 次日16） --")
    for b in syms_focus:
        print(f"\n  [{b}]")
        for th in (0.5, 0.75, 1.0, 1.25, 1.5):
            for ext_h in (10, 16):
                ev = D.events(b, z15[b], ent_day=0, ent_h=16, ext_day=1, ext_h=ext_h, th=th)
                s = _stats(ev)
                print(f"    th={th:4.2f} exit{ext_h:02d}: {_fmt(s)}")
                _add_rec(records, f"threshold_exit{ext_h}", b, f"th{th}", ev, {"th": th, "exit_hour": ext_h})

    # ------------------------------------------------------------------
    print("\n" + "=" * 110)
    print("五、候选改进的稳健性：成对检验 / 成本压力 / 跨标的复核 / 早期样本")
    print("=" * 110)
    # 固定列出值得关注的候选组合（entry, exit, ext_day）
    candidates = [
        ("延迟入场18→次日10", 0, 18, 1, 10),
        ("延迟入场20→次日10", 0, 20, 1, 10),
        ("延迟入场20→次日16", 0, 20, 1, 16),
        ("次日开盘前09入场→10", 1, 9, 1, 10),
        ("基线入场16→次日16", 0, 16, 1, 16),
        ("基线入场16→次日18", 0, 16, 1, 18),
        ("基线入场16→次日20", 0, 16, 1, 20),
        ("基线入场16→T+2 10", 0, 16, 2, 10),
        ("基线入场16→T+2 16", 0, 16, 2, 16),
        ("基线入场16→T+3 10", 0, 16, 3, 10),
        ("基线入场16→T+3 16", 0, 16, 3, 16),
        ("基线入场16→T+5 10", 0, 16, 5, 10),
        ("基线入场16→T+5 16", 0, 16, 5, 16),
        ("延迟入场20→T+2 16", 0, 20, 2, 16),
    ]
    for b in syms_focus:
        print(f"\n  [{b}] 候选 vs 基线 16→次日10（成对）:")
        b_ev = base_ev16_10[b]
        for lab, ed, eh, xd, xh in candidates:
            ev = D.events(b, z15[b], ent_day=ed, ent_h=eh, ext_day=xd, ext_h=xh)
            _paired(b_ev, ev, f"{b} {lab}", records, "candidate_paired")
            # 成本压力
            print(f"      成本压力 {lab}: " + " ".join(
                f"{c*100:.1f}%={_stats(ev.assign(net=ev['gross']-c))['mean']*100:+.2f}%(t{_stats(ev.assign(net=ev['gross']-c))['t']:+.2f})"
                for c in (0.001, 0.002, 0.005, 0.01)))

    # 跨标的复核：基线 / 次日16 / T+2 16 / 入场20→次日10 / 入场20→次日16
    print("\n  -- 跨标的复核（net 均值% / t / n；各标的用自身 15→16 z th1） --")
    print(f"  {'标的':6s} {'基线16→10':>18s} {'16→次日16':>18s} {'16→T+2 16':>18s} {'20→次日10':>18s} {'20→次日16':>18s}")
    for b in CROSS:
        if b not in D.opens:
            continue
        _, zb = D.sig_z(b, 15, 16)
        cols = []
        for ed, eh, xd, xh in [(0, 16, 1, 10), (0, 16, 1, 16), (0, 16, 2, 16), (0, 20, 1, 10), (0, 20, 1, 16)]:
            ev = D.events(b, zb, ent_day=ed, ent_h=eh, ext_day=xd, ext_h=xh)
            s = _stats(ev)
            cols.append(f"{s['mean']*100:+6.2f}% t{s['t']:+5.2f} n{s['n']:2d}")
            _add_rec(records, "cross_asset", b, f"{eh}->T+{xd}_{xh}", ev, {"entry_hour": eh, "exit_day": xd, "exit_hour": xh})
        print(f"  {b:6s} " + " ".join(f"{c:>18s}" for c in cols))

    # 早期 QQQ 样本（2026-04-06 上市；仅 4-5 月），看候选方向是否不反向
    print("\n  -- 早期样本（发现期前，QQQ 2026-04~05；SOXL 无早期数据） --")
    for lab, ed, eh, xd, xh in [("基线16→次日10", 0, 16, 1, 10), ("16→次日16", 0, 16, 1, 16),
                                ("16→T+2 16", 0, 16, 2, 16), ("20→次日10", 0, 20, 1, 10),
                                ("20→次日16", 0, 20, 1, 16)]:
        ev = D.events("QQQ", z15["QQQ"], ent_day=ed, ent_h=eh, ext_day=xd, ext_h=xh,
                      start=pd.Timestamp("2026-01-01"), end=pd.Timestamp("2026-05-15"))
        print(f"    QQQ 早期 {lab:14s}: {_fmt(_stats(ev))}")

    # ------------------------------------------------------------------
    print("\n" + "=" * 110)
    print("六、延长持有的收益来源、共同样本、多空腿与候选精查")
    print("=" * 110)

    # 6a 分段收益：T 16 → T+1 10 → T+1 16 → T+2 10 → T+2 16 → T+3 10
    print("\n  -- 6a. 逐段 signed 毛收益（信号 15–16；基线事件；entry T 16） --")
    seg_names = ["T16→T+1_10", "T+1_10→16", "T+1_16→T+2_10", "T+2_10→16", "T+2_16→T+3_10"]
    for b in syms_focus:
        a, _ = D.arrays(b)
        rows = []
        for d in base_ev16_10[b].index:
            i = D.tdays.get_loc(d)
            if i + 3 >= D.n:
                continue
            p = [a[i, 16], a[i + 1, 10], a[i + 1, 16], a[i + 2, 10], a[i + 2, 16], a[i + 3, 10]]
            if any(not np.isfinite(v) for v in p):
                continue
            pos = base_ev16_10[b].loc[d, "pos"]
            rows.append([pos * (p[j + 1] / p[j] - 1) for j in range(len(p) - 1)])
        z = pd.DataFrame(rows, columns=seg_names)
        print(f"  [{b}] 事件 n={len(z)}")
        for c in seg_names:
            x = z[c]
            print(f"    {c:18s} 均={x.mean()*100:+.3f}% t={tstat(x):+.2f} 正={(x>0).mean()*100:3.0f}% 最差={x.min()*100:+.2f}%")
        cum = (1 + z).cumprod(axis=1) - 1
        for c in seg_names:
            print(f"    累计到 {c:18s} 均={cum[c].mean()*100:+.3f}% t={tstat(cum[c]):+.2f}")

    # 6b 共同样本的出场小时曲线（16..23 ET，只取出场日小时齐全的事件日）+ 出场时段流动性
    print("\n  -- 6b. 下一交易日 16..23 ET 出场（共同样本：要求出场日 23:00 数据齐全；成对 vs exit=10 用的相同事件子集） --")
    for b in syms_focus:
        a, qa = D.arrays(b)
        ev10 = base_ev16_10[b]
        common = []
        for d in ev10.index:
            i = D.tdays.get_loc(d)
            if i + 1 < D.n and np.isfinite(a[i + 1, 23]) and np.isfinite(a[i + 1, 10]):
                common.append(d)
        print(f"  [{b}] 共同事件 n={len(common)}")
        for h in range(10, 24):
            vals = []
            qvals = []
            for d in common:
                i = D.tdays.get_loc(d)
                p_e = a[i, 16]; p_x = a[i + 1, h]
                if not (np.isfinite(p_e) and np.isfinite(p_x)):
                    continue
                pos = ev10.loc[d, "pos"]
                vals.append(pos * (p_x / p_e - 1) - COST)
                if np.isfinite(qa[i + 1, h]):
                    qvals.append(qa[i + 1, h])
            s = _stats(pd.DataFrame({"net": vals}, index=common[:len(vals)]))
            medq = np.nanmedian(qvals) if qvals else np.nan
            tag = (" <-- base" if h == 10 else "")
            print(f"    exit {h:02d}: {_fmt(s)} 出场小时中位额=${medq/1e6 if np.isfinite(medq) else np.nan:.2f}M{tag}")

    # 6c 候选的多空腿
    print("\n  -- 6c. 候选时点的多空腿（net，单腿成本 0.1%） --")
    for b in syms_focus:
        print(f"  [{b}]")
        for lab, ed, eh, xd, xh in [
            ("16→次日10", 0, 16, 1, 10), ("16→次日16", 0, 16, 1, 16),
            ("16→次日18", 0, 16, 1, 18), ("16→次日20", 0, 16, 1, 20),
            ("16→T+2 10", 0, 16, 2, 10), ("16→T+2 16", 0, 16, 2, 16),
        ]:
            ev = D.events(b, z15[b], ent_day=ed, ent_h=eh, ext_day=xd, ext_h=xh)
            parts = []
            for side, sign in (("多", 1.0), ("空", -1.0)):
                s = _stats(ev[ev["pos"] == sign])
                parts.append(f"{side}: n={s['n']:2d} {s['mean']*100:+6.2f}% t={s['t']:+5.2f} 剔5={s['trim5']*100:+5.2f}% 最差={s['worst']*100:+6.2f}%")
            print(f"    {lab:12s} | " + " | ".join(parts))

    # 6d 跨标的复核：延长持有候选（exit18 / T+2 10）
    print("\n  -- 6d. 跨标的复核：基线 / 16→次日18 / 16→T+2 10（net 均值% / t / n） --")
    print(f"  {'标的':6s} {'16→次日10':>20s} {'16→次日16':>20s} {'16→次日18':>20s} {'16→T+2 10':>20s} {'16→T+2 16':>20s}")
    for b in CROSS:
        if b not in D.opens:
            continue
        _, zb = D.sig_z(b, 15, 16)
        cols = []
        for ed, eh, xd, xh in [(0, 16, 1, 10), (0, 16, 1, 16), (0, 16, 1, 18), (0, 16, 2, 10), (0, 16, 2, 16)]:
            ev = D.events(b, zb, ent_day=ed, ent_h=eh, ext_day=xd, ext_h=xh)
            s = _stats(ev)
            cols.append(f"{s['mean']*100:+6.2f}% t{s['t']:+5.2f} n{s['n']:2d}")
            _add_rec(records, "cross_asset2", b, f"{eh}->T+{xd}_{xh}", ev, {"entry_hour": eh, "exit_day": xd, "exit_hour": xh})
        print(f"  {b:6s} " + " ".join(f"{c:>20s}" for c in cols))

    # 6e 候选精查：exit18 / T+2 10 / T+2 16；去极端、月度聚合、bootstrap、成本压力、成对互比
    print("\n  -- 6e. 候选精查 --")
    cands = [("exit次日16", 0, 16, 1, 16), ("exit次日18", 0, 16, 1, 18),
             ("exit次日20", 0, 16, 1, 20), ("T+2 10", 0, 16, 2, 10),
             ("T+2 16", 0, 16, 2, 16)]
    for b in syms_focus:
        print(f"\n  [{b}]")
        evs = {}
        for lab, ed, eh, xd, xh in cands:
            ev = D.events(b, z15[b], ent_day=ed, ent_h=eh, ext_day=xd, ext_h=xh)
            evs[lab] = ev
            x = ev["net"]
            lo, hi, p = _bootstrap_ci(x)
            print(f"    [{lab}] n={len(x)} 均={x.mean()*100:+.3f}% t={tstat(x):+.2f} "
                  f"bootstrap95%=[{lo*100:+.3f}%,{hi*100:+.3f}%] p_perm={p:.4f}")
            for k in (1, 2, 3, 5):
                y = ev.sort_values("net", ascending=False).iloc[k:]
                if len(y) > 2:
                    print(f"      剔最好{k}: n={len(y)} 均={y.net.mean()*100:+.3f}% t={tstat(y.net):+.2f}")
            m = ev["net"].groupby(ev.index.strftime("%Y-%m")).mean()
            print(f"      月度聚合 {len(m)} 月: 均={m.mean()*100:+.3f}% t={tstat(m):+.2f} 正={int((m>0).sum())}/{len(m)}")
            print("      成本压力: " + " ".join(
                f"{c*100:.1f}%={_stats(ev.assign(net=ev['gross']-c))['mean']*100:+.2f}%(t{_stats(ev.assign(net=ev['gross']-c))['t']:+.2f})"
                for c in (0.001, 0.002, 0.005, 0.01)))
        print("    候选互比（成对）:")
        for alt in ("exit次日16", "exit次日18", "exit次日20", "T+2 16"):
            _paired(evs["T+2 10"], evs[alt], f"{b} {alt} vs T+2 10", records, "candidate_compare")
        _paired(evs["exit次日18"], evs["exit次日20"], f"{b} exit20 vs exit18", records, "candidate_compare")

    # 保存结果
    pd.DataFrame(records).to_csv(OUT_CSV, index=False, encoding="utf-8")
    print(f"\n结果已写 {OUT_CSV}（{len(records)} 行）。")
    print("完成。")


if __name__ == "__main__":
    main()
