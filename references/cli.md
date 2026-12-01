# CLI 与数据接口细节

## §1 ttskill CLI

### §1.1 定位

| 优先级 | 路径 |
|---|---|
| 环境变量 | `TTSKILL_BIN` |
| 标准安装位 | `%LOCALAPPDATA%\TTFund\ttskill-base\bin\ttskill.cmd` |
| PATH | `ttskill` / `ttskill.cmd` |

Windows 下 `.cmd` 需经 `cmd /c` 调用。

### §1.2 通用调用形态

```bash
ttskill invoke <SKILL_ID> --action <ACTION> --body <JSON文件路径或内联JSON>
```

**关键细节**：`--body` 接受**文件路径**或内联 JSON，但**不支持 `@文件` 前缀语法**
（`@xxx.json` 会报「无法解析 JSON 或文件」）。传文件路径时直接给绝对路径。

### §1.3 登录态

```bash
ttskill status --json      # 查看状态
ttskill login --env prod   # 扫码授权，有效期 30 天
```

返回体含 `cli_login_required` / `login_required` 即登录态失效，需重新登录。

### §1.4 ACCOUNT_HOLDING

| action | 返回路径 | 说明 |
|---|---|---|
| `holding_list` | `data.raw_result.body.holding_list_result[]` | 持仓明细数组 |
| `holding_total` | `data.raw_result.body.holding_total_result` | 总资产与分类金额 |

`holding_list_result` 元素字段：

| 字段 | 类型 | 说明 |
|---|---|---|
| `fundCode` | string | 基金代码；活期宝为 `hqb` |
| `fundName` | string | 基金名称 |
| `assetValue` | string | 市值，单位**万元** |
| `holdProfit` | string | 持有收益（万元） |
| `holdProfitRate` | string | 持有收益率，如 `-0.97%` |
| `dailyProfit` | string | 日收益 |
| `ptype` | string | `fund` / `hqb` / `tg` / `pension` / `gold` |

`holding_total_result` 字段：`total`（总资产，不含积存金）、`hqb`（活期宝）、
`fund`（基金）、`tg`（投顾）、`gdlc`（高端理财）、`pension`、`gold`。

### §1.5 TTFUND_CONDITION_SELECT

`--action query`，请求体为**直接业务参数对象**（不要包 `{action, body}`）。

**常用请求参数**：

| 参数 | 取值 | 说明 |
|---|---|---|
| `pageIndex` / `pageNum` | 1 / ≤50 | 分页 |
| `rsfType` | 000指数/001股票/002混合/003债券/005货币/007QDII/009FOF/011REITs/010商品 | 一级分类 |
| `rsbType` | 001001普通股票/002001混合偏股/002002混合平衡/**002003混合偏债**/003001长债/003002中短债/003003混合一级债/**003004混合二级债**/005001普通货币 | 二级分类，逗号连接 |
| `establishPeriod` | 1=6月/2=1年/3=2年/4=3年/5=4年/6=5年/8=≤1年/9=≤3年/10=≤5年 | 成立年限 |
| `fundSize` | 1=0-1亿/2=1-5亿/3=5-10亿/4=10-15亿/6=50-100亿/7=>100亿 | 规模 |
| `riskLevel` | 1低/2中低/3中/4中高/5高 | 风险等级 |
| `orderField` | `字段类型_时间维度_排序` | 5=阶段收益，6=近1年，-1=倒序 |
| `stageSyl` | `时间码_min-上限` | 阶段收益筛选，6=近1年 |
| `stageMaxReturn` | `时间码_min-上限` | 阶段最大回撤筛选，6=近1年 |
| `annualizedVolatility` | `时间码_min-上限` | 年化波动率筛选 |
| `isBuy` | 1=可购 | 过滤掉不可买的 |
| `fcode` | 逗号分隔 | 直接指定基金代码反查指标 |
| `filterAC` | 1=滤A/C/2=不滤/11=只留A/12=只留C | 份额类别过滤 |
| `kfType` | 1全开/2定开/3锁定持有期/4滚动持有 | 开放类型 |

**`orderField` 格式**：`字段类型_时间维度_排序类型`
- 字段类型：1成立年限 2规模 3评级 4公司 5阶段收益 6最大回撤 7波动率 8榜单 9定投 13净值 14夏普 20估值
- 时间维度：1当日 2近1周 3近1月 4近3月 5近6月 6近1年 7近2年 8近3年 9近5年 10今年以来 11成立以来
- 排序：1正序 / -1倒序

**返回结构**：`data.raw_result.body` → `TotalCount`、`Data[]`。

`Data[]` 每项：`fundCode`、`fundName`、`company`、`fundtype`、`rsfType`、`rsbType`、
`establishDate`、`fundSize`、`riskLevel`、`perNav`、`jzrq`，
以及 `Data.info.*` 扩展字段：

| info 字段 | 含义 |
|---|---|
| `SYL_Y` | 近1年收益率 |
| `MAXRETRA_Y` | 近1年最大回撤 |
| `ANSTDDEV_Y` | 近1年年化波动率 |
| `SHARP1` | 近1年夏普比率 |
| `CALMAR1` | 近1年卡玛比率 |

> **优先读 `info.*`**，其次才是 `Data.*` 同名字段。

**已知问题**：参数组合过重会返回 502。降级策略：先去掉 `stageSyl`/`stageMaxReturn`/
`establishPeriod`/`riskLevel` 等复合条件，只保留分类与排序，再逐步加回。

---

## §2 akshare 接口

| 用途 | 接口 | 返回 |
|---|---|---|
| 日频净值 | `fund_open_fund_info_em(symbol="025733", indicator="单位净值走势")` | DataFrame：净值日期 / 单位净值 |
| 交易状态 + 申购费 | `fund_purchase_em()` | 全市场表，27k+ 行 |
| 赎回费阶梯 | `fund_fee_em(symbol="630007", indicator="赎回费率")` | DataFrame：适用期限 / 赎回费率 |

### §2.1 `fund_purchase_em` 关键列

`基金代码`、`基金简称`、`基金类型`、`申购状态`、`赎回状态`、`下一开放日`、
`购买起点`、`日累计限定金额`、`手续费`

- **申购状态**取值：`开放申购` / `限大额` / `暂停申购` / `维持申购`
- **赎回状态**取值：`开放赎回` / `限大额` / `暂停赎回`
- **手续费**是百分比数值（`0.08` 表示 0.08%），非带 `%` 的字符串

### §2.2 `fund_fee_em` 赎回费阶梯

`indicator="赎回费率"` → DataFrame，列为 `适用期限`、`赎回费率`，费率是带 `%` 的字符串。

阶梯文本形态：`小于7天`、`大于等于7天，小于30天`、`大于等于30天`、`大于等于365天，小于730天`、
`大于等于730天`、以及持有期产品的 `---`。

`indicator="申购费率"` 对多数混合型返回空表，申购费应从 `fund_purchase_em` 的手续费列取。

### §2.3 已下线 / 易错接口

| 接口 | 状态 |
|---|---|
| `fund_net_value_em` | 已下线，改用 `fund_open_fund_info_em` |
| `fund_fee_em()` 无参 | 必须传 `symbol` + `indicator` |
| `fund_purchase_em` 的 `手续费` | 是百分比数值，不要按小数解读 |

---

## §3 组合优化库

### §3.1 pypfopt 1.6.0

```python
HRPOpt(returns_df, cov_df).optimize(linkage_method="single")   # 注意第一个参数是 DataFrame
EfficientFrontier(mu_series, cov_df, weight_bounds=(0,1)).min_volatility()
EfficientFrontier(mu_series, cov_df, weight_bounds=(0,1)).max_sharpe(risk_free_rate=0.015)
```

- `HRPOpt` / `EfficientFrontier` 的期望收益与协方差必须传 **Series / DataFrame**，
  传 numpy 数组会报类型错误。
- **scipy 兼容**：新版 scipy 移除了 `scipy.cluster.hierarchy._LINKAGE_METHODS`，
  HRP 会报错。需在调用前 monkeypatch：

```python
import scipy.cluster.hierarchy as h
if not hasattr(h, "_LINKAGE_METHODS"):
    h._LINKAGE_METHODS = {"ward":0,"single":1,"complete":2,"average":3,
                          "centroid":4,"median":5,"weighted":6}
```

- **MaxSharpe 降级**：当无风险利率高于全部资产的预期收益时会抛
  `ValueError: at least one of the assets must have an expected return exceeding the risk-free rate`。
  按 rf = 1.5% → 1% → 0.5% → 0 逐级重试。

### §3.2 quantstats

```python
qs.reports.html(returns, benchmark=...)
```

`returns` 需为日频收益率 Series。常用指标：`cagr`、`max_drawdown`、`sharpe`、
`sortino`、`calmar`、`volatility`。注意 `quantstats` 没有 `downside_risk` 属性。

### §3.3 xalpha

数据层 `xalpha.fundinfo(fund_symbol=...)` 可拉取基金净值，与 akshare 互为校验。
**回测框架 `mulfix` 在 Python 3.13 下因 `cftable` 属性缺失会报错**——本工作流只把它用作
数据层交叉校验，不用于回测主链路。

---

## §4 净值与窗口处理

### §4.0 增量抓取

`nav` 与 `fees` 均为**增量合并**语义：补拉单只基金时，已有数据不会被清空。

| 场景 | 命令 | 效果 |
|---|---|---|
| 补拉某只 | `nav --codes 009474` | 只抓这一只，与已有净值合并 |
| 全部重拉 | `nav --codes <全部> --fresh` | 忽略已有数据，重建 |
| 跳过已有 | 默认开启 `--skip-existing` | 已有净值的代码直接跳过 |

**若方案引用了尚未抓取净值的标的**，`backtest` / `oos` / `plan` 会显式报出缺失代码
（不会静默丢弃，否则回测数字会失真），并给出补拉命令。

### §4.1 各基金成立时间不同

拉取 3 年净值时，新成立基金只有部分样本。**不要对全表做 `dropna()` 取交集**，
否则样本会被最短序列的基金截断（一只 1 年内新基金能把 3 年数据砍成 1 年）。

正确做法：
- **单基金指标**：用各自完整序列（`rets[c].dropna()`）
- **相关性矩阵**：`corr()` 本身按对配对计算，可接受不同长度
- **组合回测**：只对方案实际用到的基金取交集（`r[cols].dropna()`）
- **优化器**：必须在共同区间上跑，会打印实际区间供判断

### §4.2 现金类资产

活期宝等货币基金无日频净值序列。处理方式：
- 从权益组合中剔除，不参与优化器
- 回测时按 **0 收益** 处理（收益贡献为 0，占比仍计入）
- 在报告的资产结构中单列

### §4.3 现金类权重处理

组合日收益 = Σ(各权益基金日收益 × 权重) × (1 − 现金占比)。
现金占比 = 权重和超过 1 的部分（现金类无收益序列）。

---

## §5 交易成本模型

### §5.1 赎回费档位匹配

按持有天数在阶梯中定位：

| 档位文本 | 判定 |
|---|---|
| `小于N天` | 持有天数 < N |
| `大于等于N天` | 持有天数 ≥ N |
| `大于等于N天，小于M天` | N ≤ 持有天数 < M |
| `大于等于M天` | 持有天数 ≥ M |
| `---` | 持有期产品（锁定至到期） |

### §5.2 申购费

- A 类：原费率较高，常见 0.12%–1.5%，打折后 0.08%–0.15%
- C 类：**免申购费**，但收销售服务费（年化 0.2%–0.8%）
- 选择：持有 < 半年选 C，持有 > 1 年选 A
