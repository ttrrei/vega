# Vega 接口定义（v0.2.30）

> 本文件是**各步骤、各接口、各功能的唯一定义**。规格（做什么）见 `requirements.md`；这里定"怎么接"。
> 标记：**【定】**＝规格或你已决定；**【建议】**＝我的提议；**【待定】**＝需要你拍板，集中在 §9，每条都带默认建议，回复"按建议"即可。
> 状态：✅＝当前仓库已实现且有测试；⬜＝尚未实现（原工作区的 ✅ 已归零，见 §0.1）。
> 变更接口时先更新本文件，再修改代码和测试。

---

## 0. 真实数据与实测事实（EUR_USD，2026-11-30）

| 项 | 事实 | 对接口的影响 |
| :--- | :--- | :--- |
| 来源 | 一个 `moneta_prices_m1.zip`（1.28GB，解压 10.57GB），内含 **21 个 `<INST>.csv`** | `data.ingest` 按文件拆分；标的清单＝文件名 |
| 列 | `instrument,is_complete,time,volume,mid_o/h/l/c,bid_o/h/l/c,ask_o/h/l/c` | 规格要求的列全有 |
| 时间 | `2020-01-01T22:00Z` 起，到 `2026-10-23T20:59Z` 止；UTC | 留出集只有 1/1–10/23（D5）|
| 质量 | `is_complete=False` 0 行；`ask<bid` 0 行；重复时间 0 行；周末缺口 360 个，最长 72h | 清洗规则保留，但这份数据里都不触发；仍要有测试 |
| `mid` | **不是** `(bid+ask)/2`；`mid_h` 与 bid/ask 高点中点最大差 2.45e-4 | 特征只读给定的 `mid_*`，**不重算** |
| 点差 | EUR_USD `ask_c-bid_c` 中位 1.5 pip，最大 10 pip | 成本已在成交价里 |
| **时区陷阱** | DuckDB 默认用本机时区（Australia/Sydney）| `open_catalog` **必须** `SET TimeZone='UTC'`【定，⬜】|
| 撮合循环耗时 | 逐 bar 状态机 508,298 根：行字典 0.06s，数组 0.05s | **v0.2.29 实测**：`engine.simulate` 525k 根 0.80s（改前 4.52s，逐 bar 装箱 `pd.Timestamp` 是主要开销），全 5m 池外推约 8–10s；**不是瓶颈**，接口不为性能迁就 |
| 标的构成（zip 文件名）| 21 个：外汇 7（AUD_USD EUR_USD GBP_USD NZD_USD USD_CAD USD_CHF USD_JPY）、加密 2（BTC_USD ETH_USD）、股指 8（CN50_USD DE30_EUR HK33_HKD JP225_USD NAS100_USD SPX500_USD UK100_GBP US30_USD）、原油 2（BCO_USD WTICO_USD）、贵金属 2（XAG_USD XAU_USD）| 价格量纲相差数万倍（BTC 数万，EUR_USD 约 1）。**同一条策略的阈值要对全部标的通用，所以 `price` 单位的特征不得与常量比较**（§2.3）。**所有标的都有周末缺口**（实测 BTC_USD：周六没有任何 bar，周日只有晚间时段，最长缺口 4 天 22 小时，并非 24/7）；股指有交易时段（SPX500_USD 各 UTC 小时的 bar 数相差 3 倍以上）。§0 其余行的实测只针对 EUR_USD |

### 0.1 当前开发环境与交接裁决（2026-12-04）【定】

- **环境与起点**：在当前 Linux（`x86_64`，Python 3.12）机器上的空仓库 `vega/` 从零实现；原交接文档提到的 `本机起步与验收.md`、`scratch/ref/`、`docs/vectors/`、原 Windows `.venv` 及先前的参考代码不随本环境提供，因此各模块状态从 `⬜` 起步，R0 测试夹具与预期结果直接依据本文件与 `requirements.md` 手算构造。
- **数据获取**：真实 M1 行情可按需随时下载接入；接口整理与 R0 阶段先使用自行构造的合成数据验证，真实验收待接入真实数据后补跑。
- **GitHub 与 OCI 存储边界**：
  - GitHub `vega` 仓库**只放代码**（含内置 / TA-Lib 特征的定义与计算代码、测试、示例配置）；
  - **OCI（通过 OCI PAR URL 备份）**存放：原始行情数据、**自定义特征代码**（`alpha/*.py`、`features/custom_*.yaml`）、以及策略与研究产出（`runs/`、`lessons/` 等）；
  - **可本地重复复现的数据**（如 `features.build_all` 生成的 `data/features/{5m,1h}/*.parquet` 宽表缓存）既不上 GitHub 也不上 OCI；
  - OCI 备份方案已按 **D17（§9）** 定案：R3 前置门禁 C 落地（只增不覆盖 + 时间戳 + `sha256` 清单，2040 年过期可写 PAR），不阻塞 R0–R2。
- **首轮研究方向**：后续支持多方向推进，首轮真实研究优先从**趋势突破**（如 `trend_breakout`）方向起步；R0 仍先用合成夹具走通机制。

---

## 1. 总览：步骤与数据流

```
 OCI PAR ─pull→ raw/*.zip ─ingest→ data/1m ─aggregate→ data/{5m,1h}/<inst>.parquet ──┐
                                                                                       │ features.build_all（原子发布）
                                                                                       ▼
                                          data/features/{5m,1h}/<inst>.parquet + _manifest.json
                                                                                       │
                                  ┌─────────── store.read_features(inst, tf, split) ◄──┘   ← 数据唯一读口
                                  ▼
 strategy.yaml ─parse→ Strategy ─compile(feats_main, feats_1h)→ Signals ─▶ engine.simulate ─▶ Trades
                                                                                       │ 每标的一次，失败隔离
                                              runner.run：21 × InstrumentResult ─▶ evaluate ─▶ Report
                                                                                       │
                                               runs.write_run ─▶ runs/<dir>/<track>/<run_id>/
                                                                                       │
   lessons ◀─ patch.apply ◀─ patch.yaml ◀─ AI(LLMClient) ◀─ patch.export ─▶ export.yaml ◀┘

   holdout.freeze ─▶ holdout.verify(一次) ─▶ holdout/sealed_<id>.json        ← loop/patch/runner 不可达
```

**三条纪律**
1. **纯函数核心**：`parse`、`compile`、`simulate`、`evaluate` 无 I/O、确定性（同输入同输出）。
2. **组件之间只传契约对象**（§2），不传路径或 DuckDB 连接。
3. **数据只经 `store` 读**；研究数据与留出数据在 `store` 这一处隔开（§4.4）。

---

## 2. 数据契约

### 2.0 术语

| 术语 | 含义 |
| :--- | :--- |
| `direction` | 研究方向，目录名（如 `range_fade`）。**与多空无关** |
| `side` | 多空：`long` / `short` |
| Track | 某个 `direction` 下相互隔离的一条迭代线（`t1`…）|
| run、`RunRef` | 一次回测的产物；`RunRef = (direction, track, run_id)`，`run_id` 只在 Track 内唯一 |
| proposal | `patch.yaml` 里的一条策略提案，回测后产生一个 run |
| candidate | 已有完整研究窗口的达标 run，被冻结用于留出验证的对象 |
| bar 标签 | `time` 列：bucket 起点（UTC 对齐），**不是**首条报价的时刻（§2.1）|
| `Split` | 数据权限分区：`RESEARCH` / `HOLDOUT` / `PREP`（§4.4）|
| `Window` | 评估区间，半开 `[start, end)`；读入区间另有左侧余量（§4.4）|
| `trials` | 已完成的研究 run 数（§2.11），不是"独立试验数" |

### 2.1 `Bars`（单标的 DataFrame，`time` 升序唯一；标的名由调用方传入，不是列）

| 列 | 类型 | 含义 |
| :--- | :--- | :--- |
| `time` | `datetime64[us, UTC]` | **bar 开盘时刻**。5m/1h 为 UTC 自然时间整点对齐 |
| `volume` | int64 | 1m 求和（实为报价更新次数，D6）|
| `n_bars` | int16 | 含多少根 1m；5m 满 5，1h 满 60 |
| `mid_*` `bid_*` `ask_*` ×(o,h,l,c) | float64 | open=首根的 open，high=max，low=min，close=末根的 close，**三套各自聚合** |

- 无报价时段**不补行**，保留为时间缺口【定】。`is_complete=False` 的 1m 行在 ingest 丢弃【定】。
- **`time` 是 bucket 标签；`open` 是该 bucket 内第一条报价的 open，可能晚于标签**（EUR_USD 实测：6,495 / 508,298＝1.3% 的 5m bucket 如此）。`entry_time`、`exit_time` 是 bar 标签，不是实际报价时刻；**`signal_time` 不是标签，是信号 bar 的收盘时刻（该 bar 标签 + `tf`）**。成交价是该 bar 的 `open`（或止损价）。这不引入未来函数：成交 bar 的标签 ≥ 信号 bar 的收盘时刻（`time + tf`），`open` 只会更晚。
- **信号确认时刻＝`time + tf`**；成交在**下一根有报价的 bar 的开盘**【定】。

### 2.2 `Features`
`Bars` 的全部列（透传）＋特征列（float64，预热期 `NaN`）。`kind=bool` 的特征列同样是 float64，取值 `0.0`/`1.0`（预热与缺失为 `NaN`）。**行与 `Bars` 一一对应**。特征只用 `mid_*` 与 `volume` 计算【定】。5m 与 1h 是**两张独立的表**，周期对齐只发生在 `compile`。

### 2.3 `Strategy`（来自 YAML，已校验）

```yaml
name: range_fade_01               # ^[a-z0-9][a-z0-9_]{0,47}$
timeframe_minutes: 5              # 5 | 60
hypothesis:                       # 每个启用的方向各一条（规格 §5.1）；描述性，不参与回测
  long:  {structure: "价格在 24 根区间内回归", break_condition: "收盘跌破区间下沿视为结构破坏"}
  short: null
entry:
  long:  { all: [ {feature: rsi_12, op: lt, value: 30},
                  {feature: adx_24, tf: 60, op: lt, value: 25} ] }
  short: null                      # null＝不启用该方向
exit:                              # 每个启用的入场方向必须有同向 exit
  long:  { any: [ {feature: close, op: lt, ref: range_low_24} ] }
  short: null
```

**条件语法**【定，D1/D12；已同步到规格 §5.1】

```
cond := leaf | {all: [cond, ...]} | {any: [cond, ...]} | {not: cond}
leaf := {feature: NAME, op: OP, value: NUMBER|BOOL}      # 与常量比
      | {feature: NAME, op: OP, ref: NAME}               # 与另一列比，二者 unit 必须相同
      可选 tf: 60                                         # 仅 timeframe_minutes=5 的策略可用；默认＝策略自身周期
NAME := 已启用的注册特征 | open | high | low | close     # 后四个是 mid 价格序列。所有特征与条件都只基于 mid【定，D12】；bid/ask 只用于成交与止损（§4.7）
OP   := eq | ne | gt | gte | lt | lte                    # kind=bool 的特征只许 eq/ne
```
- **不含时间窗口算子**（`held_for`/`within`/`after_event`）【定，D1】：需要"连续 N 根""最近 N 根内出现过"这类逻辑时，在 R3 通过独立 AI 工作流生成 `alpha/<name>.py` 并经 `features.admit` 注册为特征（严禁在 YAML 中嵌代码）。这类键出现即 `UnknownKey`。
- **不含**止损、止盈、超时、`execution` 块、任何成本字段：出现即 `ForbiddenField`，消息写明原因（2% 止损是引擎常量，成本为零）【定，D10；规格 §5.1 已删 `execution`】。以后若测量滑点，作为全局配置统一应用于所有候选，不做成策略字段。
- 未列出的键 → `UnknownKey`。至少启用一个入场方向。
- **`unit=price`（价格水平，含 `open/high/low/close`、`ema_*`、`sma_*`）与 `unit=price_delta`（价格差幅，如 `atr_*`）等量纲相关特征只许用 `ref` 与同 unit 的列比较，不许与常量比较**，违反 → `UnitMismatch`。原因：21 个标的价格量纲相差数万倍（§0），`close > 1.1` 或 `atr_12 > 0.001` 对 BTC 毫无意义。需要常量阈值时，用无量纲的特征（如以 ATR 为单位的距离、0–100 的振荡指标 `osc100`、0–1 的比率）【建议，由标的构成核对得出】。内置特征完整 unit 集合为 `price`/`price_delta`/`osc100`/`osc100_neg`/`osc`/`pct`/`band_width`/`vol_ratio`/`ratio_pos`/`atr_dist`/`vol_regime`（另有保留的 `bool`）；其中只有 `price`/`price_delta` 是量纲相关的，其余可与常量比较，但 `ref` 两侧 unit 必须相同。**各 unit 的数值尺度**（同 unit 即可互相 `ref` 比较的前提，写阈值前先核对该尺度）：`osc100`=0–100（RSI/STOCH/DI/MFI）、`osc100_neg`=−100–0（WILLR，**超买线 −20、超卖线 −80**，勿把 −20 当超卖）、`osc`=CCI 无界（实测 ±1350）、`pct`=**百分点**（NATR/ROC 均为 ×100，值 1.0 表示 1%）、`ratio_pos`=区间位置比率（`bb_pctb_*` 可越界；`donchian_pos_*` 恒在 [0,1]）、`band_width`=0–0.05 的带宽比、`vol_ratio`=成交量比（**正常中性 1.0；退化（成交量均值 ≤0 或非有限）时为 `NaN`（未知）**，不用中性值伪装）、`vol_regime`=**ATR 短周期/长周期之比**（中性 1.0，>1 为波动率扩张；**不是成交量比**）、`atr_dist`=**以 ATR 为单位**的距离（1.0 表示 1 个 ATR，跨标的量纲可比）。
- **单位图例**（v0.2.29）：`price`＝价格水平（`close`/`ema_*`/`sma_*`）；`price_delta`＝价格差幅（`atr_*`/`macd_*`，量纲相关）；`osc100`＝[0, 100] 振荡（RSI/ADX/STOCH/DI/MFI）；`osc100_neg`＝[-100, 0] 振荡（WILLR，**超买 −20、超卖 −80**）；`osc`＝无界摆动（CCI）；`pct`＝百分点，值 `1.0` 表示 1%（NATR/ROC）；`band_width`＝布林带相对宽度 `(upper-lower)/mid`；`vol_ratio`＝量比 `volume/SMA(volume)`，**正常中性 `1.0`、退化时为 `NaN`（未知）**（别把中性值当成"没有相对活跃度"以外的信号）；`ratio_pos`＝通道/带内位置比率（`bb_pctb_*` 可越界，`donchian_pos_*` 恒在 [0,1]；**零分母时为 `NaN`（未知）**，不再是中性 `0.5`）；`vol_regime`＝**ATR 短/长比**（中性 `1.0`，>1 波动扩张，**非成交量比**）；`atr_dist`＝以 ATR 为单位（1.0 = 1 个 ATR）。`ref` 两侧必须同 unit，例如 `rsi_12`（`osc100`）与 `willr_12`（`osc100_neg`）、`bb_width_20`（`band_width`）与 `donchian_pos_48`（`ratio_pos`）的比较一律 `UnitMismatch`，避免量纲混用导致静默恒真/恒假。
- `hypothesis.<side>` 与 `entry.<side>` 同时启用或同时为 null，两个字段非空。**程序只验证非空与引用，验证不了声明是否真对应 `exit` 条件**（例如把 `close > 0` 写成 exit、再配一段结构说明，也能通过 schema）。这一点靠人在冻结前核对（§4.14 `confirmed_structure`），并靠 `risk.by_reason`（各退出原因的笔数、占比、`median_bars_held`）暴露：退出几乎都发生在第 1–2 根的策略值得怀疑【评审 F18】。
- **常量必须落在 unit 的值域内【v0.2.29】**：`osc100` ∈ [0,100]、`osc100_neg` ∈ [−100,0]、`vol_ratio`/`vol_regime`/`band_width` ≥ 0；越界即 `UnitMismatch`（路径指向 `value`）。因此 `willr_12 gt 80`、`rsi_12 gt 150`、`vol_ratio_12 lt -1` 一律被拒（前者超卖线是 −80）。**`price_delta` 例外**：价格**差幅**的自然零点是"无变化"，故允许与常量 `0` 比较（`macd_hist_12_26_9 gt 0` 合法）；`price`（价格水平）与 `price_delta` 的其他非零常量仍禁止（量纲随标的差数万倍）。
- **死叶可见化【v0.2.29，v0.2.30 聚合降噪】**：① `compiler.compile(..., diagnostics=[...])` 为每个叶子输出 `path/feature/op/ref/value/n_valid/n_true/trigger_rate`（只在评估窗口内统计），`runner` 汇总进 `meta.signal_diagnostics`（含 `never_fired` 与 `always_true` 列表），`vega run` 对 `never_fired` 的叶子打 `[WARN]`；② `compiler.scan_constant_features(registry, bars_sample)` 是纯函数，扫描"**`price` 单位特征** × 运算符 × 价格别名"中恒真/恒假的比较（如 `close gt donchian_high_48` 恒假；非 `price` 单位的特征与价格的比较本来就被 schema 拒绝，不在扫描范围）。样本按 `max_rows=20000` 抽样（跨步），所以结论是**样本内**的事实；`vega doctor` 以 `constant_leaves` 检查项报告（信息性，不判 FAIL；策略内的死叶以 ① 为准）。**v0.2.30 起结果按（特征族 × 算子 × 价格别名 × 操作数侧 × 真值）聚合**，不再逐 N 逐列平铺（600 根样本从 1248 条降为 256 组）；特征族＝名字末尾的所有 `_<数字>` 段去掉（`ema_24`/`ema_288` → `ema`；`donchian_high_prev_48` 仍是独立族），原始逐条比较保留在 `members` 里。**白名单** `CONSTANT_SCAN_WHITELIST` 的每条必须写明非空 `reason`，否则扫描直接报错（`validate_constant_scan_whitelist`）。**读不到的文件必须报出来**：`vega doctor` 的 `constant_leaves` 项写明「N file(s) could not be checked」并逐个打印 `[WARN]`，不得静默跳过。
- **严格加载**【建议，借自 Lyra】：拒绝重复键、YAML 锚点/别名、`NaN/Inf`、嵌套深度 >16、文件 >32KB；所有错误带 YAML 路径（如 `entry.long.all[1].feature`）。
- **`parse` 的错误码与路径约定**【独立验证任务 1 样例后裁决，v0.2.12】
  - **路径**＝出错的**键或节点**的 YAML 路径，如 `entry.long.all[1].held_for`、`exit.long.value`。整份文档级的错误（过大、不是 YAML、顶层不是映射）路径为空字符串 `""`。重复键指向第二次出现的键，锚点指向携带它的节点，`NaN/Inf` 指向该值。叶子结构错误（缺 `value` 与 `ref`、或两者都有）指向**叶子节点**（如 `entry.long`）。
  - **码**：有专用码的用专用码（`UnknownKey`、`ForbiddenField`、`UnknownFeature`、`MissingExit`、`OrphanExit`、`MissingHypothesis`、`UnitMismatch`、`BadOp`）；其余一切结构、取值、类型、上下文错误一律 **`YamlRejected`**，包括：加载层违规、非法 `name`、`timeframe_minutes` 不是 5 或 60、叶子缺 `feature`/`op`、没有启用的入场方向、空的 `all`/`any` 列表、`tf` 取值不是 60 或用在 60m 策略里、停用方向却写了 `hypothesis`。
  - **禁止字段**：**任意深度**出现键名匹配 `stop_loss*`、`take_profit*`、`max_holding*`、`timeout*`、`execution`、`cost*`、`commission*`、`slippage*`、`spread*`、`fee*` 即 `ForbiddenField`。
  - **限制**：文件大小 ≤ **32,768 字节**（UTF-8 编码后的字节数，不是字符数）；嵌套深度 ≤ 16（顶层映射算第 1 层，标量不增加层数）。超出为 `YamlRejected`，路径 `""`。
  - **`tf`**：叶子的 `tf: 60` **同时作用于 `feature` 与 `ref` 两侧**。
  - **`name`** 必须**整串**匹配 `^[a-z0-9][a-z0-9_]{0,47}$`（整串匹配语义：以换行结尾、含大写、超过 48 个字符都不合法）。
  - **常量类型**：布尔特征与数值常量比较、或数值特征与布尔常量比较 → `UnitMismatch`，路径指向 `.value`。
  - **多个错误时的先后**（`parse` 只抛第一个）：加载层 → 全树键名扫描（`UnknownKey`/`ForbiddenField`，按文档顺序）→ 顶层标量（`name`、`timeframe_minutes`）→ 逐方向（先 long 后 short；`MissingHypothesis` 先于 `MissingExit`/`OrphanExit`）→ 条件语义（按文档顺序；叶子内先 `feature`、`ref`、`op`，再操作数类型与 unit）。

### 2.4 `Signals`
`compile` 的输出：四条与主周期 `Features` 等长的布尔数组 `entry_long, entry_short, exit_long, exit_short`，含义是"该 bar **收盘**时条件是否确定成立"。无状态，不知道持仓。
**求值用 Kleene 三值逻辑**【定，D2】：叶子的任一操作数为 `NaN` → 该叶子"未定义"；`all/any` 按三值规则合并；`not(未定义)` 仍未定义；**只有"确定为真"才产生信号**。实现用两条布尔数组 `(真, 假)`，`not` 即交换二者。
> 为什么不能写成"NaN→False 再正常取反"：`not (rsi < 30)` 在预热期会变成 True，策略会在没有任何特征值的时候开仓。Lyra 靠 SQL 三值逻辑避开了这个坑。

**已知限制：信号无状态，出场条件不能引用本笔交易的入场状态**【独立评审 prompt_2 后补，D18】。出场条件只能引用**当前行情状态**（滚动边界、当前指标值），不能引用本笔交易的入场价或入场时的边界。例：突破入场时的价位是 100，几根 bar 后滚动的 `range_low_24` 变成 95，此时收盘 98（已跌回原突破位下方）也**不会**触发 `close < range_low_24`。需要"相对入场"的退出，首版的近似途径是用 **R3 的 `features.admit` 链路**（`alpha/<name>.py`）写**事件锚定特征**（如"最近一次突破发生时的区间上沿"，向前填充至下一次突破；因果、逐标的，不是逐笔交易）。**事件锚定特征在首个事件之前的前导 `NaN` 属登记在案的退化点，豁免"预热之后全部有限"的准入检查**（见 §4.5 `admit`）。

### 2.5 `Trades`（DataFrame，一行一笔**已平仓**交易）

| 列 | 类型 | 含义 |
| :--- | :--- | :--- |
| `instrument` `side`(`long`/`short`) | str | |
| `signal_time` | UTC | 入场信号确认时刻（信号 bar 的收盘）|
| `entry_time` `entry_price` | UTC, f8 | 成交 bar 的**标签**（§2.1）；价格为该 bar 的 `ask_o`（多）/`bid_o`（空）|
| `exit_time` `exit_price` | UTC, f8 | 平仓成交 |
| `exit_reason` | str | `structure_exit` / `stop_loss` / `stop_gap` |
| `net_return` | f8 | 多头 `exit/entry−1`，空头 `1−exit/entry`；点差已在成交价里 |
| `max_adverse` | f8 ≥ 0 | 见下 |
| `bars_held` | int | 从成交 bar 起、平仓前仍在持仓的 bar 数：**开盘平仓**（`structure_exit`、`stop_gap`）的那根不计，**盘中止损**（`stop_loss`）的那根计入 |

**`max_adverse` 精确定义**【定，规格 §5.2】：相对 `entry_price` 的最大不利变动比例。
- 对成交 bar 到平仓前一根的每根 bar：多头取 `bid_l`，空头取 `ask_h`；
- 平仓所在的 bar：**只**取平仓成交价；**不取该 bar 的 `bid_l/ask_h`**（开盘平仓后的整根极值、盘中止损后无法确认的极值都排除）；因此 `stop_loss` 的 `max_adverse` 恰为 0.02；
- 多头 `max(0, (entry − min价)/entry)`，空头 `max(0, (max价 − entry)/entry)`。

窗口结束仍未平仓的交易**不进入** `Trades`【定】。

### 2.6 `InstrumentResult`（`runner` 产出，`evaluate` 输入）

```
InstrumentResult{ instrument, status: "ok"|"failed",
                  trades: Trades | None, n_bars: int, error: str | None }
```
一个标的失败只记录，不影响其他标的【定；借自 Lyra】。2020–2025 的数据已验证完整，所以没有"无数据"这一状态；文件缺失属于环境错误，`store` 抛 `NoData`，该标的记为 `failed`。

### 2.7 `Window` 与 `Coverage`

```
Window{ start, end(不含), split: "research"|"holdout" }      # 评估区间，半开
  research ＝ [2020-01-01, 2026-01-01) UTC                    # 常量 RESEARCH_END 只在 store 定义
Coverage{ weeks: DataFrame[week_start, pool_bars, status],    # status: ok | partial_edge | thin_quotes
          years: [可评估的自然年] }                            # 完全落在 Window 内的年；研究窗口恒为 2020–2025
```
- **周**：枚举 Window 覆盖到的**所有** UTC 周（周一 00:00 起）。先判 `partial_edge`＝不完全落在 Window 内（首尾周）；其余为"非边缘周"。**基准＝非边缘周 `pool_bars`（池内 5m bar 总数）的中位数，零报价周计入；个数为偶数时取中间两项的算术平均**。`pool_bars=0` 的非边缘周**一律** `thin_quotes`，不论基准是多少（全池没有报价的周不可能有开仓）；其余非边缘周 `pool_bars` **严格小于**基准的 60% → `thin_quotes`（**60% 是占位**，D13）；其余 `ok`。基准为 0（一半以上的非边缘周零报价）时，零报价周仍是 `thin_quotes`，其余周按"严格小于 0"判定，即全为 `ok`。
- 没有任何 `ok` 周 → G3 `met=null`（不可评估），`goals_all_met=false`。
- **年**：研究窗口固定 2020–2025 共 6 年、全部标的，G2 固定 21×6＝126 格【定，规格 §5.3】。某标的某年没有行情，该格照样占位、0 笔、不达标，**不因"没行情"把格子删掉**。留出窗口不足一整年时，全年门槛 G2 标"不适用"。
- 由 `store.coverage(window)` 产出（读 5m 层计数），`evaluate` 保持纯函数。

### 2.8 `Report`（`evaluate` 输出，纯数据；键顺序固定，便于 diff）

```
window, universe
instruments: { INST: {status, error, n_trades, n_long, n_short,
                      median, geomean, geomean_note,            # 无交易→null,note="no_trades"；任一 1+r<0→null,note="negative_factor"；有 1+r=0→geomean=−1
                      profitable,                               # geomean>0；零交易=false
                      exits:{structure_exit, stop_loss, stop_gap},
                      mae_gt_0_5pct, entries_by_year:{2020:n,..}} }            # 逐年零补齐，只含 Coverage.years
pool:        {n_universe, n_ok, n_failed, n_zero_trade, n_invalid,
              median_of_medians, geomean_of_geomeans, profitable_count, complete}
strip_best:  null | {removed, median_of_medians, geomean_of_geomeans, positive:{median,geomean}}
risk:        {hard_stops, stop_loss, stop_gap, structure_exit, mae_gt_0_5pct,
              by_reason:{structure_exit:{n,share,median,geomean,median_bars_held}, stop_loss:{...}, stop_gap:{...}}}   # 全池交易按退出原因汇总，share=n/总笔数
direction:   {long_entries, short_entries, both}
weeks:       {rows:[{week_start, status, entries, shortfall, long, short, active_instruments, top_instrument_share}],   # shortfall=max(0,5−entries)
              coverage:{ge5:{met,of}, ge10:{met,of}, ge15:{met,of}}, unmet_ge5:[week_start,..]}
goals:       [{id, description, target, actual, met, gap}]       # G1..G5，见 4.8
goals_all_met: bool
rank_key:    [geomean_of_geomeans, median_of_medians, -hard_stops, -mae_gt_0_5pct]   # 越大越好；`evaluate` 只产出此键；跨 run 的排序与并列处理见 §4.8 的 `rank_runs`
```
几何平均＝`prod(1+r)^(1/n) − 1`，**数值上必须用 `log1p`/`expm1`（或等价的稳定算法）计算**，不得先算 `1+r` 再取对数：`r≈1e-16` 时 `1+r` 会舍入为 1，丢掉盈利的正号；跨标的对"各标的几何平均"按同一公式再汇总，各标的等权【定】。因子 `1+r<0` 无法开方，该标的 `geomean=null`（`negative_factor`）；`1+r=0` 时 `geomean=−1`（−100%，空单遇到价格翻倍即如此）。**`negative_factor` 视为"无效"，向池统计传播**：`pool.geomean_of_geomeans=null`、`pool.n_invalid≥1`、`complete=false`，该 run 不进入排名、不能冻结；**同时 `strip_best=null`，`goals` 里 G5 的 `met`、`actual`、`gap` 全为 `null`**（run 已不完整，再算剔除统计没有意义）。（真实数据里 2% 止损加跳空几乎不可能让单笔亏损达 100%，这条是为了口径封闭）【评审 F08】。
**零交易标的与 `failed` 标的，在池统计里都按 0 计**（中位数 0、几何平均 0，不盈利）【定，D8】，`status` 与 `n_trades` 照实标记。**补充规则**【建议，评审 F10 后加；不改变 D8 的数值口径，可去掉】：含 `failed` 的 run，池统计仍按 0 计，只作诊断展示；它 `pool.complete=false`，因此不进入 `top_runs`、排行榜、`crossover`，也不能冻结。原因：`failed` 是程序出错而不是行情结果，若让它带着"填 0"的池统计去排名，大亏标的一失败，池指标反而会变好。零交易（真实的"没有交易"）不受此限。
**序列化细则**【独立评审后补】
- `risk.by_reason.<原因>`：`n=0` 时 `median`、`geomean`、`median_bars_held` 为 `null`。`share = n / 全池总笔数`；全池总笔数为 0 时，三种原因的 `share` 都为 `null`，否则 `n=0` 的原因 `share=0.0`。
- `pool.n_zero_trade`＝`status=ok` 且 `n_trades=0` 的标的数；`failed` 标的不计入（它们记在 `n_failed`，其 `n_trades` 为 0）。
- **`failed` 标的**【v0.2.15，独立复算任务 4 样例后裁决】：`median`、`geomean` 为 `null`，**`geomean_note` 也为 `null`**（`no_trades` 只表示"运行正常但没有交易"；失败由 `status` 与 `error` 表达，不能被当成零交易数进 `n_zero_trade`），`profitable=false`，`entries_by_year` 逐年零补齐。`geomean_note` 的取值只有 `null`、`"no_trades"`、`"negative_factor"`。
- **零开仓周**：`entries=0` 时 `long`、`short`、`active_instruments` 为 0，`top_instrument_share=null`（零分母无定义）。
- **`goals[].description` 的固定字面量**（人读文案，逐字固定，以便跨实现比对）：G1 `Profitable instruments`、G2 `Instrument-year coverage`、G3 `Weekly entries`、G4 `Both directions`、G5 `After removing strongest`。
- `goals[]` 每项 `{id, description, target, actual, met, gap}`：G1 `target=15`（常量 `G1_MIN_PROFITABLE = 15`，正式达标与放行留出门槛；门禁 A 的 A2 探针"有信号"底线另按 `≥11` 判定）、`actual`＝盈利标的数、`gap=max(0,15−actual)`；G2 `target=24`、`actual`＝达标格数（共 `|universe|×|years|` 格）、`gap`＝不达标格数；**无可评估年**（`years=[]`，如留出窗口不足一整年）时 `met`、`actual`、`gap` 全为 `null`（G2 不适用）；G3 `target=5`、`actual`＝开仓 ≥5 笔的 `ok` 周数（`ok` 周总数见 `weeks.coverage.ge5.of`）、`gap`＝未达标周数，无 `ok` 周时 `met`、`actual`、`gap` 都为 `null`；G4 `target="long+short"`、`actual={long, short}`（两个方向的开仓笔数）、`gap` 为 0 或 1；G5 `target="median>0 and geomean>0"`、`actual={median, geomean}`（剔除最强后的两项）、**`gap=null`**；`strip_best=null` 时 `met`、`actual` 也都为 `null`。`goals_all_met`＝全部 `met` 为 `true`（`null` 视为未达成）。

### 2.9 `RunMeta`（**只记录，不用于复用**）

```
run_id, created_at, split, window, parent_run, patch_id,
vega: {git_commit | null, git_dirty | null, data_id_version, engine_version, report_version},   # 两个 version 是代码里的常量字符串：改撮合语义/改指标口径时手动 +1
env: {python, pandas, numpy, duckdb, pyarrow, talib},   # 关键依赖版本（写 run 时快照）
feature_set_id, data_id,                           # 来自 store.manifest()
features_used: {name: 定义摘要},                   # 该策略实际引用的特征（含 unit、warmup、源码或参数的 sha256）
data: {INST: {rows, first, last}},                 # 5m 层，仅研究行
constants: {stop_loss_pct: 0.02, costs: "zero"}
```
- `feature_set_id`＝对所有启用特征的 `name|timeframe|kind|unit|warmup_bars|摘要` 排序拼接后取 sha256 前 12 位。**单特征摘要的口径【v0.2.30，A5.2】**＝`sha256(参数摘要[:实现源码摘要[:helper 源码摘要]][:依赖版本摘要])`：纯 TA-Lib 特征＝参数摘要 + 依赖版本摘要；Vega 自算特征另加自身实现源码摘要；两者都另加**该特征真正依赖的私有 helper 源码摘要**（`_safe_ratio`；WILLR/STOCH/MFI/CCI 另加 `_flat_window_mask`）与**依赖版本摘要**（显式常量 `FEATURE_CALC_VERSION` + `talib.__version__` + `numpy.__version__`）。**不得**哈希整个 `features.py`：`features.py` 其他位置的无关注释不得改变任何签名。
- `data_id`＝**内容摘要**：对各标的的 `(inst, rows, first, last, sha256(5m parquet), sha256(1h parquet))` 排序拼接后取 sha256 前 12 位【**v0.2.30 起 1h 层也参与**（A5.1）】；`rows/first/last` **只含研究区间**（`time < RESEARCH_END`），两个 `sha256` 是该标的 5m/1h parquet 全文件的字节摘要；摘要口径记为 `meta.vega.data_id_version`（当前 `2`），口径变更时 +1；需要内容级保证时用冻结清单里的 `data_sha`（§4.14）。**未迁移的旧 summary**（`data_id_version < 2` 或缺 `sha256_1h`）在 `run`/`audit` 时给出明确的 `DataIdOutdated`／`data_id_outdated` 原因，**不得静默通过**；迁移命令见 §4.2 的 `vega data rehash --yes`。
- 用途：满足"阈值、数据和执行规则的变动需要能在结果中追溯"（设计稿）。**不做自动查重、不做复用**【定，规格 §5.1】。`export` 给每个 run 标 `stale`：它的 `data_id`、`engine_version`、`report_version` 或所引用特征的定义与当前不同时为真，**只标记、不排除**；新增无关特征不会让旧 run 变 stale【评审 F21】。

### 2.10 `Lesson`（`lessons/<direction>/<track>.yaml`，列表）

```yaml
- id: L12                  # 由 lessons.add 分配（L<n>，Track 内递增），AI 不自己起 id
  status: open             # open | used
  priority: high           # high | medium | low
  source_run: r0007        # 必须是本 Track 已有的 run
  observation: "r0007 中 70% 的退出是 stop_loss，且集中在欧洲盘开盘后"
  suggestion: "给入场加 1h 趋势过滤，或收紧结构破坏条件"
  used_by: []              # 消化它的 run_id 列表
```
只有 `open → used` 两个状态【定】。

### 2.11 `export`（AI 读；`patch.export` 写到 `exports/<direction>_<track>.yaml`，覆盖）
（规格 §6.1 写作 `export_<track>.yaml`，§7 写作 `exports/<direction>_<track>.yaml`，这里取后者。）

**顶层字段与形状**（验收方与执行者共用的最小示例；除标注"…"的值外，字段名、嵌套、类型都以此为准）

```yaml
version: 1
direction: range_fade
track: t1
trials: {track: 37, direction: 112}          # 已完成的研究 run 数；见下
goals:                                       # 规格 §5.3 的目标，原样给出，AI 不可改
  g1_min_profitable_instruments: 15          # 21 个标的中至少盈利的个数（正式 G1）
  g2_min_entries_per_instrument_year: 24
  g3_min_entries_per_ok_week: 5              # 另报 10、15 档
  g4_both_directions: true
  g5_strip_best_positive: true               # 剔除最强标的后，中位数与几何平均都 >0
rules:                                       # list[str]：一屏内读完的硬规则，每条一行
  - "周期只能是 5 或 60 …"
instructions: "…"                            # str：来自 prompts/patch_instructions.md；手工贴给 Web AI 与 loop 两条路径收到的是同一份（§4.13）
features:                                    # list：可用特征
  - {name: rsi_12, timeframe: both, kind: value, unit: osc100, description: "…", new: false}
top_runs:                                    # 本 Track 前 2–3：只含完整（pool.complete）、未冻结、未退役的 run，按 rank_runs 排序
  - {run_id: r0007, stale: false, strategy: {…}, core_metrics: {…}}
open_lessons:                                # 最高优先级的 open，至多 5 条
  - {id: L12, priority: high, observation: "…", suggestion: "…", source_run: r0007,
     source_strategy: {…}, source_metrics: {…}}     # source_metrics 即该 run 的 core_metrics
crossover: []                                # R2 不做跨 Track 样本，固定为空列表
```

**`core_metrics` 的精确形状**（每个 `top_runs`、`crossover` 条目一份；`source_metrics` 同形）

```yaml
core_metrics:
  pool: {n_universe: 21, profitable_count: 9, median_of_medians: 0.0003, geomean_of_geomeans: 0.0001}   # profitable_count 是个数，不是比例
  strip_best: {removed: BTC_USD, median_of_medians: 0.0002, geomean_of_geomeans: -0.0001, positive: {median: true, geomean: false}}   # 或 null
  risk: {hard_stops: 31, mae_gt_0_5pct: 212,
         by_reason: {structure_exit: {n: 1710, share: 0.98, median: 0.0003, geomean: 0.0002, median_bars_held: 9},
                     stop_loss: {…}, stop_gap: {…}}}
  direction: {long_entries: 912, short_entries: 874, both: true}
  weeks: {ge5: {met: 201, of: 311}, ge10: {met: 90, of: 311}, ge15: {met: 31, of: 311}}   # 只统计 status=ok 的周
  goals: [{id: G1, target: 15, actual: 9, met: false, gap: 6}, …]   # G1–G5 五项全给，字段同 Report.goals（§2.8 序列化细则），不含 description
  worst_cells: [{instrument: AUD_USD, year: 2021, entries: 3}, …]   # 至多 5 个；按 entries 升序，并列按 (instrument, year)
  worst_weeks: [{week_start: "2022-03-14T00:00:00Z", entries: 1, shortfall: 4}, …]   # 至多 5 周；**只从 status=ok 的周取**（边缘周、行情不足周不是 G3 的缺口）；按 entries 升序，并列按 week_start
```
- `strategy`（`top_runs`、`open_lessons.source_strategy`、`crossover`）是该 run 的策略，写成**映射**（§2.3 的整份 Strategy）。
- **`trials`**【定，2026-11-30】：本 Track 与整个方向**已完成的研究 run 总数**，由 `runs.count_runs` 数出来；含重复策略、含已冻结与退役的 run；不含被整包拒收的补丁（没有产生 run，归档在 `patches/`），也不含 `vega run` 未保存的尝试。所以它是"独立试验数"的**下限**，不是精确值。只提示、不修正任何统计、不拦截任何操作；用途是让 AI 与读结果的人知道"最好的这条是从多少条里挑出来的"（多重比较会抬高最佳结果的表观水平）。
- **体积预算**【建议】：默认 ≤40KB（`max_bytes`）。超出时按此顺序丢：`crossover` → 低优先级教训 → 第 3 个 `top_run`。`rules`、`goals`、`features`、`instructions`、最高优先级的 1 条教训、最好的 1 个 `top_run` 永远保留；这些仍超限 → `ExportTooLarge`。有测试。
- 无历史时输出冷启动模板（规则、特征、目标、`instructions`；`top_runs`/`open_lessons`/`crossover` 为空列表）。

### 2.12 `patch.yaml`（AI 写；`patch.apply` 读）

```yaml
version: 1
addresses_lessons: [L12]            # 必须是本 Track 当前仍为 open 的教训
new_lessons:                        # 可选：AI 对已有 run 的新观察
  - {observation: "...", suggestion: "...", priority: high, source_run: r0007}
proposals:                          # 1–4 条
  - name: range_fade_t1_a
    parent_run: r0007               # 可选，仅作血缘记录。本 Track 已完成的 run
    strategy: { ... }               # 即 §2.3 的整份 Strategy，映射或 YAML 字符串都收，统一规范化后落盘
```
- 文件里**不写 track**，由命令行参数决定，避免二者不一致。
- **严禁在 `patch.yaml` 中嵌入任何 Python 代码（已定，2026-12-05）**：删除 `new_features` 与 `python_code` 字段，出现即整包拒收（`UnknownKey` / `PatchRejected`）。新指标由 R3 独立 AI 工作流生成 `alpha/<feature_name>.py` 并通过 `features.admit` 准入注册后，再由策略 YAML 引用。
- **`run_id` 只在 Track 内唯一**：`new_lessons.source_run` 与 `parent_run` 引用本 Track 已完成的 run（R2 不做跨 Track `crossover`）。
- 允许被 Markdown 围栏包裹（```` ```yaml ````），先剥离【定】。

---

## 3. 配置：`~/.vega/config.yml`

```yaml
oci:
  data_par_url: ...             # 秘密，永不进仓库、永不打印（只读下载）
  backup_par_url: ...           # 秘密，可写 PAR（2040 过期），供 D17 备份/恢复
paths: { home: ~/.vega }
duckdb: { threads: 12, memory_limit: 24GB }
features: { keep_generations: 2 }   # 仅允许 1 或 2（默认 2）
llm: { provider: gemini, api_key: ... }   # R4′ 单 Track loop 使用，秘密不进仓库/日志
```
- `duckdb.memory_limit` 格式：`^\s*\d+(\.\d+)?\s*(B|KB|MB|GB|TB|KiB|MiB|GiB|TiB)\s*$`（不区分大小写，允许数值与单位间空白），非法值在 `config.load()` 即报 `ConfigInvalid`。`open_catalog` 未显式传 `threads`/`memory_limit` 时从配置读取；无 `config.yml` 时回退 `12` / `"24GB"`。
- `features.keep_generations` 仅允许整数 `1` 或 `2`：`1` 只保留当前 generation，`2` 保留当前与上一个；其它值在 `config.load()` 报 `ConfigInvalid`。
- 仓库里只有 `config/config_example.yml`；内置 / TA-Lib 特征索引与代码放仓库内，自定义特征代码（`alpha/*.py`、`features/custom_*.yaml`）、策略/运行产出与原始行情放在仓库外的 `VEGA_HOME` 下（供 OCI PAR 备份），可本地重算的特征 Parquet 缓存不上 OCI 也不进仓库（§0.1）。
- **目录布局以代码为准**：每个路径在 `config.py` 里集中定义一次，文档不维护目录树或文件清单（规格 §2.1 只写存储约束）。本文件里用到的路径有：`runs/`（§4.10）、`lessons/`（§4.11）、`exports/` 与 `patches/<direction>/<track>/`（§4.12）、`holdout/`（§4.14）。
- **联网代码启动时 `truststore.inject_into_ssl()`**【定】。日志、异常里的 URL 必须打码【定】。
- **`VEGA_HOME` 环境变量覆盖 `paths.home`**【建议，借自 Lyra #136】。pytest 下（检测 `PYTEST_CURRENT_TEST`）若未设置 `VEGA_HOME`，`config.home()` 直接抛 `RealHomeInTests`；`conftest.py` 自动指向 `tmp_path`。真实数据的冒烟测试须显式 `VEGA_REAL_DATA=1` 且只读。

---

## 4. 接口清单

> 每项：状态 → 签名 → 规则 → 错误 → 测试。`[纯]`＝无 I/O。

### 4.1 `config` ⬜
`load(path=None) -> Config`；`home() -> Path`。缺 `data_par_url` 只在 `pull` 时报错。测试：缺文件、缺字段、URL 打码、`RealHomeInTests`。

### 4.2 `data`

| 接口 | 状态 | 签名 | 规则 |
| :--- | :-: | :--- | :--- |
| `clean_1m` | ⬜ | `(df) -> (df, CleanStats)` `[纯]` | 丢 `is_complete=False`；丢 `ask<bid`（o/h/l/c 各列）；按 `time` 去重保留首条；升序；返回各类丢弃数；同时丢价格非有限或 ≤0 的行（`bid_*`、`ask_*`、`mid_*` 十二个价格列都检查）并计入 `bad_price`（当作无报价，保留为缺口）；**并丢 OHLC 自相矛盾的行**（`mid`/`bid`/`ask` 三组各自要求 `h ≥ max(o, c)`、`l ≤ min(o, c)`、`h ≥ l`），计入 `bad_ohlc`（D-H5）；`is_complete` 只接受 `bool`、不区分大小写的 `"true"/"false"`、`"1"/"0"`、`1/0`，`NaN` 视为不完整，其他值抛 `CorruptRow`；`volume` 为 `NaN`/inf 抛 `CorruptRow`（R0-H A1）|
| `aggregate` | ⬜ | `(df_1m, tf_minutes) -> Bars` `[纯]` | UTC floor；三套价格各自 first/max/min/last；`volume` 求和；`n_bars` 计数；**不补缺口** |
| `pull` | ⬜ | `(cfg, dest_dir) -> Path` | 经 PAR 下载 zip；**幂等**（已存在、大小一致且 zip 目录可读则跳过）；下载后做完整性检查；403/404 报"PAR 可能已过期"。**首版不做断点续传**（`Range` 需要对象版本一致性协议，数据刷新频繁时再做）|
| `ingest` | ⬜ | `(zip_path, data_dir, instruments=None) -> list[IngestReport]` | 逐个 CSV 流式读（不整体解压）→ `clean_1m` → 写 `data/1m/<inst>.parquet` → `aggregate` 写 5m/1h。**逐标的**防 OOM。发布时**原子写** `data/_ingest_manifest.json`：每个标的记 5m 层的 `rows`、**研究区间**的 `first/last`、**5m 与 1h parquet 各自的 `sha256`**（`sha256_5m`/`sha256_1h`，D-H2；**v0.2.30 起 1h 层也进入 `data_id`**）。发布失败删除 manifest 并写 `data/_ingest_incomplete.json`（`reason=publish_failed` 与受影响标的），成功发布清理该标记；传入非 `None` 的 `instruments` 但零匹配抛 `NoData`（含空列表）|
| `rehash` | ⬜ | `(yes=False) -> RehashPlan` | **v0.2.30，A5.1**：把已发布 summary 迁移到当前 `data_id` 口径——读当前磁盘上的 5m/1h parquet 重算摘要并写回 summary（只改 summary，不动行情），随后 `data_id` 随之变化。**必须显式 `--yes` 才写盘**（`vega data rehash`）；不带 `--yes` 只返回计划（不写）。输出必须提示「**所有现有 generation 将变为 stale，需重建（vega features build）**」。有标的缺可读的 5m/1h 文件时抛 `NoData` |
| `audit` | ⬜ | `(inst) -> AuditReport{ok, reasons, ...}` | 起止、行数、丢弃数、缺口分布、点差分位、零成交占比。**`ok=false` 的硬条件**：必需列缺失、价格非有限或 ≤0、`ask<bid`、时间重复、21 个标的缺任一层、首尾未覆盖研究窗口、`manifest_mismatch:5m`（manifest 中 5m sha256 与磁盘文件字节摘要不一致）、**`manifest_mismatch:1h`（v0.2.30：1h 层同样校验）**、**`data_id_outdated`（v0.2.30：summary 口径过期，需 `vega data rehash --yes`）**。这是 `doctor` 的数据体检项（Gate A，**人工门**），不由 `runner` 强制；2020–2025 数据已由作者验证完整 |
| `oanda` | ⬜ | （规格 §3 的 `vega data oanda`，辅助功能）| 按标的与 UTC 时间窗补拉 M1 报价，原子写 `.tmp` 后走 `clean_1m` → `aggregate`。**不在 R0–R5 范围**，需要时再定义接口，不新增契约 |

`IngestReport`＝`{instrument, rows_in, rows_out, dropped:{incomplete,crossed,duplicate,bad_price,bad_ohlc}, first, last}`。错误：`MissingColumns`、`PARExpired`、`CorruptRow`。
测试：10 根 1m→5m 的各列手算；缺一根 `n_bars=4`；跨周末不补行；`ask<bid` 与坏价被丢并计数。

### 4.3 `catalog` ⬜
`open_catalog(path=":memory:", read_only=False, threads=None, memory_limit=None) -> Connection`：未显式传资源参数时从 `config.load()` 读取 `duckdb.threads`/`duckdb.memory_limit`，无 `config.yml` 回退 `12` / `"24GB"`；**强制** `SET TimeZone='UTC'`；寻优期一律 `read_only=True`；特征重建期间由 `loop` 暂停所有 Track 后才读写打开【定，规格 §6.2】。
`refresh_views(con, layout, research_end)` ⬜：为 `data/{5m,1h}`、`data/features/{5m,1h}` 建视图 `ohlcv_5m/1h`、`features_5m/1h`（跨标的即席分析与 `export` 用）。**视图定义里带 `WHERE time < RESEARCH_END`，只含研究行**；留出行不进任何视图，只经 `store` 持证读取【评审 F02】。

### 4.4 `store` ⬜（**数据唯一读口**）

```
Split = RESEARCH | HOLDOUT | PREP           RESEARCH_START = 2020-01-01T00:00:00Z，RESEARCH_END = 2026-01-01T00:00Z（不含；两个常量都只在 `store.py` 定义，其他模块不得再出现这两个字面量）
read_bars(inst, tf, split=RESEARCH, *, _token=None, threads=None, memory_limit=None) -> Bars
read_features(inst, tf, split=RESEARCH, *, columns=None, _token=None) -> Features
list_instruments(split=RESEARCH) -> list[str]           # 以 data/5m/*.parquet 为准
manifest(split=RESEARCH) -> {feature_set_id, data_id, state, source_data_id, data:{inst:{rows,first,last}}}   # 只读 `data/_ingest_manifest.json`，**不加载任何行情**；`data` 的 `rows/first/last` 只含研究区间
coverage(window) -> Coverage
```
- **实现**【建议】：研究读取经 `catalog.open_catalog(read_only=True)` 的视图（特征视图校验其 SQL 指向当前已发布 generation），时间裁剪由 SQL 下推。`columns` 不为 `None` 时只读取 `time` + 必要报价列（`volume`、`n_bars`、`mid_*`、`bid_*`、`ask_*`）+ 请求特征列（去重保序，缺失列抛 `MissingColumns`；视图路径与直读 parquet 路径均需支持）；`columns=None` 保持全列返回。
- **连接资源参数**【v0.2.26】：`read_bars` 的 `threads`/`memory_limit` 与 `_read_layer_parquet` 同名参数原样透传给 `catalog.open_catalog`（视图路径与直读 parquet 路径均是）；不传时仍走 §3 的全局配置回退。`features.build_all` 的子进程显式传 `threads=1, memory_limit="1GB"`，防止按配置开 12 线程的大连接造成超订。
- **`RESEARCH`**：只返回 `time < RESEARCH_END` 的行。`manifest`、`list_instruments`、`coverage` 同样只统计研究行，不泄露留出段的行数与首尾时间【评审 F02】。
- **`HOLDOUT`**：必须带 `holdout.verify` 签发的 `_token`，否则 `HoldoutLocked`。token **绑定冻结清单里的窗口 `[start, end)` 与标的池，单次使用**；读取范围是 `[start − 1 天, end)`，左侧 1 天只为让 1h 滞后与特征预热有值。`runner` 随后把 bars 与 signals **裁到 `[start, end)` 再交给 `simulate`**，所以窗口外的报价不会用于成交或平仓（§4.9）【评审 F01】。
- **`PREP`**：全期行，仅 `features.build_all` 与 `data.audit` 可用（AST 白名单，§5），读出的内容只落盘或只出诊断，**不返回给研究侧**。**哨兵令牌守卫（D-H3）**：`store` 内部持有一个私有哨兵令牌，只有 `features` 持有；外部调用 `store.read_*(split=PREP)` 一律抛 `PrepLocked`，`runner.run` 拒绝 PREP。全量构建不会把留出信息带进研究特征：特征都是因果的，研究期的取值不受之后行情影响（前缀不变性门禁保证）。
- 错误：`HoldoutLocked`、`PrepLocked`（无哨兵令牌访问 PREP）、`NoData`（该标的该层无文件）。
- 测试：研究读取最后一行 < 2026-01-01，`manifest/list_instruments` 的 `last` 也 < 2026-01-01；无 token 读 HOLDOUT 抛错；token 的窗口与标的池之外的读取被拒；token 用过一次即失效；`coverage` 对手算的 3 周 fixture 给出 `ok/partial_edge/thin_quotes`。

### 4.5 `features`

| 接口 | 状态 | 签名 | 规则 |
| :--- | :-: | :--- | :--- |
| `registry` | ⬜ | `list_features() -> list[FeatureSpec]` | 分别读取仓库内内置特征索引与 `VEGA_HOME` 下自定义特征索引（`features/*.yaml`，自定义特征源码 `alpha/*.py` 存仓库外供 OCI 备份，见 §0.1）。`FeatureSpec{name, source(talib\|python\|builtin), timeframe(5\|60\|both), kind(value\|bool), unit, warmup_bars, enabled, description}`；重名即抛 `DuplicateFeature` |
| `compute_table` | ⬜ | `(bars, registry, tf) -> Features` `[纯]` | 逐特征计算，透传报价列；只喂 `mid_*`、`volume` |
| `build_all` | ⬜ | `(tfs=(5,60), instruments=None) -> BuildReport` | 全量重算、逐标的，读全期行情（`split=PREP`，持哨兵令牌）。**自适应多进程**【v0.2.26】：以 `ProcessPoolExecutor`（`spawn` 上下文）并行处理 `(tf, inst)` 任务，worker 数 `min(len(os.sched_getaffinity(0)) 或 os.cpu_count() or 4, duckdb.threads, max(1, int(MemAvailable_GiB // 2)))`（无配置回退 12；`/proc/meminfo` 缺失或不可解析时不做内存封顶），防止受限容器读到宿主机核数或大核数小内存机器 OOM；每个 worker 以 `threads=1, memory_limit="1GB"` 读 PREP 层，禁止按全局配置开大连接；任一 worker 异常即清理本次 generation 并保留旧指针。`spawn` 模式下调用 `build_all()` 的脚本必须用 `if __name__ == "__main__":` 保护，CLI 入口已满足。取锁前若 `data/_ingest_incomplete.json` 存在，或存在未进入 `_ingest_manifest.json` 的标的，抛 `NoData`（提示先用完整 zip 重新 `vega data ingest`）。**v0.2.29 三项前置门禁**：`tfs` 规范化后必须等于 `(5, 60)`，否则 `UnsupportedTimeframe`；注册表含未实现的 `source`（如 `python`）时抛 `FeatureSourceUnsupported`，**在取锁前**中止（不再建到一半才炸）；`features.lock` 内记录持有者 PID，持有者进程已不存在时自动接管（持有者仍在则仍 `BuildBusy`；锁内容不可解析时按"被占用"处理，不抢占），并在建库前清理上一次被强杀进程留下的残留 generation 目录。**发布协议（D-H1，generation 指针）**：独占创建 `features.lock`（已存在 → `BuildBusy`）→ 新建 `data/features/generations/<id>/` 并在其中写完全部 5m/1h 结果与该 generation 的 `_manifest.json`（字段 `generation_id`、`source_data_id`、`feature_set_id`、`state`）→ **原子切换** `data/features/current.json` 指针 → 刷新 DuckDB 视图 → 清理更早的 generation。**只允许全量构建**：标的集合不等于数据中全部标的时抛 `PartialBuild`。**切换成功后**保留份数由 `features.keep_generations` 控制（**已定默认 `2`**，含 `current` 与上一个 generation，可取 `1` 或 `2`），更早的删除（视图刷新前上一个 generation 必须仍可读）。**切换失败**（例如写指针时 `OSError`）：`current.json` 仍指向旧 generation，读者继续读到旧内容，**不抛 `FeaturesBuilding`** |
| `compute` | ⬜ | 自定义特征入口 `def compute(o,h,l,c,v) -> ndarray` | 签名固定【定】 |
| `admit` | ⬜ | `(feature_src, spec) -> AdmitReport` | 独立 AI 工作流生成 `alpha/<name>.py` 与特征元数据后调用：①AST 扫描（只许 numpy/talib/math，**并禁 `numpy` 文件读写函数如 `save`/`load`/`savetxt`/`loadtxt`/`fromfile`/`tofile`/`memmap`**，禁文件/网络/系统/动态执行）；②**前缀不变性**：从研究集取 2 个不同标的、各 2000 根，对切点 {500, 1000, 1500, 1999} 各比较 `f_full[:k]` 与 `f(前 k 根)`，逐元素 `rtol=1e-9, atol=1e-12, equal_nan=True`；③子进程沙箱（干净 `env`、临时空工作目录、禁网、限时限内存）、长度一致、非全 NaN、**非常数**（预热后 `nanstd>0`；`bool` 特征预热后须出现两种取值）、**`warmup_bars` 之后有限，或为登记在案的退化点 `NaN`**（借自 Lyra F2；退化点须在准入时登记）。任一不过即抛 `AdmitRejected`（写明哪一道、什么原因），**不写盘**；通过后写入 `VEGA_HOME/alpha/` 与 `VEGA_HOME/features/custom_*.yaml` 并触发 `build_all`。②是有限样本检验，不是证明（只在输入更长时才走非因果分支的特征可能漏过），这是门禁的已知局限【评审 F07】 |

- `feature_set_id` 的定义见 §2.9。**generation 发布后 `state` 恒为 `ready`**：不再有 `building` 中间态——未发布的 generation 对读者不可见。`FeaturesBuilding` 的语义因此调整为：**当前指针指向的 generation 缺失或不是 `ready`**（例如指针损坏、或指向已被清理的目录）时抛出，不再表示"正在构建"。`runner` 开跑前要求 `state` 为 `ready`，**并要求当前 registry 的 `feature_set_id` 与已发布 generation 的 `feature_set_id` 相同**（v0.2.29：否则 `FeaturesStale`，避免一次运行混用两套特征），开跑后核对 `state` 与 `feature_set_id` 不变，否则 `FeaturesChanged`，该次不落盘；并核对特征的 `source_data_id` 与当前 `data_id` 一致，否则 `FeaturesStale`（D-H2），同样不落盘。【评审 F12】的"替换了一半、清单还是旧的"窗口在 generation 方案下不存在：指针只在全部写完后原子切换。
- **内置特征集（v0.2.29，133 列）**：保留原 25 列 `EMA/SMA/RSI/ATR/ADX × [6,12,24,60,120]` 的 name/定义/unit/warmup 不变；`EMA/SMA × [240,288]`（price）、`BBANDS × [12,20,24,60]` 各 upper/mid/lower（price）及 width（`band_width`）/pctb（`ratio_pos`）、`DONCHIAN × [12,24,48,60,120,288]` 各 high/low（price）与 pos（`ratio_pos`）、**`DONCHIAN_PREV × [12,24,48,60,120,288]` 各 high/low（price）**、`NATR × [6,12,24,60,120]`（pct）、`MACD(12,26,9)/(24,52,18)` 各 line/signal/hist（price_delta）、`STOCH(14,3,3)/(24,6,3)` 各 k/d（osc100，输出为 TA-Lib 的 `slowK`/`slowD`，**非 fast %K**）、`CCI × [12,24,60]`（osc）、`WILLR × [12,24,60]`（osc100_neg）、`ROC × [6,12,24,60,120]`（pct）、`PLUS_DI/MINUS_DI × [12,24,60]`（osc100）、`MFI × [14,24,60]`（osc100）、`VOL_RATIO × [12,24,60]`（vol_ratio）。**v0.2.28 新增 16 列同周期快慢尺度/ATR 归一化结构特征**：`dist_ema_12/24/60/120/240`=(mid_c−EMA(N))/ATR(N)（`atr_dist`）、`sep_ema_6_24/12_60/24_120/60_240`=(EMA(fast)−EMA(slow))/ATR(slow)（`atr_dist`）、`vol_regime_6_24/12_60/24_120/60_240`=**ATR(short)/ATR(long)**（`vol_regime`，中性 1.0，**不是成交量比**）、`roc_atr_6/12/24`=(mid_c−mid_c.shift(N))/ATR(N)（`atr_dist`）。全部 `timeframe: both`、只用 `mid_o/h/l/c` 与 `volume`，递归类指标给足 `warmup_bars`，通过全量 1e-12 前缀不变性门禁。**当前 121 列中无一列跨周期**：所有归一化都在同一周期内完成（快慢尺度之比、ATR 归一），跨周期比较需 DSL 的 `ref_tf`（尚未实现，见 §9 待定）。**退化输出口径（v0.2.29）**：分母为零/非有限/相对价格尺度可忽略时，**一律输出 `NaN`（Kleene 未知）**，不再取中性 `0.5`/`0.0`/`1.0`；`bb_width_*` 的分母是价格水平，平坦带上的 `0.0` 是真实带宽。预热期仍为 `NaN`；**`vol_ratio_*` 退化时是 NaN 而非"正常中性 1.0"，更不是 0.0**。
- **一次 run 只读一个 generation【v0.2.29】**：`runner.run` 开跑时解析一次已发布 generation 目录并**全程 pin 住**（`store.read_features(..., generation_dir=...)`），中途若有人重建，指针切换不会让同一轮 run 混用两套特征；DuckDB 视图若已指向别的 generation，则自动回退到直读 parquet。真机 `features.keep_generations` 已改回 **2**（原为 1，旧代会在建库后被删，并发读者有读到半删文件的窗口）。
- **D4 残缺 bar 可见化【v0.2.29】**：`evaluate.inspect_1h_n_bars_buckets`（此前定义了但无人调用）现由 `runner` 调用，结果写入 `meta.d4_n_bars_buckets`：`total_trades`、`partial_share`、以及 `full`/`partial` 两桶的 `n_trades/share/geomean/win_rate/hard_stop_rate`（**不改 `Report` 与 `REPORT_VERSION`**）。5m 策略按 `tf:60` 叶子读取到的 1h 表对齐，60m 主策略直接用主表；纯 5m 策略不读 1h 层，故无该字段。
- **Donchian 的两类边界【v0.2.29】**：`donchian_high/low_*` 的窗口**含当前 bar**，因此 `close > donchian_high_N` **恒假**（`close < donchian_low_N` 同理）——这两列只与 `donchian_pos_*` 搭配使用，**不得用于突破比较**。突破请用 `donchian_high_prev_N` / `donchian_low_prev_N`（同周期、`unit: price`、`warmup_bars = N`）：它们取**前 N 根已完成 bar**（不含当前 bar）的最高/最低价，等价于已发布通道整体后移一根。`ref` 比较同 unit，故 `close gt donchian_high_prev_48` 合法。
- **TA-Lib 自省通用分派器【v0.2.28，v0.2.29 收紧】**：`_eval_talib_feature()` 不再逐个手写分支，改为经 `talib.abstract.Function(func_name)` 自省 `input_names`/`output_names` 自动组装 `mid_o/h/l/c/v` 输入并按输出别名取列；别名表 `OUTPUT_ALIASES`（`BBANDS`/`MACD`/`STOCH`）**精确匹配**输出名，别名写错即抛 `ValueError`（v0.2.28 的子串匹配会把写错的别名悄悄落到第 0 个输出）；单输出函数必须不带 `output`，多输出函数必须显式指定 `output`。只有 **Vega 自算的 6 个函数**（`DONCHIAN`/`VOL_RATIO`/`DIST_EMA`/`SEP_EMA`/`VOL_REGIME`/`ROC_ATR`）保留独立实现，每个是**独立函数**并登记在 `_SPECIAL_IMPLS`，`compute_table` 按 `source` 分派。重构**不改变任何已发布特征列的数值**（与 `g0003` 逐位一致，max|Δ|=0.0），且今后新增纯 TA-Lib 指标只需在 `builtin_talib.yaml` 加声明、无需改 Python 分派代码。
- **`feature_set_id` 的实现覆盖口径【v0.2.28】**：纯 TA-Lib 特征按既有口径只哈希 `params`（上游库拥有实现）；**Vega 自算特征额外哈希自身实现源码**（`_impl_digest()` 取 `inspect.getsource` 的 sha256 后混进 `feature_signature`）。因此改动 `DIST_EMA` 等实现必然改变 `feature_set_id`，不会在同一个标识下悄悄发布不同数值（D-H2）。
- 内置时间特征 `utc_hour`、`utc_dow` **暂缓**（D11）。
- **`converge_bars` 元数据【v0.2.30，A9-lite】**：`FeatureSpec` 增加可选字段 `converge_bars: int | None`，表示该特征**实测**的收敛长度（多少根 bar 之后其值不再变化）。测量脚本 `scripts/measure_converge_bars.py`：12 万根合成随机游走、起点后移 2 万根、相对误差阈值 `1e-12` 且此后**持续**低于阈值；`BBANDS`/`CCI`/`MFI`/`STOCH` 的数值噪声略高于 `1e-12`，改用**绝对误差 `1e-9`** 判定并在脚本中注明。量级参考：`ema_24≈265`、`ema_288≈3300`、`rsi_6≈150`、`rsi_120≈2900`、`atr_120≈2900`、`adx_120≈3300`、`macd_hist_24_52_18≈760`、`dist_ema_240≈5700`（容差 ±20%）。**该字段是元数据，不得进入 `feature_signature` / `feature_set_id`**；由 `vega features list` 与 `features.feature_summary()` 展示（将来的 `export` 特征摘要取同一个 helper）。**本轮只记录，不做数据层预热、不改评估窗口**：`coverage` 口径与 G2/G3 分母不变，也不往数据层预置历史。
- **`warmup_bars` 的定义**【独立评审 prompt_2 后补，v0.2.29 收紧退化口径】：在**干净（无缺失）且非退化**的输入上，**最早可能有值的位置**——前 `warmup_bars` 根必为 NaN，第 `warmup_bars+1` 根起只要输入有限且非退化就必须有限。退化（零分母，如 `atr=0`、区间宽度为 0）或输入含 NaN 造成的 NaN **不算预热**。**v0.2.29 起，退化点的输出一律为 `NaN`（Kleene 未知），不再是中性数值**：`_safe_ratio` 在分母为零、非有限、或相对价格尺度（`eps=1e-9` × 价格）可忽略时输出 NaN——中性 `0.5`/`0.0`/`1.0` 会被 AI 误读成"真实中性"（如 `atr_dist=0.0` 被读成"恰在均线上"）。`bb_width_*` 的分母是价格水平（恒 >0），平坦带上的 `0.0` 是真实带宽，保留。**因此 `warmup_bars` 之后允许出现 NaN**，自定义特征的门禁③须改按"预热之后无未登记的退化点"检查（登记退化点，见 `features.admit`）。
- **输入保证与退化点**【v0.2.13，独立验证任务 2 后裁决】：特征的输入价格列（`mid_o/h/l/c`）**必须有限且为正**，由 `clean_1m`（丢弃坏价格行）保证，`compute_table` 入口再校验一次，违反即抛 `BadPrice`。因此**特征内部不处理输入 NaN**，不需要"断点后重新起算"之类的规则。原因：真实数据里 6 个标的的 mid 价格从未出现 NaN；而 TA-Lib 遇到输入 NaN 时，SMA/EMA/ATR 永久变 NaN，**RSI/ADX 却会静默地给出错误的有限值**（实测偏差可达 40 以上），所以必须在入口挡住，不能让 NaN 进来。**v0.2.29 变更**：退化点不再取 TA-Lib 原生值，一律输出 `NaN`（Kleene 未知）。原因：原生值在常数序列上给出**相反的极性**——`WILLR=0`（最超买）、`STOCH k/d=0`（最超卖）、`MFI=0`（最超卖）、`CCI=0`，同一份数据上互相矛盾；而 `RSI/ADX/DI` 则**冻结在陈旧值**（实测 RSI＝49.50 而非中性 50、ADX＝1.00 而非 0），**仍保留原生值**并作为**已知限制**记录。`WILLR`/`STOCH`/`MFI`/`CCI` 在窗口价差为 0（`MAX(h)==MIN(l)`）时改输出 NaN。
- 测试：合法因果特征放行；居中窗口、全局标准化、`np.roll(...,-1)` 被②拦截（每个切点各一例）；死循环被③拦截；声明 `warmup_bars=5` 但第 8 根仍是 NaN 被拦截；常量特征被拦截；构建阶段失败 → `current.json` 仍指向旧 generation、旧文件逐字节不变；**切换 `current.json` 前注入 `OSError` → 指针不变、读者读到旧内容且不抛 `FeaturesBuilding`**；**标的数 ≥2 时 `build_all(instruments=[其中一个])` 抛 `PartialBuild`**；两个 `build_all` 同时开始 → 一个 `BuildBusy`。

### 4.6 `schema` 与 `compiler`

| 接口 | 状态 | 签名 | 规则 |
| :--- | :-: | :--- | :--- |
| `parse` | ⬜ | `(yaml_text, registry) -> Strategy` `[纯]` | §2.3 的全部校验：严格加载、键白名单、特征名存在且已启用、`ref` 同 unit、`price` 单位只许 `ref` 不许常量、`bool` 特征只许 `eq/ne`、每个启用方向都有同向 `exit`、`tf:60` 仅用于 5m 策略、每个启用方向的 `hypothesis` 两个字段非空 |
| `compile` | ⬜ | `(strategy, feats_main, feats_1h=None) -> Signals` `[纯]` | 逐叶子求值，Kleene 三值合并；**不生成 SQL** |

**跨周期对齐**【定，规格 §5.1、§8-3；D3】：把 1h 特征表按**行**右移一根（每行存"上一根已收盘 1h bar"的值），再按 `time` 向后做 as-of 对齐到 5m 的 `time`。于是 10:00–10:55 的每根 5m 只能看到 09:00 那根 1h，11:00 的 5m 看到 10:00 那根（无缺口时等价于"1h 标签 + 60 分钟 ≤ 5m 标签"）。这比"收盘即可见"更保守：10:55 那根 5m 收盘于 11:00，10:00 那根 1h 也恰在此刻收盘，仍不让它看到——这是规格的明确要求。
- **缺口**：1h 序列有缺口时取最近一根已收盘的，不做时间算术。5m 与 1h 都由同一份 1m 聚合，**5m bar 所在的那个小时必有 1h 行**（EUR_USD 实测：两张表的小时集合完全一致），所以不存在"5m bar 落在没有 1h 行的小时里"；缺口只出现在两个 session 之间，由下一个 session 的第一根 5m 经右移取到缺口前最后一根 1h【评审 F05 复核】。
- **首个 1h 行所在小时内的 5m bar → 未定义**（右移后没有"上一根"）。"5m bar 早于首个 1h 标签"在同源聚合下不会出现；若两张表被不同方式裁剪而出现，同样未定义（健壮性用例，不属于正常输入）。1h bar 不足整根（`n_bars<60`）照常使用（D4）。
错误：`YamlRejected`、`UnknownKey`、`ForbiddenField`、`UnknownFeature`、`MissingExit`、`OrphanExit`、`MissingHypothesis`、`UnitMismatch`、`BadOp`、`Missing1h`。其中 **`Missing1h` 由 `compile` 抛出**（只有它接收 1h 表：策略含 `tf: 60` 叶子而 `feats_1h` 缺失），其余由 `parse` 抛出。
测试：规格 §8-3 的整点用例——1h 行 08:00、09:00、10:00、11:00 时，5m 10:00 与 10:55 看到 09:00 的值，5m 11:00 看到 10:00 的值；缺口用例——1h 行 08:00、09:00、11:00（10 点没有报价）时，5m 11:00 看到 09:00 的值；`not(rsi<30)` 在预热期不触发（三值）；`all/any` 含未定义的真值表；每个错误码一条。

### 4.7 `engine`
`simulate(bars: Bars, signals: Signals, instrument: str, rules: Rules) -> Trades` `[纯]` ⬜
`Rules{stop_loss_pct = 0.02}`，引擎常量，策略不可改【定】。成本字段不存在（首轮为零），将来加成本只扩 `Rules`。

**成交价总规则**【定，D12】：**买入一律用 ask，卖出一律用 bid，与多空无关**。

| 动作 | 买/卖 | 价 |
| :--- | :-: | :--- |
| 多头入场 | 买 | `ask_o` |
| 多头平仓 | 卖 | `bid_o`（开盘平仓）／`stop`（盘中止损，由 `bid_l` 触发）|
| 空头入场 | 卖 | `bid_o` |
| 空头平仓 | 买 | `ask_o`（开盘平仓）／`stop`（盘中止损，由 `ask_h` 触发）|

多头持仓时盯 `bid`（你能卖出的价），空头持仓时盯 `ask`（你能买回的价）；`max_adverse` 同理。信号只用 `mid`。

**逐 bar 规则（按时间顺序）**
1. **入场**：bar *i* 收盘时空仓，`entry_long XOR entry_short` 成立 → 排队，**下一行**开盘成交（多 `ask_o`，空 `bid_o`）。两者同时成立 → 跳过，保持空仓。"收盘时空仓"**包含**本 bar 内刚平的仓（规则 6）。
2. **末根排队的入场作废**（没有下一行）【定，D7；规格 §5.2 已写】。
3. **持仓管理，每根 bar 含成交那一根**，顺序固定：
   a. `stop_gap`：多头 `bid_o ≤ stop`、空头 `ask_o ≥ stop` → 以该开盘价平仓；
   b. 有排队的结构退出 → 以对侧开盘价平仓（多 `bid_o`、空 `ask_o`），记 `structure_exit`；
   c. `stop_loss`：多头 `bid_l ≤ stop`、空头 `ask_h ≥ stop` → 以 `stop` 平仓。
   其中 `stop`＝多头 `entry×(1−0.02)`、空头 `entry×(1+0.02)`，`entry` 为**实际成交价**。
4. 管理后仍持仓：bar 收盘评估 `exit_*`，成立则排队，下一根按 3b 平仓。同一根里 3c 先触发，则记 `stop_loss`，`exit_*` 不再考虑。
5. 持仓期间忽略重复入场。一个标的同一时刻最多一笔。
6. **本 bar 内刚平仓后，该 bar 收盘的入场信号照常有效**，下一根开盘成交【定，D7 选 A；规格 §5.2 已写】。这与 Lyra 的"退出当根不重入"不同，不要照搬它的 `exited` 标志。
7. 窗口结束仍持仓 → **丢弃**，不进 `Trades`【定】。`runner` 在调用前已把 `bars` 与 `signals` 裁到 `Window`（§4.9），`simulate` 本身不知道窗口。
8. 数据健全：`bars` 必须升序唯一；报价列缺失（**必需列为 `bid_o`、`bid_l`、`ask_o`、`ask_h`**，其余报价列缺失不报错）→ `MissingQuoteColumns`，**不回退到 mid**【定】；**`bid_o`、`bid_l`、`ask_o`、`ask_h` 在每一行都必须是有限正数**，否则一开始就抛 `BadPrice`，该标的记为 `failed`（不是等到成交时才查：缺值的触发价会让比较得 False 而悄悄漏掉止损；EUR_USD 实测这四列无坏值，其余 20 个标的未查）【评审 F19】；`signals` 长度不符 → `LengthMismatch`。

错误：`UnsortedBars`、`DuplicateTime`、`MissingQuoteColumns`、`BadPrice`、`LengthMismatch`。
测试（手算字面量）：开盘跳空 100→97.5（`stop_gap`，−2.5%）；盘中穿价（`stop_loss`，`max_adverse`＝0.02）；结构退出后遇跳空；成交 bar 内即触发盘中止损；同根多空冲突跳过；退出当根收盘的入场信号照常成交（结构退出后、盘中止损后各一例）；末根排队入场作废；窗口末未平仓丢弃；`max_adverse` 三种退出各一例；`bars_held` 在开盘退出与盘中止损两种情形的取值；`bid_l` 含 NaN → `BadPrice`（不得静默跳过止损）；同输入重跑完全一致。

### 4.8 `evaluate`
`evaluate(results: Mapping[str, InstrumentResult], universe: Sequence[str], coverage: Coverage, window: Window) -> Report` `[纯]` ⬜

| 目标 | 判定（规格 §5.3）| `gap` |
| :-: | :--- | :--- |
| G1 | `profitable_count ≥ 15`（按 21 个原始标的；常量 `G1_MIN_PROFITABLE = 15`；门禁 A 的 A2 探针底线 `≥11` 另行判定）| `max(0, 15 − 实际)` |
| G2 | 每个标的、`Coverage.years` 里每一年开仓 ≥24 笔（按 `entry_time`）；研究窗口固定 21×6＝126 格，`failed` 或无交易的格计 0 笔、不达标 | 不达标的（标的,年）格数 |
| G3 | 全池每个 `ok` 周开仓 ≥5 笔（同时报 10、15 档）| 不达标周数；无 `ok` 周 → `met=null` |
| G4 | 整个窗口多、空两边都有开仓 | 0/1 |
| G5 | 剔除最强标的后，中位数与几何平均都 >0 | — |

- 最强标的＝单标的几何平均最高，并列取中位数较高者，仍并列取标的代码字典序最小者；**零交易与 `failed` 标的以其池内取值 0 参与这次选择**（与 D8 一致）；**`pool.n_invalid≥1` 时不做这次选择，`strip_best=null`**；剔除后在**同一批剩余标的**上重算两项；标的总数不足 2 个 → `strip_best=null`。
- 风险：`hard_stops = stop_loss + stop_gap`；再比 `max_adverse > 0.005` 的笔数（恰好 0.5% 不算）。每笔最多计一次。
- 周：每个 `entry_time` 归入其 UTC 周；跨周但在窗口内平仓的交易计开仓周一次；零开仓周显示 0。
- **排名不在 `evaluate` 里**：`evaluate` 只产出 `rank_key` 与 `pool.complete`。跨 run 的排序是纯函数 `rank_runs(runs, *, key=None) -> {ordered, excluded}`：输入每个 run 的 `RunRef`、`pool`、`risk`、`frozen`、`retired`；**排除** `pool.complete=false`、已冻结、已退役的 run（并给出原因）；其余按 `rank_key` 降序，仍并列按 `RunRef=(direction, track, run_id)` 字典序升序。排行榜（§4.13）与 `top_runs`（§2.11）都用它。`excluded` 保持**输入顺序**；每项 `reasons` 按 `incomplete, frozen, retired, incomparable` 的固定顺序列出适用的全部原因。
- **排名可比性与零交易标记【v0.2.30，A6】**：可比键 `key = (meta.data_id, meta.vega.engine_version, meta.vega.report_version, constants_digest(meta.constants))`，`constants_digest` 是 `constants` 按**排序键 + 规范化浮点**的稳定哈希。**参考键**默认取「当前环境」的键（当前 manifest 的 `data_id`、当前 `ENGINE_VERSION`、当前 `REPORT_VERSION`、当前常量摘要），由 I/O 层（`runs.current_reference_key()`）提供并经 `evaluate.set_reference_key_provider()` 注入（**L1 纯核心不得读盘**）；调用方可显式传 `key=` 覆盖。与参考键不同的 run 进入 `excluded`，原因 `incomparable`，并用 `differs` 写出**具体哪个字段不同**；缺字段的旧 run 同样按 `incomparable` 处理并说明原因，**不得抛异常**。**同键 run 的排序与基线逐位一致**（`rank_key` 与排序键不得改动）。
- **零交易刷分只标记、不改排序【v0.2.30，A6】**：`pool.n_zero_trade / pool.n_universe > 0.20` 时，该 run 在 `rank_runs` 的结果里带 `thin=true`（`ordered` 与 `excluded` 都带）；**只展示、不排除、不改排序**。可复用纯函数 `evaluate.thin_flag(pool)`（`export.core_metrics` 将来直接取用；`pool.n_zero_trade` 已在 `Report.pool` 中，未改名）。
- `evaluate` 模块里有常量 `G1_MIN_PROFITABLE = 15` 与 `REPORT_VERSION = "2"`（字符串），改指标口径时手动 +1，写入 `RunMeta`。
- **D4 1h `n_bars` 分桶诊断**：纯函数 `inspect_1h_n_bars_buckets(results, bars_1h, *, timeframe_minutes=5) -> dict` 按每笔交易入场信号所见的 1h bar `n_bars`（5m 策略取上一根已收盘 1h bar，60m 策略取该 1h 信号 bar 本身）分桶为 `1-15`、`16-30`、`31-45`、`46-59`、`60`、`unknown` 并汇总 `summary`（`full`/`partial`/`unknown`）与 `partial_share`，用于检查不足整根的 1h bar 是否污染过滤结论。
- 测试：设计稿的例子——3 周开仓 7/2/9 笔→第 2 周缺口 3；21 个标的中盈利 14 个→`met=false, gap=1`；盈利 15 个→`met=true, gap=0`；盈利 15 个且剔除最强后 20 个中盈利 14 个、中位数与几何平均为正（G1 判原始 21 个，G5 判剔除后，两处分别断言）；剔除最强标的后重算；G2 23 vs 24 边界与 `failed` 格归零；周分布 `ge5/ge10/ge15` 统计与零开仓周；零交易标的计 0 且不盈利；某标的 `failed`→`pool.complete=false` 且该 run 不进排名；因子为 0（空单价格翻倍）→ `geomean=−1`；因子为负 → `negative_factor` 并使池几何平均为 null；无 `ok` 周 → G3 `met=null`；最强标的并列取代码字典序最小者；D4 `n_bars` 分桶（5m 滞后对齐、缺口与首小时 `unknown`、60m 直匹配、空交易）。

### 4.9 `runner` ⬜（**编排，不做 I/O 写盘**）
`run(strategy_text, *, split=RESEARCH, instruments=None, registry, _token=None) -> RunResult{strategy, results, report, meta}`

流程：
1. `parse`。读 `_manifest.json`：`state` 必须是 `ready`，否则 `FeaturesBuilding`；记下 `feature_set_id`。**当前 registry 的 `feature_set_id` 必须与已发布 generation 相同**，否则 `FeaturesStale`（v0.2.29）。**已发布 ingest summary 的口径必须是当前的**（`data_id_version=2` 且含 `sha256_1h`），否则 `DataIdOutdated`（v0.2.30，A5.1；提示先 `vega data rehash --yes` 再 `vega features build`）。
2. 对每个标的：用**策略自己周期**（`timeframe_minutes`）的 `store.read_features(..., columns=...)` 按周期投影读取主表（通过 `_collect_strategy_features` 提取主周期所需特征列）；仅当 5m 策略含 `tf:60` 叶子时再投影读取 1h 表所需特征列 → `compile` → **把 bars 与 signals 裁到 `Window` 的 `[start, end)`** → `simulate` → `InstrumentResult`。任一标的的异常只记入该标的 `failed`。
3. `store.coverage`（始终读 5m 层）→ `evaluate`。
4. 再读 `_manifest.json`：`state` 与 `feature_set_id` 须与开始时一致，否则 `FeaturesChanged`（不落盘）。

- **为什么先裁再撮合**：`compile` 在含左侧余量的整帧上算信号（1h 滞后与预热要用），但窗口外的报价不得参与成交或平仓。裁剪之后，窗口内最后一根上排队的入场自然作废、窗口末未平仓自然丢弃（引擎规则 2、7），窗口之前的信号也不会开仓【评审 F01】。
- `meta` 不含 `run_id`（写盘时才分配），含 `features_used`（§2.9）。`parse` 失败、`FeaturesChanged` 直接抛出，不产出部分结果。
- 60m 主周期与 5m+`tf:60` 辅助条件均已开放：按 `strategy.timeframe_minutes` 取主表（缺 1h 表时该标的记为 `failed`，不得静默回退到 5m），`store.coverage` 始终读 5m 层【评审 F11】。
- 测试：3 个小标的 fixture 端到端；其中 1 个缺报价列→该标的 `failed`、其余正常；同输入两次的 `report` 逐字节相同；HOLDOUT 窗口：构造窗口末入场与窗口外跳空，窗口外的报价与信号不产生任何成交；60m 主周期策略取 60m 表（`signal_time = bar_time + 60m`、缺 1h 表隔离为 `failed`）与 5m 主周期含 `tf:60` 辅助条件端到端。

### 4.10 `runs`
- `write_run(direction, track, strategy_text, result, *, parent_run=None, patch_id=None) -> run_id` ⬜；`result.meta.split` 不是 `research` → `WrongSplit`（留出结果只能写进 `holdout/`，不能进 `runs/`）。
- `read_run(...) -> RunData`；`list_runs(direction, track, *, include_retired=False, include_frozen=False)`；`count_runs(direction=None, track=None) -> int`（已完成的 run 数，**含**冻结与退役；`track=None` 数整个方向，`direction=None` 数全部）；`mark_frozen(ref)`、`retire(ref)` 分别写 `FROZEN`、`RETIRED` 标记（仅 `holdout` 调用）⬜
- **排行榜输入【v0.2.30，A6】**：`ranking_inputs(direction, track, *, include_retired=False, include_frozen=False) -> list[dict]` 把已落盘的 run 映射成 `evaluate.rank_runs` 的输入形状（`ref`/`meta`/`pool`/`risk`/`frozen`/`retired`）；`rank_track(direction, track, *, key=None) -> {ordered, excluded}` 是按当前环境排一整条 Track 的入口；`current_reference_key()` 给出**当前环境**的可比键（当前 manifest 的 `data_id` + 当前 `ENGINE_VERSION`/`REPORT_VERSION` + 当前常量摘要），并经 `evaluate.set_reference_key_provider()` 注入纯核心（**L1 不得读盘**）。

目录 `runs/<direction>/<track>/<run_id>/{strategy.yaml, metrics.json, trades.parquet}`：
- `run_id` 为 Track 内递增 `r0001`；**用 `os.mkdir` 抢占**，已存在则取下一个（多进程安全，借自 Lyra 的 `_reserve_batch_stem`）。预留了但没写完的编号会跳号，**不能用"最大编号"代表 run 数**，要数完成的。
- **完成点＝`metrics.json` 出现**：先写 `strategy.yaml`、`trades.parquet`，再把 `{"meta": RunMeta, "report": Report}` 写成 `metrics.json.tmp`，最后 `os.replace` 成 `metrics.json`（同卷原子更名；"最后创建"不等于"写完"）【评审 F13】。没有 `metrics.json` 的目录视为未完成：`list_runs`、`count_runs`、`export` 一律忽略，`doctor` 报告。**写后不可改**【定】。
- 所有读取（`export`、排行榜、`count_runs`）共用同一个"读完成 run"的函数，不各自解析目录。
- 带 `FROZEN` 或 `RETIRED` 标记的 run：`top_runs`、`crossover`、教训来源、`parent_run` 一律排除（§4.11、§4.12）。
- 测试：并发 8 个 `write_run` 得到 8 个不同 id；只有 `.tmp` 没有 `metrics.json` 的目录不被读到；收到 holdout 结果 → `WrongSplit`；`FROZEN`/`RETIRED` 后不出现在 `export`；`count_runs` 不数未完成目录、数冻结与退役的 run，`track=None` 等于各 Track 之和，`direction=None` 等于各方向之和。

### 4.11 `lessons` ⬜
`load(d, t)`；`add(d, t, items) -> list[id]`（`source_run` 须是本 Track 已完成、**未冻结未退役**的 run，否则 `UnknownRun`）；`mark_used(d, t, ids, used_by)`（须为 `open`，否则 `LessonNotOpen`；未知 id → `UnknownLesson`）；`open_top(d, t, n=5)`（`high>medium>low`，同级按 id；**来源 run 已冻结或退役的教训不返回**，它们保持 `open`，只是不再被导出）。
写入用临时文件 + `os.replace`（原子）；**读改写的互斥由 `patch.apply` 的 Track 锁保证**（§4.12），`lessons` 自己不另加锁。测试：`open→used` 且 `used_by` 记录；重复消化被拒；来源 run 冻结后教训不出现在 `open_top`。

### 4.12 `patch`（R2；纯策略配置，严禁内嵌代码）
`export(direction, track, *, max_bytes=40_000) -> Path` ⬜
`apply(patch_path, direction, track) -> ApplySummary` ⬜

**Track 锁**：`apply` 开始时独占创建 `patches/<direction>/<track>/.lock`；已存在 → `TrackBusy`（同一 Track 同时只允许一个 `apply`，否则教训的读改写会丢更新、同一条教训会被两个补丁各消化一次）。正常结束或抛错都释放；进程崩溃留下的锁由 `doctor` 报告，人确认后删除【评审 F14】。

`apply` 的固定顺序（简化版，2026-12-05 定案）：
0. 读文本，剥离 Markdown 围栏。
1. **先归档原文**（剥离前的原文，含围栏）到 `patches/<direction>/<track>/p<NNNN>.yaml`（`NNNN` 用独占创建抢占），**哪怕随后被拒**；写 `p<NNNN>.result.yaml`，`status: received`。
2. **整包校验，不写任何 run/特征/教训**：schema（若出现 `new_features`/`python_code` 等代码字段直接拒收）→ `addresses_lessons` 都存在且为 `open` → `new_lessons.source_run` 存在且未冻结未退役 → `proposals` 1–4 条且名字不重复 → 每条的 `parent_run`（若有）是本 Track 已完成、未冻结未退役的 run → 每条 `parse`。任一失败 → `status: rejected` 与原因，抛 `PatchRejected`（**携带 `patch_id` 与 `reasons`**【v0.2.15：CLI 要据此显示原文归档在哪】），**不产生任何 run**。
   **两层断言**：调用方层——整包校验失败一律收到 `PatchRejected`；归档层——`PatchRejected.reasons` 与 `p<NNNN>.result.yaml` 记录的是同一结构 `[{stage, code, path, message}]`。`stage` 取固定词表（按校验顺序）：`yaml`（加载层：不是 YAML、重复键、锚点、`NaN/Inf`、嵌套过深、文件过大；`code=YamlRejected`）、`schema`（补丁形状：空文件、顶层非映射、`version` 不对、含 `track` 字段、含 `new_features`/`python_code`、未知键）、`lessons`（`UnknownLesson`、`LessonNotOpen`）、`new_lessons`（`UnknownRun`）、`proposals`（条数、重名）、`parent_run`（`UnknownRun`）、`strategy`（`parse` 失败，`code` 取 strategy 错误码）。`code` 取 §7 的错误码；**尚无对应错误码者为 `null`，此时只断言 `stage`**。**整包校验收集全部原因**（不在第一个失败处停止），按校验顺序列出；`yaml`、`schema` 层出错时后续阶段无从进行，在该层终止。
   **`path` 约定**【v0.2.14，独立验证任务 3 后补】：`path` 是**补丁文档**内的 YAML 路径。`schema`：指向出错的键，整体性错误（空文件、顶层非映射）为 `""`；`yaml`：按 §2.3 的约定（相对整份补丁文件）；`lessons`：`addresses_lessons[i]`；`new_lessons`：`new_lessons[i].source_run`；`proposals`：条数不对为 `proposals`，重名指向第二处 `proposals[i].name`；`parent_run`：`proposals[i].parent_run`；`strategy`：`proposals[i].strategy` 加上 `parse` 给出的路径（`parse` 的路径为空则无后缀；`strategy` 写成字符串时，`parse` 的路径是字符串内那份文档的路径，同样加此前缀）。
3. 逐条 proposal：`runner.run` → `runs.write_run(parent_run, patch_id)`；单条运行失败不影响其他条。
4. `lessons.add(new_lessons)`；若至少一条 proposal 成功，`lessons.mark_used(addresses_lessons, used_by=本补丁的 run_id 们)`；全部失败则不翻转。
5. 写 `p<NNNN>.result.yaml` 终态：`applied`（至少一条成功）｜`failed`（没有任何成功的 run）｜`rejected`。**不做 `applying` / `partial` 中间状态与 `doctor` 对它们的恢复项**。

`ApplySummary{patch_id, status, per_proposal:[{name, run_id, status, error, goals_met, pool_geomean, profitable_count}], lessons:{used:[…], added:[…]}, reasons}`：`per_proposal[].status` 为 `ok` 或 `failed`（失败时 `run_id`、`goals_met`、`pool_geomean`、`profitable_count` 为 `null`，`error` 写原因）；`lessons.used` 是本次被翻转为 `used` 的教训 id，`lessons.added` 是新增教训的 id；`reasons` 是 `PatchRejected` 的原因列表（仅 `rejected` 时非空，结构见上）。
测试：冷启动 `export`（空 `runs/`）；`export` 在预算内且含最小合法 patch 骨架；非法一条（含试图在 `patch.yaml` 嵌 `new_features`/`python_code`）→ 整包拒收且 `runs/` 无变化但 `patches/` 有原文归档；`parent_run` 指向已冻结的 run → 拒收；同一 Track 两个 `apply` 同时开始 → 一个 `TrackBusy`；`open→used` 在 `apply` 后翻转。

### 4.13 `loop` ⬜（R4′：单 Track 顺序循环）
```
class LLMClient(Protocol):  complete(prompt: str) -> LLMReply{text: str, cost: float}
loop.run(direction, track, iters, max_cost, llm: LLMClient) -> LoopSummary
```
- **单 Track 顺序执行**（无并发 worker、无全局 `barrier`、无成本预扣锁）：`export` → `llm.complete(export 文本)` → `apply`。**发给模型的就是 `export` 文件本身**：固定指令（`prompts/patch_instructions.md`，只讲格式与规则、不含数据）已由 `export` 嵌入 `instructions` 字段，`loop` 不再另行拼接，所以 Web 手工路径与自动循环收到完全相同的输入【独立评审 prompt_3 后补】。
- `PatchRejected` 时把拒收原因附在下一次提示里重试，≤2 次（工程手册 §9）。**`max_cost` 用进程内累计计数控制**（软上限），超出 → `CostCapReached` 并停止。
- `llm` 先接 **Google AI API Key（Gemini）** 适配器（保留 `LLMClient` 协议以便后续扩展其他提供商）。
- 排行榜：用 `:memory:` DuckDB 扫 `runs/`，只含完整（`pool.complete`）、未冻结、未退役的 run，按 `rank_runs`（§4.8）排序（只读命令）。
- 测试：注入假 `LLMClient`（脚本化返回合法/非法补丁）；超成本即停；**假模型试图要求读留出数据，被拦截**。**真实 LLM 适配器是单独的薄模块，不在 R0–R2。**

### 4.14 `holdout` ⬜（**R5 推迟**；当前仅保留研究读取隔离）
> **状态（2026-12-05）**：R5 留出验证从当前路线图推迟，另行安排。现阶段仅保留 R0 已落地的隔离防线：`store` 研究读取永远 `< 2026-01-01`、`HOLDOUT` 无令牌即抛 `HoldoutLocked`、`runs.write_run` 拒收非研究结果。以下设计留作未来 R5 参考：
**状态机**：`frozen → opened → sealed`｜`aborted`。**一个留出窗口只供一个冻结批次使用一次**（规格 §5.3：已测候选永久退出迭代，后续新增候选须用新的留出窗口）。现在只有一个窗口（2026-01-01 至数据末尾，D5）：验证过一批之后，要等新数据到来才有下一个窗口。

- `freeze(candidates: list[RunRef], note, *, confirmed_structure) -> manifest_id`
  - 每个候选须：`goals_all_met`、`pool.complete`、`meta.split=research`、未冻结未退役，否则 `NotEligible`。
  - `confirmed_structure=True` 表示**人已核对每条候选的 `hypothesis` 与 `exit` 条件相对应**（程序只能验证语法与引用），否则 `NotConfirmed`。
  - 登记窗口：在 `holdout/windows.yaml` 登记 `[start, end)`（按数据覆盖锁定 UTC 起止，D5）；与已登记窗口有重叠 → `WindowConsumed`。
  - 写 `holdout/manifest_<id>.yaml`：窗口、目标标的池、策略原文、`features_used` 定义摘要、`feature_set_id`、`engine_version`、`report_version`、**`data_sha`**（冻结时 5m/1h/特征各文件的内容哈希）、成本口径、**冻结时的 `trials`**（全部 run 总数及所涉各方向、各 Track 的 run 数；候选可能来自不同方向）、**已知旧版使用记录**（Nova 曾用 2026-01-01 至 10-23）、`confirmed_structure`【评审 F04】。
  - 给每个候选 run 写 `FROZEN` 标记：此后它不再出现在 `top_runs`、`crossover`、教训来源与 `parent_run` 里（规格 §6.2 要求排除已冻结候选）。
- `verify(manifest_id) -> Path`（只能一次）
  1. 逐项比对当前 `data_sha`、`feature_set_id`、`features_used`、`engine_version`、`report_version` 与清单，任一不同 → `FrozenMismatch`。此时尚未读取留出行，窗口**不**被消耗；
  2. `os.mkdir holdout/open_<id>`（原子）：已存在 → `AlreadyOpened`；**创建即消耗窗口**，此后无论成败都不可重来；
  3. 签发 `_token`（绑定该清单的窗口与标的池，单次使用），调 `runner.run(split=HOLDOUT)`，成交只发生在 `[start, end)` 内（§4.9）；
  4. 写 `holdout/sealed_<id>.json`（临时文件 + `os.replace`），对所有候选 `runs.retire`；
  5. 第 2 步之后崩溃：状态为 `aborted`，窗口已消耗，`doctor` 报告，**不自动重试**，由人决定【评审 F03】。
- 隔离**四层**：①`store` 无 token 即 `HoldoutLocked`，且 token 绑定窗口与标的池；②`tests/test_imports.py` 用 AST 断言 `loop`、`patch`（含 export）、`runner` **不 import `holdout`**；③研究用的 catalog 视图只含研究行，封存报告放在 `holdout/`，不在 `runs/` 与 `exports/` 下；④`runs.write_run` 拒收 `split≠research`（`WrongSplit`）。
- **机器拦不住的两点，靠人守约**【评审 F28】：(a) 读过封存报告之后，不得把其中的数字写进任何教训、补丁或策略说明，也不得用同一窗口再筛选候选；(b) 已退役策略被改名后重新提交，机器无法识别（刻意不做策略哈希），只能靠 `parent_run`、教训、`crossover` 的引用被拒来拦住"带回迭代"的常规路径。封存报告里要写明已知的旧版使用范围。
- 测试：规格 §8-6 全部四种拦截；同一窗口第二次 `freeze` → `WindowConsumed`；两个进程同时 `verify` → 一个成功、一个 `AlreadyOpened`；冻结后改动数据或特征 → `FrozenMismatch` 且窗口未消耗；第 2 步之后抛异常 → `aborted` 且窗口已消耗；窗口外的报价与信号不产生成交；`FROZEN` 的 run 不出现在 `export`、`crossover`、教训来源与 `parent_run`。

### 4.15 CLI（薄壳，只做参数→接口调用，不放业务逻辑）
R1 最小 CLI：`vega init|doctor` · `vega data pull|ingest|audit` · `vega features build` · `vega run <strategy.yaml> [--save <direction>/<track>]`。**v0.2.30 增**：`vega data rehash [--yes]`（迁移 ingest summary 到当前 `data_id` 口径；**不带 `--yes` 只打印计划、不写盘**，带 `--yes` 才写并提示「所有现有 generation 将变为 stale，需重建」）· `vega features list`（列出注册特征及其 `warmup_bars` 与 `converge_bars`）。后续阶段扩展：`vega features add|disable` · `vega backup|restore`（R3 前置）· `vega patch export|apply`（R2）· `vega loop`（R4′）· `vega holdout freeze|verify`（R5 推迟）。
`doctor` 检查：Python 3.12、TA-Lib、DuckDB 时区、OCI 数据 PAR 与备份 PAR 存在性及有效期（2040 过期，只报告有无不打印值）、LLM API Key（R4′）、**每层特征的标的是否齐全**（借自 Lyra #137）、`audit` 的数据体检、未完成的 run 目录、残留的锁文件、`aborted` 的留出批次（不再检查停在 `applying` 的补丁）。

---

## 5. 依赖关系与禁令

```
L0  errors, config
L1  纯核心：schema(parse), compiler, engine, evaluate      只许 import L0
L2  I/O：    data, oanda, catalog, store, indicators, features, runs, lessons
L3  编排：   runner(L1+store), patch(runner, runs, lessons, features), loop(patch, llm)
L4  holdout(runner, store, runs)
L5  cli
```
**禁止项（`tests/test_imports.py` 用 AST 强制）**
1. L1 不得 import L2/L3/L4。
2. `patch`、`loop`、`runner` 不得 import `holdout`。
3. 行情文件的读口：研究阶段只有 `store`。`features.build_all` 与 `data.audit` 属准备阶段，经 `store.read_*(split=PREP)` 读全期，其结果**只落盘或只出诊断，不返回给研究侧调用者**；`Split.PREP` 只允许这两处引用（AST 白名单），**字符串常量 `"prep"`/`"PREP"` 同样只允许出现在 `store`/`features`/`data` 三个模块**（防止绕过哨兵令牌）。只有 `data`、`features` 写 `data/`。
4. 只有 `runs` 写 `runs/`；只有 `holdout` 写 `holdout/`。

### 5.1 命名
模块名即文件名（`src/vega/<模块>.py`），本文件里的 `data`、`catalog`、`store`、`features`、`schema`、`compiler`、`engine`、`evaluate`、`runner`、`runs`、`lessons`、`patch`、`loop`、`llm`、`holdout`、`cli`、`config`、`errors` 都是这个意思；`schema` 放策略解析（`parse`），`compiler` 放 `compile`。不再维护文件清单，需要时看 `ls src/vega`；文件是否该合并，用删除测试判断（工程手册 §4）。

---

## 6. 切片与接口（R0–R5，对应产品手册 §7）

| 切片 | 要实现的接口 | 验收 |
| :--- | :--- | :--- |
| **R0 走通骨架** | `data`（1 标的 ingest）、`store`（研究读）、`features.compute_table/build_all`（2 个内置特征）、`schema.parse`、`compiler.compile`（无 `tf:60`）、`engine`、`evaluate`（单标的）、`runner.run`、`runs.write_run` | EUR_USD 一个月 × 1 条手写策略，成交与手算逐笔一致；两个内置特征的前缀不变性测试通过；跳空、结构退出、冲突入场、退出当根重入等边界由 §4.7 的合成 fixture 覆盖 |
| **R1 全量与评估 / Step 2 宽表** | **R1-0** G1=15 与文档同步；**R1-1** 21 标的 `ingest`/`audit`/`pull`；**R1-2** 开放 60m 主周期、`store.coverage` 边界隔离与 `store.list_instruments` 优化（✅）；**R1-3** `evaluate` 全目标与 D4 分桶检查（✅）；**R1-4** 内置基础指标库（`EMA/SMA/RSI/ATR/ADX × [6,12,24,60,120]`，25 列 ✅）；**R1-5** `store.read_features(..., columns=None)`（✅）；**R1-6** 最小 CLI（✅）；**R1-7** 1 品种 × 1 月 × 3 策略真实 Bid/Ask 逐笔手算对拍 + 21 标的性能基线（✅，**先于门禁 A**） | 规格 §8 的 1、3、7；报告可复现；`PROGRESS.md` 更新。完成后过**门禁 A**（`probe/a2`：≥11/21 盈利且全池几何平均 > 0）；**Step 2** 自适应多进程建库 + 121 列宽表（✅，真机 `g0004`；v0.2.28 起 TA-Lib 自省通用分派器 + 16 列**同周期（快慢周期/ATR 归一化）结构特征，当前 121+ 列无任何一列跨周期**） |
| **R2 单 Track 手动闭环** | `runs`、`lessons`、`patch.export`（无 `crossover`）、`patch.apply`（简化三态 `applied\|rejected\|failed`，严禁代码字段）；定稿 `prompts/patch_instructions.md` | 规格 §8 的 4（冷启动）、5；完成后过**门禁 B** |
| **R3 按需特征（前置门禁 C）** | **前置门禁 C** OCI 最小备份/恢复（D17）；独立 AI 工作流生成 `.py` + `features.admit` 沙箱与 AST（含禁 numpy 文件读写）+ `build_all`（`keep_generations=2`） | 临时目录删除恢复一致性演练；规格 §8 的 2 |
| **R4′ 单 Track 自动 loop** | **前置 P2 探针**；`LLMClient`（先接 Gemini）；单 Track 顺序 `loop.run`；只读排行榜 | P2 通过且带教训优于不带；成本可控 |
| **R5 留出验证（推迟）** | `holdout.freeze/verify`、`store` 的 HOLDOUT（暂缓，仅保留研究读取隔离）| 规格 §8 的 6 |

R0 的链路：`data.ingest(EUR_USD) → features.build_all(2 个特征) → runner.run(1 个标的, 1 条手写策略)`，内部走 `store → parse → compile → simulate → evaluate`。

---

## 7. 错误约定
可预期错误都是 `VegaError` 的子类，带**稳定的错误码**与打码后的消息；不吞异常、不回退到近似值。

| 模块 | 错误 |
| :--- | :--- |
| data | `MissingColumns` `PARExpired` `CorruptRow` `DataIdOutdated` |
| store | `HoldoutLocked` `PrepLocked` `NoData` |
| features | `AdmitRejected(reason)` `BuildBusy` `FeaturesBuilding` `FeaturesChanged` `FeaturesStale` `PartialBuild` `DuplicateFeature` `UnsupportedTimeframe` `FeatureSourceUnsupported` |
| strategy | `YamlRejected` `UnknownKey` `ForbiddenField` `UnknownFeature` `MissingExit` `OrphanExit` `MissingHypothesis` `UnitMismatch` `BadOp` `Missing1h` |
| engine | `UnsortedBars` `DuplicateTime` `MissingQuoteColumns` `BadPrice` `LengthMismatch` `BadSignal` |
| runs / lessons | `UnknownRun` `UnknownLesson` `LessonNotOpen` `WrongSplit` |
| patch / loop | `PatchRejected(patch_id, reasons)` `TrackBusy` `BuildFailed` `CostCapReached` `ExportTooLarge` |
| holdout | `NotEligible` `NotConfirmed` `WindowConsumed` `FrozenMismatch` `AlreadyOpened` |
| config | `RealHomeInTests` |

**触发条件（补登记的三个码，与 `src/vega/errors.py` 一致）**【v0.2.30】：

| 错误码 | 归属模块 | 触发条件 |
| :--- | :--- | :--- |
| `BadSignal` | `engine` | `Signals` 的四个布尔数组里出现非 `bool` dtype（构造期即拒，`simulate` 内保留第二道校验）。原因：`bool(NaN)` 是 `True`，非 bool 数组会把"未知信号"悄悄变成真入场 |
| `UnsupportedTimeframe` | `features` | `features.build_all(tfs=...)` 规范化后不等于 `(5, 60)`（只支持 5m/1h 两张独立表） |
| `FeatureSourceUnsupported` | `features` | 注册表里出现尚未实现的 `source`（如 `source: python`，属 R3）；**在取构建锁之前**即中止，不留半建 generation |
| `DataIdOutdated` | `data` / `runner` | 已发布的 ingest summary 口径过期（`data_id_version < 2`、缺 `sha256_1h`）：`run` 抛此错并提示先 `vega data rehash --yes` 再 `vega features build`；`audit` 记 `data_id_outdated` 原因。**不得静默通过**（A5.1） |

## 8. 测试约定
- 每个纯函数接口至少一个**手算字面量**测试；每个 I/O 接口至少一个小 fixture 往返测试；端到端只做冒烟。详见工程手册 §6。
- 测试**不得**读写真实 `~/.vega`（§3 的 `RealHomeInTests` 强制）。
- 规格 §8 的 7 条验收 ↔ 接口：①撮合 ↔ `engine`；②防未来 ↔ `features.admit`；③跨周期 ↔ `compile`；④只读并发与冷启动 ↔ `catalog`、`patch.export`；⑤闭环冒烟 ↔ `loop`（假模型）；⑥留出隔离 ↔ `store`、`holdout`；⑦冲突/回撤/窗口边界 ↔ `engine`、`evaluate`。

---

## 9. 待定项

> 划线的已定。**阻塞 R0 的待定项已清零**，下面未划线的都不阻塞 R0（"阻塞"列写的是最晚哪个切片之前要定）。回复"按建议"即采用其默认。

| # | 问题 | 建议 | 阻塞 |
| :-: | :--- | :--- | :-: |
| ~~D1~~ | 规格没有定义条件语法 | **已定（2026-11-30）**：比较（含列对列）+ `all/any/not`；不做 `held_for/within/after_event`，时间逻辑用自定义特征表达。已写入规格 §5.1 | — |
| ~~D2~~ | NaN 语义 | **已定（2026-11-30）**：Kleene 三值（§2.4），不是"NaN→False 再取反" | — |
| ~~D3~~ | 1h 滞后 | **规格已定**（§5.1、§8-3）；实现见 §4.6，评审后补了缺口与整点边界的字面量测试 | — |
| ~~D4~~ | 不足整根的 bar（EUR_USD：5m 占 3.9%，1h 占 13.5%）| **已定（2026-12-04）**：按默认建议保留，用 `n_bars` 标注；R1 时按 `n_bars` 分桶看 1h 过滤是否被污染 | — |
| D5 | 留出集实际只有 1/1–10/23 | 冻结时按数据锁定起止并写明 | R5 |
| ~~D6~~ | `volume` 看起来是报价更新次数 | **已定（2026-12-04）**：按默认建议，只作"相对活跃度"类特征，不当成交量 | — |
| ~~D7~~ | 规格没写：①本 bar 内刚平仓，该 bar 收盘的入场信号算不算；②数据最后一根上排队的入场怎么办 | **已定（2026-11-30）**：①选 A，照常有效，下一根开盘成交（Lyra 是 B）；②作废。均已写入规格 §5.2 | — |
| ~~D8~~ | 零交易 / 失败标的在池统计里怎么算 | **已定（2026-11-30）**：都按 0 计，状态照实标记；数据 2020–2025 已验证完整，故无 `no_data` 状态 | — |
| ~~D9~~ | 谁写教训（规格 §6.2 步骤 5 说"提炼教训"）| **已定（2026-12-04）**：先按默认建议——AI 在 `patch.yaml` 的 `new_lessons` 里写，必须引用本 Track 已有（未冻结未退役）的 `source_run`；系统在 `export` 里附机械统计与定位证据，不自动生成教训（R2 结合真实数据再复核）| — |
| ~~D10~~ | 规格 §5.1 仍列有 `execution` 块，但止损是常量、成本为零 | **已定（2026-11-30）**：删去，策略里出现即 `ForbiddenField`。已改规格 §5.1 | — |
| ~~D11~~ | `compute(o,h,l,c,v)` 读不到时间，写不了时段类特征（Lyra 有 `utc_hour`）| **已定（2026-12-04）**：按默认建议暂缓；出现明确需要时段的候选时，再内置 `utc_hour`、`utc_dow`，不改签名 | — |
| ~~D12~~ | 条件能否直接引用价格（如 `close < range_low_24`）| **已定（2026-11-30）**：所有特征与条件都基于 mid，可用 `open/high/low/close`；买入一律 ask、卖出一律 bid（§4.7）| — |
| ~~D13~~ | "行情不足"的周怎么定 | **已定（2026-12-04）**：先按默认建议——基准＝非边缘周池内 5m bar 总数的中位数（零报价周计入），严格低于 60% → `thin_quotes`（R1/R2 结合真实数据再复核）| — |
| ~~D14~~ | 设计稿的"行情依赖检查"需要预先定义的市场状态，规格里没有 | **已定（2026-12-04）**：先按默认建议不做；有了状态定义再加 | — |
| ~~D15~~ | 规格 §7 的 `vega run --split`（"研究集内的分段"）没定义取值，且与 `Split`（research/holdout）重名 | **已定（2026-11-30）**：删除这个功能，规格 §7 已改；`vega run` 始终跑完整研究窗口。`Window` 只在内部使用，起止由 research/holdout 决定。若将来要加子窗口：不得保存到 `runs/`，不得用于冻结 | — |
| ~~D17~~ | 规格 §1.1 的 OCI 备份范围与实施时机 | **已定（2026-12-05，R3 前置门禁 C）**：备份范围 `alpha/`、`features/custom_*.yaml`、`runs/`、`lessons/`、`patches/`、未来 `holdout/`（`exports/` 可选；特征缓存与 `config.yml` 不备份）。OCI 桶无对象版本控制、可写 PAR 2040 年过期：采用只增不覆盖（对象名带时间戳 + `sha256` 清单）；`doctor` 检查 PAR 存在性与有效期。恢复顺序：`alpha/` 与自定义索引 → `runs/`、`lessons/`、`patches/` → 最后 `build_all` | — |
| ~~D18~~ | **信号无状态，出场条件不能引用本笔交易的入场价或入场时的边界**（§2.4）。例：突破入场后，`close < range_low_24` 比较的是此刻滚动窗口的下沿，不是入场时的突破位 | **已定（2026-12-04）**：首版（R0–R1）接受该限制，保持 `compile` 无状态与极简引擎（可用事件锚定特征近似）；**事件锚定特征"首个事件前的前导 `NaN`"按登记在案的退化点豁免**（§4.5 `admit`：预热之后须有限，或为登记在案的退化点 `NaN`）；若 R2 实际策略频繁需要"相对入场价/入场边界"退出，再专门升级引擎 | — |
| ~~D16~~ | 规格 §2.1 的目录树过时（缺 `patches/`、`holdout/`，`src/` 清单与实际不一致）| **已定（2026-11-30）**：删除目录树与 `src/` 清单，换成五条存储约束（规格 §2.1 已改）；布局以 `config.py` 的路径定义为准 | — |

---

## 10. 变更记录（新的在上）

**v0.2.30（2026-12-12，审计整改第二轮：文档口径修正、身份与版本绑定、排名可比性、收敛长度元数据）**：§2.3 修正 `vol_ratio` 退化与 `ratio_pos` 零分母的旧口径（**改为 NaN（未知）**，与 §4.5 一致；历史变更记录保留原文并加注）、§6 验收矩阵的「16 列跨尺度归一化」改为「**同周期（快慢周期/ATR 归一化）结构特征，当前 121+ 列无任何一列跨周期**」、§4.5 `admit` 门禁③改为「**预热之后有限，或为登记在案的退化点 NaN**」并同步 §9 D18（事件锚定特征首个事件前的前导 NaN 豁免）、§2.4 删除对已被决策 12 删除的 `new_features` 的引用；**§7 补登记 `BadSignal`/`UnsupportedTimeframe`/`FeatureSourceUnsupported`/`DataIdOutdated`（含触发条件与归属模块）**；**§2.9 身份与版本绑定（A5.1 + A5.2）**：`data_id` 纳入 1h 层摘要（`DATA_ID_VERSION` 1 → **2**）、`feature_set_id` 纳入依赖版本摘要（显式 `FEATURE_CALC_VERSION` + `talib`/`numpy` 版本）与**该特征真正依赖的私有 helper 源码摘要**（**不得**哈希整个 `features.py`）；**§4.2 新增 `data.rehash`（`vega data rehash --yes`，迁移旧 summary，输出提示「所有现有 generation 将变为 stale，需重建」）与 `audit` 的 `manifest_mismatch:1h`/`data_id_outdated` 硬条件**；**§4.8 排名可比性（A6）**：可比键 `(data_id, engine_version, report_version, constants_digest)`、不同键进 `excluded`（原因 `incomparable` + `differs`）、参考键由 I/O 层经 `evaluate.set_reference_key_provider()` 注入（**L1 纯核心不读盘**）、零交易 >20% 标 `thin`（**只展示不改排序**）；**§4.5/§4.10/§4.15 新增 `converge_bars` 元数据（A9-lite）**（`FeatureSpec` 新字段、`scripts/measure_converge_bars.py`、`vega features list`、提示词警示；**只记录，不做数据层预热、不改评估窗口**）；§2.3 恒真恒假扫描改**按（特征族 × 算子 × 价格别名）聚合**、白名单**理由必填**、`vega doctor` 必须报出「N file(s) could not be checked」；§4.15 CLI 增 `vega data rehash` 与 `vega features list`；§4.7 `engine.Signals` **构造期**拒绝非 bool 数组（`simulate` 内保留第二道校验）；`config/config_example.yml` 显式写出 `features.keep_generations: 2`；新增 `scripts/bench_parquet_encoding.py`（编码对照，**不得据此声称真机已提速**）。**全部 133 个特征列的数值与上一提交逐位一致（5 万根随机游走逐列比对，差异为空）**。

**v0.2.29（2026-12-11，审计整改第一批：撮合性能、构建与开跑门禁、文档口径修正）**：§0 撮合循环耗时按实测改写（525k 根 0.80s，原 4.52s）；§2.3 单位图例修正 **WILLR 超买 −20 / 超卖 −80**（原误写"经典超卖线 −20"）、`vol_regime` 改为 **ATR 短/长比**（原误写成交量比）、`ratio_pos` 区分 `bb_pctb_*`（可越界）与 `donchian_pos_*`（恒在 [0,1]）、`vol_ratio` 区分正常中性 `1.0` 与退化默认 `0.0`（**v0.2.29/v0.2.30 起改为 `NaN`（未知），此处为历史表述**）；§4.5 把"跨尺度归一化"改为"同周期快慢尺度/ATR 归一化"并声明**当前 121 列无一列跨周期**，别名匹配由子串改为**精确匹配**（`OUTPUT_ALIASES`）；§4.5 `build_all` 增三项前置门禁（`tfs` 必须为 `(5,60)`、`source: python` 取锁前即 `FeatureSourceUnsupported`、锁 PID 失效自动接管 + 残留 generation 清理）；§4.5/§4.11 `runner` 开跑前比对 registry 与已发布 generation 的 `feature_set_id`（否则 `FeaturesStale`）；新增错误码 `BadSignal`、`UnsupportedTimeframe`、`FeatureSourceUnsupported`；`engine.Signals` 拒绝非 bool 数组（`bool(NaN)==True` 会把未知信号变成真入场）；**§4.5 增"一次 run 只读一个 generation"与"D4 残缺 bar 写入 meta"**（`runner` pin 住 generation 目录；`inspect_1h_n_bars_buckets` 接入 `meta.d4_n_bars_buckets`）；**§4.5 退化口径改为 NaN**（`willr_12`/`stoch_*`/`mfi_*`/`cci_*` 在平坦窗口不再给相反极性，ATR 归一化列在平坦段不再爆到 1e101 量级；`RSI/ADX/DI` 冻结陈旧值记为已知限制）；**内置特征集由 121 列增至 133 列**（新增 `donchian_high/low_prev_*`）；§2.3 增**常量值域门禁**（`osc100`/`osc100_neg`/`vol_ratio`/`vol_regime`/`band_width`）与 `price_delta` 对常量 `0` 的放行；§2.3 增**死叶可见化**（`compile` 的逐叶触发率 → `meta.signal_diagnostics`，`compiler.scan_constant_features` 恒真/恒假扫描 → `vega doctor` 的 `constant_leaves` 检查项）。

**v0.2.28（2026-12-10，TA-Lib 自省通用分派器与 16 列同周期快慢尺度/ATR 归一化结构特征）**：§2.3 单位图例补 `atr_dist`（以 ATR 为单位，1.0 = 1 个 ATR）与 `vol_regime`（**ATR 短/长比**，中性 1.0；v0.2.29 更正原误写的"成交量比"），并给出每个 unit 的数值尺度（`osc100_neg` 为 −100–0、`pct` 为百分点、`band_width` 为 0–0.05 带宽比等），写阈值前须核对尺度；§2.9 明确 `feature_set_id` 对 **Vega 自算特征额外哈希实现源码**（纯 TA-Lib 特征仍只哈希参数），改动 `DIST_EMA` 等实现必然改变该 id，不会同 id 异值（D-H2）；§4.5 记录 TA-Lib 自省通用分派器（`talib.abstract.Function` 自省 `input_names`/`output_names`，仅 6 个 Vega 自算函数保留独立实现）与 121 列内置特征集、新增 16 列的定义与退化零分母中性值（**v0.2.29/v0.2.30 起退化值一律改为 `NaN`（未知），此处为历史表述**）；§6 验收矩阵同步列数。重构**不改变任何已发布特征列数值**（与 `g0003` 逐位一致，max|Δ|=0.0）。

**v0.2.27（2026-12-10，宽表量纲拆分与 worker 资源护栏）**：§2.3 单位图例拆出 `osc100_neg`（WILLR）、`band_width`、`vol_ratio`、`ratio_pos`，移除粗粒度 `ratio`，并明确跨 unit 比较即 `UnitMismatch`；§4.5 记录 STOCH 输出为 `slowK/slowD`、`build_all` 的 `spawn` 入口需 `if __name__ == "__main__":` 保护、worker 数按 CPU 亲和性与 `MemAvailable` 双封顶，并删除不存在的 `nan_when` 引用，如实描述零分母中性值（`ratio_pos=0.5`，其余 `0.0`；**v0.2.29/v0.2.30 起退化值一律改为 `NaN`（未知），此处为历史表述**）。

**v0.2.26（2026-12-10，Step 2 宽表与自适应多进程建库）**：§2.3 补齐内置特征 unit 全集与量纲规则；§4.4 `store.read_bars`/`_read_layer_parquet` 增加 `threads`/`memory_limit` 可选连接参数并透传 `open_catalog`；§4.5 `build_all` 改为 `spawn` 上下文 `ProcessPoolExecutor`，worker 数 `min(os.cpu_count() or 4, duckdb.threads)`、每 worker 独占 `threads=1, memory_limit="1GB"`，异常回滚语义不变；内置特征扩至 105 列（原 25 列定义不变，新增 11 个家族共 80 列）；实测 `g0002`/`feature_set_id=6beab2934725`，5m 与 1h 各 105 特征列（含报价列共 120 列），建库 105.64s、峰值 RSS 1.09 GiB、8.5G 磁盘，21 标的宽表策略 `runner.run()` 77.73s / 626 MiB，`vega doctor` 全绿。

**v0.2.25（2026-12-09，R1 红队加固收尾）**：§3 补充 `duckdb.memory_limit` 格式校验、`open_catalog` 配置透传/无配置回退与 `features.keep_generations ∈ {1, 2}`；§4.2 `ingest` 发布失败标记 `_ingest_incomplete.json` 与零匹配（含空列表）抛 `NoData`，`audit` 增加 `manifest_mismatch:5m` 硬条件；§4.3 `open_catalog` 资源参数改为 `None` 默认；§4.5 `build_all` 在 manifest 缺失/不完整时拒绝重建；`doctor` 增加 `ingest_manifest` 检查并在坏配置下仍打印完整检查表。

**v0.2.24（2026-12-08，R1-7 切片同步）**：完成 21 品种真实 25 列特征建库（`71.39s`、`2.6G`）、`vega doctor` 全绿体检、21 标的完整研究窗口 `runner.run()` 基线（`93.232s`、峰值 RSS `544.01 MiB`）与 D4 `n_bars` 分桶检查；完成 `EUR_USD` 2020-03 单月真实 Bid/Ask × 3 条风格策略逐笔对拍（293 + 54 + 7 笔 100% 一致）并固化离线 golden test `tests/test_r1_p1_golden.py`；§6 标为 R1-7 ✅。

**v0.2.23（2026-12-08，R1-6 切片同步）**：新增 `src/vega/cli.py` 与 `src/vega/__main__.py`，并在 `pyproject.toml` 注册 `[project.scripts] vega = "vega.cli:main"`；实现最小 CLI 薄壳 `init` / `doctor` / `data pull|ingest|audit` / `features build` / `run [--save <direction>/<track>]`（不含 `patch`/`loop`/`holdout`，`doctor` 只报 PAR 有无且不检查 `applying` 补丁）；§6 标为 R1-6 ✅。

**v0.2.22（2026-12-08，R1-5 切片同步）**：§4.4 明确 `store.read_features(..., columns=None)` 在 DuckDB 视图路径与直读 Parquet 路径均支持列投影（`time` + 必要报价列 + 去重保序请求列，缺失列抛 `MissingColumns`）；§4.9 `runner` 接入按周期列投影（主周期与 `tf:60` 辅助表分别投影）；§6 标为 R1-5 ✅。

**v0.2.21（2026-12-08，R1-4 切片同步）**：`features/builtin_talib.yaml` 补齐 `EMA / SMA / RSI / ATR / ADX × [6, 12, 24, 60, 120]` 共 25 列内置基础指标；§2.3 明确 `price_delta`（如 `atr_*`）同属量纲相关 unit、只许同 unit `ref` 比较且禁止与常量比较（`schema.parse` 同步拦截为 `UnitMismatch`）；§6 标为 R1-4 ✅。

**v0.2.20（2026-12-08，R1-3 切片同步）**：§4.8/§6 补全 `evaluate` 全目标与周分布 `ge5/ge10/ge15` 边界回归测试，并新增 D4 纯函数诊断 `inspect_1h_n_bars_buckets(results, bars_1h, *, timeframe_minutes=5)`（按 1h `n_bars` 分桶检查 `full` vs `partial` 过滤污染，不改 `Report` 既有字段与 `REPORT_VERSION`）。

**v0.2.19（2026-12-08，R1-2 切片同步）**：§4.9/§6 移除“60m 策略抛 `NotImplementedError`”的旧描述，开放 60m 主周期与 5m+`tf:60` 辅助条件端到端执行（缺 1h 表隔离为 `failed`、`coverage` 仍读 5m 层）；同步 `store.coverage` 拒绝 non-research split 并裁剪窗口至 `[RESEARCH_START, RESEARCH_END)`，以及 `store.list_instruments(RESEARCH)` 基于 `_ingest_manifest.json` / `LIMIT 1` 优化。

**v0.2.18（2026-12-05，按 `VEGA_ROADMAP_SUPPLEMENT.md` R1-0 同步）**：§2.8/§2.11/§4.8 将正式 G1 门槛从 11 改为 15（常量 `G1_MIN_PROFITABLE = 15`，`REPORT_VERSION` 升为 `"2"`；门禁 A 的 A2 探针底线保留 `≥11/21`）；§2.12/§4.12 严禁 `patch.yaml` 内嵌 Python 代码，简化 `patch` 状态为 `applied|rejected|failed` 且 R2 不做 `crossover`；§4.4 `store.read_features` 增加 `columns` 列投影参数；§4.5 明确独立 `.py` 生成工作流、AST 禁 `numpy` 文件读写、子进程沙箱与 `keep_generations=2`；§4.13 `loop` 改为 R4′ 单 Track 顺序执行（先接 Gemini）；§4.14 `holdout` 标为推迟；§4.15/§6/§9(D17) 同步 R1–R4′ 切片与 OCI 只增不覆盖最小备份/恢复设计。

**v0.2.17（R0-H 加固切片，Stage 0）**：§2.1 时间列精度改为 `datetime64[us, UTC]`（D-H4）；§2.9 `data_id` 改为内容摘要并新增 `meta.vega.data_id_version`、`meta.env`（关键依赖版本）与 `meta.vega.git_dirty`；§4.2 `clean_1m` 新增 `bad_ohlc` 规则（D-H5）与 `is_complete`/`volume` 严格校验，`ingest` 原子写 `data/_ingest_manifest.json`（D-H2）；§4.3 `refresh_views` 显式接收 `research_end`（不再在 `catalog` 里硬编码研究边界）；§4.4 `store.manifest` 改读 `_ingest_manifest.json` 并明确 PREP 哨兵令牌守卫与 `PrepLocked`（D-H3）；§4.5 `build_all` 改为 generation 指针发布协议（D-H1）、manifest 字段为 `generation_id`/`source_data_id`/`feature_set_id`/`state`，并调整 `FeaturesBuilding` 语义；§5 AST 白名单补充拦截字符串常量 `"prep"`/`"PREP"`；§7 错误表补充 `FeaturesStale`、`PartialBuild`、`PrepLocked`。

**v0.2.16（2026-12-04，本机交接与需求对齐后）**：新增 §0.1 记录当前 Linux 空仓库起点、合成/真实数据双轨验证、GitHub 仅存代码与内置特征而 OCI PAR 备份数据/自定义特征代码/策略（排除可本地复算的特征缓存）、首轮研究优先趋势突破；更新 §3 与 §4.5 体现自定义特征仓库外存放；§4.2/§4.3/§7 清零原工作区 ✅ 状态；§9 拍板 D4、D6、D9、D11、D13、D14、D18，并更新 D17 存储边界与待定时机。

**v0.2.15（2026-12-01，独立复算任务 4 样例后）**：§2.8 序列化细则补三条——`failed` 标的的 `geomean_note=null`、零开仓周的 `top_instrument_share=null`、`goals[].description` 的五个固定字面量；§4.12/§7 `PatchRejected` 携带 `patch_id`。均为复算中发现接口没写、各实现会读成不同东西的地方【建议，可否决】。

**v0.2.14（2026-12-01，独立验证任务 3 后）**：§2.12 明确 `new_features` **逐个**都必须被使用；新增 `new_features` 字段规则（`name` 正则、`category`、`timeframe`、`kind`、`unit` 取已注册 unit 且与 `kind` 对应、`warmup_bars`）【建议，可否决】；§4.12 新增 `reasons[].path` 的约定（补丁文档内路径；`strategy` 阶段＝`proposals[i].strategy` ＋ `parse` 路径）。

**v0.2.13（2026-12-01，独立验证任务 2 后）**：§4.5 写明特征输入保证（价格列必须有限且为正，`compute_table` 入口校验，违反抛 `BadPrice`；`source: talib` 特征在退化点取 TA-Lib 原生值）；§4.2 `clean_1m` 的 `bad_price` 检查包含 `mid_*`；§0 与 `_common.md` 更正：**所有标的都有周末缺口**（实测 BTC_USD 周末休市，此前"加密 24/7"没有依据）。

**v0.2.12（2026-12-01，独立验证任务 1 的样例后）**：§2.3 新增 `parse` 的错误码、路径、禁止字段、限制、`tf` 作用范围、常量类型与先后顺序约定；§2.2 写明布尔特征列为 0.0/1.0；§2.8 要求几何平均用 `log1p/expm1`，并写明 G2 不适用时 `met/actual/gap` 全为 `null`；§4.8 `rank_runs` 的 `excluded` 保持输入顺序；§4.7 规则 8 写明必需报价列只有 `bid_o`、`bid_l`、`ask_o`、`ask_h`。

**v0.2.11（2026-12-01，评审 prompt_4 后）**：§2.8 `n_zero_trade` 只数 `status=ok` 且无交易者；`pool.n_invalid≥1` 时 `strip_best=null`、G5 的 `met/actual/gap` 全为 `null`（§2.8、§4.8）；§4.12 整包校验收集全部原因，`ApplySummary` 增加逐候选 `status/error` 与 `lessons.used/added`。

**v0.2.10（2026-12-01，评审 prompt_3 后）**：§2.11 给出 `export` 与 `core_metrics` 的精确字段形状（`profitable_count` 是个数、`worst_weeks` 只取 `ok` 周、`crossover` 带完整 `RunRef`）；§2.12 与 §4.12 明确 `source_run` 只能是本 Track、`parent_run` 可跨 Track（映射写法），`apply` 不再依赖 export 的 `crossover`；§4.12 规定 `PatchRejected.reasons` 的结构与 `stage` 词表，并区分调用方层与归档层两层断言；§4.13 删去 `loop` 对指令的重复拼接。

**v0.2.9（2026-12-01，评审 prompt_2 后）**：§2.4 写明"信号无状态、出场不能引用入场状态"的已知限制（新增 D18）；§4.5 定义 `warmup_bars`（干净、非退化输入上最早出值的位置；退化与缺失造成的 NaN 另由 `nan_when` 声明）。

**v0.2.8（2026-12-01，评审 prompt_1 后）**：`signal_time` 统一为"信号 bar 的收盘时刻"（§2.1 与 §2.5 原有冲突）；零报价周一律 `thin_quotes`、基准偶数个取平均、严格小于（§2.7）；`by_reason.share` 与 `goals` 的序列化细则（§2.8）；零交易与 `failed` 标的以 0 参与最强标的选择、排名拆出纯函数 `rank_runs`（§4.8）；首个 1h 行所在小时内的 5m 为未定义，`Missing1h` 由 `compile` 抛出（§4.6）。

**v0.2.7（2026-12-01）**：核对 zip 文件名得到标的构成（外汇 7、加密 2、股指 8、原油 2、贵金属 2），写入 §0；由此新增规则：`unit=price` 的特征只许 `ref`、不许与常量比较（§2.3、§4.6）。

**v0.2.6（2026-11-30，独立评审后；逐条处理见 `review_disposition.md`）**
- **留出**：HOLDOUT 读取带窗口与标的池的单次 token，`runner` 先裁窗口再撮合（F01）；研究 catalog 视图与 `manifest/coverage/list_instruments` 只含研究行，新增 `PREP` 分区（F02）；`holdout` 改为状态机，窗口登记与原子开封、`data_sha` 与逐项比对、`FROZEN` 标记、`confirmed_structure`、人工守约两点（F03、F04、F28）。
- **评估口径**：`1+r<0` 与 `=0` 区分并向池传播，含 `failed` 的 run 不进排名与冻结（F08、F10）；周基准与研究 126 格固定（F09）；并列末键（F20）；`risk.by_reason`、`worst_cells`、`worst_weeks`（F17、F26、F30）；`REPORT_VERSION`、`features_used`、`stale` 标记（F21）。
- **发布与并发**：`building/ready` 清单状态加 `features.lock`（F12）；`metrics.json` 临时文件加原子更名（F13）；`patch.apply` 加 Track 锁、`parent_run` 校验、构建失败回滚、终态与崩溃恢复（F14–F16）；`BarrierRequired` 删除，屏障只作 `loop` 的效率手段；`max_cost` 明确为软上限（F23）。
- **引擎与数据**：四个必需报价列开跑前校验（F19）；`bars_held`、bar 标签与首条报价的定义（F06）；`runner` 按策略周期取主表（F11）；每个启用方向各一条 `hypothesis`（F18）；`pull` 暂不做断点续传、Gate A 改为 `doctor` 的人工门（F22、F27）；前缀不变性改为多样本多切点并写明局限（F07）。
- **文档**：新增 §2.0 术语表（T9）；`export` 删 `round`、加 `instructions`、预算规则简化（T11、F16）；D3 划线，D11 暂缓，新增 D17（OCI 备份）。
- **未采纳**：F05（1h 缺口场景在真实数据上不可能出现，只补测试与说明）、F29（线程与内存上限，已是作者裁决的 Watch 项）。

**v0.2.5（2026-11-30，你的裁决）**
- D15 定：删除 `vega run` 的子窗口功能（规格 §7 已改）。D16 定：规格 §2.1 的目录树与 `src/` 清单删除，换成五条存储约束；本文件 §5.1 的文件对照表同步删除，改为"模块名即文件名"，`strategy` 模块名统一为 `schema`/`compiler`。
- 不再维护目录树或文件清单；v0.2.4 里关于 §5.1 文件对照与 D15/D16 的记录是历史，以本条为准。

**v0.2.4（2026-11-30，自检后）**
- 新增 §5.1 文件对照（20 个文件）与 §6 切片与接口对照（R0–R5）；R0 验收改为"1 条手写策略 + 合成 fixture 覆盖边界"，与产品手册 §7 一致。
- 补 `data.oanda`（辅助，R0–R5 之外）；`store` 写明经 `catalog` 只读视图读取；`count_runs` 支持 `direction=None`；`holdout.freeze` 记录全部 run 总数。
- 正文补上 `AdmitRejected`、`DuplicateFeature` 的使用处；`strip_best` 的条件改为"标的总数不足 2 个"。
- 新增待定项 D15（`--split` 重名）、D16（同步规格 §2.1）。

**v0.2.3（2026-11-30）**：`export` 加 `trials`（本 Track 与整个方向的 run 总数）；`runs` 加 `count_runs`；`holdout.freeze` 清单记录冻结时的 `trials`。确认不做 `ast_hash`、不做 `RankIC`（见产品手册 §8 第 3、4 条）。

**v0.2.2（2026-11-30，你的裁决）**
- D1 定：条件只有比较与 `all/any/not`，不做时间算子。D7 定：选 A，退出当根收盘的入场信号照常有效；末根排队入场作废。D10 定：删去 `execution` 块。
- 同步改了规格 `requirements.md`：§5.1 删 `execution`、新增"条件语法"一条、把"指标和时间条件"改为"指标和自定义特征（含时间窗口类）"；§5.2 加入 D7 两条规则。

**v0.2.1（2026-11-30，你的裁决）**：D2 定（三值逻辑）；D8 定（零交易与 `failed` 都按 0 计，去掉 `no_data` 状态）；D12 定（特征与条件全用 mid，买用 ask、卖用 bid，写成 §4.7 的总规则与表）。

**v0.2（2026-11-30，依据 Lyra 对照，见 `lyra_review.md`）**
- 新增 `store`（唯一读口 + research/holdout 隔离）、`runner`（编排）、`holdout`、`lessons`；契约 `InstrumentResult`、`Window`、`Coverage`、`RunMeta`、`export`、`patch`、`Lesson`；`Report` 给出全部字段。
- `evaluate` 入参改为 `InstrumentResult` + `Coverage` + `Window`。`compile` 改 Kleene 三值（修正 v0.1 "NaN→False" 的取反陷阱），不生成 SQL。
- `engine` 补：成交 bar 内查止损、末根入场作废、非法价 fail-fast、`max_adverse` 精确定义；`Rules` 只含 `stop_loss_pct`。
- `features`：纯函数 `compute_table` 与 I/O `build_all` 分开；原子发布 + `_manifest.json`；`FeatureSpec` 加 `unit`、`warmup_bars`；门禁③加"预热后全部有限"。
- `patch.apply` 固定为"先归档→整包校验→含新特征须有屏障→逐条回测→翻转教训"；`run_id` 用 `mkdir` 抢占，`metrics.json` 最后写。
- `config` 加 `VEGA_HOME` 与 `RealHomeInTests`；依赖改为分层 + AST 强制的禁令；留出隔离三层。

**v0.1（2026-11-30）**：初版；`data.clean_1m`、`data.aggregate`、`catalog.open_catalog` 已实现，7 条测试，真实 EUR_USD 验证通过。
