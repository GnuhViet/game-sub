import os, sys, time, json, tempfile
from pathlib import Path
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if sys.platform == "win32": os.environ.setdefault("QT_QPA_FONTDIR", os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts"))   # offscreen không có font hệ thống
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import numpy as np
from PySide6.QtCore import QCoreApplication
import gamesub.capture as cap
from gamesub.config import Config
from gamesub.db import DB
from gamesub.translator import Translator

def test_capture_waits_for_stable_text():
    q = QCoreApplication.instance() or QCoreApplication(sys.argv)
    frames = {"i": 0}
    def fake_grab(sct, r):                       # 0-5: chữ đang chạy (đổi liên tục), sau đó đứng yên
        frames["i"] += 1; img = np.zeros((40, 200, 3), np.uint8); img[:, : min(200, frames["i"] * 30)] = 255; return img
    class Eng:
        name = "fake"; calls = 0
        def recognize(self, img): Eng.calls += 1; return ["Hello", f"width {int((img.mean(axis=2) > 0).sum(axis=1)[0])}"]
    cap.grab = fake_grab; cap.ocr.create = lambda n, l: Eng()
    class FakeMss:
        def close(self): pass
    cap.open_sct = lambda: FakeMss()
    cfg = Config(Path(tempfile.mkdtemp()) / "s.json"); cfg.update(regions=[{"x": 0, "y": 0, "w": 200, "h": 40}], interval_ms=20, stable_ms=150)
    w = cap.CaptureWorker(cfg); got = []; w.text_ready.connect(lambda i, s, t: got.append(t)); w.start()
    end = time.time() + 1.2
    while time.time() < end: q.processEvents(); time.sleep(0.01)
    w.stop(); q.processEvents()
    assert got == ["Hello width 200"], got        # chỉ OCR 1 lần khi khung đã đủ & ổn định
    assert Eng.calls == 1

def test_capture_waits_for_target_app():
    """App khác đang focus -> không OCR; về game -> OCR."""
    q = QCoreApplication.instance() or QCoreApplication(sys.argv)
    fg = {"exe": "chrome.exe"}
    cap.winapp.is_target = lambda t: not t or fg["exe"] == t
    A = np.zeros((40, 200, 3), np.uint8); A[:, :100] = 255
    cap.grab = lambda sct, r: A
    class Eng:
        name = "fake"; calls = 0
        def recognize(self, img): Eng.calls += 1; return ["hi"]
    cap.ocr.create = lambda n, l: Eng()
    class FakeMss:
        def close(self): pass
    cap.open_sct = lambda: FakeMss()
    cfg = Config(Path(tempfile.mkdtemp()) / "s.json"); cfg.update(regions=[{"x": 0, "y": 0, "w": 200, "h": 40}], interval_ms=20, stable_ms=50, target_app="game.exe")
    w = cap.CaptureWorker(cfg); st = []; w.status.connect(st.append); w.start()
    def run(sec):
        end = time.time() + sec
        while time.time() < end: q.processEvents(); time.sleep(0.01)
    run(0.5); assert Eng.calls == 0 and "Chờ game.exe…" in st
    fg["exe"] = "game.exe"; run(0.5); w.stop(); assert Eng.calls == 1, Eng.calls

def test_capture_skips_same_frame():
    """Nền nhấp nháy rồi trở lại y như cũ -> không OCR lại; đổi sang khung mới thật -> OCR."""
    q = QCoreApplication.instance() or QCoreApplication(sys.argv)
    seq = {"i": 0}
    A = np.zeros((40, 200, 3), np.uint8); A[:, :100] = 255
    B = np.zeros((40, 200, 3), np.uint8); B[:, 100:] = 255
    C = np.zeros((40, 200, 3), np.uint8); C[10:30] = 200
    def fake_grab(sct, r):                       # A ổn định -> B thoáng qua -> A ổn định lại -> C
        seq["i"] += 1; i = seq["i"]
        return A if i < 15 else B if i < 17 else A if i < 32 else C
    class Eng:
        name = "fake"; calls = 0
        def recognize(self, img): Eng.calls += 1; return [f"frame {Eng.calls}"]
    cap.grab = fake_grab; cap.ocr.create = lambda n, l: Eng()
    class FakeMss:
        def close(self): pass
    cap.open_sct = lambda: FakeMss()
    cfg = Config(Path(tempfile.mkdtemp()) / "s.json"); cfg.update(regions=[{"x": 0, "y": 0, "w": 200, "h": 40}], interval_ms=20, stable_ms=100)
    w = cap.CaptureWorker(cfg); w.start()
    end = time.time() + 1.6
    while time.time() < end: q.processEvents(); time.sleep(0.01)
    w.stop()
    assert Eng.calls == 2, Eng.calls             # A và C; lần A quay lại bị bỏ qua

def test_capture_rereads_slow_typing_tail():
    """Chữ chạy chậm: OCR lúc câu còn dở, phần cuối hiện sau chỉ lệch ít (trung bình < ngưỡng) -> vẫn phải OCR lại câu đủ."""
    q = QCoreApplication.instance() or QCoreApplication(sys.argv)
    seq = {"i": 0}
    def frame(n):                                # nền tối, n "ký tự" sáng 4x10px trên 1 dòng (vùng 940x100 như thoại thật)
        img = np.full((100, 940, 3), 40, np.uint8)
        for k in range(n): img[40:50, 20 + k * 10: 24 + k * 10] = 230
        return img
    def fake_grab(sct, r):                       # 60 ký tự hiện ngay, đứng yên 10 khung (đủ stable), rồi 20 ký tự cuối
        seq["i"] += 1; i = seq["i"]
        return frame(60 if i < 12 else 80)
    class Eng:
        name = "fake"; calls = 0
        def recognize(self, img): Eng.calls += 1; return [f"chars {int((img[45, :, 0] > 100).sum() // 4)}"]
    cap.grab = fake_grab; cap.ocr.create = lambda n, l: Eng()
    class FakeMss:
        def close(self): pass
    cap.open_sct = lambda: FakeMss()
    assert float(np.abs(cap.signature(frame(60)) - cap.signature(frame(80))).mean()) < 3.0     # đúng ca cũ bỏ sót
    cfg = Config(Path(tempfile.mkdtemp()) / "s.json"); cfg.update(regions=[{"x": 0, "y": 0, "w": 940, "h": 100}], interval_ms=20, stable_ms=100)
    w = cap.CaptureWorker(cfg); got = []; w.text_ready.connect(lambda i, s, t: got.append(t)); w.start()
    end = time.time() + 1.0
    while time.time() < end: q.processEvents(); time.sleep(0.01)
    w.stop(); q.processEvents()
    assert got == ["chars 60", "chars 80"], got

def test_capture_detects_short_line_swap():
    """Câu ngắn A -> trống thoáng qua -> câu ngắn B cùng độ dài: lệch trung bình < ngưỡng nhưng vẫn phải OCR B (không để A đứng mãi)."""
    q = QCoreApplication.instance() or QCoreApplication(sys.argv)
    seq = {"i": 0}
    def frame(off):                              # 20 "ký tự" 4x10px, B lệch nửa ô chữ so với A
        img = np.full((100, 940, 3), 40, np.uint8)
        for k in range(20): img[40:50, 20 + off + k * 10: 24 + off + k * 10] = 230
        return img
    A, B, blank = frame(0), frame(5), np.full((100, 940, 3), 40, np.uint8)
    def fake_grab(sct, r):
        seq["i"] += 1; i = seq["i"]
        return A if i < 15 else blank if i < 17 else B
    class Eng:
        name = "fake"; calls = 0
        def recognize(self, img): Eng.calls += 1; return [f"line {Eng.calls}"]
    cap.grab = fake_grab; cap.ocr.create = lambda n, l: Eng()
    class FakeMss:
        def close(self): pass
    cap.open_sct = lambda: FakeMss()
    assert float(np.abs(cap.signature(A) - cap.signature(B)).mean()) < 3.0      # đúng ca cũ bỏ sót
    cfg = Config(Path(tempfile.mkdtemp()) / "s.json"); cfg.update(regions=[{"x": 0, "y": 0, "w": 940, "h": 100}], interval_ms=20, stable_ms=100)
    w = cap.CaptureWorker(cfg); w.start()
    end = time.time() + 1.2
    while time.time() < end: q.processEvents(); time.sleep(0.01)
    w.stop()
    assert Eng.calls == 2, Eng.calls             # A rồi B

def _multi_region(yield1):
    """Vùng 1 có chữ, vùng 2 cũng có chữ; sau ~30 lượt vùng 1 hết chữ. Trả về [(vùng, text)] theo thứ tự phát."""
    q = QCoreApplication.instance() or QCoreApplication(sys.argv)
    tick = {"i": 0}
    def img(v): a = np.zeros((40, 200, 3), np.uint8); a[10:30, 20:180] = v; return a
    def fake_grab(sct, r):
        if r["x"] == 0: tick["i"] += 1; return img(200) if tick["i"] < 30 else img(0)
        return img(100)
    class Eng:
        name = "fake"; calls = 0
        def recognize(self, im): Eng.calls += 1; v = int(im.max()); return [f"text {v}."] if v else []
    cap.grab = fake_grab; cap.ocr.create = lambda n, l: Eng()
    class FakeMss:
        def close(self): pass
    cap.open_sct = lambda: FakeMss(); cap.winapp.is_target = lambda t: True
    cfg = Config(Path(tempfile.mkdtemp()) / "s.json")
    cfg.update(regions=[{"x": 0, "y": 0, "w": 200, "h": 40}, {"x": 500, "y": 0, "w": 200, "h": 40, "yield": yield1}], interval_ms=20, stable_ms=100)
    w = cap.CaptureWorker(cfg); got = []; w.text_ready.connect(lambda i, s, t: got.append((i, t))); w.start()
    end = time.time() + 1.5
    while time.time() < end: q.processEvents(); time.sleep(0.01)
    w.stop(); q.processEvents()
    return got, Eng.calls

def test_capture_multi_region_priority():
    """Vùng 2 "nhường": vùng 1 còn chữ thì không OCR vùng 2; vùng 1 hết chữ -> OCR vùng 2 ngay. Không nhường: OCR cả 2."""
    got, calls = _multi_region(True)
    assert got == [(0, "text 200."), (0, ""), (1, "text 100.")] and calls == 3, (got, calls)
    got, calls = _multi_region(False)
    assert got == [(0, "text 200."), (1, "text 100."), (0, "")] and calls == 3, (got, calls)

def test_capture_overlap_no_yield():
    """Vùng 2 chồng lên vùng 1: chữ vùng 2 có thể tràn sang vùng 1 -> vùng 2 không nhường, vẫn OCR dù vùng 1 có chữ."""
    q = QCoreApplication.instance() or QCoreApplication(sys.argv)
    def img(v): a = np.zeros((40, 200, 3), np.uint8); a[10:30, 20:180] = v; return a
    cap.grab = lambda sct, r: img(200) if r["x"] == 0 else img(100)
    class Eng:
        name = "fake"; calls = 0
        def recognize(self, im): Eng.calls += 1; return [f"text {int(im.max())}"]
    cap.ocr.create = lambda n, l: Eng()
    class FakeMss:
        def close(self): pass
    cap.open_sct = lambda: FakeMss(); cap.winapp.is_target = lambda t: True
    cfg = Config(Path(tempfile.mkdtemp()) / "s.json")
    cfg.update(regions=[{"x": 0, "y": 0, "w": 200, "h": 40}, {"x": 150, "y": 0, "w": 200, "h": 40}], interval_ms=20, stable_ms=100)
    w = cap.CaptureWorker(cfg); got = []; w.text_ready.connect(lambda i, s, t: got.append((i, t))); w.start()
    end = time.time() + 0.8
    while time.time() < end: q.processEvents(); time.sleep(0.01)
    w.stop(); q.processEvents()
    assert got == [(0, "text 200"), (1, "text 100")], got

def test_short_line_not_lost():
    """Câu không có dấu kết biến mất rất nhanh: vẫn phát ra, trước tín hiệu hết chữ."""
    import types
    clk = [0.0]; real = cap.time; cap.time = types.SimpleNamespace(time=lambda: clk[0] + 100)
    def grab(sct, r): a = np.zeros((40, 200, 3), np.uint8); a[10:30, 20:60] = 230 if 0.2 < clk[0] < 0.7 else 0; return a
    class Eng:
        def recognize(self, im): return ["Black Shores"] if im.max() else []
    try:
        cap.grab = grab; cfg = Config(Path(tempfile.mkdtemp()) / "s.json"); cfg.update(stable_ms=150); w = cap.CaptureWorker(cfg); got = []; w.text_ready.connect(lambda i, s, t: got.append(t)); tr = {}
        while clk[0] < 3: w._scan(None, Eng(), [(0, {"x": 0, "y": 0, "w": 200, "h": 40})], tr, False); clk[0] += 0.05
    finally: cap.time = real
    assert [t for i, t in enumerate(got) if t or i] == ["Black Shores", ""], got

def test_strip_yellow_name():
    """Vùng tên đè lên vùng 2: tên chữ vàng bị xóa trước khi OCR; thoại trắng / từ tô vàng giữa câu / mảng nền vàng giữ nguyên."""
    from PIL import Image, ImageDraw, ImageFont
    Y, W = (255, 205, 60), (240, 240, 240); font = ImageFont.load_default(size=24)
    def scene(*parts):
        im = Image.new("RGB", (500, 150), (10, 12, 50)); d = ImageDraw.Draw(im)
        for x, y, s, col in parts: d.text((x, y), s, col, font=font)
        return np.array(im)
    r1, r2, zone = ({"x": 0, "y": 60, "w": 500, "h": 90}, {"x": 0, "y": 0, "w": 500, "h": 95}, {"x": 20, "y": 5, "w": 460, "h": 45})
    story = scene((60, 12, "Pursuer from the Order", Y), (60, 62, "Search every corner!", W))
    action = scene((60, 12, "We must reach the city", W), (60, 62, "before dawn.", W))
    crop = lambda im, r: im[r["y"]:r["y"] + r["h"], r["x"]:r["x"] + r["w"]]
    out, named = cap.strip_name(crop(story, r2), r2, zone)
    assert named and np.ptp(out[:55].reshape(-1, 3), axis=0).max() == 0 and (out[60:] == story[60:95]).all()
    assert not cap.strip_name(crop(story, r1), r1, zone)[1] and not cap.strip_name(crop(story, r2), r2, None)[1]
    mixed = scene((60, 12, "We must find", W), (240, 12, "Phrolova", Y))
    block = scene(); block[10:40, 100:300] = Y
    for im in (action, mixed, block):
        out, named = cap.strip_name(crop(im, r2), r2, zone); assert not named and (out == crop(im, r2)).all()
    # cả lượt quét: vùng 2 mất tên, tên vào ô speaker; lúc action thoại không bị coi là tên
    class Eng:
        def recognize(self, im): return [["name" if (im.max(axis=(0, 1)) - im.min(axis=(0, 1)))[2] < 100 else "white text"][0]]
    cfg = Config(Path(tempfile.mkdtemp()) / "s.json"); cfg.update(regions=[r1, r2], speaker_region=zone)
    for im, want in ((story, [(0, "name", "white text"), (1, "name", "white text")]), (action, [(0, "", "white text"), (1, "", "white text")])):
        cap.grab = lambda sct, r, im=im: crop(im, r).copy()
        w = cap.CaptureWorker(cfg); got = []; w.text_ready.connect(lambda i, s, t: got.append((i, s, t)))
        w._scan(None, Eng(), [(0, r1), (1, r2)], {}, True); assert got == want, got

def test_typing_text():
    """Đồng hồ ảo: câu dài chữ chạy > 2s, ngắt ở dấu phẩy, nền tĩnh / nền động -> câu đủ ra nhanh, các bản dở trước đó đều được App thay tại chỗ."""
    from gamesub.app import App; from gamesub.textnorm import norm
    import types
    from PIL import Image, ImageDraw, ImageFont
    font = ImageFont.load_default(size=20); rng = np.random.default_rng(3)
    big = np.asarray(Image.fromarray(rng.integers(5, 120, (14, 60, 3), np.uint8)).resize((1800, 300), Image.BICUBIC))
    lines = ["If the frequency you heard back then was hers, then we", "have no choice but to follow it, even if it leads us to", "the very end of the Black Shores."]; full = " ".join(lines)
    ts, t = [], 0.3
    for ch in "".join(lines): t += 1 / 40; ts.append(t); t += 0.4 if ch == "," else 0
    real = cap.time
    try:
        for moving in (False, True):
            clk = [0.0]; vis = [""]; n = [0]
            def grab(sct, r):
                k = sum(x <= clk[0] for x in ts); ox = int(80 * clk[0]) if moving else 0; o = []
                im = Image.fromarray(big[60:167, ox:ox + 690]); d = ImageDraw.Draw(im)
                for i, l in enumerate(lines): p = l[:max(0, k)]; k -= len(l); o.append(p); d.text((20, 6 + i * 30), p, (240, 240, 240), font=font)
                vis[0] = " ".join(x for x in o if x); return np.asarray(im)
            class Eng:
                def recognize(self, im): n[0] += 1; v = vis[0]; clk[0] += 0.3; return [v] if v else []
            cap.grab = grab; cap.time = types.SimpleNamespace(time=lambda: clk[0] + 100)
            cfg = Config(Path(tempfile.mkdtemp()) / "s.json"); cfg.update(stable_ms=150); w = cap.CaptureWorker(cfg); got = []
            w.text_ready.connect(lambda i, s, x: x and got.append((clk[0], x))); tracks = {}
            while clk[0] < ts[-1] + 3: w._scan(None, Eng(), [(0, {"x": 0, "y": 0, "w": 690, "h": 107})], tracks, False); clk[0] += 0.1
            first = next(at for at, x in got if x == full); part = [x for _, x in got if x != full]
            assert first - ts[-1] < 0.9 and all(full.startswith(x) and App._grown(norm(x), norm(full)) for x in part), (moving, got, ts[-1], n)
    finally: cap.time = real

def test_garbage_does_not_block():
    """Vùng 1 chỉ có mũi tên / nửa dòng chữ bị cắt -> coi như trống, vùng 2 vẫn được đọc. 1 vùng thì giữ nguyên chữ đọc được."""
    from gamesub.ocr import RapidOcr
    box = lambda y0, y1: [[0, y0], [90, y0], [90, y1], [0, y1]]
    e = RapidOcr.__new__(RapidOcr); rows = []; e._items = lambda im: list(rows); im = np.zeros((90, 100, 3), np.uint8)
    def sure(*r): rows[:] = r; return e.recognize(im, sure=True)
    assert sure((box(0, 56), "DoC", .78)) == [] and sure((box(0, 14), "Iieveidskeuiui.", .84)) == []
    assert e.recognize(im) == ["Iieveidskeuiui."]
    assert sure((box(14, 44), "They snuck out", .99), (box(81, 90), "Line", .67)) == ["They snuck out"]
    assert sure((box(0, 30), "Tight box.", .97)) == ["Tight box."] and sure((box(14, 44), "Eight", .89)) == ["Eight"]
    class Eng:
        name = "rapidocr"
        def read(self, im, sure=False, name_col=None): return "", (["real line"] if im.max() > 200 else [] if sure else ["DoC"]), None, []
    r1, r2 = {"x": 0, "y": 60, "w": 200, "h": 40}, {"x": 0, "y": 0, "w": 200, "h": 60}
    cap.grab = lambda sct, r: np.full((r["h"], r["w"], 3), 100 if r is r1 else 240, np.uint8)
    cfg = Config(Path(tempfile.mkdtemp()) / "s.json"); cfg.update(regions=[r1, r2]); w = cap.CaptureWorker(cfg); got = []
    w.text_ready.connect(lambda i, s, t: got.append((i, t)))
    w._scan(None, Eng(), [(0, r1), (1, r2)], {}, True); assert got == [(0, ""), (1, "real line")], got
    got.clear(); w._scan(None, Eng(), [(0, r1)], {}, True); assert got == [(0, "DoC")], got

def test_tail_region():
    """Vùng 1 chỉ thấy đuôi câu, vùng 2 thấy đủ: vùng 1 im, dù OCR 2 vùng lệch chữ nhau; thứ tự đọc nào cũng vậy. Câu nằm thấp quá vùng 2: vùng 1 nói."""
    r1, r2 = {"x": 0, "y": 90, "w": 900, "h": 150}, {"x": 40, "y": 0, "w": 800, "h": 140}; row = lambda y, x=200: (x, y, x + 400, y + 26)
    L = {"cur": [], "n": 0}                                       # các dòng trên màn hình: y tuyệt đối
    cap.grab = lambda sct, r: np.full((r["h"], r["w"], 3), 50 + 10 * (L["n"] % 15), np.uint8) + (np.uint8(1) if r is r1 else np.uint8(0))
    class Eng:
        name = "rapidocr"
        def read(self, im, sure=False, name_col=None):
            r = r1 if im[0, 0, 0] % 10 == 1 else r2; ys = [y for y in L["cur"] if r["y"] <= y and y + 26 <= r["y"] + r["h"]]
            return "", [f"{'xk' if r is r1 else 'line'} {y}" for y in ys], None, [row(y - r["y"], 200 - r["x"]) for y in ys]
    cfg = Config(Path(tempfile.mkdtemp()) / "s.json"); cfg.update(regions=[r1, r2]); w = cap.CaptureWorker(cfg); st = {}; tracks = {}
    w.text_ready.connect(lambda i, s, t: st.__setitem__(i, t))
    def show(*ys): L["cur"] = ys; L["n"] += 1; w._scan(None, Eng(), [(0, r1), (1, r2)], tracks, True); return st.get(0, ""), st.get(1, "")
    assert show(30, 62, 94) == ("", "line 30 line 62 line 94")               # vùng 1 đọc trước rồi bị rút lại
    assert show(30, 62, 96) == ("", "line 30 line 62 line 96")               # lần sau: im ngay
    assert show(94, 126, 158) == ("xk 94 xk 126 xk 158", "line 94")           # vùng 1 mới là vùng thấy đủ
    assert show(20) == ("", "line 20") and show() == ("", "")
    assert cap.is_tail([(760, 5, 785, 24)], r1, [row(5), (720, 95, 745, 114)], r2)                 # chữ vụn ở nền không đè câu thoại
    assert not cap.is_tail([row(5)], r1, [row(5)], dict(r2, y=500)) and not cap.is_tail([row(5)], r1, [(0, 0, 90, 8)], r2)

def test_bad_read_is_rechecked():
    """Nền động, chữ trắng không đổi, lần đọc đầu bị nền chói làm sai -> đọc lại trong ~1s; đã khớp thì giãn ra. Vùng rỗng không bị đọc liên tục."""
    import types
    clk = [0.0]; rng = np.random.default_rng(4); big = np.repeat(np.repeat(rng.integers(0, 140, (4, 80, 3), np.uint8), 20, 0), 20, 1)
    def grab(sct, r):
        o = int(clk[0] * 90); im = big[:80, o:o + 400].copy(); im[30:44, 40:300:6] = im[30:44, 41:300:6] = 240; return im
    real = cap.time; cap.grab = grab; cap.time = types.SimpleNamespace(time=lambda: clk[0] + 100)
    try:
        for empty in (False, True):
            clk[0] = 0.0; at = []
            class Eng:
                def recognize(self, im): at.append(round(clk[0], 1)); return [] if empty else ["g@rb1ed w0rds" if len(at) == 1 else "the real line"]
            cfg = Config(Path(tempfile.mkdtemp()) / "s.json"); cfg.update(stable_ms=150); w = cap.CaptureWorker(cfg); got = []; tracks = {}
            w.text_ready.connect(lambda i, s, t: got.append((clk[0], t)))
            while clk[0] < 12: w._scan(None, Eng(), [(0, {"x": 0, "y": 0, "w": 400, "h": 80})], tracks, False); clk[0] += 0.1
            if empty: assert len(at) <= 6, at
            else: assert next(u for u, t in got if t == "the real line") - at[0] < 1.3 and len(at) <= 6, at
    finally: cap.time = real

def test_short_misread_is_retried():
    """Chữ đang chạy trên nền động, 1 lần OCR hụt mất nửa câu -> không phát bản hụt, đọc lại ngay; câu ngắn hơn thật thì vẫn phát."""
    import types
    clk = [0.0]; rng = np.random.default_rng(5); full = "the keepers of the harbor lit every lantern and waited for ships"; n = [0]
    cap.grab = lambda sct, r: rng.integers(0, 140, (80, 400, 3)).astype(np.uint8)
    class Eng:
        def recognize(self, im): n[0] += 1; return [full if n[0] in (1, 3) else "harbor lit ev3ry lantrn" if n[0] == 2 else "No."]
    real = cap.time; cap.time = types.SimpleNamespace(time=lambda: clk[0] + 100)
    try:
        cfg = Config(Path(tempfile.mkdtemp()) / "s.json"); cfg.update(stable_ms=150); w = cap.CaptureWorker(cfg); got = []; tracks = {}
        w.text_ready.connect(lambda i, s, t: got.append(t))
        while clk[0] < 5: w._scan(None, Eng(), [(0, {"x": 0, "y": 0, "w": 400, "h": 80})], tracks, False); clk[0] += 0.1
    finally: cap.time = real
    assert got[:3] == [full, full, "No."], got

def test_misplaced_name_zone():
    """Engine tự tách tên: vùng tên khoanh nhầm lên thoại (chữ ngả vàng) không làm mất chữ, không đọc thoại thành tên."""
    seen = []
    class Eng:
        name = "rapidocr"
        def read(self, im, sure=False, name_col=None): seen.append(im.copy()); return "", ["a warm line"], None, [(20, 20, 380, 46)]
    r, zone = {"x": 0, "y": 0, "w": 400, "h": 80}, {"x": 100, "y": 10, "w": 200, "h": 50}
    im = np.full((80, 400, 3), 20, np.uint8); im[22:44, 20:380:6] = im[22:44, 21:380:6] = (255, 240, 180)
    cap.grab = lambda sct, q: im[q["y"]:q["y"] + q["h"], q["x"]:q["x"] + q["w"]].copy()
    cfg = Config(Path(tempfile.mkdtemp()) / "s.json"); cfg.update(regions=[r], speaker_region=zone); w = cap.CaptureWorker(cfg); got = []
    w.text_ready.connect(lambda i, s, t: got.append((s, t))); w._scan(None, Eng(), [(0, r)], {}, True)
    assert got == [("", "a warm line")] and len(seen) == 1 and (seen[0] == im).all(), got

def test_auto_name_color():
    """Tự tách tên theo màu khác thoại (màu nào cũng được, không cần vùng tên); cùng màu / dòng dài / có dấu kết câu thì giữ nguyên."""
    from PIL import Image, ImageDraw, ImageFont
    from gamesub.ocr import split_name
    font = ImageFont.load_default(size=24); W = (238, 232, 222)
    def go(rows, last=None):
        im = Image.new("RGB", (600, 40 * len(rows) + 10), (20, 30, 50)); d = ImageDraw.Draw(im); items = []
        for i, (t, c) in enumerate(rows):
            y = 5 + 40 * i; d.text((100, y), t, c, font=font); x1 = 100 + d.textlength(t, font=font); items.append(([[100, y], [x1, y], [x1, y + 32], [100, y + 32]], t, .98))
        return split_name(np.array(im), items, last)
    talk = [("When I recited my oath, I", W), ("dreamed of the sea.", W)]
    for col in ((244, 237, 180), (255, 205, 60), (120, 200, 255), (140, 240, 150), (255, 130, 130)):
        name, lines, c = go([("Anna", col)] + talk); assert name == "Anna" and len(lines) == 2, col
        assert go([("Rover", col)], c)[:2] == ("Rover", []) and go([("Rover", col)])[:2] == ("", ["Rover"])      # chỉ mới hiện tên
        assert go([("Hello there", W)], c)[:2] == ("", ["Hello there"])
    assert go([("Hello there", W)] + talk)[0] == "" and go([("Wait!", (244, 237, 180))] + talk)[0] == "" and go([])[:2] == ("", [])
    assert go([("A long yellow line that is clearly speech", (244, 237, 180))] + talk)[0] == ""

def test_text_gone_on_moving_background():
    """Chữ biến mất trên nền động: báo trống ngay (~stable_ms), không đợi 2s."""
    import types
    clk = [0.0]; rng = np.random.default_rng(2); big = np.repeat(np.repeat(rng.integers(0, 140, (4, 60, 3), np.uint8), 20, 0), 20, 1)
    def grab(sct, r):
        o = int(clk[0] * 90); im = big[:80, o:o + 400].copy()
        if clk[0] < 1: im[30:44, 40:300:6] = im[30:44, 41:300:6] = 240
        return im
    class Eng:
        def recognize(self, im): return ["old line"] if im.max() > 200 else []
    real = cap.time; cap.grab = grab; cap.time = types.SimpleNamespace(time=lambda: clk[0] + 100)
    try:
        cfg = Config(Path(tempfile.mkdtemp()) / "s.json"); cfg.update(stable_ms=150); w = cap.CaptureWorker(cfg); got = []; tracks = {}
        w.text_ready.connect(lambda i, s, t: got.append((clk[0], t)))
        while clk[0] < 3: w._scan(None, Eng(), [(0, {"x": 0, "y": 0, "w": 400, "h": 80})], tracks, False); clk[0] += 0.1
    finally: cap.time = real
    gone = [at for at, t in got if not t]; assert got[0][1] == "old line" and gone and gone[0] < 1.5, got

def test_capture_backoff_on_empty_noise():
    """Nền động (không bao giờ đứng yên), OCR ra rỗng: OCR thưa dần 1s -> 2s -> 4s -> 8s thay vì mỗi 1s."""
    import types
    clock = [0.0]; rng = np.random.default_rng(1)
    cap.grab = lambda sct, r: rng.integers(0, 255, (40, 200, 3), dtype=np.uint8)
    class Eng:
        calls = 0
        def recognize(self, im): Eng.calls += 1; return []
    real = cap.time; cap.time = types.SimpleNamespace(time=lambda: clock[0], sleep=real.sleep)
    try:
        cfg = Config(Path(tempfile.mkdtemp()) / "s.json"); cfg.update(regions=[{"x": 0, "y": 0, "w": 200, "h": 40}], stable_ms=350)
        w = cap.CaptureWorker(cfg); tracks = {}; regs = cap.active_regions(cfg)
        while clock[0] <= 15: w._scan(None, Eng(), regs, tracks, False); clock[0] += 0.25
    finally: cap.time = real
    assert Eng.calls == 3, Eng.calls             # ~1.3s, ~3.5s, ~7.8s (lần sau: ~16s)

class FakeResp:
    def __init__(self, lines, status=200, js=None): self.lines, self.status_code, self._js, self.text = lines, status, js, ""
    def iter_lines(self, decode_unicode=True): return iter(self.lines)
    def json(self): return self._js

def test_streaming_parsers():
    cfg = Config(Path(tempfile.mkdtemp()) / "s.json"); db = DB(Path(tempfile.mkdtemp()) / "t.db"); tr = Translator(cfg, db)
    cfg.update(gemini_key="k", dialog_engine="gemini")
    sse = [f"data: {json.dumps({'candidates': [{'content': {'parts': [{'text': t}]}}]})}" for t in ("Xin ", "chào.")]
    sent = {}
    def post(url, **kw): sent["url"], sent["json"] = url, kw["json"]; return FakeResp(sse)
    tr.s.post = post; parts = []
    out = tr.translate("Hello.", "Yangyang", [], parts.append)
    assert out[:2] == ("Xin chào.", "gemini") and parts == ["Xin ", "Xin chào."] and "streamGenerateContent" in sent["url"]
    assert sent["json"]["generationConfig"]["thinkingConfig"] == {"thinkingBudget": 0} and "Yangyang: Hello." in sent["json"]["contents"][0]["parts"][0]["text"]
    # 429 -> cooldown; chỉ Gemini thì báo lỗi
    tr.s.post = lambda url, **kw: FakeResp([], 429)
    try: tr.translate("x", "", [], None); assert False
    except Exception as e: assert "429" in str(e) and tr.cool["gemini"] > time.time()
    # Gemini lỗi/cooldown -> Google; engine riêng cho vùng chụp; chọn Google thì không gọi Gemini
    tr.google = lambda text: "Bản Google"; tr.db.cache_get = lambda k: None      # tắt cache để thử từng engine
    r = tr.translate("x", "", [], None, engine="ocr_gemini"); assert r[:2] == ("Bản Google", "google") and "Gemini lỗi" in r[2], r
    cfg["dialog_engine"] = "gemini_google"; assert tr.translate("x")[1] == "google"
    tr.cool.clear(); calls = []; tr.gemini = lambda *a, **k: calls.append(1) or "AI"
    cfg["dialog_engine"] = "google"; assert tr.translate("x") == ("Bản Google", "google", "") and not calls
    assert tr.translate("x", engine="ocr_gemini") == ("AI", "gemini", "")

def test_google_fallback_and_cache():
    import gamesub.translator as T
    calls = []
    class S:
        def get(self, url, params=None, timeout=None):
            calls.append(url)
            if "translate.googleapis" in url: return FakeResp([], 429)
            return FakeResp([], 200, [["Xin chào", "en"]])
    assert T.google_free(S(), "Hello", "vi", 5, {}) == "Xin chào" and len(calls) == 2      # 429 -> endpoint dự phòng
    cfg = Config(Path(tempfile.mkdtemp()) / "s.json"); db = DB(Path(tempfile.mkdtemp()) / "t.db"); tr = Translator(cfg, db)
    n = []; tr.google = lambda text: n.append(1) or "Bản dịch"
    assert tr.translate("Same line.") == ("Bản dịch", "google", "") and tr.translate("Same line.") == ("Bản dịch", "google", "") and len(n) == 1

if __name__ == "__main__":
    test_capture_waits_for_stable_text(); print("PASS capture"); test_capture_skips_same_frame(); print("PASS skip same frame"); test_capture_rereads_slow_typing_tail(); print("PASS typing tail"); test_capture_detects_short_line_swap(); print("PASS short line swap"); test_capture_waits_for_target_app(); print("PASS target app"); test_google_fallback_and_cache(); print("PASS google fallback + cache"); test_streaming_parsers(); print("PASS translate"); test_capture_multi_region_priority(); print("PASS multi region"); test_capture_backoff_on_empty_noise(); print("PASS backoff"); test_capture_overlap_no_yield(); print("PASS overlap no yield"); test_strip_yellow_name(); print("PASS strip name"); test_typing_text(); test_short_line_not_lost(); print("PASS typing text"); test_tail_region(); print("PASS tail region"); test_bad_read_is_rechecked(); print("PASS bad read rechecked"); test_short_misread_is_retried(); print("PASS misread retried"); test_misplaced_name_zone(); print("PASS misplaced zone"); test_auto_name_color(); print("PASS auto name color"); test_garbage_does_not_block(); print("PASS garbage does not block"); test_text_gone_on_moving_background(); print("PASS text gone")
