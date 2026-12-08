# Vega 补充路线图（R1 → R4′，R5 推迟）

- 基准：`ttrrei/vega` @ `main` `6036ab4`。R0、R0-H、R1-0、R1-1 已完成并提交（`pytest` 71 passed，真实 21 品种 48.59M 行 M1 数据 `audit ok: True`）；规格为 `docs/interfaces.md` v0.2.18。
- 性质：**对规格 §6 切片表的补充与裁剪**。本文件不替代规格；凡与 `interfaces.md` 冲突之处，都要先出规格修订 diff、经用户确认后才能改代码（见 §5）。
- 日期：2026-12-05（已确认 §6 全部拍板项）。

---

## 0. 执行规则（继承 `AGENTS.md`，不得放宽）

1. 动代码前先读 `docs/interfaces.md`、`docs/engineering_playbook.md` §1/§4/§6/§8.1、`PROGRESS.md`、`git log -n 5`。
2. **TDD 先红后绿**：每个接口至少一个手算字面量测试；先见失败，再写最小实现。
3. **验证才算完成**：声称完成前运行 `.venv/bin/python -m pytest` 并展示完整输出；通过数只增不减。
4. **一次只做当前切片**。门禁（§2）是停止点：未经用户确认，不得越过门禁开工下一个切片。
5. 不自行修改规格、不静默裁决歧义；会改变成交、评分、可见性或存储布局的项，先按 §5 提交文档 diff。
6. 纯核心（`schema/compiler/engine/evaluate`）保持无 I/O；`tests/test_imports.py` 保持绿色；测试经 `VEGA_HOME` 指向临时目录；2026 留出数据不进研究路径。
7. 不引入新依赖，不加未请求的抽象层。每完成一个任务并提交后更新 `PROGRESS.md`（任务名 + commit hash + pytest 通过数 + 下一条要写的测试）。

---

## 1. 决策记录（用户已定）

| # | 决定 | 影响 |
|---|---|---|
| 1 | **G1 正式达标门槛改为 `≥ 15/21`**（作为研究达标与后续放行 2026 Holdout 验证的门槛）；**门禁 A（A2 探针“有信号”底线）保持 `≥ 11/21`**。17 不作门槛，读者直接看 `actual` 即可 | R1-0 / 门禁 A |
| 2 | 主指标（全池几何平均净收益）**不做波动归一化** | 无改动 |
| 3 | **固定 2% 止损保留**。它是 30 倍杠杆下的爆仓底线规则，不是策略参数；`stop_loss`/`stop_gap` 次数的守卫衡量的是接近爆仓的频率 | 无改动 |
| 4 | **有状态出场（追踪止损、止盈、以入场价为锚）后面再做**，不在本路线图内；2% 底线届时仍保留 | §4 |
| 5 | **R4 并发去掉**：`loop` 一次只跑一个 Track；无全局屏障、无并发 worker、无成本预扣锁 | R4′ |
| 6 | **R5 留出验证推迟**，现在只保留 R0 已实现的「研究读取永远看不到 2026」 | §4 |
| 7 | **`catalog.duckdb` 视图保留**；**基础指标库的窗口网格保留**（见 R1-4） | — |
| 8 | **两层存储不做**（AI 新增特征仍走全量重建）；触发复议的条件见 R3 | R3 |
| 9 | `patch` 状态机简化：R2 只保留「归档原文 + 整包校验 + 拒收原因」，不做 `applying/partial` 与 `doctor` 对它们的恢复项 | R2 |
| 10 | **先测手动闭环**（导出 → Web AI → 贴回补丁），再做自动 `loop` | §2 |
| 11 | 文档体系保留（作为 skill 输入）；只需消除互相矛盾处 | R1-0 |
| 12 | **严禁在 YAML（`patch.yaml`）里嵌入任何 Python 代码**：新指标的 `.py` 生成拆成独立 AI 工作流，通过后再由策略 YAML 引用 | R3 / §5 |

---

## 2. 路线与门禁

```
R1 全量与评估（含 R1-7 逐笔对拍） ──▶ [门禁 A：A2 探针 (≥11/21)] ──▶ R2 手动单 Track 闭环
      ──▶ [门禁 B：闭环验收] ──▶ [门禁 C：备份] ──▶ R3 按需特征（独立 .py 生成） ──▶ R4′ 单 Track 自动 loop ──▶ （R5 另行安排）
```

| 门禁 | 内容 | 通过标准 | 不通过 |
|---|---|---|---|
| **A：A2 探针** | 手册里的 A2：「5m/1h 结构特征扣点差后有无正期望」。R1（含 R1-7 逐笔对拍）完成后，手写或让 Web AI 出 5–10 条简单策略，各跑一次完整研究窗口，列出每条的全池几何平均净收益、盈利标的数、开仓数、G1–G5 是否达成 | **基线摸底参考线**：观察是否有候选满足盈利标的数 `≥ 11/21` 且全池几何平均净收益 `> 0` | 记录诊断原因与基线表现，作为 R2 初始教训，**不阻塞进入 R2** |
| **B：闭环验收** | 真实数据上**手动走完一轮**：`patch export` → 整份贴给 Web AI → 贴回补丁 → `patch apply` → 产生新 run → 下一次 `export` 里能看到被消化的教训（`open → used`） | 一轮完整走通，且 `prompts/patch_instructions.md` 已定稿并记录版本；拒收的补丁都有可读的拒收原因 | 先修指令文件与校验，再重试，不进 R3 |
| **C：备份** | 最小备份/恢复可用（见 R3 前置） | 在临时目录演练一次「全部删除 → 恢复 → `build_all` → 重跑一条 run，结果一致」 | 不进 R3 |

---

## 3. 切片任务

### R1　全量与评估

**R1-0　文档与常量同步（先出 diff，确认后改）**
- G1 的 `11` 抽成单个常量，数值改为 `15`（门禁 A 保持 `11` 单独说明，不混用）。现有出现处（grep 全部核对）：
  - 代码：`src/vega/evaluate.py` 的 G1 `target`、`met`、`gap`
  - 规格：`interfaces.md` 的 §2.8（`target=11`）、§2.11 export 示例（`g1_min_profitable_instruments`）、§2.11 的 goals 示例（`target: 11`）、§4.8 的 G1 行与测试描述
  - 其他文档：`requirements.md` 的评估目标段、`design_process.md` 的目标段、`product_playbook.md` 的 A2 kill condition（保留 `≥11/21` 说明或区分 A2 与正式 G1）、Secondary 行、以及 §6.3「剔除最强标的」的数值例子
- 红灯测试（手算）：21 个标的中盈利 14 个 → `met=false`、`gap=1`；15 个 → `met=true`、`gap=0`；盈利 15 个且剔除最强后 20 个中盈利 14 个、中位数与几何平均为正 → G1 与 G5 分别判定。
- 消除矛盾：`requirements.md` 里 `alpha/*.py` 在仓库内、「一等公民代码」的两处，改为与 `interfaces.md` §0.1 一致（`alpha/` 在 `VEGA_HOME` 下）。

**R1-1　21 标的全量接入**：`ingest`（真实 M1 行情）、`audit`、`pull`（从 OCI PAR 下载，需要用户提供 PAR）。`audit` 的 `ok=false` 硬条件见规格 §4.2。

**R1-2　`tf:60` 跨周期与 `store.coverage`**：按规格 §4.6、D3 实现；先核对 R0 已实现到哪里，只补缺口。**1h 缺口取最近一根已收盘 1h（规格已定，不得改动）**。

**R1-3　`evaluate` 全部目标**：G1–G5（G1 用 R1-0 的常量 `15`）、周分布、剔除最强标的；按 `n_bars` 分桶检查 1h 过滤是否被不足整根的 bar 污染（规格 D4）。

**R1-4　内置基础指标库**：**已定** `EMA / SMA / RSI / ATR / ADX` × 固定窗口网格 `[6, 12, 24, 60, 120]`，共 25 列。
- 约束：指标只接收 `mid_o/h/l/c` 与 `volume`，不得使用 bid/ask；每项带 `unit`、`kind`、`warmup_bars`、一句话 `description`。
- 5m 层磁盘约 2–3 GB（两个 generation 约 5 GB）。

**R1-5　读特征的列投影（低优先级，改动小）**
- `store.read_features(..., columns=None)`：只读策略用到的特征列加必要的报价列；`runner` 用现有的 `_collect_strategy_features` 取列清单。视图路径与直读路径都要支持。
- 红灯测试：带 `columns` 读取只返回指定列；同一策略用投影读与全列读，`trades`、`metrics` **逐字节一致**；不传 `columns` 行为不变。

**R1-6　最小 CLI（薄壳）**：`vega init|doctor`、`vega data pull|ingest|audit`、`vega features build`、`vega run <strategy.yaml> [--save <direction>/<track>]`。`patch`、`loop`、`holdout` 命令不在 R1。

**R1-7　真实数据验收（必须先于门禁 A）**
- R0 遗留：1 个品种、1 个月真实 Bid/Ask 行情，3 条不同策略，逐笔成交与手算一致。
- 21 标的性能基线（从 R0-H 移来）：记录一次 `run()` 的耗时、峰值内存，写入 `PROGRESS.md`。

**R1 完成标准**：规格 §8 的 1、3、7 通过；报告可复现；`PROGRESS.md` 已更新。

### 门禁 A：A2 探针（不是代码任务，排在 R1-7 之后）
- 探针 run 保存方向名：**已定** `probe/a2`（不污染正式方向的 `trials`）。
- 产出一张表（手写 md 即可）：策略名、全池几何平均净收益、盈利标的数、开仓数、G1–G5。
- 定位与参考线：**仅作 R1 末期基线摸底诊断，不阻塞进入 R2**；以「至少 1 条策略盈利标的数 `≥ 11/21` 且全池几何平均净收益 `> 0`」作为信号诊断参考线。

### R2　手动单 Track 闭环

- `runs`：`list_runs`、`count_runs`、`read_run` 补全（冻结/退役相关的 `mark_frozen`、`retire` 不做）。
- `lessons`：`add`、`open → used`；教训只由 AI 在补丁的 `new_lessons` 里写，必须引用本 Track 已有的 `source_run`（规格 D9）。
- `patch export`：写 `exports/<direction>_<track>.yaml`，**整份贴给 Web AI 即可使用**（已嵌入指令）；体积预算 ≤ 40KB（规格 §2.11）；R2 不做 `crossover`。
- `patch apply`（简化）：① 归档原文到 `patches/<direction>/<track>/p<NNNN>.yaml`（哪怕被拒）→ ② 整包校验，不写任何 run/特征/教训 → ③ 通过则写策略、逐条跑回测、记录教训、翻转 `open → used` → ④ 写 `p<NNNN>.result.yaml`，状态只有 `applied | rejected | failed`。保留 `TrackBusy` 独占锁；**不做 `applying`/`partial` 状态与 `doctor` 对它们的恢复项**。
- `new_features` 不在 R2（属 R3）。
- **`prompts/patch_instructions.md`**：在真实 export 和真实 Web AI 上反复试，直到拒收率可接受；门禁 B 要求它定稿并记录版本。

### R3　按需特征（前置：门禁 C）

**前置：最小备份/恢复设计（先出规格 diff，对应 D17）**
- 备份范围：`alpha/`、`features/custom_*.yaml`、`runs/`、`lessons/`、`patches/`、以及将来的 `holdout/`；`exports/` 可选；特征缓存与 `config.yml` 不备份。
- OCI 桶**无对象版本控制**，可写 PAR **2040 年过期**：上传**只增不覆盖**（对象名带时间戳 + sha256 清单）；`doctor` 检查 PAR 存在性与有效期。
- 恢复顺序：`alpha/` 与自定义特征索引 → `runs/`、`lessons/`、`patches/` → 最后才 `build_all`。

**独立指标生成与准入执行（严禁 YAML 嵌 Python 代码）**
- 独立工作流：需要新指标时，单独调用 AI（或手工贴给 Web AI）生成独立 `alpha/<feature_name>.py` 与特征元数据 → `features.admit` 校验 → 写入 `alpha/` 与 `features/custom_*.yaml` → `build_all`。**`patch.yaml` 严禁包含任何 Python 代码**，只引用已通过准入并注册的指标名。
- `features.admit`：AST 检查（只许 numpy/talib/math，禁 numpy 文件读写函数）、前缀不变性、子进程沙箱（干净 env、临时空工作目录、禁网、限时限内存）、非常数、预热后有限。
- `build_all` 含新特征仍走 generation 全量重建（规格 D-H1）；**generation 保留份数已定默认 `2`**（可配置为 `1`）。
- 复议两层存储的触发条件：一次全量重建超过 5 分钟，或磁盘不足。

### R4′　单 Track 自动 loop（前置：门禁 B 通过，且 P2 探针结论为「带教训优于不带」）

- P2 探针（手册 A3）：同一批 export，一臂带教训、一臂不带，比较 AI 提案的信息量。不优于就不做自动化，继续手动。
- `llm`：`LLMClient` 抽象接口 + **已定先接 Google AI API Key（Gemini）适配器**（保留薄接口设计，后续可扩展其他提供商）。
- `loop.run`：单 Track 顺序执行；补丁被拒时带原因重试至多 2 次；成本软上限用进程内累计计数（`CostCapReached`）。
- **删除**：全局屏障、多 Track 并发 worker、成本预扣锁、`barrier` 参数。排行榜用已有的纯函数 `rank_runs` 做一个只读命令即可。

---

## 4. 暂缓 / 不做

- **R5 留出验证**：推迟。现状保留：研究读取永远看不到 2026；`store` 的 HOLDOUT 读取无令牌即 `HoldoutLocked`。注意 A5：2026 年到 10 月 23 日的部分行情曾被旧版使用，窗口已部分消耗，必须在未来验证报告里标明。
- **有状态出场**：另立设计，不在本路线图内。
- **波动归一化、两层存储、`crossover`（R2 内）、patch 的 `applying/partial` 状态**：不做。
- `config.load` 与 `duckdb_threads/memory_limit/oci_data_par_url` 的接线：随 R1 的 `vega init/doctor` 一并处理。
- 不改 `schema/compiler/engine/evaluate` 既有撮合与统计语义。

---

## 5. 需要先出规格修订 diff 的位置（经用户确认后才能合入）

| 位置 | 内容 |
|---|---|
| §2.8、§2.11、§4.8 | G1 目标 11 → 15（常量化）；区分门禁 A（11）与正式 G1（15） |
| §2.12、§4.12 | **删除 `patch.yaml` 内嵌 Python 代码约定**，改为独立 `.py` 生成与准入工作流；`patch` 状态简化为 `applied \| rejected \| failed`；R2 不做 `crossover`；删除对 `applying/partial` 的 `doctor` 检查 |
| §6 切片表 | R4 改为 R4′（单 Track 顺序）；R5 标为推迟；R1 补入内置指标库（25 列）、列投影、最小 CLI，且 R1-7 对拍先于门禁 A |
| §4.4 | `read_features` 增加 `columns` 参数 |
| §4.13、§4.14 | `loop` 去并发与屏障（默认 Gemini 适配器）；`holdout` 标为推迟 |
| D17 | 备份/恢复最小设计与新增配置字段（只增不覆盖、无桶版本控制、PAR 2040 过期） |
| `requirements.md` | `alpha/` 位置、G1 数值、并发相关描述 |
| `product_playbook.md` | A2（11）与 G1（15）区分、例子里的 11 → 15；§4.3 的编排说明 |

---

## 6. 已确认项（2026-12-05 定案）

1. R1-4 内置指标清单：`EMA / SMA / RSI / ATR / ADX` × `[6, 12, 24, 60, 120]`（25 列）。
2. 门禁 A「有信号」标准：`≥ 11/21` 盈利且全池几何平均净收益 `> 0`；正式 G1（进 2026 留出前置）：`≥ 15/21` 盈利。
3. generation 保留份数：`2` 份。
4. R4′ LLM 提供商：先接 Google AI API Key（Gemini），保留统一 Python 接口。
5. OCI 备份：无对象版本控制（采用只增不覆盖 + 时间戳 + sha256 清单），可写 PAR 2040 年过期。
6. 探针 run 方向名：`probe/a2`。
