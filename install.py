#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fund-optimal-plan 一键安装器。

做两件事：
  1. 用 pip 安装 Python 依赖 + 注册 `fundplan` 命令。
  2. 检测本机已装的 AI agent，把 AGENTS.md 工作流入口部署到对应位置，
     让这些 agent 读项目时能自动按本工作流干活。

用法：
    python install.py                    # 交互：自动检测 + 询问
    python install.py --all              # 部署到所有检测到的 agent（无需交互）
    python install.py --agent claude     # 只部署到指定 agent
    python install.py --agents           # 列出所有支持的 agent 及检测状态
    python install.py --skip-deps        # 跳过 pip 安装（离线 / 已装依赖时）
    python install.py --dry-run          # 只打印将要做什么，不实际执行

支持的 agent（配置文件位置）：
    claude-code   ~/.claude/CLAUDE.md
    codex         ~/.codex/AGENTS.md
    gemini-cli    ~/.gemini/GEMINI.md
    cursor        <项目>/.cursor/rules/fund-optimal-plan.mdc
    windsurf      <项目>/.windsurfrules
    cline         <项目>/.clinerules
    aider         <项目>/CONVENTIONS.md
    copilot       <项目>/.github/copilot-instructions.md
    workbuddy     ~/.workbuddy/skills/fund-optimal-plan/（整个 skill 目录）
    generic       仅在当前项目放 AGENTS.md（任何支持该约定的 agent）

设计原则：不覆盖用户已有指令文件——检测到已存在时改为追加带标记的一段，或直接跳过并提示。
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
HOME = Path.home()

# agent key -> 配置
# detect/target 接收 ctx = {"home": Path, "project": Path}，返回 Path。
# 全局 agent 用 ctx["home"]，项目级 agent 用 ctx["project"]。
# 两者都可被命令行参数覆盖（--home / --project），便于自定义安装位与测试隔离。
AGENTS = {
    "claude-code": {
        "name": "Claude Code",
        "detect": lambda c: c["home"] / ".claude",
        "target": lambda c: c["home"] / ".claude" / "CLAUDE.md",
        "mode": "append",
    },
    "codex": {
        "name": "OpenAI Codex",
        "detect": lambda c: c["home"] / ".codex",
        "target": lambda c: c["home"] / ".codex" / "AGENTS.md",
        "mode": "append",
    },
    "gemini-cli": {
        "name": "Gemini CLI",
        "detect": lambda c: c["home"] / ".gemini",
        "target": lambda c: c["home"] / ".gemini" / "GEMINI.md",
        "mode": "append",
    },
    "cursor": {
        "name": "Cursor",
        "detect": lambda c: c["project"] / ".cursor",
        "target": lambda c: c["project"] / ".cursor" / "rules" / "fund-optimal-plan.mdc",
        "mode": "create",
    },
    "windsurf": {
        "name": "Windsurf",
        "detect": lambda c: c["project"] / ".windsurf",
        "target": lambda c: c["project"] / ".windsurfrules",
        "mode": "append",
    },
    "cline": {
        "name": "Cline",
        "detect": lambda c: c["project"] / ".cline",
        "target": lambda c: c["project"] / ".clinerules",
        "mode": "append",
    },
    "aider": {
        "name": "Aider",
        "detect": lambda c: c["project"] / ".aider",  # 只认 .aider 目录；git 仓库不等于装了 Aider
        "target": lambda c: c["project"] / "CONVENTIONS.md",
        "mode": "create",
    },
    "copilot": {
        "name": "GitHub Copilot",
        "detect": lambda c: c["project"] / ".github",
        "target": lambda c: c["project"] / ".github" / "copilot-instructions.md",
        "mode": "append",
    },
    "workbuddy": {
        "name": "WorkBuddy",
        "detect": lambda c: c["home"] / ".workbuddy",
        "target": lambda c: c["home"] / ".workbuddy" / "skills" / "fund-optimal-plan",
        "mode": "skill",
    },
    "generic": {
        "name": "通用（项目级 AGENTS.md）",
        "detect": lambda c: c["project"],
        "target": lambda c: c["project"] / "AGENTS.md",
        "mode": "create",
    },
}

MARK_START = "<!-- BEGIN fund-optimal-plan (managed by install.py) -->"
MARK_END = "<!-- END fund-optimal-plan -->"

POINTER = """
{MARK_START}
## 基金调仓工作流（fund-optimal-plan）

本项目已安装基金组合调仓决策工作流。当用户询问基金调仓 / 买卖清单 / 持仓分析 / 加仓减仓时：

1. 先完整阅读项目内 `{readme}` 与 `{skill}`，按其中工作流执行（新闻先行 → 数据采集 → 详尽分析 → 写决策规格 → 方案验证 → 归档）。
2. 脚本入口：`python {entry} --workdir <目录> <子命令>`；pip 安装后也可用 `fundplan --workdir <目录> <子命令>`。
3. 首次使用先跑 `python {entry} --workdir ./fund_run doctor` 自检环境。
4. 详细方法论、命令清单、报告模板都在项目 `references/` 目录，动手前按需读取。
{MARK_END}
"""


def entry_rel(project: Path) -> str:
    """返回相对项目根可执行的脚本路径描述。"""
    return "scripts/pipeline.py"


def detected(key: str, cfg: dict, ctx: dict) -> bool:
    d = cfg["detect"](ctx)
    return bool(d and d.exists())


def make_pointer(project: Path, skill_rel: str) -> str:
    """生成 agent 配置里的指针段。

    路径一律用**绝对路径**：全局 agent 配置（如 ~/.claude/CLAUDE.md）与项目目录
    不在一处，相对路径会失效。skill_rel 保留兼容参数，实际用 HERE 绝对路径。
    """
    docs = HERE.resolve()
    entry = docs / "scripts" / "pipeline.py"
    return POINTER.format(
        MARK_START=MARK_START,
        MARK_END=MARK_END,
        readme=f"{docs / 'README.md'} 与 {docs / 'SKILL.md'}",
        skill="SKILL.md",
        entry=str(entry),
    )


def write_target(path: Path, content: str, mode: str, dry: bool) -> str:
    """写入配置。返回状态描述。"""
    if mode == "skill":
        if dry:
            return f"[dry-run] 复制项目到 {path}"
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            shutil.rmtree(path)
        shutil.copytree(
            HERE, path,
            ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc", ".venv", "venv", "fund_opt_*", "fund_run"),
        )
        return f"已安装完整 skill 目录 → {path}"

    path.parent.mkdir(parents=True, exist_ok=True)
    if mode == "append" and path.exists():
        text = path.read_text(encoding="utf-8", errors="replace")
        if MARK_START in text:
            return f"已存在托管段，跳过（避免重复）→ {path}"
        if dry:
            return f"[dry-run] 追加工作流段到 {path}"
        with path.open("a", encoding="utf-8") as f:
            f.write("\n" + content.strip() + "\n")
        return f"已追加工作流段 → {path}"

    # create：已存在则提示，不覆盖
    if path.exists():
        if MARK_START in path.read_text(encoding="utf-8", errors="replace"):
            return f"已安装过，跳过 → {path}"
        return f"已存在且非本工具创建，未覆盖 → {path}"
    if dry:
        return f"[dry-run] 创建 {path}"
    path.write_text(content.strip() + "\n", encoding="utf-8")
    return f"已创建 → {path}"


def install_deps(extra_args: list[str], dry: bool) -> bool:
    cmd = [sys.executable, "-m", "pip", "install", "-e", str(HERE)] + extra_args
    print("  $ " + " ".join(cmd))
    if dry:
        return True
    try:
        subprocess.run(cmd, check=True)
        return True
    except subprocess.CalledProcessError as e:
        print(f"  [!] 依赖安装失败（exit {e.returncode}）。可手动执行：pip install -r requirements.txt")
        return False


def main() -> int:
    ap = argparse.ArgumentParser(description="fund-optimal-plan 一键安装器")
    ap.add_argument("--agents", action="store_true", help="列出所有支持的 agent 及检测状态")
    ap.add_argument("--all", action="store_true", help="部署到所有检测到的 agent")
    ap.add_argument("--agent", action="append", default=[], help="部署到指定 agent（可多次）")
    ap.add_argument("--skip-deps", action="store_true", help="跳过 pip 依赖安装")
    ap.add_argument("--dry-run", action="store_true", help="只打印计划，不实际执行")
    ap.add_argument("--project", default=os.getcwd(), help="项目根目录（默认当前目录），用于放置项目级配置文件")
    ap.add_argument("--home", default=str(HOME), help="用户主目录（默认 ~/.；全局 agent 配置写在这里，可自定义或用于测试隔离）")
    ap.add_argument("--minimal", action="store_true", help="只装核心依赖（不含 quantstats/xalpha）")
    args = ap.parse_args()

    project = Path(args.project).resolve()
    home = Path(args.home).resolve()
    ctx = {"home": home, "project": project}
    print("=" * 78)
    print("fund-optimal-plan 安装器")
    print("=" * 78)
    print(f"  源目录    {HERE}")
    print(f"  项目目录  {project}")
    print(f"  用户主目录 {home}")

    if args.agents:
        print("\n支持的 agent / 检测状态：")
        for key, cfg in AGENTS.items():
            d = cfg["detect"](ctx)
            mark = "✓ 已检测到" if d and d.exists() else "— 未检测到"
            print(f"  {key:<12} {cfg['name']:<24} {mark}  → {cfg['target'](ctx)}")
        return 0

    # 决定目标 agent
    if args.agent:
        targets = [k for k in args.agent if k in AGENTS]
        unknown = [k for k in args.agent if k not in AGENTS]
        if unknown:
            print(f"[!] 未知 agent：{unknown}。可选：{list(AGENTS)}")
            return 2
    elif args.all:
        targets = [k for k, cfg in AGENTS.items() if k != "generic" and detected(k, cfg, ctx)]
        if not targets:
            print("[!] 未检测到任何已知 agent，改用 generic（项目级 AGENTS.md）")
            targets = ["generic"]
    else:
        # 交互：自动检测 + 询问
        found = [k for k, cfg in AGENTS.items() if k != "generic" and detected(k, cfg, ctx)]
        print("\n检测到的 agent：" + (", ".join(found) if found else "无"))
        print("可选：" + ", ".join(AGENTS))
        try:
            ans = input("\n输入 agent 名（逗号分隔，回车=全部检测到的/generic）：").strip()
        except EOFError:
            ans = ""
        if ans:
            targets = [x.strip() for x in ans.split(",") if x.strip() in AGENTS]
        else:
            targets = found or ["generic"]

    targets = list(dict.fromkeys(targets))
    print("\n将部署到：" + ", ".join(f"{k}({AGENTS[k]['name']})" for k in targets))

    # 1. 装依赖
    if not args.skip_deps:
        print("\n[1/2] 安装 Python 依赖 + 注册 fundplan 命令 ...")
        extra = ["[minimal]"] if args.minimal else []
        if not install_deps(extra, args.dry_run):
            return 3
    else:
        print("\n[1/2] 跳过依赖安装（--skip-deps）")

    # 2. 部署 agent 配置
    print("\n[2/2] 部署 agent 工作流入口 ...")
    # 计算 SKILL.md 相对项目根的路径，供指针文件引用
    try:
        skill_rel = os.path.relpath(HERE / "SKILL.md", start=project).replace("\\", "/")
    except ValueError:
        skill_rel = "SKILL.md"

    pointer = make_pointer(project, skill_rel)
    ok = True
    for key in targets:
        cfg = AGENTS[key]
        target = cfg["target"](ctx)
        if cfg["mode"] == "skill":
            # skill 模式部署完整项目副本，不需要指针文件
            res = write_target(target, "", "skill", args.dry_run)
        else:
            res = write_target(target, pointer, cfg["mode"], args.dry_run)
        print(f"  [{key:<12}] {res}")

    print("\n" + "=" * 78)
    print("完成。验证：")
    print("  fundplan --help")
    print("  fundplan --workdir ./fund_run doctor")
    print("\n注意：agent 配置文件写入的是『指针』，实际工作流文档仍在本项目内——")
    print("      请勿删除或移动本项目目录，否则 agent 读不到 SKILL.md / references/。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
