from decimal import Decimal
import sqlite3

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox, QDialog, QFileDialog, QHBoxLayout, QVBoxLayout

from .model import now
from .trade_reference import distance
from .widgets import button, label
from .wind_close import TEST_ETF, probe_python, verify_connection
from .wind_environment import discover_python, inherited_python, python_path, wind_config


def connection_message(report, at):
    suffix = ' · ErrorCode ' + str(report['wind_code']) if report.get('wind_code') is not None else ''
    errors = {
        'python_path': 'Python 路径不可用',
        'missing_sdk': '这个 Python 环境缺少 WindPy',
        'sdk_dependency': 'WindPy 的依赖未加载，请检查所选环境',
        'wind_connection': 'Wind 连接失败，请检查终端登录和行情权限',
        'timeout': 'Wind 实时报价测试超时',
        'process': '所选 Python 未能运行台账的 Wind 检测进程',
        'invalid_response': 'Wind 检测进程返回无效结果',
    }
    if report.get('error'):
        return errors.get(report['error'], 'Wind 实时报价请求失败') + suffix

    quote = report.get('quote')
    attempts = report.get('attempts', ())
    sample = next((row for row in reversed(attempts) if row.get('price') is not None and
                   row.get('iopv') is not None and row.get('raw') is not None), None)
    if sample is None:
        sample = max(attempts, key=lambda row: sum(row.get(key) is not None for key in ('price', 'iopv', 'raw')),
                     default=None)
    if not sample or not any(sample.get(key) is not None for key in ('price', 'iopv', 'raw')):
        codes = ' / '.join(f"{row['nav_field']} ErrorCode {row['error_code']}"
                           for row in attempts if row.get('error_code') is not None)
        return f'Wind 已连接，{TEST_ETF} 未取得可用行情' + (f'\n{codes}' if codes else '')
    field = sample['nav_field']
    lines = [
        f"{TEST_ETF} · 行情时间 {sample.get('time') or '缺失'}",
        f"现价 {sample.get('price') or '缺项'}  ·  IOPV {sample.get('iopv') or '缺项'}（{field}）",
        f"rt_discount_ratio 原始值 {sample.get('raw') or '缺项'}",
    ]
    if quote:
        recent = distance(sample.get('time'), at.isoformat()) <= 30
        units = {'percent': '百分数', 'ratio': '小数', 'zero': '零值'}
        signs = {1: '正值为溢价', -1: '正值为折价', 0: '正负号待非零样本确认'}
        unit = '小数（原值按四位核对）' if quote.get('rounded_ratio') else units[quote['unit']]
        lines.insert(0, '实时连接通过' if recent else 'Wind 已连接 · 报价为参考快照')
        lines.append(f"按 IOPV 核对 {Decimal(quote['ratio']) * 100:+.4f}%  ·  {unit}  ·  {signs[quote['sign']]}")
    else:
        lines.insert(0, 'Wind 已连接 · 行情缺项或折溢价口径未通过核对')
    return '\n'.join(lines)


class WindSettingsDialog(QDialog):
    def __init__(self, ledger, paths, task_factory, parent):
        super().__init__(parent)
        self.ledger, self.paths, self.task_factory = ledger, paths, task_factory
        self.task = None
        self.saved_python = ledger.wind_python()
        self.setWindowTitle('WindPy 设置')
        self.resize(640, 290)
        self.setMinimumWidth(480)
        layout = QVBoxLayout(self)
        layout.addWidget(label('WindPy 设置', 'dialogTitle'))

        row = QHBoxLayout()
        row.addWidget(label('Python 路径', 'fieldCaption'))
        self.path = QComboBox()
        self.path.setEditable(True)
        self.path.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.path.lineEdit().setPlaceholderText('选择装有 WindPy 的 Python')
        self.path.currentTextChanged.connect(self.path.setToolTip)
        self.path.setEditText(self.saved_python)
        row.addWidget(self.path, 1)
        self.browse = button('选择…', self.browse_python)
        row.addWidget(self.browse)
        layout.addLayout(row)
        self.info = label('可自动查找已安装的 WindPy 环境，也可选择本机 python.exe。', 'muted')
        self.info.setWordWrap(True)
        self.info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.info)
        layout.addStretch()

        actions = QHBoxLayout()
        self.detect = button('自动查找', self.find_python)
        self.test = button('测试连接', self.test_python)
        self.save = button('保存', self.save_python, True)
        self.cancel = button('关闭', self.reject)
        actions.addWidget(self.detect)
        actions.addWidget(self.test)
        actions.addStretch()
        actions.addWidget(self.cancel)
        actions.addWidget(self.save)
        layout.addLayout(actions)

    def browse_python(self):
        current = python_path(self.path.currentText())
        start = str(current.parent) if current else ''
        path, _ = QFileDialog.getOpenFileName(self, '选择 WindPy 的 Python', start, 'Python (python.exe)')
        if path:
            self.path.setEditText(path)

    def find_python(self):
        selected = self.path.currentText().strip()

        def find():
            config = wind_config(self.paths)
            choices = discover_python(config, selected, probe_python)
            return choices, str(inherited_python(config) or '')

        self.run_task('正在查找可用的 WindPy 环境…', find, self.show_choices)

    def show_choices(self, result):
        choices, inherited = result
        if choices:
            current = self.path.currentText().strip()
            self.path.clear()
            self.path.addItems(choices)
            self.path.setCurrentText(current if current in choices else choices[0])
            self.info.setText(f'找到 {len(choices)} 个可加载 WindPy 的环境。可测试 510500.SH 实时行情。')
        else:
            if inherited and not self.path.currentText().strip():
                self.path.setEditText(inherited)
            self.info.setText('未找到可加载 WindPy 的环境。可手动选择已安装 WindPy 的 python.exe。')

    def test_python(self):
        path = python_path(self.path.currentText().strip())
        if not path:
            self.info.setText('请先选择本机已有的 python.exe。')
            return
        self.run_task(f'正在测试 Wind 实时行情 · {TEST_ETF}…',
                      lambda: verify_connection(path), lambda report: self.info.setText(connection_message(report, now())))

    def save_python(self):
        try:
            self.saved_python = self.ledger.set_wind_python(self.path.currentText().strip())
        except (OSError, ValueError, sqlite3.Error) as exc:
            self.info.setText(str(exc))
            return
        self.accept()

    def run_task(self, message, operation, render):
        if self.task:
            return
        self.info.setText(message)
        controls = (self.path, self.browse, self.detect, self.test, self.save, self.cancel)
        for control in controls:
            control.setEnabled(False)
        task = self.task = self.task_factory(operation, self)

        def finished():
            self.task = None
            task.deleteLater()
            for control in controls:
                control.setEnabled(True)
            if task.error:
                self.info.setText('WindPy 检测未完成，请检查所选环境。')
            else:
                render(task.result)

        task.finished.connect(finished)
        task.start()

    def reject(self):
        if self.task is None:
            super().reject()

    def closeEvent(self, event):
        if self.task:
            event.ignore()
        else:
            super().closeEvent(event)
