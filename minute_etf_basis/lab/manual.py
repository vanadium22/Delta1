"""Manual research using the same Spec, execution and archive as Studio."""
import ast
from dataclasses import replace
from datetime import date
import re

from . import studio as api
from .evaluation import MODES

SCOPES = ("开发段","全部历史","自选日期")
FACTORS = {"年化贴水":"annual","绝对贴水":"points","相对贴水":"ratio"}
CONTRACTS = ("当月","次月","近季","远季")


def source_file(path):
    path = api.local_path(path)
    if path.suffix.lower() != ".py" or path.stat().st_nlink != 1:
        raise ValueError("请选择本地普通 Python 源文件")
    return path.read_text(encoding="utf-8-sig")


def inspect(text):
    # Never import user code to list parameters or show validation results.
    try:
        spec = api.Spec(text)
        tree = ast.parse(text)
        cls = next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=="Strategy")
        if not cls.bases:
            raise ValueError("Strategy 需要继承 BaseStrategy")
        hooks = {n.name:n for n in cls.body if isinstance(n,ast.FunctionDef)}
        if "on_bar" not in hooks and any(isinstance(b,ast.Name) and b.id=="BaseStrategy" for b in cls.bases):
            raise ValueError("Strategy 缺少 on_bar(self, ctx)")
        for key,count in (("on_bar",2),("prepare",2),("on_fill",3)):
            if key in hooks:
                a = hooks[key].args
                n = len(a.args)+len(a.posonlyargs)
                if n-len(a.defaults)>count or (n<count and not a.vararg) or None in a.kw_defaults:
                    raise ValueError(f"第 {hooks[key].lineno} 行 · {key} 接口参数与模板不匹配")
        compile(tree,"manual_strategy.py","exec")
        if spec.output!="target":
            raise ValueError("方向事件没有仓位。请使用目标仓位模板，或在策略库生成方向信号。")
        return spec
    except SyntaxError as exc:
        raise ValueError(f"第 {exc.lineno} 行，第 {exc.offset} 列 · {exc.msg}") from exc
    except (KeyError,StopIteration,TypeError) as exc:
        raise ValueError(f"检查 META、PARAMS 和 Strategy 声明 · {exc}") from exc


def save_version(text):
    spec = inspect(text)
    name = spec.meta["id"]
    # Immutable, including for imported files and copies of built-in templates.
    path = api.local_path(api.SOURCES/f"{name}_{spec.sha[:12]}.py")
    try:
        with path.open("x",encoding="utf8",newline="\n") as f:
            f.write(text)
    except FileExistsError:
        if source_file(path)!=text:
            raise ValueError("此版本文件已修改，请另存新版本")
    return path


def parameters(spec,raw):
    values = {}
    for k,f in spec.params.items():
        value = raw[k]
        try:
            if f["type"]=="bool":
                values[k] = {"True":True,"False":False}[value]
            else:
                values[k] = api.TYPES[f["type"]](value)
        except (ValueError,KeyError) as exc:
            raise ValueError(f"{f['name']} 格式错误，示例 {f['default']}") from exc
    return spec.values(values)


def make_rule(factor,contract,extra):
    field = FACTORS[factor]
    slot = CONTRACTS.index(contract)
    both = ' and ctx.points[j] <= ctx.quantile("points",p.days,p.low)[j]' if extra and field!="points" else ""
    meta = dict(id=f"manual_{field}_{slot}_{int(bool(both))}",name=contract+factor+("双确认" if both else "分位"),
                version="1.0",author="人工",products=list(api.UNIVERSE),warmup=90,
                description="贴水处于历史低分位时开仓，回到高分位或贴水消失时平仓。")
    template = inspect(source_file(api.SOURCES/"template.py"))
    return "META = "+repr(meta)+"\nPARAMS = {\n"+"".join(
        f"    {k!r}: {v!r},\n" for k,v in template.params.items())+'''}


class Strategy(BaseStrategy):
    def prepare(self, history):
        if self.p.low >= self.p.high:
            raise ValueError("开仓分位应低于平仓分位")

    def on_bar(self, ctx):
        p = self.p
        code = next(iter(ctx.lots), ctx.codes['''+str(slot)+'''])
        j = ctx.codes.index(code)
        if not ctx.valid[j]:
            return Hold("缺少有效基差")
        value = ctx.'''+field+'''[j]
        if ctx.lots:
            if ctx.points[j] >= 0 or value >= ctx.quantile("'''+field+'''", p.days, p.high)[j]:
                return Target(code, 0, "贴水消失或达到平仓分位")
            return Target(code, p.size, "维持目标仓位")
        if not ctx.allowed[j]:
            return Hold("临期或日历不足")
        if ctx.points[j] < 0 and value <= ctx.quantile("'''+field+'''", p.days, p.low)[j]'''+both+''':
            return Target(code, p.size, "达到开仓条件")
        return Hold("等待更深贴水")
'''


def check_range(scope,first,last):
    if scope not in SCOPES:
        raise ValueError("请选择区间")
    if scope=="自选日期":
        for d in (first,last):
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}",d) or date.fromisoformat(d).isoformat()!=d:
                raise ValueError("请按 YYYY-MM-DD 填写起止日")
        if first>last:
            raise ValueError("开始日不能晚于结束日")
        return first,last
    return "",""


def run(root,spec,params,product,mode,scope,first,last,progress,*,environment=None):
    if environment is not None:
        if mode!="自定义日内" or not environment[2]:
            raise ValueError("请使用自定义日内环境")
    elif mode not in MODES:
        raise ValueError("请选择窗口或理想环境")
    if product not in spec.meta["products"] or spec.output!="target":
        raise ValueError("检查策略支持的指数、成交方式和输出")
    params = spec.values(params)
    first,last = check_range(scope,first,last)
    env = environment or api.carry3.environment(mode)
    progress("读取行情及预热数据")
    data = api.sample(root,product,env[0],spec.meta["warmup"],scope=="开发段",first,last)
    if scope=="开发段":
        if data.scope!="训练前段" or data.prepared[1][-1][0]>api.wb.SPANS["训练"][1]:
            raise ValueError("开发数据范围错误")
        data = replace(data,scope="人工开发")
    try:
        out = api.execute(root,spec,params,data,env,progress=lambda d:progress("策略判断 → 生成指令 → 模拟成交   "+d))
        progress("保存源码、参数和成交图")
        path = api.save(root,spec,data,env,mode,params,out,[])
        return path,(out,api.restore_review(path))
    finally:
        data.market.lines.cache_clear()


def comparable(current,previous):
    if not previous:
        return False
    _,r,d = current
    _,s,e = previous
    return (all(r[k]==s[k] for k in ("product","mode","scope","data","engine","dividends"))
            and d.日期.equals(e.日期)
            and api.load(current[0]/"execution.json")==api.load(previous[0]/"execution.json"))


def comparison(current,previous):
    if not previous:
        return "修改参数后再运行一次，即可在这里比较两次回测。"
    p,r,d = current
    q,s,e = previous
    if not comparable(current,previous):
        return "两次数据、日期、指数、环境或引擎不同，请统一条件后再比较。"
    lines = [f"上次 {q.name}   →   本次 {p.name}",f"源码 {s['sha'][:10]} → {r['sha'][:10]}"]
    before,after = [api.load(x/"parameters.json") for x in (q,p)]
    lines += [f"{k}    {before.get(k)} → {after.get(k)}" for k in sorted(before.keys()|after.keys()) if before.get(k)!=after.get(k)]
    for k in ("年化","回撤","占用日","手续费"):
        a,b = s["metrics"][k],r["metrics"][k]
        lines.append(f"{k}   {a:.2%} → {b:.2%}" if k in ("年化","回撤") else f"{k}   {a:,.2f} → {b:,.2f}")
    delta = d.净损益.to_numpy()-e.净损益.to_numpy()
    lines.append(f"累计净损益变化   {delta.sum():+,.2f} 元\n\n净损益变化最大的交易日")
    for i in abs(delta).argsort()[::-1][:10]:
        if abs(delta[i])>.005:
            lines.append(f"{d.日期.iloc[i]}    {delta[i]:+,.2f} 元")
    return "\n".join(lines)


def backtest_file(file, *, product="IF", mode="窗口日内", params=None, scope="开发段",
                  first="", last="", root=None, progress=lambda _:None):
    """Run a trusted local strategy and return (snapshot directory, result tables)."""
    spec = inspect(source_file(file))
    return _backtest(spec,product,mode,params,scope,first,last,root,progress)


def backtest_pair(signal,trading, *, product="IF",mode="窗口日内",params=None,scope="开发段",
                  first="",last="",root=None,progress=lambda _:None):
    from .pairs import compose
    spec = inspect(compose(source_file(signal),source_file(trading)))
    return _backtest(spec,product,mode,params,scope,first,last,root,progress)


def _backtest(spec,product,mode,params,scope,first,last,root,progress):
    from ..app_settings import Settings,DEFAULT_OUTPUT,output_directory
    root = output_directory(root or Settings().data.get("output_directory") or str(DEFAULT_OUTPUT))
    with api.wb._writer_lock(api.local_path(api.carry3.lab.folder(root)/"workbuddy")):
        path,(out,_) = run(root,spec,params or {},product,mode,scope,first,last,progress)
    return path,out
