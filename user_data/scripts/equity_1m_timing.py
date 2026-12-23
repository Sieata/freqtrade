"""SOXL/QQQ 隔夜反转：1 分钟级时点精查（2026-12-23，探索性）。

背景：RESEARCH 43/44 + equity_timing_holding.py 的小时级扫描。小时级显示：
- 只有 15–16 ET 这一小时的急跌/急涨信号有效（其它小时、2–6h 回看窗口都显著更弱）；
- 入场 16:00 的均值最高；延迟到 17/18/20 ET 分别丢掉部分收益；
- 出场从次日 10:00 后移到 16:00/18:00 或持有到 T+2 10:00 均值更高，但 QQQ 不显著、
  延长持有回撤/最差损失明显变大。
本脚本用 Binance Vision 1m 数据把粒度细化到 15/30 分钟，检查：
  一、1m 基线与小时级基线是否一致（价格/事件数/均值核对）。
  二、信号形成窗口精查：15:00/15:15/15:30/15:45→16:00 及 30 分钟信号在不同末端时点。
  三、入场时点精查：16:00/16:15/16:30/16:45/17:00/17:30/18:00/19:00/20:00。
  四、出场时点精查：次日 09:30–20:00 各 15/30 分钟/整点，及 T+2 10:00 / 16:00。
  五、候选的成对检验、去极端、成本压力与流动性（出场分钟成交额）。

数据：SOXLUSDT / QQQUSDT 1m，Binance Vision 月包（当月/12 月退化日包；直连无需代理）。
样本 2026 年单年；SOXL 2026-05-15 上市、QQQ 2026-04-06 上市；不碰加密 TEST/VAL、
不写 VAL 台账、不改变 42 节 R1–R6 冻结规则。1m 数据缓存到
user_data/data/external/equity/1m/（数据目录 gitignored）。

用法：.venv/Scripts/python.exe user_data/scripts/equity_1m_timing.py
"""
from __future__ import annotations

import io
import sys
import time
import urllib.error
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
from research_lib import enable_utf8_console  # noqa: E402
from equity_iter100 import tstat, trading_days  # noqa: E402
from fetch_equity_klines import get_bytes, VISION, parse_zip_1h  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent.parent
DIR1M = ROOT / "user_data" / "data" / "external" / "equity" / "1m"
OUT_CSV = ROOT / "user_data" / "paper" / "equity_1m_timing_results.csv"
SPLIT = pd.Timestamp("2026-09-15")
TH = 1.0
COST = 0.001
END_UTC = pd.Timestamp("2026-12-22 23:00", tz="UTC")
rng = np.random.default_rng(20261223)

BARS = ["SOXL", "QQQ"]
ONBOARD = {"SOXL": "2026-05", "QQQ": "2026-04"}
# 需要的本地时间（America/New_York）
SIGNAL_START_16 = [("14:00", 14, 0), ("14:30", 14, 30), ("15:00", 15, 0),
                   ("15:15", 15, 15), ("15:30", 15, 30), ("15:45", 15, 45)]
ENTRY_FINE = [("16:00", 16, 0), ("16:15", 16, 15), ("16:30", 16, 30), ("16:45", 16, 45),
              ("17:00", 17, 0), ("17:30", 17, 30), ("18:00", 18, 0),
              ("19:00", 19, 0), ("20:00", 20, 0)]
EXIT_FINE = [("09:30", 9, 30), ("09:45", 9, 45), ("10:00", 10, 0), ("10:15", 10, 15),
             ("10:30", 10, 30), ("10:45", 10, 45), ("11:00", 11, 0), ("11:30", 11, 30),
             ("12:00", 12, 0), ("13:00", 13, 0), ("14:00", 14, 0), ("15:00", 15, 0),
             ("15:30", 15, 30), ("16:00", 16, 0), ("16:30", 16, 30), ("17:00", 17, 0),
             ("17:30", 17, 30), ("18:00", 18, 0), ("18:30", 18, 30), ("19:00", 19, 0),
             ("19:30", 19, 30), ("20:00", 20, 0)]
SIG30_ENDS = [("15:00", 15, 0), ("15:30", 15, 30), ("16:00", 16, 0), ("16:30", 16, 30),
              ("17:00", 17, 0), ("17:30", 17, 30), ("18:00", 18, 0), ("18:30", 18, 30),
              ("19:00", 19, 0), ("19:30", 19, 30), ("20:00", 20, 0)]
ALL_TIMES = {}
for grp in (SIGNAL_START_16, ENTRY_FINE, EXIT_FINE, SIG30_ENDS):
    for lab, h, m in grp:
        ALL_TIMES[lab] = (h, m)
ALL_TIMES.setdefault("16:00", (16, 0))
TIMES = sorted(ALL_TIMES.values())
TLAB = {f"{h:02d}:{m:02d}": (h, m) for h, m in TIMES}


def _download_1m(base: str) -> pd.DataFrame:
    sym = f"{base}USDT"
    DIR1M.mkdir(parents=True, exist_ok=True)
    path = DIR1M / f"{base}-1m.feather"
    if path.exists():
        d = pd.read_feather(path)
        if len(d) and pd.Timestamp(d["date"].max()) >= END_UTC - pd.Timedelta(minutes=1):
            return d
    start_p = pd.Period(ONBOARD[base], freq="M")
    end_p = pd.Period("2026-11", freq="M")
    frames = []
    m = start_p
    while m <= end_p:
        url = f"{VISION}/monthly/klines/{sym}/1m/{sym}-1m-{m}.zip"
        try:
            d = parse_zip_1h(get_bytes(url))
            frames.append(d)
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
            print(f"    [warn] {sym} 月包 404 {m}")
        m += 1
    # 2026-12：月包可能尚未生成，逐日抓
    got_dec = False
    url = f"{VISION}/monthly/klines/{sym}/1m/{sym}-1m-2026-12.zip"
    try:
        frames.append(parse_zip_1h(get_bytes(url)))
        got_dec = True
    except urllib.error.HTTPError:
        got_dec = False
    if not got_dec:
        d = pd.Timestamp("2026-12-01")
        while d <= pd.Timestamp("2026-12-22"):
            url = f"{VISION}/daily/klines/{sym}/1m/{sym}-1m-{d:%Y-%m-%d}.zip"
            try:
                frames.append(parse_zip_1h(get_bytes(url)))
            except urllib.error.HTTPError as e:
                if e.code != 404:
                    raise
            d += pd.Timedelta(days=1)
    if not frames:
        raise RuntimeError(f"no 1m data for {sym}")
    df = pd.concat(frames, ignore_index=True)
    df = df[["date", "open", "high", "low", "close", "quote_volume"]].copy()
    df = df.drop_duplicates("date").sort_values("date")
    df = df[(df["date"] <= END_UTC)]
    df = df.reset_index(drop=True)
    df.to_feather(path)
    return df


class MinutePanel:
    def __init__(self, bases):
        self.tdays = trading_days(pd.Timestamp("2026-01-02"), pd.Timestamp("2026-12-22"))
        self.n = len(self.tdays)
        self.P = {}
        self.Q = {}
        self.raw = {}
        for b in bases:
            df = _download_1m(b)
            self.raw[b] = df
            s_open = df.set_index("date")["open"]
            s_qv = df.set_index("date")["quote_volume"]
            P = np.full((self.n, len(TIMES)), np.nan)
            Q = np.full((self.n, len(TIMES)), np.nan)
            # 预计算每个交易日、每个时刻的 UTC timestamp（按纽约时区）
            for i, d in enumerate(self.tdays):
                base_local = pd.Timestamp(d.date())
                for j, (h, m) in enumerate(TIMES):
                    loc = base_local + pd.Timedelta(hours=h, minutes=m)
                    ts = loc.tz_localize("America/New_York").tz_convert("UTC")
                    try:
                        P[i, j] = s_open.loc[ts]
                        Q[i, j] = s_qv.loc[ts]
                    except KeyError:
                        pass
            self.P[b] = P
            self.Q[b] = Q

    def col(self, lab):
        return TIMES.index(ALL_TIMES[lab])

    def z(self, b, start_lab, end_lab, win=20, min_p=10):
        P = self.P[b]
        sig = P[:, self.col(end_lab)] / P[:, self.col(start_lab)] - 1
        s = pd.Series(sig, index=self.tdays)
        return s / s.rolling(win, min_periods=min_p).std().shift(1)

    def events(self, b, z, ent_day=0, ent_lab="16:00", ext_day=1, ext_lab="10:00",
               th=TH, cost=COST, start=None, end=None):
        P = self.P[b]
        zz = z.to_numpy(dtype=float)
        je = self.col(ent_lab)
        jx = self.col(ext_lab)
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
            ie, ix = i + ent_day, i + ext_day
            if ie >= self.n or ix >= self.n:
                continue
            # 同一日时要求出场时刻晚于入场时刻
            if ix == ie and ALL_TIMES[ext_lab] <= ALL_TIMES[ent_lab]:
                continue
            pe, px = P[ie, je], P[ix, jx]
            if not (np.isfinite(pe) and np.isfinite(px) and pe > 0 and px > 0):
                continue
            gr = pos * (px / pe - 1)
            rows.append((d, pos, gr, gr - cost))
        return pd.DataFrame(rows, columns=["date", "pos", "gross", "net"]).set_index("date")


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
    h1, h2 = x[x.index < SPLIT], x[x.index >= SPLIT]
    return dict(n=len(x), mean=mu, t=tstat(x), win=(x > 0).mean(), trim5=trim,
                maxdd=dd, worst=x.min(), h1=h1.mean() if len(h1) else np.nan,
                h2=h2.mean() if len(h2) else np.nan)


def _fmt(s):
    return (f"n={s['n']:3d} 均={s['mean']*100:+7.3f}% t={s['t']:+6.2f} 胜={s['win']*100:3.0f}% "
            f"剔5%={s['trim5']*100:+6.3f}% 回撤={s['maxdd']*100:+5.0f}% "
            f"最差={s['worst']*100:+6.2f}% H1={s['h1']*100:+6.2f}% H2={s['h2']*100:+6.2f}%")


def _bootstrap_ci(x, n_boot=10000):
    x = np.asarray(pd.Series(x).dropna(), dtype=float)
    if len(x) < 3:
        return np.nan, np.nan, np.nan
    idx = rng.integers(0, len(x), size=(n_boot, len(x)))
    bs = x[idx].mean(axis=1)
    lo, hi = np.percentile(bs, [2.5, 97.5])
    signs = rng.choice([-1.0, 1.0], size=(n_boot, len(x)))
    p = float(((np.abs(x) * signs).mean(axis=1) >= x.mean()).mean())
    return float(lo), float(hi), p


def _paired(base_ev, alt_ev, label, records, kind=""):
    if base_ev is None or alt_ev is None or len(base_ev) == 0 or len(alt_ev) == 0:
        print(f"  [成对] {label:36s} 无共同事件")
        return
    j = pd.concat([base_ev[["net"]].rename(columns={"net": "base"}),
                   alt_ev[["net"]].rename(columns={"net": "alt"})], axis=1, join="inner")
    if len(j) < 2:
        print(f"  [成对] {label:36s} 共同事件不足 n={len(j)}")
        return
    d = j["alt"] - j["base"]
    lo, hi, p = _bootstrap_ci(d)
    h1, h2 = d[d.index < SPLIT], d[d.index >= SPLIT]
    print(f"  [成对] {label:36s} n={len(j):3d} 基线={j.base.mean()*100:+7.3f}% 候选={j.alt.mean()*100:+7.3f}% "
          f"Δ={d.mean()*100:+7.3f}% tΔ={tstat(d):+5.2f} Δ>0={(d>0).mean()*100:3.0f}% "
          f"Δ95%=[{lo*100:+.3f}%,{hi*100:+.3f}%] p={p:.4f} "
          f"H1Δ={h1.mean()*100:+6.2f}%(t{tstat(h1):+.2f}) H2Δ={h2.mean()*100:+6.2f}%(t{tstat(h2):+.2f})")
    records.append({"scan": kind, "base": label, "n": len(j), "base_mean": j.base.mean(),
                    "alt_mean": j.alt.mean(), "delta": d.mean(), "t_delta": tstat(d), "p_perm": p,
                    "b_lo": lo, "b_hi": hi, "h1_delta": h1.mean() if len(h1) else np.nan,
                    "h2_delta": h2.mean() if len(h2) else np.nan})


def _add(records, scan, base, label, ev, extra=None):
    s = _stats(ev)
    rec = {"scan": scan, "base": base, "label": label, **s}
    if extra:
        rec.update(extra)
    records.append(rec)
    return s


def main():
    enable_utf8_console()
    t0 = time.time()
    print("加载 1m 数据（首次需下载 Binance Vision 月包/日包）...")
    MP = MinutePanel(BARS)
    for b in BARS:
        df = MP.raw[b]
        print(f"  {b}: 1m 行数={len(df)} 范围={df['date'].min()} → {df['date'].max()}")
    print(f"  加载耗时 {time.time()-t0:.1f}s；交易日={MP.n}")
    records = []

    # 一、基线与覆盖核对
    print("\n" + "=" * 112)
    print("一、1m 与小时级基线的核对（15:00→16:00 信号，16:00 入场，次日 10:00 出场）")
    print("=" * 112)
    z16 = {b: MP.z(b, "15:00", "16:00") for b in BARS}
    base = {b: MP.events(b, z16[b], ent_day=0, ent_lab="16:00", ext_day=1, ext_lab="10:00") for b in BARS}
    for b in BARS:
        print(f"  [{b}] 1m 基线: {_fmt(_stats(base[b]))}")
        _add(records, "baseline", b, "1m_15-16_16->next10", base[b])
    # 抽样价格核对（与小时级缓存对比）
    try:
        from equity_e9_validate import load_all
        _, _, opens, _ = load_all()
        for b, dcode, ncode in [("SOXL", "2026-11-20", "2026-11-23"), ("QQQ", "2026-11-20", "2026-11-23")]:
            i = MP.tdays.get_loc(pd.Timestamp(dcode))
            ni = MP.tdays.get_loc(pd.Timestamp(ncode))
            p16 = MP.P[b][i, MP.col("16:00")]
            p10 = MP.P[b][ni, MP.col("10:00")]
            h16 = opens[b].loc[pd.Timestamp(dcode), 16]
            h10 = opens[b].loc[pd.Timestamp(ncode), 10]
            print(f"  核对 {b} {dcode} 16:00: 1m={p16:.4f} 1h={h16:.4f} | 次日10:00: 1m={p10:.4f} 1h={h10:.4f}")
    except Exception as e:  # noqa: BLE001
        print(f"  [核对失败] {type(e).__name__}: {e}")

    # 二、信号形成窗口精查
    print("\n" + "=" * 112)
    print("二、信号形成窗口（精查）：入场固定 16:00，出场次日 10:00 ET；单腿成本 0.1%")
    print("=" * 112)
    for b in BARS:
        print(f"\n  [{b}] start→16:00 窗口（exit=次日10）")
        for lab, h, m in SIGNAL_START_16:
            z = MP.z(b, lab, "16:00")
            ev = MP.events(b, z, ent_day=0, ent_lab="16:00", ext_day=1, ext_lab="10:00")
            s = _stats(ev)
            print(f"    {lab}→16:00  {_fmt(s)}")
            _add(records, "signal_window", b, f"{lab}->16:00", ev, {"window_min": 16 * 60 - (h * 60 + m)})
        print(f"  [{b}] 30 分钟信号在末端时点 h 入场（h-30m→h；exit=次日10）")
        for lab, h, m in SIG30_ENDS:
            start_min = h * 60 + m - 30
            sl = f"{start_min // 60:02d}:{start_min % 60:02d}"
            z = MP.z(b, sl, lab)
            ev = MP.events(b, z, ent_day=0, ent_lab=lab, ext_day=1, ext_lab="10:00")
            s = _stats(ev)
            print(f"    {sl}→{lab}  {_fmt(s)}")
            _add(records, "signal_30m_end", b, f"{sl}->{lab}", ev, {"signal_end": lab})

    # 三、入场时点精查
    print("\n" + "=" * 112)
    print("三、入场时点精查（信号固定 15:00→16:00；出场固定下一交易日 10:00 ET）")
    print("=" * 112)
    for b in BARS:
        print(f"\n  [{b}] 基线 16:00→次日10:00: {_fmt(_stats(base[b]))}")
        for lab, h, m in ENTRY_FINE:
            ev = MP.events(b, z16[b], ent_day=0, ent_lab=lab, ext_day=1, ext_lab="10:00")
            s = _stats(ev)
            print(f"    入场 {lab}: {_fmt(s)}")
            _add(records, "entry_fine", b, lab, ev, {"entry": lab})
            if lab != "16:00":
                _paired(base[b], ev, f"{b} 入场{lab} vs 16:00", records, "entry_fine_paired")

    # 四、出场时点精查
    print("\n" + "=" * 112)
    print("四、出场时点精查（信号固定 15:00→16:00，入场固定当日 16:00 ET）")
    print("=" * 112)
    for b in BARS:
        print(f"\n  [{b}] 基线 exit=次日10:00: {_fmt(_stats(base[b]))}")
        print("  下一交易日出场:")
        print("    时刻     n    净均      t    胜率    剔5%    回撤   最差   出场分钟中位额")
        for lab, h, m in EXIT_FINE:
            j = MP.col(lab)
            ev = MP.events(b, z16[b], ent_day=0, ent_lab="16:00", ext_day=1, ext_lab=lab)
            s = _stats(ev)
            # 出场分钟成交额中位数（事件对应出场日）
            qvals = []
            for d in ev.index:
                i = MP.tdays.get_loc(d)
                if i + 1 < MP.n and np.isfinite(MP.Q[b][i + 1, j]):
                    qvals.append(MP.Q[b][i + 1, j])
            medq = np.nanmedian(qvals) if qvals else np.nan
            print(f"    {lab}  {s['n']:3d} {s['mean']*100:+7.3f}% {s['t']:+6.2f} {s['win']*100:3.0f}% "
                  f"{s['trim5']*100:+6.3f}% {s['maxdd']*100:+5.0f}% {s['worst']*100:+6.2f}%  "
                  f"${medq/1e3 if np.isfinite(medq) else np.nan:8.1f}K")
            _add(records, "exit_fine", b, lab, ev, {"exit": lab, "med_qv": medq})
        # T+2 10:00 / 16:00
        for lab in ("10:00", "16:00"):
            ev = MP.events(b, z16[b], ent_day=0, ent_lab="16:00", ext_day=2, ext_lab=lab)
            print(f"    T+2 {lab}: {_fmt(_stats(ev))}")
            _add(records, "holding_fine", b, f"T+2_{lab}", ev, {"exit_day": 2, "exit": lab})
        print(f"  [{b}] 相对 exit=次日10 的成对检验（挑 9:30/10:30/12:00/15:00/16:00/16:30/17:00/18:00/19:00/20:00/T+2 10:00）:")
        for lab in ("09:30", "10:30", "12:00", "15:00", "16:00", "16:30", "17:00", "18:00", "19:00", "20:00"):
            ev = MP.events(b, z16[b], ent_day=0, ent_lab="16:00", ext_day=1, ext_lab=lab)
            _paired(base[b], ev, f"{b} exit {lab} vs 10:00", records, "exit_fine_paired")
        ev = MP.events(b, z16[b], ent_day=0, ent_lab="16:00", ext_day=2, ext_lab="10:00")
        _paired(base[b], ev, f"{b} T+2 10:00 vs T+1 10:00", records, "holding_fine_paired")

    # 五、候选精查（若信号窗口有突出候选，也在下面固定检查 exit 16/18 与信号窗口）
    print("\n" + "=" * 112)
    print("五、候选精查：去极端 / 月度聚合 / bootstrap / 成本压力 / 多空腿")
    print("=" * 112)
    cands = {}
    for b in BARS:
        print(f"\n  [{b}]")
        for name, ev in [
            ("1m基线 15-16 → 次日10", base[b]),
            ("1m基线 → 次日16", MP.events(b, z16[b], ent_day=0, ent_lab="16:00", ext_day=1, ext_lab="16:00")),
            ("1m基线 → 次日18", MP.events(b, z16[b], ent_day=0, ent_lab="16:00", ext_day=1, ext_lab="18:00")),
            ("1m基线 → T+2 10", MP.events(b, z16[b], ent_day=0, ent_lab="16:00", ext_day=2, ext_lab="10:00")),
            ("15:30-16:00信号 → 次日10", MP.events(b, MP.z(b, "15:30", "16:00"), ent_day=0, ent_lab="16:00", ext_day=1, ext_lab="10:00")),
            ("15:45-16:00信号 → 次日10", MP.events(b, MP.z(b, "15:45", "16:00"), ent_day=0, ent_lab="16:00", ext_day=1, ext_lab="10:00")),
        ]:
            ev = ev if len(ev) else ev
            cands[(b, name)] = ev
            x = ev["net"]
            if len(x) < 3:
                print(f"    [{name}] n={len(x)} 样本不足")
                continue
            lo, hi, p = _bootstrap_ci(x)
            print(f"    [{name}] n={len(x)} 均={x.mean()*100:+.3f}% t={tstat(x):+.2f} 胜={(x>0).mean()*100:.0f}% "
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
            # 注意：15:30/15:45 窗口的事件多为 15–16 基线的子集，不做与基线的成对比较
            # （重叠事件收益相同，子集以外事件无法成对）。

    pd.DataFrame(records).to_csv(OUT_CSV, index=False, encoding="utf-8")
    print(f"\n结果已写 {OUT_CSV}（{len(records)} 行）。")
    print("完成。")


if __name__ == "__main__":
    main()
