"""
AI 状态监控窗口 — status_window.py  v1.1

修复（v1.1）：
  - 窗口尺寸 520×620，全面放大字体（正文 13pt）
  - resizable(True, True) + minsize(460, 500)
  - attributes("-topmost", True) 保证不被遮住
  - 用 win.after() 驱动刷新，彻底独立于 overlay.root
  - 去掉 Toplevel 父级绑定，避免 overrideredirect 影响交互
  - 内容区加滚动条，内容多时不截断
"""

import sys
import tkinter as tk
from typing import Callable, Optional

C = {
    "bg":      "#1e1e2e", "mantle":  "#181825",
    "surface": "#313244", "surface2":"#45475a",
    "text":    "#cdd6f4", "subtext": "#a6adc8",
    "blue":    "#89b4fa", "cyan":    "#89dceb",
    "ghost":   "#6c7086", "green":   "#a6e3a1",
    "red":     "#f38ba8", "yellow":  "#f9e2af",
    "peach":   "#fab387", "border":  "#585b70",
    "lavender":"#b4befe",
}

_FONT       = ("Segoe UI" if sys.platform == "win32"
               else "SF Pro Text" if sys.platform == "darwin"
               else "DejaVu Sans")
_REFRESH_MS = 3000
_F  = 13    # 正文
_FL = 15    # 标题
_FS = 11    # 小字


class StatusWindow:
    def __init__(
        self,
        predictor,
        overlay,
        get_ollama_enabled: Callable[[], bool],
        on_toggle_ollama:   Callable[[], None],
        on_open_settings:   Optional[Callable[[], None]] = None,
    ):
        self._predictor          = predictor
        self._overlay            = overlay
        self._get_ollama_enabled = get_ollama_enabled
        self._on_toggle_ollama   = on_toggle_ollama
        self._on_open_settings   = on_open_settings
        self._win: Optional[tk.Toplevel] = None
        self._refresh_job = None

    # ── 打开 ─────────────────────────────────────────────────────

    def open(self):
        if self._win and self._win.winfo_exists():
            self._win.lift(); self._win.focus_force(); return
        self._build()
        self._update_display()
        self._schedule()

    def close(self):
        self._stop()
        if self._win and self._win.winfo_exists():
            self._win.destroy()
        self._win = None

    # ── 定时刷新（用 win.after，不依赖 overlay） ─────────────────

    def _schedule(self):
        if self._win and self._win.winfo_exists():
            self._refresh_job = self._win.after(_REFRESH_MS, self._tick)

    def _tick(self):
        if not (self._win and self._win.winfo_exists()): return
        try: self._update_display()
        except Exception: pass
        self._schedule()

    def _stop(self):
        if self._refresh_job:
            try:
                if self._win and self._win.winfo_exists():
                    self._win.after_cancel(self._refresh_job)
            except Exception: pass
        self._refresh_job = None

    # ── 构建 UI ───────────────────────────────────────────────────

    def _build(self):
        win = tk.Toplevel()                  # 完全独立顶级窗口
        win.title("AI IME — 状态监控")
        win.configure(bg=C["bg"])
        win.resizable(True, True)
        win.minsize(460, 500)
        win.attributes("-topmost", True)
        win.protocol("WM_DELETE_WINDOW", self.close)
        self._win = win

        sw = win.winfo_screenwidth()
        win.geometry(f"520x620+{sw - 550}+40")

        # ── Banner ────────────────────────────────────────────────
        banner = tk.Frame(win, bg=C["mantle"], pady=18)
        banner.pack(fill="x")
        tk.Label(banner, text="AI IME  —  状态监控", bg=C["mantle"],
                 fg=C["text"], font=(_FONT, _FL, "bold")).pack()
        tk.Label(banner, text="每 3 秒自动刷新", bg=C["mantle"],
                 fg=C["ghost"], font=(_FONT, _FS)).pack(pady=(3, 0))

        # ── 可滚动主体 ────────────────────────────────────────────
        body = tk.Frame(win, bg=C["bg"])
        body.pack(fill="both", expand=True)

        canv = tk.Canvas(body, bg=C["bg"], highlightthickness=0)
        sb   = tk.Scrollbar(body, orient="vertical", command=canv.yview,
                            bg=C["surface"], troughcolor=C["bg"],
                            width=8, relief="flat")
        canv.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        canv.pack(side="left", fill="both", expand=True)

        inner  = tk.Frame(canv, bg=C["bg"])
        inn_id = canv.create_window((0, 0), window=inner, anchor="nw")

        def _cfg(e):
            canv.configure(scrollregion=canv.bbox("all"))
            canv.itemconfig(inn_id, width=canv.winfo_width())
        inner.bind("<Configure>", _cfg)
        canv.bind("<Configure>", lambda e: canv.itemconfig(inn_id, width=e.width))
        win.bind("<MouseWheel>",
                 lambda e: canv.yview_scroll(-1*(e.delta//120), "units"))

        # ── Section 1: Ollama ─────────────────────────────────────
        self._sec(inner, "🤖  本地 AI 模型 (Ollama)")
        c1 = self._card(inner)

        r1 = tk.Frame(c1, bg=C["surface"]); r1.pack(fill="x")
        self._lm_dot = tk.Label(r1, text="●", bg=C["surface"],
                                fg=C["ghost"], font=(_FONT, _FL+2))
        self._lm_dot.pack(side="left")
        self._lm_status = tk.StringVar(value="检测中…")
        tk.Label(r1, textvariable=self._lm_status, bg=C["surface"],
                 fg=C["text"], font=(_FONT, _F, "bold")).pack(side="left", padx=(10,0))

        self._lm_model = tk.StringVar(value="")
        tk.Label(c1, textvariable=self._lm_model, bg=C["surface"],
                 fg=C["peach"], font=(_FONT, _FS), anchor="w").pack(fill="x", pady=(6,0))

        self._lm_cache = tk.StringVar(value="")
        tk.Label(c1, textvariable=self._lm_cache, bg=C["surface"],
                 fg=C["ghost"], font=(_FONT, _FS), anchor="w").pack(fill="x", pady=(2,0))

        tk.Frame(c1, bg=C["border"], height=1).pack(fill="x", pady=(14, 10))

        self._toggle_btn = tk.Button(
            c1, text="", bg=C["surface2"], fg=C["text"],
            activebackground=C["border"],
            font=(_FONT, _F, "bold"), relief="flat",
            padx=16, pady=8, cursor="hand2",
            command=self._do_toggle,
        )
        self._toggle_btn.pack(fill="x")

        # ── Section 2: Gemini API ─────────────────────────────────
        self._sec(inner, "✨  Gemini API")
        c2 = self._card(inner)

        r2 = tk.Frame(c2, bg=C["surface"]); r2.pack(fill="x")
        self._api_dot = tk.Label(r2, text="●", bg=C["surface"],
                                 fg=C["ghost"], font=(_FONT, _FL+2))
        self._api_dot.pack(side="left")
        self._api_status = tk.StringVar(value="未配置")
        tk.Label(r2, textvariable=self._api_status, bg=C["surface"],
                 fg=C["text"], font=(_FONT, _F, "bold")).pack(side="left", padx=(10,0))

        self._api_key  = tk.StringVar(value="")
        tk.Label(c2, textvariable=self._api_key, bg=C["surface"],
                 fg=C["ghost"], font=(_FONT, _FS), anchor="w").pack(fill="x", pady=(6,0))

        self._api_cache = tk.StringVar(value="")
        tk.Label(c2, textvariable=self._api_cache, bg=C["surface"],
                 fg=C["ghost"], font=(_FONT, _FS), anchor="w").pack(fill="x", pady=(2,0))

        # ── Section 3: N-gram ─────────────────────────────────────
        self._sec(inner, "📊  N-gram 本地模型")
        c3 = self._card(inner)

        self._ngram_info = tk.StringVar(value="")
        tk.Label(c3, textvariable=self._ngram_info, bg=C["surface"],
                 fg=C["subtext"], font=(_FONT, _F),
                 justify="left", anchor="w").pack(fill="x")

        # ── 底部按钮栏 ─────────────────────────────────────────────
        bot = tk.Frame(win, bg=C["mantle"], pady=12)
        bot.pack(fill="x", side="bottom")

        if self._on_open_settings:
            tk.Button(bot, text="⚙  完整设置",
                      bg=C["surface"], fg=C["blue"],
                      activebackground=C["surface2"],
                      font=(_FONT, _F), relief="flat",
                      padx=14, pady=6, cursor="hand2",
                      command=self._on_open_settings,
                      ).pack(side="left", padx=(16, 0))

        tk.Button(bot, text="✕  关闭",
                  bg=C["surface"], fg=C["ghost"],
                  activebackground=C["surface2"],
                  font=(_FONT, _F), relief="flat",
                  padx=14, pady=6, cursor="hand2",
                  command=self.close,
                  ).pack(side="right", padx=(0, 16))

    def _sec(self, parent, title):
        tk.Label(parent, text=title, bg=C["bg"], fg=C["lavender"],
                 font=(_FONT, _FS, "bold"), anchor="w",
                 ).pack(fill="x", padx=20, pady=(16, 6))

    def _card(self, parent):
        f = tk.Frame(parent, bg=C["surface"], padx=20, pady=16)
        f.pack(fill="x", padx=16, pady=(0, 4))
        return f

    # ── 数据刷新 ─────────────────────────────────────────────────

    def _update_display(self):
        p = self._predictor
        ok = p.ollama_ok
        en = self._get_ollama_enabled()

        # 读取模型名
        try:
            import core.predictor as _pm
            mname = _pm._OLLAMA_MODEL
        except Exception:
            mname = "qwen2.5:1.5b"

        # Ollama 状态
        if ok and en:
            self._lm_dot.configure(fg=C["green"])
            self._lm_status.set("● 已连接  /  运行中")
            self._lm_model.set(f"模型：{mname}")
        elif ok and not en:
            self._lm_dot.configure(fg=C["border"])
            self._lm_status.set("● 已连接  /  已禁用")
            self._lm_model.set(f"模型：{mname}  （已关闭）")
        else:
            self._lm_dot.configure(fg=C["red"])
            self._lm_status.set("● 未连接")
            self._lm_model.set("请确认 Ollama 已启动，且已安装 qwen2.5:1.5b")

        oc = len(getattr(p, "_ollama_cache", {}))
        self._lm_cache.set(f"本次会话缓存命中：{oc} 条")

        # 开关按钮
        if not ok:
            self._toggle_btn.configure(
                text="Ollama 未运行，无法启用",
                bg=C["surface2"], fg=C["ghost"], state="disabled")
        elif en:
            self._toggle_btn.configure(
                text="■  禁用本地 AI 层",
                bg=C["surface2"], fg=C["red"], state="normal")
        else:
            self._toggle_btn.configure(
                text="▶  启用本地 AI 层",
                bg=C["surface2"], fg=C["green"], state="normal")

        # Gemini
        if p.api_key:
            self._api_dot.configure(fg=C["green"])
            self._api_status.set("● 已连接")
            self._api_key.set(f"API Key：…{p.api_key[-4:]}")
        else:
            self._api_dot.configure(fg=C["ghost"])
            self._api_status.set("○ 未配置")
            self._api_key.set("请在设置窗口填写 Gemini API Key")

        ac = len(getattr(p, "_api_cache", {}))
        self._api_cache.set(f"本次会话缓存命中：{ac} 条")

        # N-gram
        try:
            s = p.get_stats()
            self._ngram_info.set(
                f"句子总数：{s.get('total', 0)}"
                f"    中文 {s.get('zh', 0)} / 英文 {s.get('en', 0)}\n"
                f"N-gram 词对：{s.get('ngrams', 0)}\n"
                f"数据库大小：{s.get('size_kb', 0)} KB"
            )
        except Exception:
            self._ngram_info.set("统计读取失败")

    def _do_toggle(self):
        self._on_toggle_ollama()
        try: self._update_display()
        except Exception: pass
