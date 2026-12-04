# PROGRESS — 当前切片：R0-H（加固切片；Stage A 已落地，待人工确认提交）

## 已完成项
- `config` & `errors`：`VEGA_HOME` 隔离、`RealHomeInTests`、URL 脱敏与集中路径布局（`tests/test_config_errors.py`） — commit `e235a80`
- `engine.simulate`：Bid/Ask 撮合、2% 硬止损（`stop_gap`/`stop_loss`）、结构退出、同根冲突跳过、平仓当根重入、末根作废、`max_adverse`/`bars_held` 手算夹具与确定性（`tests/test_engine.py`） — commit `e235a80`
- `schema.parse` & `compiler.compile`：严格 YAML 校验、错误码与路径、Kleene 三值逻辑与 1h 滞后对齐（`tests/test_schema_compiler.py`） — commit `e235a80`
- `evaluate`：`log1p`/`expm1` 几何平均、`negative_factor` 传播、零交易/`failed` 口径、`strip_best`、`goals` 与 `rank_runs`（`tests/test_evaluate.py`） — commit `e235a80`
- `data` / `catalog` / `store`：M1 清洗、UTC 聚合、zip 流式 `ingest`、DuckDB 强制 UTC 与 `< 2026-01-01` 研究隔离、`coverage` 周基准（`tests/test_data_catalog_store.py`） — commit `e235a80`
- `features`：`features/builtin_talib.yaml`（`ema_12`、`sma_24`）、`compute_table` 前缀不变性、`build_all` 锁与 staging 原子发布/回滚（`tests/test_features.py`） — commit `e235a80`
- `runner` & `runs` & 分层守卫：R0 端到端合成 EUR_USD 闭环与确定性验证、`runs.write_run` 原子落盘、AST 依赖分层检查（`tests/test_runner_runs_r0.py`、`tests/test_imports.py`） — commit `e235a80`
- **R0-H Stage 0** `docs/interfaces.md` 修订：§2.1 时间精度、§2.9 `data_id` 与 `RunMeta`、§4.2 `bad_ohlc`/ingest 摘要、§4.3/§4.4 `store.manifest` 与 PREP 守卫、§4.5 generation 发布协议、§5 AST 白名单、§7 错误码表、§10 变更记录 — commit `c144777`（66 passed）
- **R0-H A1** 行情清洗两处严格校验：`is_complete` 严格解析（`bool` / 不区分大小写的 `"true"`/`"false"` / `"1"`/`"0"` / `1`/`0`，`NaN` 视为不完整，其他值抛 `CorruptRow`）、成交量 `NaN`/inf 抛 `CorruptRow`（`tests/test_r0h_stage_a.py`）— commit `c144777`（66 passed）
- **R0-H A2** 零交易 run 的 `trades.parquet` 与非零交易 run 逐列 schema 相同（`runs.write_run` 空分支改用 `engine._empty_trades()`）— commit `c144777`（66 passed）
- **R0-H A3** `RESEARCH_START`/`RESEARCH_END` 收敛到 `store.py`；`catalog.refresh_views(con, layout, research_end)` 由调用方传入边界，`catalog` 不反向 import `store` — commit `c144777`（66 passed）
- **R0-H A4** 极简 GitHub Actions CI（Python 3.12 + pytest，`.github/workflows/test.yml`）与 R0 基线 commit hash 回填 — commit `c144777`（66 passed）
- **R0-H A5** `RunMeta` 增加 `meta["env"]`（python/pandas/numpy/duckdb/pyarrow/talib）与 `meta["vega"]["git_dirty"]`；`schema.parse` 严格拒绝 `timeframe_minutes: 5.0` 与 `true` — commit `c144777`（66 passed）
- **R0-H B1** PREP 分区守卫（D-H3）：`store` 私有哨兵令牌（仅 `features` 持有），外部 `store.read_*(split=PREP)` 抛 `PrepLocked`，`runner.run` 拒绝 PREP，`tests/test_imports.py` 追加拦截字符串常量 `"prep"`/`"PREP"` — commit `c144777`（66 passed）
- **R0-H B2** 内容摘要 `data_id`（D-H2）：`ingest` 原子写 `data/_ingest_manifest.json`（每标的 5m 的 `rows`、研究区间 `first`/`last`、5m parquet 的 `sha256`），`store.manifest()` 只读该摘要、不再加载任何行情，特征 manifest 记录 `source_data_id`，`runner.run` 起止均核对 `source_data_id == data_id`，否则抛 `FeaturesStale`（不落盘）— commit `c144777`（66 passed）
- **R0-H B3** 特征发布 generation 指针（D-H1）：`data/features/generations/<id>/` 构建 → 校验 → 原子切换 `current.json` → 刷新视图 → 保留 `current` 与上一个 generation；**布局变更：特征由 `data/features/{5m,1h}` 平铺改为 `data/features/generations/<id>/{5m,1h}`**，`tests/test_features.py`、`tests/test_runner_runs_r0.py`、`tests/test_config_errors.py` 已同步改写；只允许全量构建（子集抛 `PartialBuild`），保留 `features.lock` 与 `BuildBusy` — commit `c144777`（66 passed）
- **R0-H B4** `clean_1m` 新增 `bad_ohlc` 规则（D-H5）：mid/bid/ask 三组各自要求 `h ≥ max(o, c)`、`l ≤ min(o, c)`、`h ≥ l`，违反行丢弃并计入 `CleanStats.dropped["bad_ohlc"]` — commit `c144777`（66 passed）
- **R0-H B5** 时间列精度统一为 `datetime64[us, UTC]`（D-H4）：`clean_1m`、`aggregate`、`store` 读路径显式 cast，`engine._empty_trades()` / `engine.simulate()` 同口径 — commit `c144777`（66 passed）

## 验证状态
- R0 基线：`.venv/bin/python -m pytest -v` = **42 passed**。
- R0-H Stage A + Stage B 落地后：见 `r0h_stage_a.sh` / `r0h_stage_b.sh` 末尾的完整 pytest 输出（基线只增不减）。
- 已知限制：当前为合成数据 R0 验收（真实 M1 数据接入后补跑真实验收）。
- ⚠️ 本切片由脚本落地但**未自动 commit**：上面标 `待提交` 的条目需在人工提交后回填真实 hash 与该 commit 上的 pytest 通过数。

## 临时裁决
- **R0-H 账本回填**：所有 `待提交` 标记在人工 `git commit` 后替换为真实 commit hash 与该 commit 上的 pytest 通过数；若错需核对 `git log -n 5` 与本文件的一致性。
- `Signals.timeframe_minutes: int = 5`：由 `compiler.compile` 从 `strategy.timeframe_minutes` 写入，供 `engine.simulate` 计算 `signal_time = bar_time + tf`（保持 `simulate(bars, signals, instrument, rules)` 4 参签名；若错需核对 `engine` 与 `compiler` 调用处）

## 下一步待做
1. 人工 review `docs/interfaces.md` 的 Stage 0 修订 diff，确认后合入；
2. 执行 `bash ~/r0h_stage_b.sh`（阶段 B：B1–B5，依赖顺序 B1 → B2 → B3，B4 / B5 相互独立）；
3. 全绿后由人工 commit，并把本文件里所有 `待提交` 换成真实 commit hash 与 pytest 通过数；
4. 阶段 B 收尾时补真实 M1 数据对拍（1 品种 × 1 个月 × 3 条策略逐笔手算）；本机未放入真实数据则明确记为「待真实 M1 接入后补齐」，不阻塞本切片收尾；
5. 之后推进 **R1（全量与评估）**：`data.pull` / `data.audit`、21 标的全量 `ingest`、60m 主周期分支与 `tf:60` 端到端测试、内置 TA-Lib 特征网格、`vega run` CLI 入口（以及真数据接入后的逐笔验收）。
