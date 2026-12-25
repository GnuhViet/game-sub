"""Thread chụp vùng màn hình -> phát hiện thay đổi -> chờ ổn định (hiệu ứng chữ chạy) -> OCR."""
import time, traceback
import numpy as np
from rapidfuzz import fuzz
from PySide6.QtCore import QThread, Signal
from . import ocr, winapp
from .textnorm import join_lines, has_text
from .config import active_regions, overlaps
from .i18n import tr

def open_sct():
    import mss
    return mss.MSS() if hasattr(mss, "MSS") else mss.mss()          # mss>=10 đổi tên mss() -> MSS()

def grab(sct, r):
    shot = sct.grab({"left": int(r["x"]), "top": int(r["y"]), "width": max(1, int(r["w"])), "height": max(1, int(r["h"]))})
    return np.frombuffer(shot.bgra, np.uint8).reshape(shot.height, shot.width, 4)[:, :, 2::-1]   # -> RGB

def signature(img):
    """Độ sáng trung bình theo ô ~1/96 bề ngang. Lấy trung bình cả ô (không lấy mẫu điểm) để nét chữ mảnh vẫn được tính."""
    H, W = img.shape[:2]; b = max(1, W // 96)
    if b == 1 or H < b: return img.mean(axis=2, dtype=np.float32)
    h, w = H // b * b, W // b * b
    rows = np.add.reduceat(img[:h, :w].reshape(h, -1), np.arange(0, h, b), axis=0, dtype=np.float32)
    return np.add.reduceat(rows, np.arange(0, w * 3, b * 3), axis=1) / (b * b * 3)

def ink(img):
    """Chữ ký chỉ của nét chữ trắng: nền game chuyển động phía sau không làm nó đổi, chữ chạy thì có.
    None = không có gì giống chữ trắng (hoặc nền quá sáng) -> chỉ còn cách so cả ảnh."""
    m = np.minimum(np.minimum(img[..., 0], img[..., 1]), img[..., 2]) > 170; f = float(m.mean())
    return signature(np.repeat(m[..., None], 3, axis=2).astype(np.uint8) * 255) if 0.002 < f < 0.3 else None

def same_ink(a, b): return a is not None and b is not None and a.shape == b.shape and int((np.abs(a - b) > 45).sum()) < 2

SOFT_MS = 4000             # nền động, chữ trắng không đổi: thỉnh thoảng mới đọc lại

def changed(a, b, thr):
    """Cả vùng lệch trung bình > thr (đổi cảnh/đổi câu) HOẶC ≥2 ô lệch mạnh (vài ký tự mới hiện: chữ chạy, đoạn cuối câu, câu ngắn).
    Chỉ so trung bình thì ~20 ký tự cuối câu chỉ lệch ~1 -> không thấy -> OCR câu dở rồi kẹt đến khi bấm Quét lại."""
    if a is None or b is None or a.shape != b.shape: return True
    d = np.abs(a - b)
    return float(d.mean()) > thr or int((d > max(8.0, thr * 4)).sum()) >= 2

def _runs(on, gap=2):
    """Các đoạn True liền nhau (bỏ qua kẽ hở <= gap) -> [(đầu, cuối)]."""
    out = []
    for y in np.flatnonzero(on):
        if out and y - out[-1][1] <= gap: out[-1][1] = int(y) + 1
        else: out.append([int(y), int(y) + 1])
    return out

def strip_name(img, r, zone):
    """Xóa dòng tên nhân vật (chữ VÀNG) nằm trong vùng tên khỏi ảnh của vùng thoại r -> (ảnh, đã xóa?).
    Cùng chỗ đó có lúc là thoại chữ trắng, nên chỉ xóa khi cả dòng là vàng; dòng lẫn chữ trắng hoặc mảng nền vàng thì giữ nguyên."""
    if not zone: return img, False
    x0, y0 = max(0, zone["x"] - r["x"]), max(0, zone["y"] - r["y"])
    x1, y1 = min(img.shape[1], zone["x"] + zone["w"] - r["x"]), min(img.shape[0], zone["y"] + zone["h"] - r["y"])
    if x1 - x0 < 8 or y1 - y0 < 8: return img, False
    c = img[y0:y1, x0:x1].astype(np.int16); R, G, B = c[..., 0], c[..., 1], c[..., 2]
    tint = (R + G) // 2 - B                                     # đo trên ảnh game: tên (244,237,180) lệch 42-75, thoại trắng 4-22 (nền vàng hắt vào: tới 43)
    yellow = (R > 150) & (G > 100) & (R >= G - 10) & (G - B > 50) & (R - B > 80) | (R > 190) & (G > 175) & (R >= G - 10) & (tint > 34)
    white = (c.min(axis=2) > 150) & (c.max(axis=2) - c.min(axis=2) < 50) & (tint <= 28)
    out = None
    for a, b in _runs((yellow | white).sum(axis=1) >= 2):
        ye, wh = yellow[a:b], int(white[a:b].sum()); n = int(ye.sum()); cols = np.flatnonzero(ye.any(axis=0))
        if b - a < 8 or not len(cols) or wh > n * 0.15: continue
        fill = n / ((b - a) * (cols[-1] - cols[0] + 1))
        if cols[-1] - cols[0] < b - a or not 0.06 < fill < 0.6: continue                     # đốm sáng / mảng màu, không phải chữ
        if out is None: out = img.copy()
        pad = max(2, (b - a) // 6); bg = np.median(c[~(yellow | white)], axis=0)
        out[max(0, y0 + a - pad):y0 + b + pad, max(0, x0 + int(cols[0]) - pad * 2):x0 + int(cols[-1]) + 1 + pad * 2] = bg
    return (img, False) if out is None else (out, True)

def is_tail(rows, r, up, u):
    """Chữ của vùng r (rows: khung từng dòng, tọa độ trong vùng) chỉ là phần đuôi của câu mà vùng u chồng lên nó thấy đủ hơn (up)?
    = mọi dòng nằm gọn trong u, và u còn dòng cùng cỡ sát ngay phía trên, hoặc phần u thấy thêm dài hơn hẳn (r chỉ dính chữ vụn của cảnh nền).
    So vị trí nên OCR lệch vài chữ vẫn đúng."""
    if not rows or not up or not overlaps(r, u): return False
    a = [(x0 + r["x"], y0 + r["y"], x1 + r["x"], y1 + r["y"]) for x0, y0, x1, y1 in rows]; h = a[0][3] - a[0][1]; m = h * 0.25
    if any(x0 < u["x"] - m or y0 < u["y"] - m or x1 > u["x"] + u["w"] + m or y1 > u["y"] + u["h"] + m for x0, y0, x1, y1 in a): return False
    mid = (a[0][1] + a[0][3]) / 2; above = [b for b in up if (b[1] + b[3]) / 2 + u["y"] < mid - h * 0.6]
    if not above: return False
    if sum(b[2] - b[0] for b in above) > 2 * sum(b[2] - b[0] for b in a): return True
    b = max(above, key=lambda b: b[3]); return a[0][1] - (b[3] + u["y"]) < 1.2 * h and 0.6 < (b[3] - b[1]) / max(1, h) < 1.65

class _Track:
    """Trạng thái phát hiện thay đổi của 1 vùng."""
    __slots__ = ("prev", "last_ocr", "last_move", "dirty_since", "has_text", "miss", "ink", "ink_ocr", "ink_move", "read_at", "name_col", "rows", "sent", "conf", "last", "retry")
    def __init__(self):
        self.prev = self.last_ocr = self.ink = self.ink_ocr = self.name_col = None
        self.last_move = self.dirty_since = self.ink_move = self.read_at = 0; self.has_text = False; self.miss = 0
        self.conf = 0; self.last = ""; self.retry = False                  # số lần liên tiếp đọc ra y như nhau; chữ đọc lần cuối
        self.rows = []; self.sent = False              # khung các dòng đọc lần cuối; đã phát chữ (không bị coi là mẩu đuôi)?

class CaptureWorker(QThread):
    """Theo dõi nhiều vùng theo thứ tự ưu tiên. Mỗi vùng chỉ tốn chụp + chữ ký (~1-3ms); OCR chỉ khi vùng đó đổi rồi đứng yên.
    Vùng có "yield": vùng ưu tiên cao hơn đang có chữ thì chỉ theo dõi, không OCR (vùng trên hết chữ thì OCR bù ngay).
    Không nhường vùng chồng lên nó: chữ của vùng dưới có thể tràn sang vùng trên, vùng trên chỉ đọc được 1 mẩu (app chọn câu đầy đủ)."""
    text_ready = Signal(int, str, str)   # chỉ số vùng trong cfg["regions"], speaker, text (rỗng = vùng hết chữ)
    status = Signal(str)
    error = Signal(str)

    def __init__(self, cfg):
        super().__init__(); self.cfg = cfg; self.running = True; self.paused = False
        self.force = False; self.reload_engine = False; self.snapshot_req = None

    def stop(self): self.running = False; self.wait(3000)

    def _engine(self):
        try:
            e = ocr.create(self.cfg["ocr_engine"], self.cfg["ocr_lang"]); self.status.emit(f"OCR: {e.name}"); return e
        except Exception as ex:
            self.error.emit(tr("ocr.couldnt_start_ocr_eng_e", eng=self.cfg["ocr_engine"], e=ex)); return None

    def _ocr(self, eng, img, sure=False, t=None):
        """-> (tên nhân vật tự tách theo màu, thoại); t = _Track của vùng thoại, None = chỉ đọc chữ."""
        s = float(self.cfg["ocr_scale"] or 1)
        if abs(s - 1) > 0.01: img = ocr._resize(img, s)
        if t is None or not hasattr(eng, "read"): return "", join_lines(eng.recognize(img))
        name, lines, col, t.rows = eng.read(img, sure, t.name_col)
        t.rows = [tuple(v / s for v in b) for b in t.rows]
        if col is not None: t.name_col = col
        return name, join_lines(lines)

    def _name_shown(self, sct, sr, regs, self_split=False):
        """Vùng tên đè lên vùng thoại thì có lúc chứa thoại: chỉ coi là tên khi là chữ vàng. Vùng tên nằm riêng: luôn là tên."""
        return not any(overlaps(sr, r) for _, r in regs) or not self_split and strip_name(grab(sct, sr), sr, sr)[1]

    def _scan(self, sct, eng, regs, tracks, force):
        """1 lượt qua các vùng (đã theo thứ tự ưu tiên)."""
        thr, st_ms = self.cfg["diff_threshold"], self.cfg["stable_ms"]; busy = []      # vùng trên đang có chữ
        for i, r in regs:
            t = tracks.setdefault((i, r["x"], r["y"], r["w"], r["h"]), _Track())
            img = grab(sct, r); sig = signature(img); ik = ink(img); now = time.time(); ms = lambda since: (now - since) * 1000
            if changed(sig, t.prev, thr): t.last_move = now                # so với khung ngay trước: còn đang chạy chữ?
            if not (same_ink(ik, t.ink) or ik is None and t.ink is None): t.ink_move = now
            t.prev, t.ink = sig, ik
            # so với khung đã OCR: nền nhấp nháy rồi về y cũ -> khỏi OCR lại; chữ đổi dù ít -> OCR lại
            dirty = changed(sig, t.last_ocr, thr); same = same_ink(ik, t.ink_ocr)
            if not dirty: t.dirty_since = 0
            elif not t.dirty_since: t.dirty_since = now
            if r.get("yield", True) and any(not overlaps(u, r) for u in busy): continue     # vùng trên (không chồng) đang có thoại -> chỉ theo dõi
            still = ms(t.last_move) >= st_ms                                # cả ảnh đứng yên
            ink_still = (ik is not None or t.ink_ocr is not None) and ms(t.ink_move) >= st_ms      # nền động: chữ trắng đứng yên, hoặc vừa biến mất (đọc lại ngay để nhả vùng dưới)
            # nền động không bao giờ đứng yên -> vẫn OCR sau 1 lúc; OCR ra rỗng thì giãn dần 1s -> 2s -> 4s -> 8s
            stuck = t.dirty_since and ms(t.dirty_since) >= max(1000, 3 * st_ms) * 2 ** min(t.miss, 3)
            if same and not still:                               # chỉ nền đổi, chữ vẫn thế
                if t.has_text: stuck = ink_still = ms(t.read_at) >= min(SOFT_MS, 1000 * 2 ** t.conf)      # nền chói có thể làm OCR sai: kiểm lại sau 1s, khớp thì giãn 2s -> 4s
                else: ink_still = False                          # đã đọc ra rỗng: không đọc đi đọc lại, để nhịp giãn dần (stuck) lo
            if force or t.retry or (dirty and (still or ink_still or stuck)):
                t.last_ocr, t.ink_ocr, t.dirty_since, t.read_at = sig, ik, 0, now
                sr = self.cfg["speaker_region"]; self_split = hasattr(eng, "read")      # engine tự tách tên theo màu: không xóa gì trong ảnh (vùng tên đặt lệch lên thoại sẽ mất chữ)
                im, named = (img, False) if self_split else strip_name(img, r, sr)
                auto, text = self._ocr(eng, im, len(regs) > 1, t)
                # câu ngắn đi mà vẫn giống câu cũ = OCR hụt giữa lúc chữ đang chạy: đọc lại ngay lượt sau (1 lần), chưa phát
                t.retry = not force and not t.retry and not still and has_text(text) and len(text) < len(t.last) * 0.95 and fuzz.partial_ratio(text, t.last) >= 70
                if t.retry: busy.append(r); continue
                t.has_text = has_text(text)
                t.conf = t.conf + 1 if t.has_text and fuzz.ratio(text, t.last) >= 95 else 0; t.last = text
                t.miss = 0 if t.has_text or still else t.miss + 1
                spk = auto or self._ocr(eng, grab(sct, sr))[1] if auto or t.has_text and sr and (named or i == regs[0][0] and self._name_shown(sct, sr, regs, self_split)) else ""
                others = [(j, u, tracks[k]) for j, u in regs if j != i and (k := (j, u["x"], u["y"], u["w"], u["h"])) in tracks]
                if t.has_text and any(o.has_text and is_tail(t.rows, r, o.rows, u) for _, u, o in others): spk = text = ""      # vùng khác thấy cả câu
                t.sent = bool(text); self.text_ready.emit(i, spk, text)               # đọc lúc chữ chưa chạy hết cũng phát: câu đủ sẽ thay câu dở (App._grown)
                for j, u, o in others:                           # vùng đọc trước đó hóa ra chỉ thấy đuôi câu này -> rút lại
                    if t.sent and o.sent and is_tail(o.rows, u, t.rows, r): o.sent = False; self.text_ready.emit(j, "", "")
            if t.has_text: busy.append(r)

    def run(self):
        sct = open_sct(); eng = self._engine(); tracks = {}; waiting = False
        while self.running:
            t0 = time.time()
            try:
                if self.reload_engine: self.reload_engine = False; eng = self._engine()
                regs = active_regions(self.cfg)
                if self.snapshot_req and regs:
                    from PIL import Image
                    Image.fromarray(grab(sct, regs[0][1])).save(self.snapshot_req); self.status.emit(tr("ocr.saved_region_image_path", path=self.snapshot_req)); self.snapshot_req = None
                if self.paused or not regs or eng is None:
                    time.sleep(0.2); continue
                if not winapp.is_target(self.cfg["target_app"]):          # đang ở app khác -> không chụp
                    if not waiting: waiting = True; self.status.emit(tr("ocr.waiting_for_app", app=self.cfg["target_app"]))
                    time.sleep(0.3); continue
                if waiting: waiting = False; self.status.emit("")
                keys = {(i, r["x"], r["y"], r["w"], r["h"]) for i, r in regs}
                for k in [k for k in tracks if k not in keys]: del tracks[k]     # vùng bị xóa / sửa
                force, self.force = self.force, False
                self._scan(sct, eng, regs, tracks, force)
            except Exception as ex:
                self.error.emit(tr("ocr.capture_ocr_error_e", e=ex)); traceback.print_exc(); time.sleep(1)
            time.sleep(max(0.02, self.cfg["interval_ms"] / 1000 - (time.time() - t0)))
        sct.close()
