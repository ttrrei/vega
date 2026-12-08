# PROGRESS — 当前切片：R1（R1-6 已完成并实测通过，待确认后提交并进 R1-7）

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

## 验证状态
- `.venv/bin/python -m pytest -v`：**89 passed in 39.19s**（0 warnings）
- 真实数据验证：已完成 21 品种真实 M1 数据（48,588,451 行 1m → 9,934,223 行 5m / 833,913 行 1h）`data.pull` + `data.ingest`（167.1s）+ `data.audit()`（58.2s）实测，21/21 全部 `ok: True`、`dropped=0`；逐笔手算对拍在 R1-7 补齐。

## 临时裁决
- `Signals.timeframe_minutes: int = 5`：由 `compiler.compile` 从 `strategy.timeframe_minutes` 写入，供 `engine.simulate` 计算 `signal_time = bar_time + tf`（保持 `simulate(bars, signals, instrument, rules)` 4 参签名；若错需核对 `engine` 与 `compiler` 调用处）
- `REPORT_VERSION` 在 R1-0 由 `"1"` 升为 `"2"`（因 G1 门槛从 11 调整为 15 改变了 `Report.goals[0]` 与 `goals_all_met`；已与用户确认）

## 下一步待做
1. 推进 **R1-7（真实数据验收与对拍，先于门禁 A）**：1 品种 × 1 月真实 Bid/Ask 行情 × 3 条不同策略逐笔手算对拍，并记录 21 标的完整 `runner.run()` 耗时与峰值内存基线写入 `PROGRESS.md`。
