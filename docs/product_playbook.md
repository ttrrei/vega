# Vega 产品 / 研究侧手册

> **用途**：开始任何"做什么 / 怎样算好 / 给 AI 喂什么 / 先做哪块"的决定之前读这一份。它汇总 pm-skills-codex 中适用于 Vega 的方法。
>
> - 配套：工程执行侧 → [engineering_playbook.md](engineering_playbook.md)；规格 → [requirements.md](requirements.md)、[design_process.md](design_process.md)。
> - **〔src: x〕** = 出自哪个 skill（需要原文就按名字去找）。**【适配】** = 我针对 Vega 的建议，不是 skill 原文，**待你确认**。**【核对】** = 我读规格与设计稿时发现的问题，集中在 §8。
> - 本文件没有改动 `requirements.md` / `design_process.md`。
> - 取舍：95 个 skill 精读并合成了 16 个，其余按描述判断为无关或与已收录重叠（EOL、定价、竞品、SaaS 指标、高管转型、干系人等与"个人量化研究工具"无关），见 §9。

---

## 0. 速查

| 场景 | 去哪一节 | 一句话 |
| :--- | :--- | :--- |
| 怀疑问题本身没想对 | §1 | 先 Look Inward（我们自己的假设），再 Reframe |
| 动手前想知道"最可能错在哪" | §2 | 先测"重要性高且证据最弱"的那条假设 |
| 读回测结果、写教训 | §3 | 每个结论标 Fact / Inference / Assumption |
| 设计 `export` / `loop` 喂给 AI 的内容 | §4 | 按"本轮要做的决定"裁剪上下文 |
| 写一条候选策略 | §5 | 结构 → 入场 → 破坏条件 → 怎样算被证伪 |
| 写验收、判断算不算好 | §6 | 每条验收配一个有明确数值的例子 |
| 决定先做哪块、怎么拆 | §7 | 垂直切片 + 风险优先 + go/hold 标准先定 |

---

## 1. 问题框定

〔src: problem-framing-canvas〕

**方法**：三段。*Look Inward*（我们自己的假设和偏见是什么、为什么一直没解决）→ *Look Outward*（谁受影响、谁没被考虑、谁从现状受益）→ *Reframe*（一句话问题 + "How might we…as we aim to…"）。
**常见失误**：直接跳到方案；问题陈述空泛；HMW 过窄（把方案写进问题里）；一个人闷头填（容易没有对照）。

**【适配】Vega 的问题陈述（由 `design_process.md` 整理，供你改）**

- **谁**：业余时间、小 AI 预算的个人研究者（你）；次要使用者是每轮读证据、写提案的 AI。
- **问题**：要在固定评估口径下提出、比较、复验候选策略，并能如实报告"本轮没找到达标策略"。换模型时，交易规则、数据权限、验收结果仍由同一套程序判定；候选质量可以因模型而异。
- **为什么痛**：缺乏可核对的单笔成交证据时，研究者很难判断收益差异来自候选、行情或执行口径。
- **HMW**：如何在 Bid/Ask 撮合与研究集/留出集隔离下，让每一轮 AI 只拿到当前决定所需的证据，同时让整套流程轻到能长期用。

---

## 2. 假设与最小证伪

〔src: assumption-mapping, pol-probe, derisk-measurement-advisor, epic-hypothesis〕

### 2.1 方法

- **假设**＝计划成立所必须为真、但尚未验证的**可检验**陈述（不是担忧）。"价格结构在 21 个标的上都有可识别的区间"是假设；"效果可能不好"不是。
- **按"必须为真"走一遍故事**来生成：从数据→特征→信号→成交→评估→复验，每一步问"这里要什么为真"。**包括无聊的**（数据没有缺口、时间对齐没错），无聊的假设最常把项目拖垮。
- **重要性 × 证据**：重要性高 + 证据弱 = **先测**；其余要么已知、要么暂时不重要。证据排序：实际发生的行为/成交 > 声明的意图 > 专家意见 > 自己的信念。
- 每个入选假设写 **kill condition**（什么结果会让你改方向或停下）。没有它，测试只会让人安心。
- 一般 5–8 条够用；三十条已经是噪声。

### 2.2 【适配】Vega 的假设图（待你改）

| # | 假设 | 重要性 | 现有证据 | 建议的 kill condition（阈值你定） |
| :-: | :--- | :-: | :--- | :--- |
| A1 | 前瞻 / 撮合 / 时间对齐错误不会污染结论 | 极高 | 待以端到端逐笔对拍验证 | P1 probe 任一笔成交与手算不一致且不能归因于规格歧义 → 停，先修引擎 |
| A2 | 5m 为主、1h 为辅的结构特征，在扣除 Bid/Ask 点差后有可复现的正期望 | 极高 | 待在 Vega 的统一报价口径下验证 | 门禁 A（A2 探针基线摸底诊断，**不阻塞进入 R2**）：观察是否有候选满足“≥11/21 标的盈利且全池几何平均净收益 > 0”；未达标则记录诊断原因作为 R2 初始教训（正式研究 G1 达标门槛为 `≥15/21`） |
| A3 | LLM 能在每轮证据下提出**有信息量**（非重复、非过拟合）的新假设 | 高 | 无（设计稿只说"质量可因模型而异"） | P2 probe：带教训上下文的臂不优于不带的臂 → 先不做自动 `loop`（R4′） |
| A4 | "年≥24 笔/标的、周≥5 笔/全池"的活跃度目标，与"提高净收益"不冲突 | 中高 | 待用同一批研究候选的毛净差与交易频率对照验证 | R1 报告里"频率 vs 毛/净收益"曲线显示越高频越亏 → 重新讨论活跃度下限 |
| A5 | 2026 年对本轮仍是"新鲜"的留出集 | 极高 | 2026 年截至 10 月 23 日的部分行情曾被用于研究 | 冻结前核对旧版使用范围；已使用部分在验证报告中标明 |
| A6 | 结构退出（`structure_exit`）既可计算，又不是事后拟合出来的 | 高 | 无 | 诊断：同一批入场上，对比结构退出与简单基线退出（仅作诊断，不作为策略出场）；无优势则回头改"结构"定义 |
| A7 | 48GB / 12 线程能支撑全池研究读取与全量特征重建 | 中 | 无；资源上限按单 Track 顺序策略基线验证（历史并发讨论见 §8 第 6b 条） | R1 实测内存/耗时；超限则分批或裁剪 |

### 2.3 PoL probe（一次性验证探针）

**五个特征**：轻（小时/天，不是周）、一次性（事先写好怎么删）、窄（只测一个假设）、诚实（要刺痛才算数）、小（侦察，不是 MVP）。黄金规则：*用最便宜、最能说出狠话的原型。如果它不刺痛，多半只是演示。*

```markdown
# PoL Probe: <名字>
假设：<一句话，可被证伪>
要消除的风险：<对应 §2.2 的哪条>
类型：Feasibility check | Synthetic data simulation | …
通过 / 失败 / 学到：<写出阈值；失败长什么样要事先写>
工具与时间：<小时数>
处置：<跑完删什么、留什么>
```

**【适配】建议两个 probe**（阈值请你定）

- **P1 引擎可信度**（对应 A1，Feasibility check）：1 个标的 × 1 个月真实 Bid/Ask，3 条手写策略；每笔成交（入场价、出场价、原因）与**手算**或独立参考实现逐笔对拍，并跑前缀不变性。手算 fixture 留作 golden test，其余脚本删除。
- **P2 循环价值**（对应 A3，Synthetic simulation）：冷启动、同一模型、同预算，两条臂——A 带 `lessons` 上下文，B 只有规则 + 特征清单；比较 Top-k 候选的目标缺口、重复率、无效提案率。这正是 `design_process.md` 说的"自动循环是否带来可测收益"。**在 R2（单 Track 闭环）之后、R4′（单 Track 自动 `loop`）之前做。**

### 2.4 【适配】Act / Watch 分诊

每条风险只分两类：**Act now**（现在就要测/改）、**Start tracking**（设触发阈值，定期看）。全标"Act"等于没排序，大致 40/60。

- **Act**：A1、A2、A5。
- **Watch**：OCI PAR 90 天过期、OANDA 数据可得性与周末/节假日缺口、换模型后的成本与提案质量、本地资源上限（A7）。

---

## 3. 证据纪律

〔src: autonomous-investigation, usage-data-investigation〕

### 3.1 规则

1. **三级标签，每个关键结论带且只带一个**：**Fact**（可追溯到数据，并写明口径）、**Inference**（基于证据的解读，证据要引用，跳跃由读者判断）、**Assumption**（为继续推进而做的工作性猜测，列出待验证）。*找不到的东西不是第四种标签，放进"缺口"清单。* 大多数坏结论是把 Inference 当 Fact 写。
2. **先有决定，再做研究**：没有决定依赖的研究是爱好。动笔前写出"这个结果会改变我哪一个决定"。
3. **数据先体检，再相信图表**：事件是否按你以为的触发？口径中途变过吗？谁缺失？样本够吗？
4. **相关不等于因果；数据说"发生了什么、在哪"，几乎不说"为什么"**。"为什么"一律是 Inference，并写出怎么检验。
5. **置信叠加**：一个信号只是线索；两个独立来源一致才是工作假设；三个以上一致才是可行动的结论；来源冲突是最有意思的情形，要深挖。**"宣布"只是意图，用钱/雇人/合同才算承诺**。
6. **禁止编造清单**：每个领域写明 AI 容易编什么。无来源、无日期的"事实"是披着标签的意见。
7. **够用就好**：默认只给最强发现，短条目；详尽模式按需。
8. **稳定输出 schema**：章节与字段顺序不漂移，使第 N 轮与第 N+1 轮可 diff；人读的是差异，不是报告。
9. **有预算的澄清**：无人在场时，用标注的假设继续，而不是卡住。

### 3.2 【适配】落到 Vega

| 通用规则 | Vega 里怎么用 |
| :--- | :--- |
| 数据体检 | `vega doctor` / 数据入库后出一份体检：`is_complete`、`ask>=bid`、去重数、各标的起止日期、周末与节假日缺口、点差异常日。**体检未过不得开跑**（Data Gate，§7.4） |
| 置信叠加 | "独立来源"＝**独立切片**：标的组 / 年份 / 行情状态。同一现象在 1 个切片＝线索；2 个＝工作假设；≥3 个＝才写成教训里的"事实"；切片间冲突＝先查原因再下结论 |
| 禁止编造 | AI 不得自造：指标数值、标的统计、特征名、`runs/` 路径、`run_id`。凡不在 `runs/` 与特征清单里的，一律不能标 Fact；`export` 与 `apply` 对此做**程序校验** |
| "宣布≠承诺" | AI 声明 `addresses_lessons` 只是"已尝试"，不是"已解决"；教训效果以后续回测数字为准，不以 AI 的自述为准 |
| 稳定 schema | `export_<track>.yaml`、`metrics.json`、评估报告：字段顺序固定、不"顺手改进" |
| 毛/净 | 报告里加一列 **mid 口径毛收益**（仅作诊断，不参与排名与准入），才能判断"没赚钱"是成本问题还是信号问题 |
| 有预算的澄清 | `vega loop`：每个 Track 每轮的重试次数设上限；超限后带标注的假设继续或停，不无限重试 |

### 3.3 `lessons` 条目（已决：先只用 `open → used`，从简单开始）

```yaml
- id: L-0042
  status: open            # open | used
  priority: 1
  source_run: r0017       # 触发它的 run_id
  observation: "…"        # 只引用 runs/ 里的数字，并带路径（Fact）
  suggestion: "…"         # 这是 Inference 或 Assumption，写明
```

> 以后若发现"同一个坑反复出现"，再考虑加 verdict（支持/推翻/证据不足）与取回条件；现在不加。

---

## 4. 给 AI 的上下文设计

〔src: context-engineering-advisor, agent-orchestration-advisor〕

### 4.1 核心

- **上下文堆砌 vs 上下文工程**：堆砌＝"多就是好""以防万一都带上""失败就重试"；工程＝**按"这一轮要做什么决定"取最少、最密的信息**，把注意力当稀缺资源。
- **五问（对 `export` 里的每一块都问）**：它支撑哪个具体决定？能按需取回而不是常驻吗？谁拥有这条边界？去掉它会具体坏什么？我是在修结构，还是在回避结构？—— *去掉后说不出会坏什么，就删掉。*
- **常驻 vs 按需**：几乎每轮都要的（>80%）常驻；很少要的（<20%）按需取；中间看取回成本。
- **Research → Plan → Reset → Implement**：调研阶段上下文允许乱；产出高密度 `SPEC/PLAN` 后**清空**；用只含计划的新会话执行。
- 反模式：用"更大的窗口"掩盖结构问题；"跑三次就好了"被常态化；Agent 之间互传全部上下文。

### 4.2 【适配】Vega 的 Context Manifest（`export_<track>.yaml`）

| 类别 | 内容 |
| :--- | :--- |
| **常驻（≤1 页）** | 撮合与成本规则、2% 硬止损、结构退出规则、研究评估目标与**当前差距**、词汇表、可用特征清单（名称 + 一行描述 + 是否新增） |
| **按需（每轮重取）** | 本 Track 优先级最高的 `open` 教训，**每条与其触发策略 YAML + 核心指标成对**；本 Track Top 2–3 标杆（R2 不做跨 Track `crossover`） |
| **排除** | **2026 留出集的任何结果**；其他 Track 的完整 `runs/`；已 `used` 的教训（除非 `reopen_if` 触发）；原始逐笔交易（只给汇总，除非正在诊断某一笔）；未经 Vega 研究口径验证的外部结果；对话历史 |
| **边界所有者** | 你；每 N 轮审一次 |
| **体积上限** | 【适配】给 `export` 设硬上限（先定一个 token 数），超限时**截掉低优先级项**，而不是扩大窗口 |

### 4.3 【适配】编排：单 Track 顺序 `loop`（R4′ 裁剪）

- **先把手动单 Track 闭环跑通并量出 P2 探针价值，再开自动 `loop`**；当前路线图（R4′）**去掉多 Track 并发、全局屏障与成本预扣锁**，`loop` 一次只顺序跑一个 Track。
- **边界**：只看当前 Track 的 `export`；只输出纯声明式 `patch.yaml`（严禁嵌 Python 代码）；交接走文件，不走对话。
- **人的检查点**：首次新增特征后；候选达标、准备冻结前；触发成本上限时。
- **监控**：只读排行榜（`rank_runs`）、累计成本、重复率、无效提案率。
- **用确定性检查替代信任**：AI 输出一律过程序校验（AST 扫描、前缀不变性、重复检测），不靠"再让模型审一遍"。

---

## 5. 候选策略写成可证伪的假设

〔src: epic-hypothesis〕

**方法**：`If we <做法> for <对象>, then <可测结果>`；配**便宜、快、能证明你错**的实验；写明"在多久内观察到什么，我们才认为假设成立"。不是功能规格，不保证一定上线。

**【适配】Vega 每条候选的结构说明**（对应 `requirements.md` §5.1 "每个开仓方向必须声明所依赖的市场结构"）

```yaml
hypothesis:
  structure: "价格在近 N 根形成的区间内来回"        # 本笔交易依赖的市场结构
  entry_expectation: "触及区间下沿且 <条件> 时，预期回到中部"
  break_condition: "收盘突破区间并 <确认窗口>，则结构失效 → 下一根开盘平仓"  # → exit.*
  expected_failure_regime: "单边趋势行情中会连续止损"
  falsified_if: "≥3 个独立切片中，入场后 structure_exit 占比 >X 且净收益 <0"
```

- 这段说明写进 `strategy.yaml`，让教训能引用它。
- 入场与出场**独立定义**（宽进严出、严进宽出都允许）；`structure_exit` 与 2% 硬止损分别统计（设计稿既有）。

---

## 6. 验收

〔src: prd-development, user-story（Gherkin）, backlog-refinement-advisor〕

### 6.1 方法

- **PRD 的骨架**：问题 → 用户 → 方案 → **成功指标（primary / secondary / guardrail）** → 需求与验收 → **Out of scope** → 依赖与风险 → **Open questions**。每个缺口就地标 **Assumption**（合理但未验证）或 **Open question**（未知，需要探索）。
- **验收用"几乎能直接当测试"的写法**：`Given <前提> / When <事件> / Then <可观察结果>`；一个场景里有多个 When/Then 就拆。
- **别过度规定**：规格说明"必须成立什么"，不规定实现；一个小改动一行验收就够，高风险的要对话 + 拆分 + 必要时 spike。
- **反模式**：PRD 一个人闷头写；问题陈述没证据；方案过于具体；没有成功指标；没有 Out of scope。

### 6.2 【适配】把设计稿的验收目标放进 primary / secondary / guardrail

| 层 | 内容 | 来源 |
| :--- | :--- | :--- |
| **Primary（排名第一）** | 全池**几何平均净收益**；平手看中位数，再看风险 | `requirements.md` §5.3 |
| **Secondary** | 21 个标的中盈利 ≥15（正式 G1；门禁 A 探针底线另为 ≥11）；每标的每个完整自然年开仓 ≥24；全池每个可评估完整周开仓 ≥5（并报告 10、15 两档）；多空两个方向都有开仓 | 同上 |
| **Guardrail（不许变坏）** | 硬止损总次数（`stop_loss` + `stop_gap`），次数相同看"单笔回撤 >0.5%"的笔数；剔除最强标的后中位数与几何平均仍为正 | 同上；`design_process.md` |

> **两类验收分开写**（设计稿原则 3）：**策略验收**＝候选凭什么入围、怎样排名；**工具验收**＝相同输入能否得到可复现的判定、自动循环是否带来可测收益。

### 6.3 【适配】每条验收配一个有数值的例子（取自设计稿，可直接变成 golden test）

| 验收点 | Given / When / Then |
| :--- | :--- |
| 跳空止损 | **Given** 多单以 `ask_o=100` 开仓，硬止损价 98；**When** 下一根 `bid_o=97.5`；**Then** 以 97.5 平仓，原因 `stop_gap`，单笔净收益 −2.5% |
| 结构退出被跳空覆盖 | **Given** 多单 100 开仓，收盘确认结构破坏并排队退出；**When** 下一根 `bid_o` 跳空到 97.5；**Then** 优先按硬止损处理（`stop_gap`），不记 `structure_exit` |
| 每周活跃度 | **Given** 连续三个可评估完整周全池开仓 7、2、9 笔；**When** 评估周度下限 5；**Then** 第二周缺口 3 笔，报告为未达标周 |
| 剔除最强标的 | **Given** 原 21 个标的中盈利 15 个、剔除最强后 20 个中盈利 14 个；**When** 评估；**Then** 原始 21 上盈利标的数（≥15）先判定，再看剔除后中位数与几何平均是否 >0 |

---

## 7. 切片、优先级与关口

〔src: user-story-mapping, user-story-splitting, backlog-refinement-advisor, prioritization-advisor, release-readiness〕

### 7.1 方法

- **Story map**：横轴是旅程（骨架 → 步骤 → 任务），纵轴是优先级；画横线就是发布切片。它**不是甘特图，也不是功能清单**。
- **垂直切片**：每片切一条窄而**完整**的路径（所有层），做完可演示/可验证。反模式：按层切（"先做数据层再做引擎层"）、切成任务、无意义地切碎。
- **8 种拆法（找到一个就停）**：工作流步骤 / 业务规则变体 / 数据变体 / 验收复杂度（多个 When/Then）/ 主要工作量 / 外部依赖 / DevOps 步骤 / **TAD（小实验，当前面都不适用且有未知时）**。
- **Ready 的五问**：Understood（为什么、为谁）、Small（一次能做完）、Testable（"完成"长什么样可检查）、Unblocked、Sized。**不过关的，对应动作是 Clarify / Split / Spike / Park**。Park 是合法答案。细节与风险和距离匹配，别过度规定小事。
- **优先级**：没有万能框架。个人项目别上 RICE；用**风险优先**（先测 §2.2 里重要性高 + 证据弱的）+ 必要时 cost of delay。

### 7.2 【适配】Vega 的 story map 与发布切片

**骨架**：数据 → 特征 → 策略编译 → 回测撮合 → 评估报告 → 教训与 `export` → `patch apply` → `loop` → 留出验证

| 切片 | 内容 | 可验证的"完成" |
| :--- | :--- | :--- |
| **R0 走通骨架** | 1 标的 × 1 个月 × 5m × 1 条手写策略；端到端产出 `trades.parquet` + 一行指标。**同时完成 P1 probe** | 成交与手算逐笔一致；前缀不变性通过 |
| **R1 全量与评估** | 21 标的 × 2020–2025；5m + 1h 对齐；25 列内置指标库与列投影；最小 CLI；真实 Bid/Ask 1 品种×1 月×3 策略逐笔对拍；评估目标报告（G1=15） | 报告可复现；`requirements.md` §8 第 1、3、7 项通过；完成**门禁 A 基线摸底（≥11/21 参考，不阻塞进 R2）** |
| **R2 单 Track 闭环** | 冷启动 `export`（无 `crossover`）→ Web AI → 简化 `patch apply` → `lessons`（`open → used`）；仅用现有特征。**完成后过门禁 B** | §8 的第 4 项（冷启动部分）、第 5 项通过；`patch_instructions.md` 定稿 |
| **R3 按需特征** | **前置门禁 C（OCI 备份/恢复）**；独立 AI 工作流生成 `.py` + `features.admit` 沙箱与 AST + `build_all`（`keep_generations=2`） | 备份恢复演练一致；§8 的第 2 项通过 |
| **R4′ 单 Track 自动 `loop`** | **前置 P2 probe**；单 Track 顺序 `loop`（先接 Gemini）、成本上限、只读排行榜 | 成本可控；重复率可见 |
| **R5 留出验证（推迟）** | 暂缓，另行安排；现保留研究读取永远看不到 2026 | §8 的第 6 项（研究/留出隔离部分）保持通过 |

> 以上是本机开发的切片建议，从一条可验证的 R0 路径开始。

### 7.3 【适配】Vega 的拆分例子

| 拆法 | 例子 |
| :--- | :--- |
| 工作流步骤 | 先做多头开仓 → 结构退出 → 硬止损 → 再做空头 |
| 业务规则变体 | `stop_gap` / `stop_loss` / `structure_exit` 各一片；5m / 1h 对齐各一片 |
| 数据变体 | 1 标的 → 3 标的 → 21 标的；1 个月 → 1 年 → 6 年 |
| 验收复杂度 | 先"正常路径"，再"开盘跳空""周末缺口""同根多空冲突""零成交周" |
| 主要工作量 | 特征准入三道门禁，一门一片：AST 扫描 → 前缀不变性 → 有效性与性能 |
| 外部依赖 | OCI / OANDA 先用本地 fixture CSV，真实对接放后面 |
| TAD | 不确定能否表达某类结构时，先写一次性脚本看能否算出来，再决定要不要建特征 |

**一个任务够"就绪"，当**：有带数值的例子；能在单个上下文窗口内做完；知道用哪条命令验证结果。

### 7.4 关口（release-readiness 的思路）

- **标准先于结果**：go / hold 的判据在看状态**之前**写好；看完混合画面再定"go"，几乎总会被说服。**Hold 是合法且便宜的结果。**
- **等级拨盘**：Light / Standard / Heavy。**默认 Standard，从不默认 Heavy**（流程重得和风险不匹配，会教会自己跳过流程）。
- **Data Gate：开始大规模跑策略。** 必须过：`requirements.md` §8 七项测试全绿 + P1 probe 通过 + 全量数据体检通过；仅观察：耗时。
- **Gate B：打开 2026 留出集。** 必须过：研究目标全部达到；候选清单、规则、成本、UTC 起止、目标标的、数据快照、报告口径**已冻结**；旧版使用记录已写入；留出隔离测试通过。

---

## 8. 对规格与设计稿的核对

> 第一轮核对发现的问题及你的裁决。**已按下表直接修改了 `requirements.md` 与 `design_process.md`。**

| # | 问题 | 裁决与处理 |
| :-: | :--- | :--- |
| 1 | 寻优期"只读零锁冲突" vs 新增特征要全量重建 | **已决**：新增特征时暂停所有 Track 的 AI 迭代，构建完再恢复。已写入 requirements §2、§6.2 步骤 3 |
| 2 | 设计稿要区分已尝试/支持/推翻/证据不足，规格只有 `open → used` | **已决**：先只用 `open → used`。已改 design_process 原则 2；§3.3 同步简化 |
| 3 | `ast_hash` 缺引擎/数据/成本/特征版本，命中会误复用 | **已决**：整个去掉 `ast_hash` 与查重，`runs/` 改用 Track 内递增 `run_id`，重复策略直接重跑。已改 requirements §2、§5.1、§6 |
| 4 | `RankIC` 无定义 | **已决**：删除（两处）。以后真要用再定义 |
| 5 | "21 个标的"无清单 | **已决**：以数据里自带的为准；冻结留出集时按数据覆盖锁定目标标的（requirements §5.3 已有此要求） |
| 6a | `stop_loss_pct` 是 YAML 字段还是引擎常量 | **已决（2026-11-30）**：引擎常量，不在策略 YAML 里；规格 §5.1 已删 `execution` 块，出现止损或成本字段即拒收 |
| 6b | `threads`/`memory_limit` 是单进程上限，多 Track 会超 | **已决**：先不处理，两个进程并发出问题时再说（Watch 项） |
| 7 | 研究集上由 AI 循环反复筛选大量候选，会产生多重检验偏差；留出集只能用一次 | **已决（2026-11-30）**：记录累计试验数 `trials`（每 Track 与每方向），写入 `export` 与留出冻结清单；只展示，不做统计修正。见 `interfaces.md` §2.11、§4.14 |

> 副作用：`ast_hash` 去掉后，本手册里"去重""`meta.json` 版本复用"的建议随之作废（已同步清理）。如果日后发现引擎修 bug 后需要区分新旧结果，再按 run 记 `engine_version` 即可，不必恢复哈希（接口里的 `RunMeta` 已记录，只记录不比对）。

---

## 9. 没有收录的 skill 与原因

**精读并合成**（16 个）：problem-framing-canvas、assumption-mapping、pol-probe、derisk-measurement-advisor、epic-hypothesis、autonomous-investigation、usage-data-investigation、context-engineering-advisor、agent-orchestration-advisor、prd-development、user-story、user-story-splitting、user-story-mapping、backlog-refinement-advisor、prioritization-advisor、release-readiness。

**只看了描述，判断为与已收录重叠、未逐行精读**：problem-statement（并入 §1 的问题陈述）、epic-breakdown-advisor（并入 user-story-splitting 的拆法）、lean-ux-canvas、opportunity-solution-tree、recommendation-canvas、roadmap-planning、pol-probe-advisor。若你之后觉得 §2/§5/§7 不够用，先回这几个。

**未收录，原因是与"个人量化研究工具"无关**：

- **市场/竞品/情报**：company-intel、company-research、competitive-*、intel-*、intelligence-collection-disciplines、market-landscape-scan、battle-card-builder、swot、porters-five-forces、pestel*、ansoff、tam-sam-som-calculator
- **EOL / 发布 / 市场化**：eol-*（7 个）、launch-plan、launch-metrics、press-release、message-house、positioning-*、sales-value-narrative、buying-journey-enablement
- **SaaS 经济 / 增长 / 定价**：saas-*、finance-*、pricing-*、acquisition-channel-advisor、organic-growth-advisor、retention-diagnostic-advisor、business-health-diagnostic、feature-investment-advisor、activation-design、lifecycle/product-lifecycle-plays
- **组织 / 角色 / 干系人**：stakeholder-*、decision-rights-matrix、pm-role-charter、director/vp-cpo/executive-* 系列、altitude-horizon-framework、incoming-request-advisor、workshop-facilitation（交互式 skill 的多人对话协议）
- **用户研究（Vega 没有外部用户）**：discovery-*、customer-journey-*、jobs-to-be-done、proto-persona、voice-of-customer-miner、survey-design-advisor、research-synthesis、storyboard
- **其他**：product-sense-interview-answer、pm-skill-creator、skill-authoring-workflow、pm-skills-navigator、sprint-planning（Vega 没有团队冲刺）、ai-shaped-readiness-advisor

> 只有两种情形值得回原文：①要一份可填的**模板**（多数 skill 目录下有 `template.md`）；②要看**带推理过程的例子**（`examples/`）。其余内容这份手册已覆盖。
