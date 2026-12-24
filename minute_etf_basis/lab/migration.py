"""Version-pinned portfolio recipes. Read the old declarations without running old code."""
import json
from . import pairs, manual, studio as api


def recipes():
    path = api.local_path(api.SOURCES/"portfolios"/"migrated.json")
    return json.loads(path.read_text(encoding="utf8"))


def files(name):
    recipe = recipes()[name]
    return {role:api.local_path(api.SOURCES/role/"migrated"/(recipe[role]+".py"))
            for role in pairs.ROLES}


def convert(name):
    recipe = recipes()[name]
    old = manual.inspect(manual.source_file(api.SOURCES/name))
    if recipe["sha"]!=old.sha:
        raise ValueError("原策略文件已改变，无法确认迁移版本，请用自由组合")
    texts = [manual.source_file(p) for p in files(name).values()]
    return manual.inspect(pairs.compose(*texts,original=old))


TABLES = "策略判断 初步信号 决策 机会窗口 指令 订单 成交 持仓 组合 分红 周期 每日 绩效".split()


def compare(root,name,product,mode,*,params=None,first="",last=""):
    """Manual parity check on one shared sample. No optimization or library publication."""
    import pandas as pd
    if mode not in manual.MODES:
        raise ValueError("请选择理想或窗口日内")
    root = api.output_directory(root)
    new = convert(name)
    old = manual.inspect(manual.source_file(api.SOURCES/name))
    if old.sha!=new.meta["original"]:
        raise ValueError("检查期间原版本有变化")
    values = old.values(params or {})
    supplied = {key:values[key.split("_",1)[1]] for key in new.params}
    env = api.carry3.environment(mode)
    data = api.sample(root,product,env[0],old.meta["warmup"],False,first,last)
    try:
        before = api.execute(root,old,values,data,env)
        after = api.execute(root,new,supplied,data,env)
        for table in TABLES:
            pd.testing.assert_frame_equal(before[table],after[table],check_exact=True,obj=table)
        return dict(原策略=name,品种=product,环境=mode,起始日=before["每日"].日期.iloc[0],
                    结束日=before["每日"].日期.iloc[-1],一致表数=len(TABLES),
                    行数={k:len(before[k]) for k in TABLES})
    finally:
        data.market.lines.cache_clear()
