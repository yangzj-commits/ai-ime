"""
Floating prediction overlay — v3.9

变更（v3.9）：
  - 三层预测 Pills：N-gram(#1-4) + Ollama(橙色 LM) + Gemini(青色 AI)
  - 顶部 LM / API 双指示灯
  - 底部提示栏明确显示插入方式：「点击 pill 插入 · Tab 键插入第一个」
  - Tab 键快速插入：overlay 监听全局 Tab 事件（通过 on_tab_accept 回调）
    实际 Tab 捕获在 listener.py 处理，overlay 只负责调用 _accept(first)
"""

import sys
import tkinter as tk
from typing import Callable, List, Optional

C = {
    "bg":       "#1e1e2e",
    "surface":  "#313244",
    "surface2": "#45475a",
    "text":     "#cdd6f4",
    "subtext":  "#a6adc8",
    "blue":     "#89b4fa",
    "cyan":     "#89dceb",
    "ghost":    "#6c7086",
    "green":    "#a6e3a1",
    "red":      "#f38ba8",
    "yellow":   "#f9e2af",
    "peach":    "#fab387",
    "border":   "#585b70",
    "green_bg": "#1e3a2e",
    "peach_bg": "#2d1f0e",
}

_PLATFORM     = sys.platform
_DEFAULT_FONT = ("Segoe UI" if _PLATFORM == "win32"
                 else "SF Pro Text" if _PLATFORM == "darwin"
                 else "DejaVu Sans")

_DEFAULT_W       = 560
_DEFAULT_H       = 145
_DEFAULT_ALPHA   = 0.82
_DEFAULT_FONT_SZ = 14

_HIDE_AFTER_MS   = 4000
_FLASH_DURATION  = 1800
_STATUS_RESET_MS = 3000

_API_DOT_COLORS = {
    "idle": C["ghost"], "pending": C["yellow"],
    "ok":   C["green"], "error":   C["red"], "cache": C["blue"],
}
_API_DOT_LABELS = {
    "idle": "API", "pending": "API…",
    "ok":   "API ✓", "error": "API ✗", "cache": "API ⚡",
}
_LM_DOT_COLORS = {
    "unavailable": C["ghost"],  "idle":    C["ghost"],
    "pending":     C["peach"],  "ok":      C["green"],
    "error":       C["red"],    "cache":   C["blue"],
    "disabled":    C["border"],
}
_LM_DOT_LABELS = {
    "unavailable": "LM",  "idle":  "LM",
    "pending":     "LM…", "ok":    "LM ✓",
    "error":       "LM ✗","cache": "LM ⚡",
    "disabled":    "LM ○",
}


class Overlay:
    def __init__(
        self,
        on_accept:   Optional[Callable[[str], None]] = None,
        width:       int   = _DEFAULT_W,
        height:      int   = _DEFAULT_H,
        alpha:       float = _DEFAULT_ALPHA,
        font_size:   int   = _DEFAULT_FONT_SZ,
        font_family: str   = _DEFAULT_FONT,
    ):
        self._on_accept   = on_accept
        self._hide_job    = None
        self._flash_job   = None
        self._api_job     = None
        self._lm_job      = None
        self._api_blink   = None
        self._lm_blink    = None
        self._visible     = False
        self._paused      = False
        self._learn_count = 0
        self._alpha       = alpha
        self._w           = width
        self._h           = height
        self._font_size   = font_size
        self._font_family = font_family

        self._local_preds:  List[str] = []
        self._ollama_preds: List[str] = []
        self._ai_preds:     List[str] = []
        self._all_shown:    List[str] = []   # 当前显示的全部候选词（Tab 键用）
        self._api_state = "idle"
        self._lm_state  = "idle"

        self._build()

    # ── Build ──────────────────────────────────────────────────────

    def _build(self):
        self.root = tk.Tk()
        self.root.title("")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.attributes("-alpha", self._alpha)
        self.root.configure(bg=C["bg"])
        self.root.resizable(False, False)
        self.root.bind("<ButtonPress-1>", self._drag_start)
        self.root.bind("<B1-Motion>",     self._drag_move)
        self._build_ui()
        self._apply_geometry()
        self.root.withdraw()

    def _build_ui(self):
        fam  = self._font_family
        sz   = self._font_size
        sm   = max(sz - 3, 9)
        tiny = max(sz - 5, 8)

        # ── 顶部状态栏 ─────────────────────────────────────────────
        self._top_frame = tk.Frame(self.root, bg=C["bg"], pady=5)
        self._top_frame.pack(fill="x", padx=10)

        self._lang_var = tk.StringVar(value="EN")
        self._lang_lbl = tk.Label(
            self._top_frame, textvariable=self._lang_var,
            bg=C["blue"], fg=C["bg"],
            font=(fam, tiny, "bold"), padx=7, pady=2,
        )
        self._lang_lbl.pack(side="left")

        self._status_var = tk.StringVar(value="AI IME  ·  listening")
        self._status_lbl = tk.Label(
            self._top_frame, textvariable=self._status_var,
            bg=C["bg"], fg=C["ghost"], font=(fam, sm),
        )
        self._status_lbl.pack(side="left", padx=(10, 0))

        # Gemini 指示灯（最右）
        self._api_dot_var = tk.StringVar(value="API")
        self._api_dot_lbl = tk.Label(
            self._top_frame, textvariable=self._api_dot_var,
            bg=C["bg"], fg=C["ghost"],
            font=(fam, tiny, "bold"), padx=4, pady=1,
        )
        self._api_dot_lbl.pack(side="right")

        # Ollama 指示灯（API 左侧）
        self._lm_dot_var = tk.StringVar(value="LM")
        self._lm_dot_lbl = tk.Label(
            self._top_frame, textvariable=self._lm_dot_var,
            bg=C["bg"], fg=C["ghost"],
            font=(fam, tiny, "bold"), padx=4, pady=1,
        )
        self._lm_dot_lbl.pack(side="right")

        tk.Frame(self.root, bg=C["border"], height=1).pack(fill="x", padx=6)

        # ── Pills 区 ───────────────────────────────────────────────
        self._pills_frame = tk.Frame(self.root, bg=C["bg"], pady=7)
        self._pills_frame.pack(fill="x", padx=10)

        # ── 底部提示（插入说明）──────────────────────────────────────
        self._hint_var = tk.StringVar(value="")
        self._hint_lbl = tk.Label(
            self.root, textvariable=self._hint_var,
            bg=C["bg"], fg=C["ghost"],
            font=(fam, sm, "italic"), anchor="w",
        )
        self._hint_lbl.pack(fill="x", padx=14, pady=(0, 7))

    def _apply_geometry(self):
        self.root.update_idletasks()
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        x  = sw - self._w - 20
        y  = sh - self._h - 60
        self.root.geometry(f"{self._w}x{self._h}+{x}+{y}")

    # ── Drag ───────────────────────────────────────────────────────

    def _drag_start(self, e): self._dx = e.x; self._dy = e.y
    def _drag_move(self, e):
        x = self.root.winfo_x() + e.x - self._dx
        y = self.root.winfo_y() + e.y - self._dy
        self.root.geometry(f"+{x}+{y}")

    # ── Live style ─────────────────────────────────────────────────

    def set_size(self, w, h): self._w, self._h = w, h; self._apply_geometry()
    def set_alpha(self, a):
        self._alpha = max(0.3, min(1.0, a))
        self.root.attributes("-alpha", self._alpha)
    def set_font_size(self, s): self._font_size = s; self._rebuild_ui()
    def set_font_family(self, f): self._font_family = f; self._rebuild_ui()
    def _rebuild_ui(self):
        for w in self.root.winfo_children(): w.destroy()
        self._build_ui(); self.root.update_idletasks()

    # ══════════════════════════════════════════════════════════════
    #  Public API
    # ══════════════════════════════════════════════════════════════

    def set_initial_count(self, count: int):
        self._learn_count = count
        self._refresh_status_idle()

    def show_predictions(
        self,
        local:  List[str],
        ollama: List[str],
        ai:     List[str],
        lang:   str,
    ):
        if self._paused: return
        self._local_preds  = local
        self._ollama_preds = ollama
        self._ai_preds     = ai
        self._render_pills(lang)
        self._show()
        self._reschedule_hide()

    def accept_top(self):
        """Tab 键快速插入当前第一个候选词（由 listener 回调）。"""
        if self._all_shown and self._visible:
            self._accept(self._all_shown[0])

    def show_learned(self, preview: str, lang: str):
        self._learn_count += 1
        self._top_frame.configure(bg=C["green_bg"])
        self._status_lbl.configure(bg=C["green_bg"], fg=C["green"])
        self._status_var.set(f"✓ 已学习  ({lang.upper()})")
        if self._flash_job: self.root.after_cancel(self._flash_job)
        self._flash_job = self.root.after(_FLASH_DURATION, self._restore_status)

    # ── Gemini API 状态 ────────────────────────────────────────────

    def set_api_call_status(self, state: str):
        self._api_state = state
        for j in (self._api_blink, self._api_job):
            if j: self.root.after_cancel(j)
        self._api_blink = self._api_job = None
        self._api_dot_var.set(_API_DOT_LABELS.get(state, "API"))
        self._api_dot_lbl.configure(fg=_API_DOT_COLORS.get(state, C["ghost"]))
        if state == "pending": self._start_api_blink()
        elif state in ("ok", "error", "cache"):
            self._api_job = self.root.after(
                _STATUS_RESET_MS, lambda: self.set_api_call_status("idle"))

    def _start_api_blink(self):
        v = [True]
        def _b():
            if self._api_state != "pending": return
            self._api_dot_lbl.configure(fg=C["yellow"] if v[0] else C["bg"])
            v[0] = not v[0]; self._api_blink = self.root.after(400, _b)
        _b()

    def set_api_status(self, connected: bool):
        icon = "●" if connected else "○"
        self._status_var.set(f"AI IME  ·  {icon} API  ·  已积累 {self._learn_count} 句")
        if not connected: self.set_api_call_status("idle")

    # ── Ollama LM 状态 ─────────────────────────────────────────────

    def set_ollama_call_status(self, state: str):
        self._lm_state = state
        for j in (self._lm_blink, self._lm_job):
            if j: self.root.after_cancel(j)
        self._lm_blink = self._lm_job = None
        self._lm_dot_var.set(_LM_DOT_LABELS.get(state, "LM"))
        self._lm_dot_lbl.configure(fg=_LM_DOT_COLORS.get(state, C["ghost"]))
        if state == "pending": self._start_lm_blink()
        elif state in ("ok", "error", "cache"):
            self._lm_job = self.root.after(
                _STATUS_RESET_MS, lambda: self.set_ollama_call_status("idle"))

    def _start_lm_blink(self):
        v = [True]
        def _b():
            if self._lm_state != "pending": return
            self._lm_dot_lbl.configure(fg=C["peach"] if v[0] else C["bg"])
            v[0] = not v[0]; self._lm_blink = self.root.after(400, _b)
        _b()

    def set_ollama_status(self, available: bool, enabled: bool = True):
        if not available:
            self._lm_dot_var.set("LM"); self._lm_dot_lbl.configure(fg=C["ghost"])
        elif not enabled:
            self._lm_dot_var.set("LM ○"); self._lm_dot_lbl.configure(fg=C["border"])
        else:
            self._lm_dot_var.set("LM ●"); self._lm_dot_lbl.configure(fg=C["green"])

    # ── 通用状态 ───────────────────────────────────────────────────

    def _restore_status(self):
        self._top_frame.configure(bg=C["bg"])
        self._status_lbl.configure(bg=C["bg"], fg=C["ghost"])
        self._refresh_status_idle()

    def _refresh_status_idle(self):
        self._status_var.set(f"AI IME  ·  已积累 {self._learn_count} 句")

    def set_language(self, lang: str):
        self._lang_var.set("ZH" if lang == "zh" else "EN")
        self._lang_lbl.configure(bg=C["cyan"] if lang == "zh" else C["blue"])

    def set_paused(self, paused: bool):
        self._paused = paused
        if paused:
            self._status_var.set("AI IME  ·  已暂停"); self._hide()
        else:
            self._refresh_status_idle()

    def set_maintenance_done(self, summary: dict):
        self._status_var.set(f"维护完成 · 清理 {summary.get('history_deleted', 0)} 条历史")
        self.root.after(3000, self._refresh_status_idle)

    # ── Pills 渲染 ─────────────────────────────────────────────────

    def _render_pills(self, lang: str):
        self.set_language(lang)
        for w in self._pills_frame.winfo_children(): w.destroy()
        fam = self._font_family
        sz  = self._font_size
        sm  = max(sz - 3, 9)

        shown = []

        for i, p in enumerate(self._local_preds[:4]):
            self._pill(p, "local", i + 1, fam, sz, sm); shown.append(p)

        for p in self._ollama_preds:
            if p not in shown and len(shown) < 6:
                self._pill(p, "ollama", 0, fam, sz, sm); shown.append(p)

        for p in self._ai_preds:
            if p not in shown and len(shown) < 6:
                self._pill(p, "ai", 0, fam, sz, sm); shown.append(p)

        self._all_shown = shown

        # 底部提示：插入说明
        if shown:
            self._hint_var.set(
                f"点击候选词插入  ·  Tab 键插入「{shown[0]}」"
            )
        else:
            self._hint_var.set("")

    def _pill(self, text: str, source: str, rank: int, fam, sz, sm):
        if source == "ollama":
            bg, fg, badge = C["peach_bg"], C["peach"], "LM"
        elif source == "ai":
            bg, fg, badge = C["surface2"], C["cyan"], "AI"
        else:
            bg, fg, badge = C["surface"], C["text"], f"#{rank}"

        frm = tk.Frame(self._pills_frame, bg=bg, padx=10, pady=4, cursor="hand2")
        frm.pack(side="left", padx=(0, 6))
        tk.Label(frm, text=text,  bg=bg, fg=fg,        font=(fam, sz)).pack(side="left")
        tk.Label(frm, text=badge, bg=bg, fg=C["ghost"], font=(fam, sm)).pack(
            side="left", padx=(5, 0))
        for w in (frm,) + frm.winfo_children():
            w.bind("<Button-1>", lambda _e, t=text: self._accept(t))
            w.bind("<Enter>",    lambda _e, f=frm: f.configure(bg=C["border"]))
            w.bind("<Leave>",    lambda _e, f=frm, b=bg: f.configure(bg=b))

    def _accept(self, text: str):
        if self._on_accept: self._on_accept(text)
        self._hide()

    def _show(self):
        if not self._visible: self.root.deiconify(); self._visible = True

    def _hide(self):
        if self._visible: self.root.withdraw(); self._visible = False

    def _reschedule_hide(self):
        if self._hide_job: self.root.after_cancel(self._hide_job)
        self._hide_job = self.root.after(_HIDE_AFTER_MS, self._hide)

    def run(self):  self.root.mainloop()
    def quit(self): self.root.quit()
