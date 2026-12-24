import json, sys, copy
from pathlib import Path

def app_dir() -> Path:
    return Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent

DATA_DIR = app_dir() / "data"
CFG_PATH = DATA_DIR / "settings.json"

DEFAULT_PROMPT = """Bạn là người dịch thoại game từ {src_lang} sang tiếng Việt.
- Văn phong tự nhiên, đúng xưng hô theo quan hệ nhân vật và ngữ cảnh các câu trước.
- Nhân vật chính: {player} ({gender}), xưng "tôi".
- {keep_rule}
- Chỉ trả về bản dịch của câu cần dịch, không giải thích, không ngoặc kép.
{glossary}"""

EXPLAIN_PROMPT = """Giải nghĩa ngắn gọn bằng tiếng Việt cho "{word}" trong câu: "{sentence}".
Định dạng:
/IPA/ (loại từ) nghĩa trong câu này
• Nghĩa phổ biến khác (nếu có, tối đa 2)
• Ví dụ ngắn kèm dịch"""

DEFAULTS = {
    "regions": [],                                    # vùng thoại theo thứ tự ưu tiên: {"x","y","w","h"} physical px + name/on/yield (xem region())
    "speaker_region": None,                           # vùng tên nhân vật, đi kèm vùng 1
    "ocr_engine": "windows", "ocr_lang": "en-US", "ocr_scale": 1.0,
    "interval_ms": 250, "stable_ms": 350, "diff_threshold": 3.0, "dedupe_ratio": 92,
    "src_lang": "tiếng Anh", "fix_spacing": True, "clear_on_empty": True,
    "target_app": "",                                 # chỉ chụp khi app này đang focus (vd. client-win64-shipping.exe); "" = mọi cửa sổ             # tách từ OCR dính liền
    # dịch
    "translate": True,                                # False = không dịch, chỉ hiện câu gốc để tra từ
    "dialog_engine": "google",                        # thoại: google / gemini_google / gemini
    "scan_engine": "ocr_google",                      # vùng chụp 📷: ocr_google / ocr_gemini / gemini_image
    "use_subs": True, "fuzzy_threshold": 86,
    "scan_use_subs": True,                            # vùng chụp 📷 cũng khớp bộ sub theo từng câu, câu không khớp mới dịch máy
    "gemini_key": "", "gemini_model": "gemini-2.5-flash-lite", "gemini_thinking_budget": 0,
    "stream": True, "context_lines": 4, "prompt": DEFAULT_PROMPT, "explain_prompt": EXPLAIN_PROMPT,
    "keep_terms": True,                               # không dịch tên riêng/thuật ngữ
    "timeout_s": 15, "cooldown_s": 30,
    # nhân vật
    "player_name": "Rover", "gender": "male", "name_tokens": ["{PlayerName}", "{Nickname}", "{PLAYER_NAME}"],
    # từ điển
    "dict_mode": "auto",                              # auto (offline → Google) / offline / google / online / llm
    "target_lang": "vi",                              # ngôn ngữ đích cho Google dịch (popup + câu)
    "dict_files": [], "hover_delay_ms": 250,
    "popup_trigger": "click",                         # click: bấm vào từ mới hiện nghĩa / hover: rê chuột là hiện
    # overlay
    "font_size": 17, "src_font_size": 13, "opacity": 0.82, "show_frame": True, "locked": False, "hide_from_capture": True, "show_speaker": True,
    "text_valign": "center",                          # vị trí chữ trong khung khi khung cao hơn chữ: top / center / bottom
    "line_gap": 0,                                    # khoảng cách thêm giữa câu gốc và bản dịch (px)
    "display": "both",                                # both / vi / vi_hover (rê chuột hiện câu gốc) / src_hover (rê chuột hiện bản dịch)
    "ui_lang": "",                                    # ngôn ngữ giao diện: "" = theo Windows / vi / en (đổi cần mở lại app)
    "term_mark": "hover",                             # gạch chân thuật ngữ glossary trong bản dịch (bấm vào hiện ghi chú): hover = chỉ khi overlay đang bấm được
                                                      # (rê chuột vào; đang khóa thì giữ phím mở khóa) / always / off
    "unlock_key": "Alt",                            # đang khóa: giữ phím/tổ hợp này (vd Alt, Ctrl+Shift, Mouse4) thì overlay nhận chuột; "" = tắt
    "check_updates": False,                           # khởi động: hỏi GitHub có bản mới không (báo ở khay); mặc định tắt
    "history_geom": None,                             # vị trí / cỡ bảng Lịch sử [x, y, w, h]
    "run_as_admin": False,                            # game chạy quyền admin -> GameSub cũng phải admin thì hotkey/giữ phím mới tới
    "toolbar": ["history", "pause", "translate", "rescan", "clear", "scan", "region", "show_region", "subs", "glossary", "vocab", "lock"],
    "toolbar_known": [],                              # nút toolbar đã có lúc lưu cài đặt: nút mới ra sau đó tự hiện (bỏ tick rồi thì thôi)
    "text_outline": 0,                                # độ dày viền chữ px (0 = tắt)
    "animations": True,                               # rê chuột vào overlay: nền giãn ra / toolbar hiện dần; False = hiện / ẩn ngay
    "auto_hide_s": 0,                                 # tự ẩn khi hết thoại sau N giây (0 = tắt)
    "click_through": False,                           # chuột xuyên qua overlay (bật/tắt bằng hotkey)
    "overlay_geom": None, "bg": "#101418", "fg": "#f2f2f2", "src_fg": "#9fb3c8", "accent": "#e8c26a",
    "hotkeys": {"toggle": "Ctrl+Alt+T", "region": "Ctrl+Alt+R", "pause": "Ctrl+Alt+P", "rescan": "Ctrl+Alt+S", "clickthrough": "Ctrl+Alt+C",
                "clear": "Ctrl+Alt+X", "translate": "Ctrl+Alt+D", "scan": "Ctrl+Alt+Q", "lock": "Ctrl+Alt+L"},   # Alt+phím trùng nhiều app
}

OLD_HOTKEYS = {"toggle": "Alt+T", "region": "Alt+R", "pause": "Alt+P", "rescan": "Alt+S", "clickthrough": "Alt+C",
               "clear": "Alt+X", "translate": "Alt+D", "scan": "Alt+Q", "lock": "Alt+L"}

OLD_TOOLBAR = ["prev", "next", "pause", "translate", "rescan", "clear", "scan", "region", "speaker", "subs", "glossary", "vocab", "lock"]

KEEP_ON_RESET = ("regions", "speaker_region", "gemini_key")   # khôi phục mặc định nhưng giữ vùng đã chọn + API key (tùy chọn)

MAX_REGIONS = 6

def region(r, **kw):
    """Chuẩn hóa 1 vùng thoại. name: tên hiển thị ("" = tên mặc định); on: đang dùng;
    yield: vùng ưu tiên cao hơn đang có chữ thì vùng này không OCR (chỉ theo dõi thay đổi, rẻ)."""
    d = {"name": "", "on": True, "yield": True}; d.update({k: v for k, v in (r or {}).items() if k in ("x", "y", "w", "h", "name", "on", "yield")}); d.update(kw)
    for k in ("x", "y", "w", "h"): d[k] = int(d.get(k) or 0)
    return d

def overlaps(a, b):
    """2 vùng (pixel vật lý) chồng lên nhau?"""
    return a["x"] < b["x"] + b["w"] and b["x"] < a["x"] + a["w"] and a["y"] < b["y"] + b["h"] and b["y"] < a["y"] + a["h"]

def active_regions(cfg):
    """[(chỉ số trong cfg["regions"], vùng)] các vùng đang bật, theo thứ tự ưu tiên."""
    return [(i, r) for i, r in enumerate(cfg["regions"] or []) if r.get("on", True) and r.get("w", 0) > 0 and r.get("h", 0) > 0]

class Config(dict):
    def __init__(self, path=None):
        super().__init__(copy.deepcopy(DEFAULTS)); self.path = Path(path or CFG_PATH)
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text("utf-8"))
                for k, v in data.items():
                    if k == "hotkeys" and isinstance(v, dict):    # hotkey còn để mặc định cũ (Alt+phím) -> lên mặc định mới
                        self[k].update({a: s for a, s in v.items() if s != OLD_HOTKEYS.get(a)})
                    elif k in DEFAULTS: self[k] = v
                if "regions" not in data and data.get("region"): self["regions"] = [data["region"]]     # bản cũ: 1 vùng
                self["regions"] = [region(r) for r in (self["regions"] or []) if isinstance(r, dict)][:MAX_REGIONS]
                if "display" not in data and data.get("show_source") is False: self["display"] = "vi"     # cài đặt cũ
                if "unlock_key" not in data and data.get("alt_unlock") is False: self["unlock_key"] = ""
                if self["term_mark"] not in ("hover", "always", "off"): self["term_mark"] = "hover"   # v0.3.2: "hold" (phím riêng)
                if "toolbar" in data:
                    known = data.get("toolbar_known") or OLD_TOOLBAR
                    order = DEFAULTS["toolbar"]; tb = self["toolbar"] = [k for k in self["toolbar"] if k in order]   # bỏ nút đã gỡ (speaker, prev/next -> history)
                    for k in order:                               # nút mới chèn ngay sau nút đứng trước nó (theo mặc định) đang hiện
                        if k in known or k in tb: continue
                        tb.insert(max((tb.index(x) + 1 for x in order[:order.index(k)] if x in tb), default=0), k)
            except Exception as e: print("settings.json lỗi, dùng mặc định:", e)

    def reset(self, keep=True):
        """Về cài đặt gốc (DEFAULTS). Bộ sub / glossary / sổ từ nằm trong gamesub.db, không bị ảnh hưởng."""
        kept = {k: copy.deepcopy(self[k]) for k in KEEP_ON_RESET} if keep else {}
        self.clear(); self.update(copy.deepcopy(DEFAULTS)); self.update(kept)

    def save(self):
        self["toolbar_known"] = list(DEFAULTS["toolbar"])
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self, ensure_ascii=False, indent=2), "utf-8")
