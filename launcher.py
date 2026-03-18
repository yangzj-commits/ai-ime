"""
AI IME v3 — 桌面启动器

双击此文件即可启动/停止 AI IME 后台程序。
特性：
  - 精美启动界面，显示运行状态
  - 实时日志滚动输出（重定向子进程 stdout/stderr）
  - 一键启动 / 停止
  - 显示学习统计（句数、N-gram 词对、数据库大小）
  - 启动时自动检查依赖
  - 最小化到托盘后台运行
"""

import os
import sys
import subprocess
import threading
import queue
import importlib.util
import tkinter as tk
from tkinter import font as tkfont

# ── 路径 ──────────────────────────────────────────────────────────
BASE_DIR   = os.path.dirname(os.path.abspath(__file__))
MAIN_PY    = os.path.join(BASE_DIR, "main.py")
PYTHON_EXE = sys.executable

# ── 调色板（Catppuccin Mocha，与 overlay 一致） ────────────────────
C = {
    "base":     "#1e1e2e",
    "mantle":   "#181825",
    "crust":    "#11111b",
    "surface0": "#313244",
    "surface1": "#45475a",
    "surface2": "#585b70",
    "overlay0": "#6c7086",
    "overlay1": "#7f849c",
    "text":     "#cdd6f4",
    "subtext0": "#a6adc8",
    "subtext1": "#bac2de",
    "blue":     "#89b4fa",
    "lavender": "#b4befe",
    "sapphire": "#74c7ec",
    "cyan":     "#89dceb",
    "teal":     "#94e2d5",
    "green":    "#a6e3a1",
    "yellow":   "#f9e2af",
    "peach":    "#fab387",
    "red":      "#f38ba8",
    "mauve":    "#cba6f7",
}

# ── 依赖检查 ──────────────────────────────────────────────────────
REQUIRED = {
    "pynput":    "pynput",
    "pystray":   "pystray",
    "PIL":       "Pillow",
    "pyperclip": "pyperclip",
    "jieba":     "jieba",
    "google.genai": "google-genai",
}

def check_deps() -> list[str]:
    """返回未安装的包名列表（pip install 时使用的名称）"""
    missing = []
    for mod, pkg in REQUIRED.items():
        if importlib.util.find_spec(mod.split(".")[0]) is None:
            missing.append(pkg)
    return missing


# ── 统计读取（不依赖完整 predictor，直接查 SQLite） ────────────────
def read_stats() -> dict:
    db_path = os.path.join(BASE_DIR, "ime_demo.db")
    try:
        import sqlite3
        conn  = sqlite3.connect(db_path)
        total  = conn.execute("SELECT COUNT(*) FROM text_history").fetchone()[0]
        ngrams = conn.execute("SELECT COUNT(*) FROM ngram_stats").fetchone()[0]
        conn.close()
        size_kb = os.path.getsize(db_path) // 1024
        return {"total": total, "ngrams": ngrams, "size_kb": size_kb, "ok": True}
    except Exception:
        return {"total": 0, "ngrams": 0, "size_kb": 0, "ok": False}


# ════════════════════════════════════════════════════════════════
#  主窗口
# ════════════════════════════════════════════════════════════════

class Launcher(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("AI IME v3 启动器")
        self.resizable(False, False)
        self.configure(bg=C["base"])

        # 置于屏幕中央
        w, h = 480, 560
        sw   = self.winfo_screenwidth()
        sh   = self.winfo_screenheight()
        self.geometry(f"{w}x{h}+{(sw-w)//2}+{(sh-h)//2}")

        # 关闭按钮：如果程序在运行，只隐藏窗口；否则退出
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        # 状态
        self._process:   subprocess.Popen | None = None
        self._log_queue: queue.Queue = queue.Queue()
        self._running    = False

        self._build_ui()
        self._refresh_stats()
        self._check_deps_async()

    # ── 构建 UI ───────────────────────────────────────────────────

    def _build_ui(self):
        # ── 顶部 Banner ──────────────────────────────────────────
        banner = tk.Frame(self, bg=C["mantle"], pady=22)
        banner.pack(fill="x")

        # 圆形图标（Canvas 绘制）
        canvas = tk.Canvas(banner, width=52, height=52,
                           bg=C["mantle"], highlightthickness=0)
        canvas.pack()
        canvas.create_oval(2, 2, 50, 50, fill=C["blue"], outline="")
        canvas.create_oval(16, 16, 36, 36, fill=C["mantle"], outline="")

        tk.Label(banner, text="AI IME", bg=C["mantle"],
                 fg=C["text"],
                 font=("Consolas", 22, "bold")).pack(pady=(8, 0))
        tk.Label(banner, text="个人化 AI 输入法  v3", bg=C["mantle"],
                 fg=C["overlay0"],
                 font=("Consolas", 10)).pack()

        # ── 状态卡片 ──────────────────────────────────────────────
        card = tk.Frame(self, bg=C["surface0"], pady=14, padx=20)
        card.pack(fill="x", padx=20, pady=(18, 0))

        status_row = tk.Frame(card, bg=C["surface0"])
        status_row.pack(fill="x")

        self._dot_canvas = tk.Canvas(status_row, width=12, height=12,
                                     bg=C["surface0"], highlightthickness=0)
        self._dot_canvas.pack(side="left", padx=(0, 8))
        self._dot = self._dot_canvas.create_oval(1, 1, 11, 11,
                                                  fill=C["overlay0"], outline="")

        self._status_var = tk.StringVar(value="● 未运行")
        tk.Label(status_row, textvariable=self._status_var,
                 bg=C["surface0"], fg=C["subtext0"],
                 font=("Consolas", 11, "bold")).pack(side="left")

        # ── 统计行 ────────────────────────────────────────────────
        sep1 = tk.Frame(card, bg=C["surface1"], height=1)
        sep1.pack(fill="x", pady=(10, 8))

        stats_row = tk.Frame(card, bg=C["surface0"])
        stats_row.pack(fill="x")

        self._stat_vars = {
            "total":   tk.StringVar(value="—"),
            "ngrams":  tk.StringVar(value="—"),
            "size_kb": tk.StringVar(value="—"),
        }
        labels = [
            ("累计句数",     "total"),
            ("N-gram 词对", "ngrams"),
            ("DB 大小",     "size_kb"),
        ]
        for title, key in labels:
            col = tk.Frame(stats_row, bg=C["surface0"])
            col.pack(side="left", expand=True)
            tk.Label(col, textvariable=self._stat_vars[key],
                     bg=C["surface0"], fg=C["blue"],
                     font=("Consolas", 14, "bold")).pack()
            tk.Label(col, text=title,
                     bg=C["surface0"], fg=C["overlay0"],
                     font=("Consolas", 9)).pack()

        # ── 依赖提示（动态显示） ──────────────────────────────────
        self._dep_frame = tk.Frame(self, bg=C["base"])
        self._dep_frame.pack(fill="x", padx=20, pady=(10, 0))
        self._dep_var = tk.StringVar(value="")
        self._dep_lbl = tk.Label(
            self._dep_frame,
            textvariable=self._dep_var,
            bg=C["base"], fg=C["yellow"],
            font=("Consolas", 9),
            justify="left", anchor="w", wraplength=440,
        )

        # ── 启动按钮 ──────────────────────────────────────────────
        btn_frame = tk.Frame(self, bg=C["base"])
        btn_frame.pack(fill="x", padx=20, pady=(14, 0))

        self._btn = tk.Button(
            btn_frame,
            text="▶  启动 AI IME",
            bg=C["blue"], fg=C["base"],
            activebackground=C["lavender"], activeforeground=C["base"],
            font=("Consolas", 13, "bold"),
            relief="flat", padx=0, pady=10,
            cursor="hand2",
            command=self._toggle,
        )
        self._btn.pack(fill="x")

        # ── 日志区 ────────────────────────────────────────────────
        log_header = tk.Frame(self, bg=C["base"])
        log_header.pack(fill="x", padx=20, pady=(14, 4))

        tk.Label(log_header, text="运行日志",
                 bg=C["base"], fg=C["overlay1"],
                 font=("Consolas", 9, "bold")).pack(side="left")

        self._clear_btn = tk.Button(
            log_header, text="清空",
            bg=C["base"], fg=C["overlay0"],
            activebackground=C["surface0"],
            font=("Consolas", 9),
            relief="flat", padx=6, pady=1,
            cursor="hand2",
            command=self._clear_log,
        )
        self._clear_btn.pack(side="right")

        log_wrap = tk.Frame(self, bg=C["surface0"],
                            padx=1, pady=1)
        log_wrap.pack(fill="both", expand=True, padx=20, pady=(0, 16))

        self._log_text = tk.Text(
            log_wrap,
            bg=C["crust"], fg=C["subtext0"],
            insertbackground=C["blue"],
            font=("Consolas", 9),
            relief="flat",
            wrap="word",
            state="disabled",
            height=10,
        )
        sb = tk.Scrollbar(log_wrap, command=self._log_text.yview,
                          bg=C["surface0"], troughcolor=C["crust"],
                          width=8, relief="flat")
        self._log_text.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self._log_text.pack(side="left", fill="both", expand=True)

        # 日志颜色标签
        self._log_text.tag_config("info",  foreground=C["subtext0"])
        self._log_text.tag_config("ok",    foreground=C["green"])
        self._log_text.tag_config("warn",  foreground=C["yellow"])
        self._log_text.tag_config("error", foreground=C["red"])
        self._log_text.tag_config("dim",   foreground=C["overlay0"])

        # 启动日志轮询
        self._poll_log()

    # ── 统计刷新 ─────────────────────────────────────────────────

    def _refresh_stats(self):
        s = read_stats()
        if s["ok"]:
            self._stat_vars["total"].set(str(s["total"]))
            self._stat_vars["ngrams"].set(str(s["ngrams"]))
            self._stat_vars["size_kb"].set(f"{s['size_kb']} KB")
        else:
            self._stat_vars["total"].set("—")
            self._stat_vars["ngrams"].set("—")
            self._stat_vars["size_kb"].set("—")
        # 每 5 秒刷新一次
        self.after(5000, self._refresh_stats)

    # ── 依赖检查 ─────────────────────────────────────────────────

    def _check_deps_async(self):
        def _check():
            missing = check_deps()
            self.after(0, lambda: self._show_dep_result(missing))
        threading.Thread(target=_check, daemon=True).start()

    def _show_dep_result(self, missing: list):
        if missing:
            pkgs = " ".join(missing)
            self._dep_var.set(
                f"⚠ 缺少依赖：{pkgs}\n"
                f"请运行：pip install {pkgs}"
            )
            self._dep_lbl.pack(fill="x")
            self._btn.configure(state="disabled",
                                bg=C["surface1"], fg=C["overlay0"])
        else:
            self._dep_var.set("")
            self._dep_lbl.pack_forget()
            self._btn.configure(state="normal",
                                bg=C["blue"], fg=C["base"])

    # ── 启动 / 停止 ───────────────────────────────────────────────

    def _toggle(self):
        if self._running:
            self._stop()
        else:
            self._start()

    def _start(self):
        if not os.path.exists(MAIN_PY):
            self._log(f"✗ 找不到 main.py：{MAIN_PY}", "error")
            return

        self._log("▶ 正在启动 AI IME…", "ok")
        try:
            self._process = subprocess.Popen(
                [PYTHON_EXE, "-u", MAIN_PY],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                cwd=BASE_DIR,
            )
        except Exception as e:
            self._log(f"✗ 启动失败：{e}", "error")
            return

        self._running = True
        self._update_status(True)

        # 后台读取子进程日志
        threading.Thread(
            target=self._read_output,
            daemon=True,
        ).start()

        # 监控子进程是否意外退出
        threading.Thread(
            target=self._watch_process,
            daemon=True,
        ).start()

    def _stop(self):
        if self._process and self._process.poll() is None:
            self._log("■ 正在停止 AI IME…", "warn")
            try:
                self._process.terminate()
                self._process.wait(timeout=4)
            except Exception:
                try:
                    self._process.kill()
                except Exception:
                    pass
        self._process = None
        self._running = False
        self._update_status(False)
        self._log("■ AI IME 已停止。", "warn")

    def _update_status(self, running: bool):
        if running:
            self._dot_canvas.itemconfig(self._dot, fill=C["green"])
            self._status_var.set("● 运行中")
            self._btn.configure(
                text="■  停止 AI IME",
                bg=C["red"], activebackground=C["peach"],
            )
        else:
            self._dot_canvas.itemconfig(self._dot, fill=C["overlay0"])
            self._status_var.set("● 未运行")
            self._btn.configure(
                text="▶  启动 AI IME",
                bg=C["blue"], activebackground=C["lavender"],
            )

    # ── 日志 I/O ─────────────────────────────────────────────────

    def _read_output(self):
        """持续从子进程读取输出，放入队列。"""
        try:
            for line in self._process.stdout:
                line = line.rstrip("\n")
                if line:
                    self._log_queue.put(line)
        except Exception:
            pass

    def _watch_process(self):
        """等待子进程退出，通知主线程。"""
        if self._process:
            self._process.wait()
        self.after(0, self._on_process_exit)

    def _on_process_exit(self):
        if self._running:
            code = self._process.returncode if self._process else "?"
            self._log(f"⚠ AI IME 意外退出（code {code}）", "error")
            self._running  = False
            self._process  = None
            self._update_status(False)

    def _poll_log(self):
        """每 100 ms 从队列取日志行写入文本框。"""
        try:
            while True:
                line = self._log_queue.get_nowait()
                self._log(line)
        except queue.Empty:
            pass
        self.after(100, self._poll_log)

    def _log(self, msg: str, tag: str = "info"):
        """向日志文本框追加一行。"""
        self._log_text.configure(state="normal")
        self._log_text.insert("end", msg + "\n", tag)
        self._log_text.see("end")
        self._log_text.configure(state="disabled")

    def _clear_log(self):
        self._log_text.configure(state="normal")
        self._log_text.delete("1.0", "end")
        self._log_text.configure(state="disabled")

    # ── 关闭处理 ─────────────────────────────────────────────────

    def _on_close(self):
        """关闭启动器窗口时：若 IME 在运行则先停止再退出。"""
        if self._running:
            self._stop()
        self.destroy()


# ── 入口 ─────────────────────────────────────────────────────────

if __name__ == "__main__":
    app = Launcher()
    app.mainloop()
