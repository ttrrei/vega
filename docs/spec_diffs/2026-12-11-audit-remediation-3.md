# 规格修订：审计整改第二轮的**用户裁决记录**（A7 / A5.1 / A5.2 / A6 / A9）

- 仓库：`ttrrei/vega`，工作基线 `91f12f4`（v0.2.29），原始基线 `bfa9385`
- 来源：独立验收的**验收未通过项**（A3 FAIL、A7 PARTIAL、A5.1/A5.2/A6/A9 NOT_DONE）
- 日期：2026-12-11
- 状态：**已裁决，可据以实施**。本文替换上一轮（`docs/spec_diffs/2026-12-11-audit-remediation-2.md`）里由整改者代拟的"用户已裁决"自述。

---

## 0. 裁决来源与复核声明

> **裁决来源：用户 2026-12-11 对话确认。**

用户于 2026-12-11 在对话中确认，采纳独立评审的建议，具体为下表五条。

**本记录由整改者代为录入，请用户在仓库中复核**：本文件是代录稿，内容按对话原样转写，未做增补；若与用户在对话中的原话有出入，以对话原话为准，并请指出更正。

---

## 1. 裁决表（原样录入）

| 编号 | 裁决 |
|---|---|
| A7 | 特征退化（分母为零或极小、平坦窗口）**输出 NaN**，不用中性值伪装；同步修正 `admit` 的"预热后全部有限"为"有限，或登记为退化点的 NaN" |
| A5.1 | `data_id` 纳入 1h 文件摘要 |
| A5.2 | 特征签名纳入 helper 摘要与依赖版本，使用显式的 `FEATURE_CALC_VERSION` 常量加 `talib`/`numpy` 版本，**不得**哈希整个 `features.py` |
| A6 | 排名可比性：可比键 `(data_id, engine_version, report_version, 常量摘要)`；零交易刷分：超过 20% 的标的零交易即标 `thin`，**只展示不改排序** |
| A9 | 降级：本轮只记录每个特征的 `converge_bars` 元数据并写入提示词警示，**不做**数据层预热、不改评估窗口 |

---

## 2. 每条裁决改了哪段规格

### A7 —— 退化值口径（NaN）

- **改动**：v0.2.13「`source: talib` 的特征在退化点取 TA-Lib 原生值」**作废**；退化（分母为零/非有限/相对价格尺度可忽略）与平坦窗口一律输出 `NaN`（Kleene 未知）。中性 `0.5`/`0.0`/`1.0` 会被 AI 误读成"真实中性"（如 `atr_dist=0.0` 被读成"恰在均线上"）。
- **连带**：`features.admit` 的门禁③由「`warmup_bars` 之后**全部有限**」改为「`warmup_bars` 之后**有限，或为登记在案的退化点 `NaN`**」；事件锚定特征在首个事件之前的前导 `NaN` 属登记在案的退化点，予以豁免（§4.5 `admit` 与 §9 D18 同步）。
- **不受影响**：`bb_width_*` 的分母是价格水平（恒 >0），平坦带上的 `0.0` 是**真实带宽**，保留；`RSI`/`ADX`/`DI` 冻结陈旧值 → 保留原生值，记为**已知限制**。

### A5.1 —— `data_id` 覆盖 1h 层

- **改动**：ingest manifest 每标的记录 `sha256_5m` 与 `sha256_1h`；`store.compute_data_id` 同时纳入两者；`DATA_ID_VERSION` 由 1 升为 2；`data.audit` 对 1h 文件同样做 SHA 校验。
- **连带**：旧 manifest（只有 `sha256`，无 `sha256_1h`）视为**未迁移**：`run`/`audit` 给出明确的 `DataIdOutdated`（登记到 `errors.py` 与 §7），不静默通过；迁移由显式命令 `vega data rehash --yes` 完成（**必须 `--yes`**），输出提示"所有现有 generation 将变为 stale，需重建"。
- **破坏性**：`data_id` 全部变化 → 已发布 generation 变 stale → **一次重建**即可（与 A5.2 合并到同一次提交系列，用户只需重建一次）。

### A5.2 —— 特征签名纳入 helper 与依赖版本

- **改动**：新增显式常量 `FEATURE_CALC_VERSION`（初值 `"1"`，公共计算逻辑变化时由人手动递增）；`feature_signature` 拼入 `talib.__version__` 与 `numpy.__version__`（**所有**内置特征，包括纯 TA-Lib 特征）；对 `_safe_ratio` 及其他被 special 实现共同依赖的私有 helper，用 `inspect.getsource` 取源码哈希拼入各 special 特征的 `_impl_digest`。
- **红线**：**不得**哈希整个 `features.py`（无关改动会误触发全量失效）。
- **范围**：`source: python` 特征的签名逻辑本轮**不动**（属 B 类）。

### A6 —— 排名可比性与零交易标记

- **改动**：`rank_runs` 计算可比键 `key = (meta.data_id, meta.engine_version, meta.report_version, constants_digest)`，`constants_digest` 取 `meta.constants` 的稳定哈希（排序键、规范化浮点）。参考键默认取"当前环境"的键（当前 manifest 的 `data_id`、当前 `ENGINE_VERSION`、`REPORT_VERSION`、当前常量），允许调用方显式传入 `key=` 覆盖；与参考键不同的 run 进入 `excluded`，原因 `incomparable`，并写出具体哪个字段不同。
- **零交易标记**：`pool.n_zero_trade / n_universe > 0.20` 时，该 run 带 `thin=true`（`rank_runs` 结果与 `export.core_metrics`）——**只展示、不改排序、不排除**。
- **红线**：同键排序必须与基线逐位一致（**不得改动 `rank_key`**）；旧 run（缺 `data_id` 等字段）视为 `incomparable` 并说明原因，**不得抛异常**。

### A9 —— 降级为"只记录 `converge_bars`"

- **改动**：`FeatureSpec` 增加可选字段 `converge_bars: int | None`（**元数据，不得进入 `feature_signature` / `feature_set_id`**）；新增 `scripts/measure_converge_bars.py` 测量并写回 `features/builtin_talib.yaml`；`vega features list` 与特征摘要展示 `converge_bars`；`prompts/patch_instructions.md` 写入长窗口递归特征的未收敛警示。
- **红线**：**不做**数据层预热、**不改**评估窗口、`coverage` 口径与 G2/G3 分母保持不变、**不往数据层预置历史**。

---

## 3. 本轮不做的事（裁决之外的边界）

- B2（`admit` 门禁全集）、B3.3（sidecar 两层存储）、B4（特征账本/共线/多重检验）、B5（血缘）、B7（跨周期 `ref_tf` 与新特征批次）：**本轮不动**。
- `export`（`patch.export`，R2 切片）与 `holdout`：尚未实现，R3/A6/R4 中涉及的 `export` 侧字段以**共享纯函数**形式先落地（`evaluate`/`features`），待 `export` 实现时直接取用。
- G1–G5 阈值、2% 止损、点差口径、撮合语义、`TRADES_COLUMNS`、`REPORT_VERSION`、golden 测试及其 fixture：**不得修改**。
