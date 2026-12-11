# 规格修订 diff：审计整改第二批（需用户确认）

- 仓库：`ttrrei/vega`，基准 `338928f`（v0.2.29 审计整改第一批之后）
- 来源：`final.md` 合并审计中标注 **【需规格 diff】** 的条目
- 日期：2026-12-11
- 状态：**待确认**。本文每条给出「现状 → 拟改 → 影响 → 建议」，确认后才动代码。

---

## 摘要：哪些数会变

| 编号 | 事项 | 改后必须做的事 | 破坏性 |
|---|---|---|---|
| A5.1 | `data_id` 覆盖 1h | 重新 `vega data ingest`（manifest 增 1h SHA）→ `data_id` 变化 → **全部历史 run 的 `meta.data_id` 失效**，冻结清单需重签 | 高 |
| A5.2 | 特征签名纳入 helper 与依赖版本 | `feature_set_id` 变化 → **必须重建特征表**；历史 run 复现需旧 registry 快照 | 中 |
| A6 | `rank_runs` 可比键 + 零交易刷分 | 历史 run 的排名重排；`excluded` 原因表新增 `incomparable` | 中 |
| B2 | `features.admit` 规则 | 新增门禁，**不放行任何现有自定义特征**（当前为 0 个） | 低 |
| B3.3 | 两层存储（sidecar） | 宽表与自定义特征分离 → 建库产物布局变化 | 高 |
| B3.4 | 复议触发条件 | 触发更频繁 → **建议改为"提示"而非"自动切换"** | 低 |
| B4 | 特征账本 / 共线门禁 / 多重检验 | `rank_key` 增加 trials 惩罚 → 历史 run 的相对名次变化 | 中 |
| B5 | 血缘与 holdout 校验口径 | `holdout` 尚未实现（R5 推迟），本轮只做 `run` 侧血缘 | 低 |
| B7 | 跨周期 `ref_tf` + 新特征批次 | DSL 新语法 + 宽表加列 → 重建 | 中 |

---

## A5.1 `data_id` 覆盖 1h 层

**现状**：`store.compute_data_id` 只哈希 ingest manifest 里的 5m 文件 SHA-256（`data.py:324`、`store.py:305-321`）；`data.audit` 也只校验 5m。1h 文件被改写（且结构合法）时，`data_id` 不变、audit 不报。

**拟改**：
1. ingest manifest 每个标的记录 `sha256_5m` 与 `sha256_1h`（1m 层不入哈希，因为 1m 只用于聚合）。
2. `compute_data_id` 把两者拼进摘要，**`DATA_ID_VERSION` 由 1 升为 2**。
3. `data.audit` 对 1h 文件同样做 SHA 校验，与 manifest 比对。

**影响**：
- `data_id` 全部变化 → `runner` 的 `source_data_id != data_id` 检查会拒绝用旧特征表跑 → 必须先重建特征表。
- 已冻结的 run（§4.14 冻结清单里的 `data_sha`）不受影响（冻结清单存的是独立 `data_sha`），但 `meta.data_id` 字段的语义变了，历史 run 的 `meta` 不再可比。

**建议**：**采纳**。1h 层参与身份是数据完整性的底线；代价是重签一次 manifest 与一次重建（约 90 秒）。

**备选**：只把 1h SHA 写进 manifest 与 audit 报告，但**不进 `data_id`**——这样身份仍只锚定 5m，1h 漂移只告警不阻断。代价是"1h 被改而 5m 未改"的组合仍然静默。

---

## A5.2 特征签名纳入公共 helper 与依赖版本

**现状**：`feature_signature` 对纯 TA-Lib 特征只哈希 `params`，对 Vega 自算特征哈希「params + 自身实现源码」。**不含** `_safe_ratio` 等公共 helper，也**不含** TA-Lib/numpy 版本。于是：改 `_safe_ratio` 不改 `feature_set_id`；换 TA-Lib 版本也不改。

**拟改**：
1. 新增显式常量 `FEATURE_CALC_VERSION = "1"`（口径变更时手动 +1）。
2. `feature_signature` 在**每个**特征上拼入 `FEATURE_CALC_VERSION` 与 `talib.__version__`、`numpy.__version__`。
3. `_safe_ratio` 的源码摘要单独拼入（它影响所有比率类特征）。
4. **不**对整个 `features.py` 做哈希（会因无关改动而全量失效）。

**影响**：`feature_set_id` 变化 → 必须重建特征表；历史 run 的复现需要"旧 registry 快照"（与 B5 同一件事）。

**建议**：**采纳**。这是 D-H2 的直接延伸：现在改 `_safe_ratio` 会改变所有比率列的数值，却不改 id——正是"同 id 异值"。

**备选**：只纳入 `FEATURE_CALC_VERSION`（手动 bump），不纳入依赖版本——改动更轻，但换 TA-Lib 版本仍会静默改变数值。

---

## A6 排名可比性与零交易刷分

**现状**：`evaluate.rank_runs` 只看 `pool.complete`、`geomean/median` 非空、未冻结未退役，**不**比较 `data_id`/`engine_version`/`report_version`/常量；零交易标的以 `0.0` 计入池均值与中位数。

**拟改**：
1. `rank_runs` 计算可比键 `(data_id, engine_version, report_version, 常量摘要)`；键不同的 run 放进 `excluded`，原因 `incomparable`，**同榜只允许同键**。
2. 报告与 `core_metrics` 暴露 `n_zero_trade`（已在 `pool.n_zero_trade`）。
3. 零交易刷分的处置**需你定阈值**（见下）。

**影响**：历史 run 的排行榜重排；`excluded` 的 `reasons` 词表新增一项（§4.13 定义了固定顺序 `incomplete, frozen, retired`，需扩为 `incomplete, incomparable, frozen, retired`）。

**零交易阈值（需你裁定）**：

| 选项 | 规则 | 效果 |
|---|---|---|
| a | 不排除，只在 `core_metrics` 标注 `n_zero_trade` | 榜不变，只是看得见 |
| b | `n_zero_trade / n_universe > 20%` 的 run 标 `excluded: thin` | 拦掉"只跑动 1–2 个标的"的 run |
| c | 任一标的零交易占比 > 50% 即排除 | 最严，可能误伤稀疏策略 |

**建议**：**b**（20% 阈值 + `thin` 原因）。a 只增加可见性，c 会误伤。

---

## A7 退化值与平坦窗口口径（**已按你的裁决落地，此处备案**）

你已裁定「退化输出 NaN（Kleene 未知）」，代码已改（commit `b73e415`），本文仅记录它改了什么规格：

- v0.2.13「`source: talib` 的特征在退化点取 TA-Lib 原生值」**作废**。
- 新的口径：分母为零/非有限/相对价格尺度（`eps=1e-9` × 价格）可忽略 → **NaN**；`WILLR`/`STOCH`/`MFI`/`CCI` 在窗口价差为 0 → **NaN**。
- `RSI`/`ADX`/`DI` 冻结陈旧值 → **保留原生值**，记为已知限制。
- `warmup_bars` 语义随之改为「预热后允许 NaN（登记退化点）」；`admit` 的门禁③须改按「无未登记退化点」检查（见 B2）。
- 真机实测：旧 136 列与 `g0004` **逐位一致**（真实数据上退化点未触发），故 `g0005` 无需重跑历史 run。

---

## B2 `features.admit` 规则（R3 前置）

**现状**：`admit` 不存在；`compute_table` 对非 talib 抛 `NotImplementedError`；`features.build_all` 遇 `source: python` 现在**取锁前**即报 `FeatureSourceUnsupported`（本轮已落地）。

**拟改**（新增 `features.admit` 与 `source: python` 链路）：

| 门禁 | 规则 | 理由 |
|---|---|---|
| ① 命名 | 不得与基列（`time/volume/n_bars/mid_*/bid_*/ask_*`）及 `open/high/low/close` 冲突 | 防遮蔽 |
| ② 签名 | 哈希**规范化后的 `compute` 函数体**（AST 去注释与 docstring） | 改一行注释不该让所有引用它的 run 假 stale |
| ③ 完整性 | 准入时把 `alpha/<n>.py` 的 sha256 写进注册表，构建时加载前核对 | 防 TOCTOU |
| ④ 单位 | 建立生产注册表（当前 `allowed_units` 只存在于测试里）；准入时做**尺度不变性**（价格整体乘 k，无量纲特征不变、`price`/`price_delta` 线性放大）+ **分位数值域核对** | 现在 `unit` 是自由字符串 |
| ⑤ 预热 | 有效样本 ≥500 且占比 ≥25%；`warmup_bars ≤ 样本长度/4`；**双向**检查（声明偏大也拒）；多长度样本（2000/8000）前缀不变性，切点落在有效区；用 head 截断实测 `converge_bars` 并登记 | `warmup_bars` 现在只是"首个非 NaN 位置"，不是收敛长度 |
| ⑥ 样本 | 含平坦窗口与跳空段，覆盖 5m 与 1h；2000 根必须通过、50 万根 × 21 品种的纯 Python 循环必须拦下 | 复杂度压测 |
| ⑦ 事件锚定 | D18 引用了已删除的 `new_features`；事件锚定特征首个事件前必为 NaN，与「预热后全部有限」自相矛盾 → 需显式豁免或改写定义 | 规格自相矛盾 |
| ⑧ 隔离 | 单个特征在全量数据上失败 → **隔离（quarantine）并报告**，不让整代失败 | 建库 57 秒不能白扔 |
| ⑨ 安全 | **AST 白名单不是安全边界**：真实执行需 OS 级隔离（干净 env、临时空目录、禁网、限时限内存、只读代码） | AST 检查挡不住 `import os` 之后的任何事 |

**影响**：当前自定义特征数为 0 → 本轮**不放行任何存量特征**，纯增量。

**建议**：**采纳 ①–⑧**。**⑨ 需你定**：本机无法提供容器级隔离（无 `unshare -n` 权限），只能做到「子进程 + 干净 env + 临时 cwd + `RLIMIT_CPU/RLIMIT_AS` + 只读代码 + 超时」；在文档里写明这是**削弱版隔离**，真实部署应换容器。

---

## B3 存储：候选试算 + sidecar + 复议触发

**现状**：宽表（133 特征列 × 15 基列 × 21 标的 × 2 周期）对内置特征是**不可变**的；自定义特征若直接进宽表，库会随特征数膨胀（当前单代 8.0G，136 列 9.9G）。

**拟改**：
1. **B3.1 Parquet 编码**（**已落地**）：zstd + BYTE_STREAM_SPLIT + 关字典 → 单代 8.0G（−19%，且多 12 列），数值逐位一致。**（2026-12-11 更正：耗时未经同条件对照——此前建库 57.48s、此次 85.5s，并非同条件，耗时并未证明下降，不得声称真机已提速；对照脚本见 `scripts/bench_parquet_encoding.py`，留给用户在真机同条件下复测）**
2. **B3.2 候选试算**：新特征不立即进正式 registry，先在内存里叠加到 `feats_main` 回测，通过才晋升。
3. **B3.3 sidecar 两层存储**：自定义特征按 `(feature, tf, instrument)` 存 sidecar（整列存 + time 哈希校验，**避免稀疏 JOIN 把缺失变成 NaN 语义污染**），读层按 time 合并；发布用 composite manifest；run 起点 pin 快照。
4. **B3.4 复议触发**：改为**任一命中即切**——磁盘约 175 列（`keep=2`）、单会话 build ≥8 次、自定义特征 ≥12 个、单 generation >25 GB、build 墙钟 >150 s。

**冲突**：B3.3 与 **§9 决策 #8（两层存储不做）** 直接冲突。

**建议**：
- B3.1 **已落地** ✓
- B3.2 **采纳**（纯内存，不改存储）。
- B3.3 **建议推迟到 R3**：它改发布产物布局，且当前自定义特征为 0，没有实际收益；等第一个 `source: python` 特征要落地时再定。
- B3.4 **采纳，但只作提示**（打印"建议复议存储方案"），**不自动切换**——自动切换会让一次长 build 被中途改方案，比现在更糟。

---

## B4 特征归因与治理

**现状**：无特征账本、无共线门禁、无对照实验；`trials` 只数 run。

**拟改**：
1. **冻结基线 A/B**：同一策略 YAML，替换/追加新特征前后对比 pool geomean/profitable_count/median/hard_stops；AI 不得在同一轮既改特征又改策略，阶段 A 的试验也要计入 `trials`。
2. **零特征对照**：为每个候选生成时间错位或块洗牌的对照特征（内存中），要求 uplift 超过对照分布的 95 分位。
3. **共线门禁**：与现有特征算 Spearman，|ρ| > 0.9–0.95 拒绝（`bb_mid_*` 与 `sma_*` 已完全冗余，是现成反例）。
4. **特征账本**：状态机 `proposed → admitted → active → retired`；记录被哪些 run 引用、阶段 A Delta、共线簇、`converge_bars`、sha256；`retired` 特征保持可按需计算（冻结策略复现需要），不占宽表。
5. **多重检验**：`trials` 扩展为 `{runs, feature_proposals, admitted_features, referenced_features}`；`rank_key` 加 trials 惩罚；YAML 规范化哈希去重 + 近似重复检测；"最优 run"要求参数扰动检验。
6. **交接**：`loop` 增加结构化 `feature_requests`（`{name, hypothesis, formula_description, suggested_unit}`，不含代码）。

**无法在本轮完成的部分**：`lessons`（`void` 状态、`used` 与"已验证"分离）与 `loop`（`feature_requests` 路由）依赖尚未实现的 `lessons.py`/`loop.py`（R2/R4′ 切片）→ **本轮只做 1–5 中不依赖它们的纯函数部分**，且 5 的 `rank_key` 惩罚会改变历史 run 名次。

**建议**：**采纳 1–5**，其中 **5 的 `rank_key` 惩罚建议只作展示**（在 `core_metrics` 里显示 trials 数），不写进 `rank_key`——否则"最好的 run"会因为试验次数多而被压下去，而这正是多重检验要提示的东西，不该悄悄改排序。

---

## B5 血缘与兼容

**现状**：run 的 `meta.features_used` 只存逐特征签名摘要；`holdout.verify`（未实现）按 `interfaces.md:532` 比对全局 `feature_set_id`；`export` 的 `features` 列表"永远保留"。

**拟改**：
1. run 保存所用特征的 **manifest**（id、name、version、code hash、unit、warmup、依赖版本），而不只是签名摘要。
2. 退役不删除历史 source；重放用对应的 registry 快照而非当前 registry。
3. `holdout.verify` 改为比对**逐特征摘要**（`features_used`），不比对全局 `feature_set_id`（R3 每加一个特征就会让冻结清单失配）。
4. `export` 的 `features` 列表可裁剪（否则特征库膨胀触发 `ExportTooLarge`）。

**影响**：1 是纯增量（`meta.features` 新字段）；3、4 依赖 `holdout`/`patch.export`，尚未实现。

**建议**：**采纳 1 与 2**（本轮可做），3、4 随 `holdout`/`patch` 实现一起做。

---

## B7 特征与 DSL 表达力补缺

**现状**：DSL 无时间算子、无跨周期引用、无事件锚定；特征层缺 K 线结构、缺口、时间、效率比等。

**拟改**（按优先级）：
1. 前 N 根突破 → **已由 A1 的 `donchian_*_prev_*` 覆盖** ✓
2. K 线结构：`body_atr`/`upwick_atr`/`dnwick_atr`/`range_atr`/`close_loc`（TA-Lib `BOP` 可直接走现有分派器）
3. 缺口：`gap_atr`/`bars_since_gap`/`is_full_bar`（`kind: bool` 目前无真实特征覆盖）
4. 时间：`utc_hour`/`utc_dow`/会话标志（需 `compute` 拿到 `time` 输入，见 B2.7）
5. **跨周期**：DSL 增加 `ref_tf`，让"5m close 对 1h EMA/ATR"可表达（`compiler._align_1h_to_main` 已有对齐逻辑）
6. 体制/效率：Kaufman 效率比、`LINEARREG_SLOPE/ATR`、AROON/AROONOSC、CMO
7. 二阶与分位：波动率/动量变化率、`natr` 滚动分位、`roc_atr` 二阶差分、`macd_*/ATR`
8. 量价：量能 z-score（volume 是报价更新次数，只作相对活跃度；MFI 描述应标注为 tick-activity proxy）
9. 可选：`micro_mid_gap_bps`（`mid ≠ (bid+ask)/2` 已实测）——与 D12（指标只用 mid）冲突，只能作为独立观测列

**影响**：每批新列都要重建宽表（当前单代 8.0G；每 10 列约 +0.55G）。第 5 项改 DSL 语法（`schema`/`compiler`/`runner` 三处），是本批里唯一改**语义**的项。

**建议**：**采纳 2、3、6**（纯增量列，不改语义）；**第 4 项**随 B2 的 `time` 输入一起做；**第 5 项（跨周期 `ref_tf`）单独出 diff**（改 DSL 语义，影响所有策略解析）；第 7、8 项等 R3 的自定义特征链路可用后再做。

---

## 需要你回复的四件事

1. **A5.1**：`data_id` 是否纳入 1h 的 SHA？（建议：纳入，代价是重签 manifest + 一次重建）
2. **A5.2**：特征签名是否纳入依赖版本与 `_safe_ratio` 摘要？（建议：纳入）
3. **A6**：零交易刷分的处置取 a / b / c？（建议：b，20% 阈值 + `thin` 原因）
4. **B2.⑨ / B3.3 / B4.5 / B7.5**：安全隔离的削弱版可否接受？两层存储推迟到 R3？`rank_key` 惩罚只展示不改排序？跨周期 `ref_tf` 单独出 diff？
