"""The quick page only selects files. Draft editing and publication stay in research."""
from pathlib import Path
import os
import subprocess
import tkinter as tk
from tkinter import ttk,filedialog
from tkinter.scrolledtext import ScrolledText

from ..strategy_ui import Panel
from . import manual, pairs, play, migration, studio as api
from .workbench import Workbench
from .studio_ui import put

LABELS = {"signal":"策略","trading":"交易策略","complete":"完整策略","portfolio":"原版本"}


def catalog(role):
    if role=="portfolio":
        files = migration.recipes()
        return {n[:-3]:api.SOURCES/n for n in files}
    directory = api.SOURCES if role=="complete" else api.SOURCES/role
    result = {}
    paths = sorted(api.local_path(directory).glob("*.py"))
    if role!="complete":
        paths.extend(sorted(api.local_path(directory/"migrated").glob("*.py")))
    for path in paths:
        if path.name.startswith("_"):
            continue
        try:
            text = manual.source_file(path)
            if role=="complete" and api.Spec(text).output!="target":
                continue
            spec = manual.inspect(text) if role=="complete" else pairs.component(text,role)
            name = spec.meta["name"]
        except Exception:
            name = "待检查"
        result[name+"  ·  "+path.relative_to(directory).with_suffix("").as_posix()] = path
    return result


def quick_catalog(role):
    names = play.STRATEGIES if role=="signal" else play.TRADING
    paths = [play.source(n,role) for n in names]
    if role=="signal":
        paths.extend(p for p in sorted(api.local_path(api.SOURCES/role).glob("*.py"))
                     if not p.name.startswith("_") and p.stem not in play.EXAMPLES)
    result = {}
    for path in paths:
        try:
            label = pairs.component(manual.source_file(path),role).meta["name"].replace("·四指数","")
        except Exception:
            label = "待检查"
        if label in result or label=="待检查":
            label += " · "+path.stem
        result[label] = path
    return result


def open_code(path):
    path = api.local_path(path)
    candidates = [Path(os.environ.get(k,""))/folder/"Microsoft VS Code"/"Code.exe"
                  for k,folder in (("LOCALAPPDATA","Programs"),("ProgramFiles",""))]
    for exe in candidates:
        if exe.is_absolute() and api.local_path(exe).is_file():
            subprocess.Popen([str(exe),"--reuse-window",str(path)])
            return
    raise ValueError("未找到 VS Code，请手动打开 "+str(path))


class Quick(Workbench):
    def __init__(self,parent,directory):
        super().__init__(parent,directory)
        self.bar.pack_forget()
        for tab in (self.code,self.rule,self.previous):
            self.tabs.hide(tab)

        self.tabs.tab(self.config,text="参数")
        self.tabs.tab(self.equity,text="收益与回撤")
        self.tabs.select(self.config)
        self.header = row = ttk.Frame(self)
        row.pack(before=self.tabs,fill="x",pady=3)
        self.type_box = self.combo(row,"方式",["常用组合","完整策略","迁移组合","自定义组合"],10)
        self.type_box.bind("<<ComboboxSelected>>",lambda _:self.refresh())
        self.picks = {}
        for role,label in LABELS.items():
            box = self.combo(row,label,["选择…"],19)
            self.picks[role] = (row.winfo_children()[-2],box)
            box.bind("<<ComboboxSelected>>",lambda _:self.shortcut(self.apply_files))
        actions = ttk.Frame(self)
        actions.pack(before=self.tabs,fill="x",pady=3)
        self.button("开始回测",self.run,"Primary.TButton",bar=actions)
        self.button("刷新",self.refresh,bar=actions)
        self.button("历史",self.history,bar=actions)
        self.sources = {}
        self.shortcuts = ttk.Frame(actions)
        self.shortcuts.pack(side="right")
        self.refresh()

    def history(self):
        self.master.select(self.research)
        self.research.history()

    def roles(self):
        return (pairs.ROLES,("complete",),("portfolio",),pairs.ROLES)[self.type_box.current()]

    def refresh(self,paths=None):
        if self.busy:
            return
        if paths and self.type_box.current() in (0,3):
            paths = {r:p for r,p in ((r,self.sources.get(r,{}).get(self.picks[r][1].get()))
                                     for r in pairs.ROLES) if p} | paths
        self.sources.clear()
        for role,(label,box) in self.picks.items():
            label.pack_forget()
            box.pack_forget()
            if role not in self.roles():
                continue
            label.pack(side="left",padx=3)
            box.pack(side="left",padx=2)
            files = self.sources[role] = quick_catalog(role) if self.type_box.current()==0 else catalog(role)
            target = (paths or {}).get(role)
            previous = box.get()
            box.configure(values=list(files),width=20 if role in pairs.ROLES else 39)
            default = {"signal":"dual","trading":"fixed","complete":"template","portfolio":"template"}[role]
            name = next((k for k,p in files.items() if p==target),None)
            box.set(name or (previous if previous in files else next((k for k,p in files.items() if p.stem==default),next(iter(files),""))))
        self.shortcut(self.apply_files)

    def selected(self):
        return {role:self.sources[role][self.picks[role][1].get()] for role in self.roles()}

    def resolve_selection(self):
        files = self.selected()
        if "portfolio" in files:
            name = files["portfolio"].name
            source = migration.convert(name).source
            files = migration.files(name)
        else:
            texts = [manual.source_file(path) for path in files.values()]
            source = pairs.compose(*texts) if len(texts)==2 else texts[0]
        return files,source

    def apply_files(self):
        self.bound = None
        files,source = self.resolve_selection()
        manual.inspect(source)
        try:
            if not self.replace_text(source):
                return
        finally:
            self.tabs.hide(self.code)
            self.tabs.select(self.config)
        self.bound = (self.selected(),source)
        for widget in self.shortcuts.winfo_children():
            widget.destroy()
        for role,path in files.items():
            ttk.Button(self.shortcuts,text="VS Code · "+LABELS[role],command=lambda p=path:self.shortcut(lambda:open_code(p))).pack(side="left",padx=4)
        if len(files)==2:
            ttk.Button(self.shortcuts,text="组合入库",command=lambda:self.shortcut(self.save_pair)).pack(side="left")
        self.notice.set(("原版参数 · "+files["signal"].stem+" × "+files["trading"].stem+
                         " · 逐分钟重新确认，条件消失撤余。仅运行已审阅的源码。")
                        if "portfolio" in self.selected() else (pairs.component(manual.source_file(files["trading"]),"trading").meta["description"]+"  ·  比例 0.2 表示 20%，仅运行可信代码。" if self.type_box.current()==0 else self.spec.meta["description"]))

    def save_pair(self):
        self.ensure_current()
        path = manual.save_version(self.text())
        self.notice.set("已保存组合及两份源码 · "+path.name+"，运行参数随回测记录保存")

    def ensure_current(self):
        _,source = self.resolve_selection()
        if self.bound!=(self.selected(),source):
            raise ValueError("源码已变化，请刷新并核对参数")

    def run(self):
        self.ensure_current()
        super().run()
        self.freeze(self.header,True)

    def enable(self):
        super().enable()
        self.freeze(self.header,False)


class Components(Panel):
    def __init__(self,parent,directory,role,quick):
        super().__init__(parent,directory)
        self.role,self.quick = role,quick
        self.box = ttk.Combobox(self.bar,width=32,state="readonly")
        self.box.pack(side="left",padx=4)
        self.box.bind("<<ComboboxSelected>>",lambda _:self.load())
        self.button("刷新",self.refresh)
        self.button("VS Code 打开",lambda:open_code(self.files[self.box.get()]))
        self.button("导入新版本",self.add)
        self.button("用于回测",self.use,"Primary.TButton")
        self.viewer = ScrolledText(self,width=1,height=2,font=("Consolas",11),bg="#10263d",fg="#e8f1fa",
                                   padx=14,pady=12)
        self.viewer.pack(fill="both",expand=True)
        self.refresh()
        self.bind("<Map>",lambda _:self.refresh(self.files.get(self.box.get())))

    def refresh(self,focus=None):
        self.files = catalog(self.role)
        self.box.configure(values=list(self.files))
        default = {"signal":"starter","trading":"fixed"}[self.role]
        self.box.set(next((k for k,p in self.files.items() if (p==focus if focus else p.stem==default)),next(iter(self.files),"")))
        self.load()

    def load(self):
        try:
            src = manual.source_file(self.files[self.box.get()])
            put(self.viewer,src)
            spec = pairs.component(src,self.role)
            self.notice.set(spec.meta["description"]+"  ·  复制模板到 VS Code 修改，导入新版本后可组合回测。")
        except Exception as exc:
            self.notice.set("文件检查失败 · "+str(exc))

    def add(self):
        name = filedialog.askopenfilename(parent=self,filetypes=[("Python","*.py")])
        if not name:
            return
        text = manual.source_file(name)
        spec = pairs.component(text,self.role)
        path = api.local_path(api.SOURCES/self.role/(spec.meta["id"]+"_"+spec.sha[:12]+".py"))
        with path.open("x",encoding="utf8",newline="\n") as f:
            f.write(text)
        self.refresh(path)

    def use(self):
        if self.quick.busy:
            raise ValueError("正在回测")
        common = self.files[self.box.get()] in quick_catalog(self.role).values()
        if not common:
            self.quick.type_box.current(3)
        elif self.quick.type_box.current()!=3:
            self.quick.type_box.current(0)
        self.quick.refresh({self.role:self.files[self.box.get()]})
        self.master.select(self.quick)
