# Vega 量化交易算法发现系统 — 完整需求规格说明书

## 1. 项目定位与边界

**Vega** 是一个纯本地运行的**交易算法发现与自动迭代平台**（目标运行环境：48GB 内存 + 12 虚拟线程本地虚拟机）。核心目标是以极简的工程结构，通过“多 Track 隔离 + 双模 AI 闭环 + 按需构造结构特征”，高效筛选出在真实盘口点差下具备稳健期望值的交易策略。

### 1.1 明确不做（Non-Goals）
* **不做账户级组合管理**：不计算账户净值曲线（Equity Curve）、仓位配比（Position Sizing）、杠杆、保证金、HWM 或组合级 Sharpe / Max Drawdown；仅做单品种交易级（Trade-level）与跨品种中位数统计。
* **不做真实交易日历**：首轮回测按历史报价推进，不引入节假日或交易日历回调。
* **不做云端实时调度**：不依赖远程数据库（Oracle DB / Supabase）或分布式集群；仅保留从 OCI Bucket 下载原始行情及将本地代码/配置备份至 OCI 的能力。
* **不做实盘下单**：系统只产出策略规则、回测报告与逐笔交易明细，不接入券商实盘执行。

---

## 2. 系统架构与并发模型

系统采用 **“只读 DuckDB 视图目录 + 不可变文件落盘 + `:memory:` DuckDB 即席分析”** 的极简架构：

* **`catalog.duckdb` 寻优期只读**：仅在前置数据准备或特征重建时写入视图定义；进入策略回测与寻优阶段后以 `read_only=True` 打开 `catalog.duckdb` 读取研究视图（当前路线图采用单 Track 顺序迭代）。
* **不可变结果落盘**：每次回测只往自身独立路径 `runs/<direction>/<track>/<run_id>/`（`run_id` 为 Track 内递增编号，如 `r0001`）写入 `strategy.yaml`、`metrics.json`、`trades.parquet`（默认不保存逐 bar 的 `signals.parquet` 以控制磁盘体积）。
* **即席跨策略查询**：导出上下文或生成排行榜时，使用内存态 `:memory:` DuckDB 通过 `read_json_auto` 与 `read_parquet` 扫盘聚合。

### 2.1 存储约束

不规定具体目录树，布局以代码里的路径定义为准（每个路径在 `config.py` 中集中定义一次）。必须满足：

* **仓库与数据分开**：代码仓库只放代码、内置特征索引（`features/builtin_talib.yaml`）、示例配置和测试。行情、自定义特征索引（`features/custom_*.yaml`）与自定义特征代码（`alpha/*.py`）、运行产物、教训、导出等都放在仓库之外的本地工作目录（默认 `~/.vega/`，可用 `VEGA_HOME` 覆盖），其中数据、自定义特征代码与策略/运行产物通过 OCI PAR URL 备份；可本地重算的特征 Parquet 缓存既不上 Git 也不上 OCI（见 `interfaces.md` §0.1 与 D17）。
* **行情**：按标的、按周期存 Parquet（`1m`、`5m`、`1h` 与特征宽表）；特征宽表透传 `mid_*`、`bid_*`、`ask_*` 报价列。
* **回测结果**：写入各自独立、写后不可改的目录 `runs/<direction>/<track>/<run_id>/`，含 `strategy.yaml`、`metrics.json`、`trades.parquet`。
* **教训**按 Track 独立存放；导出的上下文、补丁归档、留出验证的封存报告各有自己的位置，其中**封存报告不得放在 AI 能扫描到的位置**。
* **私密配置**（OCI PAR、OANDA Token、LLM API Key）只在本地 `config.yml`，永不进仓库、不进日志。

---

## 3. 前置数据准备需求（独立于寻优闭环）

| 步骤 | 命令 | 核心逻辑 | 产出 |
| :--- | :--- | :--- | :--- |
| **初始化** | `vega init` / `vega doctor` | 创建 `~/.vega/` 与仓库目录，校验 Python 3.12、`TA-Lib`、DuckDB（`threads=12`, `memory_limit='24GB'`）、OCI PAR 与 API Key。 | `config.yml`、空 `catalog.duckdb`、自检状态。 |
| **主数据源拉取** | `vega data pull` | 从 **OCI Bucket (PAR URL)** 幂等下载原始压缩包，校验并单品种清洗（过滤 `is_complete=TRUE`、校验 `ask >= bid`、按 `time` 去重）写入 `1m`，再聚合为 `5m` 和 `1h`（**必须保留 `mid_o/h/l/c`、`bid_o/h/l/c`、`ask_o/h/l/c`、`volume`、`n_bars`**）。 | `data/{1m,5m,1h}/<inst>.parquet`、`catalog.duckdb`（`ohlcv_5m`/`1h`）。 |
| **补充数据源** | `vega data oanda` | *(辅助功能)* 按指定品种与 UTC 时间窗从 OANDA 拉取 `M1 (MBA)` 报价，原子写 `.tmp` 替换后走同一套清洗聚合逻辑。 | 补全后的 `data/{1m,5m,1h}/<inst>.parquet`。 |

---

## 4. 特征库架构与自定义特征需求

### 4.1 索引与逻辑分离设计
* **YAML 只做索引清单，Python 代码放独立 `.py` 文件**：内置特征索引放仓库 `features/builtin_talib.yaml`；自定义特征索引（`features/custom_*.yaml`）与 Python 代码（`alpha/*.py`）统一放在 `VEGA_HOME` 下，方便独立测试与备份至 OCI。
* **按类型拆分索引 YAML（`features/*.yaml`）**：
  * `features/builtin_talib.yaml`：默认基础库（`source: talib`），固定为 `EMA / SMA / RSI / ATR / ADX` × 窗口网格 `[6, 12, 24, 60, 120]`（共 25 列），保持稳定只读。
  * `features/custom_<category>.yaml`（位于 `VEGA_HOME/features/`）：自定义特征索引（`source: python`），明确标出对应的 Python 模块与函数入口：

```yaml
category: structure
features:
  - name: swing_breakout_dist_20
    source: python
    module: alpha.swing_breakout_dist_20:compute
    timeframe: both                  # 5m | 1h | both
    kind: value                      # value | bool
    enabled: true
    description: "收盘价相对过去20根最高价的ATR归一化突破距离"
```

### 4.2 特征计算与重建规则
* **严格基于 Mid 计算**：所有内置 TA-Lib 与自定义 `.py` 特征均只接收 `mid_o/h/l/c` 与 `volume`，严禁使用 `bid` / `ask` 计算指标。
* **报价列透传**：`vega features build` 落盘的 `data/features/{5m,1h}/<inst>.parquet` 与 `catalog.duckdb` 视图必须透传保留 `mid_*`、`bid_*`、`ask_*` 报价列，保证回测时单表直出、无需跨表 Join。
* **全量重跑策略**：利用 48GB 内存 + 12 线程优势，每次新增或停用特征后直接全量重算特征库（逐品种循环防 OOM），杜绝增量列合并导致的数据不一致。

### 4.3 自定义特征准入三道门禁（`vega features add`）
当人工或 AI 提出新特征时，必须依次通过以下校验，否则直接拒绝写入：
1. **AST 静态安全扫描**：校验函数签名为 `def compute(o, h, l, c, v)`，仅允许导入 `numpy`、`talib`、`math`，禁止文件、网络、系统调用、动态执行及 `numpy` 文件读写函数（`save`/`load`/`savetxt`/`loadtxt`/`fromfile`/`tofile`/`memmap`）。
2. **防未来函数截断测试（Prefix Invariance Test）**：抽取真实 2,000 根 K 线，对比全量输出 `f_full[:1500]` 与截断前 1,500 根计算输出 `f_trunc[:1500]`，强制要求逐元素完全相等（`np.allclose(..., equal_nan=True)`）。
3. **有效性与性能门禁**：独立子进程沙箱（干净 `env`、临时空工作目录、禁网、限时限内存）完成；输出长度匹配，非全 `NaN`、非零方差常数、预热后有限；通过后落盘 `VEGA_HOME/alpha/<name>.py`、追加索引至 `VEGA_HOME/features/custom_<category>.yaml`，并自动触发 `vega features build`。

---

## 5. 策略编译、Bid/Ask 撮合与防过拟合门禁

### 5.1 策略规范
* 策略采用声明式 YAML（`timeframe_minutes: 5 | 60`、`entry.long/short`、`exit.long/short`；不含 `execution` 块，止损与成本都不由策略指定，出现相关字段直接拒收）。引擎的唯一百分比止损是基于实际开仓成交价的 **2% 强制平仓**，作为引擎常量（`stop_loss_pct = 0.02`），不出现在策略 YAML 中。多头按可平仓的 Bid 触发，空头按可平仓的 Ask 触发。历史报价跳空可能使回测亏损超过 2%。
* **条件语法**：由比较（`eq/ne/gt/gte/lt/lte`，右侧为常量或另一特征）与 `all/any/not` 组合而成。所有特征与价格序列（`open/high/low/close`）都基于 Mid；Bid/Ask 只用于成交与止损。策略 YAML 不含时间窗口算子（如连续 N 根、最近 N 根内出现过），需要时间逻辑时通过自定义特征表达（同样要过防未来函数门禁）。完整语法见 `interfaces.md` §2.3（决定于 2026-11）。
* **结构退出**是策略定义出场的唯一方式。每个启用的开仓方向必须声明该笔交易依赖的市场结构，并在对应的 `exit.long` 或 `exit.short` 中表达可计算的结构破坏条件。固定百分比止盈、自定义百分比止损和独立超时平仓从策略出场规则中移除。指标和自定义特征（包括带时间窗口的特征，如连续 N 根、距上次事件的根数）可用于表达可检验的结构破坏。
* **开仓与出场独立定义**。开仓规则判定何时建立对市场结构的预期，出场规则判定持仓期间何时该预期失效。两者可以使用不同特征、阈值、确认窗口及条件组合，允许宽进严出和严进宽出。引擎按各自规则计算信号。
* 持仓期间用已完成的 Bar 检查结构破坏条件。确认后按下一根执行周期 Bar 的开盘报价平仓，退出记为 `structure_exit`。例如震荡策略预期价格在区间内来回运行，若出现符合该策略预设判据的单边行情，退出这笔交易。下一根开盘仍先检查 2% 强制平仓。
* 允许在跨周期规则中引用 `1h` 特征过滤 `5m` 入场，编译器必须强制做时间滞后偏移（只关联已收盘的上一根 `1h` bar）。
* **不做策略哈希与查重**：每次 `patch apply` 都按 `run_id` 独立回测并落盘，重复策略直接重跑（决定于 2026-11：保持简单）。

### 5.2 Bid/Ask 真实撮合矩阵
5 分钟和 1 小时按 UTC 自然时间对齐，使用实际存在的报价，周末和节假日的无报价区间保留为时间缺口。信号在 Bar 收盘时确认，**下一根有报价的 Bar 开盘成交**。每个标的在空仓时采用首个有效入场。空仓时同一根 Bar 的多空入场信号同时成立，则跳过该次信号。某根 Bar 内刚平仓的，该 Bar 收盘时已是空仓，其入场信号照常有效，下一根开盘成交。数据最后一根 Bar 上确认的入场没有下一根可成交，作废。持仓期间忽略重复入场，按时间顺序采用首个有效退出。数据窗口结束仍未平仓的交易直接丢弃。逐笔结果和全部指标仅使用已平仓交易，包括开仓次数和多空分布。

**首轮成本口径**适用于研究集和 2026 年留出验证。撮合使用 OANDA 历史 Bid/Ask 报价，收益以两侧报价计算所得的开平仓成交价为准，点差已经体现在成交价中。佣金、隔夜融资和额外滑点统一按零计算。必要 Bid/Ask 报价缺失时，按数据不足标记，不使用 Mid 或固定点差代替。候选进入模拟盘后再单独测量滑点。

| 交易动作 | 做多（Long）判定与成交价 | 做空（Short）判定与成交价 |
| :--- | :--- | :--- |
| **开盘入场** | 买入价 `ask_o` | 卖出价 `bid_o` |
| **开盘跳空止损 (`stop_gap`)** | `bid_o <= stop_price`（以 `bid_o` 平） | `ask_o >= stop_price`（以 `ask_o` 平） |
| **盘中硬止损 (`stop_loss`)** | `bid_l <= stop_price`（以 `stop_price` 平） | `ask_h >= stop_price`（以 `stop_price` 平） |
| **结构破坏 (`structure_exit`)** | 收盘确认，下一根以 `bid_o` 平仓 | 收盘确认，下一根以 `ask_o` 平仓 |

若确认结构破坏的同一根 Bar 内已触发盘中硬止损，按 `stop_loss` 成交并记录。若结构退出安排在下一根开盘且开盘报价已触及或越过硬止损价，优先按 `stop_gap` 成交并记录。

**单笔回撤**取相对实际开仓成交价的最大不利变动比例。多头看持仓期间的最低可平仓 Bid，空头看最高可平仓 Ask，计入开仓至平仓之间可确认的报价和退出成交价。开盘平仓后的整根 K 线极值、盘中硬止损后无法确认仍在持仓的极值均排除。

**回撤评估**：对整个评估窗口、全部标的，统计单笔回撤严格大于 `0.5%` 的已平仓交易数。每笔交易最多计一次，恰好 `0.5%` 计为未超过。风险比较先看硬止损总次数，次数相同时比较这项回撤计数。

### 5.3 研究集与 2026 年留出验证

* **研究集**为 2020 至 2025 年，六个自然年均按完整可评估处理。候选生成、回测、特征评估与教训更新都在研究集进行。符合策略和执行规范的候选均可回测，评分低或有未达目标项的候选也可继续派生。含 2026 年结果的旧版汇总不得作为 Vega 候选选拔依据。
* **研究评估目标**包括 21 个标的中至少 15 个盈利（正式 G1 门槛，用于研究达标与放行留出验证；前置 A2 探针“有信号”门禁 A 底线为 `≥ 11/21` 且全池几何平均净收益 `> 0`）。盈利标的按已平仓交易的几何平均净收益大于零计算。开仓统计取已平仓交易的实际开仓时间。每个标的在每个完整自然年至少开仓 24 笔。全池每个可评估的完整周至少开仓 5 笔。多空方向覆盖按整个研究窗口汇总，两边均有开仓即可。剔除最强标的后，其余标的的收益中位数和几何平均须为正。报告可用同一份成交结果展示每周 5、10、15 笔的覆盖。
* **收益汇总与排序**：单标的对每笔净收益率计算中位数和几何平均收益。几何平均收益取 `1 + 净收益率` 的几何平均再减 `1`。跨标的对单标的中位数再取中位数，对单标的几何平均收益按相同公式再汇总，各标的等权。最强标的按单标的几何平均收益最高取值，并列时取单标的中位数较高者，剔除后在同一批剩余标的上重算两项收益。全池候选排名先看完整标的池的几何平均收益，再看中位数，最后比较风险。
* **留出集**取 2026 年行情。首次打开前，根据数据覆盖锁定 UTC 起止时间、目标标的、数据快照与报告口径，并记录已知的旧版历史使用。它是 Vega 本轮留出集，旧版已经研究过的部分应在验证报告中标明。
* **2026 年复验资格**。候选达到全部已定研究评估目标后进入留出验证。先冻结候选清单、策略和特征版本、撮合成本及报告口径，再启动独立验证。
* **一次验证，永久锁定**。冻结批次的每个候选在该留出窗口验证一次。程序执行回测并生成封存报告，由人阅读和判断。留出验证结果仅供人工审阅，隔离于 AI 上下文、研发排行榜、教训和候选生成流程。所有已测候选永久退出迭代。后续新增候选使用新的留出窗口。

---

## 6. 核心闭环：策略主循环 + 按需特征支线

系统的主循环是提出策略、回测、读结果、修改后再回测。从一个方向和已有特征即可开始，遇到现有特征表达不了的交易想法再通过独立特征工作流补特征。当前路线图采用单 Track 顺序推进。

### 6.1 `lessons` 状态机与 YAML 导出协议
* **无 `.md` 中间文件**：`vega patch export` 直接输出紧凑的 **`export_<track>.yaml`**。
* **`lessons` 状态流转（`open` → `used`）**：
  * 每条教训记录包含 `id`、`status`（`open` / `used`）、`priority`、`source_run`（触发它的 `run_id`）、`observation`、`suggestion`、`used_by`。
  * **导出内容**：按 Track 隔离，只抽取优先级最高的未消化教训（`status: open`），**并将每条教训与其当时触发它的原策略 YAML + 核心指标成对打包**；同时附上本 Track Top 2~3 标杆策略与可用特征清单（R2 暂不做跨 Track `crossover`）。
  * **消化闭环**：AI 在产出的 `patch.yaml` 中声明 `addresses_lessons: [...]`，`patch apply` 完成验证后自动将这些教训翻转为 `used`，释放上下文窗口给新问题。

### 6.2 闭环流程（1 → 5）
1. **导出上下文（`vega patch export <direction> --track <t>`）**：用 `:memory:` DuckDB 扫描 `runs/` 与 `lessons/`，结合 `catalog.duckdb` 特征列表产出 `exports/<direction>_<track>.yaml`（无历史数据时自动生成冷启动模板）。
2. **AI 生成提案（Web AI 手动 / `vega loop` 单 Track 顺序执行）**：
   * AI 输出纯声明式 `patch.yaml`，包含 `addresses_lessons`、`new_lessons`（可选）与 `proposals[]`（策略规则）。**严禁在 `patch.yaml` 中嵌入任何 Python 代码**。
3. **按需特征独立工作流（R3）**：仅当现有特征不足以表达交易想法时，单独触发特征生成与准入工作流生成独立 `alpha/<name>.py` 与元数据，通过第 4.3 节三道门禁并写入 `VEGA_HOME/alpha/` 与 `VEGA_HOME/features/custom_<category>.yaml`、完成 `vega features build` 后，再在后续策略 YAML 中引用该特征。
4. **校验与研究集回测（`vega patch apply <patch.yaml> --track <t>`）**：剥离可能存在的 Markdown 围栏、归档原文并整包校验（无 `applying`/`partial` 中间态），通过后分配 `run_id`。以 `read_only=True` 打开研究用 `catalog.duckdb`，在研究数据上执行回测。
5. **评估、落盘与继续迭代**：将研究指标和各项目标的差距写入不可变 `runs/` 产物，将 `addresses_lessons` 标为 `used`，从成功与失败回测中提炼教训。表现差的候选可以作为下一轮的父策略或反例。进入下一轮时排除已冻结和已验证的候选。留出验证按第 5.3 节独立执行。

---

## 7. CLI 命令契约总览

| 命令 | 职责 | 核心输入 | 核心输出 |
| :--- | :--- | :--- | :--- |
| `vega init` / `doctor` | 初始化目录与依赖自检 | `config.yml` | 工作区目录树、环境检查报告 |
| `vega data pull` / `oanda` | OCI 下载或 OANDA 补数并清洗聚合 | `--instruments`, `--from/--to` | `1m/5m/1h` Parquet、`catalog.duckdb` 视图 |
| `vega features build` | 读取内置与自定义特征索引全量重建特征库 | 仓库与 `VEGA_HOME` 特征索引、`alpha/*.py` | `data/features/generations/<id>/`、`features_5m/1h` 视图 |
| `vega features add` / `disable` | 校验并注册新 `.py` 特征，或停用旧特征 | `feature.yaml` 或 `<name>` | `VEGA_HOME/alpha/<name>.py`、`VEGA_HOME/features/custom_*.yaml`、更新特征库 |
| `vega run <strategy.yaml>` | 研究集单策略调试回测与归因（始终跑完整研究窗口） | `<strategy.yaml>`, `--save <direction>/<track>`（可选） | 终端绩效表、可选保存 `runs/` 产物 |
| `vega patch export` | 导出未消化教训+原策略上下文 YAML | `<direction>`, `--track` | `exports/<direction>_<track>.yaml` |
| `vega patch apply` | 归档、整包校验、回测并更新教训 | `<patch.yaml>`, `--track` | `runs/` 产物、`lessons` 更新、终端摘要 |
| `vega loop` | 单 Track LLM API 顺序自循环（R4′） | `<direction>`, `--track`, `--iters`, `--max-cost` | 多轮自动迭代结果与只读排行榜 |

---

## 8. 验收标准与核心测试矩阵

在正式开始大规模跑策略前，代码库必须通过以下核心 `pytest` 单元测试与集成验证：

1. **Bid/Ask 撮合准确性测试**：构造包含开盘跳空、盘中极端上下影线与点差扩大的模拟 K 线，验证多空开仓、结构退出和 2% 强制平仓使用对应的 `ask` / `bid` 列与规定的撮合时点。验证收益以开平仓成交价计算，点差只通过报价计入。验证仅开仓条件转为假时维持持仓，独立的结构破坏条件成立时按下一根开盘退出，以及 2% 强制平仓先触发时记为硬止损。
2. **防未来函数门禁测试**：分别构造合法因果特征与隐含未来函数特征（如居中窗口、全局均值标准化、`np.roll(..., -1)`），验证截断测试能 100% 放行前者、拦截后者。
3. **跨周期时间对齐测试**：验证 `5m` 策略引用 `1h` 特征时，在任意整点后未满 1 小时内仅可见上一根已收盘的 `1h` bar。
4. **只读视图与冷启动测试**：验证空 `runs/` 目录下 `patch export` 正常生成冷启动 YAML；研究回测以 `read_only=True` 打开 `catalog.duckdb` 视图读取且 `TrackBusy` 锁隔离正常。
5. **端到端闭环冒烟测试**：用现有特征跑通 `export → apply → 回测 → 评估 → 下一轮提案`。首轮候选未达到研究目标时，下一轮仍可引用它的回测证据并提改进。按需新增特征另行验证。
6. **留出验证隔离测试**：研究集未达标的候选无法启动留出验证。达标候选冻结后可验证一次，报告中保留最终结果。重复验证请求、将已验证候选带回迭代的请求，以及自动循环读取留出数据和结果的请求都应被拦截。
7. **入场冲突、单笔回撤与窗口边界测试**：空仓时同根 Bar 多空信号同时成立，下一根开盘保持空仓。分别测试多头 Bid 和空头 Ask 的最大不利变动，确认退出成交计入，平仓后报价排除。验证回撤严格超过 `0.5%` 时，每笔已平仓交易只计一次。窗口结束仍未平仓的交易从逐笔结果和各项统计中排除。
