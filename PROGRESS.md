# PROGRESS — 当前切片：R1（R1-1 已完成，待真数据 PAR 联调与确认提交）

## 已完成项
- **R0 基线**：`config`/`errors`、`engine.simulate`、`schema.parse`、`compiler.compile`、`evaluate`、`data`/`catalog`/`store`、`features`、`runner`/`runs`、`tests/test_imports.py`（`42 passed`）— commit `e235a80`
- **R0-H 加固切片（Stage A + B）**：`is_complete`/成交量校验、零交易 `trades.parquet` schema、`RESEARCH_START/END` 收敛、CI、`RunMeta.env`/`git_dirty`、PREP 哨兵令牌、`data_id` 内容摘要、generation 指针、`bad_ohlc`、微秒 UTC 精度（`66 passed`）— commit `c144777`（账本回填 `5162ec3`）
- **R1-0 文档与 G1=15 常量同步**：更新 `docs/interfaces.md`（v0.2.18）、`docs/requirements.md`、`docs/design_process.md`、`docs/product_playbook.md`、`docs/VEGA_ROADMAP_SUPPLEMENT.md`（§4.4 笔误修正）；提取 `evaluate.G1_MIN_PROFITABLE = 15` 并升 `REPORT_VERSION = "2"`；新增 `test_evaluate_g1_boundary_14_vs_15_instruments` 与 `test_evaluate_g1_15_and_g5_strip_best_evaluated_separately`（`68 passed`）— commit `cfb47e2`
- **R1-1 21 标的全量接入（待提交）**：实现 `data.TARGET_UNIVERSE`、`data.pull`（幂等 HEAD/zip 目录检查、CRC 完整性校验、403/404 `PARExpired`、PAR URL 脱敏与本地 HTTP 夹具测试）、`data.audit`（`1m/5m/1h` 三层体检、坏价/`ask<bid`/`bad_ohlc`/重时/研究窗口覆盖硬条件与统计指标）、`ingest` 记录 `dropped` 摘要及 21 标的合成 zip 回归测试（`71 passed`）

## 验证状态
- `.venv/bin/python -m pytest -v`：**71 passed in 14.07s**（0 warnings）
- 已知限制：当前为离线 HTTP 夹具与 21 标的合成 zip 验收；待用户配置 `~/.vega/config.yml` 的真实 `oci.data_par_url` 做真实数据拉取/ingest/audit 联调，逐笔对拍在 R1-7 补齐。

## 临时裁决
- `Signals.timeframe_minutes: int = 5`：由 `compiler.compile` 从 `strategy.timeframe_minutes` 写入，供 `engine.simulate` 计算 `signal_time = bar_time + tf`（保持 `simulate(bars, signals, instrument, rules)` 4 参签名；若错需核对 `engine` 与 `compiler` 调用处）
- `REPORT_VERSION` 在 R1-0 由 `"1"` 升为 `"2"`（因 G1 门槛从 11 调整为 15 改变了 `Report.goals[0]` 与 `goals_all_met`；已与用户确认）

## 下一步待做
1. 用户配置 `~/.vega/config.yml` 真实 `oci.data_par_url` 完成真实拉取/体检联调，并确认提交 R1-1；
2. 推进 **R1-2（`tf:60` 跨周期与 `store.coverage`）**：检查 `compiler` 与 `runner` 的 60m/跨周期对齐缺口，补齐 60m 主周期与 `tf:60` 端到端测试及 `store.coverage` 边界回归。
