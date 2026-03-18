"""
Settings window — v3.8

新增：
  1. 全局字体设置：字体族（下拉选择系统字体）+ 字体大小，
     作用于悬浮窗和设置窗口自身，持久化到数据库。
  2. 数据库查看器：弹出窗口显示所有训练句子，支持：
     - 分页浏览（每页 50 条）
     - 按语言筛选（全部 / 中文 / 英文）
     - 关键词搜索
     - 单条删除 / 批量勾选删除
"""

import sys
import threading
import tkinter as tk
from tkinter import messagebox, ttk, font as tkfont
from typing import Optional

C = {
    "bg":      "#1e1e2e",
    "surface": "#313244",
    "surface2":"#45475a",
    "text":    "#cdd6f4",
    "subtext": "#a6adc8",
    "blue":    "#89b4fa",
    "border":  "#585b70",
    "red":     "#f38ba8",
    "ghost":   "#6c7086",
    "green":   "#a6e3a1",
    "yellow":  "#f9e2af",
    "cyan":    "#89dceb",
}

_DEFAULT_FONT = (
    "Segoe UI"    if sys.platform == "win32"  else
    "SF Pro Text" if sys.platform == "darwin" else
    "DejaVu Sans"
)

DEFAULTS = {
    "overlay_w":     520,
    "overlay_h":     135,
    "overlay_font":  14,
    "overlay_alpha": 0.82,
    "settings_w":    520,
    "settings_h":    680,
    "global_font_family": _DEFAULT_FONT,
    "global_font_size":   12,
}

PAGE_SIZE = 50


# ── Persistence helpers ───────────────────────────────────────────

def load_ui_settings(storage) -> dict:
    s = {}
    for key, default in DEFAULTS.items():
        raw = storage.get_setting(f"ui_{key}")
        if raw is not None:
            try:
                s[key] = type(default)(raw)
            except (ValueError, TypeError):
                s[key] = default
        else:
            s[key] = default
    return s


def save_ui_setting(storage, key: str, value) -> None:
    storage.set_setting(f"ui_{key}", str(value))


# ── DB Viewer window ──────────────────────────────────────────────

class DBViewer:
    """
    Stand-alone Toplevel window for browsing and editing text_history.
    Supports pagination, language filter, keyword search, and row deletion.
    """

    def __init__(self, parent, storage, font_family: str, font_size: int):
        self._storage     = storage
        self._fam         = font_family
        self._fsz         = font_size
        self._offset      = 0
        self._total       = 0
        self._rows        = []
        self._check_vars  = {}   # row_id → BooleanVar

        self._win = tk.Toplevel(parent)
        self._win.title("训练数据库查看器 / DB Viewer")
        self._win.configure(bg=C["bg"])
        self._win.geometry("820x620")
        self._win.resizable(True, True)

        self._build()
        self._load_page()

    def _build(self):
        fam = self._fam
        fsz = self._fsz
        sm  = max(fsz - 2, 9)

        # ── Toolbar ───────────────────────────────────────────────
        toolbar = tk.Frame(self._win, bg=C["surface"], pady=6)
        toolbar.pack(fill="x", padx=0)

        # Language filter
        tk.Label(toolbar, text="语言：", bg=C["surface"],
                 fg=C["subtext"], font=(fam, sm)).pack(side="left", padx=(12, 2))
        self._lang_var = tk.StringVar(value="all")
        for label, val in [("全部", "all"), ("中文", "zh"), ("英文", "en")]:
            tk.Radiobutton(
                toolbar, text=label, variable=self._lang_var, value=val,
                bg=C["surface"], fg=C["text"], selectcolor=C["bg"],
                activebackground=C["surface"], font=(fam, sm),
                command=self._on_filter_change,
            ).pack(side="left", padx=4)

        # Search
        tk.Label(toolbar, text="搜索：", bg=C["surface"],
                 fg=C["subtext"], font=(fam, sm)).pack(side="left", padx=(16, 2))
        self._search_var = tk.StringVar()
        search_entry = tk.Entry(
            toolbar, textvariable=self._search_var,
            bg=C["bg"], fg=C["text"],
            insertbackground=C["blue"],
            font=(fam, sm), relief="flat", width=22,
        )
        search_entry.pack(side="left", padx=(0, 4))
        search_entry.bind("<Return>", lambda _: self._on_filter_change())

        tk.Button(
            toolbar, text="搜索", bg=C["blue"], fg=C["bg"],
            font=(fam, sm), relief="flat", padx=8,
            command=self._on_filter_change,
        ).pack(side="left")

        # Count label (right)
        self._count_var = tk.StringVar(value="")
        tk.Label(toolbar, textvariable=self._count_var,
                 bg=C["surface"], fg=C["ghost"],
                 font=(fam, sm)).pack(side="right", padx=12)

        # ── Table area ────────────────────────────────────────────
        table_frame = tk.Frame(self._win, bg=C["bg"])
        table_frame.pack(fill="both", expand=True, padx=8, pady=(6, 0))

        # Header
        header = tk.Frame(table_frame, bg=C["surface"])
        header.pack(fill="x")

        self._select_all_var = tk.BooleanVar(value=False)
        tk.Checkbutton(
            header, variable=self._select_all_var,
            bg=C["surface"], activebackground=C["surface"],
            command=self._toggle_all,
        ).pack(side="left", padx=(6, 0))

        for txt, w in [("ID", 5), ("语言", 5), ("训练内容", 50), ("创建时间", 16)]:
            tk.Label(
                header, text=txt, bg=C["surface"], fg=C["blue"],
                font=(fam, sm, "bold"), width=w, anchor="w",
            ).pack(side="left", padx=4, pady=4)

        # Scrollable rows
        canvas = tk.Canvas(table_frame, bg=C["bg"], highlightthickness=0)
        vsb    = tk.Scrollbar(table_frame, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)

        self._rows_frame = tk.Frame(canvas, bg=C["bg"])
        self._rows_win   = canvas.create_window(
            (0, 0), window=self._rows_frame, anchor="nw"
        )

        def _on_frame_resize(e):
            canvas.configure(scrollregion=canvas.bbox("all"))
            canvas.itemconfig(self._rows_win, width=canvas.winfo_width())

        self._rows_frame.bind("<Configure>", _on_frame_resize)
        canvas.bind("<Configure>",
                    lambda e: canvas.itemconfig(self._rows_win, width=e.width))
        self._win.bind("<MouseWheel>",
                       lambda e: canvas.yview_scroll(-1*(e.delta//120), "units"))

        # ── Bottom bar ────────────────────────────────────────────
        bottom = tk.Frame(self._win, bg=C["surface"], pady=6)
        bottom.pack(fill="x")

        # Pagination
        self._prev_btn = tk.Button(
            bottom, text="◀ 上一页", bg=C["surface"], fg=C["blue"],
            font=(fam, sm), relief="flat", padx=8,
            command=self._prev_page,
        )
        self._prev_btn.pack(side="left", padx=(12, 4))

        self._page_var = tk.StringVar(value="")
        tk.Label(bottom, textvariable=self._page_var,
                 bg=C["surface"], fg=C["subtext"],
                 font=(fam, sm)).pack(side="left", padx=4)

        self._next_btn = tk.Button(
            bottom, text="下一页 ▶", bg=C["surface"], fg=C["blue"],
            font=(fam, sm), relief="flat", padx=8,
            command=self._next_page,
        )
        self._next_btn.pack(side="left", padx=(4, 12))

        # Delete selected
        self._sel_count_var = tk.StringVar(value="已选 0 条")
        tk.Label(bottom, textvariable=self._sel_count_var,
                 bg=C["surface"], fg=C["ghost"],
                 font=(fam, sm)).pack(side="right", padx=(0, 8))

        tk.Button(
            bottom, text="🗑  删除选中",
            bg=C["surface"], fg=C["red"],
            font=(fam, sm), relief="flat", padx=10,
            command=self._delete_selected,
        ).pack(side="right", padx=(0, 4))

    # ── Data loading ──────────────────────────────────────────────

    def _load_page(self):
        lang   = self._lang_var.get()
        search = self._search_var.get()

        rows, total = self._storage.get_history_page(
            offset      = self._offset,
            limit       = PAGE_SIZE,
            lang_filter = lang,
            search      = search,
        )
        self._rows  = rows
        self._total = total
        self._check_vars.clear()
        self._select_all_var.set(False)

        # Update labels
        page_num  = self._offset // PAGE_SIZE + 1
        page_total = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
        self._page_var.set(f"第 {page_num} / {page_total} 页")
        self._count_var.set(f"共 {total} 条")
        self._prev_btn.configure(state="normal" if self._offset > 0 else "disabled")
        self._next_btn.configure(
            state="normal" if self._offset + PAGE_SIZE < total else "disabled"
        )

        # Clear and repopulate rows
        for w in self._rows_frame.winfo_children():
            w.destroy()

        fam = self._fam
        fsz = max(self._fsz - 2, 9)

        for rid, lang_code, text, created_at, trained_at in rows:
            var = tk.BooleanVar(value=False)
            self._check_vars[rid] = var
            var.trace_add("write", lambda *_, v=var: self._update_sel_count())

            row_bg = C["surface"] if (len(self._check_vars) % 2 == 0) else C["bg"]
            row = tk.Frame(self._rows_frame, bg=row_bg)
            row.pack(fill="x", pady=1)

            cb = tk.Checkbutton(row, variable=var, bg=row_bg,
                                activebackground=row_bg)
            cb.pack(side="left", padx=(6, 0))

            # ID
            tk.Label(row, text=str(rid), bg=row_bg, fg=C["ghost"],
                     font=(fam, fsz), width=5, anchor="w").pack(side="left", padx=4)

            # Language badge
            lang_bg = C["cyan"] if lang_code == "zh" else C["blue"]
            tk.Label(row, text=lang_code.upper(), bg=lang_bg, fg=C["bg"],
                     font=(fam, fsz, "bold"), padx=4).pack(side="left", padx=4)

            # Text (truncated)
            preview = text[:80].replace("\n", " ")
            tk.Label(row, text=preview, bg=row_bg, fg=C["text"],
                     font=(fam, fsz), anchor="w").pack(
                side="left", padx=4, fill="x", expand=True
            )

            # Date
            date_str = created_at[:16] if created_at else ""
            tk.Label(row, text=date_str, bg=row_bg, fg=C["ghost"],
                     font=(fam, max(fsz-1, 8)), width=14).pack(side="left", padx=4)

            # Delete single row
            tk.Button(
                row, text="✕", bg=row_bg, fg=C["red"],
                font=(fam, fsz), relief="flat", padx=4,
                command=lambda r=rid: self._delete_one(r),
            ).pack(side="right", padx=6)

        self._update_sel_count()

    def _on_filter_change(self, *_):
        self._offset = 0
        self._load_page()

    def _prev_page(self):
        self._offset = max(0, self._offset - PAGE_SIZE)
        self._load_page()

    def _next_page(self):
        if self._offset + PAGE_SIZE < self._total:
            self._offset += PAGE_SIZE
        self._load_page()

    def _toggle_all(self):
        state = self._select_all_var.get()
        for var in self._check_vars.values():
            var.set(state)

    def _update_sel_count(self):
        n = sum(1 for v in self._check_vars.values() if v.get())
        self._sel_count_var.set(f"已选 {n} 条")

    def _delete_one(self, row_id: int):
        if not messagebox.askyesno(
            "确认删除", f"删除 ID={row_id} 的训练句子？"
        ):
            return
        self._storage.delete_sentence(row_id)
        self._load_page()

    def _delete_selected(self):
        ids = [rid for rid, v in self._check_vars.items() if v.get()]
        if not ids:
            messagebox.showinfo("提示", "请先勾选要删除的句子。")
            return
        if not messagebox.askyesno(
            "确认删除", f"删除选中的 {len(ids)} 条训练句子？此操作无法撤销。"
        ):
            return
        self._storage.delete_sentences_bulk(ids)
        self._offset = max(0, min(self._offset, self._total - PAGE_SIZE))
        self._load_page()


# ════════════════════════════════════════════════════════════════
#  SettingsWindow
# ════════════════════════════════════════════════════════════════

class SettingsWindow:
    def __init__(self, predictor, overlay=None,
                 on_key_saved=None, on_maintenance_done=None):
        self._predictor           = predictor
        self._overlay             = overlay
        self._on_key_saved        = on_key_saved
        self._on_maintenance_done = on_maintenance_done
        self._win                 = None
        self._ui                  = load_ui_settings(predictor.storage)
        self._db_viewer: Optional[DBViewer] = None

    def open(self):
        if self._win and self._win.winfo_exists():
            self._win.lift()
            return

        # Reload settings in case they changed
        self._ui = load_ui_settings(self._predictor.storage)
        fam = self._ui["global_font_family"]
        fsz = self._ui["global_font_size"]
        w   = self._ui["settings_w"]
        h   = self._ui["settings_h"]

        win = tk.Toplevel()
        win.title("AI IME — 设置 / Settings")
        win.configure(bg=C["bg"])
        win.resizable(True, True)
        win.geometry(f"{w}x{h}")
        self._win = win

        # Scrollable container
        canvas = tk.Canvas(win, bg=C["bg"], highlightthickness=0)
        vsb    = tk.Scrollbar(win, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)

        inner    = tk.Frame(canvas, bg=C["bg"])
        inner_id = canvas.create_window((0, 0), window=inner, anchor="nw")

        def _resize(e):
            canvas.configure(scrollregion=canvas.bbox("all"))
            canvas.itemconfig(inner_id, width=canvas.winfo_width())

        inner.bind("<Configure>", _resize)
        canvas.bind("<Configure>",
                    lambda e: canvas.itemconfig(inner_id, width=e.width))
        win.bind("<MouseWheel>",
                 lambda e: canvas.yview_scroll(-1*(e.delta//120), "units"))

        # ── Section helpers ───────────────────────────────────────
        def sec(text):
            tk.Label(inner, text=text, bg=C["bg"], fg=C["text"],
                     font=(fam, 11, "bold"), anchor="w",
                     ).pack(fill="x", padx=24, pady=(18, 4))

        def sep():
            tk.Frame(inner, bg=C["border"], height=1).pack(
                fill="x", padx=24, pady=6
            )

        def slider_row(parent, label, var, from_, to_, resolution,
                       fmt="{:.0f}", unit=""):
            row = tk.Frame(parent, bg=C["bg"])
            row.pack(fill="x", padx=24, pady=3)
            tk.Label(row, text=label, bg=C["bg"], fg=C["subtext"],
                     font=(fam, fsz), width=16, anchor="w").pack(side="left")
            val_str = tk.StringVar(value=fmt.format(var.get()) + unit)
            tk.Label(row, textvariable=val_str, bg=C["bg"], fg=C["blue"],
                     font=(fam, fsz, "bold"), width=6).pack(side="right")
            sl = tk.Scale(
                row, variable=var, from_=from_, to=to_, resolution=resolution,
                orient="horizontal", bg=C["bg"], fg=C["text"],
                troughcolor=C["surface"], highlightthickness=0,
                showvalue=False, length=240,
            )
            sl.pack(side="left", padx=(6, 4))
            sl.configure(command=lambda *_: val_str.set(fmt.format(var.get()) + unit))
            return sl

        # ══════════════════════════════════════════════════════════
        # 1. 学习统计
        # ══════════════════════════════════════════════════════════
        sec("学习统计 / Learning Stats")
        s = self._predictor.get_stats()
        last = self._predictor.storage.get_setting("last_decay_date", "未运行")
        tk.Label(
            inner,
            text=(f"累计输入句数    : {s['total']}\n"
                  f"  其中英文      : {s['en']}\n"
                  f"  其中中文      : {s['zh']}\n"
                  f"N-gram 词对数   : {s['ngrams']}\n"
                  f"数据库大小      : {s['size_kb']} KB\n"
                  f"上次衰减日期    : {last}"),
            bg=C["bg"], fg=C["subtext"],
            font=(fam, max(fsz-1, 9)), justify="left", anchor="w",
        ).pack(fill="x", padx=28)

        # DB Viewer button
        def _open_db_viewer():
            if self._db_viewer and self._db_viewer._win.winfo_exists():
                self._db_viewer._win.lift()
                return
            self._db_viewer = DBViewer(
                win,
                self._predictor.storage,
                font_family=fam, font_size=fsz,
            )

        tk.Button(
            inner, text="📋  查看 / 编辑训练数据",
            bg=C["surface"], fg=C["cyan"],
            font=(fam, fsz), relief="flat", padx=12, pady=5,
            command=_open_db_viewer,
        ).pack(anchor="w", padx=24, pady=(8, 0))

        sep()

        # ══════════════════════════════════════════════════════════
        # 2. 全局字体
        # ══════════════════════════════════════════════════════════
        sec("全局字体 / Global Font")

        # Font family picker
        fam_row = tk.Frame(inner, bg=C["bg"])
        fam_row.pack(fill="x", padx=24, pady=4)
        tk.Label(fam_row, text="字体族 Family", bg=C["bg"], fg=C["subtext"],
                 font=(fam, fsz), width=16, anchor="w").pack(side="left")

        # Build font list: system fonts + common CJK fonts
        try:
            sys_fonts = sorted(set(tkfont.families()))
        except Exception:
            sys_fonts = []

        # Preferred fonts at the top
        preferred = [
            "Segoe UI", "Microsoft YaHei UI", "Microsoft YaHei",
            "PingFang SC", "Noto Sans CJK SC", "Source Han Sans SC",
            "DejaVu Sans", "Arial", "Helvetica", "Consolas",
        ]
        font_list = [f for f in preferred if f in sys_fonts]
        font_list += [f for f in sys_fonts if f not in preferred]
        if fam not in font_list:
            font_list.insert(0, fam)

        fam_var = tk.StringVar(value=fam)
        fam_cb  = ttk.Combobox(
            fam_row, textvariable=fam_var,
            values=font_list, width=28, state="readonly",
            font=(fam, fsz),
        )
        fam_cb.pack(side="left", padx=(6, 0))

        # Preview label
        preview_var = tk.StringVar(value="AaBb 你好世界 123")
        preview_lbl = tk.Label(
            inner, textvariable=preview_var,
            bg=C["surface"], fg=C["text"],
            font=(fam, fsz), padx=12, pady=6, anchor="w",
        )
        preview_lbl.pack(fill="x", padx=24, pady=(4, 0))

        # Font size slider
        gfsz_var = tk.IntVar(value=fsz)
        sl_gfsz  = slider_row(inner, "字体大小 Size", gfsz_var, 9, 18, 1, unit=" pt")

        def _apply_global_font(*_):
            new_fam = fam_var.get()
            new_sz  = gfsz_var.get()
            preview_lbl.configure(font=(new_fam, new_sz))
            # Apply to overlay
            if self._overlay:
                self._overlay.root.after(0, lambda: (
                    self._overlay.set_font_family(new_fam),
                    self._overlay.set_font_size(new_sz),
                ))
            # Persist
            self._ui["global_font_family"] = new_fam
            self._ui["global_font_size"]   = new_sz
            save_ui_setting(self._predictor.storage, "global_font_family", new_fam)
            save_ui_setting(self._predictor.storage, "global_font_size",   new_sz)

        fam_cb.bind("<<ComboboxSelected>>", _apply_global_font)
        sl_gfsz.configure(command=lambda *_: _apply_global_font())

        def _reset_font():
            fam_var.set(_DEFAULT_FONT)
            gfsz_var.set(12)
            _apply_global_font()

        tk.Button(inner, text="↺  恢复字体默认",
                  bg=C["surface"], fg=C["ghost"],
                  font=(fam, max(fsz-1, 9)), relief="flat", padx=8, pady=3,
                  command=_reset_font).pack(anchor="w", padx=24, pady=(4, 0))

        sep()

        # ══════════════════════════════════════════════════════════
        # 3. 悬浮候选词窗口
        # ══════════════════════════════════════════════════════════
        sec("悬浮候选词窗口 / Overlay")

        ov_w_var = tk.IntVar(value=self._ui["overlay_w"])
        ov_h_var = tk.IntVar(value=self._ui["overlay_h"])
        ov_a_var = tk.DoubleVar(value=self._ui["overlay_alpha"])

        def _apply_overlay(*_):
            ow = ov_w_var.get(); oh = ov_h_var.get(); oa = ov_a_var.get()
            if self._overlay:
                self._overlay.root.after(0, lambda: (
                    self._overlay.set_size(ow, oh),
                    self._overlay.set_alpha(oa),
                ))
            for k, v in [("overlay_w", ow), ("overlay_h", oh), ("overlay_alpha", oa)]:
                self._ui[k] = v
                save_ui_setting(self._predictor.storage, k, v)

        sl_ow = slider_row(inner, "宽度 Width",   ov_w_var, 380, 800, 10, unit=" px")
        sl_oh = slider_row(inner, "高度 Height",  ov_h_var, 100, 220, 5,  unit=" px")
        sl_oa = slider_row(inner, "透明度 Alpha",  ov_a_var, 0.3, 1.0, 0.05,
                           fmt="{:.0%}", unit="")

        for sl in (sl_ow, sl_oh, sl_oa):
            sl.configure(command=lambda *_: _apply_overlay())

        def _reset_overlay():
            ov_w_var.set(DEFAULTS["overlay_w"])
            ov_h_var.set(DEFAULTS["overlay_h"])
            ov_a_var.set(DEFAULTS["overlay_alpha"])
            _apply_overlay()

        tk.Button(inner, text="↺  恢复悬浮窗默认",
                  bg=C["surface"], fg=C["ghost"],
                  font=(fam, max(fsz-1, 9)), relief="flat", padx=8, pady=3,
                  command=_reset_overlay).pack(anchor="w", padx=24, pady=(4, 0))

        sep()

        # ══════════════════════════════════════════════════════════
        # 4. 设置窗口大小
        # ══════════════════════════════════════════════════════════
        sec("设置窗口大小 / Settings Window  （下次打开生效）")

        sw_w_var = tk.IntVar(value=self._ui["settings_w"])
        sw_h_var = tk.IntVar(value=self._ui["settings_h"])

        def _save_sw_size(*_):
            for k, v in [("settings_w", sw_w_var.get()),
                         ("settings_h", sw_h_var.get())]:
                self._ui[k] = v
                save_ui_setting(self._predictor.storage, k, v)

        sl_sw = slider_row(inner, "宽度 Width",  sw_w_var, 400, 900, 10, unit=" px")
        sl_sh = slider_row(inner, "高度 Height", sw_h_var, 500, 900, 10, unit=" px")
        for sl in (sl_sw, sl_sh):
            sl.configure(command=lambda *_: _save_sw_size())

        def _reset_sw():
            sw_w_var.set(DEFAULTS["settings_w"])
            sw_h_var.set(DEFAULTS["settings_h"])
            _save_sw_size()

        tk.Button(inner, text="↺  恢复设置窗口默认",
                  bg=C["surface"], fg=C["ghost"],
                  font=(fam, max(fsz-1, 9)), relief="flat", padx=8, pady=3,
                  command=_reset_sw).pack(anchor="w", padx=24, pady=(4, 0))

        sep()

        # ══════════════════════════════════════════════════════════
        # 5. Gemini API Key
        # ══════════════════════════════════════════════════════════
        sec("Gemini API Key（可选）")

        current_key = self._predictor.api_key or ""
        self._key_hint_var = tk.StringVar(
            value=(f"已保存 Key（末尾：…{current_key[-4:]}）"
                   if current_key else "未设置 — 启用 AI 增强预测需填写")
        )
        hint_fg = C["green"] if current_key else C["yellow"]
        tk.Label(inner, textvariable=self._key_hint_var,
                 bg=C["bg"], fg=hint_fg, font=(fam, fsz), anchor="w",
                 ).pack(fill="x", padx=28)

        tk.Label(inner, text="从 aistudio.google.com 获取免费 Key",
                 bg=C["bg"], fg=C["ghost"],
                 font=(fam, max(fsz-2, 8)), anchor="w",
                 ).pack(fill="x", padx=28, pady=(0, 4))

        key_var = tk.StringVar(value=current_key)
        tk.Entry(inner, textvariable=key_var,
                 bg=C["surface"], fg=C["text"],
                 insertbackground=C["blue"],
                 font=(fam, fsz), relief="flat", show="*",
                 ).pack(fill="x", padx=24, pady=(2, 0))

        self._test_var = tk.StringVar(value="")
        self._test_lbl = tk.Label(inner, textvariable=self._test_var,
                                  bg=C["bg"], fg=C["ghost"],
                                  font=(fam, max(fsz-2, 8)),
                                  anchor="w", wraplength=460)
        self._test_lbl.pack(fill="x", padx=28, pady=(4, 0))

        sep()

        # ══════════════════════════════════════════════════════════
        # 6. Action buttons
        # ══════════════════════════════════════════════════════════
        btn_frame = tk.Frame(inner, bg=C["bg"])
        btn_frame.pack(fill="x", padx=24, pady=(0, 24))

        def save_key():
            key = key_var.get().strip()
            self._predictor.set_api_key(key)
            if self._on_key_saved:
                self._on_key_saved(bool(key))
            self._key_hint_var.set(
                f"已保存 Key（末尾：…{key[-4:]}）" if key
                else "未设置 — 启用 AI 增强预测需填写"
            )
            messagebox.showinfo("已保存",
                                "API Key 已保存。" if key else "API Key 已清除。")

        def test_api():
            key = key_var.get().strip() or self._predictor.api_key
            if not key:
                self._test_var.set("⚠ 请先填写 API Key")
                self._test_lbl.configure(fg=C["yellow"])
                return
            self._test_var.set("⏳ 正在测试…")
            self._test_lbl.configure(fg=C["ghost"])

            def _do():
                try:
                    from google import genai
                    resp = genai.Client(api_key=key).models.generate_content(
                        model="gemini-2.5-flash",
                        contents='Reply with exactly: ["ok"]',
                    )
                    raw = resp.text.strip()
                    win.after(0, lambda: (
                        self._test_var.set(f"✓ 连接正常  ←  {raw[:60]}"),
                        self._test_lbl.configure(fg=C["green"]),
                    ))
                except Exception as e:
                    err = str(e)[:100]
                    win.after(0, lambda: (
                        self._test_var.set(f"✗ 失败：{err}"),
                        self._test_lbl.configure(fg=C["red"]),
                    ))

            threading.Thread(target=_do, daemon=True).start()

        def run_maint():
            def _do():
                result = self._predictor.run_maintenance(force_decay=True)
                if self._on_maintenance_done:
                    self._on_maintenance_done(result)
                win.after(0, lambda: messagebox.showinfo(
                    "维护完成",
                    f"历史清理: {result['history_deleted']} 条\n"
                    f"N-gram 衰减: {result['ngrams_deleted']} 条删除",
                ))
            threading.Thread(target=_do, daemon=True).start()

        def clear_history():
            if messagebox.askyesno("清除历史", "删除所有学习数据？此操作无法撤销。"):
                self._predictor.clear_data()
                messagebox.showinfo("完成", "历史已清除。")

        for label, fg_col, bg_col, cmd in [
            ("保存 Key",  C["bg"],    C["blue"],    save_key),
            ("测试 API",  C["blue"],  C["surface"], test_api),
            ("立即维护",  C["green"], C["surface"], run_maint),
            ("清除历史",  C["red"],   C["surface"], clear_history),
        ]:
            tk.Button(btn_frame, text=label, bg=bg_col, fg=fg_col,
                      font=(fam, fsz), relief="flat", padx=10, pady=5,
                      command=cmd).pack(side="left", padx=(0, 8))
