# PROGRESS — 当前切片：Step 2 宽表完成，待过门禁 A 并进入 R2

## 已完成项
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

## 验证状态
- `.venv/bin/python -m pytest -q`：**120 passed**（0 warnings）；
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
- Step 2 列数：prompt 的"145–160 列"与逐项清单（新增 80 + 原 25 = 105）不符，按用户确认采用清单口径 **105 个特征列**；prompt 示例里的 `natr_14` 不在指定周期 `[6,12,24,60,120]` 中，临时策略改用 `natr_12`。
- `Signals.timeframe_minutes: int = 5`：由 `compiler.compile` 从 `strategy.timeframe_minutes` 写入，供 `engine.simulate` 计算 `signal_time = bar_time + tf`（保持 `simulate(bars, signals, instrument, rules)` 4 参签名；若错需核对 `engine` 与 `compiler` 调用处）
- `REPORT_VERSION` 在 R1-0 由 `"1"` 升为 `"2"`（因 G1 门槛从 11 调整为 15 改变了 `Report.goals[0]` 与 `goals_all_met`；已与用户确认）

## 下一步待做
1. 过 **门禁 A（A2 探针 `probe/a2`）**；随后 R2 手动单 Track 闭环（`runs`、`lessons`、`patch.export`/`apply`、`prompts/patch_instructions.md`）。
