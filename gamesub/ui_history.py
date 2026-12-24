"""Bảng Lịch sử: câu gốc | bản dịch, tự xuống dòng theo bề rộng cửa sổ (hẹp thì xếp chồng). Câu mới ở dưới cùng.
Bấm số thứ tự = xem lại câu trên overlay; bấm từ trong câu gốc = tra từ; bôi đen để chép."""
from PySide6.QtCore import Qt, Signal, QPoint, QTimer, QRect, QUrl, QEvent
from PySide6.QtGui import QColor, QCursor
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QTextBrowser, QLineEdit, QPushButton, QApplication
from .config import active_regions
from .ui_overlay import esc, exclude_from_capture
from .textnorm import WORD_RE
from .i18n import tr

RECENT = 60                # chỉ vẽ chừng này câu gần nhất cho nhẹ; câu cũ hơn: bấm dòng đầu bảng hoặc tìm
NARROW = 560               # hẹp hơn: bản dịch nằm dưới câu gốc

def mix(a, b, k):
    """Màu a pha k phần màu b."""
    a, b = QColor(a), QColor(b); return QColor(*(round(x + (y - x) * k) for x, y in zip(a.getRgb()[:3], b.getRgb()[:3]))).name()

class HistoryWindow(QWidget):
    word_click = Signal(object, str, QPoint)     # câu (ngữ cảnh), từ, vị trí con trỏ
    goto = Signal(object)                        # câu | None = mới nhất

    def __init__(self, cfg, app):
        super().__init__(None, Qt.Tool | Qt.WindowStaysOnTopHint); self.cfg, self.app = cfg, app; self._key = None; self.rows = {}; self.shown = []; self.all = False
        self.setAttribute(Qt.WA_ShowWithoutActivating); self.setWindowTitle(tr("history.title")); self.setMinimumSize(320, 200)
        self.view = QTextBrowser(); self.view.setOpenLinks(False); self.view.anchorClicked.connect(self._link); self.view.viewport().installEventFilter(self)
        self.find = QLineEdit(); self.find.setPlaceholderText(tr("history.find")); self.find.setClearButtonEnabled(True); self.find.textChanged.connect(lambda _: self.refresh())
        self.latest = QPushButton(tr("app.history_latest")); self.latest.clicked.connect(lambda: self.goto.emit(None))
        copy = QPushButton(tr("history.copy")); copy.clicked.connect(self.copy_all)
        hb = QHBoxLayout(); hb.addWidget(self.find, 1); hb.addWidget(self.latest); hb.addWidget(copy)
        v = QVBoxLayout(self); v.setContentsMargins(8, 8, 8, 8); v.addLayout(hb); v.addWidget(self.view, 1)
        self.poll = QTimer(self, interval=250, timeout=self.refresh)       # chỉ chạy khi bảng đang mở
        self.apply_style()

    def open(self):
        g = self.cfg["history_geom"]
        if g and any(s.availableGeometry().intersects(QRect(*g)) for s in QApplication.screens()): self.setGeometry(*g)
        else: self.resize(820, 460)
        self.show(); self.raise_(); self._key = None; self.all = False; self.refresh(); QTimer.singleShot(0, self._bottom)

    def _bottom(self): b = self.view.verticalScrollBar(); b.setValue(b.maximum())
    def showEvent(self, e): super().showEvent(e); exclude_from_capture(self, self.cfg["hide_from_capture"]); self.poll.start()
    def hideEvent(self, e):
        super().hideEvent(e); self.poll.stop(); g = self.geometry(); self.cfg["history_geom"] = [g.x(), g.y(), g.width(), g.height()]
    def keyPressEvent(self, e): self.close() if e.key() == Qt.Key_Escape else super().keyPressEvent(e)

    def apply_style(self):
        c = self.cfg
        self.setStyleSheet(f"""QWidget {{ background:{c['bg']}; color:{c['fg']}; }}
            QTextBrowser, QLineEdit {{ border:1px solid rgba(255,255,255,0.12); border-radius:6px; padding:4px; }}
            QPushButton {{ background:rgba(255,255,255,0.08); border:none; padding:5px 10px; border-radius:4px; }}
            QPushButton:hover {{ background:{c['accent']}; color:#111; }}""")
        self._key = None
        if self.isVisible(): self.refresh()

    def refresh(self):
        """Vẽ lại khi lịch sử đổi. Đang bôi đen thì hoãn; đang đứng ở cuối thì tự cuộn theo câu mới, đang đọc câu cũ thì đứng yên."""
        h, pos = self.app.history, self.app.pos; q = self.find.text().strip().lower(); narrow = self.view.viewport().width() < NARROW
        key = (tuple((l["id"], l["src"], l["vi"], l["speaker"]) for l in h), pos, q, narrow, self.all)
        if key == self._key or (self._key is not None and self.view.textCursor().hasSelection()): return
        self._key = key; b = self.view.verticalScrollBar(); at_end = b.value() >= b.maximum() - 4; y = b.value()
        self.rows = {str(l["id"]): l for l in h}; self.latest.setVisible(pos != len(h) - 1)
        self.view.setHtml(self._html(h, pos, q, narrow))
        b.setValue(b.maximum() if at_end else y)

    def _html(self, h, pos, q, narrow):
        c = self.cfg; multi = len(active_regions(c)) > 1; fs, fv = int(c["src_font_size"]), int(c["font_size"]); dim = mix(c["bg"], c["src_fg"], 0.6); out = []; self.shown = []
        skip = 0 if q or self.all else min(max(0, len(h) - RECENT), max(0, pos))      # câu đang xem luôn được vẽ
        for k, l in enumerate(h):
            if k < skip: continue
            if q and q not in f"{l['speaker']} {l['src']} {l['vi']}".lower(): continue
            self.shown.append(l); bg = mix(c["bg"], c["accent"], 0.18) if k == pos else mix(c["bg"], c["fg"], 0.05 if k % 2 else 0.0)
            who = " · ".join(x for x in (self.app.region_name(l.get("reg", 0)) if multi else "", l["speaker"]) if x)
            who = f"<div style='color:{c['accent']};font-size:{max(8, fs - 3)}pt'>{esc(who)}</div>" if who else ""
            src = f"{who}<div style='color:{c['src_fg']};font-size:{fs}pt'>{esc(l['src'])}</div>"
            vi = f"<div style='font-size:{max(fs, fv - 3)}pt'>{esc(l['vi']) or '…'}</div>"
            num = f"<td width='34' align='right'><a href='l:{l['id']}' title='{esc(tr('history.show_on_overlay'))}' style='color:{dim};text-decoration:none'>{k + 1}</a></td>"
            out.append(f"<tr bgcolor='{bg}'>{num}" + (f"<td>{src}{vi}</td>" if narrow else f"<td width='48%'>{src}</td><td width='48%'>{vi}</td>") + "</tr>")
        if not out: return f"<p style='color:{c['src_fg']}'>{tr('history.none_found') if h else tr('app.history_empty')}</p>"
        more = f"<p align='center'><a href='all:0' style='color:{c['accent']}'>{tr('history.older', n=skip)}</a></p>" if skip else ""
        return more + f"<table width='100%' cellspacing='0' cellpadding='7'>{''.join(out)}</table>"

    def eventFilter(self, obj, e):
        if e.type() == QEvent.MouseButtonRelease and e.button() == Qt.LeftButton: self._word_at(e.position().toPoint())
        return super().eventFilter(obj, e)

    def _word_at(self, p):
        """Bấm (không bôi đen) vào 1 từ của câu gốc -> tra từ."""
        cur = self.view.cursorForPosition(p); t = cur.currentTable()
        if self.view.textCursor().hasSelection() or t is None or abs(self.view.cursorRect(cur).center().x() - p.x()) > 20: return
        l = self.shown[t.cellAt(cur).row()]; at = cur.positionInBlock()
        if cur.block().text() != l["src"]: return
        w = next((m.group() for m in WORD_RE.finditer(l["src"]) if m.start() <= at <= m.end()), "")
        if w: self.word_click.emit(l, w, QCursor.pos())

    def _link(self, url: QUrl):
        kind, i = url.toString().split(":"); l = self.rows.get(i)
        if kind == "all": self.all = True; self.refresh()
        elif l is not None: self.goto.emit(l)

    def copy_all(self): QApplication.clipboard().setText("\n\n".join("\n".join(x for x in (l["speaker"], l["src"], l["vi"]) if x) for l in self.app.history))

    def resizeEvent(self, e): super().resizeEvent(e); self.refresh()
