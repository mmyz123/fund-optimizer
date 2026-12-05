# fund-optimal-plan · 基金组合调仓决策工作流

> **📍 发布渠道：GitHub 开源版** — <https://github.com/mmyz123/fund-optimizer>
> 面向开发者与各类 AI Agent，含「选基 / 定仓 / 出买卖清单」完整决策能力，支持 `pip install` 与 10 种 agent 一键配置。**本版本会给出具体操作指令**，仅适合自用或合规前提下使用。面向公众的合规分析版本是**另一个独立项目** `fund-research-workbench`（WorkBuddy 技能市场版，纯分析、不荐基）。两版本定位不同、各自独立维护、**互不混用**。

把「选基 / 定仓 / 出买卖清单」拆成**确定性数据层**（脚本跑，零判断）与**判断决策层**（人机协同），最终产出带资金守恒与交易成本校验的逐只操作清单。

> **免责声明**：本工具输出的是基于历史净值与当前公开信息的**方向性配置建议**，不构成投资建议。不预测涨跌点位、不保证未来表现。回测与样本外验证都会过拟合，参数搜索的最优解尤其不可直接照搬。最终买卖决策与风险承受判断请自行负责。交易成本为估算，实际以平台结算为准。

核心原则：**方案的价值不在于给出预测，而在于给出可执行的、有校验的、能被证伪的操作清单。**

---

## 目录

1. [这个工具解决什么问题](#这个工具解决什么问题)
2. [工作流总览](#工作流总览)
3. [依赖与环境](#依赖与环境)
4. [安装](#安装)
5. [快速开始](#快速开始)
6. [两个关键输入文件](#两个关键输入文件)
7. [子命令参考](#子命令参考)
8. [在任意 Agent 中使用](#在任意-agent-中使用)
9. [项目结构](#项目结构)
10. [常见问题](#常见问题)
11. [已知限制](#已知限制)
12. [许可](#许可)

---

## 这个工具解决什么问题

手工做基金调仓，最常见的三个坑：

- **用旧数据做决策**——净值是滞后的，政策 / 议息 / 催化先改变预期再进入净值。本流程强制**新闻先行**，`news-check` 门禁要求新闻日期必须是当天。
- **资金对不上账**——卖出额、保留额、买入额重复计算。`verify` 强制校验**资金守恒 / 资产部署 / 持仓一致 / 可交易 / 成本 ≤ 0.5%**，任一不过就不出方案。
- **参数调出漂亮回测就当真理**。`oos` 把样本切成 train/test，量化衰减幅度，>25pct 判定为严重过拟合。

适合：持有若干只基金、想做有据可查的再平衡 / 加仓减仓决策的人。
不适合：要精确涨跌点位预测、或想完全托管决策的人。

---

## 工作流总览

```
阶段 0  新闻先行      WebSearch 检索 → 00_news.json → news-check 门禁（强制，先于一切）
阶段 1  数据采集      collect（持仓 → 候选池 → 净值 → 费率 → 量化诊断）
阶段 2  详尽分析      screen（4433+经理筛选）+ profile（9 角度记分卡）
阶段 3  深度思考      人工/agent 写 06_spec.json（六问 + 情景 + 对账 + 自我证伪）
阶段 4  方案验证      schemes → oos → backtest → plan → verify（全绿）
阶段 5  归档复用      archive 固化到 fund_history → history 跨日续接
```

**顺序不可颠倒**：每步产物落 JSON 到工作目录，可单独重跑，无需从头再来。
`verify` 全绿后**必须立刻 `archive`**——工作目录是一次性的，跨日留痕全靠历史库。

---

## 依赖与环境

### 1. Python

- **Python 3.10+**（脚本使用 `str | None` 类型语法；在 3.13 上验证通过）
- 建议用虚拟环境：`python -m venv .venv`

### 2. Python 包

核心依赖（缺任一则对应阶段不可用）：

| 包 | 用途 | 缺失影响 |
|---|---|---|
| `pandas` | 全部数据表格 | 脚本无法启动（顶层 import） |
| `numpy` | 收益/相关性计算 | 诊断与回测不可用 |
| `akshare` | 净值序列、费率、排名、经理 | `nav` / `fees` / `screen` 不可用 |
| `scipy` | 层次聚类（HRP） | 组合优化降级 |
| `pypfopt` | HRP / MinVol / MaxSharpe 优化器 | 仅组合优化不可用，其余照常 |

可选依赖（`doctor` 会检查，但主链路不 import，缺了不影响核心流程）：

| 包 | 说明 |
|---|---|
| `quantstats` | 指标交叉校验用，非必需 |
| `xalpha` | 净值数据交叉校验；其回测框架在 Python 3.13 下不兼容，本项目不用它回测 |

`requirements.txt` 已包含全部依赖，`pip install -r requirements.txt` 一次装齐（含可选）。

### 3. ttskill CLI（重要 · 专有外部依赖）

**这是本工具唯一的专有依赖，无法随项目分发，需你自己安装并登录。**

它提供两处权威数据，无法用公开源完全替代：

- `ACCOUNT_HOLDING`：真实持仓与现金余额（唯一权威账户数据）
- `TTFUND_CONDITION_SELECT`：候选池筛选（支持回撤/夏普/波动率复合条件）

获取与配置步骤：

1. 安装天天基金 ttskill 客户端（Windows 常见安装位：`%LOCALAPPDATA%\TTFund\ttskill-base\bin\ttskill.cmd`）。
2. 扫码授权登录，有效期 30 天：
   ```bash
   ttskill login --env prod
   ttskill status --json     # 确认 is_expired: false
   ```
   过期后重新 `login` 即可。
3. 脚本按以下顺序自动定位 CLI，**一般无需额外配置**：
   1. 环境变量 `TTSKILL_BIN`（绝对路径，最优先，适合自定义安装位）
   2. `%LOCALAPPDATA%\TTFund\ttskill-base\bin\ttskill.cmd` / `ttskill`
   3. `~/.ttskill/bin/ttskill`
   4. `PATH` 中的 `ttskill` / `ttskill.cmd`

   自定义安装位示例：
   ```bash
   export TTSKILL_BIN="/path/to/ttskill"          # macOS / Linux
   # Windows PowerShell: $env:TTSKILL_BIN = "C:\path\to\ttskill.cmd"
   ```

> 没有 ttskill 时，`holdings` / `candidates` / `collect` 无法运行，但 `nav` / `fees` / `analyze` / `backtest` / `verify` 等**基于 akshare 的阶段仍可用**——你可以手写 `01_holdings.json` 后跳过前两步。

### 4. 网络

`akshare` 拉取净值/费率需联网访问东方财富公开接口；新闻检索由 agent 用 WebSearch 完成（脚本本身不联网抓新闻）。

---

## 安装

三种方式，按需选一种即可。

### 方式 A · pip 安装（推荐，任意环境通用）

```bash
# 从 GitHub 安装（装完全部依赖，并注册全局命令 fundplan）
pip install git+https://github.com/<你的用户名>/fund-optimal-plan.git

# 或本地源码安装
git clone <你的仓库地址>.git && cd fund-optimal-plan
pip install .

# 验证
fundplan --help
fundplan --workdir ./fund_run doctor
```

只想装核心依赖（跳过 quantstats / xalpha）：`pip install ".[minimal]"`。

安装后 `fundplan` 与 `python scripts/pipeline.py` **完全等价**——下文所有命令里的 `python scripts/pipeline.py` 都可以直接换成 `fundplan`。不想装到全局环境就放进虚拟环境（`python -m venv .venv` 后激活再 pip install）。

### 方式 B · 一键安装脚本（同时配置你的 AI agent）

把项目 clone 下来，然后运行安装器。它做两件事：pip 安装依赖并注册 `fundplan` 命令；检测本机已装的 agent，把工作流入口部署到对应配置文件（Claude Code / Codex / Gemini CLI / Cursor / Windsurf / Cline / Aider / Copilot / WorkBuddy）。

```bash
git clone <你的仓库地址>.git && cd fund-optimal-plan
python install.py               # 自动检测 agent + 交互确认
python install.py --agents      # 只看检测到哪些 agent
python install.py --all         # 部署到所有检测到的 agent，免交互
python install.py --agent cursor --agent claude-code   # 指定 agent
python install.py --skip-deps   # 依赖已装好时跳过 pip
python install.py --dry-run     # 先看看会做什么
python install.py --home /custom/home --project /custom/proj  # 自定义配置落点（全局/项目级 agent 分开指定）
```

> `--home` 控制全局 agent 配置（Claude Code / Codex / Gemini CLI / WorkBuddy）的写入位置，`--project` 控制项目级 agent（Cursor / Cline / Aider / Copilot / 通用 AGENTS.md）的写入位置。不传则用 `~` 和当前目录。指针里引用的是本项目文档的**绝对路径**，因此项目可以放在任意位置、agent 配置在项目外也能正确找到文档。

> 安装器**不覆盖**已有的 agent 配置文件：全局配置（CLAUDE.md / AGENTS.md / GEMINI.md 等）采用「追加带标记的程序段」；项目级文件已存在且非本工具创建时跳过并提示。可反复运行，不会重复写入。
>
> 若你的 agent 不在列表里，把项目根目录的 `AGENTS.md` 内容复制进该 agent 的项目级指令文件即可——它是 agent 无关的通用入口。

### 方式 C · 纯手动（不想 pip install）

```bash
git clone <你的仓库地址>.git && cd fund-optimal-plan
python -m venv .venv
# Windows: .venv\Scripts\activate   |   macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
python scripts/pipeline.py --workdir ./fund_run doctor
```

`doctor` 输出示例：`pandas OK` / `akshare OK` / `ttskill CLI <路径>` / `登录态 {...}`。若某项显示缺失，回到上一节补装。

---

## 快速开始

以下为完整一轮（工作目录 `./fund_run`，所有产物都落在这里）：

```bash
P="python scripts/pipeline.py --workdir ./fund_run"

# 0. 读历史（跨日必做：上次决定了什么、账户实际动了什么）
$P history
$P history --drift --diff

# 1. 新闻先行：agent 检索当日新闻 → 写 00_news.json → 过门禁
$P news-check

# 2. 数据采集（持仓 + 候选池 + 净值 + 费率 + 量化诊断）
$P collect --preset solidplus --extra-nav 8

# 3. 详尽分析（4433+经理筛选 / 9 角度记分卡）
$P screen
$P profile

# 4. 写决策规格：编辑 ./fund_run/06_spec.json（见下节）
#    按 methodology.md §10 做六问 + 情景 + 对账 + 自我证伪

# 5. 生成方案 + 样本外验证 + 回测
$P schemes
$P oos --split-days 365
$P backtest

# 6. 选定方案 → 生成清单 → 校验（必须全绿）
$P plan --scheme 均衡
$P verify --hold-days 400

# 7. 归档（verify 全绿后立刻做，保留历史留痕）
$P archive --report 基金操作建议.md
```

> `P="..."` 是 shell 变量写法；Windows 用户把 `$P` 换成完整命令，或逐条写全。
> `--workdir` 指向每天新建的目录（如 `./fund_opt_YYYYMMDD`），历史库默认落在其**同级**的 `fund_history/`，跨日自动续接。

---

## 两个关键输入文件

脚本不替你判断「买什么卖什么」。需要人工/agent 填写的只有两个 JSON：

### `00_news.json`（新闻门禁产物）

`news-check` 校验四件事，任一不过退出码 1、禁止进入决策层：

1. `date` == 当天（不得复用旧新闻）
2. `macro` / `global` / `sectors` 非空
3. 每条有 `event` + `impact`（偏多/中性/偏空）+ `source`（媒体/机构 + 日期）
4. 所有持仓代码登记在 `coverage.holdings_covered`

见 [`examples/00_news.example.json`](examples/00_news.example.json) 与 `references/methodology.md` §0。

### `06_spec.json`（决策规格）

三层结构 + 变体梯度：

```json
{
  "equity_total": 268.0,
  "core":       { "016452": 93.55, "023918": 50.00 },
  "satellites": { "018125": 0.45, "023201": 0.65 },
  "solid":      { "630007": 0.62, "018493": 0.38 },
  "new_equity": { "009474": 70.0 },
  "variants": {
    "保守": { "equity_total": 200.0, "satellites": {}, "new_equity": {} },
    "均衡": { "equity_total": 268.0, "satellites": {}, "new_equity": { "009474": 70.0 } },
    "进取": { "equity_total": 380.0, "satellites": {}, "new_equity": { "009474": 120.0 } }
  }
}
```

- `core` 固定底仓 {代码: 金额}，受保护最后才压缩
- `satellites` 卫星仓 {代码: 保留比例 0~1}，× 原持仓市值
- `solid` 固收压舱 {代码: 占比}，自动吃剩余额度
- `new_equity` 新增进攻仓 {代码: 金额}
- `equity_total` 权益**目标值**（双向调节，不足会按 卫星 → 新增 → 底仓 顺序补足）
- `variants` 变体必须有真实梯度：只改 `equity_total` 会算出相同权益占比，须同步调整卫星比例 / 新增金额

> ⚠️ **加总务必核对**：`equity_total` 及各 `core` 金额相加必须等于实际权益市值。写错 1 元会让 `schemes` 压缩持仓、`verify` 误报不守恒。

见 [`examples/06_spec.example.json`](examples/06_spec.example.json) 与 `references/quickstart.md`。

### 关于金额单位（重要）

脚本对金额做**纯数值运算，本身不区分单位**。请全程使用**同一种口径**：

- 本项目作者使用**「元」**为单位（例：总资产 868 元、单只 016452 为 94 元）。
- ttskill 的 `assetValue` 字段原始返回是**万元**口径——若直接用它，请保持全程万元，不要与元混用。
- **绝不要**在同一份 `06_spec.json` 里混用元与万元。`core` / `equity_total` / `new_equity` 必须与持仓 JSON 同口径。

报告里的单位只是标签；数字对得上、口径一致才是关键。

---

## 子命令参考

| 子命令 | 作用 | 关键参数 |
|---|---|---|
| `doctor` | 环境自检（解释器/依赖/ttskill 登录态） | — |
| `collect` | 一键采集：持仓+候选池+净值+费率+分析 | `--preset` `--extra-nav` `--years` `--fresh` |
| `holdings` | 拉真实账户持仓（ttskill） | — |
| `candidates` | 条件选基扩候选池（ttskill） | `--preset` `--fcode` |
| `nav` | 拉净值序列（akshare，增量合并） | `--codes` `--years` `--fresh` |
| `fees` | 拉费率与交易状态（akshare） | `--codes` |
| `analyze` | 风险/相关/优化器分析 | — |
| `screen` | 4433 + 经理筛选（可选增强） | `--codes` `--fresh` |
| `profile` | 9 角度记分卡 | `--codes` `--all` |
| `news-check` | 新闻门禁（当日/完整/全覆盖） | — |
| `schemes` | 由规格生成多套方案 | — |
| `oos` | 样本外验证（防过拟合） | `--split-days` |
| `backtest` | 多方案回测对比 | — |
| `plan` | 生成逐只操作清单 | `--scheme`（必填） `--cash-in` |
| `verify` | 资金守恒 + 成本校验 | `--hold-days` |
| `archive` | 固化当日方案进历史库 | `--report` `--note` `--force` `--history-dir` |
| `history` | 台账/差异/单只轨迹/漂移/累计 | `--diff` `--code` `--drift` `--cumulative` |

完整参数见 `python scripts/pipeline.py <子命令> -h` 与 `references/cli.md`。

---

## 在任意 Agent 中使用

本项目对 agent **没有品牌偏好**——核心判断逻辑写在不依赖任何工具生态的文档里：

| 文件 | 角色 |
|---|---|
| `AGENTS.md` | **agent 无关的通用入口**。任何支持项目级指令文件的 agent（Codex、Cursor、Aider 及大多数主流工具）读它即可按工作流干活。 |
| `SKILL.md` | 带标准 frontmatter 的 skill 定义（name/description），供支持 skill 格式的 agent（Claude Code 的 skills、WorkBuddy 等）直接加载。 |
| `references/` | 方法论、命令清单、报告模板，与 agent 无关。 |

**最省事**：`python install.py --all`，安装器会检测本机已装的 agent 并把入口写到它的配置文件（见方式 B）。各 agent 的配置文件只需包含一个指向本项目文档的指针，方法论正文始终只有一份，改一处全局生效。

**手动配置**（你的 agent 不在自动列表里时）：

- 支持 `AGENTS.md` 约定的 agent → 把本项目 `AGENTS.md` 内容放进项目根的 `AGENTS.md`。
- 支持 skill 目录的 agent → 把整个项目目录放进它的 skills 目录（如 `~/.workbuddy/skills/fund-optimal-plan/`），agent 加载 `SKILL.md` 即可。
- 其它 → 把 `AGENTS.md` 内容粘进该 agent 的项目级指令文件（如 `CONVENTIONS.md`、`.cursor/rules/`），并保留对本项目的路径引用。

触发词见 `SKILL.md` frontmatter：调仓、换仓、基金方案、持仓分析、加仓减仓、再平衡等。

> **重要**：agent 配置文件里写的是「指针」，真正的工作流文档在本项目内。移动或删除项目目录后，agent 会读不到 `SKILL.md` / `references/`—— reinstall 或更新路径即可。

---

## 项目结构

```
fund-optimal-plan/
├── README.md                    # 本文件（新人从这里开始）
├── AGENTS.md                    # agent 无关的通用工作流入口
├── LICENSE                      # MIT + 投资免责声明
├── pyproject.toml               # pip 安装 + fundplan 命令定义
├── requirements.txt             # 手动安装用的依赖清单
├── install.py                   # 一键安装器（依赖 + agent 配置）
├── .gitignore                   # 忽略运行时产物与敏感数据
├── SKILL.md                     # skill 格式定义（frontmatter + 工作流正文）
├── scripts/
│   └── pipeline.py              # 唯一入口：全部数据层与校验层（17 子命令）
├── references/
│   ├── quickstart.md            # 快速开始 + 规格写法
│   ├── cli.md                   # ttskill/akshare 调用细节、参数枚举
│   ├── methodology.md           # 决策方法论、新闻映射、方案范式
│   └── report-template.md       # 报告模板与写作要点
├── examples/
│   ├── 00_news.example.json     # 新闻门禁产物示例（脱敏）
│   └── 06_spec.example.json     # 决策规格示例（脱敏）
└── fund_run/                    # 运行时工作目录（.gitignore 忽略，不入库）
```

运行产物（不入库）：`00_news.json` ~ `09_verify.json`、`03_nav.pkl`、`_cache_screen.json`、`fund_history/`（个人持仓历史，隐私数据）。

---

## 常见问题

| 现象 | 原因与处理 |
|---|---|
| `cli_login_required` | ttskill 登录失效，执行 `ttskill login --env prod` |
| `找不到 ttskill CLI` | 设置 `TTSKILL_BIN` 或把 CLI 放进 PATH |
| `pip install pypfopt` 报错 | 用 Python 3.10+；HRP 的 scipy 兼容脚本已内置 monkeypatch |
| MaxSharpe 失败 | 无风险利率高于全部资产预期收益，脚本自动降级 rf 档位 |
| 条件选基 502 | 参数过重，脚本自动降级重试；也可减少筛选条件 |
| 回测报「缺净值数据」 | 方案引用了未抓净值的标的，按提示 `nav --codes <代码>` 补拉 |
| 某基金费率 0.00% | 该代码未在费率表，执行 `fees --codes <代码>` 补拉 |
| `verify` 不守恒 | 检查 `06_spec.json` 的 `equity_total` / `core` 加总是否等于真实持仓 |

更完整的排查表见 `SKILL.md` §5。

---

## 已知限制

- **ttskill 为专有依赖**：账户数据依赖需登录的天天基金 CLI，无法开源替代；无账号者只能手写持仓跑半程。
- **数据滞后**：基金净值 T+1、QDII T+2，当日行情不能立刻反映到净值；新闻先行用于部分弥补。
- **akshare 接口变动**：东方财富接口偶有下线/改名（如 `fund_net_value_em` 已下线），需跟版本更新。
- **小规模资金受限**：10 元起投、QDII 单日限购等约束无法在回测里完全建模，方案需人工落地微调；账外现金申购已有持仓的操作请在平台手动完成。
- **不做点位预测**：新闻只做方向校准，改不了数量级。

---

## 许可

MIT License（见 [LICENSE](LICENSE)）。

**投资免责声明**：本项目仅供学习与研究使用，不构成任何投资建议。基金投资有风险，过往业绩不代表未来表现。使用本工具产生的一切决策与后果，由使用者自行承担。
