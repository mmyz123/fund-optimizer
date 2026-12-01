# -*- coding: utf-8 -*-
"""
基金组合诊断与调仓决策流水线。

子命令（每个子命令把结果写成 JSON 到 --workdir，便于分步检视与复跑）：
    doctor      环境自检（解释器 / 依赖 / ttskill 登录态）
    holdings    拉取真实账户持仓（ttskill ACCOUNT_HOLDING）
    candidates  条件选基扩候选池（ttskill TTFUND_CONDITION_SELECT）
    nav         拉取基金净值序列（akshare）
    fees        拉取申购/赎回费率与交易状态（akshare）
    analyze     风险指标 + 相关性重叠簇 + 组合优化（pypfopt）
    news-check  新闻先行门禁（校验 00_news.json 是否当日/完整/全覆盖）
    profile     多角度详尽记分卡
    schemes     由决策规格生成多套方案
    oos         样本外验证
    backtest    多方案回测对比（近1年 / 全样本 / 分年度）
    plan        由选定方案推导逐只操作清单
    verify      最终方案的资金守恒 + 交易成本校验
    screen      候选增强：4433 业绩排名 + 经理筛选（investool 方法论，可开关）
    archive     把当日方案固化进持久历史库（逐只买卖 + 持仓基线 + 校验）
    history     读取历史库：台账 / 与上一版差异 / 单只轨迹 / 持仓漂移 / 累计成本

所有金额单位统一为「万元」。所有净值序列以交易日为索引。
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import pickle
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta

import pandas as pd

# Windows 控制台中文输出
if hasattr(sys.stdout, "buffer"):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

TRADING_DAYS = 243


# ----------------------------------------------------------------------------
# 路径与运行环境
# ----------------------------------------------------------------------------
def default_workdir() -> str:
    return os.path.join(os.getcwd(), "fund_run")


def workdir_of(args) -> str:
    wd = getattr(args, "workdir", None) or default_workdir()
    os.makedirs(wd, exist_ok=True)
    return os.path.abspath(wd)


def out_path(wd: str, name: str) -> str:
    return os.path.join(wd, name)


def save_json(wd: str, name: str, obj) -> str:
    p = out_path(wd, name)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1, default=str)
    print(f"[saved] {p}")
    return p


def load_json(wd: str, name: str, default=None):
    p = out_path(wd, name)
    if not os.path.exists(p):
        if default is None:
            raise SystemExit(f"[!] 缺少文件 {p}，请先执行对应子命令")
        return default
    with open(p, encoding="utf-8") as f:
        return json.load(f)


# ----------------------------------------------------------------------------
# ttskill CLI 封装
# ----------------------------------------------------------------------------
def find_ttskill() -> str | None:
    """定位 ttskill CLI。优先级：环境变量 > LOCALAPPDATA 标准路径 > PATH。"""
    env = os.environ.get("TTSKILL_BIN")
    cands = [env] if env else []
    local = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    cands += [
        os.path.join(local, "TTFund", "ttskill-base", "bin", "ttskill.cmd"),
        os.path.join(local, "TTFund", "ttskill-base", "bin", "ttskill"),
        os.path.join(os.path.expanduser("~"), ".ttskill", "bin", "ttskill"),
    ]
    for c in cands:
        if c and os.path.exists(c):
            return c
    # PATH 兜底
    from shutil import which
    return which("ttskill") or which("ttskill.cmd")


def run_ttskill(args, timeout: int = 180) -> str:
    exe = find_ttskill()
    if not exe:
        raise SystemExit("[!] 找不到 ttskill CLI，请安装天天基金客户端或设置环境变量 TTSKILL_BIN")
    cmd = (["cmd", "/c", exe] if os.name == "nt" else [exe]) + list(args)
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=timeout)
    return p.stdout or ""


def ttskill_invoke(skill_id: str, action: str, body: dict, wd: str | None = None) -> dict:
    """调用业务包并解析 JSON。返回 dict；失败时抛 SystemExit 并打印原文。"""
    body_file = None
    try:
        import tempfile
        fd, body_file = tempfile.mkstemp(suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(body, f, ensure_ascii=False)
        args = ["invoke", skill_id, "--action", action, "--body", body_file]
        raw = run_ttskill(args)
    finally:
        if body_file and os.path.exists(body_file):
            os.remove(body_file)

    raw = (raw or "").strip()
    if not raw:
        raise SystemExit(f"[!] {skill_id}/{action} 无输出。请确认 ttskill 已登录：ttskill login --env prod")
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        # 部分版本会把日志混入 stdout，尝试从第一个 { 起截取
        i = raw.find("{")
        if i >= 0:
            try:
                return json.loads(raw[i:])
            except json.JSONDecodeError:
                pass
        raise SystemExit(f"[!] {skill_id}/{action} 返回非 JSON：\n{raw[:1500]}")


def ttskill_body(skill_id: str, action: str, body: dict) -> dict:
    """返回 data.raw_result.body，附带登录态缺失检测。"""
    d = ttskill_invoke(skill_id, action, body)
    txt = json.dumps(d, ensure_ascii=False)
    if "cli_login_required" in txt or "login_required" in txt:
        raise SystemExit("[!] ttskill 登录态失效。请执行：ttskill login --env prod（扫码授权，30 天有效）")
    if d.get("code") not in (0, None) and "raw_result" not in txt:
        raise SystemExit(f"[!] {skill_id}/{action} 失败：{d.get('message')}")
    node = d.get("data", {}).get("raw_result", {})
    return node.get("body", {}) or {}


# ----------------------------------------------------------------------------
# akshare 封装
# ----------------------------------------------------------------------------
def ak():
    import akshare
    return akshare


# ----------------------------------------------------------------------------
# 基金份额归并（A/C/B 份额去重）
# ----------------------------------------------------------------------------
_SHARE_CLASS_MAP = None


def share_class_map() -> dict:
    """基金代码 -> 归并键（同一投资组合的不同份额共用一个键）。

    依据 akshare 的 fund_name_em「拼音缩写」字段：同一只基金的 A/C/B 份额
    拼音缩写仅末位不同（...HHA / ...HHC / ...HQB），去掉末位后即为归并键。
    归并键缺失时回退到「名称去掉末尾份额字母」。
    """
    global _SHARE_CLASS_MAP
    if _SHARE_CLASS_MAP is not None:
        return _SHARE_CLASS_MAP
    m = {}
    try:
        A = ak()
        df = A.fund_name_em()
        for _, r in df.iterrows():
            code = str(r.get("基金代码", "")).strip()
            if not code:
                continue
            py = str(r.get("拼音缩写", "") or "").strip()
            name = str(r.get("基金简称", "") or "").strip()
            if py:
                key = py[:-1] if len(py) > 2 and py[-1] in "ABCDE" else py
            else:
                key = re.sub(r"[ABCDE]$", "", name) or name
            m[code] = {"key": key, "class": py[-1] if py else "",
                       "name": name, "type": str(r.get("基金类型", "") or "")}
    except Exception as e:
        print(f"  [warn] 份额归并表获取失败，改用名称回退：{type(e).__name__}: {str(e)[:80]}")
        m = {}
    _SHARE_CLASS_MAP = m
    return m


def dedupe_share_classes(items: list) -> tuple:
    """对候选列表做份额去重。

    返回 (保留列表, 被折叠列表)。同一归并键下只保留一个代表份额：
    优先 A 类（费率低、无销售服务费），其次规模大者。
    """
    if not items:
        return items, []
    smap = share_class_map()
    groups = {}
    for it in items:
        code = str(it.get("code", ""))
        info = smap.get(code)
        if info:
            it["share_class"] = info["class"]
            it["group_key"] = info["key"]
            it["fund_type"] = info["type"] or it.get("fund_type")
        else:
            it["share_class"] = ""
            it["group_key"] = re.sub(r"[ABCDE]$", "", str(it.get("name", ""))) or code
        groups.setdefault(it["group_key"], []).append(it)

    def rank(it):
        cls = it.get("share_class", "")
        size = it.get("size") or 0
        try:
            size = float(size)
        except (TypeError, ValueError):
            size = 0
        # A 类优先，其次规模大者优先
        return (0 if cls in ("A", "") else 1, -size)

    kept, folded = [], []
    for key, g in groups.items():
        g.sort(key=rank)
        rep = g[0]
        kept.append(rep)
        if len(g) > 1:
            rep["share_class_siblings"] = [x["code"] for x in g[1:]]
            for x in g[1:]:
                x["folded_into"] = rep["code"]
                folded.append(x)
    def _num(v):
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    kept.sort(key=lambda x: -(_num(x.get("ret_1y")) if _num(x.get("ret_1y")) is not None else -99))
    return kept, folded


def parse_pct(s) -> float | None:
    """'1.50%' -> 0.015 ; '0.08' -> 0.0008（百分比数值）；无法解析返回 None。"""
    if s is None:
        return None
    t = str(s).strip().replace(",", "")
    if t in ("", "--", "nan", "None"):
        return None
    has_pct = "%" in t
    t = t.replace("%", "").strip()
    m = re.search(r"-?\d+(\.\d+)?", t)
    if not m:
        return None
    v = float(m.group())
    if has_pct:
        return v / 100.0
    return v / 100.0  # 手续费列本身就是百分比数值


# ----------------------------------------------------------------------------
# 统计工具
# ----------------------------------------------------------------------------
def risk_stats(ret) -> dict:
    """日收益序列 -> 风险/收益指标。"""
    import numpy as np
    import pandas as pd

    if ret is None:
        return {}
    ret = ret.dropna()
    if len(ret) < 25:
        return {}
    cum = (1 + ret).cumprod()
    yrs = len(ret) / TRADING_DAYS
    if yrs <= 0:
        return {}
    cagr = cum.iloc[-1] ** (1 / yrs) - 1
    mdd = ((cum.cummax() - cum) / cum.cummax()).max()
    vol = ret.std() * np.sqrt(TRADING_DAYS)
    shp = (ret.mean() * TRADING_DAYS) / vol if (vol and vol > 0 and not pd.isna(vol)) else None
    cal = cagr / mdd if (mdd and mdd > 0 and not pd.isna(mdd)) else None
    dn = ret[ret < 0].std() * np.sqrt(TRADING_DAYS)
    sor = (ret.mean() * TRADING_DAYS) / dn if (dn and dn > 0 and not pd.isna(dn)) else None
    return {
        "CAGR": float(cagr), "MDD": float(mdd), "Vol": float(vol),
        "Sharpe": None if shp is None else float(shp),
        "Calmar": None if cal is None else float(cal),
        "Sortino": None if sor is None else float(sor),
        "胜率": float((ret > 0).mean()), "样本": int(len(ret)),
    }


def fmt_pct(v, width=8, dash="      -"):
    if v is None:
        return f"{dash:>{width}}"
    return f"{v*100:>{width}.2f}%"


def fmt_num(v, width=8, dash="       -"):
    if v is None:
        return f"{dash:>{width}}"
    return f"{v:>{width}.2f}"


# ----------------------------------------------------------------------------
# 子命令：doctor
# ----------------------------------------------------------------------------
def cmd_doctor(args):
    info = {"python": sys.executable, "workdir": workdir_of(args)}
    print("=" * 100)
    print("【环境自检】")
    print("=" * 100)
    print(f"  解释器        {info['python']}")
    print(f"  Python 版本   {sys.version.split()[0]}")
    for mod in ["pandas", "numpy", "akshare", "pypfopt", "quantstats", "xalpha", "scipy"]:
        try:
            m = __import__(mod)
            print(f"  {mod:<12} OK  {getattr(m, '__version__', '')}")
            info[mod] = True
        except Exception as e:
            print(f"  {mod:<12} 缺失 ({type(e).__name__})")
            info[mod] = False
    exe = find_ttskill()
    print(f"  ttskill CLI   {exe or '未找到'}")
    info["ttskill"] = exe
    if exe:
        st = run_ttskill(["status", "--json"])
        print("  登录态        " + (st.strip().replace("\n", " ")[:300] or "无状态输出"))
        info["status"] = st.strip()[:500]
    print(f"  工作目录      {info['workdir']}")
    save_json(workdir_of(args), "00_doctor.json", info)
    return info


# ----------------------------------------------------------------------------
# 子命令：holdings
# ----------------------------------------------------------------------------
def cmd_holdings(args):
    wd = workdir_of(args)
    print("拉取账户持仓明细 ...")
    b1 = ttskill_body("ACCOUNT_HOLDING", "holding_list", {})
    rows = b1.get("holding_list_result") or []
    b2 = ttskill_body("ACCOUNT_HOLDING", "holding_total", {})

    funds, cash = [], []
    for r in rows:
        code = str(r.get("fundCode") or "").strip()
        name = str(r.get("fundName") or "").strip()
        val = float(r.get("assetValue") or 0)
        ptype = str(r.get("ptype") or "").strip()
        item = {
            "code": code, "name": name, "value": val, "ptype": ptype,
            "hold_profit": r.get("holdProfit"), "profit_rate": r.get("holdProfitRate"),
        }
        if ptype == "hqb" or code.lower() == "hqb":
            item["role"] = "cash"
            cash.append(item)
        else:
            item["role"] = "fund"
            item["profit_rate_pct"] = parse_pct(r.get("holdProfitRate"))
            funds.append(item)

    tot = b2.get("holding_total_result") or {}
    result = {
        "fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "total": float(tot.get("total") or 0),
        "breakdown": {k: float(v or 0) for k, v in tot.items() if k != "total"},
        "fund_total": float(tot.get("fund") or sum(f["value"] for f in funds)),
        "cash_total": float(tot.get("hqb") or sum(c["value"] for c in cash)),
        "funds": funds,
        "cash": cash,
    }
    print(f"\n总资产 {result['total']:.2f} 万 | 基金 {result['fund_total']:.2f} 万 | "
          f"现金类 {result['cash_total']:.2f} 万 | 基金 {len(funds)} 只")
    print("-" * 100)
    print(f"{'代码':<9}{'名称':<34}{'市值(万)':>11}{'持有收益':>12}{'收益率':>10}")
    for f in funds:
        print(f"{f['code']:<9}{f['name'][:32]:<34}{f['value']:>11.2f}"
              f"{str(f['hold_profit']):>12}{str(f['profit_rate']):>10}")
    for c in cash:
        print(f"{c['code']:<9}{c['name'][:32]:<34}{c['value']:>11.2f}{'现金类':>12}{'':>10}")
    save_json(wd, "01_holdings.json", result)
    return result


# ----------------------------------------------------------------------------
# 子命令：candidates
# ----------------------------------------------------------------------------
PRESETS = {
    "solidplus": {
        "desc": "固收+稳健池：混合偏债 + 混合二级债",
        "body": {"pageIndex": 1, "pageNum": 50, "rsbType": "002003,003004",
                 "stageSyl": "6_0-30", "stageMaxReturn": "6_0-6", "establishPeriod": "4",
                 "orderField": "5_6_-1", "isBuy": "1"},
        "rank": "SYL_Y",
    },
    "purebond": {
        "desc": "纯债底仓：长债 + 中短债 + 混合一级债",
        "body": {"pageIndex": 1, "pageNum": 50, "rsbType": "003001,003002,003003",
                 "stageSyl": "6_0-30", "stageMaxReturn": "6_0-2", "establishPeriod": "4",
                 "orderField": "5_6_-1", "isBuy": "1"},
        "rank": "SYL_Y",
    },
    "balanced": {
        "desc": "平衡型：混合平衡 + 混合偏股（进攻增强）",
        "body": {"pageIndex": 1, "pageNum": 50, "rsbType": "002002,002001",
                 "stageSyl": "6_0-30", "establishPeriod": "3", "orderField": "5_6_-1",
                 "isBuy": "1"},
        "rank": "SYL_Y",
    },
    "index": {
        "desc": "指数型：宽基 + 海外股票指数",
        "body": {"pageIndex": 1, "pageNum": 50, "rsfType": "000",
                 "stageSyl": "6_0-30", "establishPeriod": "3", "orderField": "5_6_-1",
                 "isBuy": "1"},
        "rank": "SYL_Y",
    },
    "all": {
        "desc": "全量（不带风险筛选，用于查特定代码）",
        "body": {"pageIndex": 1, "pageNum": 50},
        "rank": "SYL_Y",
    },
}


def cmd_candidates(args):
    wd = workdir_of(args)
    presets = getattr(args, "preset", None) or ["solidplus"]
    fcode = getattr(args, "fcode", None)
    top = getattr(args, "top", 15)
    out = {"fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "pools": {}}

    for pname in presets:
        if pname not in PRESETS:
            raise SystemExit(f"[!] 未知 preset：{pname}，可选 {list(PRESETS)}")
        cfg = PRESETS[pname]
        body = dict(cfg["body"])
        if fcode:
            body["fcode"] = fcode
        print(f"\n拉取候选池 [{pname}] {cfg['desc']} ...")
        try:
            b = ttskill_body("TTFUND_CONDITION_SELECT", "query", body)
        except SystemExit as e:
            print(f"  [!] {e}")
            print("  [!] 降级：精简参数重试")
            b = ttskill_body("TTFUND_CONDITION_SELECT", "query",
                             {"pageIndex": 1, "pageNum": 30, **({"fcode": fcode} if fcode else {})})
        data = b.get("Data") or []
        total = b.get("TotalCount")
        items = []
        for x in data:
            info = x.get("info") or {}
            items.append({
                "code": x.get("fundCode"), "name": x.get("fundName"),
                "company": x.get("company"), "fund_type": x.get("fundtype"),
                "rsf_type": x.get("rsfType"), "rsb_type": x.get("rsbType"),
                "establish_date": x.get("establishDate"), "size": x.get("fundSize"),
                "risk_level": x.get("riskLevel"),
                "ret_1y": info.get("SYL_Y"), "mdd_1y": info.get("MAXRETRA_Y"),
                "vol_1y": info.get("ANSTDDEV_Y"), "sharpe_1y": info.get("SHARP1"),
                "calmar_1y": info.get("CALMAR1"),
            })
        pool = {"preset": pname, "desc": cfg["desc"], "total_count": total,
                "rank_field": cfg["rank"], "items": items}
        # 份额去重：同一投资组合的 A/C/B 份额只保留一个代表
        kept, folded = dedupe_share_classes(items)
        pool["items"] = kept
        pool["folded_share_classes"] = [
            {"code": x["code"], "name": x["name"], "folded_into": x["folded_into"]}
            for x in folded]
        out["pools"][pname] = pool
        print(f"  池内总数 {total}，本页 {len(items)} 只 -> 份额去重后 {len(kept)} 只"
              + (f"（折叠 {len(folded)} 个重复份额）" if folded else ""))
        # 规模过小提示：<5000 万的单只基金承载大额资金有清盘/流动性风险
        small = [it for it in kept
                 if isinstance(it.get("size"), (int, float)) and it["size"] < 5e7]
        if small:
            print(f"  [!] 规模 <0.5 亿的候选 {len(small)} 只（承载大额资金需谨慎）："
                  + "、".join(f"{x['code']}({x['size']/1e8:.2f}亿)" for x in small[:8]))
        for it in kept[: top]:
            sz = it.get("size")
            sz = f"{sz/1e8:.2f}亿" if isinstance(sz, (int, float)) else "?"
            print(f"    {it['code']} {it['name'][:26]:<28} 1y={str(it['ret_1y']):>7} "
                  f"MDD={str(it['mdd_1y']):>7} vol={str(it['vol_1y']):>7} shp={str(it['sharpe_1y']):>7} "
                  f"规模={sz}")
    save_json(wd, "02_candidates.json", out)
    return out


# ----------------------------------------------------------------------------
# 子命令：screen（可选增强层 · 移植自 investool 的 4433 法则 + 基金经理筛选）
# ----------------------------------------------------------------------------
# 把 investool 的「4433 业绩排名筛选 + 基金经理筛选」方法论移植为可开关的候选池
# 增强层。默认不运行；仅在显式调用时执行，不影响 candidates/collect/schemes 等
# 既有流程（不替换现有风险优化逻辑，只作为附加质量信号，供写 06_spec.json 参考）。
#
# 4433 法则（同类型基金内排名，分位越高=收益越好）：
#   长周期(4)：近1年 / 近2年 / 近3年 / 今年来 均位于同类型前 1/4（pct >= 0.75）
#   短周期(3)：近6月 / 近3月 均位于同类型前 1/3（pct >= 0.667）
#   ※ akshare fund_open_fund_rank_em 不含「近5年」，长周期按 1/2/3年+今年来 近似，
#     缺失的近5年维度在 summary 中明确标注（即「4433-minus-5y」）。
# 基金经理筛选（沿用 investool 规则）：
#   从业 >= 8 年 且 现任管理规模 >= 60 亿 且 在管基金 <= 10 只。
_SCREEN_PERIODS = {
    "long": ["近1年", "近2年", "近3年", "今年来"],
    "short": ["近6月", "近3月"],
}
_SCREEN_LONG_PCT = 0.75
_SCREEN_SHORT_PCT = 0.667
_MGR_MIN_TENURE_Y = 8.0
_MGR_MIN_AUM_YI = 60.0
_MGR_MAX_COUNT = 10


def _screen_target_codes(wd, args) -> list:
    if getattr(args, "codes", None):
        return [c.strip() for c in args.codes.split(",") if c.strip()]
    codes = []
    cand = load_json(wd, "02_candidates.json", {})
    for pool in cand.get("pools", {}).values():
        for it in pool.get("items", []):
            if it.get("code"):
                codes.append(str(it["code"]))
    h = load_json(wd, "01_holdings.json", {})
    for f in h.get("funds", []):
        if f.get("code"):
            codes.append(str(f["code"]))
    seen, uniq = set(), []
    for c in codes:
        if c not in seen:
            seen.add(c)
            uniq.append(c)
    return uniq


def _load_screen_data(wd, fresh=False):
    """拉取并缓存排名/类型/经理数据；返回 (rank_df, type_map, mgr_map)。"""
    if not fresh and os.path.exists(out_path(wd, "_cache_screen.json")):
        d = load_json(wd, "_cache_screen.json")
        rank_df = pd.DataFrame(d["rank"])
        type_map = {str(k): v for k, v in d["type_map"].items()}
        mgr_map = d["mgr_map"]
        print(f"[screen] 复用缓存（{len(rank_df)} 只基金排名）")
        return rank_df, type_map, mgr_map

    A = ak()
    print("[screen] 拉取全市场开放式基金排名（akshare fund_open_fund_rank_em）...")
    df = A.fund_open_fund_rank_em(symbol="全部")
    df = df.rename(columns={"基金代码": "code"})
    df["code"] = df["code"].astype(str).str.strip()
    period_all = ["近1周", "近1月", "近3月", "近6月", "近1年", "近2年", "近3年", "今年来"]
    for col in period_all:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col].astype(str).str.replace("%", "", regex=False),
                                   errors="coerce")
    print("[screen] 拉取基金类型映射（akshare fund_name_em）...")
    nm = A.fund_name_em()
    type_map = {str(r.get("基金代码", "")).strip(): r.get("基金类型")
                for _, r in nm.iterrows()}
    df["类型"] = df["code"].map(type_map).fillna("未分类")
    # 同类型百分位排名（越高收益 -> 越高分位；前1/4 = >=0.75）
    for col in period_all:
        if col in df.columns:
            df["pct_" + col] = df.groupby("类型")[col].rank(pct=True, na_option="keep")
    print("[screen] 拉取基金经理表（akshare fund_manager_em）...")
    mg = A.fund_manager_em()
    mg["code"] = mg["现任基金代码"].astype(str).str.strip()
    mg["tenure_y"] = pd.to_numeric(mg["累计从业时间"], errors="coerce") / 365.0
    mg["aum_yi"] = pd.to_numeric(mg["现任基金资产总规模"], errors="coerce")
    mg["best_ret"] = pd.to_numeric(mg["现任基金最佳回报"], errors="coerce")
    mg["managed_count"] = mg.groupby("姓名")["code"].transform("count")
    mgr_map = {}
    for _, r in mg.iterrows():
        mgr_map.setdefault(r["code"], []).append({
            "name": r.get("姓名"), "company": r.get("所属公司"),
            "tenure_y": (None if pd.isna(r["tenure_y"]) else round(float(r["tenure_y"]), 1)),
            "aum_yi": (None if pd.isna(r["aum_yi"]) else round(float(r["aum_yi"]), 2)),
            "best_ret": (None if pd.isna(r["best_ret"]) else round(float(r["best_ret"]), 2)),
            "managed_count": int(r["managed_count"]),
        })
    save_json(wd, "_cache_screen.json",
              {"rank": df.to_dict(orient="records"), "type_map": type_map, "mgr_map": mgr_map})
    return df, type_map, mgr_map


def _screen_one(code, rank_df, type_map, mgr_map):
    row = rank_df[rank_df["code"] == code]
    rec = {"code": code, "found": bool(len(row))}
    if not len(row):
        rec["note"] = "排名表中未找到（可能已退市/非开放式）"
        return rec
    row = row.iloc[0]
    long_pcts = {p: row.get("pct_" + p, float("nan")) for p in _SCREEN_PERIODS["long"]}
    short_pcts = {p: row.get("pct_" + p, float("nan")) for p in _SCREEN_PERIODS["short"]}
    long_ok = all((not pd.isna(v)) and v >= _SCREEN_LONG_PCT for v in long_pcts.values())
    short_ok = all((not pd.isna(v)) and v >= _SCREEN_SHORT_PCT for v in short_pcts.values())
    rec["type"] = row.get("类型")
    rec["ret"] = {p: (None if pd.isna(row.get(p)) else round(float(row.get(p)), 2))
                  for p in ["近1年", "近2年", "近3年", "今年来", "近6月", "近3月"]}
    rec["pct"] = {p: (None if pd.isna(v) else round(float(v), 3))
                  for p, v in {**long_pcts, **short_pcts}.items()}
    rec["pass_4433_long"] = bool(long_ok)
    rec["pass_4433_short"] = bool(short_ok)
    rec["pass_4433"] = bool(long_ok and short_ok)
    mgrs = mgr_map.get(code, [])
    rec["managers"] = mgrs
    mgr_ok = False
    for m in mgrs:
        ok = (m.get("tenure_y") is not None and m["tenure_y"] >= _MGR_MIN_TENURE_Y
              and m.get("aum_yi") is not None and m["aum_yi"] >= _MGR_MIN_AUM_YI
              and m.get("managed_count", 99) <= _MGR_MAX_COUNT)
        m["pass"] = bool(ok)
        if ok:
            mgr_ok = True
    rec["pass_manager"] = bool(mgr_ok)
    rec["pass_both"] = bool(rec["pass_4433"] and rec["pass_manager"])
    return rec


def cmd_screen(args):
    wd = workdir_of(args)
    codes = _screen_target_codes(wd, args)
    if not codes:
        raise SystemExit("[!] 没有可筛选的代码，请先跑 candidates/holdings 或用 --codes")
    print(f"# 候选增强筛选（investool 4433 + 经理筛选）：共 {len(codes)} 只")
    rank_df, type_map, mgr_map = _load_screen_data(wd, args.fresh)
    results = [_screen_one(c, rank_df, type_map, mgr_map) for c in codes]
    found = [r for r in results if r.get("found")]
    pass4433 = [r for r in found if r["pass_4433"]]
    passmgr = [r for r in found if r["pass_manager"]]
    both = [r for r in found if r.get("pass_both")]
    out = {
        "fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source": "akshare fund_open_fund_rank_em / fund_name_em / fund_manager_em"
                  "（移植自 investool 4433 法则 + 基金经理筛选）",
        "thresholds": {
            "4433_long_pct": _SCREEN_LONG_PCT, "4433_short_pct": _SCREEN_SHORT_PCT,
            "mgr_min_tenure_y": _MGR_MIN_TENURE_Y, "mgr_min_aum_yi": _MGR_MIN_AUM_YI,
            "mgr_max_count": _MGR_MAX_COUNT,
            "note": "近5年维度 akshare 排名接口不含，已省略（4433-minus-5y）",
        },
        "summary": {
            "total": len(codes), "found": len(found),
            "pass_4433": len(pass4433), "pass_manager": len(passmgr),
            "pass_both": len(both),
            "pass_4433_codes": [r["code"] for r in pass4433],
            "pass_manager_codes": [r["code"] for r in passmgr],
            "pass_both_codes": [r["code"] for r in both],
        },
        "results": results,
    }
    save_json(wd, "02b_screen.json", out)
    print(f"\n{'code':<10}{'type':<12}{'4433':<6}{'mgr':<6}{'both':<6}"
          f"  近1年/2年/3年/今年来  近6月/3月")
    for r in results:
        if not r.get("found"):
            print(f"{r['code']:<10}{'--':<12}{'--':<6}{'--':<6}{'--':<6}  {r.get('note', '')}")
            continue
        def f(b):
            return "Y" if b else "n"
        ret = r["ret"]
        print(f"{r['code']:<10}{str(r['type']):<12}{f(r['pass_4433']):<6}"
              f"{f(r['pass_manager']):<6}{f(r['pass_both']):<6}  "
              f"{ret.get('近1年')}/{ret.get('近2年')}/{ret.get('近3年')}/{ret.get('今年来')}  "
              f"{ret.get('近6月')}/{ret.get('近3月')}")
    print(f"\n汇总：{len(codes)} 只 | 命中排名 {len(found)} | 过4433 {len(pass4433)}"
          f" | 过经理 {len(passmgr)} | 双过 {len(both)}")
    print(f"双过（4433+经理）候选：{', '.join(r['code'] for r in both) or '无'}")
    return out


# ----------------------------------------------------------------------------
# 子命令：nav
# ----------------------------------------------------------------------------
def cmd_nav(args):
    wd = workdir_of(args)
    codes = [c.strip() for c in args.codes.split(",") if c.strip()] if args.codes else []
    if not codes:
        h = load_json(wd, "01_holdings.json")
        codes = [f["code"] for f in h["funds"]]
    names = {}
    if os.path.exists(out_path(wd, "02_candidates.json")):
        cand = load_json(wd, "02_candidates.json")
        for pool in cand["pools"].values():
            for it in pool["items"]:
                names[it["code"]] = it["name"]
    if os.path.exists(out_path(wd, "01_holdings.json")):
        for f in load_json(wd, "01_holdings.json")["funds"]:
            names.setdefault(f["code"], f["name"])

    start = (datetime.now() - timedelta(days=int(args.years) * 365)).strftime("%Y-%m-%d")
    import pandas as pd
    A = ak()

    # 增量抓取：与已有净值合并，而不是覆盖（否则补拉一只会清空其余数据）
    existing_series, existing_names = {}, {}
    nav_path = out_path(wd, "03_nav.pkl")
    if os.path.exists(nav_path) and not getattr(args, "fresh", False):
        old = pickle.load(open(nav_path, "rb"))
        existing_series = dict(old.get("data", {}))
        existing_names = dict(old.get("names", {}))
        names = {**existing_names, **names}
        if existing_series:
            print(f"  合并已有净值 {len(existing_series)} 只（增量模式）")

    data, series = {}, {}
    for code in codes:
        if code in existing_series and getattr(args, "skip_existing", True):
            print(f"  SKIP {code} {names.get(code,'')}: 已有净值（{len(existing_series[code])}行），"
                  f"如需重拉加 --fresh）")
            continue
        ok = False
        for attempt in range(2):
            try:
                df = A.fund_open_fund_info_em(symbol=code, indicator="单位净值走势")
                if df is not None and len(df):
                    dcol, vcol = df.columns[0], df.columns[1]
                    s = df[[dcol, vcol]].copy()
                    s.columns = ["date", "nav"]
                    s["date"] = pd.to_datetime(s["date"])
                    s["nav"] = pd.to_numeric(s["nav"], errors="coerce")
                    s = s.dropna().sort_values("date")
                    s = s[s["date"] >= pd.Timestamp(start)]
                    if len(s) < 30:
                        print(f"  [warn] {code} 样本不足 ({len(s)})")
                    else:
                        data[code] = s.set_index("date")["nav"]
                        series[code] = {d.strftime("%Y-%m-%d"): float(v) for d, v in s.set_index("date")["nav"].items()}
                        print(f"  OK {code} {names.get(code,'')}: {len(s)}行 "
                              f"{s['date'].min().date()}~{s['date'].max().date()} NAV={s['nav'].iloc[-1]:.4f}")
                        ok = True
                    break
                else:
                    print(f"  [empty] {code}")
                    break
            except Exception as e:
                print(f"  [err] {code} 第{attempt+1}次: {type(e).__name__}: {str(e)[:100]}")
                time.sleep(2)
        if not ok:
            time.sleep(0.8)

    merged = {**existing_series, **series}
    blob = {"data": merged, "names": names, "start": start}
    with open(nav_path, "wb") as f:
        pickle.dump(blob, f)
    save_json(wd, "03_nav_meta.json",
              {"codes": list(merged), "names": names, "start": start,
               "count": len(merged), "failed": [c for c in codes if c not in merged],
               "本次新增": list(series)})
    print(f"\n本次新增 {len(series)} 只，累计 {len(merged)} 只")
    return blob


# ----------------------------------------------------------------------------
# 子命令：fees
# ----------------------------------------------------------------------------
def cmd_fees(args):
    wd = workdir_of(args)
    codes = [c.strip() for c in args.codes.split(",") if c.strip()] if args.codes else []
    names = {}
    if os.path.exists(out_path(wd, "01_holdings.json")):
        for f in load_json(wd, "01_holdings.json")["funds"]:
            names.setdefault(f["code"], f["name"])
    if os.path.exists(out_path(wd, "02_candidates.json")):
        for pool in load_json(wd, "02_candidates.json")["pools"].values():
            for it in pool["items"]:
                names.setdefault(it["code"], it["name"])
    if not codes:
        codes = list(names)
    A = ak()
    print("拉取交易状态与费率 ...")
    status_map = {}
    try:
        st = A.fund_purchase_em()
        for _, r in st.iterrows():
            status_map[str(r["基金代码"])] = {
                "简称": r.get("基金简称"), "类型": r.get("基金类型"),
                "申购状态": r.get("申购状态"), "赎回状态": r.get("赎回状态"),
                "购买起点": r.get("购买起点"), "日累计限定金额": r.get("日累计限定金额"),
                "申购费率": parse_pct(r.get("手续费")),
            }
        print(f"  交易状态表 {len(status_map)} 条")
    except Exception as e:
        print(f"  [!] fund_purchase_em 失败：{type(e).__name__}: {str(e)[:120]}")

    out = {}
    for code in codes:
        rec = {"name": names.get(code, "")}
        rec.update(status_map.get(code, {}))
        # 名称兜底：候选池/持仓都没有时，从官方简称表取
        if not rec.get("name"):
            sm = share_class_map()
            if code in sm:
                rec["name"] = sm[code]["name"]
                rec.setdefault("类型", sm[code]["type"])
        if not rec.get("申购状态"):
            rec["申购状态"] = "未知"
            rec["赎回状态"] = "未知"
        # 赎回费阶梯
        tiers = []
        try:
            df = A.fund_fee_em(symbol=code, indicator="赎回费率")
            if df is not None and len(df):
                for _, r in df.iterrows():
                    tiers.append({"期限": str(r.iloc[0]), "费率": parse_pct(r.iloc[-1])})
        except Exception as e:
            tiers = []
        rec["赎回费阶梯"] = tiers
        rec["赎回费_最短档"] = min([t["费率"] for t in tiers if t["费率"] is not None], default=None)
        out[code] = rec
        time.sleep(0.4)

    print("\n" + "=" * 110)
    print(f"{'代码':<9}{'名称':<26}{'申购状态':<12}{'赎回状态':<12}{'申购费':>9}  赎回费阶梯")
    print("-" * 110)
    for code, r in out.items():
        tiers = " | ".join(f"{t['期限'][:12]}:{t['费率']*100:.2f}%" if t["费率"] is not None
                           else f"{t['期限'][:12]}:-" for t in r["赎回费阶梯"]) or "-"
        pf = r.get("申购费率")
        print(f"{code:<9}{r['name'][:24]:<26}{str(r.get('申购状态')):<12}{str(r.get('赎回状态')):<12}"
              f"{(f'{pf*100:.2f}%' if pf is not None else '-'):>9}  {tiers}")
    # 增量合并：补拉单只时不覆盖已有费率数据
    merged = out
    fee_path = out_path(wd, "04_fees.json")
    if os.path.exists(fee_path):
        old = load_json(wd, "04_fees.json", {})
        merged = {**old, **out}
        print(f"\n（合并已有费率数据，累计 {len(merged)} 只）")
    save_json(wd, "04_fees.json", merged)
    return merged


def load_nav(wd: str):
    """读取 03_nav.pkl，返回 (nav宽表, names)。

    宽表按各基金自身成立日起始（不做全表交集截断），仅前向填充。
    组合级回测在函数内部对方案实际用到的基金取交集，保证不同方案各自可比。
    """
    import pandas as pd
    blob = pickle.load(open(out_path(wd, "03_nav.pkl"), "rb"))
    series, names = blob["data"], blob["names"]
    if not series:
        raise SystemExit("[!] nav 为空，请先执行 nav 子命令")
    nav = pd.DataFrame(series)
    nav.index = pd.to_datetime(nav.index)
    nav = nav.sort_index().ffill()
    return nav, names


# ----------------------------------------------------------------------------
# 子命令：analyze
# ----------------------------------------------------------------------------
def cmd_analyze(args):
    wd = workdir_of(args)
    import numpy as np
    import pandas as pd

    nav, names = load_nav(wd)
    rets = nav.pct_change().dropna(how="all")
    print(f"净值样本 {nav.shape[0]} 交易日 x {nav.shape[1]} 只，"
          f"{nav.index.min().date()} ~ {nav.index.max().date()}")
    # 各基金自身样本区间（新基金不满 3 年是正常的）
    for c in nav.columns:
        s = nav[c].dropna()
        print(f"  {c} {names.get(c,'?')[:22]:<24} {len(s):>4}行 {s.index.min().date()}~{s.index.max().date()}")

    hold = {}
    if os.path.exists(out_path(wd, "01_holdings.json")):
        hold = {f["code"]: f["value"] for f in load_json(wd, "01_holdings.json")["funds"]}

    result = {"codes": list(nav.columns), "names": names,
              "window": [str(nav.index.min().date()), str(nav.index.max().date())],
              "trading_days": int(nav.shape[0])}

    # 单基金风险（全样本）
    r_all = {c: risk_stats(rets[c]) for c in nav.columns}
    r_1y = {c: risk_stats(rets.loc[rets.index >= nav.index.max() - pd.Timedelta(days=365), c])
            for c in nav.columns}
    result["risk_full"] = r_all
    result["risk_1y"] = r_1y

    print("\n" + "=" * 118)
    print("【表1】单基金风险指标（全样本）")
    print("=" * 118)
    print(f"{'代码':<9}{'名称':<26}{'CAGR':>9}{'MDD':>9}{'Vol':>8}{'Sharpe':>8}{'Calmar':>8}{'样本':>7}")
    for c in nav.columns:
        s = r_all.get(c) or {}
        if not s:
            continue
        print(f"{c:<9}{names.get(c,'?')[:24]:<26}{fmt_pct(s['CAGR'],9)}{fmt_pct(s['MDD'],9)}"
              f"{fmt_pct(s['Vol'],8)}{fmt_num(s['Sharpe'],8)}{fmt_num(s['Calmar'],8)}{s['样本']:>7}")

    # 相关性与重叠簇（近1年；各基金用自身可用样本，pandas corr 按对配对计算）
    win = rets[rets.index >= nav.index.max() - pd.Timedelta(days=365)]
    corr = win.corr()
    npairs = win.notna().sum()
    result["corr_1y"] = corr.round(4).to_dict()
    result["corr_1y_samples"] = npairs.to_dict()
    pairs = []
    cols = list(corr.columns)
    for i, a in enumerate(cols):
        for b in cols[i + 1:]:
            n = int(min(npairs[a], npairs[b]))
            if n < 60:
                continue
            pairs.append({"a": a, "b": b, "r": float(corr.loc[a, b]), "样本": n})
    pairs.sort(key=lambda x: -x["r"])
    result["overlap_pairs"] = pairs[:30]
    # 份额同源标记：同一投资组合的 A/C/B 份额 r≈1，属机械重复而非真实重叠簇
    smap_c = share_class_map()
    def same_group(a, b):
        ia, ib = smap_c.get(a), smap_c.get(b)
        if ia and ib:
            return ia["key"] == ib["key"]
        return False
    print("\n" + "=" * 118)
    print("【表2】近1年相关性最高的组合（重叠簇识别）")
    print("=" * 118)
    for p in pairs[:15]:
        if same_group(p["a"], p["b"]):
            mark = "  <-- 同份额(机械重复,非重叠簇)"
        elif p["r"] > 0.75:
            mark = "  <-- 同簇"
        else:
            mark = ""
        print(f"  {p['a']} {names.get(p['a'],'?')[:14]:<16} ~ {p['b']} {names.get(p['b'],'?')[:14]:<16} "
              f"r={p['r']:.3f} (n={p['样本']}){mark}")

    # 优化器
    opt = {}
    try:
        import scipy.cluster.hierarchy as _h
        if not hasattr(_h, "_LINKAGE_METHODS"):
            _h._LINKAGE_METHODS = {"ward": 0, "single": 1, "complete": 2, "average": 3,
                                    "centroid": 4, "median": 5, "weighted": 6}
        from pypfopt import HRPOpt, EfficientFrontier
    except Exception as e:
        print(f"\n[!] pypfopt 不可用：{type(e).__name__}: {e}")
        result["optimizer"] = opt
        save_json(wd, "05_analysis.json", result)
        return result

    universe = [c for c in nav.columns]
    # 份额去重：A/C/B 份额本质是同一策略，留在优化器里会各占一份权重
    smap = share_class_map()
    groups = {}
    for c in universe:
        info = smap.get(c)
        key = info["key"] if info else (re.sub(r"[ABCDE]$", "", c) or c)
        groups.setdefault(key, []).append(c)
    dup_codes = [c for g in groups.values() if len(g) > 1 for c in g[1:]]
    if dup_codes:
        keep = {}
        for key, g in groups.items():
            g = sorted(g, key=lambda x: (0 if smap.get(x, {}).get("class") in ("A", "") else 1, x))
            keep[g[0]] = key
        universe = [c for c in universe if c in keep]
        dropped = [c for c in nav.columns if c not in universe]
        print(f"\n  份额去重：优化器剔除 {len(dropped)} 个重复份额 -> {dropped}")
        result["optimizer_dropped_share_classes"] = dropped
    # 优化器需要同区间数据：取交集窗口（新基金会把窗口拉短，属预期）
    R = win[universe].dropna()
    result["optimizer_window"] = [str(R.index.min().date()), str(R.index.max().date()), int(len(R))]
    print(f"\n  优化器同区间样本: {R.shape[0]} 交易日 ({R.index.min().date()} ~ {R.index.max().date()})")
    if len(R) < 60:
        print("  [!] 共同样本不足 60 日，跳过优化器")
        result["optimizer"] = opt
        save_json(wd, "05_analysis.json", result)
        return result
    mu, S = R.mean(), R.cov()
    try:
        hrp = HRPOpt(R, S)
        opt["HRP"] = {k: float(v) for k, v in hrp.optimize(linkage_method="single").items() if v > 0.001}
    except Exception as e:
        print(f"  [!] HRP 失败：{type(e).__name__}: {e}")
    for label, fn, kw in [("MinVol", "min_volatility", {}),
                          ("MaxSharpe", "max_sharpe", {"risk_free_rate": 0.015})]:
        try:
            ef = EfficientFrontier(mu, S, weight_bounds=(0, 1))
            w = getattr(ef, fn)(**kw)
            opt[label] = {k: float(v) for k, v in w.items() if v > 0.001}
        except Exception as e:
            # rf 高于全部资产预期收益时降级：rf 逐步下调重试
            if label == "MaxSharpe":
                for rf in (0.01, 0.005, 0.0):
                    try:
                        ef = EfficientFrontier(mu, S, weight_bounds=(0, 1))
                        w = ef.max_sharpe(risk_free_rate=rf)
                        opt[label] = {k: float(v) for k, v in w.items() if v > 0.001}
                        print(f"  [!] MaxSharpe(rf=1.5%) 失败，已降级 rf={rf*100:.1f}%")
                        break
                    except Exception:
                        continue
                else:
                    print(f"  [!] MaxSharpe 全部降级尝试失败：{type(e).__name__}: {e}")
            else:
                print(f"  [!] {label} 失败：{type(e).__name__}: {e}")
    result["optimizer"] = opt
    print("\n" + "=" * 118)
    print("【表3】pypfopt 组合优化（近1年已实现收益，样本内参考）")
    print("=" * 118)
    for label, w in opt.items():
        print(f"\n  ▶ {label}")
        for c, v in sorted(w.items(), key=lambda x: -x[1]):
            print(f"      {c} {names.get(c,'?')[:20]:<22} {v*100:>6.2f}%")

    # 当前组合层
    if hold:
        cur = {c: v for c, v in hold.items() if c in nav.columns}
        if cur:
            sub = rets[list(cur)].dropna()
            s = risk_stats((sub * pd.Series(cur) / sum(cur.values())).sum(axis=1))
            result["current_portfolio"] = s
            print("\n" + "=" * 118)
            print("【表4】当前持仓组合（权益部分，按各基金共同区间）")
            print("=" * 118)
            print(f"  样本 {len(sub)} 日  CAGR={fmt_pct(s.get('CAGR'))} MDD={fmt_pct(s.get('MDD'))} "
                  f"Vol={fmt_pct(s.get('Vol'))} Sharpe={fmt_num(s.get('Sharpe'))} Calmar={fmt_num(s.get('Calmar'))}")

    save_json(wd, "05_analysis.json", result)
    return result


# ----------------------------------------------------------------------------
# 子命令：news-check —— 新闻先行门禁（强制第一阶段）
# ----------------------------------------------------------------------------
def _flatten_news_items(news):
    """把 00_news.json 里所有条目摊平，便于统一校验。"""
    items = []
    for k in ("macro", "global", "fund_specific"):
        v = news.get(k)
        if isinstance(v, list):
            items += [(k, it) for it in v]
    secs = news.get("sectors")
    if isinstance(secs, dict):
        for topic, arr in secs.items():
            if isinstance(arr, list):
                items += [("sectors." + str(topic), it) for it in arr]
    elif isinstance(secs, list):
        items += [("sectors", it) for it in secs]
    return items


def _warn_news_gate(wd):
    """schemes 前的软提醒：新闻是否已先行、是否当日。不阻塞，但显著提示。"""
    p = out_path(wd, "00_news.json")
    today = datetime.now().strftime("%Y-%m-%d")
    if not os.path.exists(p):
        print("!" * 90)
        print("[!] 警告：未发现 00_news.json —— 新闻先行阶段可能被跳过。")
        print("    请先用 WebSearch 检索当日新闻并落盘，再跑 news-check 门禁。")
        print("!" * 90)
        return
    try:
        news = load_json(wd, "00_news.json")
        ndate = str(news.get("date") or "")[:10]
        if ndate != today:
            print("!" * 90)
            print(f"[!] 警告：新闻日期 {ndate or '空'} != 今天 {today}，可能用了过期研判。")
            print("!" * 90)
    except Exception:
        pass


def _warn_history_context(wd):
    """schemes 前的软提示：把上一版方案摆出来，避免每天从零重算。

    历史库存在时打印最近一版的关键动作与相对前版的改动，让「今天的方案」
    天然带着「上次决定了什么」的上下文。不阻塞。
    """
    hd = os.path.join(os.path.dirname(os.path.abspath(wd)), "fund_history")
    snaps = _load_snapshots(hd)
    if not snaps:
        return
    last = snaps[-1]
    sm = last.get("summary") or {}
    print("-" * 90)
    print(f"[历史参照] 最近一版 {last.get('date')} v{last.get('version')}"
          f"｜{_clip(last.get('scheme') or '', 40)}")
    print(f"           卖出 {sm.get('sell_total', 0):.2f} 万｜买入 {sm.get('buy_total', 0):.2f} 万"
          f"｜现金留存 {sm.get('cash_keep', 0):.2f} 万"
          f"｜共 {len(snaps)} 版 / {len({s.get('date') for s in snaps})} 个交易日")
    if last.get("date") != datetime.now().strftime("%Y-%m-%d"):
        print("           注意：这不是今天的方案，先跑 history --drift 看账户实际动了什么。")
    print("           对照历史：pipeline.py history --diff / --drift / --code <代码>")
    print("-" * 90)


def cmd_news_check(args):
    """校验 00_news.json：必须当日检索、结构完整、覆盖全部持仓。

    这是把「先查新闻」变成机械门禁：日期必须是今天（不能复用旧研判）、
    macro/global/sectors 非空、每条有 event+impact+source、所有持仓代码登记在
    coverage.holdings_covered。任一不满足即退出码 1，禁止进入决策层。
    """
    wd = workdir_of(args)
    p = out_path(wd, "00_news.json")
    if not os.path.exists(p):
        raise SystemExit(
            "[!] 缺少 00_news.json。新闻先行是强制第一阶段：\n"
            "    先用 WebSearch 分主题检索当日新闻，按 references/methodology.md §0 的 schema\n"
            "    落盘 00_news.json，再重跑 news-check。")
    news = load_json(wd, "00_news.json")
    problems = []

    # 1) 新鲜度：必须当日检索
    today = datetime.now().strftime("%Y-%m-%d")
    ndate = str(news.get("date") or "")[:10]
    if ndate != today:
        problems.append(f"新闻日期 {ndate or '空'} != 今天 {today}：必须当天检索，不能复用旧新闻")

    # 2) 结构完整性
    for k in ("macro", "global"):
        if not (isinstance(news.get(k), list) and news.get(k)):
            problems.append(f"缺少 {k}（宏观 / 外围）条目")
    if not news.get("sectors"):
        problems.append("缺少 sectors（分主题新闻）")
    for key, it in _flatten_news_items(news):
        if not isinstance(it, dict):
            problems.append(f"{key} 条目应为对象")
            continue
        if not it.get("event"):
            problems.append(f"{key} 有条目缺 event（事件描述）")
        if not it.get("impact"):
            problems.append(f"{key} 有条目缺 impact（偏多/中性/偏空）")
        if not it.get("source"):
            problems.append(f"{key} 有条目缺 source（来源）")

    # 3) 覆盖度：所有持仓代码必须登记
    h = load_json(wd, "01_holdings.json", {})
    hold_codes = {str(f["code"]) for f in h.get("funds", [])}
    cov = news.get("coverage") or {}
    covered = {str(c) for c in (cov.get("holdings_covered") or [])}
    missing = sorted(hold_codes - covered)
    if missing:
        problems.append(f"未覆盖持仓代码：{missing}（每只持仓的主题都要检索并登记到 coverage.holdings_covered）")

    if problems:
        print("[news-check] X 未通过：")
        for x in problems:
            print("  -", x)
        raise SystemExit(1)
    print(f"[news-check] OK 通过：{ndate} | macro {len(news.get('macro') or [])} 条 | "
          f"sectors {len(news.get('sectors') or {})} 主题 | 覆盖 {len(covered)}/{len(hold_codes)} 持仓")
    return True


# ----------------------------------------------------------------------------
# 子命令：profile —— 多角度详尽记分卡
# ----------------------------------------------------------------------------
def _trailing_ret(s, n):
    s = s.dropna()
    if len(s) <= n:
        return None
    return float(s.iloc[-1] / s.iloc[-1 - n] - 1)


def _drawdown_info(s):
    s = s.dropna()
    if len(s) < 2:
        return None, None
    peak = s.cummax()
    dd = s / peak - 1
    cur = float(dd.iloc[-1])
    is_peak = s >= peak - 1e-12
    days = int((s.index[-1] - s.index[is_peak][-1]).days) if is_peak.any() else None
    return cur, days


def _pick_ladder(ladder, contains, not_contains=None):
    for row in ladder or []:
        t = str(row.get("期限", ""))
        if contains in t and (not_contains is None or not_contains not in t):
            return row.get("费率")
    return None


def _fee_summary(fe):
    if not fe:
        return {}
    ladder = fe.get("赎回费阶梯") or []
    return {
        "申购状态": fe.get("申购状态"), "赎回状态": fe.get("赎回状态"),
        "申购费率": fe.get("申购费率"), "购买起点": fe.get("购买起点"),
        "日限额": fe.get("日累计限定金额"),
        "赎回阶梯": ladder,
        "赎回费_7天内": _pick_ladder(ladder, "小于7天"),
        "赎回费_7_365": _pick_ladder(ladder, "365"),
        "赎回费_365_730": _pick_ladder(ladder, "730", not_contains="大于等于730"),
        "赎回费_730plus": _pick_ladder(ladder, "大于等于730"),
    }


def _profile_tags(c):
    """把 9 个角度压缩成一组可读标签，作为多角度综合判断。"""
    tags = []
    r = c.get("risk_1y") or {}

    def num(d, k):
        v = (d or {}).get(k)
        return float(v) if isinstance(v, (int, float)) else None

    mdd, cagr, shp = num(r, "MDD"), num(r, "CAGR"), num(r, "Sharpe")
    if mdd is not None:
        if abs(mdd) >= 0.25:
            tags.append("高回撤(>25%)")
        elif abs(mdd) <= 0.08:
            tags.append("低回撤(<8%)")
    if shp is not None:
        if shp < 0:
            tags.append("夏普为负")
        elif shp >= 1.5:
            tags.append("夏普优秀(>=1.5)")
    if cagr is not None and cagr < 0:
        tags.append("CAGR为负")
    mom = c.get("momentum") or {}
    if isinstance(mom.get("ret_3m"), (int, float)) and mom["ret_3m"] > 0:
        tags.append("3月动量转正")
    if isinstance(mom.get("cur_drawdown"), (int, float)) and mom["cur_drawdown"] <= -0.15:
        tags.append("当前深回撤(<=-15%)")
    if c.get("max_corr") is not None and abs(c["max_corr"]) >= 0.75:
        tags.append("同簇重叠(r=%.2f)" % c["max_corr"])
    if c.get("size_yi") is not None and c["size_yi"] < 0.5:
        tags.append("规模过小(<0.5亿)")
    fe = c.get("fee") or {}
    st = "%s%s" % (fe.get("申购状态") or "", fe.get("赎回状态") or "")
    if "暂停" in st:
        tags.append("暂停申赎")
    fee_1y = fe.get("赎回费_7_365")
    if isinstance(fee_1y, (int, float)) and fee_1y >= 0.005:
        tags.append("一年内赎回费>=0.5%")
    sc = c.get("screen") or {}
    if sc.get("pass_4433"):
        tags.append("4433过")
    if sc.get("pass_manager"):
        tags.append("经理过硬")
    if sc.get("pass_both"):
        tags.append("双过")
    if not tags:
        tags.append("中性")
    return tags


def cmd_profile(args):
    wd = workdir_of(args)
    h = load_json(wd, "01_holdings.json", {})
    hold = {str(f["code"]): f for f in h.get("funds", [])}
    anal = load_json(wd, "05_analysis.json", {})
    fees = load_json(wd, "04_fees.json", {})
    cand = load_json(wd, "02_candidates.json", {})
    screen = load_json(wd, "02b_screen.json", {})
    names = anal.get("names", {}) or {}
    risk1y = anal.get("risk_1y", {}) or {}
    riskfull = anal.get("risk_full", {}) or {}
    corr = anal.get("corr_1y", {}) or {}
    size_map = {}
    for pool in cand.get("pools", {}).values():
        for it in pool.get("items", []):
            if it.get("code"):
                size_map[str(it["code"])] = it.get("size")
    scr = {str(r["code"]): r for r in screen.get("results", []) if r.get("code")}
    nav = None
    try:
        nav, _ = load_nav(wd)
    except SystemExit:
        print("[profile] 无净值数据，动量/回撤位置角度将留空（先跑 nav）")

    if getattr(args, "codes", None):
        codes = [c.strip() for c in args.codes.split(",") if c.strip()]
    else:
        codes = list(hold.keys())
        if getattr(args, "all", False):
            for c in size_map.keys():
                if c not in codes:
                    codes.append(c)
    fund_pool_total = sum(float(f.get("value") or 0) for f in h.get("funds", []))
    cards = []
    for code in codes:
        c = {"code": code}
        hv = float(hold.get(code, {}).get("value") or 0)
        name = (hold.get(code, {}).get("name") or fees.get(code, {}).get("name")
                or names.get(code) or "")
        typ = (fees.get(code, {}) or {}).get("类型") or (scr.get(code, {}) or {}).get("type")
        c.update({"name": name, "type": typ, "is_holding": code in hold,
                  "holding_value": round(hv, 2),
                  "weight_pct": round(hv / fund_pool_total * 100, 2) if fund_pool_total else None})
        # 角度1：业绩/动量（净值推算）
        if nav is not None and code in nav.columns:
            s = nav[code]
            cur_dd, days_peak = _drawdown_info(s)
            c["momentum"] = {
                "ret_1m": _trailing_ret(s, 21), "ret_3m": _trailing_ret(s, 63),
                "ret_6m": _trailing_ret(s, 126), "ret_1y": _trailing_ret(s, 252),
                "cur_drawdown": cur_dd, "days_since_peak": days_peak,
            }
        else:
            c["momentum"] = None
        # 角度2/3：风险画像
        c["risk_1y"] = risk1y.get(code)
        c["risk_full"] = riskfull.get(code)
        # 角度4/5：4433 与经理
        sc = scr.get(code, {}) or {}
        sret = sc.get("ret") or {}
        c["screen"] = {
            "pass_4433": sc.get("pass_4433"), "pass_manager": sc.get("pass_manager"),
            "pass_both": sc.get("pass_both"), "managers": sc.get("managers"),
            "ret_2y": sret.get("近2年"), "ret_3y": sret.get("近3年"), "ret_ytd": sret.get("今年来"),
        }
        # 角度6/7：规模、费率
        size = size_map.get(code)
        c["size_yi"] = round(size / 1e8, 2) if isinstance(size, (int, float)) else None
        c["fee"] = _fee_summary(fees.get(code))
        # 角度8：相关性最大
        cmax, cwith = None, None
        for other, r in (corr.get(code) or {}).items():
            if other == code or not isinstance(r, (int, float)):
                continue
            if cmax is None or abs(r) > abs(cmax):
                cmax, cwith = float(r), other
        c["max_corr"], c["max_corr_with"] = cmax, cwith
        # 角度9：综合标签
        c["tags"] = _profile_tags(c)
        cards.append(c)

    out = {"fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "count": len(cards), "fund_pool_total": round(fund_pool_total, 2),
           "angles": ["业绩动量", "风险画像", "回撤位置", "4433排名", "基金经理",
                      "规模流动性", "费率成本", "相关性重叠", "综合标签"],
           "cards": cards}
    save_json(wd, "05b_profile.json", out)
    _print_profile(cards)
    return out


def _print_profile(cards):
    def pct(v):
        return ("%6.2f%%" % (v * 100)) if isinstance(v, (int, float)) else "     -"

    print("\n" + "=" * 122)
    print("多角度详尽记分卡（业绩动量 / 风险 / 回撤位置 / 4433 / 经理 / 规模 / 费率 / 相关性）")
    print("=" * 122)
    head = ("%-9s%-20s%7s%8s%8s%8s%9s%6s%6s%8s" %
            ("code", "名称", "权重", "1yCAGR", "MDD", "Sharpe", "当前回撤", "4433", "经理", "规模亿"))
    print(head)
    for c in cards:
        r = c.get("risk_1y") or {}
        mom = c.get("momentum") or {}
        sc = c.get("screen") or {}
        w = c.get("weight_pct")
        wstr = ("%5.1f%%" % w) if isinstance(w, (int, float)) else "  -"
        szi = c.get("size_yi")
        szstr = ("%.2f" % szi) if isinstance(szi, (int, float)) else "-"
        print("%-9s%-20s%7s%8s%8s%8s%9s%6s%6s%8s" % (
            c["code"], (c.get("name") or "")[:19], wstr,
            pct(r.get("CAGR")), pct(r.get("MDD")),
            ("%.2f" % r["Sharpe"]) if isinstance(r.get("Sharpe"), (int, float)) else "-",
            pct(mom.get("cur_drawdown")),
            "Y" if sc.get("pass_4433") else "n",
            "Y" if sc.get("pass_manager") else "n", szstr))
        print("         标签: " + "、".join(c.get("tags") or []))
    # 角度汇总
    from collections import Counter
    cnt = Counter()
    for c in cards:
        for t in c.get("tags") or []:
            cnt[t.split("(")[0]] += 1
    print("\n--- 角度汇总（命中只数）---")
    for k, v in cnt.most_common():
        print("  %-14s %d 只" % (k, v))


# ----------------------------------------------------------------------------
# 子命令：schemes —— 由决策规格生成多套方案
# ----------------------------------------------------------------------------
def cmd_schemes(args):
    """从 06_spec.json 生成 06_schemes.json。

    规格字段（金额单位万元）：
      equity_total  目标权益总仓（各变体可覆盖）
      core          固定底仓 {code: 金额}
      satellites    主题卫星 {code: 保留比例0~1}
      solid         固收+分配 {code: 占比}
      new_equity    新增权益进攻仓 {code: 金额}
      variants      变体 {名称: {equity_total?, sat_mult?, solid_ratio?}}
    """
    wd = workdir_of(args)
    _warn_news_gate(wd)
    _warn_history_context(wd)
    spec = load_json(wd, "06_spec.json")
    holdings = load_json(wd, "01_holdings.json")
    hold_map = {f["code"]: f["value"] for f in holdings["funds"]}
    total_assets = sum(hold_map.values())

    def build(variant: dict) -> dict:
        """按「固定底仓 + 卫星仓 + 固收压舱」结构装配方案。

        装配顺序：
        1. 固定底仓 core（受保护，最后才压缩）
        2. 卫星仓 satellites = 原持仓 × 保留比例 × sat_mult
        3. 新增进攻仓 new_equity
        4. 若三者之和 > 权益预算 equity_total：依次压缩 卫星 → 新增进攻仓 → 底仓
        5. 固收 = 总资产 - 实际权益占用（用实际值，保证资金守恒）

        变体可覆盖 core / satellites / new_equity / solid / equity_total / sat_mult。
        """
        merged = {**spec, **variant}
        eq_cap = float(merged.get("equity_total", 0) or 0)
        sat_mult = float(merged.get("sat_mult", 1.0))
        core = {c: float(v) for c, v in (merged.get("core") or {}).items()}
        new_eq = {c: float(v) for c, v in (merged.get("new_equity") or {}).items()}
        sats = merged.get("satellites") or {}
        solid_spec = merged.get("solid") or merged.get("solid_ratio") or {}
        solid_spec = {c: float(v) for c, v in solid_spec.items()}

        sat_amt = {c: hold_map.get(c, 0.0) * float(ratio) * sat_mult for c, ratio in sats.items()}
        fixed = dict(core)
        fixed.update(new_eq)

        def total():
            return sum(fixed.values()) + sum(sat_amt.values())

        if eq_cap > 0 and total() > eq_cap:
            # ① 压缩卫星
            room = eq_cap - sum(fixed.values())
            if room < 0:
                room = 0.0
            sat_sum = sum(sat_amt.values())
            if sat_sum > 0:
                k = min(1.0, room / sat_sum)
                sat_amt = {c: v * k for c, v in sat_amt.items()}
            # ② 仍超则压缩新增进攻仓
            if total() > eq_cap and new_eq:
                over = total() - eq_cap
                pool = sum(new_eq.values())
                k = max(0.0, (pool - over) / pool) if pool else 0.0
                new_eq = {c: v * k for c, v in new_eq.items()}
            # ③ 仍超则压缩底仓
            if total() > eq_cap:
                pool = sum(core.values())
                k = (eq_cap - sum(new_eq.values()) - sum(sat_amt.values())) / pool if pool else 0.0
                core = {c: v * max(0.0, k) for c, v in core.items()}
            fixed = {**core, **new_eq}
        elif eq_cap > 0 and total() < eq_cap:
            # equity_total 是目标值而非仅上限：权益不足时先回补卫星仓（不超原持仓），
            # 再按比例放大新增进攻仓，最后才允许底仓超额（无底仓可调则如实缺口）
            gap = eq_cap - total()
            # ① 回补卫星仓至原持仓上限
            for c, ratio in sats.items():
                if gap <= 0:
                    break
                mx = hold_map.get(c, 0.0) * float(sat_mult)
                add = min(mx - sat_amt.get(c, 0.0), gap)
                if add > 0:
                    sat_amt[c] = sat_amt.get(c, 0.0) + add
                    gap -= add
            # ② 按比例放大新增进攻仓
            if gap > 0 and new_eq:
                pool = sum(new_eq.values())
                k = 1.0 + gap / pool if pool else 1.0
                new_eq = {c: v * k for c, v in new_eq.items()}
                gap = max(0.0, eq_cap - total())
            # ③ 仍不足：允许底仓按比例补足
            if gap > 0 and core:
                pool = sum(core.values())
                k = 1.0 + gap / pool if pool else 1.0
                core = {c: v * k for c, v in core.items()}
            fixed = {**core, **new_eq}

        equity_actual = sum(fixed.values()) + sum(sat_amt.values())
        solid_total = max(total_assets - equity_actual, 0.0)
        rs = sum(solid_spec.values()) or 1.0
        solid_amt = {c: solid_total * (v / rs) for c, v in solid_spec.items()}

        w = {}
        w.update(fixed)
        w.update({c: v for c, v in sat_amt.items() if v > 0.005})
        w.update({c: v for c, v in solid_amt.items() if v > 0.005})
        return {k: round(v, 4) for k, v in w.items() if v > 0.005}

    schemes = {"当前组合": {c: round(v, 4) for c, v in hold_map.items()}}
    for name, v in (spec.get("variants") or {}).items():
        schemes[name] = build(v)

    # 校验每个方案资金守恒
    print("=" * 110)
    print("【方案生成】")
    print("=" * 110)
    problems = []
    for name, w in schemes.items():
        s = sum(w.values())
        flag = "OK" if abs(s - total_assets) < 0.05 else f"!!! 差 {s - total_assets:+.2f} 万"
        if flag != "OK":
            problems.append(f"{name} 资金不守恒")
        eq_share = sum(v for c, v in w.items() if c in hold_map or c in (spec.get("core") or {})
                       or c in (spec.get("new_equity") or {})
                       or c in (spec.get("satellites") or {})) / max(s, 1e-9)
        print(f"  {name:<18} 合计 {s:>8.2f} 万 / 目标 {total_assets:.2f} 万  {flag}"
              f"   权益占比 {eq_share*100:>5.2f}%")
        for c, v in sorted(w.items(), key=lambda x: -x[1]):
            print(f"      {c} {v:>9.2f} 万  ({v/total_assets*100:>5.2f}%)")
    print("\n  注：equity_total 是权益目标值。权益不足时按「回补卫星仓 → 放大新增进攻仓 → 放大底仓」"
          "补足；仍不足则缺口流向固收压舱。")

    save_json(wd, "06_schemes.json", schemes)
    save_json(wd, "06_schemes_meta.json",
              {"total_assets": total_assets, "problems": problems,
               "names": list(schemes)})
    return schemes


# ----------------------------------------------------------------------------
# 子命令：oos —— 样本外验证（防过拟合）
# ----------------------------------------------------------------------------
def cmd_oos(args):
    """train 期选参 → test 期检验，评估样本内收益的衰减程度。

    分割点默认取近1年窗口的起点；若 schemes 由规格生成（无参数搜索），
    则退化为「同一套方案在前后两段的稳定性对照」。
    """
    wd = workdir_of(args)
    import numpy as np
    import pandas as pd

    nav, names = load_nav(wd)
    rets = nav.pct_change().dropna(how="all")
    schemes = load_json(wd, "06_schemes.json")

    CASH_KEYS = ("现金", "活期宝", "hqb", "cash")

    def combo(w: dict, r: pd.DataFrame):
        w = {k: float(v) for k, v in w.items() if float(v) > 1e-9}
        cols = [c for c in w if c in r.columns]
        missing = [c for c in w if c not in r.columns and c not in CASH_KEYS]
        if missing:
            return {"缺失": missing}
        if len(cols) < 2:
            return None
        sub = r[cols].dropna()
        if len(sub) < 25:
            return None
        ww = pd.Series({c: w[c] for c in cols})
        ww = ww / ww.sum()
        return risk_stats((sub * ww).sum(axis=1))

    end = rets.index.max()
    split = end - pd.Timedelta(days=int(args.split_days))
    train = rets[rets.index <= split]
    test = rets[rets.index > split]
    print("=" * 118)
    print(f"【样本外验证】train ≤ {split.date()} ({len(train)}日) | test > {split.date()} ({len(test)}日)")
    print("=" * 118)
    print(f"{'方案':<20}{'trainCAGR':>12}{'trainMDD':>11}{'trainShp':>11}"
          f"{'testCAGR':>12}{'testMDD':>11}{'testShp':>11}{'衰减':>9}")
    out = {}
    for name, w in schemes.items():
        t = combo(w, train)
        s = combo(w, test)
        if (s and "缺失" in s) or (t and "缺失" in t):
            miss = sorted(set((s or {}).get("缺失", []) + (t or {}).get("缺失", [])))
            print(f"  {name:<18} [!! 缺净值数据：{', '.join(miss)} —— 需先补拉净值后重跑]")
            out[name] = {"缺失": miss}
            continue
        if not s:
            print(f"  {name:<18} [test 段共同区间数据不足]")
            continue
        if not t:
            # train 段不可用（如组合含新成立基金），仍展示 test 段表现
            lim = []
            for c in [x for x in w if x in rets.columns]:
                n = int(train[c].notna().sum())
                if n < 25:
                    lim.append(f"{c}(仅{n}日)")
            why = ("train 段样本不足：" + "、".join(lim)) if lim else "train 段共同区间数据不足"
            print(f"  {name:<18}{'--':>12}{'--':>11}{'--':>11}"
                  f"{fmt_pct(s['CAGR'],11)}{fmt_pct(s['MDD'],10)}{fmt_num(s['Sharpe'],10)}"
                  f"{'--':>8}   ({why}，无法做衰减评估)")
            out[name] = {"train": None, "test": s, "衰减_pct": None, "说明": why}
            continue
        decay = (t["CAGR"] - s["CAGR"]) * 100
        out[name] = {"train": t, "test": s, "衰减_pct": decay}
        mark = "  <-- 样本外显著衰减" if decay > 25 else ""
        print(f"  {name:<18}{fmt_pct(t['CAGR'],11)}{fmt_pct(t['MDD'],10)}{fmt_num(t['Sharpe'],10)}"
              f"{fmt_pct(s['CAGR'],11)}{fmt_pct(s['MDD'],10)}{fmt_num(s['Sharpe'],10)}"
              f"{decay:>8.1f}pct{mark}")
    print("\n判读：衰减幅度越小说明方案越稳；衰减过大说明当前结构依赖特定市场阶段，"
          "应改用结构性配置（固定底仓 + 小仓卫星 + 固收压舱）而非追求历史收益最大化。")
    save_json(wd, "07b_oos.json", out)
    return out


# ----------------------------------------------------------------------------
# 子命令：plan —— 由选定方案推导最终操作清单
# ----------------------------------------------------------------------------
def cmd_plan(args):
    """从 06_schemes.json 中选定一个方案，生成 08_plan.json（卖出/保留/买入 + 现金）。"""
    wd = workdir_of(args)
    holdings = load_json(wd, "01_holdings.json")
    schemes = load_json(wd, "06_schemes.json")
    names = {}
    if os.path.exists(out_path(wd, "01_holdings.json")):
        for f in holdings["funds"]:
            names[f["code"]] = f["name"]
    if os.path.exists(out_path(wd, "02_candidates.json")):
        for pool in load_json(wd, "02_candidates.json")["pools"].values():
            for it in pool["items"]:
                names.setdefault(it["code"], it["name"])
    # 名称兜底：费率表 -> 官方简称表
    fees_map = load_json(wd, "04_fees.json", {}) or {}
    for code, fr in fees_map.items():
        if not names.get(code) and (fr or {}).get("name"):
            names[code] = fr["name"]
    smap = share_class_map()
    for code in list(names):
        if not names.get(code) and code in smap:
            names[code] = smap[code]["name"]

    label = args.scheme
    if label not in schemes:
        raise SystemExit(f"[!] 方案「{label}」不存在。可选：{list(schemes)}")
    w = schemes[label]
    hold_map = {f["code"]: f["value"] for f in holdings["funds"]}

    sell, keep, buy = [], [], []
    for code, amt in w.items():
        if code in hold_map:
            orig = hold_map[code]
            kept = min(amt, orig)
            if orig - kept > 0.005:
                sell.append({"code": code, "name": names.get(code, ""), "amount": round(orig - kept, 4)})
            if kept > 0.005:
                keep.append({"code": code, "name": names.get(code, ""), "amount": round(kept, 4)})
        else:
            if amt > 0.005:
                buy.append({"code": code, "name": names.get(code, ""), "amount": round(amt, 4)})
    # 原持仓中未被方案覆盖的部分：全部卖出
    covered = {x["code"] for x in sell} | {x["code"] for x in keep}
    for code, orig in hold_map.items():
        if code not in covered:
            sell.append({"code": code, "name": names.get(code, ""), "amount": round(orig, 4)})

    cash_keep = float(holdings.get("cash_total") or 0)
    cash_in = float(args.cash_in or 0)

    # 校验：方案引用的标的是否都有净值数据（否则回测结果不可信）
    nav_codes = set()
    nav_path = out_path(wd, "03_nav.pkl")
    if os.path.exists(nav_path):
        blob = pickle.load(open(nav_path, "rb"))
        nav_codes = set(blob.get("data", {}))
    missing_nav = [c for c in w if c not in nav_codes and c not in ("现金", "活期宝", "hqb")]
    if missing_nav:
        print(f"  [!] 以下标的缺净值数据（回测结果不可信，需先补拉）：{', '.join(missing_nav)}")
        print(f"      补拉命令：pipeline.py nav --codes {','.join(missing_nav)}")

    plan = {
        "scheme": label, "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "sell": sell, "keep": keep, "buy": buy,
        "cash_keep": round(cash_keep, 4), "cash_in": round(cash_in, 4),
    }
    print("=" * 110)
    print(f"【方案拆解】{label}")
    print("=" * 110)
    for tag, lst in (("卖出", sell), ("保留", keep), ("买入", buy)):
        print(f"\n  [{tag}] 合计 {sum(x['amount'] for x in lst):.2f} 万")
        for x in lst:
            print(f"      {x['code']} {x['name'][:30]:<32} {x['amount']:>9.2f} 万")
    print(f"\n  现金保留 {cash_keep:.2f} 万 | 追加投入 {cash_in:.2f} 万")
    save_json(wd, "08_plan.json", plan)
    return plan


# ----------------------------------------------------------------------------
# 子命令：backtest
# ----------------------------------------------------------------------------
def cmd_backtest(args):
    wd = workdir_of(args)
    import numpy as np
    import pandas as pd

    nav, names = load_nav(wd)
    rets = nav.pct_change().dropna(how="all")

    schemes = load_json(wd, "06_schemes.json") if os.path.exists(out_path(wd, "06_schemes.json")) else None
    if schemes is None:
        print("[!] 未找到 06_schemes.json，无法回测。请先准备方案文件（格式见 references/methodology.md）")
        return None
    if isinstance(schemes, dict) and "schemes" in schemes:
        schemes = schemes["schemes"]

    CASH_KEYS = ("现金", "活期宝", "hqb", "cash")

    def combo(w: dict, r: pd.DataFrame):
        w = {k: float(v) for k, v in w.items() if float(v) > 1e-9}
        if not w:
            return None
        cols = [c for c in w if c in r.columns]
        cash_amt = sum(w[c] for c in w if c in CASH_KEYS)
        total = sum(w.values())
        # 关键：方案中引用但无净值数据的标的必须显式暴露，不能静默丢弃
        missing = [c for c in w if c not in r.columns and c not in CASH_KEYS]
        if missing:
            return {"缺失": missing}
        if not cols:
            return {"CAGR": 0.0, "MDD": 0.0, "Vol": 0.0, "Sharpe": None,
                    "Calmar": None, "Sortino": None, "胜率": 1.0, "样本": len(r),
                    "现金占比": 1.0}
        sub = r[cols].dropna()
        if len(sub) < 25:
            return None
        cash = cash_amt / total
        ww = pd.Series({c: w[c] for c in cols})
        ww = ww / ww.sum() * (1 - cash)
        pr = (sub * ww).sum(axis=1)
        s = risk_stats(pr)
        s["现金占比"] = cash
        return s

    def show(label, w, r):
        s = combo(w, r)
        if not s:
            print(f"  {label:<40} [数据不足]")
            return None
        if "缺失" in s:
            print(f"  {label:<40} [!! 缺净值数据：{', '.join(s['缺失'])} —— 需先补拉净值后重跑]")
            return None
        print(f"  {label:<40} CAGR={fmt_pct(s['CAGR'],7)} MDD={fmt_pct(s['MDD'],7)} "
              f"Vol={fmt_pct(s['Vol'],6)} Shp={fmt_num(s['Sharpe'],6)} Cal={fmt_num(s['Calmar'],6)} "
              f"Sort={fmt_num(s['Sortino'],6)} 胜率={fmt_pct(s['胜率'],6)}")
        return s

    r_1y = rets[rets.index >= nav.index.max() - pd.Timedelta(days=365)]
    out = {"schemes": {}}
    print("\n" + "=" * 140)
    print("【A】近1年方案回测")
    print("=" * 140)
    for label, w in schemes.items():
        s = show(label, w, r_1y)
        if s:
            out["schemes"].setdefault(label, {})["近1年"] = s
    print("\n" + "=" * 140)
    print("【B】全样本稳健性")
    print("=" * 140)
    for label, w in schemes.items():
        s = show(label, w, rets)
        if s:
            out["schemes"][label]["全样本"] = s
    print("\n" + "=" * 140)
    print("【C】分年度拆解")
    print("=" * 140)
    for y in sorted(set(rets.index.year)):
        ry = rets[rets.index.year == y]
        if len(ry) < 20:
            continue
        row = []
        for label, w in schemes.items():
            s = combo(w, ry)
            row.append(f"{label}: CAGR={fmt_pct(s['CAGR'],7)} MDD={fmt_pct(s['MDD'],6)}" if s else f"{label}: -")
        print(f"  {y}: " + " || ".join(row))
        out.setdefault("yearly", {})[str(y)] = {
            label: (combo(w, ry) or {}) for label, w in schemes.items()}

    save_json(wd, "07_backtest.json", out)
    return out


def pick_redeem_tier(fee_rec: dict, hold_days: int):
    """按持有天数匹配赎回费阶梯，返回 (费率, 说明)。

    阶梯文本形如「小于7天」「大于等于7天，小于30天」「大于等于365天，小于730天」
    「大于等于730天」「---」（定开/持有期产品）。
    """
    tiers = (fee_rec or {}).get("赎回费阶梯") or []
    if not tiers:
        return (fee_rec or {}).get("赎回费_最短档") or 0.0, "（无阶梯数据，按最低档估）"
    for t in tiers:
        label = str(t.get("期限", ""))
        rate = t.get("费率")
        if rate is None:
            continue
        nums = [float(x) for x in re.findall(r"\d+", label)]
        if not nums:
            return rate, f"（{label}）"
        lo = nums[0]
        hi = nums[1] if len(nums) > 1 else None
        if "小于" in label and "大于等于" not in label:
            # 「小于7天」：上界
            if hold_days < lo:
                return rate, f"（{label}）"
        else:
            # 「大于等于N天」：下界
            if hold_days >= lo and (hi is None or hold_days < hi):
                return rate, f"（{label}）"
    # 未命中：取最后一档（持有期最长）
    last = tiers[-1]
    return last.get("费率") or 0.0, f"（{last.get('期限')}，兜底）"


# ----------------------------------------------------------------------------
# 子命令：verify
# ----------------------------------------------------------------------------
def cmd_verify(args):
    wd = workdir_of(args)
    plan = load_json(wd, "08_plan.json")
    fees = load_json(wd, "04_fees.json", {})
    holdings = load_json(wd, "01_holdings.json", {"funds": [], "cash_total": 0})
    hold_map = {f["code"]: f for f in holdings.get("funds", [])}

    print("=" * 110)
    print("【方案校验】资金守恒 + 交易成本 + 可交易性")
    print("=" * 110)

    sell = plan.get("sell") or []
    keep = plan.get("keep") or []
    buy = plan.get("buy") or []
    cash_keep = float(plan.get("cash_keep") or 0)

    sell_sum = sum(float(x["amount"]) for x in sell)
    keep_sum = sum(float(x["amount"]) for x in keep)
    buy_sum = sum(float(x["amount"]) for x in buy)
    cash_in = float(plan.get("cash_in") or 0)

    print("\n[1] 资金守恒")
    print(f"  卖出合计 {sell_sum:.2f} 万")
    print(f"  保留合计 {keep_sum:.2f} 万")
    print(f"  买入合计 {buy_sum:.2f} 万")
    print(f"  追加现金 {cash_in:.2f} 万")
    # 资金流向：卖出所得 + 追加现金 = 买入支出
    lhs = sell_sum + cash_in
    rhs = buy_sum
    diff = lhs - rhs
    ok_flow = abs(diff) < 0.01
    print(f"  卖出+追加 = {lhs:.2f} | 买入支出 = {rhs:.2f} | 差额 = {diff:+.4f}  "
          f"{'OK' if ok_flow else '!!! 不守恒'}")

    # 资产部署：保留 + 买入 = 可部署总资产（基金总资产 + 追加现金）
    # 追加现金(cash_in) 含「活期宝等存量现金转入基金」与「账户外新增投入」两种来源，
    # 部署存量现金时基线须随之扩大，否则会误报「部署不完整」。cash_in=0 时退化为原行为。
    fund_total = sum(float(f.get("value") or 0) for f in holdings.get("funds", []))
    deploy_base = fund_total + cash_in
    lhs2 = keep_sum + buy_sum
    diff2 = lhs2 - deploy_base
    ok_alloc = abs(diff2) < 0.01
    print(f"  保留+买入 = {lhs2:.2f} | 可部署总资产(基金+追加) = {deploy_base:.2f} | 差额 = {diff2:+.4f}  "
          f"{'OK' if ok_alloc else '!!! 部署不完整'}")

    problems = []
    if not ok_flow:
        problems.append(f"资金不守恒，卖出+追加 与 买入支出 差额 {diff:+.4f} 万")
    if not ok_alloc:
        problems.append(f"资产部署不完整，保留+买入 与 原总资产 差额 {diff2:+.4f} 万")

    # 持仓一致性：卖出的每一只必须来自持仓，且 卖出+保留 = 原持仓
    print("\n[2] 持仓一致性（卖出 + 保留 = 原持仓市值）")
    keep_map = {str(x["code"]): float(x["amount"]) for x in keep}
    for x in sell:
        code = str(x["code"])
        orig = float(hold_map.get(code, {}).get("value") or 0)
        sold = float(x["amount"])
        kept = keep_map.get(code, 0.0)
        if orig <= 0:
            problems.append(f"{code} 不在持仓中却被列入卖出")
            print(f"  {code} 不在持仓中  <-- 问题")
            continue
        if abs(sold + kept - orig) > 0.01:
            problems.append(f"{code} 卖出+保留({sold+kept:.2f}) != 原持仓({orig:.2f})")
            print(f"  {code} 卖出{sold:.2f} + 保留{kept:.2f} = {sold+kept:.2f}  原持仓 {orig:.2f}  <-- 不一致")
        else:
            print(f"  {code} 卖出{sold:.2f} + 保留{kept:.2f} = {orig:.2f}  OK")
    # 保留但未列出的持仓
    listed = {str(x["code"]) for x in sell} | set(keep_map)
    for code, f in hold_map.items():
        if code not in listed:
            problems.append(f"{code} 持仓 {f['value']:.2f} 万未在方案中处置")
            print(f"  {code} 未处置（持仓 {f['value']:.2f} 万）  <-- 问题")

    # 可交易性
    print("\n[3] 可交易性检查")
    for x in sell + buy:
        code = str(x["code"])
        fr = fees.get(code, {})
        ps, rs = fr.get("申购状态"), fr.get("赎回状态")
        flag = ""
        if code in buy and ps and ps not in ("开放申购",):
            flag = f"  <-- 申购状态为「{ps}」"
            problems.append(f"{code} 申购状态「{ps}」，买入可能受限")
        if code in sell and rs and rs not in ("开放赎回",):
            flag = f"  <-- 赎回状态为「{rs}」"
            problems.append(f"{code} 赎回状态「{rs}」，卖出可能受限")
        print(f"  {code} {str(x.get('name',''))[:22]:<24} 申购={ps} 赎回={rs}{flag}")

    # 交易成本
    print("\n[4] 交易成本估算")
    print(f"  （赎回费按持有 {args.hold_days} 天档位估算；实际以你的真实持有天数为准）")
    total_cost = 0.0
    for x in sell:
        code = str(x["code"])
        amt = float(x["amount"])
        rate = x.get("redeem_rate")
        note = "（方案指定）"
        if rate is None:
            rate, note = pick_redeem_tier(fees.get(code, {}), args.hold_days)
        if rate is None:
            rate = 0.0
            note = "（!! 赎回费率未拉取/档位未匹配，按 0 计，需补拉）"
            problems.append(f"{code} 赎回费率未知，交易成本可能被低估")
        cost = amt * float(rate or 0)
        total_cost += cost
        print(f"  卖出 {code} {amt:>8.2f} 万 × {float(rate or 0)*100:.2f}% = {cost:>7.3f} 万 {note}")
    for x in buy:
        code = str(x["code"])
        amt = float(x["amount"])
        rate = x.get("purchase_rate")
        note = "（方案指定）"
        if rate is None:
            rate = (fees.get(code, {}) or {}).get("申购费率")
            note = "（官方申购状态表）"
        if rate is None:
            # 费率未知：不能按 0 计，否则会低估成本
            rate = 0.0
            note = "（!! 费率未拉取，按 0 计，需补拉）"
            problems.append(f"{code} 申购费率未知，交易成本可能被低估")
        cost = amt * float(rate or 0)
        total_cost += cost
        print(f"  买入 {code} {amt:>8.2f} 万 × {float(rate or 0)*100:.2f}% = {cost:>7.3f} 万 {note}")
    total_equity = sell_sum + keep_sum + buy_sum
    print(f"\n  交易成本合计 {total_cost:.4f} 万 = 总交易额的 {total_cost/max(total_equity,1e-9)*100:.4f}%")

    # 结论
    print("\n[5] 结论")
    if problems:
        for p in problems:
            print(f"  [!] {p}")
    else:
        print("  所有校验通过：资金守恒、持仓一致、可交易性正常。")

    res = {"资金守恒": {"卖出": sell_sum, "保留": keep_sum, "买入": buy_sum,
                        "追加现金": cash_in, "流量差额": diff, "流量通过": ok_flow,
                        "部署差额": diff2, "部署通过": ok_alloc},
           "问题": problems, "交易成本_万": total_cost,
           "交易成本占比": total_cost / max(total_equity, 1e-9)}
    save_json(wd, "09_verify.json", res)
    return res


# ----------------------------------------------------------------------------
# 子命令：archive / history —— 每日方案历史库
#
# 目的：workdir 是一次性的（每天一个新目录，可能被清理），而「哪天决定了
# 卖什么买什么、后来改成了什么」是跨日复用的核心资产。本区块把它固化到
# 一个持久目录，供后续出方案时对照（风格漂移 / 方案改动 / 执行偏差）。
#
# 历史库结构：
#   <history>/plans/<日期>_v<版本>.json   每日每版完整快照（逐只买卖 + 持仓基线 + 校验）
#   <history>/index.json                  索引（脚本读取入口）
#   <history>/ledger.csv                  台账（Excel 可直接打开）
# ----------------------------------------------------------------------------
def _wd_raw(args) -> str:
    """不创建目录地解析 workdir（history 命令只读）。"""
    wd = getattr(args, "workdir", None) or default_workdir()
    return os.path.abspath(wd)


def history_dir_of(args, wd: str) -> str:
    """历史库位置：--history-dir 优先，否则与 workdir 平级的 fund_history。

    次日的 workdir（fund_opt_YYYYMMDD）与今天同级，因此不加参数也能一直落到
    同一个库上，形成连续的逐日序列。
    """
    hd = getattr(args, "history_dir", None)
    if hd:
        return os.path.abspath(hd)
    return os.path.join(os.path.dirname(os.path.abspath(wd)), "fund_history")


def _role_map(wd: str) -> dict:
    """从 06_spec.json 取每只标的的角色：core / satellite / new_equity / solid。"""
    spec = load_json(wd, "06_spec.json", default={}) or {}
    roles = {}
    for key, role in (("core", "core"), ("satellites", "satellite"),
                      ("new_equity", "new_equity"), ("solid", "solid")):
        for code in (spec.get(key) or {}):
            roles[str(code)] = role
    return roles


def _agg_side(plan: dict, key: str) -> dict:
    """把 plan[key] 的列表按 code 汇总（同一 code 出现多次则金额相加）。"""
    out = {}
    for it in plan.get(key) or []:
        code = str(it.get("code") or "").strip()
        if not code:
            continue
        rec = out.setdefault(code, {"code": code, "name": "", "amount": 0.0})
        rec["amount"] += float(it.get("amount") or 0)
        if it.get("name"):
            rec["name"] = it["name"]
    return out


def normalize_positions(plan: dict, holdings: dict | None = None) -> list:
    """把 sell / keep / buy 三段规范成逐只「仓位动作」表。

    动作语义（按 sell 与 keep 是否同时出现来区分，这是净额法的关键）：
      clear   全清：在 sell、不在 keep
      reduce  减仓：同时在 sell 与 keep
      hold    保留：只在 keep
      buy     建仓：只在 buy
      add     加仓：在 buy 且在 keep
      switch  换仓：既卖又买
    before 取真实持仓快照市值（不在快照里则为 0），after = 保留 + 买入。
    """
    sell, keep, buy = _agg_side(plan, "sell"), _agg_side(plan, "keep"), _agg_side(plan, "buy")
    base = {}
    for f in (holdings or {}).get("funds") or []:
        code = str(f.get("code") or "")
        if code:
            base[code] = f

    codes = []
    for d in (sell, keep, buy):
        for c in d:
            if c not in codes:
                codes.append(c)

    rows = []
    for c in codes:
        s = sell.get(c, {}).get("amount", 0.0)
        k = keep.get(c, {}).get("amount", 0.0)
        b = buy.get(c, {}).get("amount", 0.0)
        name = (sell.get(c) or {}).get("name") or (keep.get(c) or {}).get("name") \
            or (buy.get(c) or {}).get("name") or (base.get(c) or {}).get("name") or ""
        if s > 0 and k > 0:
            action = "reduce"
        elif s > 0 and b > 0:
            action = "switch"
        elif s > 0:
            action = "clear"
        elif b > 0 and k > 0:
            action = "add"
        elif b > 0:
            action = "buy"
        elif k > 0:
            action = "hold"
        else:
            continue
        before = float((base.get(c) or {}).get("value") or 0)
        if action in ("clear", "reduce") and before <= 0:
            before = s + k
        rows.append({
            "code": c,
            "name": name,
            "action": action,
            "before": round(before, 2),
            "sold": round(s, 2),
            "bought": round(b, 2),
            "after": round(k + b, 2),
            "profit_rate": (base.get(c) or {}).get("profit_rate"),
        })
    rows.sort(key=lambda r: ({"clear": 0, "reduce": 1, "switch": 2, "buy": 3,
                              "add": 4, "hold": 5}[r["action"]], -r["sold"] - r["bought"]))
    return rows


ACTION_CN = {"clear": "全清", "reduce": "减仓", "hold": "保留",
             "buy": "建仓", "add": "加仓", "switch": "换仓"}


def _plan_fingerprint(positions: list) -> str:
    """内容指纹：仅由逐只动作与金额决定，用于同日重复归档的幂等判断。"""
    core = [[p["code"], p["action"], round(p["sold"], 2), round(p["bought"], 2),
             round(p["after"], 2)] for p in positions]
    return json.dumps(core, ensure_ascii=False, sort_keys=True)


def build_snapshot(wd: str, args) -> dict:
    plan = load_json(wd, "08_plan.json")
    dv = load_json(wd, "09_verify.json", default={}) or None
    holdings = load_json(wd, "01_holdings.json", default={}) or {}
    news = load_json(wd, "00_news.json", default={}) or {}
    roles = _role_map(wd)

    positions = normalize_positions(plan, holdings)
    for p in positions:
        p["role"] = roles.get(p["code"])

    date = getattr(args, "date", None)
    if not date:
        gen = str(plan.get("generated_at") or "")
        m = re.search(r"(\d{4}-\d{2}-\d{2})", gen)
        date = m.group(1) if m else datetime.now().strftime("%Y-%m-%d")

    def tot(key):
        return round(sum(float(it.get("amount") or 0) for it in plan.get(key) or []), 2)

    sell_t, buy_t, keep_t = tot("sell"), tot("buy"), tot("keep")
    by_action = {}
    for p in positions:
        by_action.setdefault(p["action"], []).append(p)

    # 风格占比：按 spec 角色聚合，用来跨日观察「权益/固收+」是否漂移
    style = {"equity": 0.0, "solid": 0.0, "unknown": 0.0}
    for p in positions:
        if p["action"] in ("clear", "reduce"):
            amt = p["after"]
        else:
            amt = p["after"]
        if p["role"] in ("core", "satellite", "new_equity"):
            style["equity"] += amt
        elif p["role"] == "solid":
            style["solid"] += amt
        else:
            style["unknown"] += amt

    fund_total = float((holdings or {}).get("fund_total") or 0) or \
        sum(float(f.get("value") or 0) for f in (holdings or {}).get("funds") or [])
    cash_total = float((holdings or {}).get("cash_total") or 0)
    cash_keep = float(plan.get("cash_keep") or 0)
    cash_in = float(plan.get("cash_in") or plan.get("cash_in_from_hqb") or 0)

    gate = None
    if dv:
        problems = dv.get("问题") or []
        flow = dv.get("资金守恒") or {}
        passed = (not problems) and bool(flow.get("流量通过", True)) and bool(flow.get("部署通过", True))
        gate = {
            "passed": passed,
            "problems": problems,
            "cost": round(float(dv.get("交易成本_万") or 0), 4),
            "cost_ratio": round(float(dv.get("交易成本占比") or 0), 6),
            "sell_check": flow.get("卖出"),
            "buy_check": flow.get("买入"),
            "deploy_check": flow.get("部署差额"),
        }

    return {
        "date": date,
        "scheme": plan.get("scheme") or "",
        "generated_at": plan.get("generated_at") or "",
        "archived_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source_workdir": wd,
        "news_date": (news or {}).get("date"),
        "report": getattr(args, "report", None),
        "note": getattr(args, "note", None) or plan.get("note"),
        "baseline": {
            "total": (holdings or {}).get("total"),
            "fund_total": round(fund_total, 2),
            "cash_total": round(cash_total, 2),
            "holdings": [{"code": f.get("code"), "name": f.get("name"),
                          "value": f.get("value"), "profit_rate": f.get("profit_rate")}
                         for f in (holdings or {}).get("funds") or []],
        },
        "summary": {
            "sell_total": sell_t, "keep_total": keep_t, "buy_total": buy_t,
            "cash_keep": round(cash_keep, 2), "cash_in": round(cash_in, 2),
            "clear": len(by_action.get("clear", [])),
            "reduce": len(by_action.get("reduce", [])),
            "hold": len(by_action.get("hold", [])),
            "buy": len(by_action.get("buy", [])),
            "add": len(by_action.get("add", [])),
            "style": {k: round(v, 2) for k, v in style.items()},
        },
        "positions": positions,
        "verify": gate,
        "_fingerprint": _plan_fingerprint(positions),
    }


def _load_snapshots(hd: str) -> list:
    """读取历史库全部快照，按日期、版本升序。"""
    pdir = os.path.join(hd, "plans")
    if not os.path.isdir(pdir):
        return []
    out = []
    for fn in os.listdir(pdir):
        if not fn.endswith(".json"):
            continue
        try:
            snap = json.load(open(os.path.join(pdir, fn), encoding="utf-8"))
            snap["_file"] = fn
            snap["_fingerprint"] = _plan_fingerprint(snap.get("positions") or [])
            out.append(snap)
        except Exception:
            continue
    out.sort(key=lambda s: (s.get("date") or "", int(s.get("version") or 0)))
    return out


def _rebuild_index(hd: str, snaps: list) -> None:
    """重建 index.json 与 ledger.csv（全量重写，避免增量追加产生漂移）。"""
    idx = {
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "history_dir": hd,
        "count": len(snaps),
        "days": sorted({s.get("date") for s in snaps if s.get("date")}),
        "entries": [{
            "date": s.get("date"),
            "version": s.get("version"),
            "file": s.get("_file"),
            "scheme": s.get("scheme"),
            "summary": s.get("summary"),
            "gate": (s.get("verify") or {}).get("passed"),
            "report": s.get("report"),
        } for s in snaps],
    }
    with open(os.path.join(hd, "index.json"), "w", encoding="utf-8") as f:
        json.dump(idx, f, ensure_ascii=False, indent=1)

    cols = ["日期", "版本", "方案", "总资产", "基金市值", "现金", "卖出", "买入", "保留",
            "现金留存", "追加投入", "交易成本", "成本占比", "门禁", "新闻日期",
            "全清", "减仓", "保留数", "建仓", "报告", "备注"]
    with open(os.path.join(hd, "ledger.csv"), "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for s in snaps:
            sm = s.get("summary") or {}
            bl = s.get("baseline") or {}
            vf = s.get("verify") or {}
            w.writerow([
                s.get("date"), s.get("version"), s.get("scheme"),
                bl.get("total"), bl.get("fund_total"), bl.get("cash_total"),
                sm.get("sell_total"), sm.get("buy_total"), sm.get("keep_total"),
                sm.get("cash_keep"), sm.get("cash_in"),
                vf.get("cost"), vf.get("cost_ratio"),
                "PASS" if vf.get("passed") else ("FAIL" if vf else "未校验"),
                s.get("news_date"),
                sm.get("clear"), sm.get("reduce"), sm.get("hold"), sm.get("buy"),
                s.get("report"), (s.get("note") or "").replace("\n", " ")[:120],
            ])


def cmd_archive(args):
    wd = workdir_of(args)
    hd = history_dir_of(args, wd)
    os.makedirs(os.path.join(hd, "plans"), exist_ok=True)

    snap = build_snapshot(wd, args)
    snaps = _load_snapshots(hd)

    # 同日幂等：内容指纹相同则跳过；不同则递增版本（改版留痕，不覆盖）
    same_day = [s for s in snaps if s.get("date") == snap["date"]]
    for s in same_day:
        if s.get("_fingerprint") == snap["_fingerprint"] and not getattr(args, "force", False):
            print(f"[=] {snap['date']} 已有内容完全相同的方案（v{s.get('version')}），跳过归档。")
            print(f"    如需强制留版，加 --force。历史库: {hd}")
            return
    version = max([int(s.get("version") or 0) for s in same_day], default=0) + 1
    snap["version"] = version
    snap.pop("_fingerprint", None)

    fn = f"{snap['date']}_v{version}.json"
    p = os.path.join(hd, "plans", fn)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(snap, f, ensure_ascii=False, indent=1)

    snaps = _load_snapshots(hd)
    _rebuild_index(hd, snaps)

    sm = snap["summary"]
    bl = snap["baseline"]
    print("\n" + "=" * 100)
    print(f"[archived] {p}")
    print(f"  日期 {snap['date']} v{version}｜方案 {snap['scheme']}")
    print(f"  基线 总资产 {bl.get('total')} 万（基金 {bl.get('fund_total')} / 现金 {bl.get('cash_total')}）")
    print(f"  动作 全清 {sm['clear']} 只 {sm['sell_total']:.2f} 万｜减仓 {sm['reduce']} 只｜"
          f"保留 {sm['hold']} 只 {sm['keep_total']:.2f} 万｜建仓/加仓 {sm['buy'] + sm['add']} 只 {sm['buy_total']:.2f} 万")
    vf = snap.get("verify") or {}
    print(f"  校验 {'PASS' if vf.get('passed') else 'FAIL' if vf else '未校验'}"
          f"｜交易成本 {vf.get('cost', 0)} 万（{float(vf.get('cost_ratio') or 0) * 100:.4f}%）")
    print(f"  历史库共 {len(snaps)} 版，覆盖 {len({s.get('date') for s in snaps})} 个交易日 → {hd}")

    # 归档即刻给出与上一版的差异，让方案演化即时可见
    prev = [s for s in snaps if (s.get("date"), int(s.get("version") or 0)) <
            (snap["date"], version)]
    if prev:
        _print_diff(prev[-1], snap)
    print("=" * 100 + "\n")


def _pos_map(snap: dict) -> dict:
    return {p["code"]: p for p in snap.get("positions") or []}


def _print_diff(old: dict, new: dict) -> None:
    """两版方案的逐只差异：进出场、动作变化、金额变化。"""
    a, b = _pos_map(old), _pos_map(new)
    print(f"\n--- 与上一版差异（{old.get('date')} v{old.get('version')} → "
          f"{new.get('date')} v{new.get('version')}）---")

    added = [b[c] for c in b if c not in a]
    removed = [a[c] for c in a if c not in b]
    changed = []
    for c in b:
        if c not in a:
            continue
        pa, pb = a[c], b[c]
        d_sold = round(pb["sold"] - pa["sold"], 2)
        d_buy = round(pb["bought"] - pa["bought"], 2)
        d_after = round(pb["after"] - pa["after"], 2)
        if pb["action"] != pa["action"] or abs(d_sold) >= 0.01 or abs(d_buy) >= 0.01:
            changed.append((pa, pb, d_sold, d_buy, d_after))

    if added:
        print("  新增标的：")
        for p in added:
            print(f"    + {p['code']} {p['name'][:22]:<22} {ACTION_CN.get(p['action'], p['action'])} "
                  f"买入 {p['bought']:.2f}｜期末 {p['after']:.2f}")
    if removed:
        print("  移出标的：")
        for p in removed:
            print(f"    - {p['code']} {p['name'][:22]:<22} 原动作 {ACTION_CN.get(p['action'], p['action'])} "
                  f"｜原期末 {p['after']:.2f}")
    if changed:
        print("  金额/动作变化：")
        for pa, pb, ds, db, da in changed:
            tag = ""
            if pa["action"] != pb["action"]:
                tag = f"  [{ACTION_CN.get(pa['action'], pa['action'])}→{ACTION_CN.get(pb['action'], pb['action'])}]"
            print(f"    ~ {pb['code']} {pb['name'][:20]:<20} "
                  f"卖出 {pa['sold']:.2f}→{pb['sold']:.2f}（{ds:+.2f}）"
                  f"｜买入 {pa['bought']:.2f}→{pb['bought']:.2f}（{db:+.2f}）"
                  f"｜期末 {pa['after']:.2f}→{pb['after']:.2f}{tag}")
    if not (added or removed or changed):
        print("  （逐只动作与金额完全一致）")

    sa, sb = old.get("summary") or {}, new.get("summary") or {}
    fa = sum((sa.get("style") or {}).values())
    fb = sum((sb.get("style") or {}).values())
    print(f"  汇总：卖出 {sa.get('sell_total', 0):.2f}→{sb.get('sell_total', 0):.2f}"
          f"｜买入 {sa.get('buy_total', 0):.2f}→{sb.get('buy_total', 0):.2f}"
          f"｜现金留存 {sa.get('cash_keep', 0):.2f}→{sb.get('cash_keep', 0):.2f}"
          f"｜期末基金市值 {fa:.2f}→{fb:.2f}")


def _dw(s) -> int:
    """东亚宽度：中文/全角按 2 列计，用于控制台对齐。"""
    import unicodedata
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in str(s))


def _clip(s, width: int) -> str:
    """按显示宽度截断（不是按字符数），超出部分以 … 结尾。"""
    import unicodedata
    s = str(s)
    if _dw(s) <= width:
        return s
    out, w = "", 0
    for ch in s:
        cw = 2 if unicodedata.east_asian_width(ch) in "WF" else 1
        if w + cw > width - 1:
            break
        out += ch
        w += cw
    return out + "…"


def _pad(s, width: int, align: str = "<") -> str:
    """按显示宽度补空格，并固定追加一列间隔，避免相邻列粘连。"""
    s = str(s)
    gap = max(0, width - _dw(s))
    body = (" " * gap + s) if align == ">" else (s + " " * gap)
    return body + " "


def cmd_history(args):
    wd = _wd_raw(args)
    hd = history_dir_of(args, wd)
    snaps = _load_snapshots(hd)
    if not snaps:
        print(f"[!] 历史库为空或不存在: {hd}")
        print("    先跑 archive 归档当日方案：pipeline.py --workdir <目录> archive")
        return

    # 单只轨迹
    if getattr(args, "code", None):
        code = str(args.code).strip()
        hits = [(s, _pos_map(s).get(code)) for s in snaps]
        hits = [(s, p) for s, p in hits if p]
        if not hits:
            print(f"[!] 历史库中没有 {code} 的任何处置记录")
            return
        name = hits[-1][1].get("name") or ""
        print(f"\n{code} {name} 的处置轨迹（{len(hits)} 条）")
        print("-" * 88)
        print(_pad("日期", 12) + _pad("版", 5) + _pad("动作", 7) + _pad("卖出", 10, ">")
              + _pad("买入", 10, ">") + _pad("期末", 10, ">") + _pad("角色", 12))
        for s, p in hits:
            print(_pad(s.get("date"), 12) + _pad("v%s" % s.get("version"), 5)
                  + _pad(ACTION_CN.get(p["action"], p["action"]), 7)
                  + _pad("%.2f" % p["sold"], 10, ">") + _pad("%.2f" % p["bought"], 10, ">")
                  + _pad("%.2f" % p["after"], 10, ">") + _pad(p.get("role") or "-", 12))
        print("-" * 88)
        print(f"计划口径累计：卖出 {sum(p['sold'] for _, p in hits):.2f} 万"
              f"｜买入 {sum(p['bought'] for _, p in hits):.2f} 万"
              f"｜最新期末 {hits[-1][1]['after']:.2f} 万")
        print("注：动作均为「相对当日持仓基线」。跨日重复出现「建仓」表示每天重新规划时该标的"
              "都不在原持仓里，不等于连续加仓三次；")
        print("    同日多版是替换而非追加。累计仅用于看方向，不用于核账。\n")
        return

    # 与上一版差异
    if getattr(args, "diff", False):
        if len(snaps) < 2:
            print("[!] 历史库只有一版，暂无可对比对象")
            return
        n = max(1, int(getattr(args, "last", 2) or 2))
        for i in range(max(1, len(snaps) - n + 1), len(snaps)):
            _print_diff(snaps[i - 1], snaps[i])
        print()
        return

    # 持仓漂移：用真实持仓快照对比，推断这期间账户实际发生了什么
    if getattr(args, "drift", False):
        if len(snaps) < 2:
            print("[!] 至少需要两版快照才能比对持仓漂移")
            return
        old, new = snaps[-2], snaps[-1]
        a = {str(f.get("code")): f for f in (old.get("baseline") or {}).get("holdings") or []}
        b = {str(f.get("code")): f for f in (new.get("baseline") or {}).get("holdings") or []}
        print(f"\n持仓漂移 {old.get('date')} v{old.get('version')} → "
              f"{new.get('date')} v{new.get('version')}（真实快照对比）")
        print("-" * 96)
        print(_pad("代码", 9) + _pad("名称", 26) + _pad("上期市值", 12, ">")
              + _pad("本期市值", 12, ">") + _pad("变化", 12, ">") + "  推断")
        rows = []
        for c in sorted(set(a) | set(b)):
            va = float((a.get(c) or {}).get("value") or 0)
            vb = float((b.get(c) or {}).get("value") or 0)
            # 容差：0.5 万或 1%，低于此视为净值波动而非操作
            if abs(vb - va) < max(0.5, va * 0.01):
                continue
            name = (b.get(c) or a.get(c) or {}).get("name") or ""
            if va > 0 and vb <= 0.01:
                infer = "已全部赎回/转出"
            elif va <= 0.01 and vb > 0:
                infer = "新买入"
            elif vb < va:
                infer = "部分赎回（约 %.2f 万）" % (va - vb)
            else:
                infer = "加仓（约 %.2f 万）" % (vb - va)
            rows.append((c, name, va, vb, vb - va, infer))
        for r in sorted(rows, key=lambda x: -abs(x[4])):
            print(_pad(r[0], 9) + _pad(r[1][:24], 26) + _pad("%.2f" % r[2], 12, ">")
                  + _pad("%.2f" % r[3], 12, ">") + _pad("%+.2f" % r[4], 12, ">") + "  " + r[5])
        oa = (old.get("baseline") or {})
        ob = (new.get("baseline") or {})
        print("-" * 96)
        print(f"基金市值 {oa.get('fund_total')} → {ob.get('fund_total')}"
              f"｜现金 {oa.get('cash_total')} → {ob.get('cash_total')}"
              f"｜总资产 {oa.get('total')} → {ob.get('total')}")
        print("注：现金增加通常对应赎回回款，可与上表卖出项交叉印证；"
              "总资产变化含净值涨跌，不全是买卖所致。\n")
        return

    # 累计口径
    if getattr(args, "cumulative", False):
        days = sorted({s.get("date") for s in snaps})
        # 每日最终版：最接近「实际执行的计划」，避免同日改版被重复累加
        dlast = {}
        for s in snaps:
            d = s.get("date")
            if d not in dlast or int(s.get("version") or 0) > int(dlast[d].get("version") or 0):
                dlast[d] = s
        finals = [dlast[d] for d in days]

        def _agg(seq):
            se = sum(float((s.get("summary") or {}).get("sell_total") or 0) for s in seq)
            bu = sum(float((s.get("summary") or {}).get("buy_total") or 0) for s in seq)
            co = sum(float((s.get("verify") or {}).get("cost") or 0) for s in seq)
            return se, bu, co

        s_fin, b_fin, c_fin = _agg(finals)
        s_all, b_all, c_all = _agg(snaps)
        last_total = float((snaps[-1].get("baseline") or {}).get("total") or 0)
        pct = f"（占最新总资产 {c_fin / last_total * 100:.4f}%）" if last_total else ""

        sell_by, buy_by = {}, {}
        for s in finals:
            for p in s.get("positions") or []:
                if p["sold"]:
                    sell_by[p["code"]] = sell_by.get(p["code"], 0) + p["sold"]
                if p["bought"]:
                    buy_by[p["code"]] = buy_by.get(p["code"], 0) + p["bought"]

        print(f"\n历史区间 {days[0]} ~ {days[-1]}"
              f"（{len(days)} 个交易日 / {len(snaps)} 版方案）")
        print(f"每日最终版口径（{len(finals)} 天，最接近实际执行的计划）："
              f"卖出 {s_fin:.2f} 万｜买入 {b_fin:.2f} 万｜交易成本 {c_fin:.4f} 万{pct}")
        print(f"全部版本口径（{len(snaps)} 版，含同日改版重复计入）："
              f"卖出 {s_all:.2f} 万｜买入 {b_all:.2f} 万｜交易成本 {c_all:.4f} 万")

        def _nm(code):
            return next((p["name"] for s in reversed(finals) for p in s.get("positions") or []
                         if p["code"] == code), "")

        print("\n累计卖出 Top（每日最终版口径）：")
        for c, v in sorted(sell_by.items(), key=lambda x: -x[1])[:8]:
            print(f"  {c} {_clip(_nm(c), 24):<26}{v:>9.2f}")
        print("累计买入 Top（每日最终版口径）：")
        for c, v in sorted(buy_by.items(), key=lambda x: -x[1])[:8]:
            print(f"  {c} {_clip(_nm(c), 24):<26}{v:>9.2f}")
        print("\n注：以上均为「计划口径」而非成交。真实执行看 --drift；"
              "同日改版是替换而非追加。\n")
        return

    # 默认：台账
    print(f"\n方案历史台账（{len({s.get('date') for s in snaps})} 个交易日 / "
          f"{len(snaps)} 版）  库: {hd}")
    print("=" * 122)
    print(_pad("日期", 12) + _pad("版", 5) + _pad("方案", 34) + _pad("总资产", 10, ">")
          + _pad("卖出", 9, ">") + _pad("买入", 9, ">") + _pad("现金留存", 10, ">")
          + _pad("成本", 8, ">") + _pad("门禁", 7) + "报告")
    print("-" * 122)
    for s in snaps:
        sm, bl, vf = s.get("summary") or {}, s.get("baseline") or {}, s.get("verify") or {}
        gate = "PASS" if vf.get("passed") else ("FAIL" if vf else "未校验")
        tot_s = ("%.2f" % bl["total"]) if bl.get("total") is not None else "-"
        print(_pad(s.get("date"), 12) + _pad("v%s" % s.get("version"), 5)
              + _pad(_clip(s.get("scheme") or "", 34), 34)
              + _pad(tot_s, 10, ">")
              + _pad("%.2f" % (sm.get("sell_total") or 0), 9, ">")
              + _pad("%.2f" % (sm.get("buy_total") or 0), 9, ">")
              + _pad("%.2f" % (sm.get("cash_keep") or 0), 10, ">")
              + _pad("%.2f" % (vf.get("cost") or 0), 8, ">")
              + _pad(gate, 7) + (s.get("report") or "-"))
    print("=" * 122)
    print("下一步：--diff 看最近改动｜--code <代码> 看单只轨迹｜"
          "--drift 看实际持仓漂移｜--cumulative 看累计口径")
    print(f"台账 CSV（Excel 可开）: {os.path.join(hd, 'ledger.csv')}\n")


# ----------------------------------------------------------------------------
# 子命令：collect —— 一键数据采集（确定性部分）
# ----------------------------------------------------------------------------
def cmd_collect(args):
    """一次性完成：holdings → candidates → nav → fees → analyze。

    决策部分（schemes / oos / backtest / plan / verify）需要人工判断，不在此自动执行。
    """
    wd = workdir_of(args)
    print("#" * 100)
    print("# 阶段 1/5  账户持仓")
    print("#" * 100)
    cmd_holdings(args)

    print("\n" + "#" * 100)
    print("# 阶段 2/5  候选池")
    print("#" * 100)
    for p in (args.preset or ["solidplus"]):
        a2 = argparse.Namespace(**vars(args))
        a2.preset = [p]
        cmd_candidates(a2)

    print("\n" + "#" * 100)
    print("# 阶段 3/5  净值序列")
    print("#" * 100)
    codes = [c.strip() for c in (args.codes or "").split(",") if c.strip()] or None
    if codes is None:
        h = load_json(wd, "01_holdings.json")
        codes = [f["code"] for f in h["funds"]]
        # 追加候选池中的可交易标的（用于对比）；items 已做份额去重
        cand = load_json(wd, "02_candidates.json", {})
        extra = []
        for pool in cand.get("pools", {}).values():
            for it in pool["items"][: args.extra_nav]:
                if it["code"] not in codes:
                    extra.append(it["code"])
        codes = codes + extra
    # 若已有决策规格，把规格里用到的代码也纳入净值抓取（否则回测会静默丢弃这些标的）
    if os.path.exists(out_path(wd, "06_spec.json")):
        spec = load_json(wd, "06_spec.json")
        spec_codes = set()
        for key in ("core", "new_equity", "solid"):
            spec_codes |= set((spec.get(key) or {}).keys())
        spec_codes |= set((spec.get("satellites") or {}).keys())
        for v in (spec.get("variants") or {}).values():
            for key in ("core", "new_equity", "solid"):
                spec_codes |= set((v.get(key) or {}).keys())
            spec_codes |= set((v.get("satellites") or {}).keys())
        added = [c for c in spec_codes if c not in codes]
        if added:
            print(f"  规格中额外纳入 {len(added)} 只：{', '.join(sorted(added))}")
            codes = codes + sorted(added)
    a3 = argparse.Namespace(**vars(args))
    a3.codes = ",".join(codes)
    cmd_nav(a3)

    print("\n" + "#" * 100)
    print("# 阶段 4/5  费率与交易状态")
    print("#" * 100)
    a4 = argparse.Namespace(**vars(args))
    a4.codes = ",".join(codes)
    cmd_fees(a4)

    print("\n" + "#" * 100)
    print("# 阶段 5/5  风险 / 相关 / 优化器")
    print("#" * 100)
    cmd_analyze(args)

    print("\n" + "=" * 100)
    print("数据采集完成。接下来由决策流程接手：")
    print(f"  1) 读 {os.path.join(wd, '05_analysis.json')} 与候选池，写 06_spec.json（决策规格）")
    print(f"  2) pipeline.py schemes   生成多套方案")
    print(f"  3) pipeline.py oos       样本外验证")
    print(f"  4) pipeline.py backtest  回测对比")
    print(f"  5) pipeline.py plan --scheme <名称>  →  06 pipeline.py verify")
    print("=" * 100)
    return True


# ----------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description="基金组合诊断与调仓决策流水线")
    ap.add_argument("--workdir", default=None, help="工作目录（默认 ./fund_run）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("doctor", help="环境自检")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("collect", help="一键采集：持仓+候选池+净值+费率+分析")
    p.add_argument("--preset", nargs="+", default=None, help="候选池预设")
    p.add_argument("--fcode", default=None, help="指定基金代码（逗号分隔）")
    p.add_argument("--codes", default=None, help="指定基金代码，逗号分隔")
    p.add_argument("--top", type=int, default=15, help="每个池打印前 N 只")
    p.add_argument("--extra-nav", type=int, default=8, help="每池额外拉取净值的候选数")
    p.add_argument("--years", type=float, default=3, help="净值回溯年数")
    p.add_argument("--fresh", action="store_true", help="忽略已有净值，全部重拉")
    p.add_argument("--skip-existing", action="store_true", default=True,
                   help="跳过已有净值的基金（默认开启）")
    p.set_defaults(func=cmd_collect)

    p = sub.add_parser("holdings", help="拉取真实账户持仓")
    p.set_defaults(func=cmd_holdings)

    p = sub.add_parser("candidates", help="条件选基扩候选池")
    p.add_argument("--preset", nargs="+", default=None,
                   help=f"候选池预设，可选 {list(PRESETS)}")
    p.add_argument("--fcode", default=None, help="指定基金代码（逗号分隔），覆盖预设筛选")
    p.add_argument("--top", type=int, default=15, help="每个池打印前 N 只")
    p.set_defaults(func=cmd_candidates)

    p = sub.add_parser("nav", help="拉取净值序列")
    p.add_argument("--codes", default=None, help="基金代码，逗号分隔；缺省用全部持仓")
    p.add_argument("--years", type=float, default=3, help="回溯年数")
    p.add_argument("--fresh", action="store_true", help="忽略已有净值，全部重拉")
    p.add_argument("--skip-existing", action="store_true", default=True,
                   help="跳过已有净值的基金（默认开启）")
    p.set_defaults(func=cmd_nav)

    p = sub.add_parser("fees", help="拉取费率与交易状态")
    p.add_argument("--codes", default=None, help="基金代码，逗号分隔")
    p.set_defaults(func=cmd_fees)

    p = sub.add_parser("analyze", help="风险/相关/优化器分析")
    p.set_defaults(func=cmd_analyze)

    p = sub.add_parser("schemes", help="由 06_spec.json 生成多套方案")
    p.set_defaults(func=cmd_schemes)

    p = sub.add_parser("oos", help="样本外验证（防过拟合）")
    p.add_argument("--split-days", type=int, default=365, help="test 段长度（天）")
    p.set_defaults(func=cmd_oos)

    p = sub.add_parser("plan", help="由选定方案推导操作清单")
    p.add_argument("--scheme", required=True, help="06_schemes.json 中的方案名")
    p.add_argument("--cash-in", type=float, default=0.0, help="从现金类追加投入（万元）")
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("backtest", help="多方案回测")
    p.set_defaults(func=cmd_backtest)

    p = sub.add_parser("verify", help="最终方案校验")
    p.add_argument("--hold-days", type=int, default=365, help="赎回费按持有多少天估算")
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("screen", help="候选增强：4433 业绩排名 + 经理筛选（investool 方法论，可选）")
    p.add_argument("--codes", default=None, help="指定基金代码，逗号分隔；缺省=候选池+持仓并集")
    p.add_argument("--fresh", action="store_true", help="忽略缓存重新拉取排名/经理数据")
    p.set_defaults(func=cmd_screen)

    p = sub.add_parser("news-check", help="新闻先行门禁：校验 00_news.json 是否当日/完整/全覆盖")
    p.set_defaults(func=cmd_news_check)

    p = sub.add_parser("profile", help="多角度详尽记分卡（9 个角度逐只分析）")
    p.add_argument("--codes", default=None, help="指定基金代码，逗号分隔；缺省=全部持仓")
    p.add_argument("--all", action="store_true", help="除持仓外，把候选池也纳入分析")
    p.set_defaults(func=cmd_profile)

    p = sub.add_parser("archive", help="把当日方案固化进持久历史库（逐只买卖+持仓基线+校验）")
    p.add_argument("--history-dir", default=None,
                   help="历史库目录（默认=workdir 同级的 fund_history，跨日自动续接）")
    p.add_argument("--date", default=None, help="覆盖归档日期 YYYY-MM-DD（默认取 generated_at）")
    p.add_argument("--report", default=None, help="关联的报告文件名")
    p.add_argument("--note", default=None, help="备注（覆盖 08_plan.json 的 note）")
    p.add_argument("--force", action="store_true", help="同内容也强制留一个新版本")
    p.set_defaults(func=cmd_archive)

    p = sub.add_parser("history", help="读取历史库：台账/差异/单只轨迹/持仓漂移/累计")
    p.add_argument("--history-dir", default=None, help="历史库目录（默认同上）")
    p.add_argument("--diff", action="store_true", help="看最近 last 版之间的逐只差异")
    p.add_argument("--last", type=int, default=2, help="--diff 时对比最近多少版（默认 2）")
    p.add_argument("--code", default=None, help="查某只基金的历史处置轨迹")
    p.add_argument("--drift", action="store_true", help="对比最近两版真实持仓，推断实际执行")
    p.add_argument("--cumulative", action="store_true", help="累计买卖额与累计交易成本")
    p.set_defaults(func=cmd_history)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
