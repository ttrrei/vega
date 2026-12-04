# PROGRESS — 当前切片：R0（已完成，待确认提交）

## 已完成项
- `config` & `errors`：`VEGA_HOME` 隔离、`RealHomeInTests`、URL 脱敏与集中路径布局（`tests/test_config_errors.py`）
- `engine.simulate`：Bid/Ask 撮合、2% 硬止损（`stop_gap`/`stop_loss`）、结构退出、同根冲突跳过、平仓当根重入、末根作废、`max_adverse`/`bars_held` 手算夹具与确定性（`tests/test_engine.py`）
- `schema.parse` & `compiler.compile`：严格 YAML 校验、错误码与路径、Kleene 三值逻辑与 1h 滞后对齐（`tests/test_schema_compiler.py`）
- `evaluate`：`log1p`/`expm1` 几何平均、`negative_factor` 传播、零交易/`failed` 口径、`strip_best`、`goals` 与 `rank_runs`（`tests/test_evaluate.py`）
- `data` / `catalog` / `store`：M1 清洗、UTC 聚合、zip 流式 `ingest`、DuckDB 强制 UTC 与 `< 2026-01-01` 研究隔离、`coverage` 周基准（`tests/test_data_catalog_store.py`）
- `features`：`features/builtin_talib.yaml`（`ema_12`、`sma_24`）、`compute_table` 前缀不变性、`build_all` 锁与 staging 原子发布/回滚（`tests/test_features.py`）
- `runner` & `runs` & 分层守卫：R0 端到端合成 EUR_USD 闭环与确定性验证、`runs.write_run` 原子落盘、AST 依赖分层检查（`tests/test_runner_runs_r0.py`、`tests/test_imports.py`）

## 验证状态
- `.venv/bin/python -m pytest -v`：**42 passed in 4.36s**（0 warnings）
- 已知限制：当前为合成数据 R0 验收（真实 M1 数据接入后补跑真实验收）

## 临时裁决
- `Signals.timeframe_minutes: int = 5`：由 `compiler.compile` 从 `strategy.timeframe_minutes` 写入，供 `engine.simulate` 计算 `signal_time = bar_time + tf`（保持 `simulate(bars, signals, instrument, rules)` 4 参签名；若错需核对 `engine` 与 `compiler` 调用处）

## 下一步待做
1. 用户确认后提交并推送 R0 基线；
2. 推进 **R1（全量与评估）**：`data.pull` / `data.audit`、21 标的全量 `ingest`、60m 主周期分支与 `tf:60` 端到端测试、内置 TA-Lib 特征网格、`vega run` CLI 入口（以及真数据接入后的逐笔验收）。
