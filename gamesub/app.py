import html, os, sys, threading, traceback
from pathlib import Path
from PySide6.QtCore import Qt, QObject, QRunnable, QThreadPool, Signal, QTimer, QPoint, QProcess, QUrl
from PySide6.QtGui import QIcon, QCursor, QAction, QDesktopServices
from PySide6.QtWidgets import QApplication, QSystemTrayIcon, QMenu, QInputDialog, QMessageBox, QProgressDialog
from rapidfuzz import fuzz
from .config import Config, DATA_DIR, MAX_REGIONS, active_regions, overlaps
from .db import DB
from .matcher import SubIndex
from .translator import Translator
from .dictionary import Dictionaries, online_lookup, google_lookup
from .textnorm import norm, WORD_RE, has_text, split_sentences
from .spacing import Spacer
from .capture import CaptureWorker
from .hotkeys import Hotkeys
from .ui_overlay import Overlay, WordPopup
from .ui_region import RegionSelector, RegionEditor, RegionFlash, to_logical
from .ui_scan import ScanWindow
from .ui_history import HistoryWindow
from . import winapp, updater, __version__
from .capture import open_sct, grab
from . import ocr
from .textnorm import paragraphs, join_lines
from .ui_dialogs import SettingsDialog, GlossaryDialog, VocabDialog, SubsDialog, VersionDialog, _Job
from .i18n import tr, N_

class _Sig(QObject):
    partial = Signal(str); done = Signal(object); error = Signal(str)

class Task(QRunnable):
    """Chạy fn(partial_cb) ở thread pool; callback về main thread qua signal."""
    live = set()
    def __init__(self, fn, done=None, error=None, partial=None):
        super().__init__(); self.setAutoDelete(False); self.fn = fn; self.s = _Sig(); Task.live.add(self)
        if done: self.s.done.connect(done)
        if error: self.s.error.connect(error)
        if partial: self.s.partial.connect(partial)
        for sig in (self.s.done, self.s.error): sig.connect(lambda *_: Task.live.discard(self))   # giải phóng sau khi callback chạy ở main thread
    def run(self):
        try: self.s.done.emit(self.fn(self.s.partial.emit))
        except Exception as e: traceback.print_exc(); self.s.error.emit(str(e) or type(e).__name__)

def run(fn, done=None, error=None, partial=None): QThreadPool.globalInstance().start(Task(fn, done, error, partial))

def on_top(dlg):
    dlg.setWindowFlag(Qt.WindowStaysOnTopHint, True); return dlg

ICON = Path(__file__).resolve().parent / "assets" / "icon.ico"
WAIT_ONLINE, WAIT_GOOGLE, WAIT_AI = N_("app.looking_up_online"), N_("app.translating"), N_("app.ai_is_explaining")     # chữ chờ trong popup tra từ (dịch lúc hiện)

class App:
    def __init__(self, qapp):
        self.q = qapp; DATA_DIR.mkdir(parents=True, exist_ok=True)
        self.cfg = cfg = Config(); self.db = DB(DATA_DIR / "gamesub.db")
        self.index = SubIndex(); self.spacer = Spacer(); self.rebuild_index()
        self.dicts = Dictionaries().load(cfg["dict_files"])
        self.tr = Translator(cfg, self.db)
        self.history, self.pos, self.seq, self.cleared, self.noted = [], -1, 0, False, set()
        self.rlast, self.rline, self.shown = {}, {}, None   # theo vùng: câu cuối (chống trùng), câu đang có trên màn hình game; vùng đang hiện
        self.ov = Overlay(cfg); self.pop = WordPopup(cfg); winapp.accept_show(int(self.ov.winId()))
        self.lookup_ctx = None                    # câu ngữ cảnh khi tra từ trong cửa sổ Dịch vùng
        self.inflight = set()                     # tra từ đang chờ kết quả -> không gửi trùng
        self.ov.term_spans = self.db.term_spans; self.ov.term_click.connect(self.show_term)
        self.ov.action.connect(self.on_action); self.ov.word_hover.connect(lambda w, p: self._hover_from(None, w, p)); self.ov.word_click.connect(lambda w, p: self._click_from(None, w, p))
        self.scan_win = ScanWindow(cfg); self.scan = {"src": "", "vi": ""}
        self.hist_win = HistoryWindow(cfg, self); self.hist_win.word_click.connect(self._click_from); self.hist_win.goto.connect(self.goto_line)
        self.sel = None; self._pv_eng = None; self._pv_lock = threading.Lock()      # chế độ sửa vùng + engine OCR thử
        self.flash = []; self.flash_t = QTimer(singleShot=True, interval=3000, timeout=self._flash_off)   # viền "Xem vùng đang chọn"
        self.scan_win.word_hover.connect(lambda w, p: self._hover_from(self.scan, w, p)); self.scan_win.word_click.connect(lambda w, p: self._click_from(self.scan, w, p))
        self.scan_win.action.connect(self.on_action)
        self.ov.phrase_action.connect(lambda act, ph: (setattr(self, "lookup_ctx", None), self.on_phrase(act, ph))); self.pop.act.connect(self.on_pop_action)
        self.pop.lang_changed.connect(self.on_lang)
        self.hover_t = QTimer(singleShot=True, timeout=lambda: self.lookup(*self._pending)); self._pending = ("", QPoint())
        self.idle_t = QTimer(singleShot=True, timeout=self._auto_hide); self.auto_hidden = False
        self.ov.set_click_through(cfg["click_through"])
        self.worker = CaptureWorker(cfg)
        self.worker.text_ready.connect(lambda i, s, t: self.on_text(s, t, i)); self.worker.error.connect(self.on_error); self.worker.status.connect(self.ov.status.setText)
        self.worker.start()
        self.hk = Hotkeys(qapp); self.hk.triggered.connect(self.on_action); self._register_hotkeys()
        self.hk.show_requested.connect(self.on_show_requested)
        self._tray()
        self.elev_warned = set(); self.elev_t = QTimer(interval=2000, timeout=self._check_elevation); self.elev_t.start()
        self.update_info = None
        if cfg["check_updates"]: QTimer.singleShot(5000, self.check_update)
        self.ov.show()
        hint = [] if active_regions(cfg) else [tr("app.press_select_region_button_or", hk=cfg["hotkeys"]["region"])]
        if not len(self.index): hint.append(tr("app.press_folder_button_subtitle_pack"))
        if self.dicts.errors: hint.append(tr("app.dictionary_error_e", e="; ".join(self.dicts.errors)))
        self.ov.show_line("", "", " ".join(hint) or tr("app.ready"), tr("app.n_subtitle_lines", n=f"{len(self.index):,}"))

    # ---------------- setup
    def rebuild_index(self):
        c = self.cfg; n = self.index.build(self.db.all_subs(), c["gender"], c["name_tokens"], c["player_name"]); self._known_words(); return n

    def _known_words(self):
        """Tên riêng/từ trong bộ sub + glossary: không tách khi sửa chữ OCR dính."""
        src = " ".join(s for s, _ in self.db.all_subs()) + " " + " ".join(g["term"] for g in self.db.glossary()) + " " + self.cfg["player_name"]
        self.spacer.set_known(WORD_RE.findall(src))

    def _register_hotkeys(self):
        errs = self.hk.register(self.cfg["hotkeys"])
        if errs: self.ov.status.setText(tr("app.hotkey_conflict_keys", keys=", ".join(errs)))

    def _tray(self):
        self.icon = QIcon(str(ICON)); self.q.setWindowIcon(self.icon)          # vẽ lại: python tools/make_icon.py
        self.tray = QSystemTrayIcon(self.icon); m = QMenu()
        for txt, k in [(N_("tray.toggle"), "toggle"), (N_("tray.scan"), "scan"), (N_("tray.region"), "region"), (N_("tray.pause"), "pause"), (N_("tray.subs"), "subs"),
                       (N_("tray.glossary"), "glossary"), (N_("tray.vocab"), "vocab"), (N_("tray.settings"), "settings"), (N_("tray.check_update"), "update"), (None, None)] + ([] if winapp.self_elevated() else [(N_("tray.relaunch_admin"), "relaunch_admin")]) + [(N_("tray.quit"), "quit")]:
            if txt is None: m.addSeparator(); continue
            a = QAction(tr(txt).replace("&", "&&"), m); a.triggered.connect(lambda _=0, k=k: self.on_action(k)); m.addAction(a)
            if k == "pause":
                self.ct_action = a = QAction(tr("app.click_through_mouse_passes_through"), m); a.setCheckable(True); a.setChecked(self.cfg["click_through"])
                a.triggered.connect(lambda _=0: self.on_action("clickthrough")); m.addAction(a)
                self.lock_action = a = QAction(tr("app.lock_overlay"), m); a.setCheckable(True); a.setChecked(self.cfg["locked"])
                a.triggered.connect(lambda _=0: self.on_action("lock")); m.addAction(a)
        self.tray.setContextMenu(m); self.tray.setToolTip("Game Sub"); self.tray_menu = m
        self.tray.activated.connect(lambda r: self.on_action("toggle") if r == QSystemTrayIcon.Trigger else None)
        self.tray.messageClicked.connect(lambda: self.update_info and self.ask_update(self.update_info))
        if QSystemTrayIcon.isSystemTrayAvailable(): self.tray.show()

    # ---------------- pipeline
    def on_text(self, speaker, text, reg=0):
        """reg = chỉ số vùng trong cfg["regions"] (nhỏ = ưu tiên cao). Overlay hiện câu của vùng ưu tiên cao nhất đang có chữ;
        câu vùng thấp hơn vào lịch sử (dịch khi được xem), vùng trên hết chữ thì chuyển sang nó."""
        if not has_text(text):                                  # rỗng / chỉ ký tự rác = vùng này hết thoại
            self.rlast.pop(reg, None); self.rline.pop(reg, None)
            for k in [k for k, v in self.rline.items() if v.get("reg") == reg]: del self.rline[k]     # vùng khác đang trỏ vào câu của vùng này
            if self.shown is not None and self.shown != reg and self.shown in self.rline: return     # vùng khác đang hiện
            if self.rline: self._show_live(self.rline[min(self.rline)]); return
            self.shown = None
            if self.cfg["clear_on_empty"] and not self.cleared: self.cleared = True; self.ov.show_line("", "", "", ""); self.pop.request_hide()
            if self.cfg["auto_hide_s"] > 0 and self.ov.isVisible(): self.idle_t.start(int(self.cfg["auto_hide_s"] * 1000))
            return
        if self.cfg["fix_spacing"]: text = self.spacer.fix(text)
        n = norm(text); old = self.rline.get(reg)
        if old is not None and old.get("reg") == reg and self._grown(norm(old["src"]), n):      # câu cũ đọc lúc chữ chưa chạy hết: thay tại chỗ, không thêm câu mới
            self.rlast[reg] = n; old["src"] = text; old["speaker"] = speaker.strip() or old["speaker"]
            self._regrown(old, n, text); return
        if self.rlast.get(reg) and fuzz.ratio(n, self.rlast[reg]) >= self.cfg["dedupe_ratio"]: return
        self.rlast[reg] = n; cur = self.history[self.pos] if self.history else None; losers = []
        for ol in {id(v): v for v in self.rline.values()}.values():          # vùng chồng nhau: câu đầy đủ thắng mẩu câu
            w = self._overlap_winner(n, reg, ol, text)
            if w == "old":                                                     # câu này là mẩu / bản trùng của câu vùng kia; vùng này có thể thấy tên mà vùng kia không
                self.rline[reg] = ol
                if speaker.strip() and not ol["speaker"]: ol["speaker"] = speaker.strip(); self.render(ol)
                return
            if w == "new": losers.append(ol); speaker = speaker or ol["speaker"]
        self.seq += 1
        line = {"id": self.seq, "speaker": speaker.strip(), "src": text, "vi": "", "tag": "", "reg": reg}
        for ol in losers: self._drop(ol, line)
        if cur in losers: cur = None
        self.rline[reg] = line
        if self.rline[min(self.rline)] is line: self._show_live(line, new=True); return
        line["pending"] = True                                  # vùng trên đang hiện: chỉ ghi lịch sử (trước câu đang hiện), chưa dịch
        self.history.insert(max(0, len(self.history) - 1), line); self._trim(cur)

    def _drop(self, ol, line):
        """Câu ol chỉ là mẩu của line: bỏ khỏi lịch sử, vùng của nó trỏ sang line."""
        self.history = [l for l in self.history if l is not ol]
        for k, v in list(self.rline.items()):
            if v is ol: self.rline[k] = line

    def _regrown(self, line, n, text):
        """Câu vừa dài thêm tại chỗ: so lại với câu các vùng chồng nó (mẩu đuôi ở vùng ưu tiên cao không được đè câu đủ)."""
        cur = self.history[self.pos] if self.history else None; last = self.history[-1] if self.history else None      # last = câu đang có trên overlay
        for ol in {id(v): v for v in self.rline.values() if v is not line}.values():
            w = self._overlap_winner(n, line["reg"], ol, text)
            if w == "new": self._drop(ol, line)
            elif w == "old": self._drop(line, ol); line = ol; break
        top = self.rline[min(self.rline)]
        if top is last and top is line and not top.get("pending"): self._trim(cur if any(l is cur for l in self.history) else line); self.resolve(line)
        elif top is not last or top.get("pending"):
            if text == top["src"]: top["pending"] = True                               # chữ vừa đổi -> dịch lại khi hiện
            self._show_live(top)

    @staticmethod
    def _grown(m, n):
        """n = câu m chạy thêm chữ? (đầu câu giống nhau, dài thêm >= 3 ký tự; ít hơn thì coi là OCR lệch)"""
        return len(m) >= 4 and len(n) >= len(m) + 3 and fuzz.ratio(m, n[:len(m)]) >= 92

    @staticmethod
    def _tail(m, n):
        """n bắt đầu ở giữa câu m rồi chạy quá đuôi m (chữ đang chạy, 2 vùng đọc lệch nhau vài phần giây) = cùng 1 câu."""
        p = m.find(n[:10], 1) if len(n) >= 10 else -1
        return p > 0 and len(m) - p >= 10 and fuzz.ratio(m[p:], n[:len(m) - p]) >= 90

    LONGER = 1.2                           # câu dài hơn >= 20% mới thắng câu ưu tiên cao hơn

    def _overlap_winner(self, n, reg, ol, text):
        """Câu mới (text, chuẩn hóa n, vùng reg) và câu ol của vùng khác chồng lên nó -> "new" / "old" = câu thắng, None = không liên quan.
        Cùng khớp 1 câu sub: theo ưu tiên. 1 câu nằm gọn trong câu kia: câu ngắn khớp sub còn câu dài thì không (dính tên) -> câu ngắn;
        còn lại câu dài hơn hẳn thắng (câu ngắn là mẩu tràn sang), dài ngang nhau thì vùng ưu tiên cao hơn."""
        o = ol.get("reg", 0); regs = self.cfg["regions"]
        if o == reg or not (0 <= o < len(regs) and 0 <= reg < len(regs)) or not overlaps(regs[o], regs[reg]): return None
        m = norm(ol["src"]); prio = "new" if reg < o else "old"
        if not n or not m: return None
        sn, so = (self.index.match(t, self.cfg["fuzzy_threshold"]) if self.cfg["use_subs"] else None for t in (text, ol["src"]))
        if sn and so and sn.src == so.src: return prio
        new_long = len(n) > len(m); short, long_ = (m, n) if new_long else (n, m)
        if fuzz.partial_ratio(short, long_) < self.cfg["dedupe_ratio"]:
            return ("new" if len(n) > len(m) else "old") if self._tail(m, n) or self._tail(n, m) else None      # nối đuôi nhau: giữ câu thấy nhiều chữ hơn (phần đầu dư có thể chỉ là tên)
        longer, shorter = ("new", "old") if new_long else ("old", "new")
        if len(long_) < len(short) * self.LONGER: return "new" if sn and not so else "old" if so and not sn else prio
        if (so if new_long else sn) and not (sn if new_long else so):
            first = norm(split_sentences(text if new_long else ol["src"])[0])      # phần dư là 1 câu trọn ("Wait!") = thoại, không phải tên
            if len(first) > len(long_) - len(short) + 2: return shorter
        return longer

    def _show_live(self, line, new=False):
        """Đưa câu đang có trên màn hình game lên overlay (cuối lịch sử)."""
        self.idle_t.stop(); self.cleared = False; self.shown = line.get("reg", 0)
        if self.auto_hidden: self.auto_hidden = False; self.ov.show()
        if not new and line in self.history: self.history.remove(line)
        self.history.append(line); self._trim(line)
        if line.pop("pending", False) or new: self.resolve(line)
        else: self.render()

    def _trim(self, cur):
        self.history = self.history[-self.HISTORY_N:]
        self.pos = next((k for k, l in enumerate(self.history) if l is cur), len(self.history) - 1)

    def reset_regions(self):
        """Đổi / xóa / xếp lại vùng: quên trạng thái theo vùng, quét lại."""
        self.rlast.clear(); self.rline.clear(); self.shown = None; self.worker.force = True

    def region_name(self, i):
        regs = self.cfg["regions"]; r = regs[i] if 0 <= i < len(regs) else {}
        return r.get("name") or (tr("app.dialogue_area") if i == 0 else tr("regions.default_name", n=i + 1))

    def resolve(self, line, machine=False):
        c = self.cfg; line["gen"] = gen = line.get("gen", 0) + 1; src = line["src"]     # câu mọc dài / dịch lại: bỏ kết quả của lần gọi cũ
        if not c["translate"] and not machine: line.update(vi="", tag=tr("app.not_translating_source_text_only"), notr=True, busy=False, alert=False); self.render(line); return
        if c["use_subs"] and not machine:
            m = self.index.match(src, c["fuzzy_threshold"])
            if m: line.update(vi=m.vi, tag=tr("app.subtitle_pack_p_match", p=f"{m.score:.0f}"), notr=False, busy=False, alert=False); self.render(line); return
        line.update(tag="", busy=True, notr=False, alert=False); self.render(line)               # không hiện "Đang dịch…"
        i = next((k for k, l in enumerate(self.history) if l is line), len(self.history))
        same = [l for l in self.history[:i] if l.get("reg", 0) == line.get("reg", 0)]          # ngữ cảnh: câu trước của cùng vùng
        ctx = [(l["speaker"], l["src"], l["vi"]) for l in same[-c["context_lines"]:]] if c["context_lines"] else []
        def upd(**kw):
            if line["gen"] == gen: line.update(**kw); self.render(line)
        def done(res): upd(vi=res[0], tag=self.tr.label(res[1]) + self._note(res[2] if len(res) > 2 else ""), busy=False)
        run(lambda p: self.tr.translate(src, line["speaker"], ctx, p), done,
            lambda e: upd(tag=tr("app.translation_error_e", e=e), busy=False, alert=True), lambda t: upd(vi=t))

    def _note(self, note):
        """Lý do bỏ qua Gemini (lỗi key/quota…) chỉ báo 1 lần cho mỗi loại; đổi cài đặt thì báo lại."""
        if not note or note in self.noted: return ""
        self.noted.add(note); return f" · {note}"

    def render(self, line=None):
        if not self.history: return
        cur = self.history[self.pos]
        if line is None and cur.pop("pending", False): self.resolve(cur); return     # câu vùng phụ chưa dịch: dịch khi được xem
        if line is not None and (line is not cur or self.cleared): return     # đã xóa (hết thoại): bản dịch về muộn không hiện lại
        nav = f"  [{self.pos + 1}/{len(self.history)}]" if self.pos != len(self.history) - 1 else ""
        hold = cur.get("busy") or cur.get("alert") or cur.get("notr")       # đang dịch / lỗi / tắt dịch: không lấy câu gốc làm bản dịch
        rn = self.region_name(cur.get("reg", 0)) + " · " if len(active_regions(self.cfg)) > 1 else ""
        self.ov.show_line(cur["speaker"], cur["src"], cur["vi"] or ("" if hold else cur["src"]), rn + cur["tag"] + nav, alert=bool(cur.get("alert")))

    def _check_elevation(self):
        """Game chạy quyền admin mà GameSub thì không -> Windows (UIPI) chặn hotkey/giữ phím mở khóa/focus: báo 1 lần."""
        if sys.platform != "win32" or winapp.self_elevated(): self.elev_t.stop(); return
        pid, exe = winapp.foreground(); tgt = self.cfg["target_app"]
        if not exe or exe in self.elev_warned or (tgt and exe != tgt) or not winapp.elevated(pid): return
        self.elev_warned.add(exe)
        msg = tr("app.exe_runs_as_administrator_so", exe=exe)
        self.update_info = None                  # bấm thông báo này không mở hộp cập nhật
        self.ov.status.setText(tr("app.game_runs_as_administrator_see")); self.tray.showMessage("Game Sub", msg, QSystemTrayIcon.Warning, 8000)

    def _auto_hide(self):
        if self.ov.isVisible() and not self.ov.underMouse() and not self.pop.isVisible():
            self.ov.hide(); self.auto_hidden = True

    def on_error(self, msg): self.ov._tag = msg; self.ov._alert = True; self.ov._tag_vis()

    # ---------------- tra từ
    def cur_line(self):
        if self.lookup_ctx: return self.lookup_ctx
        return self.history[self.pos] if self.history else {"src": self.ov.src, "vi": ""}

    def _hover_from(self, ctx, word, pos):
        if word: self.lookup_ctx = ctx
        self.on_hover(word, pos)

    def _click_from(self, ctx, word, pos): self.lookup_ctx = ctx; self.on_click(word, pos)

    def on_hover(self, word, pos):
        if self.cfg["popup_trigger"] != "hover": return          # mặc định: chỉ bấm vào từ mới hiện nghĩa
        if self.pop.pinned and self.pop.isVisible(): return
        if not word: self.hover_t.stop(); self.pop.request_hide(); return
        if self.pop.isVisible() and self.pop.word == word: self.pop.hide_t.stop(); return
        self._pending = (word, pos)
        d = self.cfg["hover_delay_ms"]; self.hover_t.start(max(d, 700) if self.cfg["dict_mode"] == "llm" else d)

    def on_click(self, word, pos): self.hover_t.stop(); self.lookup(word, pos, pinned=True)

    def show_term(self, g, pos):
        """Bấm thuật ngữ gạch chân trong bản dịch: popup ghi chú glossary (thuật ngữ gốc → cách dịch, giải thích)."""
        self.hover_t.stop(); self.lookup_ctx = None
        note = html.escape(g["note"]).replace("\n", "<br>") if g["note"] else "<i>" + tr("app.term_no_note") + "</i>"
        self.pop.show_for(g["term"], g["vi"] if g["mode"] == "translate" else "", "", note, pos, True, tr("app.glossary_note_source"))

    def _meta(self, word):
        out = []
        g = next((g for g in self.db.glossary() if g["term"].lower() == word.lower()), None)
        if g: out.append("🏷 " + (tr("app.keep_as_is") if g["mode"] == "keep" or not g["vi"] else f"→ {html.escape(g['vi'])}") + (f" — {html.escape(g['note'])}" if g["note"] else ""))
        if self.db.has_vocab(word): out.append("📖 " + tr("app.already_in_vocabulary"))
        return ("<div style='color:%s;font-size:11px'>%s</div>" % (self.cfg["accent"], " · ".join(out))) if out else ""

    def lookup(self, word, pos, pinned=False):
        if not word: return
        mode, meta, sent = self.cfg["dict_mode"], self._meta(word), self.cur_line()["src"]
        if mode in ("offline", "auto"):
            r = self.dicts.lookup(word)
            if r: self.pop.show_for(word, r[0], meta, r[1], pos, pinned, tr("app.offline_dictionary")); return
            if mode == "offline":
                self.pop.show_for(word, "", meta, "<i>" + tr("app.not_in_offline_dictionary") + "</i>" + ("" if self.dicts.dicts else "<br><i>" + tr("app.no_dictionary_file_loaded_settings") + "</i>"), pos, pinned, tr("app.offline_dictionary")); return
        if mode in ("google", "auto", "online"):
            tl = self.cfg["target_lang"]
            key, fn, wait, srcname = (("on:" + word.lower(), lambda _: online_lookup(word), WAIT_ONLINE, tr("app.dictionaryapi_dev_english_english")) if mode == "online" else
                             (f"gg:{tl}:{word.lower()}", lambda _: google_lookup(word, tl, self.cfg["timeout_s"]), WAIT_GOOGLE, "Google Translate"))
            cached = self.db.cache_get(key); miss = "<i>" + tr("app.not_found_press_ai_in") + "</i>"
            if cached is not None: self.pop.show_for(word, "", meta, cached or miss, pos, pinned, srcname); return
            self.pop.show_for(word, "", meta, f"<i>{tr(wait)}</i>", pos, pinned, srcname)
            self._fetch(key, fn, lambda r: self.pop.set_body(word, (r[1] if r else "") or miss), lambda r: (r[1] if r else ""),
                        lambda e: self.pop.set_body(word, "<i>" + tr("app.lookup_error_e", e=html.escape(e)) + "</i>")); return
        self.explain(word, sent, pos, pinned)

    def explain(self, word, sentence, pos=None, pinned=True):
        key = f"ai:{word.lower()}|{norm(sentence)}"; fmt = lambda t: html.escape(t).replace("\n", "<br>")
        wait = f"<i>{tr(WAIT_AI)}</i>"
        if pos is not None or not (self.pop.isVisible() and self.pop.word == word): self.pop.show_for(word, "", self._meta(word), wait, pos or QCursor.pos(), pinned, tr("app.ai_in_context"))
        else: self.pop.pinned = True; self.pop.source.setText(tr("app.ai_in_context")); self.pop.set_body(word, wait)
        cached = self.db.cache_get(key)
        if cached: self.pop.set_body(word, fmt(cached)); return
        self._fetch(key, lambda _: self.tr.explain(word, sentence), lambda t: self.pop.set_body(word, fmt(t)), lambda t: t,
                    lambda e: self.pop.set_body(word, "<i>" + tr("app.error_e", e=html.escape(e)) + "</i>"))

    def _fetch(self, key, fn, show, to_cache, error):
        """Gọi mạng 1 lần cho mỗi key: đang chờ thì không gửi trùng (popup tự cập nhật khi kết quả về)."""
        if key in self.inflight: return
        self.inflight.add(key)
        def done(r): self.inflight.discard(key); self.db.cache_set(key, to_cache(r)); show(r)
        def err(e): self.inflight.discard(key); error(e)
        run(fn, done, err)

    def on_pop_action(self, act, word): self.on_phrase(act, word)

    def on_lang(self, code):
        self.cfg["target_lang"] = code; self.cfg.save()
        if self.cfg["dict_mode"] in ("offline", "online", "llm"): self.cfg["dict_mode"] = "google"   # chọn ngôn ngữ = muốn Google dịch
        if self.pop.word: self.lookup(self.pop.word, self.pop.anchor, pinned=True)

    def on_phrase(self, act, phrase):
        line = self.cur_line()
        if act == "lookup": self.lookup(phrase, QCursor.pos(), pinned=True)
        elif act == "explain": self.explain(phrase, line["src"])
        elif act == "vocab":
            waiting = self.pop.raw in {f"<i>{tr(w)}</i>" for w in (WAIT_ONLINE, WAIT_GOOGLE, WAIT_AI)}     # nghĩa chưa về thì không lưu chữ "Đang…"
            body = self.pop.raw if self.pop.word == phrase and self.pop.isVisible() and not waiting else ""
            self.db.add_vocab(phrase, body, line["src"], line.get("vi", "")); self._toast(tr("app.saved_w_vocabulary", w=phrase))
        elif act == "keep": self.db.set_term(phrase, "", "keep"); self._toast(tr("app.glossary_keep_w_as_is", w=phrase))
        elif act == "translate":
            g = next((g for g in self.db.glossary() if g["term"].lower() == phrase.lower()), None)
            d = on_top(QInputDialog()); d.setWindowTitle(tr("app.glossary_title")); d.setLabelText(tr("app.translate_w_as", w=phrase)); d.setTextValue(g["vi"] if g else "")
            if d.exec() and d.textValue().strip(): self.db.set_term(phrase, d.textValue().strip(), "translate"); self._toast(f"Glossary: {phrase} → {d.textValue().strip()}")
        if act in ("vocab", "keep", "translate") and self.pop.isVisible() and self.pop.word == phrase:
            self.pop.set_body(phrase, self.pop.raw, self._meta(phrase))

    def _toast(self, msg):
        self.ov.status.setText(msg); QTimer.singleShot(2500, lambda: self.ov.status.text() == msg and self.ov.status.setText(""))

    # ---------------- actions
    def on_action(self, k):
        c = self.cfg
        if k == "history": self.show_history()
        elif k == "pause": self.worker.paused = not self.worker.paused; self.ov.set_paused(self.worker.paused)
        elif k == "rescan": self.rlast.clear(); self.worker.force = True
        elif k == "translate":
            c["translate"] = not c["translate"]; c.save(); self.ov.apply_style(); self._toast(tr("app.translation_on") if c["translate"] else tr("app.translation_off_source_text_only"))
            if self.history: self.resolve(self.history[self.pos])
        elif k == "lock":
            c["locked"] = not c["locked"]; c.save(); self.ov.set_locked(c["locked"]); self.lock_action.setChecked(c["locked"])
            self._toast(tr("app.overlay_locked_mouse_passes_through", hk=c["hotkeys"].get("lock", "")) if c["locked"] else tr("app.overlay_unlocked"))
        elif k == "clear": self.ov.show_line("", "", "", ""); self.pop.close_pop()
        elif k == "retranslate" and self.history: self.resolve(self.history[self.pos], machine=True)
        elif k in ("region", "scan"): self.select_region(k)
        elif k == "show_region": self.show_regions()
        elif k == "scan_retranslate" and self.scan["src"]: self.scan_translate(machine=True)
        elif k == "toggle": self.auto_hidden = False; self.ov.setVisible(not self.ov.isVisible()); self.pop.hide()
        elif k == "clickthrough":
            c["click_through"] = not c["click_through"]; self.ov.set_click_through(c["click_through"]); self.ct_action.setChecked(c["click_through"])
            self._toast(tr("app.click_through_on_hk_turn", hk=c["hotkeys"].get("clickthrough", "")) if c["click_through"] else tr("app.click_through_off"))
        elif k == "hide": self.auto_hidden = False; self.ov.hide(); self.pop.hide(); self._toast("")
        elif k == "subs": on_top(SubsDialog(self.db, self.index, c, self.rebuild_index)).exec(); self.render()
        elif k == "glossary": on_top(GlossaryDialog(self.db, c)).exec(); self._known_words(); self.ov._update_terms()
        elif k == "vocab": on_top(VocabDialog(self.db)).exec()
        elif k == "settings": self.open_settings()
        elif k == "update": self.check_update(manual=True)
        elif k == "relaunch_admin":
            if winapp.relaunch_as_admin(): self.quit()
        elif k == "quit": self.quit()

    HISTORY_N = 200                        # số câu giữ trong bảng Lịch sử

    def show_history(self):
        """Nút Lịch sử: mở / đóng bảng các câu đã qua (ui_history.py)."""
        if self.hist_win.isVisible(): self.hist_win.close()
        else: self.hist_win.open()

    def goto_line(self, line):
        """Xem lại 1 câu trên overlay; None = về câu mới nhất."""
        i = len(self.history) - 1 if line is None else next((k for k, l in enumerate(self.history) if l is line), -1)
        self.goto(i)

    def goto(self, i):
        """Xem câu thứ i trong lịch sử (câu vùng phụ chưa dịch thì dịch lúc này)."""
        if 0 <= i < len(self.history): self.pos = i; self.cleared = False; self.render()

    def on_show_requested(self):
        """Người dùng mở GameSub lần nữa trong lúc đang chạy -> hiện overlay + báo ở khay."""
        self.auto_hidden = False; self.ov.show(); self.ov.raise_()
        self.update_info = None; self.tray.showMessage("Game Sub", tr("app.already_running"), QSystemTrayIcon.Information, 4000)

    def show_regions(self):
        """Viền sáng quanh vùng thoại + vùng tên nhân vật trong 3 giây; bấm lần nữa thì tắt."""
        if self.flash: self._flash_off(); return
        c = self.cfg
        items = [(r, f"{n + 1} · {self.region_name(i)}", c["accent"]) for n, (i, r) in enumerate(active_regions(c))]
        self.flash = [RegionFlash(to_logical(r), name, col) for r, name, col in items + [(c["speaker_region"], tr("app.speaker_name_area"), "#6ab7e8")] if r]
        if not self.flash: self._toast(tr("app.no_dialogue_area_selected_press", hk=c["hotkeys"]["region"])); return
        for w in self.flash: w.show()
        self.flash_t.start()

    def _flash_off(self):
        self.flash_t.stop()
        for w in self.flash: w.close(); w.deleteLater()
        self.flash = []

    def select_region(self, kind):
        """scan: kéo nhanh 1 vùng để dịch 1 lần. region: chế độ sửa vùng (vùng tên nhân vật cũng vẽ ở đó)."""
        if self.sel is not None and self.sel.isVisible(): return
        ov_vis, scan_vis = self.ov.isVisible() or kind != "scan", self.scan_win.isVisible()
        self.ov.hide(); self.pop.hide(); self.scan_win.hide(); self.worker.paused = True
        def end():
            self.worker.paused = False; self.ov.set_paused(False); self._pv_eng = None       # nhả engine OCR thử
            if ov_vis: self.ov.show()
            if scan_vis: self.scan_win.show()
        def go():
            if kind == "scan":
                self.sel = RegionSelector(tr("app.drag_select_area_translate_once"))
                self.sel.selected.connect(lambda r: (end(), self.scan_capture(r))); self.sel.cancelled.connect(end); self.sel.start(); return
            c = self.cfg
            self.sel = ed = RegionEditor(c["regions"], c["speaker_region"], c["accent"], MAX_REGIONS)
            def saved(regs, spk):
                c["regions"], c["speaker_region"] = regs, spk; c.save(); self.reset_regions(); end()
                if not active_regions(c): self._toast(tr("app.no_dialogue_area_selected_press", hk=c["hotkeys"]["region"]))
            ed.saved.connect(saved); ed.cancelled.connect(end)
            ed.preview.connect(lambda seq, img: run(lambda _: self._preview_ocr(img), lambda t: ed.set_preview(seq, t),
                                                    lambda e: ed.set_preview(seq, tr("app.ocr_error_e", e=e))))
            ed.suggest_req.connect(lambda img: run(lambda _: self._suggest_ocr(img), ed.set_suggestions,
                                                   lambda e: ed.set_suggestions([], tr("app.ocr_error_e", e=e))))
            ed.start()
        QTimer.singleShot(180, go)

    def _pv_engine(self):
        c = self.cfg; key = (c["ocr_engine"], c["ocr_lang"])
        if self._pv_eng is None or self._pv_eng[0] != key: self._pv_eng = (key, ocr.create(*key))
        return self._pv_eng[1]

    def _preview_ocr(self, img):
        """OCR thử trong chế độ sửa vùng (thread pool). 1 engine dùng chung, lần lượt từng ảnh."""
        with self._pv_lock:
            s = float(self.cfg["ocr_scale"] or 1)
            if abs(s - 1) > 0.01: img = ocr._resize(img, s)
            return join_lines(self._pv_engine().recognize(img))

    def _suggest_ocr(self, img):
        """Gợi ý vùng: OCR cả màn hình đóng băng 1 lần -> khối chữ."""
        with self._pv_lock: return ocr.blocks(self._pv_engine().boxes(img), min_chars=6)[:8]      # khối to nhất, bỏ chữ lẻ (HP, nút…)

    # ---------------- chụp & dịch 1 vùng
    def scan_capture(self, r):
        c = self.cfg; use_gem = c["scan_engine"] == "gemini_image" and c["translate"]
        self.scan_win.show_result(self.scan["src"], "", tr("app.gemini_is_reading_image") if use_gem else tr("app.running_ocr"))
        def work(partial):
            with open_sct() as sct: img = grab(sct, r)
            gem_err = ""
            if use_gem:                                          # Gemini đọc ảnh: chép nguyên văn + dịch 1 lần
                try:
                    import io; from PIL import Image; buf = io.BytesIO(); Image.fromarray(img).save(buf, "PNG")
                    return ("gemini",) + self.tr.read_image(buf.getvalue(), partial)
                except Exception as e: gem_err = str(e) or type(e).__name__        # lỗi/hết quota -> quay về OCR
            s = float(c["ocr_scale"] or 1)
            if abs(s - 1) > 0.01: img = ocr._resize(img, s)
            return "ocr", paragraphs(ocr.create(c["ocr_engine"], c["ocr_lang"]).recognize(img)), gem_err     # giữ chia đoạn như trong ảnh
        def done(res):
            kind, text, extra = res
            if kind == "gemini":
                vi, tag = self._scan_subs_over(text, extra), tr("app.gemini_image_reading_model", model=c["gemini_model"])
                if vi != extra:
                    vs = vi.split("\n"); tag = tr("app.subtitle_pack_n_of_m", n=sum(a != b for a, b in zip(vs, extra.split("\n"))), m=len(vs)) + " · " + tag
                self.scan = {"src": text, "vi": vi}; self.scan_win.show_result(text, vi, tag); return
            note = tr("app.gemini_image_reading_failed_e", e=extra) if extra else ""
            if c["fix_spacing"]: text = self.spacer.fix(text)
            self.scan = {"src": text, "vi": "", "note": note}
            if not text.strip(): self.scan_win.show_result("", "", tr("app.no_text_could_be_read") + self._note(note)); return
            self.scan_translate()
        run(work, done, lambda e: self.scan_win.show_result(self.scan["src"], "", tr("app.ocr_error_e", e=e)),
            lambda t: self.scan_win.show_result("", t, tr("app.gemini_is_reading_image")))

    def scan_translate(self, machine=False):
        c, sc = self.cfg, self.scan; src = sc["src"]
        if not c["translate"] and not machine: self.scan_win.show_result(src, "", tr("app.not_translating_source_text_only")); return
        subs = c["use_subs"] and c["scan_use_subs"] and not machine
        m = self.index.match(src, c["fuzzy_threshold"]) if subs else None
        if m: sc["vi"] = m.vi; self.scan_win.show_result(src, m.vi, tr("app.subtitle_pack_p_match", p=f"{m.score:.0f}")); return
        parts = self.index.match_parts(src, c["fuzzy_threshold"]) if subs else []
        hits = [(s, m) for row in parts for s, m in row if m]
        if hits: self._scan_mixed(parts, hits); return
        self.scan_win.show_result(src, "", tr("app.translating"))
        def partial(t): self.scan_win.show_result(src, t, tr("app.translating"))
        def done(res):
            sc["vi"] = res[0]
            self.scan_win.show_result(src, res[0], self.tr.label(res[1]) + self._note(sc.get("note", "")) + self._note(res[2] if len(res) > 2 else ""))
        run(lambda p: self.tr.translate(src, "", [], p, engine=c["scan_engine"]), done, lambda e: self.scan_win.show_result(src, "", tr("app.translation_error_e", e=e)), partial)

    def _scan_mixed(self, parts, hits):
        """Vùng chụp khớp bộ sub một phần: câu khớp lấy bản sub, các cụm câu không khớp gửi dịch máy 1 lần (câu khớp làm ngữ cảnh)."""
        c, sc = self.cfg, self.scan; src = sc["src"]
        todo = [s for row in parts for s, m in row if not m]
        def build(vis):
            it = iter(vis); return "\n".join(" ".join(m.vi if m else next(it, "…") for _, m in row) for row in parts)
        tag = tr("app.subtitle_pack_n_of_m", n=len(hits), m=sum(len(row) for row in parts))
        if not todo: sc["vi"] = build([]); self.scan_win.show_result(src, sc["vi"], tag); return
        self.scan_win.show_result(src, build([]), tag + " · " + tr("app.translating"))
        ctx = [("", s, m.vi) for s, m in hits[-6:]]
        def work(_):
            res = self.tr.translate("\n".join(todo), "", ctx, None, engine=c["scan_engine"])
            vis = [x.strip() for x in res[0].split("\n") if x.strip()]
            if len(vis) != len(todo):                          # bản dịch không giữ đúng số dòng -> dịch từng cụm
                vis = [self.tr.translate(t, "", ctx, None, engine=c["scan_engine"])[0] for t in todo]
            return vis, res
        def done(r):
            vis, res = r; sc["vi"] = build(vis)
            self.scan_win.show_result(src, sc["vi"], tag + " · " + self.tr.label(res[1]) + self._note(sc.get("note", "")) + self._note(res[2] if len(res) > 2 else ""))
        run(work, done, lambda e: self.scan_win.show_result(src, build([]), tag + " · " + tr("app.translation_error_e", e=e)))

    def _scan_subs_over(self, src, vi):
        """Gemini đọc ảnh: đoạn nào khớp trọn bộ sub thì thay bằng bản sub (chỉ khi số đoạn gốc/dịch bằng nhau)."""
        c = self.cfg
        if not (c["use_subs"] and c["scan_use_subs"]): return vi
        ps, vs = src.split("\n"), vi.split("\n")
        if len(ps) != len(vs): return vi
        return "\n".join(m.vi if (m := self.index.match(p, c["fuzzy_threshold"])) else v for p, v in zip(ps, vs))

    def open_settings(self):
        c = self.cfg; old = {k: (list(c[k]) if isinstance(c[k], list) else c[k]) for k in ("ocr_engine", "ocr_lang", "dict_files", "gender", "player_name", "name_tokens", "translate", "ui_lang")}
        d = on_top(SettingsDialog(c, on_preview=lambda: (self.ov.apply_style(), self.pop.apply_style()), subs=(self.db, self.index, c, self.rebuild_index)))   # đổi màu/khung -> overlay đổi ngay
        d.btn_snap.clicked.connect(lambda: setattr(self.worker, "snapshot_req", str(DATA_DIR / "region_snapshot.png")))
        d.btn_show.clicked.connect(lambda: (self._flash_off(), self.show_regions()))
        d.btn_update.clicked.connect(lambda: self.check_update(manual=True, parent=d))
        d.btn_versions.clicked.connect(lambda: self.choose_version(parent=d))
        self.hk.register({})                      # nhả hotkey khi mở Cài đặt: bấm tổ hợp vào ô hotkey không kích hoạt hành động
        if not d.exec():
            if d.reset: self.restart(); return                  # khôi phục cài đặt gốc -> mở lại app (ngôn ngữ, hotkey, vị trí overlay…)
            self._register_hotkeys(); return
        regs_old = (repr(c["regions"]), repr(c["speaker_region"]))
        d.apply(); self.noted.clear(); self._known_words()      # tab Glossary có thể vừa đổi thuật ngữ
        if (repr(c["regions"]), repr(c["speaker_region"])) != regs_old: self.reset_regions()
        if d.installed or (c["ocr_engine"], c["ocr_lang"]) != (old["ocr_engine"], old["ocr_lang"]): self.worker.reload_engine = True
        if c["dict_files"] != old["dict_files"]:
            self.dicts.load(c["dict_files"])
            if self.dicts.errors: QMessageBox.warning(None, tr("app.dictionary"), "\n".join(self.dicts.errors))
        if any(c[k] != old[k] for k in ("gender", "player_name", "name_tokens")): self.rebuild_index()
        self.ov.apply_style(); self.pop.apply_style(); self.scan_win.apply_style(); self.hist_win.apply_style(); self._register_hotkeys(); self.render()
        if c["translate"] != old["translate"] and self.history: self.resolve(self.history[self.pos])
        if c["ui_lang"] != old["ui_lang"] and QMessageBox.question(
                None, "Game Sub", "Đổi ngôn ngữ cần mở lại app. Mở lại ngay?\nChanging the language requires restarting the app. Restart now?"   # no-i18n: song ngữ
                ) == QMessageBox.Yes: self.restart(); return
        if d.edit_regions: self.select_region("region")

    # ---------------- cập nhật (updater.py)
    def check_update(self, manual=False, parent=None):
        """Hỏi GitHub có bản mới không. manual = người dùng bấm: báo cả khi đã mới nhất / lỗi; tự động: chỉ hiện thông báo khay."""
        def done(info):
            if manual and not info: QMessageBox.information(parent, tr("updater.title"), tr("updater.up_to_date", ver=__version__))
            elif manual: self.ask_update(info, parent)
            elif info:
                self.update_info = info
                self.tray.showMessage("Game Sub", tr("updater.available_tray", tag=info["tag"]), QSystemTrayIcon.Information, 10000)
        def err(e):
            if manual: QMessageBox.warning(parent, tr("updater.title"), tr("updater.check_failed_e", e=e))
        run(lambda _: updater.check(), done, err)

    def choose_version(self, parent=None):
        """Chọn phiên bản: liệt kê mọi bản trên GitHub (kể cả beta) -> cài bản được chọn; bản cũ hơn thì hỏi lại."""
        def done(rels):
            if not rels: QMessageBox.information(parent, tr("updater.title"), tr("updater.no_releases")); return
            d = on_top(VersionDialog(rels, updater.is_current, updater.can_install(), parent))
            if not d.exec() or not d.chosen: return
            r = d.chosen
            if updater.ver(r["tag"]) < updater.ver(__version__) and QMessageBox.question(
                    parent, tr("updater.title"), tr("updater.downgrade_q", tag=r["tag"], ver=__version__)) != QMessageBox.Yes: return
            self._install_update(r, parent)
        run(lambda _: updater.releases(beta=True), done, lambda e: QMessageBox.warning(parent, tr("updater.title"), tr("updater.check_failed_e", e=e)))

    def ask_update(self, info, parent=None):
        self.update_info = None
        box = on_top(QMessageBox(QMessageBox.Question, tr("updater.title"), tr("updater.new_version", tag=info["tag"], ver=__version__), parent=parent))
        box.setInformativeText(tr("updater.will_restart", mb=f"{info['size'] / 1e6:.0f}") if updater.can_install() else tr("updater.from_source"))
        if info["notes"]: box.setDetailedText(info["notes"])
        go = box.addButton(tr("updater.update_now"), QMessageBox.AcceptRole) if updater.can_install() else None
        page = box.addButton(tr("updater.open_page"), QMessageBox.ActionRole); box.addButton(tr("updater.later"), QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is page: QDesktopServices.openUrl(QUrl(info["page"]))
        elif go and box.clickedButton() is go: self._install_update(info, parent)

    def _install_update(self, info, parent):
        dlg = on_top(QProgressDialog(tr("settings.ocr.downloading"), tr("settings.ocr.cancel"), 0, 100, parent)); dlg.setWindowTitle(tr("updater.title"))
        dlg.setMinimumWidth(420); dlg.setWindowModality(Qt.ApplicationModal); dlg.setAutoClose(False); dlg.setAutoReset(False); dlg.show()
        job = _Job(lambda p: updater.download(info, p))
        job.progress.connect(lambda t, p: (dlg.setLabelText(t), dlg.setValue(p))); dlg.canceled.connect(lambda: setattr(job, "cancel", True))
        def done(e):
            dlg.close()
            if e == "cancel": return
            try:
                if e: raise RuntimeError(e)
                updater.apply(job.result)
            except Exception as ex: QMessageBox.warning(parent, tr("updater.title"), tr("updater.failed_e", e=ex)); return
            self.hk.register({}); self.quit()                  # script đợi tiến trình này tắt rồi mới chép đè
        job.done.connect(done); self._upd_job = job; job.start()

    def restart(self):
        """Mở lại app (đổi ngôn ngữ). Nhả hotkey trước để bản mới đăng ký được."""
        self.hk.register({}); self.cfg.save()
        args = [a for a in sys.argv[1:] if a != "--wait"] + ["--wait"]          # bản mới đợi bản này thoát (single_instance)
        if not getattr(sys, "frozen", False): args = [os.path.abspath(sys.argv[0])] + args
        QProcess.startDetached(sys.executable, args); self.quit()

    def quit(self):
        self.hist_win.close(); self.cfg.save(); self.worker.stop(); self.tray.hide(); self.q.quit()

def main():
    if sys.platform == "win32" and Config()["run_as_admin"] and not winapp.self_elevated() and winapp.relaunch_as_admin(): return
    if sys.platform == "win32":                     # chạy từ source: taskbar hiện icon app thay vì icon python
        import ctypes; ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("GameSub")
    qapp = QApplication(sys.argv); qapp.setQuitOnLastWindowClosed(False); qapp.setApplicationName("Game Sub")
    if not winapp.single_instance("--wait" in sys.argv):          # đã có bản đang chạy -> hiện overlay của bản đó, thoát
        if not winapp.show_running(): QMessageBox.information(None, "Game Sub", tr("app.already_running"))
        return
    a = App(qapp); qapp.aboutToQuit.connect(lambda: a.cfg.save())
    sys.exit(qapp.exec())
