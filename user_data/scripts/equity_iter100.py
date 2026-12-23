"""美股合约深度研究 100 轮迭代（2026-12-23，探索性，2026 单年样本）。

背景：RESEARCH 40/41。用户要求「自我研究迭代 100 轮，深度那种，不要敷衍」。
本脚本不是单一参数网格，而是 10 个研究线程 × 10 轮 = 100 轮，全部先写后跑：
  A 核心 E9 反转与分位/条件化
  B 信号形成窗口与微观结构代理
  C 日内时段、入场/出场时点与持有期
  D 市场状态过滤与单资产时序
  E 波动率/成交量/流动性/主动买盘
  F 日频横截面因子（反转/动量/低波/主动买盘）
  G 多日/周频横截面因子与持有期
  H 龙头/板块/ETF 与成分股 lead-lag
  I 日历/星期/月内时点
  J 执行、成本、权重与稳健性压力测试

纪律：
- 样本 2026-05-18 → 2026-12-22（42 品种主宇宙，探索性）；不碰旧加密 TEST/VAL、不写 VAL 台账。
- 事件/横截面成本：单腿往返 0.1%，多空两腿 0.2%；周频同。
- 每轮输出全样本 + 前后半段（2026-09-15 切分）+ 剔最好 5% + 最大回撤/Sharpe。
- 预注册晋级线（探索性）：n≥30、均值>0、t≥1.5、前后半段均正、剔最好5%>0；
  达标仅表示值得进一步验证，不等于可部署（样本仅 7 个月，100 轮有多重检验问题）。
- 结果写 user_data/paper/equity_iter100_results.csv 与日志 user_data/logs/equity_iter100.log。

用法：.venv/Scripts/python.exe user_data/scripts/equity_iter100.py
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
OUT_CSV = ROOT / "user_data" / "paper" / "equity_iter100_results.csv"
COST_XS = 0.002
COST_1 = 0.001
SPLIT = pd.Timestamp("2026-09-15")
ETFS = {"EWY", "EWJ", "QQQ", "SPY", "SOXL"}
HOURS = [9, 10, 11, 12, 13, 14, 15, 16, 17, 18]


def tstat(s):
    s = pd.Series(s).replace([np.inf, -np.inf], np.nan).dropna()
    if len(s) < 2 or s.std(ddof=1) == 0:
        return float("nan")
    return float(s.mean() / s.std(ddof=1) * np.sqrt(len(s)))


def trading_days(start, end):
    cow = pd.bdate_range(start, end)
    hol = USFederalHolidayCalendar().holidays(start=start, end=end)
    return cow[~cow.isin(hol)]


def load_universe():
    meta = json.loads((EQ / "meta.json").read_text(encoding="utf-8"))
    cut = int(pd.Timestamp("2026-05-19", tz="UTC").timestamp() * 1000)
    return [m for m in meta if int(m["onboardDate"]) <= cut]


def build_panels():
    sel = load_universe()
    syms = [m["base"] for m in sel]
    dicts = {}
    for m in sel:
        sym, base = m["symbol"], m["base"]
        d = pd.read_feather(EQ / f"{sym}-1h.feather")
        d["date"] = pd.to_datetime(d["date"], utc=True)
        loc = d["date"].dt.tz_convert("America/New_York")
        d = d.assign(ld=pd.to_datetime(loc.dt.date), lh=loc.dt.hour, lm=loc.dt.minute)
        d = d[d["lm"] == 0]
        op = d.pivot_table(index="ld", columns="lh", values="open", aggfunc="first")
        hi = d.pivot_table(index="ld", columns="lh", values="high", aggfunc="first")
        lo = d.pivot_table(index="ld", columns="lh", values="low", aggfunc="first")
        cl = d.pivot_table(index="ld", columns="lh", values="close", aggfunc="first")
        qv = d.pivot_table(index="ld", columns="lh", values="quote_volume", aggfunc="first")
        tb = d.pivot_table(index="ld", columns="lh", values="taker_buy_quote", aggfunc="first")
        out = pd.DataFrame(index=op.index)
        for h in HOURS:
            if h in op.columns:
                out[f"open{h}"] = op[h]
        for h in (10, 15):
            for nm, mat in (("high", hi), ("low", lo), ("close", cl), ("qv", qv), ("tb", tb)):
                if h in mat.columns:
                    out[f"{nm}{h}"] = mat[h]
        out["qv_day"] = qv.sum(axis=1)
        out["tb_day"] = tb.sum(axis=1)
        # 截至 16:00 ET 已完成的 bar（hour <= 15），避免使用当日 16 点后的未来成交
        cols15 = [c for c in qv.columns if c <= 15]
        out["qv_to16"] = qv[cols15].sum(axis=1)
        out["tb_to16"] = tb[cols15].sum(axis=1)
        dicts[base] = out
    all_dates = sorted(set().union(*[set(v.index) for v in dicts.values()]))
    all_dates = pd.DatetimeIndex([d for d in all_dates if d >= pd.Timestamp("2026-03-01")])
    M = {}
    cols = list(next(iter(dicts.values())).columns)
    for c in cols:
        M[c] = pd.DataFrame({b: dicts[b][c].reindex(all_dates) for b in syms}, index=all_dates)
    return syms, M, all_dates


class Engine:
    def __init__(self, syms, M, all_dates):
        self.syms, self.M = syms, M
        self.tdays = trading_days(pd.Timestamp("2026-05-18"), pd.Timestamp("2026-12-22"))
        self.days = self.tdays[:-1]  # 需要下一交易日 forward 的日子
        self.days_all = self.tdays
        self.nxt = {self.tdays[i]: self.tdays[i + 1] for i in range(len(self.tdays) - 1)}
        # 所有时序滚动/shift 一律在「美股交易日」索引上做：Binance 永续周末也有 1h bar，
        # 若用日历日序列，周一的 shift(1) 会取到周日、rolling20 会混入周末，与 RESEARCH 41 口径不符。
        td = self.tdays
        o10, o11, o13, o14, o15, o16 = [M[f"open{h}"].reindex(td) for h in (10, 11, 13, 14, 15, 16)]
        self.sig1 = o16 / o15 - 1
        self.sig2 = o16 / o14 - 1
        self.sig3 = o16 / o13 - 1
        self.sess = o16 / o10 - 1
        self.open_h = o11 / o10 - 1
        self.rest = o16 / o11 - 1
        self.prev_on = o10 / o16.shift(1) - 1
        self.c2c = o16 / o16.shift(1) - 1
        h15, l15, c15 = [M[x].reindex(td) for x in ("high15", "low15", "close15")]
        self.rng15 = (h15 - l15) / o15
        denom = (h15 - l15).replace(0, np.nan)
        self.cloc15 = (c15 - l15) / denom
        self.eff15 = self.sig1 / self.rng15.replace(0, np.nan)
        qv15 = M["qv15"].reindex(td)
        tb15 = M["tb15"].reindex(td)
        self.vol_shock15 = qv15 / qv15.rolling(20, min_periods=10).median().shift(1)
        self.taker15 = (2 * tb15 - qv15) / qv15.replace(0, np.nan)
        qv_to16 = M["qv_to16"].reindex(td)
        tb_to16 = M["tb_to16"].reindex(td)
        self.taker_day = (2 * tb_to16 - qv_to16) / qv_to16.replace(0, np.nan)
        self.taker5 = self.taker_day.rolling(5, min_periods=3).mean().shift(1)
        self.rv20 = self.c2c.rolling(20, min_periods=10).std().shift(1)
        self.mom5 = o16 / o16.shift(5) - 1
        self.mom20 = o16 / o16.shift(20) - 1
        self.qv_day = M["qv_day"].reindex(td)
        self.qv15_roll = qv15.rolling(20, min_periods=10).median().shift(1)
        self.disp = self.sig1.abs().mean(axis=1)
        self.rmed = self.disp.rolling(20, min_periods=10).median().shift(1)
        self.high_disp = self.disp > self.rmed
        self.mkt_last1h = self.sig1.mean(axis=1)
        self.mkt_overnight = self.prev_on.mean(axis=1)
        self.mkt_5d = self.mom5.mean(axis=1)
        self.mkt_rv20 = self.c2c.mean(axis=1).rolling(20, min_periods=10).std().shift(1)
        self.breadth = (self.sig1 > 0).mean(axis=1)

        # forward matrices (entry hour, exit hour), next trading day
        self.fwd = {}
        for ent in (16, 17, 18):
            for ext in (9, 10, 11, 12, 14, 16):
                df = pd.DataFrame(index=self.days, columns=syms, dtype=float)
                for d in self.days:
                    nd = self.nxt[d]
                    df.loc[d] = (M[f"open{ext}"].loc[nd] / M[f"open{ent}"].loc[d] - 1).values
                self.fwd[(ent, ext)] = df
        # same-day intraday forwards
        self.intra = {}
        for ent, ext in ((16, 17), (17, 18), (10, 11), (11, 16), (10, 16)):
            df = pd.DataFrame(index=self.days_all, columns=syms, dtype=float)
            for d in self.days_all:
                df.loc[d] = (M[f"open{ext}"].loc[d] / M[f"open{ent}"].loc[d] - 1).values
            self.intra[(ent, ext)] = df
        # QQQ z
        q = self.sig1["QQQ"]
        self.qqq_z = q / q.rolling(20, min_periods=10).std().shift(1)
        for p in ("SPY", "SOXL", "NVDA"):
            s = self.sig1[p]
            setattr(self, f"z_{p}", s / s.rolling(20, min_periods=10).std().shift(1))

    # ---------- evaluators ----------
    def _stats(self, ret, gross):
        x = ret.replace([np.inf, -np.inf], np.nan).dropna()
        g = gross.reindex(x.index).replace([np.inf, -np.inf], np.nan).dropna() if gross is not None else x
        if len(x) == 0:
            return None, x, g
        mu, sd = x.mean(), x.std(ddof=1)
        eq = (1 + x).cumprod()
        dd = (eq / eq.cummax() - 1).min()
        k = max(1, int(len(x) * .05))
        trim = x.sort_values(ascending=False).iloc[k:].mean() if len(x) > k else np.nan
        h1, h2 = x[x.index < SPLIT], x[x.index >= SPLIT]
        d = {
            "n": len(x), "mean": mu, "t": tstat(x), "win": (x > 0).mean(),
            "sharpe": mu / sd * np.sqrt(252) if sd else np.nan,
            "maxdd": dd, "trim5": trim,
            "h1_mean": h1.mean() if len(h1) else np.nan, "h1_t": tstat(h1),
            "h2_mean": h2.mean() if len(h2) else np.nan, "h2_t": tstat(h2),
        }
        return d, x, g

    def xs(self, score, fwd, q=0.2, mask=None, long_only=False, short_only=False,
           cost=COST_XS, min_names=8, days=None, winsor=None, weight="ew"):
        days = days if days is not None else self.days
        rows = []
        for dt in days:
            if dt not in score.index or dt not in fwd.index:
                continue
            if mask is not None and not bool(mask.get(dt, False)):
                continue
            s = score.loc[dt].dropna()
            f = fwd.loc[dt]
            s, f = s.align(f, join="inner")
            f = f.dropna(); s = s.reindex(f.index)
            if len(s) < min_names:
                continue
            if winsor is not None:
                lo_, hi_ = s.quantile(winsor), s.quantile(1 - winsor)
                s = s.clip(lo_, hi_)
            n = max(1, int(len(s) * q)); o = s.sort_values()
            lo, hi = o.index[:n], o.index[-n:]
            if weight == "ew":
                if long_only:
                    gr = f[lo].mean(); r = gr - COST_1
                elif short_only:
                    gr = -f[hi].mean(); r = gr - COST_1
                else:
                    gr = f[lo].mean() - f[hi].mean(); r = gr - cost
            elif weight == "rank":
                # continuous rank weights: long half vs short half, dollar-neutral
                rk = o.rank(pct=True)  # 0..1; low score -> low rank -> long
                w = 0.5 - rk
                w = w / w.abs().sum()
                gr = float((w * f.reindex(w.index)).sum())
                r = gr - cost
            else:
                raise ValueError(weight)
            rows.append((dt, r, gr))
        if not rows:
            return None, pd.Series(dtype=float), pd.Series(dtype=float)
        tmp = pd.DataFrame(rows, columns=["date", "ret", "gross"]).set_index("date")
        d, x, g = self._stats(tmp["ret"], tmp["gross"])
        return d, x, g

    def ts(self, pos, fwd_col, cost=COST_1, days=None, symbol="QQQ"):
        days = days if days is not None else self.days
        rows = []
        if isinstance(fwd_col, tuple):
            f = self.fwd[fwd_col][symbol]
        elif isinstance(fwd_col, pd.Series):
            f = fwd_col
        else:
            f = fwd_col[symbol]
        for dt in days:
            if dt not in pos.index or pd.isna(pos.get(dt)):
                continue
            p = float(pos.get(dt))
            if p == 0:
                continue
            ff = f.get(dt, np.nan)
            if pd.isna(ff):
                continue
            gr = p * ff
            rows.append((dt, gr - cost, gr))
        if not rows:
            return None, pd.Series(dtype=float), pd.Series(dtype=float)
        tmp = pd.DataFrame(rows, columns=["date", "ret", "gross"]).set_index("date")
        d, x, g = self._stats(tmp["ret"], tmp["gross"])
        return d, x, g

    def ts_basket(self, pos, basket_fwd, cost=COST_1, days=None):
        days = days if days is not None else self.days
        rows = []
        for dt in days:
            if dt not in pos.index or pd.isna(pos.get(dt)):
                continue
            p = float(pos.get(dt))
            if p == 0:
                continue
            ff = basket_fwd.get(dt, np.nan)
            if pd.isna(ff):
                continue
            gr = p * ff
            rows.append((dt, gr - cost, gr))
        if not rows:
            return None, pd.Series(dtype=float), pd.Series(dtype=float)
        tmp = pd.DataFrame(rows, columns=["date", "ret", "gross"]).set_index("date")
        return self._stats(tmp["ret"], tmp["gross"])

    def mask_series(self, cond):
        return cond.reindex(self.days).fillna(False).astype(bool).to_dict()

    def disp_mask(self):
        return self.high_disp.reindex(self.days).fillna(False).astype(bool).to_dict()


def main():
    enable_utf8_console()
    syms, M, all_dates = build_panels()
    E = Engine(syms, M, all_dates)
    print(f"主宇宙 {len(syms)} | 交易日 {len(E.days)} | 数据 {all_dates.min().date()}→{all_dates.max().date()}")
    results = []
    round_no = 0

    def add(thread, code, desc, d, kind="XS", note=""):
        nonlocal round_no
        round_no += 1
        if d is None:
            print(f"[{round_no:03d}] {code} {desc} -> 0 观察")
            return
        passed = (d["n"] >= 30 and d["mean"] > 0 and d["t"] >= 1.5 and
                  d["h1_mean"] > 0 and d["h2_mean"] > 0 and d["trim5"] > 0)
        row = {"round": round_no, "thread": thread, "code": code, "desc": desc, "kind": kind,
               "passed": bool(passed), **{k: d[k] for k in d}}
        results.append(row)
        print(f"[{round_no:03d}] {code} {desc[:58]:58s} n={d['n']:3d} 均={d['mean']*100:+.3f}% "
              f"t={d['t']:+.2f} H1={d['h1_mean']*100:+.3f}% H2={d['h2_mean']*100:+.3f}% "
              f"剔5%={d['trim5']*100:+.3f}% DD={d['maxdd']*100:+.0f}% {'PASS' if passed else ''}")

    f16, f17, f18 = E.fwd[(16, 10)], E.fwd[(17, 10)], E.fwd[(18, 10)]
    # masks
    hd = E.disp_mask()
    m_down = E.mask_series(E.mkt_last1h < 0)
    m_up = E.mask_series(E.mkt_last1h > 0)
    m_mkt5dn = E.mask_series(E.mkt_5d < 0)
    med_rv = E.mkt_rv20.reindex(E.days).median()
    m_hirv = E.mask_series(E.mkt_rv20 >= med_rv)
    m_brdn = E.mask_series(E.breadth < 0.5)
    m_hd_dn = E.mask_series(E.high_disp & (E.mkt_last1h < 0))
    vol_med15 = E.vol_shock15.reindex(E.days).median()
    m_vshock_hi = E.mask_series(E.vol_shock15 >= vol_med15)
    m_vshock_lo = E.mask_series(E.vol_shock15 < vol_med15)
    rv_med = E.rv20.reindex(E.days).median()
    m_rv_hi = E.mask_series(E.rv20 >= rv_med)
    m_rv_lo = E.mask_series(E.rv20 < rv_med)
    # 流动性分组用「前 20 个交易日均额 shift1」动态排序，避免全样本排名的前视偏差
    liq_prev = E.qv_day.rolling(20, min_periods=10).mean().shift(1)
    top15_dyn = (liq_prev.rank(axis=1, ascending=False) <= 15)
    bot15_dyn = (liq_prev.rank(axis=1, ascending=True) <= 15)
    top15_score = E.sig1.where(top15_dyn)
    bot15_score = E.sig1.where(bot15_dyn)
    pure = [p for p in syms if p not in ETFS]
    exsoxl = [p for p in syms if p != "SOXL"]
    # price sub-panel helper (xs evaluator uses full matrices; use mask? need subuniverse score columns subset)
    def xs_sub(sub, score, fwd, **kw):
        return E.xs(score[sub], fwd[sub], **kw)

    # ================= Thread A: E9 核心与条件化 =================
    add("A 核心反转", "A01", "E9 基线 q20 all days 16→10", *[E.xs(E.sig1, f16, q=0.20)[0]], kind="XS")
    add("A 核心反转", "A02", "E9 q10 all days 16→10", *[E.xs(E.sig1, f16, q=0.10)[0]])
    add("A 核心反转", "A03", "E9 q05 all days 16→10", *[E.xs(E.sig1, f16, q=0.05)[0]])
    add("A 核心反转", "A04", "E9 q20 高离散日 16→10", *[E.xs(E.sig1, f16, q=0.20, mask=hd)[0]])
    add("A 核心反转", "A05", "E9 q10 高离散日 16→10（主候选）", *[E.xs(E.sig1, f16, q=0.10, mask=hd)[0]])
    add("A 核心反转", "A06", "E9 q05 高离散日 16→10", *[E.xs(E.sig1, f16, q=0.05, mask=hd)[0]])
    add("A 核心反转", "A07", "E9 q10 高离散 17→10（延迟1h）", *[E.xs(E.sig1, f17, q=0.10, mask=hd)[0]])
    add("A 核心反转", "A08", "E9 q10 高离散 16→11（晚1h出）", *[E.xs(E.sig1, E.fwd[(16, 11)], q=0.10, mask=hd)[0]])
    add("A 核心反转", "A09", "E9 q10 高离散 只做多头腿", *[E.xs(E.sig1, f16, q=0.10, mask=hd, long_only=True)[0]])
    add("A 核心反转", "A10", "E9 q10 高离散 只做空头腿", *[E.xs(E.sig1, f16, q=0.10, mask=hd, short_only=True)[0]])

    # ================= Thread B: 信号形成与微观结构 =================
    add("B 信号形成", "B01", "last2h (14-16) q10 高离散 反转", *[E.xs(E.sig2, f16, q=0.10, mask=hd)[0]])
    add("B 信号形成", "B02", "last3h (13-16) q10 高离散 反转", *[E.xs(E.sig3, f16, q=0.10, mask=hd)[0]])
    add("B 信号形成", "B03", "全日段 10-16 q10 高离散 反转", *[E.xs(E.sess, f16, q=0.10, mask=hd)[0]])
    add("B 信号形成", "B04", "开盘首小时 10-11 q10 高离散 反转", *[E.xs(E.open_h, f16, q=0.10, mask=hd)[0]])
    add("B 信号形成", "B05", "收盘位置 close_loc15 q10 all 反转", *[E.xs(E.cloc15, f16, q=0.10)[0]])
    add("B 信号形成", "B06", "收盘位置 close_loc15 q10 高离散 反转", *[E.xs(E.cloc15, f16, q=0.10, mask=hd)[0]])
    add("B 信号形成", "B07", "last1h/range 效率 q10 高离散 反转", *[E.xs(E.eff15, f16, q=0.10, mask=hd)[0]])
    add("B 信号形成", "B08", "last1h×log量 shock q10 高离散 反转", *[E.xs(E.sig1 * np.log(E.vol_shock15.clip(lower=.1)), f16, q=0.10, mask=hd)[0]])
    add("B 信号形成", "B09", "last hour 主动买占比 taker15 q10 高离散 反转", *[E.xs(E.taker15, f16, q=0.10, mask=hd)[0]])
    add("B 信号形成", "B10", "last hour 振幅 range15 q10 高离散 反转", *[E.xs(E.rng15, f16, q=0.10, mask=hd)[0]])

    # ================= Thread C: 日内时段与持有期 =================
    add("C 日内时段", "C01", "last1h q10 高离散 16→17 同日", *[E.xs(E.sig1, E.intra[(16, 17)], q=0.10, mask=hd, days=E.days_all)[0]])
    add("C 日内时段", "C02", "last1h q10 高离散 17→18 同日", *[E.xs(E.sig1, E.intra[(17, 18)], q=0.10, mask=hd, days=E.days_all)[0]])
    add("C 日内时段", "C03", "last1h q10 高离散 16→次日12", *[E.xs(E.sig1, E.fwd[(16, 12)], q=0.10, mask=hd)[0]])
    add("C 日内时段", "C04", "last1h q10 高离散 16→次日16（24h）", *[E.xs(E.sig1, E.fwd[(16, 16)], q=0.10, mask=hd)[0]])
    add("C 日内时段", "C05", "last1h q20 all 18→次日10", *[E.xs(E.sig1, f18, q=0.20)[0]])
    add("C 日内时段", "C06", "开盘首小时 10-11 q20 all 延续 11→16", *[E.xs(-E.open_h, E.intra[(11, 16)], q=0.20, days=E.days_all)[0]])
    add("C 日内时段", "C07", "开盘首小时 10-11 q20 all 反转 11→16", *[E.xs(E.open_h, E.intra[(11, 16)], q=0.20, days=E.days_all)[0]])
    add("C 日内时段", "C08", "隔夜 prev_on q20 反转 → 当日 10-16", *[E.xs(E.prev_on, E.intra[(10, 16)], q=0.20, days=E.days_all)[0]])
    add("C 日内时段", "C09", "隔夜 prev_on q20 延续 → 当日 10-16", *[E.xs(-E.prev_on, E.intra[(10, 16)], q=0.20, days=E.days_all)[0]])
    add("C 日内时段", "C10", "last1h q10 all 16→次日12", *[E.xs(E.sig1, E.fwd[(16, 12)], q=0.10)[0]])

    # ================= Thread D: 市场状态与单资产 =================
    add("D 市场状态", "D01", "q10 反转 仅市场 last1h<0", *[E.xs(E.sig1, f16, q=0.10, mask=m_down)[0]])
    add("D 市场状态", "D02", "q10 反转 仅市场 last1h>0", *[E.xs(E.sig1, f16, q=0.10, mask=m_up)[0]])
    add("D 市场状态", "D03", "q10 反转 仅市场5日回报<0", *[E.xs(E.sig1, f16, q=0.10, mask=m_mkt5dn)[0]])
    add("D 市场状态", "D04", "q10 反转 仅市场20日波动高于中位", *[E.xs(E.sig1, f16, q=0.10, mask=m_hirv)[0]])
    add("D 市场状态", "D05", "q10 反转 仅市场宽度<0.5", *[E.xs(E.sig1, f16, q=0.10, mask=m_brdn)[0]])
    add("D 市场状态", "D06", "q10 高离散 且 市场last1h<0", *[E.xs(E.sig1, f16, q=0.10, mask=m_hd_dn)[0]])
    z = E.qqq_z
    add("D 市场状态", "D07", "QQQ rolling z th0.5 隔夜", *[E.ts((z <= -0.5).astype(float) - (z >= 0.5).astype(float), (16, 10))[0]], kind="TS")
    add("D 市场状态", "D08", "QQQ rolling z th1.0 隔夜", *[E.ts((z <= -1.0).astype(float) - (z >= 1.0).astype(float), (16, 10))[0]], kind="TS")
    zs = E.z_SPY
    add("D 市场状态", "D09", "SPY rolling z th1.0 隔夜", *[E.ts((zs <= -1).astype(float) - (zs >= 1).astype(float), (16, 10), symbol="SPY")[0]], kind="TS")
    zx = E.z_SOXL
    add("D 市场状态", "D10", "SOXL rolling z th1.0 隔夜", *[E.ts((zx <= -1).astype(float) - (zx >= 1).astype(float), (16, 10), symbol="SOXL")[0]], kind="TS")

    # ================= Thread E: 波动率/量/流动性 =================
    mkt_vshock = E.vol_shock15.mean(axis=1)
    vshock_med = mkt_vshock.reindex(E.days).median()
    m_dv_hi = E.mask_series(E.high_disp & (mkt_vshock >= vshock_med))
    m_dv_lo = E.mask_series(E.high_disp & (mkt_vshock < vshock_med))
    add("E 量价微结构", "E01", "q10 高离散 仅市场量 shock≥中位", *[E.xs(E.sig1, f16, q=0.10, mask=m_dv_hi)[0]])
    add("E 量价微结构", "E02", "q10 高离散 仅市场量 shock<中位", *[E.xs(E.sig1, f16, q=0.10, mask=m_dv_lo)[0]])
    add("E 量价微结构", "E03", "taker_day 5日均 q20 all 反向", *[E.xs(E.taker5, f16, q=0.20)[0]])
    add("E 量价微结构", "E04", "taker_day 5日均 q20 all 延续", *[E.xs(-E.taker5, f16, q=0.20)[0]])
    add("E 量价微结构", "E05", "q10 高离散 连续 rank 权重", *[E.xs(E.sig1, f16, q=0.10, mask=hd, weight="rank")[0]])
    add("E 量价微结构", "E06", "q10 高离散 剔除 ETF（纯股票）", *[xs_sub(pure, E.sig1, f16, q=0.10, mask=hd)[0]])
    rv_med_x = E.rv20.median(axis=1)
    lowvol_score = E.sig1.where(E.rv20.lt(rv_med_x, axis=0))
    highvol_score = E.sig1.where(E.rv20.ge(rv_med_x, axis=0))
    add("E 量价微结构", "E07", "q10 高离散 仅低波动（每日 rv20 下半）", *[E.xs(lowvol_score, f16, q=0.10, mask=hd)[0]])
    add("E 量价微结构", "E08", "q10 高离散 仅高波动（每日 rv20 上半）", *[E.xs(highvol_score, f16, q=0.10, mask=hd)[0]])
    add("E 量价微结构", "E09", "q10 高离散 仅 top15 流动性（前20日均额）", *[E.xs(top15_score, f16, q=0.10, mask=hd)[0]])
    add("E 量价微结构", "E10", "q10 高离散 仅 bottom15 流动性（前20日均额）", *[E.xs(bot15_score, f16, q=0.10, mask=hd)[0]])

    # ================= Thread F: 日频横截面因子 =================
    add("F 日频因子", "F01", "mom5 反转 q20 all 隔夜", *[E.xs(E.mom5, f16, q=0.20)[0]])
    add("F 日频因子", "F02", "mom5 延续 q20 all 隔夜", *[E.xs(-E.mom5, f16, q=0.20)[0]])
    add("F 日频因子", "F03", "mom20 反转 q20 all 隔夜", *[E.xs(E.mom20, f16, q=0.20)[0]])
    add("F 日频因子", "F04", "mom20 延续 q20 all 隔夜", *[E.xs(-E.mom20, f16, q=0.20)[0]])
    add("F 日频因子", "F05", "低波 rv20 q20 all 隔夜", *[E.xs(E.rv20, f16, q=0.20)[0]])
    add("F 日频因子", "F06", "高波 rv20 q20 all 隔夜", *[E.xs(-E.rv20, f16, q=0.20)[0]])
    add("F 日频因子", "F07", "昨日涨跌 c2c 反转 q20 all 隔夜", *[E.xs(E.c2c, f16, q=0.20)[0]])
    add("F 日频因子", "F08", "昨日涨跌 c2c 延续 q20 all 隔夜", *[E.xs(-E.c2c, f16, q=0.20)[0]])
    add("F 日频因子", "F09", "日频主动买占比 taker_day q20 反向", *[E.xs(E.taker_day, f16, q=0.20)[0]])
    add("F 日频因子", "F10", "日频主动买占比 taker_day q20 延续", *[E.xs(-E.taker_day, f16, q=0.20)[0]])

    # ================= Thread G: 多日/周频与持有期 =================
    # 用日信号持有 3/5 日（16:00 t → 16:00 t+k）近似周频，避免周切分半日不对齐
    def fwd_hold(k):
        df = pd.DataFrame(index=E.days, columns=syms, dtype=float)
        pos = {d: i for i, d in enumerate(E.tdays)}
        for d in E.days:
            i = pos[d]
            if i + k < len(E.tdays):
                nd = E.tdays[i + k]
                df.loc[d] = (M["open16"].loc[nd] / M["open16"].loc[d] - 1).values
        return df
    F3, F5 = fwd_hold(3), fwd_hold(5)
    d3, d5 = E.days[::3], E.days[::5]
    add("G 多日持有", "G01", "E9 last1h q10 高离散 持3日(非重叠)", *[E.xs(E.sig1, F3, q=0.10, mask=hd, days=d3)[0]])
    add("G 多日持有", "G02", "E9 last1h q10 高离散 持5日(非重叠)", *[E.xs(E.sig1, F5, q=0.10, mask=hd, days=d5)[0]])
    add("G 多日持有", "G03", "mom5 反转 q20 持3日(非重叠)", *[E.xs(E.mom5, F3, q=0.20, days=d3)[0]])
    add("G 多日持有", "G04", "mom5 延续 q20 持3日(非重叠)", *[E.xs(-E.mom5, F3, q=0.20, days=d3)[0]])
    add("G 多日持有", "G05", "mom5 反转 q20 持5日(非重叠)", *[E.xs(E.mom5, F5, q=0.20, days=d5)[0]])
    add("G 多日持有", "G06", "mom20 延续 q20 持5日(非重叠)", *[E.xs(-E.mom20, F5, q=0.20, days=d5)[0]])
    add("G 多日持有", "G07", "低波 rv20 q20 持5日(非重叠)", *[E.xs(E.rv20, F5, q=0.20, days=d5)[0]])
    add("G 多日持有", "G08", "高波 rv20 q20 持5日(非重叠)", *[E.xs(-E.rv20, F5, q=0.20, days=d5)[0]])
    add("G 多日持有", "G09", "taker5 反转 q20 持5日(非重叠)", *[E.xs(E.taker5, F5, q=0.20, days=d5)[0]])
    add("G 多日持有", "G10", "taker5 延续 q20 持5日(非重叠)", *[E.xs(-E.taker5, F5, q=0.20, days=d5)[0]])

    # ================= Thread H: Lead-lag / 板块 / ETF =================
    semis = [p for p in ["NVDA", "AMD", "MU", "INTC", "MRVL", "QCOM"] if p in syms]
    mega = [p for p in ["NVDA", "AAPL", "MSFT", "AMZN", "META", "GOOGL", "TSLA"] if p in syms]
    def basket_fwd(sub, k=("entry",)):
        return f16[sub].mean(axis=1)
    def pos_from_z(z, th):
        return (z <= -th).astype(float) - (z >= th).astype(float)
    add("H 板块联动", "H01", "SOXL z th1 → 做多/空 半导体篮子 隔夜", *[E.ts_basket(pos_from_z(E.z_SOXL, 1), basket_fwd(semis))[0]], kind="TS")
    add("H 板块联动", "H02", "QQQ z th1 → 大型科技篮子 隔夜", *[E.ts_basket(pos_from_z(E.qqq_z, 1), basket_fwd(mega))[0]], kind="TS")
    add("H 板块联动", "H03", "SPY z th1 → 全宇宙等权篮子 隔夜", *[E.ts_basket(pos_from_z(E.z_SPY, 1), basket_fwd(syms))[0]], kind="TS")
    # semis basket signal -> SOXL
    sem_sig = E.sig1[semis].mean(axis=1)
    sem_z = sem_sig / sem_sig.rolling(20, min_periods=10).std().shift(1)
    add("H 板块联动", "H04", "半导体篮子 z th1 → SOXL 隔夜", *[E.ts(pos_from_z(sem_z, 1), (16, 10), symbol="SOXL")[0]], kind="TS")
    div = E.sig1["SOXL"] - E.sig1[semis].mean(axis=1)
    div_z = div / div.rolling(20, min_periods=10).std().shift(1)
    add("H 板块联动", "H05", "SOXL 相对半导体篮子背离 z th1 → SOXL 隔夜反转", *[E.ts(pos_from_z(div_z, 1), (16, 10), symbol="SOXL")[0]], kind="TS")
    # QQQ vs constituents dispersion
    qdiv = E.sig1["QQQ"] - E.sig1[syms].mean(axis=1)
    qdiv_z = qdiv / qdiv.rolling(20, min_periods=10).std().shift(1)
    add("H 板块联动", "H06", "QQQ 相对全市场背离 z th1 → QQQ 隔夜", *[E.ts(pos_from_z(qdiv_z, 1), (16, 10), symbol="QQQ")[0]], kind="TS")
    soxl_q10 = E.sig1["SOXL"].rolling(60, min_periods=20).quantile(.1).shift(1)
    soxl_q90 = E.sig1["SOXL"].rolling(60, min_periods=20).quantile(.9).shift(1)
    add("H 板块联动", "H07", "SOXL last1h 历史最低10% → 半导体篮子 隔夜", *[E.ts_basket((E.sig1["SOXL"] <= soxl_q10).astype(float) - (E.sig1["SOXL"] >= soxl_q90).astype(float), basket_fwd(semis))[0]], kind="TS")
    # 板块动量/反转：半导体相对非半导体
    non_semis = [p for p in syms if p not in semis]
    sem_spread = E.sig1[semis].mean(axis=1) - E.sig1[non_semis].mean(axis=1)
    sem_spread_z = sem_spread / sem_spread.rolling(20, min_periods=10).std().shift(1)
    sem_basket_fwd = f16[semis].mean(axis=1) - f16[non_semis].mean(axis=1)
    add("H 板块联动", "H08", "半导体相对非半导体 last1h 背离 z th1 → 板块多空隔夜", *[E.ts_basket(pos_from_z(sem_spread_z, 1), sem_basket_fwd, cost=0.002)[0]], kind="TS")
    add("H 板块联动", "H09", "QQQ 前夜隔夜 → 今日 QQQ 10-16", *[E.ts((E.prev_on["QQQ"] <= E.prev_on["QQQ"].rolling(60, min_periods=20).quantile(.2)).astype(float) - (E.prev_on["QQQ"] >= E.prev_on["QQQ"].rolling(60, min_periods=20).quantile(.8)).astype(float), E.intra[(10, 16)], symbol="QQQ", days=E.days_all)[0]], kind="TS")
    add("H 板块联动", "H10", "SOXL z th1.5 → 半导体篮子 隔夜", *[E.ts_basket(pos_from_z(E.z_SOXL, 1.5), basket_fwd(semis))[0]], kind="TS")

    # ================= Thread I: 日历/星期/月内 =================
    dow = pd.Series(E.days.day_of_week, index=E.days)
    for i, (code, dd, lab) in enumerate([
        ("I01", 0, "周一"), ("I02", 1, "周二"), ("I03", 2, "周三"),
        ("I04", 3, "周四"), ("I05", 4, "周五")]):
        m = E.mask_series(dow == dd)
        add("I 日历效应", code, f"q10 高离散 反转 仅{lab}", *[E.xs(E.sig1, f16, q=0.10, mask=E.mask_series(E.high_disp & (dow == dd)))[0]])
    # 月内首/末交易日
    month_first = pd.Series([d == min([x for x in E.days if x.month == d.month]) for d in E.days], index=E.days)
    month_last = pd.Series([d == max([x for x in E.days if x.month == d.month]) for d in E.days], index=E.days)
    add("I 日历效应", "I06", "q10 高离散 反转 仅月初首日", *[E.xs(E.sig1, f16, q=0.10, mask=E.mask_series(E.high_disp & month_first))[0]])
    add("I 日历效应", "I07", "q10 高离散 反转 仅月末最后日", *[E.xs(E.sig1, f16, q=0.10, mask=E.mask_series(E.high_disp & month_last))[0]])
    add("I 日历效应", "I08", "q20 all 反转 仅周一", *[E.xs(E.sig1, f16, q=0.20, mask=E.mask_series(dow == 0))[0]])
    add("I 日历效应", "I09", "q20 all 反转 仅周五", *[E.xs(E.sig1, f16, q=0.20, mask=E.mask_series(dow == 4))[0]])
    add("I 日历效应", "I10", "q10 高离散 反转 排除周五", *[E.xs(E.sig1, f16, q=0.10, mask=E.mask_series(E.high_disp & (dow != 4)))[0]])

    # ================= Thread J: 压力测试/执行/稳健性 =================
    add("J 压力测试", "J01", "q10 高离散 成本 0.5%", *[E.xs(E.sig1, f16, q=0.10, mask=hd, cost=0.005)[0]])
    add("J 压力测试", "J02", "q10 高离散 18→10 延迟2h", *[E.xs(E.sig1, f18, q=0.10, mask=hd)[0]])
    add("J 压力测试", "J03", "q10 高离散 top15 流动性 17→10", *[E.xs(top15_score, f17, q=0.10, mask=hd)[0]])
    add("J 压力测试", "J04", "q10 高离散 纯股票 17→10", *[xs_sub(pure, E.sig1, f17, q=0.10, mask=hd)[0]])
    add("J 压力测试", "J05", "q10 高离散 信号 winsor 5%", *[E.xs(E.sig1, f16, q=0.10, mask=hd, winsor=0.05)[0]])
    add("J 压力测试", "J06", "q20 高离散 连续 rank 权重", *[E.xs(E.sig1, f16, q=0.20, mask=hd, weight="rank")[0]])
    add("J 压力测试", "J07", "q10 高离散 排除 SOXL", *[xs_sub(exsoxl, E.sig1, f16, q=0.10, mask=hd)[0]])
    add("J 压力测试", "J08", "QQQ z th1 17→10 延迟入场", *[E.ts((E.qqq_z <= -1).astype(float) - (E.qqq_z >= 1).astype(float), (17, 10), symbol="QQQ")[0]], kind="TS")
    add("J 压力测试", "J09", "QQQ z th1.5 隔夜", *[E.ts((E.qqq_z <= -1.5).astype(float) - (E.qqq_z >= 1.5).astype(float), (16, 10), symbol="QQQ")[0]], kind="TS")
    add("J 压力测试", "J10", "q10 高离散 18→11 最保守执行", *[E.xs(E.sig1, E.fwd[(18, 11)], q=0.10, mask=hd)[0]])

    df = pd.DataFrame(results)
    OUT_CSV.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(OUT_CSV, index=False, encoding="utf-8")
    print(f"\n完成 {len(df)} 轮 | 晋级(探索线) {int(df.passed.sum())} 轮 | 结果 -> {OUT_CSV}")
    print("\nTop 15 by full-sample t:")
    cols = ["round", "code", "desc", "n", "mean", "t", "h1_mean", "h2_mean", "trim5", "passed"]
    top = df.sort_values("t", ascending=False).head(15)[cols].copy()
    for c in ("mean", "h1_mean", "h2_mean", "trim5"):
        top[c] = (top[c] * 100).round(3)
    print(top.to_string(index=False))
    print("\nBy thread passed count:")
    print(df.groupby("thread")["passed"].agg(["sum", "count"]).to_string())


if __name__ == "__main__":
    main()
