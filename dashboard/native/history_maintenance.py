"""Cooperative owner of one bounded history worker. Never terminates a writer."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

from dashboard.marketdata.history_publication import maintenance_root


def read(path):
    try:return json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except (OSError,ValueError):return {}


class HistoryMaintenance:
    def __init__(self,model):
        self.model=model;self.process=None;self.root=None;self.stop_file=None
        self.error=None;self.closing=False;self.authorized=False;self.started=0;self.started_at=0
        self.source_check=False

    def running(self):
        return self.process is not None and self.process.poll() is None

    def state(self):
        path=self.root/'status.json' if self.root else None
        if path and self.running() and not self.source_check:
            try:current=path.stat().st_mtime>=self.started_at
            except OSError:current=False
            if not current:
                return dict(state='starting',message='正在启动历史核验')
        value=read(path) if path else {}
        return {**value,**({} if self.source_check else self.error or {})}

    def source_state(self):
        from dashboard.marketdata.ddb_source_check import SOURCE_CHECK_FILE
        path=self.model.local_root/SOURCE_CHECK_FILE
        if not self.source_check:return read(path)
        if self.running():return dict(state='checking',target=self.source_target)
        if self.error:return self.error
        value=read(path)
        if value.get('run_id')==self.source_run_id:return value
        return dict(state='failed',target=self.source_target,stage='worker_output')

    def start(self,*,deep=False,force=False,target=None,source_check=False):
        if self.process is not None or not self.authorized or self.closing:return False
        self.source_check=source_check
        self.source_target=target
        roots=self.model.config.get('history_roots') or []
        if not roots and not source_check:
            self.error=dict(state='waiting_configuration',message='请在数据设置中指定已有历史目录');return False
        from dashboard.marketdata.overview_daily import directory
        self.root=directory(self.model.config,self.model.local_root)/'maintenance'
        worker_root=self.model.local_root if source_check else self.root
        worker_root.mkdir(parents=True,exist_ok=True)
        self.stop_file=worker_root/('app-stop-'+uuid.uuid4().hex)
        from dashboard.app_config import history_python
        interpreter=history_python(self.model.config)
        # A saved explicit interpreter is authoritative. Do not silently upgrade it.
        if str(interpreter).lower().endswith('pythonw.exe'):interpreter=str(Path(interpreter).with_name('python.exe'))
        prefix=[str(interpreter),'-B','-s','-X','utf8']
        if source_check:
            from dashboard.marketdata.ddb_source_check import SOURCE_CHECK_FILE,START_CHECK
            prefix+=['-c',START_CHECK]
        else:prefix+=['-m','dashboard.marketdata.history_maintenance']
        cmd=[*prefix,'--local-root',str(self.model.local_root),'--stop-file',str(self.stop_file)]
        if os.name=='nt':cmd+=['--owner-pid',str(os.getpid())]
        if source_check:
            self.source_run_id=uuid.uuid4().hex
            cmd+=['--output',str(self.model.local_root/SOURCE_CHECK_FILE),'--run-id',self.source_run_id]
            if target:cmd+=['--date',target]
            if self.model.config.get('reference_file'):cmd+=['--reference-file',str(self.model.config['reference_file'])]
        else:
            from dashboard.marketdata.bars import _atomic_bytes,_json_bytes
            _atomic_bytes(self.model.local_root/'history_control.json',_json_bytes(dict(paused=False)))
            cmd+=['--once','--vpn-mode',self.model.config.get('history_vpn_mode','auto')]
            if force:cmd+=['--force']
            if self.model.config.get('reference_file'):cmd+=['--reference-file',self.model.config['reference_file']]
            if not deep:cmd+=['--incremental']
            cmd+=['--include-completed-today','--overview-daily','--overview-only']
            if target:cmd+=['--overview-target',target]
            request=getattr(self.model,'indicator_analysis_request',None) or getattr(self.model,'indicator_history_request',None)
            if request:
                from dashboard.marketdata.indicator_analysis import aggregate_selection
                request=aggregate_selection(request)
                cmd+=['--indicator-root',request['root'],'--indicator-slot',str(request['slot']),
                      '--indicator-window',str(request['window']),'--indicator-stats',str(request['stats'])]
        flags=getattr(subprocess,'CREATE_NO_WINDOW',0)|getattr(subprocess,'BELOW_NORMAL_PRIORITY_CLASS',0)
        try:
            from dashboard.python_environment import child_environment
            self.started_at=time.time()
            self.process=subprocess.Popen(cmd,env=child_environment(interpreter),cwd=Path(__file__).resolve().parents[2],stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=flags)
            self.started=time.monotonic();self.error=None;return True
        except OSError as exc:
            self.error=dict(state='waiting_sdk',message='历史解释器无法启动；请核对内联设置',error_type=type(exc).__name__)
            return False

    def tick(self):
        if self.process is None:return None
        if self.process.poll() is None:return None
        code=self.process.returncode;self.process=None
        if self.stop_file:self.stop_file.unlink(missing_ok=True)
        if code not in (0,2):
            self.error=dict(state='busy' if code==3 else 'failed',
                message='共享网络/历史任务正在使用或本地权限受限' if code==3 else '历史任务未完成；核对解释器、SDK及已有配置',exit_code=code)
        return code

    def pause(self):
        self.authorized=False
        if self.stop_file:self.stop_file.touch(exist_ok=True)

    def retry(self):
        return self.start()

    def stop(self):
        self.closing=True;self.pause()


# Kept as a non-modal view for existing development integrations.
from PySide6.QtWidgets import QWidget,QVBoxLayout,QLabel
class MaintenancePage(QWidget):
    def __init__(self,controller):
        super().__init__();self.controller=controller;layout=QVBoxLayout(self)
        self.head=QLabel();self.head.setWordWrap(True);layout.addWidget(self.head)
    def refresh(self):
        from dashboard.history_status import progress_text
        state=self.controller.state();self.head.setText(state.get('message','')+'\n'+progress_text(state))
