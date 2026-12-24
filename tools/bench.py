"""Đo tốc độ từng khâu: chụp -> dò thay đổi -> OCR -> sửa chữ dính -> tra sub / glossary. Chạy: .venv\\Scripts\\python tools/bench.py [--net]
Ảnh thoại tự vẽ (không cần mở game). --net: đo thêm Google dịch (gửi vài câu mẫu)."""
import difflib, random, sys, time, statistics as st
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from gamesub import engines
engines.setup()
import numpy as np
from PIL import Image, ImageDraw, ImageFont
from gamesub import capture as cap, ocr
from gamesub.matcher import SubIndex
from gamesub.spacing import Spacer
from gamesub.textnorm import join_lines, norm

TEXTS = {"ngắn": ["Search every corner!"],
         "1 dòng": ["We must reach the ancient city before the dawn comes."],
         "2 dòng": ["The Lament has taken so much from us, but the people of Jinzhou", "will never abandon the ones who are still waiting for them."],
         "3 dòng": ["If the frequency you heard back then was truly hers, then we have", "no choice but to follow it, even if it leads us to the very end of", "the Black Shores and the silence beyond."]}

def scene(lines, w=690, h=107, seed=1):
    """Nền tối loang + chữ trắng căn giữa, cỡ như thoại game 1600x900."""
    rng = np.random.default_rng(seed); small = rng.integers(5, 90, (6, 24, 3), np.uint8); small[..., 2] += 40
    im = Image.fromarray(small).resize((w, h), Image.BICUBIC); d = ImageDraw.Draw(im)
    try: f = ImageFont.truetype("segoeui.ttf", 21)
    except OSError: f = ImageFont.load_default(size=20)
    for i, l in enumerate(lines): d.text(((w - d.textlength(l, font=f)) / 2, 6 + i * 30), l, (238, 238, 238), font=f)
    return np.asarray(im)

def timed(fn, n=10):
    fn(); ts, cs = [], []
    for _ in range(n): c, t = time.process_time(), time.perf_counter(); fn(); ts.append(time.perf_counter() - t); cs.append(time.process_time() - c)
    return st.median(ts) * 1000, max(ts) * 1000, st.mean(cs) * 1000

def row(name, r, extra=""): print(f"  {name:<34} {r[0]:8.2f} ms   max {r[1]:8.2f}   CPU {r[2]:8.1f}   {extra}")

def main():
    print("== Chụp + dò thay đổi (mỗi vùng, mỗi chu kỳ)")
    sct = cap.open_sct(); r = {"x": 300, "y": 300, "w": 690, "h": 107}; img = scene(TEXTS["2 dòng"])
    row("grab 690x107", timed(lambda: cap.grab(sct, r), 60)); row("signature", timed(lambda: cap.signature(img), 100))
    row("strip_name", timed(lambda: cap.strip_name(img, {"x": 0, "y": 0}, {"x": 60, "y": 0, "w": 560, "h": 40}), 100))
    print("== OCR (đúng = giống câu gốc, bỏ khoảng trắng)")
    for name in ("rapidocr", "windows"):
        try: e = ocr.create(name, "en-US")
        except Exception as ex: print("  bỏ qua", name, ex); continue
        for s in (0.75, 1.0, 1.5):
            for k, ls in TEXTS.items():
                im = scene(ls); im = ocr._resize(im, s) if s != 1 else im; out = join_lines(e.recognize(im))
                acc = difflib.SequenceMatcher(None, norm(" ".join(ls)).replace(" ", ""), norm(out).replace(" ", "")).ratio()
                row(f"{name} x{s} {k}", timed(lambda: e.recognize(im), 8), f"đúng {acc * 100:.0f}%")
    print("== Xử lý chữ")
    sp = Spacer(); t0 = time.perf_counter(); sp.fix("youfinallywoke"); print(f"  nạp wordninja (câu đầu tiên) {(time.perf_counter() - t0) * 1000:.0f} ms")
    line = " ".join(TEXTS["2 dòng"]); row("sửa chữ dính", timed(lambda: sp.fix(line.replace(" ", "")), 30))
    rnd = random.Random(1); words = (line + " " + " ".join(TEXTS["3 dòng"])).split()
    for n in (1000, 30000, 200000):
        ix = SubIndex(); pairs = [(" ".join(rnd.choices(words, k=rnd.randint(4, 30))) + ".", "x") for _ in range(n)]
        t0 = time.perf_counter(); ix.build(pairs); b = time.perf_counter() - t0
        row(f"tra sub {n:,} câu (không khớp)", timed(lambda: ix.match(line + " Wait! What is it?"), 15), f"dựng {b:.2f}s")
    from gamesub.db import DB
    import tempfile
    db = DB(Path(tempfile.mkdtemp()) / "b.db")
    for i in range(500): db.set_term(f"Term{i} Name", "x", "translate")
    row("glossary terms_in (500)", timed(lambda: db.terms_in(line), 20)); row("glossary term_spans (500)", timed(lambda: db.term_spans(line), 20))
    if "--net" in sys.argv:
        from gamesub import net; from gamesub.translator import google_free
        s = net.session(); print("== Google dịch")
        for i, t in enumerate([" ".join(v) for v in TEXTS.values()] * 2):
            t0 = time.perf_counter(); google_free(s, t, "vi", 15, {}); print(f"  lần {i + 1}: {(time.perf_counter() - t0) * 1000:.0f} ms")

if __name__ == "__main__": main()
