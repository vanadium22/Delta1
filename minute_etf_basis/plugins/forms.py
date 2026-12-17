"""Reusable dynamic forms for trusted strategy specs and local JSON presets."""
import json
from tkinter import filedialog, messagebox, ttk
import tkinter as tk

from ..app_settings import local_path
from .runner import metadata, parameters

OPTIONS = {
    "持仓跟随情况": ["有限跟随", "完全跟随", "完全不跟随"],
    "换月": ["同步", "先平后开", "先开后平", "独立"],
    "反向": ["按比例", "先全平", "直接反转"],
    "禁止多空并存": ["否", "是"],
    "多头上限%": "", "空头上限%": "", "最低净收益bp": "",
    "间隔分钟": "0", "每日次数": "0", "日新增上限%": "0"
}


def policy_args(fields):
    v = {k: x.get() for k, x in fields.items()}
    def optional(k, divisor=100):
        return float(v[k])/divisor if v[k].strip() else None
    return dict(follow=v["持仓跟随情况"], roll=v["换月"], reversal=v["反向"],
                forbid_mixed=v["禁止多空并存"] == "是", long_limit=optional("多头上限%"),
                short_limit=optional("空头上限%"), min_net=optional("最低净收益bp", 10000),
                cooldown=int(v["间隔分钟"]), daily_count=int(v["每日次数"]), daily_ratio=float(v["日新增上限%"])/100)


def preset(groups, mode):
    try:
        if mode == "保存":
            path = filedialog.asksaveasfilename(defaultextension=".json", filetypes=[("参数方案", "*.json")])
            if path:
                dest = local_path(path)
                if dest.suffix.lower() != ".json":
                    raise ValueError("请选择 JSON 文件")
                data = {name: {k: v.get() for k, v in fields.items()} for name, fields in groups.items()}
                dest.write_text(json.dumps(dict(version=1, settings=data), ensure_ascii=False, indent=2), encoding="utf8")
            return
        path = filedialog.askopenfilename(filetypes=[("参数方案", "*.json")])
        if not path:
            return
        source = local_path(path)
        data = json.loads(source.read_text(encoding="utf-8-sig"))
        if (data.get("version") != 1 or source.suffix.lower() != ".json" or not data.get("settings")
                or set(data) != {"version", "settings"}):
            raise ValueError("方案版本不兼容")
        updates = []
        for name, values in data["settings"].items():
            if name == "费用" and "twap_at_close" in groups.get(name, {}):
                values.setdefault("twap_at_close", False)
            if name not in groups or values.keys()-groups[name].keys():
                raise ValueError("请先选择对应策略及参数版本")
            if name.startswith("策略/"):
                parameters(metadata(name[3:]), values)
            updates.extend((groups[name][k], v) for k, v in values.items())
        if mode == "删除":
            if messagebox.askyesno("删除方案", f"删除 {source.name}？"):
                source.unlink()
            return
        for field, value in updates:
            field.set(value)
    except Exception as exc:
        messagebox.showerror("方案操作失败", str(exc))


def toolbar(parent, groups):
    for mode in ("加载", "保存", "删除"):
        ttk.Button(parent, text=mode+"方案", command=lambda m=mode: preset(groups(), m)).pack(side="left")


def advanced(parent):
    window = tk.Toplevel(parent)
    window.title("多合约与频率设置")
    for i, (key, choices) in enumerate(OPTIONS.items()):
        ttk.Label(window, text=key).grid(row=i, column=0, padx=10, pady=3, sticky="w")
        var = parent.fields[key]
        w = (ttk.Combobox(window, values=choices, textvariable=var, state="readonly")
             if isinstance(choices, list) else ttk.Entry(window, textvariable=var))
        w.grid(row=i, column=1)
    ttk.Label(window, text="上限留空自动联动，净收益留空仅展示。频率 0 表示不限。").grid(row=11, columnspan=2)
    box = ttk.Frame(window)
    box.grid(row=12, columnspan=2)
    toolbar(box, lambda: {"交易": dict(parent.fields, add=parent.add)})


class PluginForm(ttk.Frame):
    def __init__(self, parent, invalidate):
        super().__init__(parent)
        self.invalidate = invalidate
        self.fields = {}
        self.name = None

    def select(self, name):
        for w in self.winfo_children():
            w.destroy()
        self.fields = {}
        self.name = name
        spec = metadata(name) if name else None
        if not spec:
            return
        ttk.Label(self, text=spec["名称"]+" · "+spec["说明"], wraplength=520).grid(row=0, columnspan=6, sticky="w")
        for i, (key, rule) in enumerate(spec["参数"].items()):
            row, col = divmod(i, 3)
            field = self.fields[key] = tk.StringVar(value=rule["默认"])
            field.trace_add("write", self.invalidate)
            ttk.Label(self, text=key).grid(row=row+1, column=col*2, sticky="w")
            w = (ttk.Combobox(self, textvariable=field, values=rule["选项"], width=11, state="readonly")
                 if "选项" in rule else ttk.Entry(self, textvariable=field, width=14))
            w.grid(row=row+1, column=col*2+1, padx=4, pady=2)
        bar = ttk.Frame(self)
        bar.grid(row=len(self.fields)+1, columnspan=6, sticky="w")
        ttk.Button(bar, text="恢复默认", command=lambda: self.reset(spec)).pack(side="left")
        toolbar(bar, lambda: {"策略/"+name: self.fields})

    def reset(self, spec):
        for k, v in self.fields.items():
            v.set(spec["参数"][k]["默认"])

    def values(self):
        return {k: v.get() for k, v in self.fields.items()}
