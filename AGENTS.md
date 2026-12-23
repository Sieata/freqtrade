# AGENTS.md — 本仓库工作常识（给 AI 会话 / 新会话速查）

> 详细版（症状→根因→解法）：`user_data/docs/ENGINEERING_NOTES.md`。
> 策略研究纪律：`user_data/docs/STRATEGY_WORKFLOW.md`；研究结论与失败记录：`user_data/docs/RESEARCH.md`（顶部「当前状态」= 一页总览）。

## 项目方向（2026-10-07 起：收缩，挖出可用策略）

- **目标只有一个**：把 WeekendReverseV2（引擎）+ OIFlushV2（唯一过 Tier B 的臂）推到可实盘。
- 在用策略 4 个：V2、OIFlushV2、FundingSqueezeV1L / BigMoveV1。其余在 `strategies/archive/`。
  **paper forward-test 自 2026-11-08 起在本机运行**（V2:8080 / OI:8082，Task Scheduler 承载，
  见下节「常用命令」）。2026-10-19 检查时三个 dry-run db 还全零交易，当时「从未运行 / 证据只有回测」
  的结论已过期；现在 V2 有持仓与成交、OI 尚未开仓。
- **已收线，未经用户明确要求不得重启**：新策略族搜索、套利/市场中性（含 H8c 模拟器）、单品种 CTA、
  合成期权。对应脚本在 `user_data/scripts/archive/`（未迁移 research_lib，复用前先迁移）。
- 不再扩建分析框架；工具层只做维护（bug 修复 + 单测）。

## 环境

- Python 一律用 `.venv/bin/python`（uv 管理，Python 3.12；系统 python3 是 3.9 且无依赖，别用）。
  **Windows 设备是 `.venv/Scripts/python.exe`**；默认编码 cp936，脚本里所有文本读写必须显式
  `encoding="utf-8"`（池文件中文注释 / 报告 ✅ 在 GBK 下直接崩，2026-10-07 已全量补齐）。
- 验证环境：`.venv/bin/python -c "import talib, talib.abstract, pandas, ccxt, freqtrade; import freqtrade.optimize.backtesting"`
- 本仓库已入 git：K 线/funding/mark 数据在 `user_data/data/binance/futures/`，clone 后离线可回测，**不要重复下载全量数据**。

## 网络（国内网络，Clash 代理）

- binance API 国内一般需代理。`refresh_all.sh` 与 `oi_accumulate.py` 会自动探测 `127.0.0.1:7897`，
  不通则直连；临时命令仍可手动
  `export https_proxy=http://127.0.0.1:7897 http_proxy=http://127.0.0.1:7897`。
- **download-data 必须带 `--config`（2026-11-08 修复）**：用命令行 `--exchange binance` 构造 exchange
  时 freqtrade 不套 config 的 `ccxt_config.aiohttp_trust_env`，国内代理下必报 ExchangeNotAvailable、
  K 线增量静默停更。`ensure-data.sh` 已加 config_perpetual.json；手敲 download-data 同理带上它。
- WAF 403 主要拦 funding 的老 startTime 查询：历史从 data.binance.vision 补（`user_data/scripts/import_funding_vision.py`，直连无需代理），近期增量走 API。批量拉取时 funding 端点会被整体临时封锁几分钟（连近期增量也 403），等几分钟小批量重试即可；vision 无 funding 每日包，个别月份 zip 缺件会留空洞（BNB 2025-11 先例），完整性检查看相邻间隔 >3 天。
- GitHub SSH 22 直连正常，push 不需要代理。
- 数据更新：`./ensure-data.sh`（增量；FT_PROXY 环境变量可覆盖代理）；跑完接 `data_check.py`
  校验接缝。2026-09-21 起全套 `.sh` 工具为纯 bash 内建 + venv python 实现。

## 常用命令

```bash
# 数据（每会话）：一条命令完成 K线/funding + OI + metrics + 接缝校验；默认只保鲜 TOP10
./refresh_all.sh                                                     # 自动探测代理（7897 可用则走代理，否则直连）；FT_PROXY 可覆盖
./refresh_all.sh --pool core                                         # 换池：top10/top5/top2/core/volume（只作用于 K线与校验）
.\refresh.ps1 [--pool core]                                          # Windows PowerShell 等价入口（内部调用 refresh_all.sh）
.venv/bin/python user_data/scripts/data_check.py --pools top10       # 单独校验；退出码 1 = 有缺口/重复
# ⚠️ core/volume 默认不保鲜（2026-10-31 实测：37 个 core 品种停在 09-21）；泛化测试前先 --pool core

# paper forward-test（2026-11-08 起 V2+OI 两臂已在跑；进程随本机开机，重启后需重新拉起）
./user_data/scripts/paper_start.sh          # V2（端口 8080；内置 SHA 校验，不匹配拒绝启动）
./user_data/scripts/paper_start_oi.sh        # OIFlushV2（端口 8082；SHA 冻结校验；判据见 paper/FREEZE_OI.md）
# ⚠️ 重启/常驻一律用分离式工具（Task Scheduler 承载，脱离会话 Job Object）：
#   .venv/Scripts/python.exe user_data/scripts/paper_restart.py [--only v2|oi] [--no-kill] [--dry-run] [--status]
#   ——直接 `bash paper_start*.sh &`、作为本会话后台 job、甚至 Popen(DETACHED_PROCESS) 拉起的进程
#      仍属本会话执行器的 Windows Job Object，调用一结束 KILL_ON_JOB_CLOSE 会连整棵子树一起杀掉
#      （实测两臂在两次调用之间双双消失、进程归零）。只有让计划任务(Task Scheduler 服务)承载
#      bot 进程才真正脱离该 Join Object、关终端/会话结束都不影响。任务名固定 paper_v2/paper_oi，
#      启动前做 SHA 完整性校验，重注册前先杀孤儿 python（Stop-ScheduledTask 不杀 python 子进程！）。
#   计划任务踩坑与最终方案（2026-11-08，全部实测）：
#     · 本机当前用户 fs2023 非管理员：`Register-ScheduledTask -Force` 修改/新建任务、以及
#       `schtasks /SC ONSTART`（特权开机触发）一律报 Access is denied；`-AtStartup` 同理。
#     · 唯一无管理员可靠路径 = `schtasks.exe /Create /F /SC MINUTE /MO 30`（用户级、每 30 分钟
#       重复）。bot 崩溃→任务转 Ready→下次 :00/:30 重复自动重拉（自愈）；schtasks 默认单实例，
#       任务 Running 时重复触发被拒，不会双开同一 db。paper_restart.py 已改走此路径。
#     · schtasks 内联 /TR 含 `cmd /c ""...""` 嵌套引号 + >> 重定向会 Last Result=1 失败；
#       一律写 .bat 包装（user_data/scripts/_run_paper_<arm>.bat，由 paper_restart.py 自动生成），
#       /TR 只指向 .bat 绝对路径。
#     · `--dry-run` 绝不清理进程（历史 bug：曾误杀在跑的 bot，已修）。
#     · ⚠️ 默认 Settings 会误杀常驻 bot（2026-11-08 轮42 实测两臂曾同一时刻无声死亡，
#       Last Result=0xC000013A=STATUS_CONTROL_C_EXIT，日志无报错=外部终止特征）：schtasks
#       /Create 默认 Settings 含 DisallowStartIfOnBatteries / StopIfGoingOnBatteries /
#       StopOnIdleEnd=true（系统电池/空闲态切换即停任务）、ExecutionTimeLimit 默认 72h（长跑被强杀）。
#       → paper_restart.py 现于 /Create 后自动 **重写 XML 加固**：三处电池/空闲改 false +
#       ExecutionTimeLimit=PT0S(无限)，再 `schtasks /Create /XML /F` 重建（_harden_task）。
#       注：schtasks /XML 只认 UTF-16 编码，UTF-8 报"无法切换编码"；导出 XML 须去空行。改任务
#       Settings 无 /Change 开关可及，只能 XML 导出→改→导入（非管理员可做）。
# 数据保鲜每日计划任务（2026-11-08 起，脱离会话自动跑；防 OI metrics 冻结致 OI bot 静默零信号）：
#   .venv/Scripts/python.exe user_data/scripts/paper_refresh_task.py [--at 09:10] [--status] [--unregister] [--dry-run]
#   任务名 paper_refresh，动作=Git bash 执行 refresh_all.sh --pool top10，日志 user_data/logs/paper_refresh_launcher.log
./user_data/scripts/paper_start_fs.sh       # FundingSqueezeV1L（端口 8081，FREEZE_FS 评审 2027-02-28；未启动）
./user_data/scripts/paper_start_bigmove.sh  # BigMoveV1（端口 8082→与OI冲突，未启动；FREEZE_BIGMOVE）
.venv/bin/python user_data/scripts/paper_status.py [--strategy X] [--split-pool]   # 周报（支持 V2/OI/FS/BM）
#   --split-pool：按 TOP10品种 vs 小币(BANK/CYS) 分列胜率/利润。V2 冻结 paper 池含 BANK/CYS，
#   VAL 段这两币 35% 交易却 44% 利润（RESEARCH 26.20）→ 达标判读须以「TOP10/中大盘」cohort 为准。
.venv/bin/python user_data/scripts/signal_recon.py --strategy X --db <sqlite>       # 月度信号对账
# OI 累积器（OIFlush live 前置，漏跑无法回补；openInterestHist 仅留 30 天）。
#   已由每日 paper_refresh 任务（09:10）经 refresh_all.sh 第[2/5]步自动跑；会话外也持续。
#   手动补跑：./refresh_all.sh（代理由脚本自动探测 7897，不通则直连，FT_PROXY 可覆盖）。
#   daily_ops [1b] 会独立检查 OI metrics 新鲜度（accumulator 停跑时 K 线仍绿，必须单独查）。
#   历史已知不可回补缺口：08-29→09-07 共 9 天（openInterestHist 已过 30 天留存）。

# 验证链（STRATEGY_WORKFLOW 第〇节 + 4.3）
.venv/bin/python user_data/scripts/validate_strategy.py --strategy X --pool top10   # TEST+VAL + 门禁 + 报告(.md+.json)
.venv/bin/python user_data/scripts/tier_b_eval.py --pool top10 [--arms A,B]         # Tier B 门禁 1–7 逐条判定
.venv/bin/python user_data/scripts/portfolio_4arm.py --pool top10 [--arms OIFlushV2] # 组合 + 配比样本外检验
.venv/bin/python user_data/scripts/arm_stats.py --pool top10                        # 单臂显著性 / 月聚类 CI / 集中度
.venv/bin/python user_data/scripts/year_slice.py --year 2026 --pools top10 --monthly # 单年切片（--fee 摩擦压力）
.venv/bin/python user_data/scripts/sizing_sweep.py --strategy WeekendReverseV2 --timerange 20220101-20240828 --pool top10

# 单个结果 zip
.venv/bin/python user_data/scripts/bt_summary.py <zip>
.venv/bin/python user_data/scripts/pool_review.py <zip> --worst 10
.venv/bin/python user_data/scripts/exit_anatomy.py <zip>
.venv/bin/python user_data/scripts/arm_compare.py <zipA> <zipB>

# 每日运维总览（只读六合一：K线接缝+OI输入新鲜度+V2冻结SHA+paper bot存活 8080/8082+离散度分位+信号对账[V2+OI]）：daily_ops.py [--pool top10 --days 14] [--no-bots] [--no-recon] [--record]
#   [1] K线接缝+age 陈旧度；[1b] OI 臂输入 futures_metrics oi_usd 新鲜度（accumulator 停跑时 K 线仍绿、须独立查，2026-11-08 加）；[2] 离散度分位；[3] V2 SHA；[4] 双 bot ping；[5] paper 信号对账
#   --record 追加一条 JSONL 快照到 user_data/logs/daily_ops.jsonl（该目录被 gitignore，纯本机轨迹，供事后重建 forward-test 逐日状态）
# paper 信号对账（单独跑；揪重启漏单：V2 周末窗口 long_entry / OI 去杠杆 flush，无对应 trade）：paper_recon.py --arm v2|oi --days 14 [--json]
# 高离散度旁路监控（V2 环境指标，不改源码；RESEARCH 31/37）：disp_monitor.py [--days 30|--since/--until|--weekends-only]
# 其他：time_splits.py（打印切分）/ make_universe.py（重生成池快照，需代理）/
# import_funding_vision.py（新品种 funding 老数据）/ conn_probe.py（端点连通性）/ dep_closure.py（装环境）
# 单测：.venv/Scripts/python.exe -m pytest user_data/scripts/tests -q -p no:cacheprovider
```

## 研究纪律（2026-08-28 起新研究强制）

- **时间切分冻结**（`user_data/universe/splits.json`）：调参/滚动只准用 TEST `20220101-20240828`；
  VAL `20240828-` 定版候选只跑一次，跑过又改参 = 作废重来；2021 数据只作暖机；重切要改文件+RESEARCH.md 记录。
- **币池分层**（`user_data/universe/pairs_*.txt`）：实盘/paper 只允许 CORE（市值 Top50）；
  VOLUME（24h 量 Top30）只做泛化测试、禁实盘；双池同参都过才算普适。池文件是生成日快照。
- **TOP10 市值池优先（2026-08-29 用户纪律）**：策略评估第一口径用 `--pool top10`
  （`user_data/universe/pairs_top10.txt`）——实盘优先跑市值 Top10，垃圾币是噪音，
  TOP10 不过则其他品种好看无意义。CORE50/VOLUME 只作泛化面参考；年化等汇总数字先看 TOP10。
- **报告取数必须显式对齐池（2026-09-21）**：同一策略会留下多份不同池的验证报告，
  `load_leg_zips` 原按"最新一份"取，组合/多臂脚本会**静默混池**（实测 V2 最新是 TOP10、
  FS/OI/BM 最新是 TOP2）。现 `load_arm(strategy, pool)` 按 `## POOL × TEST` 标题匹配，
  找不到直接报错。任何按策略名读报告的脚本都要传 pool。
- **模块级全局的哑失败（2026-09-21）**：`tier_b_eval.POOL` 是模块级变量，只在其 `main()` 里
  按 `--pool` 赋值。外部脚本 import `load_arm` 而不设 `POOL` → 空集过滤掉全部交易，
  输出 0 笔且**不报错**。`portfolio_4arm.py` 已修（加 `--pool`），同类脚本照此自查。
- **公共层 `research_lib.py`（2026-10-07 框架审计）**：池读取 / 切分 / 读 zip / 按池定位验证报告
  一律从这里 import，禁止再各自复制。`find_validation(strategy, pool)` 的 pool 必填、空池报错；
  validate 现在同时写 `.json` 旁车，下游优先读旁车（旧报告回退解析 markdown）。
  审计修掉的哑失败：① validate 的 VAL 回撤门禁误用 `max_drawdown_account`（偏松，同一回测
  20% vs 32%）→ 改 `max_relative_drawdown`（固定 $1,000/笔口径下两者实测相等，历史门禁结论不受影响）；
  ② tier_b_eval 的 pool 修复只改了函数签名、调用处从未传 pool，混池一直在；③ tier_b_eval
  门禁5 在 TEST 段恒判 ✅；④ 年化分母原为首末笔交易跨度（低频臂虚高）→ 改回测覆盖时长，
  组合脚本统一段长并把 VAL 截到各臂共同最早截止；⑤ portfolio_4arm 硬编码段长 2.657/2.002 年。
  `portfolio_full.py` 已删（被 portfolio_4arm 替代）。
  月度统计一律用 `research_lib.monthly_series`（全日历，空月记 0），否则低频臂的 Sharpe/相关是噪声。
  已迁移（2026-10-07）：validate / tier_b_eval / arm_stats / portfolio_4arm / signal_recon / year_slice /
  exit_anatomy / arm_compare / pool_review / sizing_sweep / data_check / time_splits
  （idea_screen / signal_stack_check 已迁移后又随收缩归档）。回测一律走 `research_lib.run_backtest`（独立临时目录导出，并行安全）；
  $ 统计一律 `profit_ratio × $1,000`，不用 `profit_abs`（复利 zip 下是路径数字）。
  未迁移 = 结论已固化的一次性研究脚本（weekend_* / carry_* / *_phase1 / *_batch / synth_put_* 等），
  复用前先迁移。改 research_lib 后必跑：`.venv/Scripts/python.exe -m pytest user_data/scripts/tests -q -p no:cacheprovider`。
  **跨脚本 import 的函数改名前先 grep 调用方**（arm_stats.welch_p 改名曾让 year_slice 直接 import 失败）。
  组合结论看 portfolio_4arm 的「配比样本外检验」（权重只在 TEST 估，RESEARCH 26.3）。
- **VAL 窥视台账 `user_data/universe/val_ledger.jsonl`（入库）**：validate 每次跑 VAL 记一行
  (策略, SHA16, 池)；同名策略换了 SHA 再跑 VAL → 报告出 `VAL 窥视` WARN，该结果不得当独立样本外
  证据。摩擦测试（--fee）不记。台账从 2026-10-07 起算，此前的 VAL 使用史只在 RESEARCH.md。
- **TOP5 蓝筹参照池（2026-09-21）**：`--pool top5`（BTC/ETH/BNB/XRP/SOL）= TOP10 的纯蓝筹子集，
  用于剥离中盘贡献（TOP10 的利润有相当比例来自 ZEC/DOGE/XMR/TRX）。只作**描述性复核**：
  5 品种下"≥80% 品种盈利"= 最多 1 个品种能亏，容错极窄，结论别当独立验证用。
- **TOP2 双雄池（2026-09-21）**：`--pool top2`（只 BTC/ETH）= 分散度极限压力测试，
  **非实盘建议**。实测：V2 收益缩到 TOP10 的 1/10、TEST 段 p 从 1.1e-8 掉到 0.081（不显著）、
  最大品种占比升到 57~70%。2 品种下门禁"≥80% 品种盈利"= 两个都得赚，容错为 0，别与 TOP5/TOP10 横比。
- 泛化验证一律独立口径（固定 $1,000/笔，validate_strategy.py 内置）；复利口径只用于定版后单池回测。
- VAL 报告必看单年集中度，防新币单年 pump 假 edge（ZEC/BANK 教训）。
- **展示规范（0.4 v2，2026-10-07；权威定义：STRATEGY_WORKFLOW 第〇节 0.4）**：凡展示 PnL——
  ① 逐年收益率 = 当年利润 ÷ **钱包（池规模×1.2×$1,000）**，每年重置钱包、跨年不复利；
  **"÷$1,000"口径已退役**（TOP10 池会显示 +333% 这类不对应任何真实资金的数字），要表达每份
  $1,000 赚多少就写绝对 $；② 年化给双口径：钱包与占仓（平均并发仓×$1,000）。
  2026-10-07 前报告/RESEARCH 里的逐年 % 是旧口径，引用时注明。

## 禁改 / 高危

- **`user_data/strategies/WeekendReverseV2.py` 不可改动**（V1 已于 2026-10-07 退役归档）：SHA 已冻结，
  改动 = 冻结指纹失效，须重走 VAL 并记入 VAL 窥视台账（paper/FREEZE_V2.md）。改参数做实验用副本或策略参数文件。
- paper forward-test 期间只记录不改参数，判据见 `user_data/paper/FREEZE_V2.md`。

## 上游同步（2026-11-02 起固定节奏）

- 远端：`upstream` = `freqtrade/freqtrade`。**只合 `upstream/stable`（发版 tag），不合 `upstream/develop`**，
  避免把上游开发中的改动带进研究/paper 分支。
- 节奏：上游通常每月发一版（tag 形如 `2026.10`）。**发版后一周内合一次，最长不超过落后两个版本**；
  下次合入时先看 `git log $(git merge-base upstream/stable HEAD)..upstream/stable --oneline | wc -l`。
- 流程（**本机 `.venv` 为 uv 创建、无 pip**（2026-12-23 实测），两头统一用 uv，都跟 `requirements.txt`）：
  ```bash
  git fetch upstream --tags
  git rev-list --left-right --count upstream/stable...HEAD      # 左=落后 右=本地领先
  git merge --no-ff upstream/stable                             # 冲突面通常只有 .gitignore
  # ⚠️ 升级依赖前先停两臂（运行中进程锁 .pyd；uv 半途失败会留半删包）：
  #   Disable-ScheduledTask paper_v2/paper_oi → API /api/v1/stop → kill freqtrade trade 进程
  uv pip install --python .venv/Scripts/python.exe -r requirements.txt
  uv pip install --python .venv/Scripts/python.exe -e . --no-deps   # 刷新 editable 版本/依赖元数据
  uv pip check --python .venv/Scripts/python.exe
  # 验证（见下）后：.venv/Scripts/python.exe user_data/scripts/paper_restart.py 重建任务并拉起两臂
  ```
  2026-11-02 之前写的是 `python -m pip`，该命令在本机已不可用（venv 无 pip），不要再用。
- 合并后必须验证：导入链、5 个在用策略加载、全部 config 过 `show-config`、`user_data/scripts/tests`、
  **两臂 TEST 段复现**（`validate_strategy.py --skip-val --no-report`，不跑 VAL、不写窥视台账）。
  复现结果写进 RESEARCH 新小节（范例：26.19）。上游引擎行为若有变化，逐笔对账后再引用旧结论。
- 本地改动集中在 `user_data/`，核心代码零改动，历史合并冲突面很小；若上游改了 `user_data/` 模板
  或 config schema，需额外核对本仓库 config。

## Git 提交纪律（用户已明确授权，2026-08-28）

- **每完成一个可独立描述的改动单元（bug 修复 / 新脚本工具 / 文档更新 / 配置变更 / 数据更新），主动 commit + push，不要等用户提醒。**
- 粒度：逻辑相关的改动一个提交，不同主题拆开（例：数据入库与研究修复分开提交）。
- 信息：中文为主，首行说清"做了什么 + 为什么"，与仓库现有提交风格一致。
- 推送目标：`origin/develop`（默认分支）。SSH 直连可用，无需代理。
- 边界：不提交未完成/破坏状态的中间态；提交前 `git status` 过一眼，确认没有把密钥、sqlite、日志、
  来源不明的改动卷进去（遇到不明改动先问，不要顺手提交）。
- 授权范围：仅本仓库（Sieata/freqtrade develop 分支）。

## 高频坑速记

- `enter_tag` 列名必须准确，且只能在 `populate_entry_trend` 里赋值（`advise_entry` 会先清空该列）。
- zsh 不分词：`--pairs $P` 用数组；`$(cat file)` 可用，`$VAR` 整串不可用。
- 满仓复利的逐品种归因是路径假象，选池/评估用独立口径（每笔固定 $1,000，见 pool_review.py）。
- 文档"钱包口径回撤" = `max_relative_drawdown`。
- dry-run DB 路径要显式配置（`db_url`），默认落在 CWD。
- 回测不含滑点；摩擦测试用 `--fee` 覆盖。
- **`.sh` 工具链已加固（2026-09-21）**：ensure-data / refresh_all / paper_start*
  全部改为纯 bash 内建 + venv python，不再依赖 dirname/sed/tr/cut/shasum/mkdir/nohup/cat/date，
  受限 shell（如受限沙箱 bash，PATH 无基础命令）可直接运行；SHA 校验用 python hashlib，
  与 shasum 结果一致（四个冻结 SHA 已实测比对通过）。但**临时拼的命令行**仍会踩 PATH 缺失
  （ls/grep/tail/cat 等）——过滤输出用 `python -c`；且 `for` 循环等复合结构会触发沙箱
  wsl.exe 黑名单，一律内联展开，不要写循环。
- 口径速查：`bt_summary.py` 输出 `ddW`（钱包口径 `max_relative_drawdown`，文档引用这个）与
  `ddA`（账户口径 `max_drawdown_account`，数值明显偏小）。二者在满仓复利下可差 12pp
  （同一次回测 32.1% vs 20.2%），**勿混用、勿只看 ddA**。
- 回测启动也要访问 binance（reload_markets）：aiohttp 不认 shell 代理变量，回测 config 必须
  `ccxt_config.aiohttp_trust_env: true`（config_perpetual/bigmove 已加），且 shell 带 https_proxy。
- 固定每笔本金的池测试要 `--stake-amount` + `--dry-run-wallet`（≥ 本金×并发仓×1.2），否则
  "Starting balance smaller than stake_amount" 配置错误。
- freqtrade 日志不打印策略 SHA，冻结校验靠 `shasum -a 256` 与 `user_data/paper/frozen_*.py` 比对。
