# PROGRESS — 当前切片：R1（R1-0 已完成，待人工确认提交并放行 R1-1）

## 已完成项
- **R0 基线**：`config`/`errors`、`engine.simulate`、`schema.parse`、`compiler.compile`、`evaluate`、`data`/`catalog`/`store`、`features`、`runner`/`runs`、`tests/test_imports.py`（`42 passed`）— commit `e235a80`
- **R0-H 加固切片（Stage A + B）**：`is_complete`/成交量校验、零交易 `trades.parquet` schema、`RESEARCH_START/END` 收敛、CI、`RunMeta.env`/`git_dirty`、PREP 哨兵令牌、`data_id` 内容摘要、generation 指针、`bad_ohlc`、微秒 UTC 精度（`66 passed`）— commit `c144777`（账本回填 `5162ec3`）
- **R1-0 文档与 G1=15 常量同步**：更新 `docs/interfaces.md`（v0.2.18）、`docs/requirements.md`、`docs/design_process.md`、`docs/product_playbook.md`、`docs/VEGA_ROADMAP_SUPPLEMENT.md`（§4.4 笔误修正）；提取 `evaluate.G1_MIN_PROFITABLE = 15` 并升 `REPORT_VERSION = "2"`；新增 `test_evaluate_g1_boundary_14_vs_15_instruments` 与 `test_evaluate_g1_15_and_g5_strip_best_evaluated_separately`（`68 passed`）— commit `cfb47e2`

## 验证状态
- `.venv/bin/python -m pytest -v`：**68 passed in 6.52s**（0 warnings）
- 已知限制：当前仍为合成数据验收，真实 M1 数据接入及 1 品种 × 1 个月 × 3 策略逐笔手算对拍在 R1-1 / R1-7 补齐。

## 临时裁决
- `Signals.timeframe_minutes: int = 5`：由 `compiler.compile` 从 `strategy.timeframe_minutes` 写入，供 `engine.simulate` 计算 `signal_time = bar_time + tf`（保持 `simulate(bars, signals, instrument, rules)` 4 参签名；若错需核对 `engine` 与 `compiler` 调用处）
- `REPORT_VERSION` 在 R1-0 由 `"1"` 升为 `"2"`（因 G1 门槛从 11 调整为 15 改变了 `Report.goals[0]` 与 `goals_all_met`；已与用户确认）

## 下一步待做
1. 用户确认提交 R1-0 并放行 **R1-1（21 标的全量接入）**；
2. R1-1 首条待写测试：`data.pull`（幂等跳过、zip 完整性校验、403/404 `PARExpired`、PAR URL 脱敏）与 `data.audit`（硬条件 `ok=false` 与覆盖度体检报告）及多标的 `ingest` 回归测试。
