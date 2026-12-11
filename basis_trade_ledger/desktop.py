from collections import deque
from decimal import Decimal
from pathlib import Path
import sqlite3
from time import monotonic

from PySide6.QtCore import QThread, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QFont, QIcon
from PySide6.QtWidgets import (QApplication, QDialog, QFileDialog, QFrame, QGridLayout, QHBoxLayout,
    QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox, QScrollArea, QSizePolicy, QStackedWidget, QTabWidget,
    QVBoxLayout, QWidget)

from dashboard.marketdata.overview_sessions import latest_completed_session
from dashboard.session_clock import market_phase
from script_making.desktop_theme import STYLE

from .hedge_widget import HedgePage
from .model import LEGS, borrow_etf_code, calculate, date_time, group_is_active, now, number, revalue
from .portfolio import ALL_GROUPS, borrow_capacity, daily_trades, filtered, index_section, portfolio_values, section_title
from .portfolio_widget import DailyTradesPage, PortfolioFilters, PortfolioPage
from .quotes import POLL_MS, MarketQuotes, compatible_marks, effective_marks, newer_closes
from .store import GROUP_EDIT_FIELDS, TRADED_FIELDS
from .trade_reference import (CLOSE_START, PAIR_SECONDS, basis_priority, basis_symbols, capture_snapshot,
                              closing_strategy_basis, closing_tick, distance, quote_time, strategy_basis_snapshot)
from .widgets import (GROUP_FIELDS, PLAN_FIELDS, TRADE_BASIS_COLUMN, BasisDialog, FormDialog, ImportDialog, MetricCard,
                      Table, TradeEditor, audit_display, button, card, fmt, label, trade_display, trade_journal_display,
                      trade_table)
from .wind_close import WIND_CLOSE, WIND_LOCAL_CLOSE, WIND_SNAPSHOT, download_basis_quotes
from .wind_environment import wind_config
from .wind_settings import WindSettingsDialog


LEDGER_STYLE = """
QMainWindow { background: #eef3f9; }
QWidget { font-size: 16px; }
QLabel#title { font-size: 34px; font-weight: 800; }
QLabel#dialogTitle { font-size: 25px; }
QFrame#pnlCard, QFrame#hedgeLeg { background: #ffffff; border: 1px solid #d9e4ef; border-radius: 12px; }
QFrame#positionCard { background: #f0f7ff; border: 1px solid #d4e4f7; border-radius: 12px; }
QFrame#indexBasisCard { background: #e0edff; border: 1px solid #adc9f6; border-left: 4px solid #4274be; border-radius: 12px; }
QFrame#etfBasisCard { background: #def2ed; border: 1px solid #a6d6ca; border-left: 4px solid #248575; border-radius: 12px; }
QFrame#indexBasisCard QLabel#pnlCaption, QFrame#indexBasisCard QLabel#metricValue { color: #163c72; }
QFrame#etfBasisCard QLabel#pnlCaption, QFrame#etfBasisCard QLabel#metricValue { color: #14574f; }
QFrame#indexBasisCard QLabel#metricValue, QFrame#etfBasisCard QLabel#metricValue { font-size: 39px; }
QFrame#pnlHero { background: qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #14335a, stop:1 #215873);
                 border: 1px solid #244d71; border-radius: 12px; }
QFrame#pnlHero QLabel#pnlCaption, QFrame#pnlHero QLabel#pnlContext { color: #e0edf8; }
QFrame#pnlHero QLabel#metricValue { color: #f3f9fb; }
QFrame#pnlHero QLabel#gain { color: #ffb0a6; }
QFrame#pnlHero QLabel#loss { color: #92e1c5; }
QFrame#pnlHero QLabel#metricValue, QFrame#pnlHero QLabel#gain, QFrame#pnlHero QLabel#loss { font-size: 39px; }
QLabel#pnlCaption { color: #345672; font-size: 16px; font-weight: 700; }
QFrame#hedgeLeg QLabel#pnlCaption { font-size: 18px; }
QLabel#pnlContext { color: #4d6881; font-size: 14px; }
QLabel#metricValue { font-size: 34px; font-weight: 800; color: #193954; }
QLabel#gain { font-size: 34px; font-weight: 800; color: #a73440; }
QLabel#loss { font-size: 34px; font-weight: 800; color: #13735d; }
QLabel#metricWarning { font-size: 34px; font-weight: 800; color: #aa2633; }
QLabel#hedgeTitle { font-size: 24px; font-weight: 750; color: #193954; }
QLabel#fieldCaption { color: #35566f; font-weight: 700; }
QLabel#hedgeQuote { font-size: 14px; color: #536f89; }
QLabel#equivalentEquation { background: #eef6f7; color: #173c4d; padding: 9px; border-radius: 5px; }
QLabel#quoteStatus { color: #355c70; padding: 4px 8px; border: 1px solid #dce9ed; border-radius: 4px; background: #eaf4f5; }
QLabel#borrowWarning { color: #a02732; padding: 7px 10px; border: 1px solid #eab2b8; border-radius: 5px;
  background: #fff3f3; font-weight: 700; }
QPushButton#autoQuotes:checked { background: #def2ed; color: #126b60; border-color: #85bdb1; }
QPushButton#basisLink { background: #e7f3f1; border: 1px solid #c7e3de; color: #126b60; font-weight: 600; }
QLabel#groupTitle { font-size: 29px; font-weight: 750; }
QLabel#basisSummary { font-size: 17px; font-weight: 700; color: #234563; }
QLabel#sectionTitle { color: #223d56; font-size: 17px; }
QFrame#card QLabel { border: none; background: transparent; }
QTabWidget::pane { border: 1px solid #dfe6ef; background: #fbfcfe; border-radius: 5px; }
QTabBar::tab { color: #53738b; padding: 8px 14px; margin-right: 2px; background: #eaf0f6; }
QTabBar::tab:selected { color: #146a64; background: white; font-weight: 700; }
QListWidget::item:selected { background: #daeee9; color: #14514e; border-radius: 5px; }
QLineEdit { padding: 4px 6px; }
QLineEdit[readOnly="true"] { background: #f2f6f9; color: #435a70; }
QTableView::item { padding: 5px 7px; }
QHeaderView::section { padding: 9px 7px; }
QTableWidget#positions::item { padding: 3px 6px; }
QTableWidget#positions QHeaderView::section { padding: 8px 5px; }
"""
LEG_NAMES = dict(zip(LEGS, ('ETF', '股指期货', '跟踪指数')))
SECTION_ROLE = Qt.ItemDataRole.UserRole + 1
TODAY_TRADES = 'today-trades'


class Task(QThread):
    partial = Signal(object)

    def __init__(self, operation, parent):
        super().__init__(parent)
        self.operation = operation
        self.result = None
        self.error = None

    def run(self):
        try:
            self.result = self.operation()
        except Exception as exc:
            self.error = str(exc)


class LedgerWindow(QMainWindow):
    first_paint = Signal()
    input_ready = Signal()

    def __init__(self, ledger, paths, *, auto_quotes=True):
        super().__init__()
        self.ledger, self.paths = ledger, paths
        self.group_id = None
        self.group_active = False
        self.config = self.audit = None
        self.rows = []
        self.job = None
        self.quote_job = None
        self.wind_basis_job = None
        self.wind_generation = 0
        self.wind_basis_retry = {}
        self.wind_basis_observation = None
        self.closing_discount = None
        self.discount_history = deque(maxlen=140)
        self.trade_quote_history = deque(maxlen=400)
        self.strategy_basis_cache = {}
        self.portfolio_job = None
        self.closing = False
        self.wind_python = ledger.wind_python()
        self.market = MarketQuotes(paths, wind_python=self.wind_python)
        self.portfolio_market = MarketQuotes(paths, wind_python=self.wind_python)
        self.portfolio_scope = None
        self.portfolio_records = None
        self.portfolio_update = None
        self.portfolio_hedge_update = None
        self.portfolio_limits = {}
        self.portfolio_capacity = {}
        self.portfolio_generation = 0
        self.portfolio_refresh_pending = False
        self.filter_status, self.filter_period = 'all', ('', '')
        self.market_update = None
        self.market_by_group = {}
        self.quote_generation = 0
        self.refresh_pending = False
        self.quote_timer = QTimer(self, interval=POLL_MS)
        self.quote_timer.timeout.connect(self.poll_market)
        self.painted = False
        self.setWindowTitle('基差交易台账')
        self.resize(1440, 860)
        self.setMinimumSize(940, 660)
        root = QWidget()
        outer = QVBoxLayout(root)
        outer.setContentsMargins(18, 12, 18, 4)
        outer.setSpacing(10)
        toolbar = QHBoxLayout()
        toolbar.addWidget(label('基差交易台账', 'title'))
        toolbar.addStretch()
        toolbar.addWidget(button('今日成交', self.open_daily_trades))
        toolbar.addWidget(button('ETF 融券额度', self.open_borrow_limits))
        toolbar.addWidget(button('WindPy 设置', self.open_wind_settings))
        self.import_button = button('导入 Excel', self.pick_workbook)
        toolbar.addWidget(self.import_button)
        self.export_button = button('导出 Excel', lambda: None)
        self.export_menu = QMenu(self.export_button)
        self.export_current = self.export_menu.addAction('导出当前组', lambda: self.export_workbook('current'))
        self.export_current.setEnabled(False)
        self.export_menu.addAction('导出全部组', lambda: self.export_workbook('all'))
        self.export_menu.addAction('导出空白模板', lambda: self.export_workbook('template'))
        self.export_button.setMenu(self.export_menu)
        toolbar.addWidget(self.export_button)
        self.new_button = button('新建交易组', self.create_group, True)
        toolbar.addWidget(self.new_button)
        outer.addLayout(toolbar)

        body = QHBoxLayout()
        body.setSpacing(12)
        side = card()
        side.setFixedWidth(244)
        side_layout = QVBoxLayout(side)
        side_header = QHBoxLayout()
        side_header.addWidget(label('交易组', 'sectionTitle'))
        side_header.addStretch()
        self.edit_group_button = button('编辑', self.edit_group)
        self.delete_group_button = button('删除', self.delete_group)
        for action, hint in ((self.edit_group_button, '编辑所选交易组的名称和标的'),
                             (self.delete_group_button, '删除所选交易组及组内流水')):
            action.setObjectName('quickField')
            action.setToolTip(hint)
            action.setEnabled(False)
            side_header.addWidget(action)
        side_layout.addLayout(side_header)
        self.recent = label('', 'muted')
        self.recent.setWordWrap(True)
        side_layout.addWidget(self.recent)
        self.filters = PortfolioFilters()
        self.filters.changed.connect(self.filters_changed)
        side_layout.addWidget(self.filters)
        self.groups = QListWidget()
        self.groups.setObjectName('groups')
        self.groups.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        side_layout.addWidget(self.groups, 1)
        self.copy_button = button('沿用当前组配置', lambda: self.create_group(True))
        side_layout.addWidget(self.copy_button)
        body.addWidget(side)

        self.panes = QStackedWidget()
        empty = card()
        empty_layout = QVBoxLayout(empty)
        empty_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_layout.addWidget(label('选择或新建交易组', 'groupTitle'), alignment=Qt.AlignmentFlag.AlignCenter)
        self.panes.addWidget(empty)
        self.panes.addWidget(self.detail_page())
        self.auto_quotes.setChecked(auto_quotes)
        self.portfolio_page = PortfolioPage()
        self.portfolio_page.group_selected.connect(self.select_group)
        self.portfolio_page.borrow_limit_selected.connect(self.edit_borrow_limit)
        self.portfolio_page.hedge_selection_changed.connect(self.portfolio_hedge_changed)
        self.portfolio_page.hedge_refresh_requested.connect(lambda: self.request_portfolio(force=True))
        self.panes.addWidget(self.portfolio_page)
        self.daily_page = DailyTradesPage()
        self.daily_page.group_selected.connect(self.open_daily_group)
        self.daily_page.copied.connect(lambda: self.statusBar().showMessage('已按交易组复制今日成交', 4500))
        self.panes.addWidget(self.daily_page)
        body.addWidget(self.panes, 1)
        outer.addLayout(body, 1)
        self.setCentralWidget(root)
        self.statusBar().setSizeGripEnabled(False)
        disk = label('本地 SQLite', 'muted')
        disk.setToolTip(str(ledger.path))
        self.statusBar().addPermanentWidget(disk)
        self.groups.currentItemChanged.connect(self.choose_group)
        self.groups.itemDoubleClicked.connect(lambda _: self.edit_group())
        self.populate_groups()

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self.painted:
            self.painted = True
            self.first_paint.emit()
            QTimer.singleShot(0, self.open_recent)

    def detail_page(self):
        pane = QWidget()
        detail = QVBoxLayout(pane)
        detail.setContentsMargins(0, 0, 0, 0)
        self.title = label('', 'groupTitle')
        self.symbols = label('', 'muted')
        self.title.setMinimumWidth(0)
        self.symbols.setMinimumWidth(0)
        header = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(self.title)
        titles.addWidget(self.symbols)
        header.addLayout(titles, 1)
        self.audit_button = button('导入核对', self.show_audit)
        header.addWidget(self.audit_button)
        self.auto_quotes = button('自动行情', self.toggle_quotes)
        self.auto_quotes.setObjectName('autoQuotes')
        self.auto_quotes.setCheckable(True)
        header.addWidget(self.auto_quotes)
        self.refresh_button = button('刷新报价', lambda: self.refresh_quotes())
        header.addWidget(self.refresh_button)
        header.addWidget(button('手填估值', self.manual_marks))
        detail.addLayout(header)

        strategy_basis = QHBoxLayout()
        self.strategy_basis_cards = {}
        for key, caption, variant in (('index', '当前指数基差 · 点', 'indexBasisCard'),
                                      ('etf', 'ETF 折溢价修正基差 · 点', 'etfBasisCard')):
            panel = MetricCard(caption, variant=variant)
            panel.layout().setContentsMargins(14, 6, 14, 8)
            panel.layout().setSpacing(2)
            self.strategy_basis_cards[key] = panel
            strategy_basis.addWidget(panel, 1)
        detail.addLayout(strategy_basis)

        metrics = QHBoxLayout()
        self.metrics = {}
        self.metric_cards = {}
        for key, caption in (('total', '总盈亏 · 元'), ('realized', '已实现 · 元'), ('floating', '浮盈亏 · 元'),
                             ('etf', 'ETF 净仓 · 份'), ('futures', '期货净仓 · 手')):
            panel = MetricCard(caption, primary=key == 'total',
                               variant='positionCard' if key in ('etf', 'futures') else 'pnlCard')
            self.metric_cards[key] = panel
            self.metrics[key] = panel.value
            metrics.addWidget(panel, 6 if key == 'total' else 5)
        detail.addLayout(metrics)
        basis_strip = QHBoxLayout()
        self.basis_button = button('逐笔等价基差', self.show_basis)
        self.basis_button.setObjectName('basisLink')
        basis_strip.addWidget(self.basis_button)
        self.basis_strip = label('', 'basisSummary')
        self.basis_strip.setWordWrap(True)
        basis_strip.addWidget(self.basis_strip, 1)
        self.quote_status = label('估值参考', 'quoteStatus')
        basis_strip.addWidget(self.quote_status)
        detail.addLayout(basis_strip)

        self.tabs = QTabWidget()
        trades = QWidget()
        trades.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        layout = QVBoxLayout(trades)
        self.editor = TradeEditor()
        self.editor.save_requested.connect(self.save_trade)
        layout.addWidget(self.editor)
        actions = QHBoxLayout()
        self.trade_count = label('', 'sectionTitle')
        actions.addWidget(self.trade_count)
        actions.addStretch()
        self.edit_button = button('编辑选中成交', self.edit_trade)
        self.history_button = button('更正记录', self.show_revisions)
        self.delete_trade_button = button('删除流水', self.delete_trade)
        actions.addWidget(self.delete_trade_button)
        actions.addWidget(self.history_button)
        actions.addWidget(self.edit_button)
        layout.addLayout(actions)
        self.trade_table = trade_table()
        self.trade_table.itemSelectionChanged.connect(self.update_trade_actions)
        self.trade_table.cellClicked.connect(self.open_basis_cell)
        self.trade_table.cellDoubleClicked.connect(self.open_trade_cell)
        self.trade_table.setMinimumHeight(118)
        layout.addWidget(self.trade_table, 1)
        trade_scroll = QScrollArea()
        trade_scroll.setFrameShape(QFrame.Shape.NoFrame)
        trade_scroll.setWidgetResizable(True)
        trade_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        trade_scroll.setWidget(trades)
        self.tabs.addTab(trade_scroll, '成交流水')
        self.tabs.addTab(self.valuation_page(), '持仓与估值')
        self.hedge = HedgePage()
        self.hedge_scroll = QScrollArea()
        self.hedge_scroll.setWidgetResizable(True)
        self.hedge_scroll.setWidget(self.hedge)
        self.tabs.addTab(self.hedge_scroll, '对冲换算')
        self.tabs.currentChanged.connect(self.detail_tab_changed)
        detail.addWidget(self.tabs, 1)
        self.editor_error = label('', 'error')
        self.editor_error.setWordWrap(True)
        self.editor_error.hide()
        detail.addWidget(self.editor_error)
        return pane

    def valuation_page(self):
        pane = QWidget()
        layout = QVBoxLayout(pane)
        layout.addWidget(label('仓位与估值价', 'sectionTitle'))
        self.positions = Table(('品种', '代码', '净仓', '持仓均价', '估值价', '浮动（元）', '价格来源 / 行情时间'),
                               (72, 106, 91, 92, 91, 93, 138), number_columns=range(1, 6))
        self.positions.setObjectName('positions')
        self.positions.verticalHeader().setDefaultSectionSize(51)
        self.positions.verticalHeader().setDefaultSectionSize(51)
        self.positions.setMinimumHeight(200)
        layout.addWidget(self.positions, 1)
        layout.addWidget(label('基差（点）', 'sectionTitle'))
        self.basis_cells = self.metric_grid(layout, (('买基差', '买入成交'), ('卖基差', '卖出成交'),
            ('all', '全部成交'), ('net', '净成交'), ('cost_basis', '持仓成本'), ('market_basis', '持仓市值')))
        title = QHBoxLayout()
        title.addWidget(label('参考底仓与计划', 'sectionTitle'))
        title.addStretch()
        title.addWidget(button('编辑计划', self.edit_plan))
        layout.addLayout(title)
        self.plan_cells = self.metric_grid(layout, (('base_shares', '底仓份额'), ('base_value', '底仓市值 / 元'),
            ('base_lots', '底仓折合手数'), ('plan_lots', '计划手数'), ('plan_value', '计划名义额 / 元'),
            ('plan_shares', '计划折合 ETF 份额')))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(pane)
        return scroll

    @staticmethod
    def metric_grid(layout, fields):
        panel = card()
        grid = QGridLayout(panel)
        cells = {}
        for col, (key, caption) in enumerate(fields):
            grid.addWidget(label(caption, 'muted'), 0, col)
            cells[key] = label('', 'sectionTitle')
            grid.addWidget(cells[key], 1, col)
            grid.setColumnStretch(col, 1)
        layout.addWidget(panel)
        return cells

    def populate_groups(self):
        self.group_rows = self.ledger.groups()
        self.portfolio_limits = self.ledger.borrow_limits()
        self.invalidate_portfolio()
        self.render_group_list()
        self.copy_button.setEnabled(bool(self.group_rows))
        recent = self.ledger.recent()
        last = next((group['name'] for group in self.group_rows if group['id'] == recent), '')
        self.recent.setText('最近打开 · ' + last if last else '暂无最近打开的交易组')

    def render_group_list(self):
        groups = self.group_rows
        if self.portfolio_records is not None:
            visible = {row['config']['id'] for row in filtered(self.portfolio_records, self.filter_status, self.filter_period)}
            groups = [g for g in groups if g['id'] in visible]
        by_index = {}
        for group in groups:
            by_index.setdefault(index_section(group), []).append(group)
        for limit in self.portfolio_limits.values():
            if limit['index']:
                by_index.setdefault(limit['index'], [])
        self.groups.blockSignals(True)
        self.groups.clear()
        self.add_section(ALL_GROUPS, len(groups))
        for section, members in sorted(by_index.items(), key=lambda item: section_title(item[0])):
            self.add_section(section, len(members))
            for group in members:
                item = QListWidgetItem()
                self.label_group(item, group)
                item.setData(Qt.ItemDataRole.UserRole, group['id'])
                self.groups.addItem(item)
                if self.portfolio_scope is None and group['id'] == self.group_id:
                    self.groups.setCurrentItem(item)
        self.groups.blockSignals(False)

    def add_section(self, section, count):
        item = QListWidgetItem(f'{section_title(section)}  ·  {count}')
        item.setData(SECTION_ROLE, section)
        font = item.font()
        font.setBold(True)
        item.setFont(font)
        item.setForeground(QColor('#284e71'))
        item.setToolTip('查看该分类的收益和敞口')
        self.groups.addItem(item)
        if self.portfolio_scope == section:
            self.groups.setCurrentItem(item)

    @staticmethod
    def label_group(item, group):
        when = group['opened'] or ('Excel' if group['imported'] else '')
        item.setText(f"  {group['name']}\n  {when}  ·  #{group['id']}")
        item.setToolTip(f"{group['name']}\n{group['etf']}  /  {group['futures']}")

    def open_recent(self):
        if self.group_rows and self.group_id is None:
            self.select_group(self.ledger.recent() or self.group_rows[0]['id'])
        if self.auto_quotes.isChecked():
            self.quote_timer.start()
        QTimer.singleShot(0, self.input_ready.emit)

    def select_group(self, group_id):
        for index in range(self.groups.count()):
            item = self.groups.item(index)
            if item.data(Qt.ItemDataRole.UserRole) == group_id:
                self.groups.setCurrentItem(item)
                return

    def choose_group(self, item, _previous):
        if item is None:
            return
        group_id = item.data(Qt.ItemDataRole.UserRole)
        if group_id is None:
            self.show_portfolio(item.data(SECTION_ROLE))
            return
        refresh = self.group_id != group_id
        self.portfolio_scope = None
        if not self.portfolio_job:
            self.portfolio_market.subscription.close()
        if not refresh:
            self.edit_group_button.setEnabled(True)
            self.delete_group_button.setEnabled(True)
            self.export_current.setEnabled(True)
            self.panes.setCurrentIndex(1)
            if self.detail_hedge_active():
                self.update_detail_borrow()
                self.request_portfolio()
            if self.auto_quotes.isChecked():
                self.refresh_quotes(force=False)
            return
        self.group_id = group_id
        self.group_active = False
        self.refresh_pending = False
        self.market_update = self.market_by_group.get(self.group_id)
        self.quote_status.setToolTip('')
        self.editor.reset()
        self.editor_error.hide()
        self.tabs.setCurrentIndex(0)
        self.load_group()
        if self.auto_quotes.isChecked():
            self.refresh_quotes(force=False)

    def filters_changed(self):
        try:
            self.filter_status, self.filter_period = self.filters.query()
        except ValueError as exc:
            self.statusBar().showMessage(str(exc), 7000)
            return
        self.show_portfolio(ALL_GROUPS if self.portfolio_scope is None else self.portfolio_scope)
        self.render_group_list()

    def reset_filters_for_new_group(self):
        self.filters.reset()
        self.filter_status, self.filter_period = 'all', ('', '')

    def open_daily_trades(self):
        self.invalidate_portfolio()
        self.show_portfolio(TODAY_TRADES)
        self.render_group_list()

    def open_borrow_limits(self):
        self.show_portfolio(ALL_GROUPS)
        self.portfolio_page.tabs.setCurrentWidget(self.portfolio_page.borrow_page)
        self.render_group_list()

    def open_wind_settings(self):
        dialog = WindSettingsDialog(self.ledger, self.paths, Task, self)
        if not dialog.exec():
            return
        self.wind_python = dialog.saved_python
        self.market.wind_python = self.portfolio_market.wind_python = self.wind_python
        self.wind_generation += 1
        self.wind_basis_retry.clear()
        self.wind_basis_observation = None
        self.discount_history.clear()
        if self.group_id and self.portfolio_scope is None:
            self.render_strategy_basis()
        if self.auto_quotes.isChecked():
            self.poll_market()
        self.statusBar().showMessage('WindPy 环境已保存', 5000)

    def open_daily_group(self, group_id):
        if self.has_filtered_groups():
            self.reset_filters_for_new_group()
            self.render_group_list()
        self.select_group(group_id)

    def show_portfolio(self, section):
        if self.portfolio_scope != section:
            self.portfolio_page.show_hedge_choices([], [], refresh=False)
            self.portfolio_hedge_update = None
        self.portfolio_scope = section
        self.release_detail_subscription()
        self.portfolio_update = None
        daily = section == TODAY_TRADES
        if daily:
            self.daily_page.show_values(now().date().isoformat(), [])
        else:
            self.portfolio_page.show_loading(section)
        self.edit_group_button.setEnabled(False)
        self.delete_group_button.setEnabled(False)
        self.export_current.setEnabled(False)
        self.panes.setCurrentWidget(self.daily_page if daily else self.portfolio_page)
        if self.portfolio_records is not None:
            self.render_portfolio()
        elif not daily:
            self.render_portfolio_hedge()
        self.request_portfolio()

    def invalidate_portfolio(self):
        self.portfolio_generation += 1
        self.portfolio_records = None
        if self.painted and (self.portfolio_scope is not None or self.has_filtered_groups() or self.detail_hedge_active()):
            QTimer.singleShot(0, self.request_portfolio)

    def has_filtered_groups(self):
        return self.filter_status != 'all' or any(self.filter_period)

    def request_portfolio(self, *, force=False):
        if self.closing or (self.portfolio_scope is None and not (self.has_filtered_groups() or self.detail_hedge_active())):
            return
        if force:
            self.portfolio_refresh_pending = True
        if self.portfolio_job:
            return
        force, self.portfolio_refresh_pending = self.portfolio_refresh_pending, False
        records, scope = self.portfolio_records, self.portfolio_scope
        status, period, generation = self.filter_status, self.filter_period, self.portfolio_generation
        automatic = self.auto_quotes.isChecked() or force
        hedge = self.portfolio_hedge_selection()

        def load():
            current = self.ledger.portfolio() if records is None else records
            limits = self.ledger.borrow_limits()
            if scope is None:
                return current, None, limits
            if records is None:
                task.partial.emit((current, limits))
            selected = current if scope == TODAY_TRADES else filtered(current, status, period, scope)
            codes = {row['config'][leg] for row in selected for leg in LEGS[:2] if row['result'][leg].quantity}
            reference = next((row for row in current if hedge and row['config']['id'] == hedge[0]), None)
            priced = selected
            subscription_codes = None
            if reference and (reference['active'] or force):
                cfg = reference['config']
                if not reference['active']:
                    subscription_codes = codes
                codes = codes.union(filter(None, (hedge[1], cfg['futures'], index_section(cfg))))
                priced = [*selected, reference]
            if not codes:
                self.portfolio_market.subscription.close()
                return current, None, limits
            stored = {}
            for row in priced:
                for mark in newer_closes(list(row['closes'].values()), stored):
                    stored[mark['code']] = mark
            quotes = self.portfolio_market.refresh(codes, force=force, saved_closes=stored, cache_only=not automatic,
                                                   allow_wind=automatic, subscribe=automatic,
                                                   subscription_codes=subscription_codes)
            quotes.closes = [*stored.values(), *quotes.closes]
            return current, quotes, limits

        task = self.portfolio_job = Task(load, self)

        def show_cached(data):
            if not self.closing and generation == self.portfolio_generation:
                self.portfolio_records, self.portfolio_limits = data
                self.render_group_list()
                self.render_portfolio()

        def done():
            self.portfolio_job = None
            task.deleteLater()
            if self.closing:
                self.close()
                return
            if self.portfolio_scope is None:
                self.portfolio_market.subscription.close()
            scope_changed = (scope, status, period) != (self.portfolio_scope, self.filter_status, self.filter_period)
            outdated = generation != self.portfolio_generation or scope_changed
            if task.error:
                if outdated:
                    self.request_portfolio()
                    return
                self.statusBar().showMessage('汇总读取失败：' + task.error, 8000)
                if self.portfolio_scope == TODAY_TRADES and self.portfolio_records is None:
                    self.daily_page.description.setText('读取失败，可点击「今日成交」重试。')
                return
            if not outdated:
                rebuild_sidebar = self.portfolio_records is None
                self.portfolio_records, self.portfolio_update, self.portfolio_limits = task.result
                if force and hedge and self.portfolio_update and any(
                    row['config']['id'] == hedge[0] and not row['active'] for row in self.portfolio_records
                ):
                    self.portfolio_hedge_update = hedge, self.portfolio_update
                if rebuild_sidebar:
                    self.render_group_list()
                self.render_portfolio()
                self.update_detail_borrow()
            if self.portfolio_refresh_pending or outdated or hedge != self.portfolio_hedge_selection():
                self.request_portfolio()

        task.partial.connect(show_cached)
        task.finished.connect(done)
        task.start()

    def render_portfolio(self):
        if self.portfolio_scope is None or self.portfolio_records is None:
            return
        if self.portfolio_scope == TODAY_TRADES:
            at = now()
            day = at.date().isoformat()
            valued, positions = portfolio_values(self.portfolio_records, self.portfolio_update, self.market_by_group, at)
            rows, trades = daily_trades(valued, day)
            self.daily_page.show_values(day, rows, trades, positions)
            return
        selected = filtered(self.portfolio_records, self.filter_status, self.filter_period, self.portfolio_scope)
        rows, totals = portfolio_values(selected, self.portfolio_update, self.market_by_group)
        message = self.portfolio_update.message if self.portfolio_update else ''
        self.portfolio_page.show_values(self.portfolio_scope, rows, totals, message)
        capacity = borrow_capacity(self.portfolio_records, self.portfolio_limits, self.portfolio_scope)
        self.portfolio_capacity = {row['etf']: row for row in capacity}
        self.portfolio_page.show_borrow_capacity(capacity)
        configs = [row['config'] for row in filtered(self.portfolio_records, section=self.portfolio_scope)]
        self.portfolio_page.show_hedge_choices(configs, capacity)
        self.render_portfolio_hedge()

    def portfolio_hedge_selection(self):
        page = self.portfolio_page
        if self.portfolio_scope not in (None, TODAY_TRADES) and page.tabs.currentWidget() == page.borrow_page:
            group_id, etf = page.hedge_group.currentData(), page.hedge_etf.currentData()
            if group_id is not None and etf:
                return group_id, etf
        return None

    def portfolio_hedge_changed(self):
        if self.portfolio_scope is None:
            return
        self.render_portfolio_hedge()
        if self.portfolio_hedge_selection():
            self.request_portfolio()

    def render_portfolio_hedge(self):
        page = self.portfolio_page
        selection = self.portfolio_hedge_selection()
        record = next((row for row in self.portfolio_records or [] if selection and row['config']['id'] == selection[0]), None)
        page.hedge.setVisible(record is not None)
        page.hedge_refresh.setEnabled(record is not None)
        if record is None:
            page.hedge_empty.setText('选择 ETF 和参考组。有交易组后，可沿用该组的期货合约和乘数。')
            page.hedge_empty.show()
            return
        etf = selection[1]
        cfg = record['config']
        same_etf = etf == borrow_etf_code(cfg['etf'])
        config = dict(cfg, etf=etf, index=index_section(cfg))
        quotes = dict(record['quotes'])
        if not same_etf:
            quotes.pop('etf', None)
            config['base_shares'] = None
        manual = None
        if not record['active'] and self.portfolio_hedge_update and self.portfolio_hedge_update[0] == selection:
            manual = self.portfolio_hedge_update[1]
        at = now()
        for update in (self.market_by_group.get(cfg['id']), manual, self.portfolio_update):
            quotes = effective_marks(config, quotes, update, at)
        page.hedge_empty.setText('沿用参考组的期货合约和乘数，按计划数量换算。')
        page.hedge_empty.setVisible(not same_etf)
        capacity = self.portfolio_capacity.get(etf, {'used': 0, 'limit': None})
        page.hedge.set_context(selection, config, record['result'] if same_etf else None, quotes, capacity)
        update = manual or self.portfolio_update
        page.hedge.status.setToolTip(update.message if update else '')

    def detail_hedge_active(self):
        return self.portfolio_scope is None and self.group_id is not None and self.tabs.currentWidget() == self.hedge_scroll

    def detail_tab_changed(self):
        if self.detail_hedge_active():
            self.update_detail_borrow()
            self.request_portfolio()
            if self.group_active:
                self.refresh_quotes()

    def update_detail_borrow(self):
        if self.detail_hedge_active():
            self.hedge.set_capacity(self.detail_borrow_capacity())

    def detail_borrow_capacity(self):
        if not self.detail_hedge_active() or self.portfolio_records is None:
            return None
        etf = borrow_etf_code(self.config['etf'])
        limits = {etf: self.portfolio_limits.get(etf, {'index': '', 'limit': None})}
        capacity = borrow_capacity(self.portfolio_records, limits, ALL_GROUPS)
        return next(row for row in capacity if row['etf'] == etf)

    def edit_borrow_limit(self, etf):
        scope = self.portfolio_scope
        if scope is None:
            return
        current = self.portfolio_limits.get(etf, {})
        fields = (('etf', 'ETF 代码', '例如 510500 或 159922.SZ'),
                  ('index', '跟踪指数', '选填，例如 000905.SH'),
                  ('limit', '可融券上限（份）', '留空清除额度' if etf else '例如 1250000'))
        values = dict(etf=etf, index=current.get('index', '' if scope == ALL_GROUPS else scope),
                      limit=current.get('limit'))
        dialog = FormDialog('修改 ETF 额度' if etf else '新增 ETF 额度', fields, values,
                            lambda fields: self.ledger.set_borrow_limit(fields, create=not etf), self,
                            hint='每只 ETF 单独填写总额度，所有交易组共用。可在创建交易组前设置。')
        if etf:
            dialog.fields['etf'].setReadOnly(True)
        if dialog.exec():
            code, rule = dialog.result_value
            if rule is None:
                self.portfolio_limits.pop(code, None)
            else:
                self.portfolio_limits[code] = rule
            self.portfolio_generation += 1
            self.render_group_list()
            self.render_portfolio()
            if rule is not None:
                self.portfolio_page.select_borrow_code(code)
            if self.portfolio_records is None:
                self.request_portfolio()
            self.statusBar().showMessage(f'{code} 额度已保存' if rule is not None else f'{code} 额度已清除', 5000)

    def load_group(self):
        self.config, trades, self.base_quotes, self.audit = self.ledger.open_group(self.group_id)
        self.saved_closes = self.ledger.closing_marks(self.group_id)
        self.strategy_basis_cache = self.ledger.strategy_basis_references(self.strategy_config())
        self.closing_discount = self.ledger.closing_discount(basis_symbols(self.strategy_config())[0])
        self.quotes = self.effective_quotes()
        result = calculate(self.config, trades, self.quotes)
        posted = sum(row['status'] == 'posted' for row in trades)
        drafts = len(trades) - posted
        was_active = self.group_active
        self.group_active = group_is_active(result, posted=posted, drafts=drafts)
        if was_active and not self.group_active:
            self.clear_group_quotes(self.group_id)
            self.quotes = self.effective_quotes()
            result = revalue(self.config, result, self.quotes)
        if not self.group_active and self.market_update is None:
            self.quote_status.setToolTip('交易组已结束，已停止自动查询行情')
        elif self.group_active and not was_active:
            self.quote_status.setToolTip('')
        self.release_detail_subscription()
        self.result = result
        self.rows = result['rows']
        self.title.setText(self.config['name'])
        self.recent.setText('最近打开 · ' + self.config['name'])
        self.symbols.setText(f"{self.config['etf']}  /  {self.config['futures']}   ·   乘数 {self.config['multiplier']}")
        self.audit_button.setVisible(bool(self.audit))
        self.export_current.setEnabled(True)
        self.edit_group_button.setEnabled(True)
        self.delete_group_button.setEnabled(True)
        self.render_result(result)
        self.trade_count.setText(f'组内流水   ·   已入账 {posted}   ·   草稿 {drafts}')
        self.trade_table.clearSelection()
        self.trade_table.setCurrentCell(-1, -1)
        self.trade_table.fill([trade_journal_display(row) for row in self.rows])
        self.update_trade_actions()
        self.panes.setCurrentIndex(1)

    def render_result(self, result):
        config = self.strategy_config()
        for key, panel in self.metric_cards.items():
            if key in ('etf', 'futures'):
                quantity = result[key].quantity
                side = '多头' if quantity > 0 else '空头' if quantity < 0 else '空仓'
                price = fmt(result[key].price, 4)
                panel.set_metric(quantity, side + (f' · 成本 {price}' if quantity else ''), digits=0)
                continue
            if key == 'realized':
                context = '费用 ' + fmt(result['fees'])
            elif key == 'floating':
                missing = [label for leg, label in (('etf', 'ETF'), ('futures', '期货')) if result[leg + '_float'] is None]
                context = ('、'.join(missing) + '缺价') if missing else '持仓估值'
            else:
                context = '已实现 + 浮盈亏'
            panel.set_metric(result[key], context, color=True)
        net = fmt(result['basis'].get('net'), 4)
        cost = fmt(result['cost_basis'], 4)
        market_value = result['market_basis'] if compatible_marks(self.quotes.get('etf'), self.quotes.get('futures')) else None
        market = fmt(market_value, 4)
        self.basis_strip.setText(f'净成交 {net}　·　持仓成本 {cost}　·　市值 {market} 点')
        held = [self.quotes.get(key) for key in ('etf', 'futures') if result[key].quantity]
        self.quote_status.setText('待估值' if any(mark is None for mark in held) else
                                  '网厅实时' if held and all(mark.get('kind') == 'live' for mark in held) else
                                  'Wind 收盘' if held and all(mark.get('source') in (WIND_CLOSE, WIND_LOCAL_CLOSE) for mark in held) else
                                  '参考估值' if held else '空仓')
        if market_value is None and result['market_basis'] is not None:
            self.basis_strip.setToolTip('两腿实时源时或接收时未对齐，或参考价日期不同')
        else:
            self.basis_strip.setToolTip('')
        position_rows, quote_tooltips = [], []
        for leg in LEGS:
            position = result.get(leg)
            mark = self.quotes.get(leg)
            source = '待估值'
            tooltip = ''
            if mark:
                source_text = mark['source']
                if mark.get('kind') == 'excel':
                    source_text = 'Excel · ' + source_text.split(' · ', 1)[-1]
                shown_time = (mark['time'] or '原行情时间缺失').replace('T', ' ').removesuffix('+08:00')
                source = f'{source_text}\n{shown_time}'
                tooltip = f"{mark['source']}\n{mark['time'] or '原行情时间缺失'}"
                if mark.get('date_basis'):
                    tooltip += '\n' + mark['date_basis']
                elif mark.get('date_status') == 'receipt_date_inferred_unverified':
                    tooltip += '\n源日期按接收日推定'
                if not mark['time'] and mark.get('imported'):
                    tooltip += f"\n读取 {mark['imported']}"
            elif not config[leg]:
                source = '未配置'
            position_rows.append((LEG_NAMES[leg], config[leg], fmt(position.quantity, 0) if position else '—',
                fmt(position.price, 6 if leg == 'etf' else 4) if position else '—',
                fmt(mark['price'], 6 if leg == 'etf' else 4) if mark else '—',
                fmt(result[leg + '_float'], missing='待估值') if position else '—', source))
            quote_tooltips.append(tooltip or source)
        self.positions.fill(position_rows)
        for i, tooltip in enumerate(quote_tooltips):
            self.positions.item(i, 6).setToolTip(tooltip)
        for key, cell in self.basis_cells.items():
            cell.setText(fmt(market_value if key == 'market_basis' else result.get(key, result['basis'].get(key)), 4))
        for key, cell in self.plan_cells.items():
            cell.setText(fmt(result.get(key, self.config.get(key)), 0 if key in ('base_shares', 'plan_lots') else 2))
        self.render_strategy_basis()
        self.hedge.set_context(self.group_id, config, result, self.quotes, self.detail_borrow_capacity())

    def edit_group(self):
        group_id = self.group_id
        if group_id is None or self.portfolio_scope is not None:
            return
        config = self.config.copy()
        posted = any(row['status'] == 'posted' for row in self.rows)
        fields = [field for field in GROUP_FIELDS if field[0] in GROUP_EDIT_FIELDS]
        hint = ('ETF、期货合约和乘数用于已入账流水核算，现已锁定。' if posted else
                '修改代码后，草稿将按新标的入账，相应估值会重新读取。')
        dialog = FormDialog('编辑交易组', fields, config,
                            lambda values: self.ledger.update_group(group_id, values, expected=config), self, hint=hint)
        for key in TRADED_FIELDS:
            dialog.fields[key].setReadOnly(posted)
        if not dialog.exec():
            return
        changed_codes = any(config[leg] != dialog.result_value[leg] for leg in LEGS)
        if changed_codes:
            self.clear_group_quotes(group_id)
        self.populate_groups()
        self.load_group()
        if changed_codes and self.auto_quotes.isChecked():
            self.refresh_quotes(force=False)
        self.statusBar().showMessage('交易组已保存', 5000)

    def confirm_deletion(self, title, message):
        dialog = QMessageBox(QMessageBox.Icon.Warning, title, message, parent=self)
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        delete = dialog.addButton('删除', QMessageBox.ButtonRole.DestructiveRole)
        cancel = dialog.addButton('取消', QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(cancel)
        dialog.exec()
        return dialog.clickedButton() is delete

    def clear_group_quotes(self, group_id):
        self.quote_generation += 1
        self.refresh_pending = False
        self.market_by_group.pop(group_id, None)
        self.market_update = None
        self.quote_status.setToolTip('')

    def delete_group(self):
        group_id = self.group_id
        if group_id is None or self.portfolio_scope is not None:
            return
        name = self.config['name']
        if not self.confirm_deletion('删除交易组', f'删除「{name}」及组内全部流水？删除后将从持仓、盈亏和成交汇总中移除。'):
            return
        try:
            self.ledger.delete_group(group_id)
        except (ValueError, sqlite3.Error) as exc:
            self.statusBar().showMessage(str(exc), 8000)
            return
        self.clear_group_quotes(group_id)
        self.group_id = self.config = None
        self.release_detail_subscription()
        self.editor.reset()
        self.editor_error.hide()
        self.populate_groups()
        if self.group_rows:
            self.select_group(self.ledger.recent() or self.group_rows[0]['id'])
        else:
            self.edit_group_button.setEnabled(False)
            self.delete_group_button.setEnabled(False)
            self.export_current.setEnabled(False)
            self.panes.setCurrentIndex(0)
        self.statusBar().showMessage('交易组已删除', 5000)

    def create_group(self, reuse=False):
        values = {'opened': now().date().isoformat()}
        if reuse and self.group_rows:
            previous = self.config or self.group_rows[0]
            values.update({key: previous[key] for key in (*LEGS, 'multiplier')})
        dialog = FormDialog('新建交易组', GROUP_FIELDS, values, self.ledger.create, self, submit='创建并录入')
        if dialog.exec():
            self.reset_filters_for_new_group()
            self.populate_groups()
            self.select_group(dialog.result_value)
            self.editor.fields['time'].setFocus()

    def edit_plan(self):
        dialog = FormDialog('参考底仓与计划', PLAN_FIELDS, self.config,
                            lambda values: self.ledger.update_plan(self.group_id, values), self)
        if dialog.exec():
            self.invalidate_portfolio()
            self.load_group()

    def save_trade(self, status):
        row = self.editor.entry or {}
        values = self.editor.values()
        try:
            snapshot = None
            if status == 'posted':
                values['time'] = values['time'] or now().isoformat(timespec='seconds')
                config = self.strategy_config()
                history = [self.quotes, *(quotes for group, quotes in self.trade_quote_history if group == self.group_id)]
                snapshot = capture_snapshot(config, history, self.discount_history, date_time(values['time']))
            self.ledger.save_trade(self.group_id, values, status, trade_id=row.get('id'),
                                   version=row.get('version'), reason=values['reason'], expected=self.config, snapshot=snapshot)
        except (ValueError, sqlite3.Error) as exc:
            self.editor_error.setText(str(exc))
            self.editor_error.show()
            return
        self.editor_error.hide()
        self.editor.reset()
        self.invalidate_portfolio()
        self.load_group()
        self.trade_table.scrollToBottom()
        self.statusBar().showMessage('成交已入账' if status == 'posted' else '草稿已保存', 5000)

    def selected_trade(self):
        index = self.trade_table.currentRow()
        return self.rows[index] if 0 <= index < len(self.rows) and self.trade_table.selectedItems() else None

    def open_basis_cell(self, row, col):
        if col == TRADE_BASIS_COLUMN and self.rows[row].get('basis_detail'):
            self.show_basis()

    def open_trade_cell(self, _row, col):
        if col != TRADE_BASIS_COLUMN:
            self.edit_trade()

    def show_basis(self):
        BasisDialog(self.rows, self, selected=self.selected_trade()).exec()

    def update_trade_actions(self):
        selected = self.selected_trade()
        self.edit_button.setEnabled(bool(selected))
        self.delete_trade_button.setEnabled(bool(selected))
        self.history_button.setEnabled(bool(selected and selected['version'] > 1 and selected['status'] == 'posted'))

    def delete_trade(self):
        row = self.selected_trade()
        if not row:
            return
        stamp = row.get('time') or '时间缺失'
        if not self.confirm_deletion('删除流水', f"删除这笔流水？\n{stamp} · {row['direction']}\n保存后将按剩余流水重新计算。"):
            return
        try:
            self.ledger.delete_trade(self.group_id, row['id'], row['version'])
        except (ValueError, sqlite3.Error) as exc:
            self.statusBar().showMessage(str(exc), 8000)
            return
        if (self.editor.entry or {}).get('id') == row['id']:
            self.editor.reset()
            self.editor_error.hide()
        self.invalidate_portfolio()
        self.load_group()
        self.statusBar().showMessage('流水已删除，已重新计算持仓和盈亏', 5000)

    def edit_trade(self):
        row = self.selected_trade()
        if row:
            self.editor_error.hide()
            self.editor.load(row)
            self.editor.fields['time'].setFocus()

    def show_revisions(self):
        row = self.selected_trade()
        if not row:
            return
        revisions = self.ledger.revisions(self.group_id, row['id'])
        dialog = QDialog(self)
        dialog.setWindowTitle('更正记录')
        dialog.resize(1020, 360)
        layout = QVBoxLayout(dialog)
        revision_table = Table(('版本', '更正原因', '保存时间', '成交时间', '方向', 'ETF 份额', 'ETF 均价',
                                'ETF 金额', '期货手数', '期货价', '费用', '备注'),
                               (66, 170, 176, 140, 90, 99, 101, 107, 90, 90, 90, 130))
        values = []
        for version in [*revisions, row]:
            display = trade_display(version)
            values.append((version['version'], version.get('reason', '当前版本'), version['updated'],
                           *display[:2], *display[4:10], display[-1]))
        revision_table.fill(values)
        layout.addWidget(revision_table)
        dialog.exec()

    def manual_marks(self):
        fields, current = [], {}
        config = self.strategy_config()
        for leg in LEGS:
            symbol = config[leg]
            if not symbol:
                continue
            fields.extend(((leg, symbol, '手填估值价'), (leg + '_time', '行情时间', '留空使用保存时间')))
            quote = self.quotes.get(leg)
            if quote and quote.get('kind') == 'manual':
                current.update({leg: quote['price'], leg + '_time': quote['time']})

        def commit(values):
            marks, clear = [], []
            for leg in LEGS:
                if leg not in values:
                    continue
                symbol = config[leg]
                price = number(values[leg], symbol + ' 估值价')
                if price is None:
                    clear.append(symbol)
                else:
                    try:
                        entered = date_time(values[leg + '_time'])
                    except ValueError:
                        raise ValueError(f'{symbol} 行情时间请用 YYYY-MM-DD HH:MM') from None
                    timestamp = entered or now().isoformat(sep=' ', timespec='seconds')
                    marks.append(dict(code=symbol, price=price, time=timestamp, source='手填估值', explicit_time=bool(entered)))
            self.ledger.set_marks(self.group_id, marks, 'manual', clear=clear)

        dialog = FormDialog('手填估值', fields, current, commit, self,
                            hint='手填优先使用。清空某个手填价格可回到已有的本地行情或导入快照。')
        if dialog.exec():
            self.invalidate_portfolio()
            self.load_group()

    def start_task(self, text, operation, done):
        if self.job or self.closing:
            return
        self.statusBar().showMessage(text)
        self.import_button.setEnabled(False)
        self.export_button.setEnabled(False)
        task = self.job = Task(operation, self)

        def finished():
            self.job = None
            self.import_button.setEnabled(True)
            self.export_button.setEnabled(True)
            self.statusBar().clearMessage()
            try:
                if task.error:
                    self.statusBar().showMessage(task.error, 12000)
                elif not self.closing:
                    done(task.result)
            except (OSError, ValueError, sqlite3.Error) as exc:
                self.statusBar().showMessage(str(exc), 12000)
            finally:
                task.deleteLater()
                if self.closing:
                    self.close()

        task.finished.connect(finished)
        task.start()

    def pick_workbook(self):
        path, _ = QFileDialog.getOpenFileName(self, '选择基差交易 Excel', '', 'Excel 工作簿 (*.xlsx *.xlsm)')
        if path:
            from .excel import workbook_preview
            self.start_task('正在读取 Excel 并重算…', lambda: workbook_preview(path), self.preview_workbook)

    def export_workbook(self, mode):
        from .excel_exchange import export_exchange

        names = {'current': '基差交易台账_当前组.xlsx', 'all': '基差交易台账.xlsx', 'template': '基差交易台账_导入模板.xlsx'}
        path, _ = QFileDialog.getSaveFileName(self, '保存规范工作簿', str(self.paths.outputs / names[mode]),
                                             'Excel 工作簿 (*.xlsx)')
        if path:
            target = Path(path)
            if not target.suffix:
                target = target.with_suffix('.xlsx')
            if target.suffix.lower() != '.xlsx':
                self.statusBar().showMessage('导出文件请使用 .xlsx 扩展名', 9000)
                return
            group = self.group_id if mode == 'current' else None
            self.start_task('正在导出 Excel…', lambda: export_exchange(
                target, [] if mode == 'template' else self.ledger.exchange_groups(group)),
                lambda _: self.statusBar().showMessage(f'已保存 {target}', 10000))

    def preview_workbook(self, result):
        dialog = ImportDialog(*result, self)
        if dialog.exec():
            ids, skipped = self.ledger.import_groups(dialog.selected())
            if ids:
                self.reset_filters_for_new_group()
                self.populate_groups()
                self.select_group(ids[0])
            self.statusBar().showMessage(f'已导入 {len(ids)} 组，重复跳过 {skipped} 组', 8000)

    def show_audit(self):
        if not self.audit:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle('导入时核对记录')
        dialog.resize(1040, 580)
        audit_display(self.audit, QVBoxLayout(dialog))
        dialog.exec()

    def strategy_config(self):
        return dict(self.config, index=index_section(self.config))

    def effective_quotes(self):
        return effective_marks(self.strategy_config(), self.base_quotes, self.market_update, now())

    def render_strategy_basis(self):
        current_index, current_future = self.quotes.get('index'), self.quotes.get('futures')
        actual = (Decimal(str(current_index['price'])) - Decimal(str(current_future['price']))
                  if compatible_marks(current_index, current_future) else None)
        actual_detail = ('等待匹配的指数和期货报价' if actual is None else
                         f"指数 {current_index.get('time') or '时间缺失'} · 期货 {current_future.get('time') or '时间缺失'}")
        clock = now()
        continuous = market_phase(clock)['continuous']
        config = self.strategy_config()
        day = None if continuous else self.basis_close_day(clock)
        if continuous:
            candidate = self.live_strategy_basis(config, clock.isoformat())
        elif day:
            reference = dict(self.quotes)
            if self.market_update:
                for leg in ('index', 'futures'):
                    mark = self.market_update.reference.get(config[leg])
                    if mark and closing_tick(mark.get('time'), day):
                        reference[leg] = mark
            marks, _ = self.wind_basis_observation or ({}, None)
            for leg, mark in marks.items():
                if mark['code'] == config[leg] and closing_tick(mark['time'], day):
                    reference[leg] = mark
            discounts = [*self.discount_history]
            if self.closing_discount:
                discounts.append(self.closing_discount)
            candidate = closing_strategy_basis(config, self.saved_closes, reference, discounts, day)
        else:
            candidate = None
        if candidate:
            saved = self.strategy_basis_cache.get(candidate['kind'])
            if saved and basis_priority(saved) > basis_priority(candidate):
                candidate = saved
            elif candidate != saved:
                try:
                    candidate = self.ledger.save_strategy_basis(config, candidate)
                except sqlite3.Error:
                    pass  # Keep the verified value visible if another window is writing the database.
                self.strategy_basis_cache[candidate['kind']] = candidate
        close = self.strategy_basis_cache.get('close')
        if candidate is None and day and close and close['time'][:10] == day:
            candidate = close
        recent = max(self.strategy_basis_cache.values(), key=basis_priority, default=None)
        if candidate and recent and recent['time'][:10] > candidate['time'][:10]:
            candidate = None
        sample = candidate or recent
        actual_context = ''
        context = ''
        detail = '等待可配对的收盘指数、期货和 ETF 折溢价'
        if day:
            detail = f'{day} · {detail}'
        if continuous:
            detail = '等待 Wind 同批指数、期货和 ETF 行情，三腿源时差不超过 3 秒'
        if sample:
            label = ('收盘参考' if sample['kind'] == 'close' else '实时' if sample['live'] else '同点参考') if candidate else '最近完整'
            shown = sample['time'][:10] if sample['kind'] == 'close' and candidate else sample['time'][:19].replace('T', ' ')
            context = f'{label} · {shown}'
            detail = (f"{context} · 指数基差 {fmt(sample['index_basis'], 4)} 点 · 折溢价 {fmt(100 * Decimal(sample['ratio']), 4)}%\n"
                      f"指数 {sample['index_source']} {sample['index_time']} · 期货 {sample['futures_source']} {sample['futures_time']}\n"
                      f"Wind 折溢价 {sample['time']}")
            if actual is None or candidate:
                actual, actual_context, actual_detail = sample['index_basis'], context, detail
        corrected = sample['corrected_basis'] if sample else None
        for key, value, context, tooltip in (('index', actual, actual_context, actual_detail),
                                             ('etf', corrected, context, detail)):
            panel = self.strategy_basis_cards[key]
            panel.set_metric(value, context, digits=4, missing='待补')
            panel.setToolTip(tooltip)
            panel.value.setToolTip(tooltip)

    @staticmethod
    def basis_close_day(at):
        try:
            return latest_completed_session(at, ready_at=CLOSE_START)
        except (ValueError, OSError):
            return None

    def live_strategy_basis(self, config, at):
        clock = quote_time(at)
        if self.wind_basis_observation:
            marks, discount = self.wind_basis_observation
            index, future = marks.get('index'), marks.get('futures')
            if index and future and all(self.fresh_wind_mark(mark, clock) for mark in (index, future, discount)):
                if sample := strategy_basis_snapshot(config, index, future, discount):
                    return sample
        current = [self.quotes, *(quotes for group, quotes in reversed(self.trade_quote_history) if group == self.group_id)]
        for quotes in current:
            index, future = quotes.get('index'), quotes.get('futures')
            if not (index and future) or distance(index.get('time'), at) > 15:
                continue
            if any(mark.get('source') == WIND_SNAPSHOT for mark in (index, future)):
                continue
            for discount in reversed(self.discount_history):
                if sample := strategy_basis_snapshot(config, index, future, discount):
                    return sample
        return None

    @staticmethod
    def fresh_wind_mark(mark, at):
        observed = quote_time(mark.get('time'))
        return bool(observed and -PAIR_SECONDS <= (at - observed).total_seconds() <= 15)

    def render_current_quotes(self):
        if self.group_id and not self.closing:
            self.quotes = self.effective_quotes()
            entry = self.group_id, self.quotes
            if not self.trade_quote_history or entry != self.trade_quote_history[-1]:
                self.trade_quote_history.append(entry)
            self.render_result(revalue(self.config, self.result, self.quotes))

    def refresh_wind_basis(self, *, force=False):
        at = now()
        phase = market_phase(at)
        codes = basis_symbols(self.strategy_config())
        symbol = codes[0]
        if self.wind_basis_job or not symbol.endswith(('.SZ', '.SH')):
            return
        continuous = phase['continuous']
        if not continuous and phase['phase'] not in ('post_close', 'closed_day', 'pre_open'):
            return
        day = None if continuous else self.basis_close_day(at)
        if not continuous and not day:
            return
        retry_key = codes, day
        if not force:
            if monotonic() < self.wind_basis_retry.get(retry_key, 0):
                return
            close = self.strategy_basis_cache.get('close')
            if day and close and close['time'][:10] == day:
                return
        python = self.wind_python
        generation = self.wind_generation
        group = self.group_id

        def fetch():
            config = {'ledger_wind_python': python} if python else wind_config(self.paths)
            return download_basis_quotes(codes, config)

        task = self.wind_basis_job = Task(fetch, self)

        def finished():
            self.wind_basis_job = None
            task.deleteLater()
            if generation == self.wind_generation:
                self.receive_wind_basis(task.result, group, codes, retry_key, continuous)
            if self.closing:
                self.close()

        task.finished.connect(finished)
        task.start()

    def receive_wind_basis(self, result, group, codes, retry_key, requested_live):
        at = now()
        active = market_phase(at)['continuous']
        discount = result['discount'] if result else None
        live_discount = active and discount and self.fresh_wind_mark(discount, at)
        close_day = None if active else self.basis_close_day(at)
        close_discount = discount and close_day and closing_tick(discount['time'], close_day)
        self.wind_basis_retry[retry_key] = monotonic() + (6 if requested_live and live_discount else 60)
        if not (live_discount or close_discount):
            return
        self.discount_history.append(discount)
        if close_discount:
            try:
                discount = self.ledger.save_closing_discount(discount) or discount
            except sqlite3.Error:
                pass
        marks = result['marks']
        selected = (self.group_id == group and self.portfolio_scope is None
                    and basis_symbols(self.strategy_config()) == codes)
        if not selected or self.closing:
            if close_discount:
                config = dict(zip(('etf', 'index', 'futures'), codes))
                closes = self.saved_closes if selected else {}
                if sample := closing_strategy_basis(config, closes, marks, [discount], close_day):
                    try:
                        self.ledger.save_strategy_basis(config, sample)
                    except sqlite3.Error:
                        pass
            return
        self.wind_basis_observation = marks, result['discount']
        if close_discount:
            self.closing_discount = discount
        elif marks:
            self.trade_quote_history.append((group, marks))
        self.render_strategy_basis()

    def toggle_quotes(self, enabled):
        if enabled:
            self.quote_timer.start()
            self.poll_market()
        else:
            self.quote_timer.stop()
            self.quote_status.setToolTip('自动行情已暂停')
            QTimer.singleShot(31000, self.render_current_quotes)

    def poll_market(self):
        if self.portfolio_scope is None:
            self.refresh_quotes(force=False)
        else:
            self.request_portfolio()

    def release_detail_subscription(self):
        if not self.quote_job and (self.group_id is None or not self.group_active or self.portfolio_scope is not None):
            self.market.subscription.close()

    def refresh_quotes(self, *, force=True):
        if not self.group_id or self.closing or self.portfolio_scope is not None or not (self.group_active or force):
            return
        self.refresh_wind_basis(force=force)
        if self.quote_job:
            self.refresh_pending |= force
            return
        group_id = self.group_id
        generation = self.quote_generation
        codes = sorted(set(self.strategy_config()[leg] for leg in LEGS) - {''})
        saved_closes = self.saved_closes.copy()
        subscribe = self.group_active and (force or self.auto_quotes.isChecked())
        self.refresh_button.setEnabled(False)

        def refresh():
            result = self.market.refresh(codes, force=force, on_cached=task.partial.emit, saved_closes=saved_closes,
                                         subscribe=subscribe, previous_close=True)
            if result.closes:
                self.ledger.set_marks(group_id, result.closes, 'local')
            return result

        task = self.quote_job = Task(refresh, self)

        def apply(update):
            if self.closing or generation != self.quote_generation:
                return
            self.market_by_group[group_id] = update
            if group_id != self.group_id:
                return
            self.market_update = update
            self.render_current_quotes()
            self.quote_status.setToolTip(f'{update.message} · 实时 {len(update.live)}/{len(codes)}')

        task.partial.connect(apply)

        def finished():
            self.quote_job = None
            self.refresh_button.setEnabled(True)
            try:
                if self.closing or generation != self.quote_generation:
                    return
                if task.result:
                    if task.result.closes:
                        self.invalidate_portfolio()
                    if task.result.closes and group_id == self.group_id:
                        self.base_quotes = self.ledger.group_quotes(group_id, self.config)
                        self.saved_closes = self.ledger.closing_marks(group_id)
                    changed = not self.market_update or self.market_update.message != task.result.message
                    apply(task.result)
                    live = len(task.result.live)
                    wind = task.result.message.startswith('Wind 收盘 ')
                    if group_id == self.group_id and (force or changed and (wind or '待实时价' in task.result.message)):
                        message = task.result.message if wind else f'{task.result.message} · 实时 {live}/{len(codes)}'
                        self.statusBar().showMessage(message, 6500)
                elif task.error and group_id == self.group_id:
                    self.quote_status.setToolTip(task.error)
                    if force:
                        self.statusBar().showMessage('行情读取失败：' + task.error, 6500)
            except (ValueError, sqlite3.Error) as exc:
                self.statusBar().showMessage(str(exc), 10000)
            finally:
                task.deleteLater()
                self.release_detail_subscription()
                if self.closing:
                    self.close()
                elif self.refresh_pending or ((group_id != self.group_id or generation != self.quote_generation)
                                              and self.auto_quotes.isChecked() and self.portfolio_scope is None):
                    pending, self.refresh_pending = self.refresh_pending, False
                    self.refresh_quotes(force=pending)
                elif not self.group_active or not self.auto_quotes.isChecked():
                    QTimer.singleShot(31000, self.render_current_quotes)

        task.finished.connect(finished)
        task.start()

    def closeEvent(self, event):
        self.closing = True
        self.quote_timer.stop()
        if self.job or self.quote_job or self.portfolio_job or self.wind_basis_job:
            self.statusBar().showMessage('正在完成后台读取，结束后关闭')
            event.ignore()
        else:
            self.market.close()
            self.portfolio_market.close()
            super().closeEvent(event)


def application():
    app = QApplication.instance() or QApplication([])
    font = QFont('Microsoft YaHei UI', 12)
    font.setFamilies(['Microsoft YaHei UI', 'Microsoft YaHei', 'DengXian', 'Segoe UI'])
    app.setFont(font)
    app.setStyleSheet(STYLE + LEDGER_STYLE)
    app.setWindowIcon(QIcon(str(Path(__file__).with_name('assets') / 'app.ico')))
    return app
