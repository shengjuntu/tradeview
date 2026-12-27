from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Optional

import pandas as pd
from PyQt6 import QtCore, QtGui, QtWidgets

from trade_view.common.config import load_config
from trade_view.common.paths import ensure_runtime_dirs
from trade_view.clients.http_client import RemoteObserveService
from .plans import PLAN_TYPE_LABELS


DECISION_LABELS = {
    "rejected": "不观察",
    "watch_normal": "普通观察",
    "watch_key": "重点观察",
    None: "未分析",
}


def safe_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and pd.isna(value):
        return ""
    if pd.isna(value):
        return ""
    if isinstance(value, pd.Timestamp):
        return value.strftime("%Y-%m-%d %H:%M")
    return str(value)


def narrative_provider_options(cfg) -> list[tuple[str, str]]:
    observe = cfg.observe_settings() if cfg is not None else {}
    current = str(observe.get("narrative_provider") or "heuristic")
    options: list[tuple[str, str]] = [("heuristic", "heuristic")]
    llm_cfg = observe.get("narrative_llm", {}) if isinstance(observe, dict) else {}
    if isinstance(llm_cfg, dict):
        for key in llm_cfg.keys():
            if str(key) != "heuristic" and str(key) not in {opt[0] for opt in options}:
                options.append((str(key), str(key)))
    if current not in {opt[0] for opt in options}:
        options.insert(0, (current, current))
    return options


class DateAxisItemPlaceholder:
    pass


class KlineWidget(QtWidgets.QWidget):
    def __init__(self, parent: Optional[QtWidgets.QWidget] = None) -> None:
        super().__init__(parent)
        self._layout = QtWidgets.QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._plot_widget = None
        self._plot = None
        self._pg = None
        self._date_index: list[pd.Timestamp] = []
        self._all_bars = pd.DataFrame()
        self._view_bars = pd.DataFrame()
        self._watch_detail: Optional[dict] = None
        self._trades = pd.DataFrame()
        self._notes = pd.DataFrame()
        self._placeholder = QtWidgets.QLabel("K线组件未加载。安装 PyQt6 + pyqtgraph 后可显示。")
        self._placeholder.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self._layout.addWidget(self._placeholder)
        self._init_plot()

    def _init_plot(self) -> None:
        try:
            import pyqtgraph as pg
        except Exception:
            return

        self._pg = pg
        self._layout.removeWidget(self._placeholder)
        self._placeholder.deleteLater()

        class DateAxisItem(pg.AxisItem):
            def __init__(self, outer: "KlineWidget", *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.outer = outer

            def tickStrings(self, values, scale, spacing):
                labels = []
                for value in values:
                    idx = int(round(value))
                    if 0 <= idx < len(self.outer._date_index):
                        labels.append(self.outer._date_index[idx].strftime("%Y-%m-%d" if spacing > 20 else "%m-%d"))
                    else:
                        labels.append("")
                return labels

        class CandlestickItem(pg.GraphicsObject):
            def __init__(self, data):
                super().__init__()
                self.data = data
                self.picture = QtGui.QPicture()
                self.generatePicture()

            def generatePicture(self):
                p = QtGui.QPainter(self.picture)
                width = 0.35
                for t, open_, close_, min_, max_ in self.data:
                    up = close_ >= open_
                    pen = pg.mkPen((220, 20, 60) if up else (34, 139, 34), width=1)
                    brush = pg.mkBrush((220, 20, 60) if up else (34, 139, 34))
                    p.setPen(pen)
                    p.drawLine(QtCore.QPointF(t, min_), QtCore.QPointF(t, max_))
                    rect = QtCore.QRectF(t - width, open_, width * 2, close_ - open_ if close_ != open_ else 0.0001)
                    p.setBrush(brush)
                    p.drawRect(rect)
                p.end()

            def paint(self, painter, option, widget):
                painter.drawPicture(0, 0, self.picture)

            def boundingRect(self):
                return QtCore.QRectF(self.picture.boundingRect())

        self._DateAxisItem = DateAxisItem
        self._CandlestickItem = CandlestickItem
        axis = DateAxisItem(self, orientation="bottom")
        self._plot_widget = pg.PlotWidget(axisItems={"bottom": axis})
        self._plot = self._plot_widget.getPlotItem()
        self._plot.showGrid(x=True, y=True, alpha=0.25)
        self._plot.addLegend(offset=(10, 10))
        self._plot.setMouseEnabled(x=True, y=True)
        self._plot.hideButtons()
        view_box = self._plot.getViewBox()
        mouse_mode_owner = getattr(pg.ViewBox, "MouseMode", pg.ViewBox)
        pan_mode = getattr(mouse_mode_owner, "PanMode", None)
        if pan_mode is not None:
            view_box.setMouseMode(pan_mode)
        self._layout.addWidget(self._plot_widget)

    def load_dataset(self, bars: pd.DataFrame, watch_detail: Optional[dict] = None, trades: Optional[pd.DataFrame] = None, notes: Optional[pd.DataFrame] = None) -> None:
        self._all_bars = self._normalize_bars(bars)
        self._watch_detail = watch_detail or {}
        self._trades = trades.copy() if trades is not None else pd.DataFrame()
        self._notes = notes.copy() if notes is not None else pd.DataFrame()
        self.set_date_window()

    def _normalize_bars(self, bars: Optional[pd.DataFrame]) -> pd.DataFrame:
        if bars is None:
            return pd.DataFrame(columns=["trade_date", "open", "high", "low", "close", "volume"])
        df = bars.copy()
        if df.empty:
            return df
        df["trade_date"] = pd.to_datetime(df["trade_date"], errors="coerce").dt.tz_localize(None)
        for col in ["open", "high", "low", "close", "volume"]:
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors="coerce")
        df = df.dropna(subset=["trade_date", "open", "high", "low", "close"]).sort_values("trade_date").reset_index(drop=True)
        return df

    def set_date_window(
        self,
        start_date: Optional[pd.Timestamp | str] = None,
        end_date: Optional[pd.Timestamp | str] = None,
        lookback: Optional[int] = None,
    ) -> None:
        df = self._all_bars.copy()
        if df.empty:
            self._view_bars = df
            self._render(df)
            return
        if end_date is not None and str(end_date) != "":
            end_ts = pd.Timestamp(end_date).tz_localize(None) if pd.Timestamp(end_date).tzinfo else pd.Timestamp(end_date)
            df = df[df["trade_date"] <= end_ts.normalize()]
        if start_date is not None and str(start_date) != "":
            start_ts = pd.Timestamp(start_date).tz_localize(None) if pd.Timestamp(start_date).tzinfo else pd.Timestamp(start_date)
            df = df[df["trade_date"] >= start_ts.normalize()]
        if lookback and len(df) > lookback:
            df = df.tail(int(lookback))
        self._view_bars = df.reset_index(drop=True)
        self._render(self._view_bars)

    def current_window_bounds(self) -> tuple[Optional[pd.Timestamp], Optional[pd.Timestamp]]:
        if self._view_bars is None or self._view_bars.empty:
            return None, None
        return pd.Timestamp(self._view_bars.iloc[0]["trade_date"]), pd.Timestamp(self._view_bars.iloc[-1]["trade_date"])

    def _render(self, bars: pd.DataFrame) -> None:
        if self._plot is None or self._pg is None:
            return
        self._plot.clear()
        if bars is None or bars.empty:
            self._plot.setTitle("暂无K线数据")
            return
        bars = bars.copy().reset_index(drop=True)
        bars["trade_date"] = pd.to_datetime(bars["trade_date"]).dt.tz_localize(None)
        self._date_index = bars["trade_date"].tolist()
        data = []
        for idx, row in bars.iterrows():
            data.append((idx, float(row["open"]), float(row["close"]), float(row["low"]), float(row["high"])))
        candle = self._CandlestickItem(data)
        self._plot.addItem(candle)

        for window in (5, 10, 20):
            if len(bars) >= window:
                ma = bars["close"].rolling(window).mean()
                self._plot.plot(range(len(bars)), ma.to_numpy(), pen=self._pg.mkPen(width=1.3), name=f"MA{window}")

        watch_detail = self._watch_detail or {}
        if watch_detail:
            base_trade_date = watch_detail.get("base_trade_date")
            if pd.notna(base_trade_date):
                base_trade_date = pd.Timestamp(base_trade_date).tz_localize(None)
                matching = bars.index[bars["trade_date"] == base_trade_date].tolist()
                if matching:
                    idx = matching[0]
                    price = float(bars.loc[idx, "close"])
                    scatter = self._pg.ScatterPlotItem([idx], [price], symbol="star", size=16, brush=self._pg.mkBrush(30, 144, 255), pen=self._pg.mkPen('w'))
                    self._plot.addItem(scatter)

        if self._trades is not None and not self._trades.empty:
            xs, ys, brushes, symbols = [], [], [], []
            trades = self._trades.copy()
            trades["trade_date"] = pd.to_datetime(trades["trade_date"], errors="coerce").dt.tz_localize(None)
            min_date = pd.Timestamp(bars.iloc[0]["trade_date"])
            max_date = pd.Timestamp(bars.iloc[-1]["trade_date"])
            trades = trades[(trades["trade_date"] >= min_date) & (trades["trade_date"] <= max_date)]
            for row in trades.itertuples(index=False):
                trade_date = pd.Timestamp(getattr(row, "trade_date"))
                nearest = bars.index[bars["trade_date"] <= trade_date].tolist()
                if not nearest:
                    continue
                idx = nearest[-1]
                xs.append(idx)
                ys.append(float(getattr(row, "price")))
                is_buy = str(getattr(row, "trade_type")).lower() == "buy"
                brushes.append(self._pg.mkBrush(255, 215, 0) if is_buy else self._pg.mkBrush(128, 0, 128))
                symbols.append("t1" if is_buy else "t")
            if xs:
                scatter = self._pg.ScatterPlotItem(xs, ys, symbol=symbols, size=14, brush=brushes, pen=self._pg.mkPen('k'))
                self._plot.addItem(scatter)

        if self._notes is not None and not self._notes.empty:
            note_dates = pd.to_datetime(self._notes["created_at"], errors="coerce").dt.tz_localize(None)
            min_date = pd.Timestamp(bars.iloc[0]["trade_date"])
            max_date = pd.Timestamp(bars.iloc[-1]["trade_date"])
            xs, ys = [], []
            for ts in note_dates.dropna():
                ts = pd.Timestamp(ts)
                if ts.normalize() < min_date or ts.normalize() > max_date:
                    continue
                nearest = bars.index[bars["trade_date"] <= ts.normalize()].tolist()
                if not nearest:
                    continue
                idx = nearest[-1]
                xs.append(idx)
                ys.append(float(bars.loc[idx, "high"]) * 1.01)
            if xs:
                scatter = self._pg.ScatterPlotItem(xs, ys, symbol="o", size=10, brush=self._pg.mkBrush(255, 140, 0), pen=self._pg.mkPen('k'))
                self._plot.addItem(scatter)

        self._plot.setTitle(f"{safe_text(watch_detail.get('symbol') if watch_detail else '')} K线")
        self._plot.setLabel("left", "Price")
        self._plot.setLabel("bottom", "Date")
        self._plot.enableAutoRange()
        self._plot.setXRange(-1, len(bars), padding=0.02)


class KlineWindow(QtWidgets.QDialog):
    def __init__(self, service: ObserveService, parent: Optional[QtWidgets.QWidget] = None) -> None:
        super().__init__(parent)
        self.service = service
        self.current_watch_id: Optional[str] = None
        self.current_detail: Optional[dict] = None
        self.setWindowTitle("K线分析")
        self.resize(1400, 900)

        layout = QtWidgets.QVBoxLayout(self)
        header = QtWidgets.QHBoxLayout()
        self.title_label = QtWidgets.QLabel("未选择股票")
        self.title_label.setStyleSheet("font-size: 16px; font-weight: 600;")
        header.addWidget(self.title_label)
        header.addStretch(1)
        layout.addLayout(header)

        toolbar = QtWidgets.QHBoxLayout()
        self.start_edit = QtWidgets.QDateEdit()
        self.start_edit.setCalendarPopup(True)
        self.start_edit.setDisplayFormat("yyyy-MM-dd")
        self.end_edit = QtWidgets.QDateEdit()
        self.end_edit.setCalendarPopup(True)
        self.end_edit.setDisplayFormat("yyyy-MM-dd")
        self.apply_btn = QtWidgets.QPushButton("应用窗口")
        self.last60_btn = QtWidgets.QPushButton("近60")
        self.last120_btn = QtWidgets.QPushButton("近120")
        self.last240_btn = QtWidgets.QPushButton("近240")
        self.all_btn = QtWidgets.QPushButton("全部")
        toolbar.addWidget(QtWidgets.QLabel("开始"))
        toolbar.addWidget(self.start_edit)
        toolbar.addWidget(QtWidgets.QLabel("结束"))
        toolbar.addWidget(self.end_edit)
        toolbar.addWidget(self.apply_btn)
        toolbar.addSpacing(16)
        toolbar.addWidget(self.last60_btn)
        toolbar.addWidget(self.last120_btn)
        toolbar.addWidget(self.last240_btn)
        toolbar.addWidget(self.all_btn)
        toolbar.addStretch(1)
        layout.addLayout(toolbar)

        self.help_label = QtWidgets.QLabel("滚轮缩放，按住左键拖拽平移；可通过开始/结束日期指定分析时间窗口。")
        self.help_label.setStyleSheet("color: #666;")
        layout.addWidget(self.help_label)

        self.kline = KlineWidget()
        layout.addWidget(self.kline, stretch=1)

        self.apply_btn.clicked.connect(self.apply_manual_window)
        self.last60_btn.clicked.connect(lambda: self._apply_lookback(60))
        self.last120_btn.clicked.connect(lambda: self._apply_lookback(120))
        self.last240_btn.clicked.connect(lambda: self._apply_lookback(240))
        self.all_btn.clicked.connect(self._apply_all)

    def load_watch_item(self, watch_item_id: Optional[str]) -> None:
        self.current_watch_id = watch_item_id
        if not watch_item_id:
            return
        detail = self.service.get_watch_detail(watch_item_id)
        if not detail:
            return
        bars = self.service.list_daily_bars(detail["symbol"], limit=None)
        trades = self.service.list_trades(watch_item_id)
        notes = self.service.list_notes(watch_item_id)
        self.current_detail = detail
        self.title_label.setText(f"{safe_text(detail['symbol'])} {safe_text(detail['name'])}")
        self.kline.load_dataset(bars, detail, trades, notes)
        if not bars.empty:
            min_ts = pd.Timestamp(bars.iloc[0]["trade_date"])
            max_ts = pd.Timestamp(bars.iloc[-1]["trade_date"])
            qmin = QtCore.QDate(min_ts.year, min_ts.month, min_ts.day)
            qmax = QtCore.QDate(max_ts.year, max_ts.month, max_ts.day)
            for edit in (self.start_edit, self.end_edit):
                edit.setMinimumDate(qmin)
                edit.setMaximumDate(qmax)
            self._apply_lookback(240 if len(bars) > 240 else len(bars))

    def _set_edit_range_from_widget(self) -> None:
        start_ts, end_ts = self.kline.current_window_bounds()
        if start_ts is not None:
            self.start_edit.setDate(QtCore.QDate(start_ts.year, start_ts.month, start_ts.day))
        if end_ts is not None:
            self.end_edit.setDate(QtCore.QDate(end_ts.year, end_ts.month, end_ts.day))

    def _apply_lookback(self, bars: int) -> None:
        self.kline.set_date_window(lookback=bars)
        self._set_edit_range_from_widget()

    def _apply_all(self) -> None:
        self.kline.set_date_window()
        self._set_edit_range_from_widget()

    def apply_manual_window(self) -> None:
        start = self.start_edit.date()
        end = self.end_edit.date()
        start_ts = pd.Timestamp(start.year(), start.month(), start.day())
        end_ts = pd.Timestamp(end.year(), end.month(), end.day())
        if start_ts > end_ts:
            QtWidgets.QMessageBox.warning(self, "时间窗口无效", "开始日期不能晚于结束日期。")
            return
        self.kline.set_date_window(start_date=start_ts, end_date=end_ts)
        self._set_edit_range_from_widget()


class BatchImportDialog(QtWidgets.QDialog):
    def __init__(self, topics: pd.DataFrame, parent: Optional[QtWidgets.QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("导入股票批次")
        layout = QtWidgets.QFormLayout(self)
        self.file_edit = QtWidgets.QLineEdit()
        browse_btn = QtWidgets.QPushButton("选择文件")
        browse_btn.clicked.connect(self._choose_file)
        file_layout = QtWidgets.QHBoxLayout()
        file_layout.addWidget(self.file_edit)
        file_layout.addWidget(browse_btn)
        self.batch_name_edit = QtWidgets.QLineEdit()
        self.desc_edit = QtWidgets.QPlainTextEdit()
        self.topic_combo = QtWidgets.QComboBox()
        self.topic_combo.addItem("", None)
        for row in topics.itertuples(index=False):
            self.topic_combo.addItem(getattr(row, "name"), getattr(row, "id"))
        layout.addRow("文件", file_layout)
        layout.addRow("批次名", self.batch_name_edit)
        layout.addRow("专题", self.topic_combo)
        layout.addRow("说明", self.desc_edit)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok | QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)

    def _choose_file(self) -> None:
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "选择股票文件", "", "Data Files (*.csv *.xlsx *.xls *.txt);;All Files (*)")
        if path:
            self.file_edit.setText(path)
            if not self.batch_name_edit.text():
                self.batch_name_edit.setText(Path(path).stem)

    def values(self) -> dict:
        return {
            "file_path": self.file_edit.text().strip(),
            "batch_name": self.batch_name_edit.text().strip(),
            "description": self.desc_edit.toPlainText().strip(),
            "topic_id": self.topic_combo.currentData(),
        }


class TopicDialog(QtWidgets.QDialog):
    def __init__(self, parent: Optional[QtWidgets.QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("新建专题")
        layout = QtWidgets.QFormLayout(self)
        self.name_edit = QtWidgets.QLineEdit()
        self.desc_edit = QtWidgets.QPlainTextEdit()
        layout.addRow("专题名", self.name_edit)
        layout.addRow("描述", self.desc_edit)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok | QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)

    def values(self) -> dict:
        return {"name": self.name_edit.text().strip(), "description": self.desc_edit.toPlainText().strip()}


class TradeDialog(QtWidgets.QDialog):
    def __init__(self, parent: Optional[QtWidgets.QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("记录交易")
        layout = QtWidgets.QFormLayout(self)
        self.type_combo = QtWidgets.QComboBox()
        self.type_combo.addItems(["buy", "sell"])
        self.date_edit = QtWidgets.QDateEdit(QtCore.QDate.currentDate())
        self.date_edit.setCalendarPopup(True)
        self.price_spin = QtWidgets.QDoubleSpinBox()
        self.price_spin.setRange(0, 100000)
        self.price_spin.setDecimals(3)
        self.quantity_spin = QtWidgets.QDoubleSpinBox()
        self.quantity_spin.setRange(0, 1_000_000_000)
        self.quantity_spin.setDecimals(0)
        self.fee_spin = QtWidgets.QDoubleSpinBox()
        self.fee_spin.setRange(0, 100000)
        self.fee_spin.setDecimals(2)
        self.note_edit = QtWidgets.QLineEdit()
        layout.addRow("类型", self.type_combo)
        layout.addRow("日期", self.date_edit)
        layout.addRow("价格", self.price_spin)
        layout.addRow("数量", self.quantity_spin)
        layout.addRow("费用", self.fee_spin)
        layout.addRow("备注", self.note_edit)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok | QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)

    def values(self) -> dict:
        qdate = self.date_edit.date()
        dt = pd.Timestamp(qdate.year(), qdate.month(), qdate.day())
        return {
            "trade_type": self.type_combo.currentText(),
            "trade_date": dt,
            "price": self.price_spin.value(),
            "quantity": self.quantity_spin.value(),
            "fee": self.fee_spin.value(),
            "note": self.note_edit.text().strip(),
        }


class NoteDialog(QtWidgets.QDialog):
    def __init__(self, parent: Optional[QtWidgets.QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("新增笔记")
        layout = QtWidgets.QFormLayout(self)
        self.type_combo = QtWidgets.QComboBox()
        self.type_combo.addItems(["analysis", "watch", "risk", "review", "other"])
        self.title_edit = QtWidgets.QLineEdit()
        self.content_edit = QtWidgets.QPlainTextEdit()
        layout.addRow("类型", self.type_combo)
        layout.addRow("标题", self.title_edit)
        layout.addRow("内容", self.content_edit)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok | QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)

    def values(self) -> dict:
        return {
            "note_type": self.type_combo.currentText(),
            "title": self.title_edit.text().strip(),
            "content": self.content_edit.toPlainText().strip(),
        }




class StatsReportDialog(QtWidgets.QDialog):
    def __init__(self, title: str, report_text: str, parent: Optional[QtWidgets.QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(1080, 760)
        layout = QtWidgets.QVBoxLayout(self)
        self.report_edit = QtWidgets.QPlainTextEdit()
        self.report_edit.setReadOnly(True)
        self.report_edit.setLineWrapMode(QtWidgets.QPlainTextEdit.LineWrapMode.NoWrap)
        self.report_edit.setPlainText(report_text)
        layout.addWidget(self.report_edit, stretch=1)
        btn_bar = QtWidgets.QHBoxLayout()
        self.copy_btn = QtWidgets.QPushButton("复制到剪贴板")
        self.close_btn = QtWidgets.QPushButton("关闭")
        btn_bar.addStretch(1)
        btn_bar.addWidget(self.copy_btn)
        btn_bar.addWidget(self.close_btn)
        layout.addLayout(btn_bar)
        self.copy_btn.clicked.connect(self.copy_text)
        self.close_btn.clicked.connect(self.accept)

    def copy_text(self) -> None:
        app = QtWidgets.QApplication.instance()
        if app is None:
            return
        app.clipboard().setText(self.report_edit.toPlainText())

class StockDetailPanel(QtWidgets.QWidget):
    def __init__(self, service: ObserveService, parent: Optional[QtWidgets.QWidget] = None) -> None:
        super().__init__(parent)
        self.service = service
        self.current_watch_id: Optional[str] = None
        self.kline_window: Optional[KlineWindow] = None
        layout = QtWidgets.QVBoxLayout(self)

        header_layout = QtWidgets.QHBoxLayout()
        self.header = QtWidgets.QLabel("未选择股票")
        self.header.setStyleSheet("font-size: 16px; font-weight: 600;")
        self.popout_btn = QtWidgets.QPushButton("弹出大图K线")
        self.popout_btn.clicked.connect(self.open_kline_window)
        header_layout.addWidget(self.header)
        header_layout.addStretch(1)
        header_layout.addWidget(self.popout_btn)
        layout.addLayout(header_layout)

        info_grid = QtWidgets.QGridLayout()
        self.info_labels = {}
        fields = ["symbol", "name", "status", "watch_level", "topic_name", "added_at", "base_price", "latest_price", "pct_change_since_add", "max_gain_since_add", "max_drawdown_since_add", "days_watched"]
        for idx, field in enumerate(fields):
            label = QtWidgets.QLabel(field)
            value = QtWidgets.QLabel("")
            value.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
            info_grid.addWidget(label, idx // 2, (idx % 2) * 2)
            info_grid.addWidget(value, idx // 2, (idx % 2) * 2 + 1)
            self.info_labels[field] = value
        layout.addLayout(info_grid)

        event_group = QtWidgets.QGroupBox("事件摘要")
        event_layout = QtWidgets.QFormLayout(event_group)
        self.event_status_label = QtWidgets.QLabel("-")
        self.event_status_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.current_structure_label = QtWidgets.QLabel("-")
        self.current_structure_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.current_structure_label.setStyleSheet("font-weight: 600;")
        self.recent_event_label = QtWidgets.QLabel("-")
        self.recent_event_label.setWordWrap(True)
        self.recent_event_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.recent_atomic_label = QtWidgets.QLabel("-")
        self.recent_atomic_label.setWordWrap(True)
        self.recent_atomic_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        event_layout.addRow("状态", self.event_status_label)
        event_layout.addRow("当前结构", self.current_structure_label)
        event_layout.addRow("最近结构事件", self.recent_event_label)
        event_layout.addRow("最近原子事件", self.recent_atomic_label)
        layout.addWidget(event_group)

        narrative_event_group = QtWidgets.QGroupBox("当前叙事")
        narrative_event_layout = QtWidgets.QFormLayout(narrative_event_group)
        self.narrative_status_label = QtWidgets.QLabel("-")
        self.narrative_status_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.narrative_label = QtWidgets.QLabel("-")
        self.narrative_label.setStyleSheet("font-weight: 600;")
        self.narrative_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.narrative_phase_label = QtWidgets.QLabel("-")
        self.narrative_phase_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.narrative_score_label = QtWidgets.QLabel("-")
        self.narrative_score_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.narrative_title_label = QtWidgets.QLabel("-")
        self.narrative_title_label.setWordWrap(True)
        self.narrative_title_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.narrative_source_label = QtWidgets.QLabel("-")
        self.narrative_source_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.narrative_summary_label = QtWidgets.QLabel("-")
        self.narrative_summary_label.setWordWrap(True)
        self.narrative_summary_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.narrative_evidence = QtWidgets.QPlainTextEdit()
        self.narrative_evidence.setReadOnly(True)
        self.narrative_evidence.setMaximumHeight(80)
        self.narrative_risks = QtWidgets.QPlainTextEdit()
        self.narrative_risks.setReadOnly(True)
        self.narrative_risks.setMaximumHeight(70)
        self.narrative_next_focus = QtWidgets.QPlainTextEdit()
        self.narrative_next_focus.setReadOnly(True)
        self.narrative_next_focus.setMaximumHeight(70)
        narrative_event_layout.addRow("状态", self.narrative_status_label)
        narrative_event_layout.addRow("正式叙事", self.narrative_label)
        narrative_event_layout.addRow("阶段", self.narrative_phase_label)
        narrative_event_layout.addRow("强度/置信度", self.narrative_score_label)
        narrative_event_layout.addRow("标题", self.narrative_title_label)
        narrative_event_layout.addRow("来源", self.narrative_source_label)
        narrative_event_layout.addRow("摘要", self.narrative_summary_label)
        narrative_event_layout.addRow("证据", self.narrative_evidence)
        narrative_event_layout.addRow("风险", self.narrative_risks)
        narrative_event_layout.addRow("关注点", self.narrative_next_focus)
        layout.addWidget(narrative_event_group)

        action_group = QtWidgets.QGroupBox("操作建议")
        action_layout = QtWidgets.QFormLayout(action_group)
        self.action_status_label = QtWidgets.QLabel("-")
        self.action_status_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.action_label = QtWidgets.QLabel("-")
        self.action_label.setStyleSheet("font-weight: 600;")
        self.action_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.action_score_label = QtWidgets.QLabel("-")
        self.action_score_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.action_title_label = QtWidgets.QLabel("-")
        self.action_title_label.setWordWrap(True)
        self.action_title_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.action_source_label = QtWidgets.QLabel("-")
        self.action_source_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.action_summary_label = QtWidgets.QLabel("-")
        self.action_summary_label.setWordWrap(True)
        self.action_summary_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.action_reasons = QtWidgets.QPlainTextEdit()
        self.action_reasons.setReadOnly(True)
        self.action_reasons.setMaximumHeight(70)
        self.action_risks = QtWidgets.QPlainTextEdit()
        self.action_risks.setReadOnly(True)
        self.action_risks.setMaximumHeight(70)
        self.action_triggers = QtWidgets.QPlainTextEdit()
        self.action_triggers.setReadOnly(True)
        self.action_triggers.setMaximumHeight(70)
        action_layout.addRow("状态", self.action_status_label)
        action_layout.addRow("当前建议", self.action_label)
        action_layout.addRow("强度/置信度", self.action_score_label)
        action_layout.addRow("标题", self.action_title_label)
        action_layout.addRow("来源", self.action_source_label)
        action_layout.addRow("摘要", self.action_summary_label)
        action_layout.addRow("理由", self.action_reasons)
        action_layout.addRow("风险", self.action_risks)
        action_layout.addRow("触发点", self.action_triggers)
        layout.addWidget(action_group)

        narrative_group = QtWidgets.QGroupBox("叙事候选")
        narrative_layout = QtWidgets.QFormLayout(narrative_group)
        self.candidate_status_label = QtWidgets.QLabel("-")
        self.candidate_status_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.narrative_candidate_label = QtWidgets.QLabel("-")
        self.narrative_candidate_label.setStyleSheet("font-weight: 600;")
        self.narrative_candidate_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.narrative_candidate_phase_label = QtWidgets.QLabel("-")
        self.narrative_candidate_phase_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.narrative_candidate_score_label = QtWidgets.QLabel("-")
        self.narrative_candidate_score_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.narrative_candidate_summary_label = QtWidgets.QLabel("-")
        self.narrative_candidate_summary_label.setWordWrap(True)
        self.narrative_candidate_summary_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.narrative_candidate_items = QtWidgets.QPlainTextEdit()
        self.narrative_candidate_items.setReadOnly(True)
        self.narrative_candidate_items.setMaximumHeight(120)
        narrative_layout.addRow("状态", self.candidate_status_label)
        narrative_layout.addRow("当前候选", self.narrative_candidate_label)
        narrative_layout.addRow("阶段", self.narrative_candidate_phase_label)
        narrative_layout.addRow("强度/置信度", self.narrative_candidate_score_label)
        narrative_layout.addRow("摘要", self.narrative_candidate_summary_label)
        narrative_layout.addRow("最近候选", self.narrative_candidate_items)
        layout.addWidget(narrative_group)

        preview_bar = QtWidgets.QHBoxLayout()
        self.preview_hint = QtWidgets.QLabel("预览默认显示最近窗口；更完整分析请点“弹出大图K线”。")
        self.preview_hint.setStyleSheet("color: #666;")
        self.preview_120_btn = QtWidgets.QPushButton("近120")
        self.preview_240_btn = QtWidgets.QPushButton("近240")
        self.preview_all_btn = QtWidgets.QPushButton("全部")
        self.preview_120_btn.clicked.connect(lambda: self._set_inline_window(120))
        self.preview_240_btn.clicked.connect(lambda: self._set_inline_window(240))
        self.preview_all_btn.clicked.connect(lambda: self._set_inline_window(None))
        preview_bar.addWidget(self.preview_hint)
        preview_bar.addStretch(1)
        preview_bar.addWidget(self.preview_120_btn)
        preview_bar.addWidget(self.preview_240_btn)
        preview_bar.addWidget(self.preview_all_btn)
        layout.addLayout(preview_bar)

        self.kline = KlineWidget()
        self.kline.setMinimumHeight(280)
        layout.addWidget(self.kline, stretch=4)

        lower = QtWidgets.QTabWidget()
        self.trade_table = QtWidgets.QTableWidget()
        self.note_table = QtWidgets.QTableWidget()
        self.attachment_table = QtWidgets.QTableWidget()
        self.timeline_table = QtWidgets.QTableWidget()
        for name, table in [("交易", self.trade_table), ("笔记", self.note_table), ("附件", self.attachment_table), ("时间线", self.timeline_table)]:
            table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
            table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
            table.horizontalHeader().setStretchLastSection(True)
            lower.addTab(table, name)
        layout.addWidget(lower, stretch=3)

    def _set_inline_window(self, lookback: Optional[int]) -> None:
        if lookback is None:
            self.kline.set_date_window()
        else:
            self.kline.set_date_window(lookback=lookback)

    def open_kline_window(self) -> None:
        if not self.current_watch_id:
            QtWidgets.QMessageBox.information(self, "未选择股票", "请先选择一个观察股票。")
            return
        if self.kline_window is None:
            self.kline_window = KlineWindow(self.service, self)
        self.kline_window.load_watch_item(self.current_watch_id)
        self.kline_window.show()
        self.kline_window.raise_()
        self.kline_window.activateWindow()

    def load_watch_item(self, watch_item_id: Optional[str]) -> None:
        self.current_watch_id = watch_item_id
        if not watch_item_id:
            self.header.setText("未选择股票")
            for value in self.info_labels.values():
                value.setText("")
            self.event_status_label.setText("-")
            self.current_structure_label.setText("-")
            self.recent_event_label.setText("-")
            self.recent_atomic_label.setText("-")
            self.narrative_status_label.setText("-")
            self.narrative_label.setText("-")
            self.narrative_phase_label.setText("-")
            self.narrative_score_label.setText("-")
            self.narrative_title_label.setText("-")
            self.narrative_source_label.setText("-")
            self.narrative_summary_label.setText("-")
            self.narrative_evidence.setPlainText("")
            self.narrative_risks.setPlainText("")
            self.narrative_next_focus.setPlainText("")
            self.candidate_status_label.setText("-")
            self.narrative_candidate_label.setText("-")
            self.narrative_candidate_phase_label.setText("-")
            self.narrative_candidate_score_label.setText("-")
            self.narrative_candidate_summary_label.setText("-")
            self.narrative_candidate_items.setPlainText("")
            self.action_status_label.setText("-")
            self.action_label.setText("-")
            self.action_score_label.setText("-")
            self.action_title_label.setText("-")
            self.action_source_label.setText("-")
            self.action_summary_label.setText("-")
            self.action_reasons.setPlainText("")
            self.action_risks.setPlainText("")
            self.action_triggers.setPlainText("")
            return
        detail = self.service.get_watch_detail(watch_item_id)
        if not detail:
            return
        self.header.setText(f"{safe_text(detail['symbol'])} {safe_text(detail['name'])}")
        for field, label in self.info_labels.items():
            val = detail.get(field)
            if field in {"pct_change_since_add", "max_gain_since_add", "max_drawdown_since_add"} and val not in {None, ""} and not pd.isna(val):
                label.setText(f"{float(val):.2f}%")
            elif field in {"base_price", "latest_price"} and val not in {None, ""} and not pd.isna(val):
                label.setText(f"{float(val):.3f}")
            else:
                label.setText(safe_text(val))
        event_status = str(detail.get("event_status") or "missing")
        self.event_status_label.setText("已扫描" if event_status == "ready" else "未扫描（请先运行 observe-scan-events）")
        self.current_structure_label.setText(safe_text(detail.get("current_structure")) or ("未扫描" if event_status != "ready" else "-"))
        self.recent_event_label.setText(safe_text(detail.get("recent_event_summary")) or ("请先运行 observe-scan-events --symbol %s" % safe_text(detail.get("symbol")) if event_status != "ready" else "-"))
        self.recent_atomic_label.setText(safe_text(detail.get("recent_atomic_summary")) or "-")
        narrative_status = str(detail.get("narrative_status") or "missing")
        self.narrative_status_label.setText("已生成" if narrative_status == "ready" else "未生成（请先运行 observe-analyze-narrative）")
        self.narrative_label.setText(safe_text(detail.get("top_narrative_label")) or "-")
        self.narrative_phase_label.setText(safe_text(detail.get("narrative_phase")) or "-")
        n_strength = detail.get("narrative_strength")
        n_confidence = detail.get("narrative_confidence")
        if n_strength not in {None, ""} and not pd.isna(n_strength) and n_confidence not in {None, ""} and not pd.isna(n_confidence):
            self.narrative_score_label.setText(f"{float(n_strength):.2f} / {float(n_confidence):.2f}")
        else:
            self.narrative_score_label.setText("-")
        self.narrative_title_label.setText(safe_text(detail.get("narrative_title")) or ("未生成正式叙事" if narrative_status != "ready" else safe_text(detail.get("top_narrative_label")) or "-"))
        self.narrative_source_label.setText(safe_text(detail.get("source_llm_model")) or ("-" if narrative_status == "ready" else "请先运行 observe-analyze-narrative"))
        self.narrative_summary_label.setText(safe_text(detail.get("narrative_summary")) or ("请先运行 observe-analyze-narrative --symbol %s" % safe_text(detail.get("symbol")) if narrative_status != "ready" else "-"))
        self.narrative_evidence.setPlainText("\n".join([safe_text(x) for x in (detail.get("evidence") or [])]))
        self.narrative_risks.setPlainText("\n".join([safe_text(x) for x in (detail.get("risks") or [])]))
        self.narrative_next_focus.setPlainText("\n".join([safe_text(x) for x in (detail.get("next_focus") or [])]))
        candidate_status = str(detail.get("candidate_status") or "missing")
        self.candidate_status_label.setText("已生成" if candidate_status == "ready" else "未生成（请先运行 observe-scan-narrative）")
        self.narrative_candidate_label.setText(safe_text(detail.get("top_candidate_label")) or ("未生成候选叙事" if candidate_status != "ready" else "-"))
        self.narrative_candidate_phase_label.setText(safe_text(detail.get("candidate_phase")) or safe_text(detail.get("top_candidate_phase")) or "-")
        strength = detail.get("candidate_strength")
        confidence = detail.get("candidate_confidence")
        if strength not in {None, ""} and not pd.isna(strength) and confidence not in {None, ""} and not pd.isna(confidence):
            self.narrative_candidate_score_label.setText(f"{float(strength):.2f} / {float(confidence):.2f}")
        else:
            self.narrative_candidate_score_label.setText("-")
        self.narrative_candidate_summary_label.setText(safe_text(detail.get("candidate_summary")) or ("请先运行 observe-scan-narrative --symbol %s" % safe_text(detail.get("symbol")) if candidate_status != "ready" else "-"))
        items = detail.get("candidate_items") or []
        item_lines = []
        for item in items[:3]:
            line = f"{safe_text(item.get('event_date'))} {safe_text(item.get('label'))} | {safe_text(item.get('summary'))}"
            item_lines.append(line.strip())
        self.narrative_candidate_items.setPlainText("\n".join(item_lines))

        bars = self.service.list_daily_bars(detail["symbol"], limit=None)
        trades = self.service.list_trades(watch_item_id)
        notes = self.service.list_notes(watch_item_id)
        attachments = self.service.list_attachments(watch_item_id)
        timeline = self.service.get_watch_item_timeline(watch_item_id)
        self.kline.load_dataset(bars, detail, trades, notes)
        history_limit = int(self.service.observe_settings.get("kline_history_limit", 240))
        self.kline.set_date_window(lookback=history_limit)
        self._fill_table(self.trade_table, trades)
        self._fill_table(self.note_table, notes)
        self._fill_table(self.attachment_table, attachments)
        self._fill_table(self.timeline_table, timeline)
        if self.kline_window is not None and self.kline_window.isVisible():
            self.kline_window.load_watch_item(watch_item_id)

    def _fill_table(self, table: QtWidgets.QTableWidget, df: pd.DataFrame) -> None:
        df = df.copy() if df is not None else pd.DataFrame()
        if df.empty:
            table.clear()
            table.setRowCount(0)
            table.setColumnCount(0)
            return
        visible_cols = list(df.columns)
        table.clear()
        table.setRowCount(len(df))
        table.setColumnCount(len(visible_cols))
        table.setHorizontalHeaderLabels(visible_cols)
        for row_idx, (_, row) in enumerate(df.iterrows()):
            for col_idx, col in enumerate(visible_cols):
                table.setItem(row_idx, col_idx, QtWidgets.QTableWidgetItem(safe_text(row[col])))
        table.resizeColumnsToContents()


class ImportBatchPage(QtWidgets.QWidget):
    watch_item_opened = QtCore.pyqtSignal(str)

    def __init__(self, service: ObserveService, parent: Optional[QtWidgets.QWidget] = None) -> None:
        super().__init__(parent)
        self.service = service
        self.current_batch_id: Optional[str] = None
        self.current_batch_item_id: Optional[str] = None

        main_layout = QtWidgets.QVBoxLayout(self)
        toolbar = QtWidgets.QHBoxLayout()
        self.import_btn = QtWidgets.QPushButton("导入批次")
        self.refresh_btn = QtWidgets.QPushButton("刷新")
        toolbar.addWidget(self.import_btn)
        toolbar.addWidget(self.refresh_btn)
        toolbar.addStretch(1)
        main_layout.addLayout(toolbar)

        splitter = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
        main_layout.addWidget(splitter, stretch=1)

        left = QtWidgets.QWidget()
        left_layout = QtWidgets.QVBoxLayout(left)
        left_layout.addWidget(QtWidgets.QLabel("导入批次"))
        self.batch_table = QtWidgets.QTableWidget()
        self.batch_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.batch_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        left_layout.addWidget(self.batch_table)
        splitter.addWidget(left)

        mid = QtWidgets.QWidget()
        mid_layout = QtWidgets.QVBoxLayout(mid)
        mid_layout.addWidget(QtWidgets.QLabel("批次股票"))
        self.item_table = QtWidgets.QTableWidget()
        self.item_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.item_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        mid_layout.addWidget(self.item_table)
        splitter.addWidget(mid)

        right = QtWidgets.QWidget()
        right_layout = QtWidgets.QVBoxLayout(right)
        form = QtWidgets.QFormLayout()
        self.symbol_label = QtWidgets.QLabel("-")
        self.name_label = QtWidgets.QLabel("-")
        self.status_label = QtWidgets.QLabel("未分析")
        self.topic_combo = QtWidgets.QComboBox()
        self.reason_edit = QtWidgets.QPlainTextEdit()
        self.confidence_spin = QtWidgets.QDoubleSpinBox()
        self.confidence_spin.setRange(0, 100)
        self.confidence_spin.setDecimals(1)
        self.priority_spin = QtWidgets.QDoubleSpinBox()
        self.priority_spin.setRange(0, 100)
        self.priority_spin.setDecimals(1)
        form.addRow("代码", self.symbol_label)
        form.addRow("名称", self.name_label)
        form.addRow("当前结论", self.status_label)
        form.addRow("专题", self.topic_combo)
        form.addRow("信心(0-100)", self.confidence_spin)
        form.addRow("优先级(0-100)", self.priority_spin)
        form.addRow("分析理由", self.reason_edit)
        right_layout.addLayout(form)

        btn_layout = QtWidgets.QHBoxLayout()
        self.reject_btn = QtWidgets.QPushButton("不观察")
        self.normal_btn = QtWidgets.QPushButton("普通观察")
        self.key_btn = QtWidgets.QPushButton("重点观察")
        self.open_watch_btn = QtWidgets.QPushButton("打开观察详情")
        btn_layout.addWidget(self.reject_btn)
        btn_layout.addWidget(self.normal_btn)
        btn_layout.addWidget(self.key_btn)
        btn_layout.addWidget(self.open_watch_btn)
        right_layout.addLayout(btn_layout)

        self.preview_detail = StockDetailPanel(service)
        right_layout.addWidget(self.preview_detail, stretch=1)
        splitter.addWidget(right)
        splitter.setSizes([280, 420, 700])

        self.import_btn.clicked.connect(self.import_batch)
        self.refresh_btn.clicked.connect(self.refresh)
        self.batch_table.itemSelectionChanged.connect(self._on_batch_selected)
        self.item_table.itemSelectionChanged.connect(self._on_item_selected)
        self.reject_btn.clicked.connect(lambda: self.save_decision("rejected"))
        self.normal_btn.clicked.connect(lambda: self.save_decision("watch_normal"))
        self.key_btn.clicked.connect(lambda: self.save_decision("watch_key"))
        self.open_watch_btn.clicked.connect(self._emit_open_watch)
        self.refresh()

    def refresh_topics(self) -> None:
        topics = self.service.list_topics()
        current_id = self.topic_combo.currentData()
        self.topic_combo.clear()
        self.topic_combo.addItem("", None)
        for row in topics.itertuples(index=False):
            self.topic_combo.addItem(getattr(row, "name"), getattr(row, "id"))
        idx = self.topic_combo.findData(current_id)
        if idx >= 0:
            self.topic_combo.setCurrentIndex(idx)

    def refresh(self) -> None:
        self.refresh_topics()
        batches = self.service.list_import_batches()
        self._fill_table(self.batch_table, batches)
        self.batch_df = batches
        if not batches.empty:
            self.batch_table.selectRow(0)

    def import_batch(self) -> None:
        dlg = BatchImportDialog(self.service.list_topics(), self)
        if dlg.exec() != QtWidgets.QDialog.DialogCode.Accepted:
            return
        vals = dlg.values()
        if not vals["file_path"]:
            QtWidgets.QMessageBox.warning(self, "缺少文件", "请选择要导入的文件。")
            return
        try:
            batch_id = self.service.import_batch_from_file(vals["file_path"], batch_name=vals["batch_name"] or None, topic_id=vals["topic_id"])
            if vals["description"]:
                self.service.db.execute("UPDATE import_batch SET description=?, updated_at=? WHERE id=?", [vals["description"], pd.Timestamp.now().tz_localize(None), batch_id])
        except Exception as exc:
            QtWidgets.QMessageBox.critical(self, "导入失败", str(exc))
            return
        self.refresh()

    def _on_batch_selected(self) -> None:
        row = self.batch_table.currentRow()
        if row < 0 or getattr(self, "batch_df", pd.DataFrame()).empty:
            return
        batch_id = str(self.batch_df.iloc[row]["id"])
        self.current_batch_id = batch_id
        items = self.service.list_batch_items(batch_id)
        self.batch_item_df = items
        self._fill_table(self.item_table, items)
        if not items.empty:
            self.item_table.selectRow(0)

    def _on_item_selected(self) -> None:
        row = self.item_table.currentRow()
        if row < 0 or getattr(self, "batch_item_df", pd.DataFrame()).empty:
            self.current_batch_item_id = None
            return
        detail = self.service.get_batch_item_detail(str(self.batch_item_df.iloc[row]["id"]))
        if not detail:
            return
        self.current_batch_item_id = str(detail["id"])
        self.symbol_label.setText(safe_text(detail["symbol"]))
        self.name_label.setText(safe_text(detail["name"]))
        self.status_label.setText(DECISION_LABELS.get(detail.get("decision_status"), safe_text(detail.get("decision_status"))))
        self.reason_edit.setPlainText(safe_text(detail.get("reason")))
        self.confidence_spin.setValue(float(detail.get("confidence") or 0.0))
        self.priority_spin.setValue(float(detail.get("priority_score") or 0.0))
        self.refresh_topics()
        idx = self.topic_combo.findData(detail.get("topic_id"))
        if idx >= 0:
            self.topic_combo.setCurrentIndex(idx)
        self.preview_detail.load_watch_item(detail.get("watch_item_id"))

    def save_decision(self, decision_status: str) -> None:
        if not self.current_batch_item_id:
            return
        try:
            self.service.save_analysis_decision(
                batch_item_id=self.current_batch_item_id,
                decision_status=decision_status,
                reason=self.reason_edit.toPlainText().strip(),
                topic_id=self.topic_combo.currentData(),
                confidence=self.confidence_spin.value(),
                priority_score=self.priority_spin.value(),
            )
        except Exception as exc:
            QtWidgets.QMessageBox.critical(self, "保存失败", str(exc))
            return
        self._on_batch_selected()
        row = self.item_table.currentRow()
        if row >= 0:
            self.item_table.selectRow(row)
        self._on_item_selected()

    def _emit_open_watch(self) -> None:
        if not self.current_batch_item_id:
            return
        detail = self.service.get_batch_item_detail(self.current_batch_item_id)
        if detail and detail.get("watch_item_id"):
            self.watch_item_opened.emit(str(detail["watch_item_id"]))

    def _fill_table(self, table: QtWidgets.QTableWidget, df: pd.DataFrame) -> None:
        if df is None or df.empty:
            table.clear()
            table.setRowCount(0)
            table.setColumnCount(0)
            return
        visible_cols = [c for c in df.columns if c not in {"raw_source_data"}]
        table.clear()
        table.setRowCount(len(df))
        table.setColumnCount(len(visible_cols))
        table.setHorizontalHeaderLabels(visible_cols)
        for row_idx, (_, row) in enumerate(df.iterrows()):
            for col_idx, col in enumerate(visible_cols):
                text = safe_text(row[col])
                if col == "decision_status":
                    text = DECISION_LABELS.get(row[col], text)
                table.setItem(row_idx, col_idx, QtWidgets.QTableWidgetItem(text))
        table.resizeColumnsToContents()
        table.horizontalHeader().setStretchLastSection(True)


class WatchListPage(QtWidgets.QWidget):
    def __init__(self, service: ObserveService, parent: Optional[QtWidgets.QWidget] = None) -> None:
        super().__init__(parent)
        self.service = service
        self.current_watch_id: Optional[str] = None

        layout = QtWidgets.QVBoxLayout(self)
        toolbar = QtWidgets.QHBoxLayout()
        self.refresh_btn = QtWidgets.QPushButton("刷新")
        self.trade_btn = QtWidgets.QPushButton("记录买卖")
        self.note_btn = QtWidgets.QPushButton("新增笔记")
        self.attach_btn = QtWidgets.QPushButton("导入图片/附件")
        self.archive_btn = QtWidgets.QPushButton("移出观察池")
        self.delete_btn = QtWidgets.QPushButton("永久删除")
        self.report_btn = QtWidgets.QPushButton("统计报告")
        self.include_archived = QtWidgets.QCheckBox("包含归档")
        toolbar.addWidget(self.refresh_btn)
        toolbar.addWidget(self.trade_btn)
        toolbar.addWidget(self.note_btn)
        toolbar.addWidget(self.attach_btn)
        toolbar.addWidget(self.archive_btn)
        toolbar.addWidget(self.delete_btn)
        toolbar.addWidget(self.report_btn)
        toolbar.addWidget(self.include_archived)
        toolbar.addStretch(1)
        layout.addLayout(toolbar)

        self.summary_label = QtWidgets.QLabel("")
        self.summary_label.setWordWrap(True)
        self.summary_label.setStyleSheet("padding: 6px 8px; background: #f5f5f5; border: 1px solid #ddd;")
        layout.addWidget(self.summary_label)

        splitter = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
        self.table = QtWidgets.QTableWidget()
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        splitter.addWidget(self.table)
        self.detail = StockDetailPanel(service)
        splitter.addWidget(self.detail)
        splitter.setSizes([520, 900])
        layout.addWidget(splitter)

        self.refresh_btn.clicked.connect(self.refresh)
        self.include_archived.stateChanged.connect(lambda _: self.refresh())
        self.table.itemSelectionChanged.connect(self._on_selected)
        self.trade_btn.clicked.connect(self.record_trade)
        self.note_btn.clicked.connect(self.add_note)
        self.attach_btn.clicked.connect(self.add_attachment)
        self.archive_btn.clicked.connect(self.archive_current)
        self.delete_btn.clicked.connect(self.delete_current)
        self.report_btn.clicked.connect(self.show_report)
        self.refresh()

    def refresh(self) -> None:
        stats = self.service.get_watch_pool_stats(include_archived=self.include_archived.isChecked(), refresh_metrics=False)
        df = stats.get("df", pd.DataFrame())
        self.df = df
        self._update_summary(stats)
        if df.empty:
            self.table.clear()
            self.table.setRowCount(0)
            self.table.setColumnCount(0)
            self.detail.load_watch_item(None)
            return
        visible_cols = [
            "id", "symbol", "name", "status", "watch_level", "topic_name", "added_at", "pct_change_since_add",
            "max_gain_since_add", "max_drawdown_since_add", "days_watched", "event_status", "candidate_status", "narrative_status", "action_status",
            "current_structure", "recent_event_summary", "narrative_label", "narrative_summary", "action_label", "action_summary", "narrative_candidate_label", "narrative_candidate_summary", "last_trade_at", "last_note_at", "added_reason"
        ]
        self.table.clear()
        self.table.setRowCount(len(df))
        self.table.setColumnCount(len(visible_cols))
        self.table.setHorizontalHeaderLabels(visible_cols)
        for row_idx, (_, row) in enumerate(df.iterrows()):
            for col_idx, col in enumerate(visible_cols):
                value = row[col]
                if col in {"pct_change_since_add", "max_gain_since_add", "max_drawdown_since_add"} and value not in {None, ""} and not pd.isna(value):
                    text = f"{float(value):.2f}%"
                else:
                    text = safe_text(value)
                self.table.setItem(row_idx, col_idx, QtWidgets.QTableWidgetItem(text))
        self.table.resizeColumnsToContents()
        self.table.horizontalHeader().setStretchLastSection(True)
        if len(df) > 0:
            self.table.selectRow(0)

    def _update_summary(self, stats: dict) -> None:
        def fmt_pct(v):
            if v is None or (isinstance(v, float) and pd.isna(v)):
                return "-"
            return f"{float(v):.2f}%"

        text = (
            f"总数: {stats.get('total', 0)}    "
            f"活动: {stats.get('active', 0)}    "
            f"归档: {stats.get('archived', 0)}    "
            f"重点: {stats.get('key_count', 0)}    "
            f"普通: {stats.get('normal_count', 0)}    "
            f"平均涨跌幅: {fmt_pct(stats.get('avg_pct'))}    "
            f"中位数: {fmt_pct(stats.get('median_pct'))}"
        )
        if stats.get("best_symbol"):
            text += f"\n当前涨幅最高: {stats.get('best_symbol')} {stats.get('best_name')} {fmt_pct(stats.get('best_pct'))}"
        if stats.get("best_max_gain_symbol"):
            text += f"    观察后最高涨幅: {stats.get('best_max_gain_symbol')} {stats.get('best_max_gain_name')} {fmt_pct(stats.get('best_max_gain'))}"
        if stats.get("worst_drawdown_symbol"):
            text += f"    最大回撤最差: {stats.get('worst_drawdown_symbol')} {stats.get('worst_drawdown_name')} {fmt_pct(stats.get('worst_drawdown'))}"
        self.summary_label.setText(text)

    def archive_current(self) -> None:
        if not self.current_watch_id:
            QtWidgets.QMessageBox.information(self, "未选择股票", "请先选择一个观察股票。")
            return
        detail = self.service.get_watch_detail(self.current_watch_id) or {}
        name = f"{safe_text(detail.get('symbol'))} {safe_text(detail.get('name'))}".strip()
        reply = QtWidgets.QMessageBox.question(self, "移出观察池", f"确认将 {name or self.current_watch_id} 移出观察池吗？\n该操作会保留交易、笔记和时间线，只是不再显示在活动观察池中。")
        if reply != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        try:
            self.service.archive_watch_item(self.current_watch_id)
        except Exception as exc:
            QtWidgets.QMessageBox.critical(self, "移出失败", str(exc))
            return
        self.current_watch_id = None
        self.refresh()

    def delete_current(self) -> None:
        if not self.current_watch_id:
            QtWidgets.QMessageBox.information(self, "未选择股票", "请先选择一个观察股票。")
            return
        detail = self.service.get_watch_detail(self.current_watch_id) or {}
        name = f"{safe_text(detail.get('symbol'))} {safe_text(detail.get('name'))}".strip()
        reply = QtWidgets.QMessageBox.warning(self, "永久删除", f"确认永久删除 {name or self.current_watch_id} 吗？\n这会删除该观察项关联的交易、笔记、附件和时间线记录，且不可恢复。", QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No, QtWidgets.QMessageBox.StandardButton.No)
        if reply != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        try:
            self.service.delete_watch_item(self.current_watch_id, remove_files=True)
        except Exception as exc:
            QtWidgets.QMessageBox.critical(self, "删除失败", str(exc))
            return
        self.current_watch_id = None
        self.detail.load_watch_item(None)
        self.refresh()

    def show_report(self) -> None:
        report = self.service.build_watch_pool_report(include_archived=self.include_archived.isChecked(), refresh_metrics=False)
        dlg = StatsReportDialog("观察池统计报告", report, self)
        dlg.exec()

    def open_watch_item(self, watch_item_id: str) -> None:
        self.refresh()
        if getattr(self, "df", pd.DataFrame()).empty:
            return
        matches = self.df.index[self.df["id"].astype(str) == str(watch_item_id)].tolist()
        if matches:
            self.table.selectRow(matches[0])

    def _on_selected(self) -> None:
        row = self.table.currentRow()
        if row < 0 or getattr(self, "df", pd.DataFrame()).empty:
            self.current_watch_id = None
            return
        self.current_watch_id = str(self.df.iloc[row]["id"])
        self.detail.load_watch_item(self.current_watch_id)

    def record_trade(self) -> None:
        if not self.current_watch_id:
            return
        dlg = TradeDialog(self)
        if dlg.exec() != QtWidgets.QDialog.DialogCode.Accepted:
            return
        try:
            self.service.record_trade(self.current_watch_id, **dlg.values())
        except Exception as exc:
            QtWidgets.QMessageBox.critical(self, "记录交易失败", str(exc))
            return
        self.detail.load_watch_item(self.current_watch_id)
        self.refresh()

    def add_note(self) -> None:
        if not self.current_watch_id:
            return
        dlg = NoteDialog(self)
        if dlg.exec() != QtWidgets.QDialog.DialogCode.Accepted:
            return
        vals = dlg.values()
        if not vals["content"]:
            return
        try:
            self.service.add_note(self.current_watch_id, **vals)
        except Exception as exc:
            QtWidgets.QMessageBox.critical(self, "新增笔记失败", str(exc))
            return
        self.detail.load_watch_item(self.current_watch_id)
        self.refresh()

    def add_attachment(self) -> None:
        if not self.current_watch_id:
            return
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "选择图片或附件", "", "All Files (*)")
        if not path:
            return
        desc, ok = QtWidgets.QInputDialog.getText(self, "附件说明", "说明")
        if not ok:
            return
        try:
            self.service.add_attachment(self.current_watch_id, Path(path), description=desc)
        except Exception as exc:
            QtWidgets.QMessageBox.critical(self, "导入附件失败", str(exc))
            return
        self.detail.load_watch_item(self.current_watch_id)


class TopicPage(QtWidgets.QWidget):
    topics_changed = QtCore.pyqtSignal()

    def __init__(self, service: ObserveService, parent: Optional[QtWidgets.QWidget] = None) -> None:
        super().__init__(parent)
        self.service = service
        layout = QtWidgets.QVBoxLayout(self)
        toolbar = QtWidgets.QHBoxLayout()
        self.add_btn = QtWidgets.QPushButton("新建专题")
        self.refresh_btn = QtWidgets.QPushButton("刷新")
        toolbar.addWidget(self.add_btn)
        toolbar.addWidget(self.refresh_btn)
        toolbar.addStretch(1)
        layout.addLayout(toolbar)
        self.table = QtWidgets.QTableWidget()
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        layout.addWidget(self.table)
        self.add_btn.clicked.connect(self.add_topic)
        self.refresh_btn.clicked.connect(self.refresh)
        self.refresh()

    def add_topic(self) -> None:
        dlg = TopicDialog(self)
        if dlg.exec() != QtWidgets.QDialog.DialogCode.Accepted:
            return
        vals = dlg.values()
        if not vals["name"]:
            return
        try:
            self.service.create_topic(vals["name"], vals["description"])
        except Exception as exc:
            QtWidgets.QMessageBox.critical(self, "保存专题失败", str(exc))
            return
        self.refresh()
        self.topics_changed.emit()

    def refresh(self) -> None:
        df = self.service.list_topics()
        self.df = df
        if df.empty:
            self.table.clear()
            self.table.setRowCount(0)
            self.table.setColumnCount(0)
            return
        cols = list(df.columns)
        self.table.clear()
        self.table.setRowCount(len(df))
        self.table.setColumnCount(len(cols))
        self.table.setHorizontalHeaderLabels(cols)
        for row_idx, (_, row) in enumerate(df.iterrows()):
            for col_idx, col in enumerate(cols):
                self.table.setItem(row_idx, col_idx, QtWidgets.QTableWidgetItem(safe_text(row[col])))
        self.table.resizeColumnsToContents()
        self.table.horizontalHeader().setStretchLastSection(True)


class TimelinePage(QtWidgets.QWidget):
    def __init__(self, service: ObserveService, parent: Optional[QtWidgets.QWidget] = None) -> None:
        super().__init__(parent)
        self.service = service
        layout = QtWidgets.QVBoxLayout(self)
        toolbar = QtWidgets.QHBoxLayout()
        self.refresh_btn = QtWidgets.QPushButton("刷新")
        toolbar.addWidget(self.refresh_btn)
        toolbar.addStretch(1)
        layout.addLayout(toolbar)
        self.table = QtWidgets.QTableWidget()
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        layout.addWidget(self.table)
        self.refresh_btn.clicked.connect(self.refresh)
        self.refresh()

    def refresh(self) -> None:
        df = self.service.list_global_timeline(limit=500)
        self.df = df
        if df.empty:
            self.table.clear()
            self.table.setRowCount(0)
            self.table.setColumnCount(0)
            return
        cols = list(df.columns)
        self.table.clear()
        self.table.setRowCount(len(df))
        self.table.setColumnCount(len(cols))
        self.table.setHorizontalHeaderLabels(cols)
        for row_idx, (_, row) in enumerate(df.iterrows()):
            for col_idx, col in enumerate(cols):
                self.table.setItem(row_idx, col_idx, QtWidgets.QTableWidgetItem(safe_text(row[col])))
        self.table.resizeColumnsToContents()
        self.table.horizontalHeader().setStretchLastSection(True)


class PlanAlertPage(QtWidgets.QWidget):
    def __init__(self, service: ObserveService, parent: Optional[QtWidgets.QWidget] = None) -> None:
        super().__init__(parent)
        self.service = service
        layout = QtWidgets.QVBoxLayout(self)
        toolbar = QtWidgets.QHBoxLayout()
        self.refresh_btn = QtWidgets.QPushButton("刷新")
        self.active_only_chk = QtWidgets.QCheckBox("仅激活计划")
        self.latest_only_chk = QtWidgets.QCheckBox("仅最新提醒")
        self.latest_only_chk.setChecked(True)
        toolbar.addWidget(self.refresh_btn)
        toolbar.addWidget(self.active_only_chk)
        toolbar.addWidget(self.latest_only_chk)
        toolbar.addStretch(1)
        layout.addLayout(toolbar)

        splitter = QtWidgets.QSplitter(QtCore.Qt.Orientation.Vertical)
        layout.addWidget(splitter, 1)

        upper = QtWidgets.QWidget()
        upper_layout = QtWidgets.QVBoxLayout(upper)
        upper_layout.addWidget(QtWidgets.QLabel("计划列表"))
        self.plan_table = QtWidgets.QTableWidget()
        self.plan_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.plan_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        upper_layout.addWidget(self.plan_table)
        splitter.addWidget(upper)

        lower = QtWidgets.QWidget()
        lower_layout = QtWidgets.QVBoxLayout(lower)
        lower_layout.addWidget(QtWidgets.QLabel("提醒列表"))
        self.alert_table = QtWidgets.QTableWidget()
        self.alert_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.alert_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        lower_layout.addWidget(self.alert_table)
        self.detail_text = QtWidgets.QPlainTextEdit()
        self.detail_text.setReadOnly(True)
        self.detail_text.setMaximumHeight(180)
        lower_layout.addWidget(self.detail_text)
        splitter.addWidget(lower)
        splitter.setSizes([420, 360])

        self.refresh_btn.clicked.connect(self.refresh)
        self.active_only_chk.toggled.connect(self.refresh)
        self.latest_only_chk.toggled.connect(self.refresh)
        self.plan_table.itemSelectionChanged.connect(self._on_plan_selected)
        self.alert_table.itemSelectionChanged.connect(self._on_alert_selected)
        self.refresh()

    def refresh(self) -> None:
        plans = self.service.list_watch_plans(active_only=bool(self.active_only_chk.isChecked()), limit=500)
        self.plans_df = plans if plans is not None else pd.DataFrame()
        self._fill_table(self.plan_table, self.plans_df, [c for c in ['id', 'symbol', 'name', 'plan_name', 'plan_type', 'status', 'priority', 'topic_name', 'last_state', 'current_level', 'current_score', 'last_eval_at'] if c in self.plans_df.columns])
        alerts = self.service.query_watch_plan_alerts(all_active=bool(self.active_only_chk.isChecked()), latest=bool(self.latest_only_chk.isChecked()), limit=500)
        self.alerts_df = alerts if alerts is not None else pd.DataFrame()
        self._fill_table(self.alert_table, self.alerts_df, [c for c in ['symbol', 'name', 'alert_time', 'plan_name', 'plan_type', 'alert_label', 'level', 'score', 'summary'] if c in self.alerts_df.columns])
        self.detail_text.setPlainText("")

    def _fill_table(self, table: QtWidgets.QTableWidget, df: pd.DataFrame, cols: list[str]) -> None:
        if df is None or df.empty or not cols:
            table.clear()
            table.setRowCount(0)
            table.setColumnCount(0)
            return
        table.clear()
        table.setRowCount(len(df))
        table.setColumnCount(len(cols))
        table.setHorizontalHeaderLabels(cols)
        for r, (_, row) in enumerate(df.iterrows()):
            for c, col in enumerate(cols):
                table.setItem(r, c, QtWidgets.QTableWidgetItem(safe_text(row[col])))
        table.resizeColumnsToContents()
        table.horizontalHeader().setStretchLastSection(True)

    def _on_plan_selected(self) -> None:
        idxs = self.plan_table.selectionModel().selectedRows()
        if not idxs or self.plans_df is None or self.plans_df.empty:
            return
        row = int(idxs[0].row())
        if row >= len(self.plans_df):
            return
        plan_id = str(self.plans_df.iloc[row].get('id'))
        plan = self.service.get_watch_plan(plan_id=plan_id) or {}
        if not plan:
            return
        text = [
            f"计划: {plan.get('plan_name','')}",
            f"股票: {plan.get('symbol','')}",
            f"类型: {PLAN_TYPE_LABELS.get(str(plan.get('plan_type')), str(plan.get('plan_type')))}",
            f"状态: {plan.get('status','')}",
            f"优先级: {plan.get('priority','')}",
            f"主逻辑: {plan.get('thesis','')}",
            "",
            json.dumps(plan.get('rules') or {}, ensure_ascii=False, indent=2),
        ]
        self.detail_text.setPlainText("\n".join(text))

    def _on_alert_selected(self) -> None:
        idxs = self.alert_table.selectionModel().selectedRows()
        if not idxs or self.alerts_df is None or self.alerts_df.empty:
            return
        row = int(idxs[0].row())
        if row >= len(self.alerts_df):
            return
        rec = self.alerts_df.iloc[row].to_dict()
        try:
            reasons = json.loads(str(rec.get('reasons_json') or '[]'))
        except Exception:
            reasons = []
        try:
            risks = json.loads(str(rec.get('risks_json') or '[]'))
        except Exception:
            risks = []
        try:
            next_focus = json.loads(str(rec.get('next_focus_json') or '[]'))
        except Exception:
            next_focus = []
        lines = [
            f"提醒: {rec.get('alert_label') or rec.get('alert_type')}",
            f"股票: {rec.get('symbol')} {rec.get('name') or ''}",
            f"时间: {safe_text(rec.get('alert_time'))}",
            f"计划: {rec.get('plan_name')}",
            f"级别: {rec.get('level')} 分数: {rec.get('score')}",
            f"摘要: {rec.get('summary') or ''}",
            '', '理由:'
        ]
        lines.extend([f"- {x}" for x in reasons])
        lines.append('')
        lines.append('风险:')
        lines.extend([f"- {x}" for x in risks])
        lines.append('')
        lines.append('下一关注点:')
        lines.extend([f"- {x}" for x in next_focus])
        self.detail_text.setPlainText("\n".join(lines))



class MainWindow(QtWidgets.QMainWindow):
    def __init__(self, service: ObserveService) -> None:
        super().__init__()
        self.service = service
        self.setWindowTitle("trade_view Observe Workbench")
        self.resize(1700, 980)

        tabs = QtWidgets.QTabWidget()
        self.setCentralWidget(tabs)
        self.batch_page = ImportBatchPage(service)
        self.watch_page = WatchListPage(service)
        self.topic_page = TopicPage(service)
        self.timeline_page = TimelinePage(service)
        self.plan_page = PlanAlertPage(service)
        tabs.addTab(self.batch_page, "导入分析")
        tabs.addTab(self.watch_page, "观察池")
        tabs.addTab(self.topic_page, "专题")
        tabs.addTab(self.timeline_page, "时间线")
        tabs.addTab(self.plan_page, "计划提醒")

        self.batch_page.watch_item_opened.connect(self.watch_page.open_watch_item)
        self.topic_page.topics_changed.connect(self.batch_page.refresh_topics)
        self.topic_page.topics_changed.connect(self.watch_page.refresh)

        status = self.statusBar()
        status.showMessage(f"DB: {service.cfg.observe_db_path}")

        refresh_action = QtGui.QAction("刷新全部", self)
        refresh_action.triggered.connect(self.refresh_all)
        self.addAction(refresh_action)
        refresh_action.setShortcut(QtGui.QKeySequence("F5"))

    def refresh_all(self) -> None:
        self.batch_page.refresh()
        self.watch_page.refresh()
        self.topic_page.refresh()
        self.timeline_page.refresh()
        self.plan_page.refresh()


def run_observe_gui(config_path: Optional[str] = None) -> int:
    if os.environ.get("QT_QPA_PLATFORM") is None:
        os.environ["QT_QPA_PLATFORM"] = os.environ.get("TRADE_VIEW_QT_PLATFORM", os.environ.get("QT_QPA_PLATFORM", "")) or os.environ.get("QT_QPA_PLATFORM", "")
    cfg = load_config(config_path)
    ensure_runtime_dirs(cfg)
    service = RemoteObserveService(cfg)
    service.initialize()
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    window = MainWindow(service)
    window.show()
    return app.exec()
