# 宏观-微观对抗审计计划

目标：在零摩擦宏观层测出策略的真实经济性上限，再用订单簿摩擦对抗它，用一个机械裁判决定
策略是否值得继续研发。裁判不通过就输出《策略废弃判定书》，不允许靠调参翻案。

本计划只覆盖新增的宏观层与对抗层。`docs/REFACTOR_PLAN.md` 的 U1–U10 是可维护性重构，与本计划
并行，互不阻塞。

## 落地顺序与依赖

| 单元 | PR | 依赖 | 主要文件 |
| --- | --- | --- | --- |
| M0 审计与冻结 | 无代码 | 无 | 本文件 |
| M1 零摩擦向量化宏观层 | `m1-macro-harness` | U2 落地（PR #1） | `macro/` |
| M2 消融实验 | `m2-ablation` | M1 | `macro/ablation.py` |
| M3 宏观门禁与废弃判定 | `m3-macro-gate` | M2 | `macro/verdict.py` |
| M4 宏观-微观解耦 | `m4-decouple` | 无 | `nautilus/okx_breakout.py`、`nautilus/okx_fill.py` |
| M5 参数化压力模型 | `m5-stress` | M4 | `nautilus/okx_stress.py` |
| M6 对抗矩阵与最终裁决 | `m6-adversarial` | M3 + M5 | `adversarial/` |

M1 与 M4 互不依赖，可以并行。M6 必须同时拿到 M3 的宏观曲线和 M5 的压力模型。

## M0 审计结论

### 前视偏差：未发现

三条实现都没有用当根未闭合 K 线的 High/Low/Close 触发信号。窗口在触发时用的是刚收盘的信号根，
成交发生在下一根。`nautilus/lookahead_check.py` 的三类探针全部 VERIFIED。历史违规已修：
`results/lookahead/baseline.json` 记录修复前 800/800 根 K 线用自身成交量定报价量，现已改用上一根。

**但微观层的根内时间戳是合成的**（`nautilus/okx_path.py:76-104`）。"根内何时触及价位"不是数据，
是声明假设。`lookahead_check` 没有任何探针检查报价时间戳。

### 标的真实性：五个里只有两个是真的

| 请求 | 代理 | 可交易？ |
| --- | --- | --- |
| ES | US500 指数 CFD | 否 |
| EMD | MDY ETF | 否 |
| YM | US30 指数 CFD | 否 |
| QQQ | QQQ ETF | 是 |
| SPY | SPY ETF | 是 |

三条硬约束：

1. **价格网格细于真实 tick。** 宏观栈给 QQQ/SPY 声明 6 位小数、增量 `0.000001`，真实交易所
   tick 是 0.01。零摩擦宏观层可以成交在真实盘口不存在的价位上。`nautilus/prepare.py:56-70`
   的 `round_prices` 只保证不改动任何一根 K 线，不保证落在真实网格上。
2. **乘数不可比。** ES/YM 把 $5/点套在 CFD 上；EMD 用 MDY 100 股，美元盈亏与 EMD 合约不可比。
   这两条 caveat 由 `results/calibration/calibration.json` 自己写明。
3. **时段被截断。** QQQ 丢 58.9% 的 K 线，SPY 丢 59.0%。结论不是规则原文声称的全时段。

### 四个消融组件：三个要先建

| 组件 | 现状 |
| --- | --- |
| 择时模块 | 不存在，全仓 grep 零命中 |
| 过滤条件 | 只有 `session_filter` 一个 |
| ATR 动态止损 | 不存在，全仓 grep 零命中 |
| 因子库 | 存在但不在策略路径上，只被 `operator/e2e.py` 消费 |

**1000 美元固定止损在三个实现里都没有强制力**：`audit/` 是三种 K 线内假设之一，引擎只写诊断
字段，OKX 换成 0.5%。规格 §2.3 指出 NQ 上两种 K 线内假设给出相反符号，所以消融止损前必须先
决定用哪种假设，这个选择本身就能翻转符号。

### 宏观-微观：未解耦

`nautilus/okx_breakout.py` 在 6 处直接调用微观模型 API 并主动推送状态。微观参数定义在信号层
文件里：`stop_pct`、`queue_trades`、`trigger_delay_quotes`、`limit_offset_ticks`。

两个后果：

- 延迟注入只会延迟策略自己的回调，测不到真实执行延迟。
- "冻结宏观参数、只调执行层"无法机械执行，因为边界在错误的文件里。

### 数据：没有任何 L2

datalake 只有 30m K 线，没有 book、depth、tick、trades 目录。资金费只覆盖 crypto perp，四个
perp_proxy 的 `funding_rows` 是 0。现有深度是 OKX 一次 50 档快照按上一根成交量线性缩放。

`results/symbols/sweep.csv` 显示 MDY、QQQ、SPY、DIA 在 20 USDT 账户下 0 笔成交。**微观对抗
目前对策略实际交易的标的零覆盖。**

### 可删冗余：远低于 50%

真正可删的合计约 300 行：未使用的 `levels` 形参及其一次 O(n·50) 计算、四份重复的 fd-1 静音
contextmanager、两份 `_instrument_id`、`okx_report.py` 的 `queue_sensitivity`（第四次重写队列
规则，且报告自陈该参数当前不起作用）、`results/nautilus_slip1/`（已知错误的产物）、
`audit/published_numbers.py`、`tools/check_imports.py`（约 200 行，只因 `operator/` 与标准库
同名而存在）。

**必须保留的四份故意重复**，删掉会失去对应的验证性质：

- `nautilus/crosscheck.py` 的独立 pandas 模型 ↔ 引擎策略
- `nautilus/okx_verify.py` 的无引擎重推 ↔ 深度撮合
- `audit/verify_sim.py` ↔ `audit/one_bar_audit.py`
- `lookahead_check.py` 的第三份窗口定义 ↔ `okx_backtest.py`

## 已决定的事

**不采集真实 L2，先用参数化压力模型。** 理由：对抗的目的是做淘汰决定，一个刻意悲观的参数化
模型就够用。如果策略在悲观模型下存活，再花成本采 L2 才有依据；如果它死了，采数据的成本就省
了。现有合成路径必须明确降级标注为"参数化压力模型"，不是仿真。

## M1 零摩擦向量化宏观层

已完成，PR #6。等价性通过，性能门禁未达。

- [x] `macro/` 用 numpy 实现规格里的规则，不复刻引擎的三处偏差。
- [x] 与 `audit/one_bar_audit.py` 的 `simulate()` 在同一份 frame 上逐笔比对：
      75117 笔，0 差异，覆盖五序列、三种止损假设、两种日界。
- [x] 输出里带上落在真实 0.01 网格之外的成交数：EMD 7.2%、QQQ 10.4%、SPY 10.5%。
      ES 和 YM 记为不可回答，因为指数 CFD 代理没有交易所 tick。
- [ ] 性能门禁：比 `nautilus.backtest` 快 100 倍。**未达。** 负载匹配的最好一对是
      116.1 秒对 1.61 秒，72 倍。109 倍那一对只在基线跑在争用下而宏观层不跑时成立，不是真结果。

性能地板是结构性的：import 0.83 秒加最大的一次 `prepare()` 0.58 秒，关键路径 1.41 秒，
实测最好 1.52 秒。其中 0.38 秒的 `prepare()` 花在构建宏观层从不读取的引擎 `Bar` 对象上。

**扫描的杠杆不在单次运行，而在只 prepare 一次、跨配置复用 frame。** 这件事放进 M2，不在 M1 补。

## M2 消融实验

- [ ] 先决定 1000 美元止损用哪种 K 线内假设，写进配置并记录理由。
- [ ] 择时、ATR 止损、其余过滤器都是先建后测，不是打开开关。
- [ ] 严格划分样本内与样本外，划分点写进配置。
- [ ] 保留判据：只有样本外显著且不增加过拟合风险的组件才允许留下。

## M3 宏观门禁与废弃判定

- [ ] `macro/verdict.py` 读 M2 的样本外结果，零摩擦下样本外仍无稳健正期望时写
      `results/verdict/macro_rejected.md` 并以非零码退出。
- [ ] 判定书写明死因，不写改进建议。

## M4 宏观-微观解耦

- [ ] 把 `stop_pct`、`queue_trades`、`trigger_delay_quotes`、`limit_offset_ticks` 移出信号层文件。
- [ ] 把策略主动 push 微观状态的接口改成事件驱动，否则延迟注入没有意义。
- [ ] 冻结边界写进 `AGENTS.md`，让"只调执行层"可以被机械检查。

## M5 参数化压力模型

- [ ] 在解耦后的接口上补延迟注入、逆向选择、盘口深度衰减。
- [ ] 三档：基准、恶劣、极端黑天鹅。
- [ ] 报告里明确标注这是压力模型，不是仿真。

## M6 对抗矩阵与最终裁决

- [ ] 宏观信号参数在 M2 冻结后不得再改。
- [ ] 计算 Alpha 留存率。
- [ ] 基准档留存率不足或恶劣档夏普转负时输出《策略废弃判定书》，写明死因。
