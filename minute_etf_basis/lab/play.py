"""Named pair entry point for Python, desktop selectors and WorkBuddy."""
import argparse
import json
from typing import NamedTuple
from pathlib import Path
from . import manual, pairs, studio as api

STRATEGIES = {"dual_basis":"dual", "convergence":"convergence", "curve":"curve",
              "ladder":"ladder", "core":"core", "regime":"regime", "confirmation":"confirmation",
              "carry":"carry", "dual_template":"dual_template"}
TRADING = ("fixed", "batch", "tiers", "core", "dynamic")
EXAMPLES = ("dual_rank", "signal_template", "curve_select")


def source(name, role):
    folder = api.SOURCES / role
    if role == "signal" and name in STRATEGIES:
        return folder / "migrated" / (STRATEGIES[name] + ".py")
    if not name or Path(name).name != name or ":" in name or "/" in name or "\\" in name:
        raise ValueError("请提供策略名或该目录内的 Python 文件名")
    return folder / (name if name.endswith(".py") else name + ".py")


def spec_for(strategy, trading="fixed"):
    texts = [manual.source_file(source(n, r)) for n, r in zip((strategy, trading), pairs.ROLES)]
    return manual.inspect(pairs.compose(*texts))


class Result(NamedTuple):
    path: Path
    tables: dict


def backtest(strategy, trading="fixed", *, product="IF", mode="窗口日内",
             strategy_params=None, trading_params=None, scope="开发段", first="", last="",
             root=None, progress=lambda _:None):
    spec = spec_for(strategy, trading)
    params = {role+"_"+k:v for role,values in zip(pairs.ROLES,(strategy_params,trading_params))
              for k,v in (values or {}).items()}
    return Result(*manual._backtest(spec,product,mode,params,scope,first,last,root,progress))


def main(argv=None, *, root=None):
    parser = argparse.ArgumentParser(description="策略 × 交易策略 · 仅开发段单次测试")
    parser.add_argument("strategy")
    parser.add_argument("product",choices=api.UNIVERSE)
    parser.add_argument("mode",choices=manual.MODES)
    parser.add_argument("--trading",default="fixed")
    parser.add_argument("--strategy-params",type=json.loads,default={})
    parser.add_argument("--trading-params",type=json.loads,default={})
    parser.add_argument("--check",action="store_true")
    args = parser.parse_args(argv)
    spec = spec_for(args.strategy,args.trading)
    if args.product not in spec.meta["products"] or spec.meta["warmup"]>90:
        parser.error("检查品种和预热天数（最多 90 日）")
    for name,role,params in zip((args.strategy,args.trading),pairs.ROLES,
                                (args.strategy_params,args.trading_params)):
        pairs.component(manual.source_file(source(name,role)),role).values(params)
    if args.check:
        print(spec.meta["name"],spec.sha)
        return
    result = backtest(args.strategy,args.trading,product=args.product,mode=args.mode,
                      strategy_params=args.strategy_params,trading_params=args.trading_params,root=root)
    out = result.tables
    print("开发段",out["每日"].日期.iloc[0],out["每日"].日期.iloc[-1],"成交笔数",len(out["成交"]))
    print(out["绩效"].to_string(index=False))
    print(result.path)


if __name__=="__main__":
    main()
