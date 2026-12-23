"""美股合约 E9 反转虚拟前向跟踪（2026-12-24 起每日记录，不交易）。

背景：RESEARCH 第 40/41 节。E9 预注册「收盘前 1h 强→隔夜延续」为负，反向
（15–16 ET 跌多→隔夜多、涨多→隔夜空，16:00 ET 进 / 次日 10:00 ET 出）是唯一
线索；二次发现高离散日（当日 mean|last1h| > 过去 20 日中位）+ q10% 在主样本
+1.58%/日（t 2.88），但 2026-01~05 时间外样本亏钱（−1.46%/日）。因此本脚本只做
**冻结规则的虚拟前向记录**，从 2026-12-24 起每天追加，不交易、不改参数、不碰 VAL。

跟踪规则（全部冻结，不随结果调参）：
  R1 HD10  : 主 42 宇宙；高离散日；多头 last1h 最低 10%、空头最高 10%，16→次日10，成本 0.2%
  R2 BASE20: 主 42 宇宙；所有交易日；多空各 20%，16→次日10，成本 0.2%（对照）
  R3 QQQZ1 : QQQ 单资产 rolling20 z-score（shift1）；z≤−1 多 / z≥+1 空，16→次日10，单腿成本 0.1%
  R4 QQQZ05: 同上阈值 0.5
  R5 SOXLZ1: SOXL 单资产 rolling20 z-score；z≤−1 多 / z≥+1 空，16→次日10，单腿成本 0.1%
             （iter100 D10；与 R3 事件高度重叠，SOXL 是约 2.5–2.7 倍杠杆放大，单独记录对照）
  R6 SEMIZ1: 半导体篮子（NVDA/AMD/MU/INTC/MRVL/QCOM）last1h 均值 rolling20 z th1，
             方向做 SOXL 隔夜（iter100 H04；成本 0.1%，单资产 SOXL）
另记录：是否美股提前收盘（early_close）与跨长周末/假日（span_days>3），
用于区分正常隔夜样本（eligible=True）与特殊时段（仍然记录但不计正式判读）。

每日数据：增量抓取 Binance Vision daily 1h zip（主 42 品种），写入
user_data/data/external/equity/{SYM}-1h/4h/1d.feather；账本
user_data/paper/equity_forward_ledger.jsonl（入库，每天一行/规则，唯一键 date+rule）。

用法：
  .venv/Scripts/python.exe user_data/scripts/equity_forward.py                 # 更新数据 + 重算/追加账本
  .venv/Scripts/python.exe user_data/scripts/equity_forward.py --no-update     # 只用本地数据重算
  .venv/Scripts/python.exe user_data/scripts/equity_forward.py --register-task --at 09:30
  .venv/Scripts/python.exe user_data/scripts/equity_forward.py --status
  .venv/Scripts/python.exe user_data/scripts/equity_forward.py --unregister
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
from pandas.tseries.holiday import USFederalHolidayCalendar

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fetch_equity_klines import get_bytes, parse_zip_1h, resample_ohlcv, VISION  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent.parent
EQ = ROOT / "user_data" / "data" / "external" / "equity"
SCRIPTS = ROOT / "user_data" / "scripts"
LOGS = ROOT / "user_data" / "logs"
PAPER = ROOT / "user_data" / "paper"
LEDGER = PAPER / "equity_forward_ledger.jsonl"
START_DATE = pd.Timestamp("2026-12-24")
COST_XS = 0.002
COST_ONE = 0.001
EARLY_CLOSE_MMDD = {(11, 27), (12, 24)}
TASK = "equity_forward"


def _setup_console():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass


def load_universe():
    meta = json.loads((EQ / "meta.json").read_text(encoding="utf-8"))
    cut = int(pd.Timestamp("2026-05-19", tz="UTC").timestamp() * 1000)
    sel = [m for m in meta if int(m["onboardDate"]) <= cut]
    return sel


def trading_days(start, end):
    cow = pd.bdate_range(start, end)
    hol = USFederalHolidayCalendar().holidays(start=start, end=end)
    return cow[~cow.isin(hol)]


def latest_day_utc():
    """最近一个已经完整收盘的 UTC 日（Vision daily 包每日 UTC 00 点后才完整）。"""
    return pd.Timestamp.now(tz="UTC").floor("D") - pd.Timedelta(days=1)


def update_data(sel, end_day=None, verbose=True):
    """增量抓取主宇宙 1h daily zip 到最新完整 UTC 日；返回更新品种数。"""
    end_day = end_day or latest_day_utc()
    updated = 0
    for m in sel:
        sym = m["symbol"]
        path = EQ / f"{sym}-1h.feather"
        if not path.exists():
            continue
        old = pd.read_feather(path)
        old["date"] = pd.to_datetime(old["date"], utc=True)
        last_day = old["date"].max().floor("D")
        if old["date"].max() < last_day + pd.Timedelta(hours=22):
            # 最后一天只有半截（例如盘中留下的部分 bar）：丢弃并从该日重抓完整日包
            old = old[old["date"] < last_day]
            day = last_day
        else:
            day = last_day + pd.Timedelta(days=1)
        onboard_floor = pd.Timestamp(int(m["onboardDate"]), unit="ms", tz="UTC").floor("h")
        frames = []
        while day <= end_day:
            url = f"{VISION}/daily/klines/{sym}/1h/{sym}-1h-{day:%Y-%m-%d}.zip"
            try:
                raw = get_bytes(url)
                new = parse_zip_1h(raw)
            except Exception as e:  # noqa: BLE001
                if verbose:
                    print(f"  [fetch-skip] {sym} {day.date()}: {type(e).__name__}", flush=True)
                day += pd.Timedelta(days=1)
                continue
            new = new[(new["date"] >= onboard_floor) & (new["date"] <= day + pd.Timedelta(hours=23))]
            # 只接收完整 24 根 1h bar 的日包（避免半截文件）
            if len(new) < 20 or new["date"].max() < day + pd.Timedelta(hours=22):
                if verbose:
                    print(f"  [partial-skip] {sym} {day.date()} rows={len(new)}", flush=True)
                day += pd.Timedelta(days=1)
                continue
            frames.append(new)
            day += pd.Timedelta(days=1)
        if not frames:
            continue
        h1 = pd.concat([old] + frames, ignore_index=True).drop_duplicates("date").sort_values("date")
        h1["date"] = h1["date"].astype("datetime64[ms, UTC]")
        h4 = resample_ohlcv(h1, "4h"); h4["date"] = h4["date"].astype("datetime64[ms, UTC]")
        d1 = resample_ohlcv(h1, "1D"); d1["date"] = d1["date"].astype("datetime64[ms, UTC]")
        h1.to_feather(path)
        h4.to_feather(EQ / f"{sym}-4h.feather")
        d1.to_feather(EQ / f"{sym}-1d.feather")
        updated += 1
        if verbose:
            print(f"  [updated] {sym}: +{len(frames)}d -> {h1['date'].max()}", flush=True)
    return updated


def load_daily_panel(sel, start_hist="2026-05-18"):
    """从本地 1h 文件构建 ET 日度 open10/15/16 面板。"""
    frames = {}
    for m in sel:
        base = m["base"]
        d = pd.read_feather(EQ / f"{m['symbol']}-1h.feather")
        d["date"] = pd.to_datetime(d["date"], utc=True)
        loc = d["date"].dt.tz_convert("America/New_York")
        d = d.assign(ld=loc.dt.date, lh=loc.dt.hour, lm=loc.dt.minute)
        d = d[d["lm"] == 0]
        op = d.pivot_table(index="ld", columns="lh", values="open", aggfunc="first")
        op.index = pd.to_datetime(op.index)
        frames[base] = op
    dates = sorted(set().union(*[set(f.index) for f in frames.values()]))
    dates = [d for d in dates if d >= pd.Timestamp(start_hist)]
    idx = pd.DatetimeIndex(dates)
    O = {h: pd.DataFrame({b: (frames[b][h].reindex(idx) if h in frames[b].columns else np.nan)
                          for b in frames}, index=idx) for h in (10, 15, 16)}
    return O, idx


def _norm(v):
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return None
    return float(v)


def compute_ledger(sel, start_date=START_DATE, end_date=None, ledger_path=LEDGER):
    """重算 start_date→最新数据的所有规则记录；保留已有 recorded_at。"""
    bases = [m["base"] for m in sel]
    O, idx = load_daily_panel(sel)
    today = pd.Timestamp.now().normalize()
    max_obs = idx.max()
    last_complete = max_obs
    if end_date is None:
        end_date = last_complete
    # 交易日：往前留足窗口历史，往后留足下一交易日查找
    tdays_all = trading_days(pd.Timestamp("2026-05-18"), end_date + pd.Timedelta(days=14))
    nxt = {tdays_all[i]: tdays_all[i + 1] for i in range(len(tdays_all) - 1)}
    sig_all = pd.DataFrame({b: O[16][b] / O[15][b] - 1 for b in bases}, index=idx)
    # 高离散中位数与 RESEARCH 41/iter100 同口径：只在交易日子序列上滚动，不混入周末 bar
    disp_t = sig_all.reindex(tdays_all).abs().mean(axis=1)
    rmed_t = disp_t.rolling(20, min_periods=10).median().shift(1)

    # QQQ z-score（只用交易日子序列，截至前一交易日的历史 std；与 iter100/研究口径一致）
    qqq_sig = sig_all["QQQ"].reindex(tdays_all)
    qqq_sd = qqq_sig.rolling(20, min_periods=10).std().shift(1)
    qqq_z = qqq_sig / qqq_sd
    # SOXL 单资产 z 与半导体篮子 z（同样只用交易日）
    soxl_sig = sig_all["SOXL"].reindex(tdays_all)
    soxl_z = soxl_sig / soxl_sig.rolling(20, min_periods=10).std().shift(1)
    semis = [p for p in ("NVDA", "AMD", "MU", "INTC", "MRVL", "QCOM") if p in sig_all]
    sem_mat = sig_all[semis].reindex(tdays_all)
    sem_cnt = sem_mat.notna().sum(axis=1)
    sem_sig = sem_mat.mean(axis=1).where(sem_cnt >= 3)
    sem_z = sem_sig / sem_sig.rolling(20, min_periods=10).std().shift(1)

    existing = {}
    if ledger_path.exists():
        for line in ledger_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    r = json.loads(line)
                    existing[(r.get("date"), r.get("rule"))] = r
                except Exception:  # noqa: BLE001
                    pass
    now_iso = pd.Timestamp.now(tz="UTC").isoformat(timespec="seconds")
    records = []

    def base_rec(dt, rule, status, **kw):
        nd = nxt.get(dt)
        span = (nd - dt).days if nd is not None else None
        early = (dt.month, dt.day) in EARLY_CLOSE_MMDD
        rec = {
            "date": dt.strftime("%Y-%m-%d"),
            "rule": rule,
            "status": status,
            "entry_ts_utc": (pd.Timestamp(dt).tz_localize("America/New_York").replace(hour=16)).tz_convert("UTC").isoformat(),
            "exit_ts_utc": (pd.Timestamp(nd).tz_localize("America/New_York").replace(hour=10)).tz_convert("UTC").isoformat() if nd is not None else None,
            "next_trading_day": nd.strftime("%Y-%m-%d") if nd is not None else None,
            "span_days": span,
            "early_close": bool(early),
            "eligible": bool((not early) and span is not None and span <= 3),
        }
        rec.update(kw)
        return rec

    signal_days = [d for d in tdays_all if start_date <= d <= end_date]
    for dt in signal_days:
        nd = nxt.get(dt)
        # 当日有效品种
        s = sig_all.loc[dt].dropna() if dt in sig_all.index else pd.Series(dtype=float)
        entry16 = O[16].loc[dt] if dt in O[16].index else None
        exit10 = O[10].loc[nd] if (nd is not None and nd in O[10].index) else None

        # --- R1/R2 横截面 ---
        if len(s) >= 10 and entry16 is not None:
            for rule, q, use_filter in (("R1_HD10", 0.10, True), ("R2_BASE20", 0.20, False)):
                if use_filter:
                    rd = rmed_t.get(dt, np.nan)
                    high = bool(pd.notna(rd) and disp_t.get(dt, np.nan) > rd)
                    active = high
                else:
                    rd = None; high = None; active = True
                key = (dt.strftime("%Y-%m-%d"), rule)
                if not active:
                    rec = base_rec(dt, rule, "filtered_out", disp=float(disp_t.get(dt, np.nan)),
                                   disp_median=rd, longs=[], shorts=[])
                else:
                    n = max(1, int(len(s) * q))
                    o = s.sort_values()
                    longs, shorts = list(o.index[:n]), list(o.index[-n:])
                    rec = base_rec(dt, rule, "pending", q=q, n_universe=int(len(s)), disp=float(disp_t.get(dt, np.nan)),
                                   disp_median=_norm(rd), longs=longs, shorts=shorts,
                                   entry_long=[_norm(entry16.get(x)) for x in longs],
                                   entry_short=[_norm(entry16.get(x)) for x in shorts])
                    if exit10 is not None:
                        fwd = exit10 / entry16 - 1
                        need = longs + shorts
                        if np.isfinite(fwd.reindex(need).to_numpy(dtype=float)).all():
                            gl, gs = fwd[longs].mean(), fwd[shorts].mean()
                            gross = float(gl - gs)
                            rec.update(status="closed", long_leg=float(gl), short_leg=float(gs),
                                       gross=round(gross, 8), net=round(gross - COST_XS, 8),
                                       exit_long=[_norm(exit10.get(x)) for x in longs],
                                       exit_short=[_norm(exit10.get(x)) for x in shorts])
                if key in existing and existing[key].get("recorded_at"):
                    rec["recorded_at"] = existing[key]["recorded_at"]
                else:
                    rec["recorded_at"] = now_iso
                records.append(rec)
        # --- R3/R4 QQQ ---
        if dt in qqq_sig.index and pd.notna(qqq_sig.get(dt)) and pd.notna(qqq_z.get(dt)) and entry16 is not None:
            z = float(qqq_z[dt])
            ent = _norm(entry16.get("QQQ"))
            for rule, th in (("R3_QQQZ1", 1.0), ("R4_QQQZ05", 0.5)):
                pos = 1 if z <= -th else (-1 if z >= th else 0)
                key = (dt.strftime("%Y-%m-%d"), rule)
                st = "flat" if pos == 0 else ("pending" if exit10 is None or "QQQ" not in exit10.index or pd.isna(exit10.get("QQQ")) else "closed")
                rec = base_rec(dt, rule, st, qqq_last1h=float(qqq_sig[dt]), qqq_z=z, threshold=th,
                               position=pos, entry_qqq=ent)
                if pos != 0 and st == "closed":
                    ext = _norm(exit10.get("QQQ"))
                    fwd = ext / ent - 1
                    gross = pos * fwd
                    rec.update(exit_qqq=ext, gross=round(float(gross), 8),
                               net=round(float(gross - COST_ONE), 8))
                if key in existing and existing[key].get("recorded_at"):
                    rec["recorded_at"] = existing[key]["recorded_at"]
                else:
                    rec["recorded_at"] = now_iso
                records.append(rec)
        # --- R5/R6 SOXL 单资产（信号=SOXL z 或 半导体篮子 z，标的都是 SOXL） ---
        if entry16 is not None and "SOXL" in entry16.index:
            ent = _norm(entry16.get("SOXL"))
            ext = _norm(exit10.get("SOXL")) if exit10 is not None and "SOXL" in exit10.index else None
            for rule, zser, zfield, th in (
                ("R5_SOXLZ1", soxl_z, "soxl_z", 1.0),
                ("R6_SEMIZ1", sem_z, "semis_z", 1.0),
            ):
                if dt not in zser.index or pd.isna(zser.get(dt)):
                    continue
                z = float(zser[dt])
                pos = 1 if z <= -th else (-1 if z >= th else 0)
                key = (dt.strftime("%Y-%m-%d"), rule)
                st = "flat" if pos == 0 else ("pending" if (ext is None or pd.isna(ext) or pd.isna(ent)) else "closed")
                rec = base_rec(dt, rule, st, signal_z=z, zfield=zfield, threshold=th,
                               position=pos, entry_soxl=ent)
                if pos != 0 and st == "closed":
                    fwd = ext / ent - 1
                    gross = pos * fwd
                    rec.update(exit_soxl=ext, gross=round(float(gross), 8),
                               net=round(float(gross - COST_ONE), 8))
                if key in existing and existing[key].get("recorded_at"):
                    rec["recorded_at"] = existing[key]["recorded_at"]
                else:
                    rec["recorded_at"] = now_iso
                records.append(rec)
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    with ledger_path.open("w", encoding="utf-8") as f:
        for rec in sorted(records, key=lambda r: (r["date"], r["rule"])):
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return records


def print_summary(records, ledger_path):
    df = pd.DataFrame(records)
    if df.empty:
        print("[summary] 账本为空（可能数据尚未到 start_date）")
        return
    print(f"[summary] ledger={ledger_path} rows={len(df)} dates={df['date'].nunique()} 最新={df['date'].max()}")
    closed = df[df["status"] == "closed"]
    if not closed.empty:
        g = closed.groupby("rule").agg(n=("net", "size"), mean_net=("net", "mean"), win=("net", lambda x: (x > 0).mean()))
        print(g.to_string())
    pending = df[df["status"] == "pending"]
    if not pending.empty:
        print(f"[pending] {len(pending)} rows 待下一交易日 10:00 ET 数据：{pending[['date','rule']].to_dict('records')}")
    # 展示最新 8 条（横截面与单资产规则字段不同，只展示存在的列）
    cols = [c for c in ("date", "rule", "status", "disp", "eligible", "position",
                        "longs", "shorts", "net") if c in df.columns]
    print(df[cols].tail(8).to_string(index=False))


# ---------- Windows 计划任务（每日 09:30 本地时间，用户级 schtasks） ----------
def _sch(args):
    r = subprocess.run(["schtasks.exe"] + args, capture_output=True, text=True)
    return r.returncode, (r.stdout or "") + "\n" + (r.stderr or "")


def _harden_task(task=TASK):
    """关闭电池/空闲停止、去掉 72h 限制（见 paper_restart.py 注释）。"""
    import tempfile
    rc, out = _sch(["/Query", "/TN", task, "/XML"])
    if rc != 0 or "<Task" not in out:
        return False
    xml = out
    for a, b in [
        ("<DisallowStartIfOnBatteries>true</DisallowStartIfOnBatteries>", "<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>"),
        ("<StopIfGoingOnBatteries>true</StopIfGoingOnBatteries>", "<StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>"),
        ("<StopOnIdleEnd>true</StopOnIdleEnd>", "<StopOnIdleEnd>false</StopOnIdleEnd>"),
    ]:
        xml = xml.replace(a, b)
    if "<ExecutionTimeLimit>" in xml:
        import re
        xml = re.sub(r"<ExecutionTimeLimit>.*?</ExecutionTimeLimit>", "<ExecutionTimeLimit>PT0S</ExecutionTimeLimit>", xml)
    else:
        # schtasks 生成的 XML 可能没有该标签，但默认 72h 仍会生效；显式写入无限
        xml = xml.replace("<StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>",
                          "<StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>\n    "
                          "<ExecutionTimeLimit>PT0S</ExecutionTimeLimit>", 1)
    if "<StartWhenAvailable>" not in xml:
        xml = xml.replace("<MultipleInstancesPolicy>",
                          "<StartWhenAvailable>true</StartWhenAvailable>\n    "
                          "<MultipleInstancesPolicy>", 1)
    lines = [ln for ln in xml.splitlines() if ln.strip()]
    txt = "\n".join(lines).replace('encoding="UTF-8"', 'encoding="UTF-16"')
    tmp = Path(tempfile.gettempdir()) / f"_{task}_harden.xml"
    tmp.write_text(txt, encoding="utf-16")
    rc, out = _sch(["/Create", "/TN", task, "/XML", str(tmp), "/F"])
    try:
        tmp.unlink()
    except OSError:
        pass
    return rc == 0


def register_task(at="09:30"):
    LOGS.mkdir(parents=True, exist_ok=True)
    bat = SCRIPTS / "_run_equity_forward.bat"
    bat.write_text(
        "@echo off\r\n"
        f'cd /d "{ROOT}"\r\n'
        f'".venv\\Scripts\\python.exe" user_data\\scripts\\equity_forward.py >> user_data\\logs\\equity_forward.log 2>&1\r\n',
        encoding="utf-8",
    )
    _sch(["/Delete", "/TN", TASK, "/F"])
    rc, out = _sch(["/Create", "/TN", TASK, "/TR", str(bat),
                    "/SC", "DAILY", "/ST", at, "/F"])
    print(out.strip())
    if rc == 0:
        ok = _harden_task(TASK)
        print(f"[task] {TASK} 每日 {at}（本地）注册成功，settings_hardened={ok}")
    else:
        print(f"[task] 注册失败 rc={rc}")


def task_status():
    rc, out = _sch(["/Query", "/TN", TASK, "/V", "/FO", "LIST"])
    print(out.strip() if out.strip() else "[!] 未找到任务")
    try:
        r = subprocess.run([
            "powershell.exe", "-NoProfile", "-Command",
            f"Get-ScheduledTaskInfo -TaskName '{TASK}' | Select-Object LastRunTime,LastTaskResult,NextRunTime | Format-List"
        ], capture_output=True, text=True)
        print((r.stdout or "").strip())
    except Exception:  # noqa: BLE001
        pass


def main():
    _setup_console()
    ap = argparse.ArgumentParser(description="E9 美股反转虚拟前向跟踪")
    ap.add_argument("--no-update", action="store_true", help="不抓取新数据，仅用本地数据重算账本")
    ap.add_argument("--start", default=str(START_DATE.date()), help="账本起始信号日（默认 2026-12-24）")
    ap.add_argument("--end", default=None, help="信号截止日（默认最新数据日）")
    ap.add_argument("--ledger", default=str(LEDGER), help="账本路径")
    ap.add_argument("--register-task", action="store_true")
    ap.add_argument("--at", default="09:30")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--unregister", action="store_true")
    args = ap.parse_args()

    if args.register_task:
        register_task(args.at)
        return
    if args.status:
        task_status()
        return
    if args.unregister:
        rc, out = _sch(["/Delete", "/TN", TASK, "/F"])
        print(out.strip())
        return

    sel = load_universe()
    if not args.no_update:
        n = update_data(sel)
        print(f"[update] 更新 {n}/{len(sel)} 个品种到最新完整 UTC 日", flush=True)
    records = compute_ledger(sel, pd.Timestamp(args.start),
                             pd.Timestamp(args.end) if args.end else None,
                             Path(args.ledger))
    print_summary(records, Path(args.ledger))


if __name__ == "__main__":
    main()
