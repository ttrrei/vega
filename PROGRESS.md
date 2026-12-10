# PROGRESS — 当前切片：R2 前审计整改（`final.md` 合并审计 A/B/S 类任务单，执行中）

## 已完成项
- **S1 撮合循环去 Timestamp 装箱**（审计 S1）：`engine.simulate` 的 hot loop 改用整数时钟（`DatetimeIndex` 原生单位 `asi8`）运算，只在写入成交记录时重建 `pd.Timestamp`；525k 根 bar 的 `simulate` 由 **4.52s → 0.80s（5.7×）**，成交记录逐笔不变（`tests/test_r1_p1_golden.py` 仍逐位一致）；新增 2 项回归（`125 passed`）— commit `217c527`
- **R0 基线**：`config`/`errors`、`engine.simulate`、`schema.parse`、`compiler.compile`、`evaluate`、`data`/`catalog`/`store`、`features`、`runner`/`runs`、`tests/test_imports.py`（`42 passed`）— commit `e235a80`
- **R0-H 加固切片（Stage A + B）**：`is_complete`/成交量校验、零交易 `trades.parquet` schema、`RESEARCH_START/END` 收敛、CI、`RunMeta.env`/`git_dirty`、PREP 哨兵令牌、`data_id` 内容摘要、generation 指针、`bad_ohlc`、微秒 UTC 精度（`66 passed`）— commit `c144777`（账本回填 `5162ec3`）
- **R1-0 文档与 G1=15 常量同步**：更新 `docs/interfaces.md`（v0.2.18）、`docs/requirements.md`、`docs/design_process.md`、`docs/product_playbook.md`、`docs/VEGA_ROADMAP_SUPPLEMENT.md`（§4.4 笔误修正）；提取 `evaluate.G1_MIN_PROFITABLE = 15` 并升 `REPORT_VERSION = "2"`；新增 `test_evaluate_g1_boundary_14_vs_15_instruments` 与 `test_evaluate_g1_15_and_g5_strip_best_evaluated_separately`（`68 passed`）— commit `cfb47e2`
- **R1-1 21 标的全量接入**：实现 `data.TARGET_UNIVERSE`、`data.pull`（幂等 HEAD/zip 目录检查、CRC 完整性校验、403/404 `PARExpired`、PAR URL 脱敏与本地 HTTP 夹具测试）、`data.audit`（`1m/5m/1h` 三层体检、坏价/`ask<bid`/`bad_ohlc`/重时/研究窗口覆盖硬条件与统计指标）、`ingest` 记录 `dropped` 摘要及 21 标的合成 zip 回归测试（`71 passed`）— commit `6036ab4`
- **R1-2 60m 主周期开放与 `store.coverage` 边界隔离**：`store.coverage()` 强制拒绝 non-research split 并裁剪窗口至 `[RESEARCH_START, RESEARCH_END)`、补齐边界回归测试（Holdout/Prep 拒绝、起止越界、零基准、偶数非边缘周中位数、零报价周 `thin_quotes`、全窗口 `years==[2020..2025]`）；移除 `runner.py` 60m `NotImplementedError` 限制并新增 60m 主周期与 5m+`tf:60` 端到端测试；优化 `store.list_instruments(RESEARCH)` 基于 `_ingest_manifest.json` / `LIMIT 1` 判定；同步 `docs/interfaces.md` v0.2.19（`77 passed`）— commit `4d16756`
- **R1-3 `evaluate` 全目标边界补全与 D4 `n_bars` 分桶检查**：核对 `evaluate` 现有 G1–G5、周分布 `ge5/ge10/ge15` 与 `strip_best` 逻辑并补齐边界回归测试（G2 23/24 与 `failed` 格归零、周分布 5/10/15 档与零 `ok` 周、全目标达成、G4 单向、G5 `negative_factor`、`rank_runs` 退役/多原因顺序）；新增纯函数 `evaluate.inspect_1h_n_bars_buckets`（按 1h `n_bars` 分桶 `1-15`/`16-30`/`31-45`/`46-59`/`60`/`unknown` 及 `full`/`partial` 汇总检查 1h 过滤污染）；同步 `docs/interfaces.md` v0.2.20（`81 passed`）— commit `eed42ba`
- **R1-4 内置基础指标库（25 列）**：在 `features/builtin_talib.yaml` 补齐 `EMA / SMA / RSI / ATR / ADX × [6, 12, 24, 60, 120]` 共 25 列（仅读 `mid_o/h/l/c` 与 `volume`，带精确 `warmup_bars`、`kind`、`unit` 与一句话 `description`）；`schema.py` 扩展量纲相关单位校验 `SCALE_DEPENDENT_UNITS = {"price", "price_delta"}`（禁止 `atr_*` 与常量比较）；补全 25 列清单/unit 联动与全部 5 类指标前缀不变性/bid-ask 隔离测试；同步 `docs/interfaces.md` v0.2.21（`83 passed`）— `3195e78`
- **R1-5 读特征列投影**：`store.read_features(..., *, columns=None, _token=None)` 在 DuckDB 视图路径与直读 Parquet 路径均支持列投影（`time` + 必要报价列 + 去重保序请求特征列，缺失列抛 `MissingColumns`）；`runner._collect_strategy_features` 按主周期与 `tf:60` 分别提取所需列传入 `read_features`；新增投影与全列逐字节一致回归测试；同步 `docs/interfaces.md` v0.2.22（`85 passed`）— `f5e61cf`
- **R1-6 最小 CLI 薄壳**：新增 `src/vega/cli.py` 与 `src/vega/__main__.py`（并在 `pyproject.toml` 注册 `[project.scripts] vega = "vega.cli:main"`），支持 `init`、`doctor`（Python 3.12 / TA-Lib / DuckDB UTC / `oci.data_par_url` 有无脱敏报告 / 特征层完整性 / `data.audit` / 未完成 run / 残留锁 / aborted holdout，不检查 `applying` 补丁）、`data pull|ingest|audit`、`features build`、`run [--save <direction>/<track>]`；新增 `tests/test_r1_cli.py`；同步 `docs/interfaces.md` v0.2.23（`89 passed`）— `39d5ac1`
- **R1-7 真实数据验收与 P1 逐笔对拍**：完成 21 品种 × 25 列真实特征建库（`71.39s`、`2.6G`）与 `vega doctor` 全绿体检；完成全 21 标的完整研究窗口 `runner.run()` 基线与 D4 `n_bars` 分桶统计；完成 `EUR_USD` 2020-03 单月真实 Bid/Ask × 3 条风格策略逐笔对拍（`293 + 54 + 7 = 354` 笔与独立参考实现 100% 一致，含多空、`structure_exit`、2% `stop_loss` 与退出当根重入），固化离线 golden test `tests/test_r1_p1_golden.py` + `tests/fixtures/p1_golden_slices.json`；同步 `docs/interfaces.md` v0.2.24（`93 passed`）— `a5ba8b3`
- **R1 红队加固（五项轻量加固）**：坏 YAML 异常上下文彻底隔离、`duckdb.memory_limit` 格式校验、`features.keep_generations` 配置挂载与 DuckDB 透传、ingest 发布保护/孤儿清理/零匹配报错/audit sha256 校验、损坏 run 容错、非 21 标的告警；先红后绿补 9 项回归（`111 passed`）— commit `fa76e26`
- **R1 红队加固收尾（P1-1/P1-2 + 契约 v0.2.25）**：发布失败写 `data/_ingest_incomplete.json` 且成功发布清理；`build_all` 在标记存在或未入 manifest 时抛 `NoData`（含 `instruments=[]`）；`doctor` 增加 `ingest_manifest` 检查、坏配置下仍打印完整检查表；`features.keep_generations ∈ {1, 2}`；新增 3 项回归（`114 passed`）— 本次提交 `fix(r1): block rebuild on incomplete ingest, isolate doctor audit, sync docs v0.2.25`

- **Step 2 自适应多进程 + 105 列宽表**：`build_all` 改用 `spawn` 上下文 `ProcessPoolExecutor`（worker 数 `min(cpu_count, duckdb.threads)`，每 worker `threads=1/memory_limit=1GB` 读 PREP，异常清理新 generation 并保留旧指针）；`builtin_talib.yaml` 在原 25 列之上新增 80 列（BBANDS/DONCHIAN 含安全除零比率、NATR/MACD/STOCH/CCI/WILLR/ROC/DI/MFI/VOL_RATIO/长周期均线），`schema.SCALE_DEPENDENT_UNITS` 保持 `{price, price_delta}`；测试升级为注册表↔YAML 一致性 + 全量 unit/warmup/mid-only/1e-12 前缀不变性 + 子进程异常回滚 + 连接参数透传；`store.read_bars` 增加 `threads`/`memory_limit`；同步 `docs/interfaces.md` v0.2.26（**118 passed**）— commit `5e16183`

- **宽表量纲拆分与 worker 资源护栏**：`willr_*` 改 `osc100_neg`，原 `ratio` 拆为 `band_width`/`vol_ratio`/`ratio_pos`（`bb_pctb`/`donchian_pos` 零分母中性 0.5，其余 0.0）；`_worker_count()` 改用 CPU 亲和性并按 `/proc/meminfo MemAvailable` 每 worker 预留 2 GiB 封顶；新增跨 unit 拒绝与退化中性值/资源护栏回归；`docs/interfaces.md` 升 v0.2.27（**120 passed**）— commit `af0c7c8`

- **TA-Lib 自省通用分派器 + 16 列跨尺度归一化结构特征（v0.2.28）**：`_eval_talib_feature()` 改为经 `talib.abstract.Function(func_name)` 自省 `input_names`/`output_names` 自动组装 `mid_o/h/l/c/v` 并按输出别名取列（v0.2.29 起改为精确匹配 `OUTPUT_ALIASES`）；Vega 自算的 6 个函数（`DONCHIAN`/`VOL_RATIO`/`DIST_EMA`/`SEP_EMA`/`VOL_REGIME`/`ROC_ATR`）各拆为**独立函数**并登记 `_SPECIAL_IMPLS`，`compute_table` 按 `source` 分派；`builtin_talib.yaml` 新增 16 列（`dist_ema_12/24/60/120/240`、`sep_ema_6_24/12_60/24_120/60_240`、`vol_regime_6_24/12_60/24_120/60_240`、`roc_atr_6/12/24`），新增 `atr_dist`（以 ATR 为单位，1.0 = 1 个 ATR）与 `vol_regime`（**ATR 短/长比**，中性 1.0，**不是成交量比**——v0.2.29 更正）两个无量纲 unit；`feature_set_id` 对 **Vega 自算特征额外哈希实现源码**（`_impl_digest()` 取 `inspect.getsource` 的 sha256 混进 `feature_signature`），改实现必改 id，不会同 id 异值（D-H2）；去掉测试里的特征数量硬编码，改为注册表↔YAML 双向一致性；`docs/interfaces.md` 升 v0.2.28（**123 passed**）— commit `846d6a9`

- **门禁 A（`probe/a2`）基线摸底 —— 6 条基线策略（非阻塞诊断，本周 R1 收官归档）**：基于 `g0004`（121 特征列）新设计 6 条风格互补的基线策略（60m 顺势双向 / 60m 均值回归双向 / 5m+1h 顺大势逆小势 / 5m Donchian 突破+vol_regime 过滤 / 60m 纯多对照 / 60m 纯空对照），全部经 `.venv/bin/vega run <yaml> --save probe/a2` 跑全 **21 标的 2020–2025 研究窗口**、**真实双向扣点差**（多头 ask 进 / bid 出，空头 bid 进 / ask 出），落盘 `~/.vega/runs/probe/a2/r0001…r0006`（各含 `metrics.json`/`strategy.yaml`/`trades.parquet`）。**结论：无策略达到 ≥11/21 盈利且 geomean > 0**；门禁 A 按**非阻塞诊断摸底**处理，**不阻塞进入 R2**。策略 YAML 在 `scratch/gate_a/`（`scratch/` 已 gitignore 不入库；每个 run 目录自带 `strategy.yaml` 副本可复现）— 本次提交 `docs(progress): record Gate A (probe/a2) 6-strategy baseline diagnostics`

## 验证状态
- `.venv/bin/python -m pytest -q`：**125 passed**（0 warnings）；
- **门禁 A（`probe/a2`）6 条基线真实摸底结果**（`g0004` / `feature_set_id=cacea282efb2`，21 标的 2020–2025，真实扣点差；`✗`=未达标、`—`=不适用）：

  | 策略 | run_id | 盈利/21 | geomean | median | 成交 | hard_stop% | 多 | 空 | G1 | G2 | G3 | G4 | G5 |
  |---|---|---:|---:|---:|---:|---:|---:|---:|:-:|:-:|:-:|:-:|:-:|
  | `a1_trend_60m` 60m 顺势双向 | `r0004` | 5/21 | -0.000436 | -0.004536 | 8722 | 17.40 | 4144 | 4578 | ✗(5) | ✓(126) | ✗(311) | ✓ | ✗ |
  | `a2_reversion_60m` 60m 均值回归双向 | `r0001` | 2/21 | -0.000821 | +0.001883 | 10446 | 17.22 | 4098 | 6348 | ✗(2) | ✓(126) | ✗(310) | ✓ | ✗ |
  | `a3_pullback_5m_1h` 5m+1h 顺大势逆小势 | `r0006` | 0/21 | -0.000439 | +0.000258 | 158902 | 2.49 | 86091 | 72811 | ✗(0) | ✓(126) | ✓(312) | ✓ | ✗ |
  | `a4_breakout_5m_donchian` 5m 突破+vol_regime | `r0005` | 1/21 | -0.000439 | -0.001146 | 46609 | 1.00 | 22523 | 24086 | ✗(1) | ✓(126) | ✓(312) | ✓ | ✗ |
  | `a5_trend_60m_long_only` 60m 纯多对照 | `r0002` | **10/21** | **+0.000657** | -0.003727 | 4144 | 17.88 | 4144 | 0 | ✗(10) | ✗(115) | ✗(306) | ✗ | ✗ |
  | `a6_trend_60m_short_only` 60m 纯空对照 | `r0003` | 1/21 | **-0.001397** | -0.005599 | 4579 | 16.99 | 0 | 4579 | ✗(1) | ✓(126) | ✗(302) | ✗ | ✗ |

  - **多空非对称是本次最硬的发现**：同一套信号、同一批阈值、同一扣点差口径下，`a1` 内部拆开为 **long 4144 笔 geomean `+0.000625`**（胜率 32.4%）vs **short 4578 笔 geomean `-0.001463`**（胜率 29.2%）——空头边际是多头的 2.3 倍且符号相反；拆开单跑完全复现（`a5` long `+0.000627` / `a6` short `-0.001465`），非噪声。
  - **双向反而弱于纯多**：`a1` 5/21 差于 `a5` 10/21 —— 引擎**一次只持一仓**（`engine.simulate` 的 `in_pos`/`side`），弱空头占仓挤掉强多头，"多空互补"在单仓下实为**弱侧 cannibalize 强侧**。
  - **中位数与几何平均测的是两种策略**：`a2` 多头胜率 **63.3%**、median `+0.001883`，却被 **17.22% 的 -2% 硬止损**拖到 geomean `-0.000821`；`a1`/`a5` 相反（胜率 32%、median 负，geomean 靠少数肥右尾为正）。
  - **标的分布**：多头边际集中在 BTC_USD（`a5` 最佳 `+0.007545`）、ETH_USD(`+0.004374`)、HK33_HKD、XAG_USD、XAU_USD、JP225、NAS100、US30、SPX500、USD_JPY（正好 10 个 = G1 actual）；主要货币对（EUR/GBP/AUD/NZD/USD_CAD/USD_CHF）与原油（WTICO/BCO）无多头边际。BTC/ETH 在多头侧最好、在空头侧最差（`a6` 最差 ETH_USD `-0.005180`）。
  - **a5 的最佳标的伴随极高止损率**：BTC_USD 216 笔里 133 笔止损（62%）—— 正的几何平均靠剩下 82 笔结构出场的肥右尾撑起，该边际脆弱、勿当稳态结论。
  - **5m 高频边际基本被点差吞噬**：`a3`/`a4` 胜在覆盖（周覆盖 G3 均 312/312）但 geomean 只有 `-0.000439`；5m 硬止损率仅 2.49%/1.00%，远低于 60m 的 ~17% —— 2% 引擎常量止损在 60m 上过于粗放。
  - `a5`/`a6` 的 G2/G4 失败是**结构性**的（单边策略无法覆盖全部 instrument-year、也无法"两个方向都有开仓"），不是信号质量问题；
- v0.2.28 真机实测（`~/.vega` 21 标的 2020–2025）：`vega features build` 生成 `g0004`（`feature_set_id=cacea282efb2`，5m/1h 各 **121 特征列**、含报价列共 **136 列**），耗时 **57.48s**、单进程最大 RSS **1.22 GiB**（CPU 828%、`Swaps: 0`），单 generation **9.9G**，`df -h ~` 余 **40G**；`vega doctor` 全 11 项 `[OK]`；
- **重构不改变已发布数值**：`g0004` 的原有 105 个特征列与建库前 `g0003`（`scratch/g0003_eurusd_5m.npz` 快照）在 `EUR_USD` 5m 上 **max|Δ| = 0.0（105/105 逐位一致）**，15 个基列亦逐行一致；新增 16 列 warmup 后 **NaN 0 条、inf 0 条**，取值域合理（`atr_dist` ±7～±34 个 ATR；`vol_regime` 0.17–2.78）；
- **分派器等价性**：`test_abstract_dispatcher_matches_direct_talib_calls` 直接对比 `talib.*` 原生调用与自省分派结果，逐位相等（`assert_array_equal`）；
- Step 2 真机实测（`~/.vega` 21 标的 2020–2025）：`vega features build` 生成 `g0002`（`feature_set_id=6beab2934725`，5m/1h 各 105 特征列、含报价列共 120 列），耗时 **105.64s**、单进程最大 RSS **1.09 GiB**（12 worker 并发时系统已用峰值约 **11.5 GiB**），单 generation **8.5G**，`df -h ~` 余 **42G**；`vega doctor` 全 11 项 `[OK]`；含 `bb_pctb_20`/`donchian_pos_48`/`natr_12` 的临时策略 `runner.run()` 投影 5 列主周期 + 1 列 tf:60，21/21 成功，耗时 **77.73s**、峰值 RSS **626 MiB**；该策略为**负面基线**：`ok=21/21, profitable=0/21, geomean=-0.000435, median=-0.000202, goals_all_met=False`；
- 量纲拆分后重建 `g0003`：`feature_set_id=3b778a707680`，建库耗时 **59.99s**，单进程最大 RSS **1.06 GiB**（12 worker 并发，MemAvailable 43.5 GiB → 内存封顶 21，不缩减 12），单 generation **8.5G**，`g0002` 已按 `keep_generations=1` 清理，`df -h ~` 余 **42G**；`vega doctor` 全 11 项 `[OK]`；
- 历史基线：`.venv/bin/python -m pytest -q`：**114 passed in 31.49s**（0 warnings）；`.venv/bin/vega doctor`：全 11 项 `[OK]`（含新增 `ingest_manifest`）
- 真实数据与性能基线（`~/.vega` 21 品种 2020–2025，48,588,451 行 1m → 9,934,223 行 5m / 833,913 行 1h）：
  - `data.pull` + `data.ingest`（167.1s）+ `data.audit()`（58.2s），21/21 全部 `ok: True`、`dropped=0`；
  - `vega features build`（25 列 × 5m/1h，generation `g0001`，`feature_set_id=97d0bff86a29`）：耗时 **`71.39s`**，磁盘占用 **`2.6G`**（单 generation）；`vega doctor` 全项 `[OK]`；
  - 21 标的完整研究窗口 `runner.run()`（`5m + tf:60` 策略，196,196 笔成交）：耗时 **`93.232s`**，峰值 RSS **`544.01 MiB`**；D4 分桶：`full(n_bars=60)` 151,085 笔（77.01%，`geomean=-0.000571`，`win_rate=27.83%`），`partial(<60)` 45,111 笔（22.99%，`geomean=-0.000528`，`win_rate=22.83%`），`unknown` 0 笔；
  - P1 逐笔对拍（`EUR_USD` 2020-03）：`p1_s1_5m_ma_cross`（293 笔）、`p1_s2_5m_1h_filter`（54 笔）、`p1_s3_60m_mr`（7 笔）与独立参考实现逐笔 100% 一致（`abs_tol=1e-12`）。

## 临时裁决
- prompt 所说"§2.4 单位图例"在当前 `docs/interfaces.md` 实为 `Signals` 节，单位图例位于 §2.3；按实际位置更新，未挪动章节编号。
- **超出 prompt 字面范围的一处补强（已自行决定，如需回退请指出）**：prompt 要求 16 个新特征标 `source: talib`，但它们的实现是 Vega 自算的（`_eval_special_feature`），若沿用 `source: talib` 则 `feature_signature` 只哈希 `params`、**不覆盖实现代码**——改 `DIST_EMA` 等公式不会改变 `feature_set_id`，会在同一 id 下悄悄发布不同数值（D-H2 失效）。故保留 `source: talib` 的字面写法（避免破坏 yaml↔注册表的一致性断言），但在 `feature_signature` 里对 `_SPECIAL_FUNCS` 额外混入实现源码摘要（`_impl_digest()`），并同步 `docs/interfaces.md` §2.9 的 `feature_set_id` 口径。数值零影响（只改摘要），已补 `test_feature_set_id_covers_vega_side_implementations` 回归。
- `features.keep_generations` 真机配置为 **1**（`~/.vega/config.yml`）：每次建库后只保留当前一代，上一代被清理。指针切换与视图刷新顺序仍是"先切指针 → 再刷视图 → 最后清理"，但**并发读者若正读旧代文件，旧代可能在读途中被删**——门禁 A 及 R2 的并发回测前建议改回 `2`。
- **引擎三条硬语义（门禁 A 摸底时确认，R2 设计前必须知道）**：① **一次只持一仓**（`engine.simulate` 的 `in_pos`/`side`）——多空信号共享同一仓位槽，弱侧会挤掉强侧；② **同一根 bar 上多空入场条件同时成立时，两边都不入场**（`engine.py` 的 `el ^ es` 异或判定），故双向策略的成交笔数不是两条单向策略之和的简单叠加；③ **点差双向计入**：多头 `ask_o` 进 / `bid_o` 出，空头 `bid_o` 进 / `ask_o` 出，这是"多空非对称"结论的口径基础。
- 门禁 A 判定口径：`probe/a2` 要求 **≥11/21 盈利 且 全池几何平均 > 0**；本轮 6 条基线**无一达标**，按**非阻塞诊断摸底**归档，**不阻塞进入 R2**（R2 以本表为诊断基线，不是以"门禁通过"为前提）。
- Step 2 列数：prompt 的"145–160 列"与逐项清单（新增 80 + 原 25 = 105）不符，按用户确认采用清单口径 **105 个特征列**；prompt 示例里的 `natr_14` 不在指定周期 `[6,12,24,60,120]` 中，临时策略改用 `natr_12`。v0.2.28 在此基础上再加 **16 列**，当前内置特征共 **121 列**。
- `Signals.timeframe_minutes: int = 5`：由 `compiler.compile` 从 `strategy.timeframe_minutes` 写入，供 `engine.simulate` 计算 `signal_time = bar_time + tf`（保持 `simulate(bars, signals, instrument, rules)` 4 参签名；若错需核对 `engine` 与 `compiler` 调用处）
- `REPORT_VERSION` 在 R1-0 由 `"1"` 升为 `"2"`（因 G1 门槛从 11 调整为 15 改变了 `Report.goals[0]` 与 `goals_all_met`；已与用户确认）

## 下一步待做
0. **审计整改剩余项**（见 `final.md` 任务单）：A 类（A1/A2/A3/A4/A5/A7/A8/A10/A12）、B 类（B1/B2/B3/B4/B5/B6/B7）、S 类（S2–S7）。顺序：先做无规格影响的 S2–S7/A3/A4/A5.3/B1/B6，再出规格 diff 文档请用户确认，最后落 A1/A2/A7 与 B 类。
1. **R2 手动单 Track 闭环**（`runs`、`lessons`、`patch.export`/`apply`、`prompts/patch_instructions.md`）。门禁 A 6 条基线（`r0001`–`r0006`）作为本周 R1 收官后的**诊断基线归档**供 R2 参考；**门禁 A 未达标不阻塞 R2**。
   - **R2 首轮突破方向 1（以 `a2` 为底座）**：`a2_reversion_60m`（`r0001`）胜率 63.3%、median `+0.001883`，但被 **17.22% 的 -2% 硬止损**拖到 geomean `-0.000821`。方向 = 在 `a2` 上加**趋势/波动率体制过滤**（`vol_regime_*`、`sep_ema_*`）与**更快的结构出场**，压低 17% 的硬止损尾部，把"高胜率 + 正中位数"转成正的几何平均。
   - **R2 首轮突破方向 2（分方向研究 + 原生非对称 entry/exit）**：利用门禁 A 暴露的**原生多空非对称**（多头边际 `+0.000625` vs 空头 `-0.001463`）与 `runs/long`、`runs/short` 分方向轨道，避免弱空头盲目占仓拖累强多头（`a1` 5/21 弱于 `a5` 10/21 即为此）。
2. R2 并发回测前把 `~/.vega/config.yml` 的 `features.keep_generations` 改回 **2**（当前为 1，旧代会被清理，并发读者有读到半删文件的窗口）。
3. R2 策略设计须避开 §2.3 的 unit 尺度陷阱（`osc100_neg` 的 WILLR 是 −100–0、**超买线 −20 / 超卖线 −80**；`pct` 是百分点，值 1.0 表示 1%；`vol_regime_*` 是 ATR 短/长比而非成交量比），并注意 2% 引擎常量止损在 60m 主周期上偏粗（60m 基线硬止损率 ~17% vs 5m 的 1–2.5%）。
