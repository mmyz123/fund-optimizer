# 快速开始

## 一次性跑完整流程

```bash
# 0. 环境自检（首次建议跑）
python <skill>/scripts/pipeline.py --workdir ./fund_run doctor

# 0.5 读历史（跨日必做：上次决定了什么、账户实际动了什么）
python <skill>/scripts/pipeline.py --workdir ./fund_run history
python <skill>/scripts/pipeline.py --workdir ./fund_run history --drift --diff

# 1. 新闻先行（Agent 用 WebSearch 检索当日新闻 → 写 00_news.json → 过门禁）
python <skill>/scripts/pipeline.py --workdir ./fund_run news-check

# 2. 数据采集（持仓 + 候选池 + 净值 + 费率 + 量化诊断）
python <skill>/scripts/pipeline.py --workdir ./fund_run collect --preset solidplus

# 3. 多角度详尽分析（4433+经理筛选 / 9 角度记分卡）
python <skill>/scripts/pipeline.py --workdir ./fund_run screen
python <skill>/scripts/pipeline.py --workdir ./fund_run profile

# 4. 写决策规格（见下方「决策规格」；按 methodology §10 深度论证）
#    编辑 ./fund_run/06_spec.json

# 5. 生成方案 + 样本外验证 + 回测
python <skill>/scripts/pipeline.py --workdir ./fund_run schemes
python <skill>/scripts/pipeline.py --workdir ./fund_run oos
python <skill>/scripts/pipeline.py --workdir ./fund_run backtest

# 6. 选定方案 → 生成操作清单 → 校验
python <skill>/scripts/pipeline.py --workdir ./fund_run plan --scheme 均衡
python <skill>/scripts/pipeline.py --workdir ./fund_run verify --hold-days 400

# 7. 归档（verify 全绿后立刻做，否则换目录/清目录就丢了）
python <skill>/scripts/pipeline.py --workdir ./fund_run archive --report <报告文件名>
```

> `<skill>` = 本 skill 目录下的 `scripts/` 路径。

---

## 决策规格长什么样

`06_spec.json` —— 你（Agent）根据量化诊断 + 新闻方向 + 风险偏好写下的结构化判断。

```json
{
  "equity_total": 268.0,
  "core":       { "016452": 93.55, "023918": 50.00 },
  "satellites": { "018125": 0.45, "023201": 0.65 },
  "solid":      { "630007": 0.62, "018493": 0.38 },
  "new_equity": { "009474": 70.0 },
  "variants": {
    "保守": {
      "equity_total": 200.0,
      "satellites": { "018125": 0.30, "023201": 0.50 },
      "new_equity": {}
    },
    "均衡": {
      "equity_total": 268.0,
      "satellites": { "018125": 0.45, "023201": 0.65 },
      "new_equity": { "009474": 70.0 }
    },
    "进取": {
      "equity_total": 380.0,
      "satellites": { "018125": 0.80, "023201": 0.90 },
      "new_equity": { "009474": 120.0 }
    }
  }
}
```

**从左到右怎么填**：

1. `core` —— 哪些是**必须保留的底仓**（低相关、长期正向）。填当前市值原值。
2. `satellites` —— 哪些是**主题卫星**，保留比例 0~1（0.45 = 卖掉 55%）。
3. `new_equity` —— 要**新增**的进攻仓，填金额。
4. `solid` —— **固收压舱**标的及其占比（会自动吃掉剩余额度）。
5. `equity_total` —— 权益**目标值**（万元）。
6. `variants` —— 生成几档对比方案。

> **变体必须有真实梯度**：只改 `equity_total` 而不同步调整 `satellites` / `new_equity`，
> 多档会算出相同的权益占比。`schemes` 输出的权益占比列必须逐档核对。

---

## 常见调整

| 想要什么 | 怎么改 |
|---|---|
| 更保守 | 调低 `equity_total`、调低卫星比例 |
| 更进取 | 调高 `equity_total` + 调高卫星比例（或加 `sat_mult`） |
| 全部转固收 | `variants` 里加 `{"纯固收": {"equity_total": 143.55, "satellites": {}, "new_equity": {}}}` |
| 加一只新固收 | 往 `solid` 里加代码并给占比 |
| 某只全部清仓 | 卫星比例填 0，或从 `core` 里移除 |

---

## 单步重跑

每个阶段都可独立重跑，不需要从头来：

```bash
pipeline.py holdings                       # 重拉持仓
pipeline.py candidates --preset solidplus  # 重拉候选池
pipeline.py nav --codes 009474             # 补拉某只净值（增量合并）
pipeline.py nav --codes <全部> --fresh      # 重建全部净值
pipeline.py fees --codes 630007            # 补拉费率
pipeline.py analyze                        # 重跑量化诊断
```

---

## 输出去哪看

| 你要的 | 看哪个文件 |
|---|---|
| 当日新闻（门禁） | `00_news.json` |
| 真实持仓 | `01_holdings.json` |
| 候选池与指标 | `02_candidates.json` |
| 4433 / 经理筛选 | `02b_screen.json` |
| 单基金风险 / 相关性 / 优化器权重 | `05_analysis.json` |
| 多角度记分卡（9 角度） | `05b_profile.json` |
| 各方案权重 | `06_schemes.json` |
| 回测与分年度 | `07_backtest.json` |
| 样本外衰减 | `07b_oos.json` |
| 逐只操作清单 | `08_plan.json` |
| 校验结果与成本 | `09_verify.json` |

**跨日持久**（不在 workdir 内，默认落在 workdir 同级的 `fund_history/`）：

| 你要的 | 看哪个 |
|---|---|
| 每天的买卖台账 | `fund_history/ledger.csv`（Excel 直开）/ `index.json` |
| 某天某版的完整方案 | `fund_history/plans/<日期>_v<版本>.json` |
| 与上一版差在哪 | `history --diff` |
| 账户实际执行了什么 | `history --drift` |
| 某只基金被建议过什么 | `history --code <代码>` |
| 累计买卖额与累计成本 | `history --cumulative` |

---

## 出报告前必须过的检查

`verify` 全绿 + 下面几条人工确认：

- [ ] `news-check` 已通过（新闻当日、覆盖全部持仓）
- [ ] 已读 `history` / `history --drift`（跨日场景），方案改动有触发事件
- [ ] 已读 `05b_profile.json` 的 9 角度记分卡（不是只看收益/回撤）
- [ ] 每只持仓都有处置说明（卖/留），无遗漏
- [ ] 报告里的每个数字都能在 JSON 里找到出处
- [ ] 新闻依据写了来源与日期
- [ ] 写出了方案的已知弱点（牛市跑输多少）
- [ ] 执行前必看里写了持有天数门槛（< 7 天 = 1.5% 惩罚费率）
- [ ] 买入标的规模够（单只金额 ≤ 其规模 1%）
- [ ] 没有涨跌点位预测、没有「稳赚」类表述
