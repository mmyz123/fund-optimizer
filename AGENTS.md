# AGENTS.md · 给任意 AI Agent 的项目入口

本文件是**agent 无关的通用入口**。无论你使用 Claude Code、Cursor、Codex、Gemini CLI、Cline、WorkBuddy 还是其它支持读取项目级指令文件的 agent，都按本文件理解为这个项目干活。

**你的任务**：用户问「基金该怎么调仓 / 买什么卖什么 / 持仓分析 / 加仓减仓 / 再平衡」时，按下面的工作流调用脚本，产出一份可执行的 Markdown 报告。脚本不替你做判断，判断由你（agent）结合量化诊断 + 当日新闻 + 用户风险偏好完成。

---

## 1. 先读文档（按顺序，别跳过）

读完再动手。四份文档各管一块，不要凭常识替代：

| 文件 | 什么时候读 |
|---|---|
| `SKILL.md` | **总纲**：工作流顺序、门禁、三层配置结构、输出契约、常见问题。先读它建立全局观。 |
| `references/quickstart.md` | 要跑完整流程时：命令序列 + `06_spec.json` 怎么写。 |
| `references/methodology.md` | 要做判断时：新闻映射、量化判据、六问+情景+对账+自我证伪、样本外读法、历史复用纪律。 |
| `references/report-template.md` | 要写报告时：固定结构 + 写作检查清单。 |
| `references/cli.md` | 遇到接口报错/参数疑问时：ttskill 与 akshare 的调用细节、枚举值、字段结构。 |

命令中的 `pipeline.py` 指 `scripts/pipeline.py`（pip 安装后也可用 `fundplan` 命令替代）。所有命令都要带 `--workdir <目录>`，建议每天一个目录（如 `./fund_opt_YYYYMMDD`）。

## 2. 环境自检（第一次或与用户环境不符时）

```bash
python scripts/pipeline.py --workdir ./fund_run doctor
```

确认 `pandas / numpy / akshare / scipy / pypfopt` 为 OK、ttskill 已登录（`is_expired: false`）。缺依赖就 `pip install -r requirements.txt`；ttskill 登录失效让用户执行 `ttskill login --env prod`（扫码，30 天有效）。详见 `README.md`「依赖与环境」。

## 3. 工作流（顺序不可颠倒）

```
阶段 0  新闻先行   你用联网搜索检索当日新闻 → 写 00_news.json → news-check 门禁（强制，先于一切）
阶段 1  数据采集   collect（持仓 → 候选池 → 净值 → 费率 → 量化诊断）
阶段 2  详尽分析   screen（4433+经理筛选）+ profile（9 角度记分卡）
阶段 3  深度思考   你写 06_spec.json（六问 + 情景 + 对账 + 自我证伪）
阶段 4  方案验证   schemes → oos → backtest → plan → verify（必须全绿）
阶段 5  归档复用   archive 固化 → history 跨日续接
```

具体命令见 `references/quickstart.md`。每一步的产物都落在 `--workdir` 指定的目录，可单独重跑。

**铁律**：
- 新闻必须**当天检索**、覆盖全部持仓，不得复用旧新闻——`news-check` 会拦截。
- 每次出方案前先 `history` + `history --drift`，看上次决定了什么、账户实际动了什么。
- `verify` 全绿后**立刻 `archive`**，否则跨日留痕就丢了。
- 金额单位全程统一（元或万元二选一），**绝不能混用**；用户若说「元」，全程按元。详见 README「金额单位」。

## 4. 判断层：你负责的部分

脚本只给数字，不给结论。你要做：

1. 读 `00_news.json`（方向）+ `05b_profile.json`（9 角度）+ `05_analysis.json`（量化）+ 用户风险偏好。
2. 按 `methodology.md` §10 对每个「卖/减/留/买」回答六问，写成 `06_spec.json`。
3. 结构用三层：固定底仓 `core` + 主题卫星 `satellites` + 固收压舱 `solid`，外加可选 `new_equity`；`variants` 生成保守/均衡/进取梯度。
4. 写报告：严格套 `references/report-template.md`，每个数字能追溯到 JSON，主动写出已知弱点，**不给涨跌点位、不写「稳赚」**。

## 5. 输出

最终交付**一份 Markdown 报告**（.md，禁 HTML）：含结论速览、逐只买卖清单、效果对比、分年度拆解、新闻依据、执行前必看、弱点与免责。报告写到 `--workdir` 目录，然后 `archive --report <报告文件名>`。

## 6. 边界

这是方向性配置建议，不是投资建议。不预测点位、不替用户下单、不保证收益。用户可能资金量很小（几百元）且有 10 元起投 / 单日限购约束——方案要给可执行的清单，也要诚实说明小额下收益有限。
