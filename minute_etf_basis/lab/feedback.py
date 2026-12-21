"""Local statistics and the allowlisted model boundary."""
import json
import math

from ..backtest import annualized
from ..utilization import usage_stats
from .. import dividends, benchmark
from .rules import DEFAULT, FRONT, HOLD, OPTIONS, validate

LONG_ONLY = "只卖ETF买期货"

DIRECTIONS = ("综合", "基差择时", "跨期限选约", "仓位调整", "波动过滤", "速度趋势", "均线偏离", LONG_ONLY)
DEFAULTS = {"候选数": 6, "保留数": 3, "探索%": 50, "并行": 2, "Token预算": 0, "停滞轮数": 4}
FIELDS = benchmark.FIELDS + ("半基点年化","一基点年化","交易日", "收益", "回撤", "夏普", "成交笔数", "成交日", "开仓信号", "退出信号", "指令行",
          "完整周期", "周期胜率", "盈亏比", "平均占用率", "平均ETF偏离率",
          "平均份额使用率","最高份额使用率","份额使用日占比","使用日平均份额率", "费用率", "滑点率",
          "红利差额率", "年化双腿成交额倍数", "持仓日占比", "持仓日平均偏离", "盈利月占比", "最差月损益率", "ETF成交率")


def annual(m):
    if not m:
        return None
    if "年化收益" in m:
        return m["年化收益"]
    return annualized(m.get("收益"), m.get("交易日") or len(m.get("净值", [])))


def annual_text(m):
    value = annual(m)
    return "—" if value is None else f"{value:.3%}"


def statistics(out):
    d, trades, frame = out["每日"], out["成交"], out["初步信号"]
    quota = float(d.额度本金.iloc[0])
    pnl = out["周期"].净损益
    pos = out["组合"]
    deviation = (pos.ETF偏离.abs()/pos.ETF底仓).fillna(0)
    held = deviation[deviation > 0]
    monthly = d.groupby(d.日期.str[:7]).净损益.sum()/quota
    orders = out["订单"]
    spot = orders[orders.方向.isin(["买入","卖出"])]
    groups = {}
    for key, t in trades.groupby(trades.分钟.astype(str).lt("12:00")):
        groups["上午" if key else "下午"] = t
    for code, t in trades.groupby("实际标的"):
        if code[:2].isalpha():
            groups[code] = t
    breakdown = {}
    for name, t in groups.items():
        net = t.已实现毛损益.sum()-t.手续费.sum()-t.印花税.sum()
        breakdown[name] = [len(t), float(net/quota)]
    decisions = out["决策"]
    reasons = {}
    if len(decisions):
        reasons = decisions.loc[decisions.处理.ne("无新信号"), "处理"].value_counts().head(4).to_dict()
    return dict(**usage_stats(pos), 开仓信号=int(frame.信号.isin([-1, 1]).sum()), 退出信号=int(frame.信号.eq(0).sum()),
                指令行=len(out["指令"]), 决策摘要=reasons, 完整周期=len(pnl),
                周期胜率=float((pnl > 0).mean()) if len(pnl) else None,
                盈亏比=float(-pnl[pnl > 0].mean()/pnl[pnl < 0].mean()) if pnl.min()<0<pnl.max() else None,
                平均占用率=float(d.最大占用.mean()/quota),
                平均ETF偏离率=float(deviation.mean()), 持仓日占比=len(held)/len(pos),
                持仓日平均偏离=float(held.mean()) if len(held) else None,
                红利差额率=float(d.分红损益.sum()/quota), 年化双腿成交额倍数=float(trades.成交额.sum()/quota*252/len(d)),
                盈利月占比=float((monthly>0).mean()), 最差月损益率=float(monthly.min()),
                ETF成交率=float(spot.成交.sum()/spot.数量.sum()) if spot.数量.sum() else None,
                费用率=float((d.手续费+d.印花税).sum()/quota), 滑点率=float(d.滑点成本.sum()/quota),
                分组已实现=breakdown, 回撤序列=d.额度回撤.tolist())


def reasons(s, cfg):
    issues = []
    if not s["成交日"]:
        issues.append("无成交" if "开仓信号" not in s else
                      "无开仓信号" if not s["开仓信号"] else
                      "有信号无指令" if not s["指令行"] else "有指令无成交")
    if s["成交日"] < cfg["最少成交日"]:
        issues.append("成交日不足")
    if s["收益"] <= 0:
        issues.append("收益非正")
    if s["回撤"] > cfg["回撤上限"]:
        issues.append("回撤超限")
    return issues


def training_rank(rows):
    return sorted((t for t in rows if "训练" in t),
                  key=lambda t: t["训练"]["收益"]-t["训练"]["回撤"], reverse=True)


def training_view(t, cfg):
    item = {k:t[k] for k in ("规则","品种","训练","编号","轮次","开始回测") if k in t}
    if "训练" in item:
        item["状态"] = "未通过" if reasons(item["训练"], cfg) else "候选"
    else:
        item["状态"] = t["状态"]
        item["原因"] = t.get("原因", "")
    return item


def score(t):
    return t["验证"]["收益"] - t["验证"]["回撤"]


def rank(rows):
    return sorted((t for t in rows if "验证" in t), key=score, reverse=True)


def counts(rows, training=False):
    valid = training_rank(rows) if training else rank(rows)
    return dict(生成=len(rows), 已回测=sum("训练" in t or "开始回测" in t for t in rows),
                有效=len(valid), 重复=sum(t["状态"] == "重复" for t in rows),
                失败=sum(t["状态"] in ("格式无效", "模拟异常") for t in rows),
                淘汰=sum(t["状态"] == "未通过" for t in valid),
                无成交=sum(not t["训练" if training else "验证"]["成交日"] for t in valid))


def number(x):
    return round(float(x), 7) if isinstance(x, (int, float)) and math.isfinite(x) else None


def public_feedback(trial):
    data = {"状态": trial["状态"] if trial["状态"] in ("格式无效", "模拟异常", "重复", "未通过", "候选") else "未知"}
    if trial.get("品种") in ("IF","IH","IC","IM"):
        data["品种"]=trial["品种"]
    reason = trial.get("原因", "")
    if reason in ("预热不足", "未返回有效候选列表", "规则字段、选项或范围错误", "已有同参数规则", "违反研究方向", "未按要求生成当月持有"):
        data["原因"] = reason
    elif data["状态"] == "模拟异常":
        data["原因"] = "验证模拟失败" if "训练" in trial else "训练模拟失败"
    if "规则" in trial:
        data["规则"] = validate(trial["规则"])
    safe_reasons = {"临期禁开或日历不足", "不在开仓时段或禁止加仓", "期货方向额度不足", "当日交易频率或额度限制",
                    "ETF 额度或可卖份额不足", "ETF 日内方向或强平预留冲突", "无需调整或不足一手"}
    for name in ("训练",):
        if name in trial:
            s = trial[name]
            part = data[name] = {k: number(s[k]) for k in FIELDS if k in s}
            part["年化收益"] = number(annual(s))
            part["限制"] = {k: number(v) for k, v in s.get("决策摘要", {}).items() if k in safe_reasons}
            part["分组已实现"] = {
                k if k in ("上午", "下午") else f"合约{i}": [number(n), number(r)]
                for i, (k, (n, r)) in enumerate(s.get("分组已实现", {}).items(), 1)}
    return data


def sensitivity(rows, training=False):
    top = training_rank(rows) if training else rank(rows)
    def measure(t):
        return t["训练"]["收益"]-t["训练"]["回撤"] if training else score(t)
    pairs = []
    for i, a in enumerate(top[:12]):
        for b in top[i+1:]:
            if a.get("品种") != b.get("品种"):
                continue
            keys = [k for k in DEFAULT if a["规则"][k] != b["规则"][k]]
            if len(keys) == 1:
                k = keys[0]
                pairs.append([k, validate(b["规则"])[k], validate(a["规则"])[k], number(measure(a)-measure(b))])
                if len(pairs) == 4:
                    return pairs
    return pairs


def objective(state):
    cfg = state["配置"]
    direction = cfg["方向"]
    if direction not in DIRECTIONS:
        raise ValueError("研究方向无效")
    stale = state.get("停滞", 0)
    if stale >= 2 and direction != LONG_ONLY:
        alternatives = DIRECTIONS[:-1]
        idx = alternatives.index(direction) if direction in alternatives else 0
        direction = alternatives[(idx+stale-1) % len(alternatives)]
    return direction


def diagnose(trial, cfg):
    if "训练" not in trial:
        return []
    issues = []
    m = trial["训练"]
    if not m["成交日"]:
        return ["未成交，区分未触发与交易限制"]
    cost = m.get("费用率",0)+m.get("滑点率",0)
    if cost and cost >= abs(m["收益"]):
        issues.append("成本超过净收益绝对值，扩大开平间距并比较换手")
    if m.get("红利差额率",0) < 0:
        issues.append("相对底仓少收红利，核对跨除息持仓影响")
    if m.get("ETF成交率") is not None and m["ETF成交率"] < .9:
        issues.append("ETF未足额成交，优先减量或换时段")
    if m.get("平均份额使用率",1)<.25:
        issues.append("收盘份额使用不足四分之一，分别检查持仓天数与使用日仓位")
    if m.get("份额使用日占比",m.get("持仓日占比",1)) < .5:
        issues.append("多数交易日空仓，检查机会稀疏程度，勿强行增加交易")
    if m.get("盈利月占比",1) < .5:
        issues.append("盈利月不足一半，检查收益集中及最差月份")
    if (m.get("贴水捕获率") is not None and m["贴水捕获率"]<1):
        issues.append("低于理论贴水，分辨利用率、分红、成本与择时影响")
    if m["回撤"] > cfg["回撤上限"]:
        issues.append("回撤超限，先减仓")
    return list(dict.fromkeys(issues))


def next_control(rows, cfg):
    """Change just one variable of an observed rule, keeping the model budget untouched."""
    seen = [t["规则"] for t in rows if "规则" in t]
    for t in training_rank(rows):
        spec = t["规则"]
        if cfg["方向"] == LONG_ONLY and spec["side"] != 1:
            continue
        observations = diagnose(t, cfg)
        changes = []
        for issue in observations:
            if issue.startswith(("回撤", "ETF未")):
                changes.append(("size",spec["size"]/2,issue,"降低回撤或减少撤余"))
            if issue.startswith("成本") and spec["factor"] not in ("初步信号00","当月持有"):
                changes.extend([("exit",max(0,spec["exit"]-15),issue,"减少过早退出和重复开仓"),
                                ("entry",min(99,spec["entry"]+5),issue,"减少边缘交易")])
        for key, value, why, expected in changes:
            candidate = dict(spec, **{key:value})
            if candidate in seen or not candidate["exit"] < candidate["entry"]:
                continue
            return dict(规则=validate(candidate), 来源="历史对照", 参照编号=t["编号"],
                        依据={"假设":why, "修改原因":f"只改 {key}，从 {spec[key]} 到 {value}",
                              "预期":expected,"下一步":"对照两段净收益、换手和回撤，若恶化则放弃此修改"})


def prompt(state, review=False, count=None, *, compact=False):
    cfg = DEFAULTS | state["配置"]
    rows = [training_view(t,cfg) for t in state["试验"]]
    count = count or cfg["候选数"]
    explore = round(count*cfg["探索%"]/100)
    top = training_rank(rows)
    if not top and not cfg.get("起点"):
        explore = count
    history = state.get("轮报", [])
    recent = rows[-max(10, cfg["候选数"]):]
    if history:
        recent = [t for t in rows if t["轮次"] >= history[-1]["轮次"]][-32:]
    if cfg.get("品种")=="全部" and history:
        last = [t for t in rows if t["轮次"]==history[-1]["轮次"]]
        recent = [t for p in ("IF","IH","IC","IM") for t in [r for r in last if r.get("品种")==p][-6:]]
        recent.extend([t for t in last if not t.get("品种")][-3:])
    feedback = []
    for t in recent:
        item = public_feedback(t)
        item["不足与待检验改动"] = diagnose(t, cfg)
        item["未达标"] = {p: reasons(t[p], cfg) for p in ("训练",) if p in t}
        feedback.append(item)
    passed = [t for t in top if t["状态"] == "候选"]
    shortfalls = {}
    for t in rows:
        for issue in diagnose(t,cfg):
            shortfalls[issue] = shortfalls.get(issue,0)+1
    info = dict(分红已加载=bool(dividends.DISTRIBUTIONS), 普通TWAP免滑点=bool(state.get("撮合",{}).get("twap_at_close")),
                两腿同步=bool(state.get("撮合",{}).get("sync")), 历史问题频次=shortfalls, 领先合格规则=public_feedback(passed[0]) if passed else None, 任务="独立复核并改进" if review else "提出差异化规则", 方向=objective(state),
                总数=count, 探索=explore, 局部优化=count-explore, 最大窗口=int(state["最大窗口"]),
                最少成交日=int(cfg["最少成交日"]), 回撤上限=float(cfg["回撤上限"]),
                起点=validate(cfg["起点"]) if cfg.get("起点") else None,
                历史前三=[public_feedback(t) for t in top[:3]], 最近记录=feedback,
                单参数敏感性=sensitivity(rows, True),
                累计=counts(rows, True), 选项=OPTIONS,
                格式={"候选": [{"规则": dict(DEFAULT, days=min(5,int(state["最大窗口"]))), "假设": "简述", "修改原因": "简述", "预期": "简述", "下一步": "简述"}]})
    if cfg.get("品种")=="全部":
        info["跨标的筛选"]="同一参数在四种标的独立评估。任一标的达标即可保留，按标的分析反馈。"
        if cfg["方向"]!=LONG_ONLY:
            info["方向对照"]="仅提 side=1，每套都会自动测试镜像反向。勿提交仅方向相反的重复策略。"
    if cfg["方向"] == LONG_ONLY:
        info["硬约束"] = "只允许side=1，禁止买ETF卖开期货。"
        info["选项"] = dict(OPTIONS,side=[1])
        info["格式"]["候选"][0]["规则"] = dict(HOLD)
        if not any(t.get("规则") == HOLD for t in rows):
            info["首项要求"] = "第一个候选必须完整照写当月持有参数，其他项可研究单向择时。"
            info["当月持有参数"] = HOLD
    else:
        info["选项"] = dict(OPTIONS, factor=[v for v in OPTIONS["factor"] if v != "当月持有"])
    if cfg.get("品种")=="全部":
        info["选项"] = dict(info["选项"],side=[1])
        info["格式"]["候选"][0]["规则"]["side"]=1
    if int(state["最大窗口"]) >= 30:
        info["初步信号00参数"] = FRONT
    else:
        info["选项"] = dict(info["选项"],factor=[v for v in info["选项"]["factor"] if v != "初步信号00"])
    limit = 9500 if compact else 20000
    def body():
        return json.dumps(info,ensure_ascii=False,allow_nan=False,separators=(",",":"))
    for field,keep in (("最近记录",1),("历史前三",1),("单参数敏感性",0),("最近记录",0),("历史前三",0)):
        while len(body())>limit and len(info[field])>keep:
            info[field].pop(0 if field=="最近记录" else -1)
    if len(body())>limit:
        info["领先合格规则"] = None
    return ("以低频择机和扣费后跨期稳定为目标，结合历史问题频次及单参数对照提出可证伪的修正。"
            "days 为1至最大窗口的整数。年化收益按252交易日复合，收益字段为区间累计值，份额使用按收盘ETF底仓份数计，多空相加可达200%，平均占用率是双腿名义峰值均值除额度。收益和占用等均为小数，费用与滑点除以额度。分组为笔数和已实现扣费损益/额度，"
            "时段按成交分钟，合约按匿名顺序，仅供归因。敏感性依次为字段、原值、新值、训练评分差。"
            +body())


def decode_batch(text, limit, warmup, long_only=False, require_hold=False):
    try:
        if not isinstance(text, str):
            raise ValueError()
        text = text.strip()
        if text.startswith("```"):
            text = text.partition("\n")[2].removesuffix("```").strip()
        if len(text) > 65536:
            raise ValueError()
        body = json.loads(text)
        items = body.get("候选", [body]) if isinstance(body, dict) else body
        if not isinstance(items, list) or not items:
            raise ValueError()
    except (ValueError, RecursionError, AttributeError):
        return [dict(状态="格式无效", 原因="未返回有效候选列表")]
    result = []
    for item in items[:limit]:
        try:
            rule = validate(item.get("规则", item))
            if (long_only and rule["side"] != 1) or (not long_only and rule["factor"] == "当月持有"):
                result.append(dict(状态="格式无效", 原因="违反研究方向"))
                continue
            if require_hold and not result and rule != HOLD:
                result.append(dict(状态="格式无效", 原因="未按要求生成当月持有"))
                continue
            if rule["days"] > warmup:
                result.append(dict(状态="格式无效", 原因="预热不足", 规则=rule))
                continue
            note = {k: " ".join(item[k].split())[:80].translate(str.maketrans("[]<>", "［］＜＞")) for k in ("假设", "修改原因", "预期", "下一步") if isinstance(item.get(k), str)}
            result.append(dict(规则=rule, 依据=note))
        except (ValueError, TypeError, AttributeError, OverflowError):
            result.append(dict(状态="格式无效", 原因="规则字段、选项或范围错误"))
    return result
