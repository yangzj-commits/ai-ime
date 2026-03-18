"""
Global keyboard listener — v3.8

变更（v3.8）：
  密码框双重检测，防止密码内容进入预测 / 学习管线：

  【检测层 1 — UIA IsPassword（在 UIACapture._read_now）】
    Windows UI Automation 的 IsPassword 属性，覆盖：
      WPF TextBox (PasswordBox)、UWP PasswordBox、
      Chrome/Firefox/Edge 密码输入框（Chromium 通过 UIA provider 上报）
    实现：ctrl.IsPassword → True 时直接 return ""

  【检测层 2 — Win32 ES_PASSWORD（在 _is_focused_password_field）】
    通过 GetWindowLongW + GWL_STYLE 检查 ES_PASSWORD (0x0020) 标志位，覆盖：
      传统 Win32 Edit 控件（对话框密码字段、老式桌面应用）
    跨线程获取焦点控件句柄：AttachThreadInput + GetFocus 组合
    此检测在 _trigger_predict / _dispatch_learn 两处调用

  两层互补：UIA 层防止内容被读取，Win32 层防止按键被学习/预测。

变更（v3.7）：
  应用黑名单：进程名 + 控件类名双层过滤，防止终端内容污染训练数据。

变更（v3.6）：
  _is_pinyin_garbage 规则收紧；竞争条件修复（snapshot 时机）。
"""

import re
import sys
import time
import queue
import threading
import ctypes
import ctypes.wintypes
from typing import Callable, Optional

from pynput import keyboard as kb

# ── 提交字符 ──────────────────────────────────────────────────
_COMMIT_CHARS    = {".", "。", "!", "！", "?", "？", "，", "、", ","}
_ENTER_MIN_CHARS = 15
_MIN_PREDICT     = 2
_MAX_BUFFER      = 400

# ── IMM32 / Windows 常量 ─────────────────────────────────────
_WM_IME_CONTROL        = 0x0283
_IMC_GETCONVERSIONMODE = 0x0001
_IME_CMODE_NATIVE      = 0x0001
_LANG_ZH_IDS           = {0x0804, 0x0404, 0x0C04, 0x1404}
_UIA_COMMIT_DELAY_S    = 0.15

# ── Win32 密码框检测常量 ──────────────────────────────────────
_GWL_STYLE   = -16
_ES_PASSWORD = 0x0020     # Edit control password style

# ══════════════════════════════════════════════════════════════
#  应用黑名单（终端 / 命令行进程和控件类名）
# ══════════════════════════════════════════════════════════════

BLACKLIST_CTRL_CLASSES: frozenset = frozenset({
    "TermControl",
    "CASCADIA_HOSTING_WINDOW_CLASS",
    "ConsoleWindowClass",
    "PseudoConsoleWindow",
    "mintty",
})

BLACKLIST_PROCESSES: frozenset = frozenset({
    "cmd.exe",
    "powershell.exe",
    "pwsh.exe",
    "wt.exe",
    "windowsterminal.exe",
    "mintty.exe",
    "alacritty.exe",
    "kitty.exe",
    "conhost.exe",
    "bash.exe",
    "zsh.exe",
    "fish.exe",
    "nu.exe",
    "code.exe",            # VS Code
})

BLACKLIST_PROCESS_PREFIXES: tuple = (
    "wezterm",
)


def _get_foreground_process_name() -> str:
    """返回当前前台窗口的进程名（小写）。获取失败返回空字符串。"""
    if sys.platform != "win32":
        return ""
    try:
        user32   = ctypes.WinDLL("user32",   use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        psapi    = ctypes.WinDLL("psapi",    use_last_error=True)
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ""
        pid = ctypes.wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        h = kernel32.OpenProcess(0x1000, False, pid.value)
        if not h:
            return ""
        buf = ctypes.create_unicode_buffer(260)
        psapi.GetProcessImageFileNameW(h, buf, 260)
        kernel32.CloseHandle(h)
        full = buf.value
        return full.split("\\")[-1].lower() if full else ""
    except Exception:
        return ""


def _is_blacklisted_process(proc_name: str) -> bool:
    if not proc_name:
        return False
    if proc_name in BLACKLIST_PROCESSES:
        return True
    return any(proc_name.startswith(pfx) for pfx in BLACKLIST_PROCESS_PREFIXES)


# ══════════════════════════════════════════════════════════════
#  密码框检测（Win32 层）
# ══════════════════════════════════════════════════════════════

def _is_focused_password_field() -> bool:
    """
    检测当前键盘焦点控件是否为密码输入框（Win32 ES_PASSWORD 样式）。

    pynput 的 WH_KEYBOARD_LL 钩子运行在独立线程，GetFocus() 直接调用
    只能获取本线程的焦点，拿不到目标应用的焦点控件。
    需要 AttachThreadInput 暂时附加到前台窗口线程，再调用 GetFocus，
    最后 DetachThreadInput 清理。
    """
    if sys.platform != "win32":
        return False
    try:
        user32   = ctypes.WinDLL("user32",   use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        hwnd_fg = user32.GetForegroundWindow()
        if not hwnd_fg:
            return False

        # 获取前台窗口所属线程 ID
        tid_fg = user32.GetWindowThreadProcessId(hwnd_fg, None)
        # 获取当前线程 ID
        tid_cur = kernel32.GetCurrentThreadId()

        if tid_fg == tid_cur:
            hwnd_focus = user32.GetFocus()
        else:
            # 跨线程：附加输入队列后取焦点，再解除附加
            user32.AttachThreadInput(tid_cur, tid_fg, True)
            hwnd_focus = user32.GetFocus()
            user32.AttachThreadInput(tid_cur, tid_fg, False)

        if not hwnd_focus:
            return False

        style = user32.GetWindowLongW(hwnd_focus, _GWL_STYLE)
        return bool(style & _ES_PASSWORD)

    except Exception:
        return False


# ════════════════════════════════════════════════════════════════
#  UIACapture
# ════════════════════════════════════════════════════════════════

class UIACapture:
    """
    通过 Windows UI Automation 读取焦点控件的真实文本。
    运行在独立 STA COM 线程。
    """

    def __init__(self):
        self._queue:    queue.Queue = queue.Queue()
        self._uia_ok:   bool        = False
        self._auto                  = None
        self._snapshot: str         = ""

        self._thread = threading.Thread(
            target=self._com_worker, name="UIACapture", daemon=True
        )
        self._thread.start()

    # ── Public ────────────────────────────────────────────────────

    def read_async(self, callback: Callable[[str], None]) -> None:
        self._queue.put(callback)

    def read_sync(self, timeout: float = 0.3) -> str:
        result = [""]
        done   = threading.Event()
        def _cb(text: str):
            result[0] = text
            done.set()
        self._queue.put(_cb)
        done.wait(timeout)
        return result[0]

    def take_snapshot(self) -> None:
        text = self.read_sync(timeout=0.3)
        self._snapshot = text

    def read_delta(self) -> str:
        current = self.read_sync(timeout=0.5)
        if not current:
            return ""
        snap = self._snapshot
        if current.startswith(snap):
            delta = current[len(snap):]
        elif snap and snap in current:
            idx   = current.rfind(snap)
            delta = current[idx + len(snap):]
        else:
            delta = current
        self._snapshot = current
        cjk = sum(1 for c in delta if "\u4e00" <= c <= "\u9fff")
        return delta.strip() if cjk >= 1 else ""

    def stop(self) -> None:
        self._queue.put(None)

    # ── COM worker ────────────────────────────────────────────────

    def _com_worker(self) -> None:
        try:
            import comtypes
            comtypes.CoInitialize()
        except Exception as e:
            print(f"[UIACapture] CoInitialize: {e}")

        try:
            import uiautomation as auto
            auto.uiautomation.SetGlobalSearchTimeout(0.5)
            self._auto   = auto
            self._uia_ok = True
        except ImportError:
            print("[UIACapture] uiautomation not installed — "
                  "run: pip install uiautomation")
        except Exception as e:
            print(f"[UIACapture] init error: {e}")

        while True:
            try:
                cb = self._queue.get(timeout=5.0)
            except queue.Empty:
                continue
            if cb is None:
                break
            text = self._read_now()
            try:
                cb(text)
            except Exception:
                pass

        try:
            import comtypes
            comtypes.CoUninitialize()
        except Exception:
            pass

    def _read_now(self) -> str:
        if not self._uia_ok or self._auto is None:
            return ""
        try:
            auto = self._auto

            # ── 黑名单检查层 1：进程名 ────────────────────────────
            proc = _get_foreground_process_name()
            if _is_blacklisted_process(proc):
                return ""

            ctrl = auto.GetFocusedControl()
            if ctrl is None:
                return ""

            # ── 黑名单检查层 2：控件类名 ──────────────────────────
            try:
                ctrl_class = ctrl.ClassName or ""
            except Exception:
                ctrl_class = ""

            if ctrl_class in BLACKLIST_CTRL_CLASSES:
                return ""

            try:
                parent_class = ctrl.GetParentControl().ClassName or ""
                if parent_class in BLACKLIST_CTRL_CLASSES:
                    return ""
            except Exception:
                pass

            # ── 密码框检测（UIA IsPassword 属性）─────────────────
            # 覆盖：WPF PasswordBox、UWP PasswordBox、
            #       Chrome/Edge/Firefox 密码输入框
            try:
                if ctrl.IsPassword:
                    return ""
            except Exception:
                pass

            # ── 尝试读取文本（三种 UIA Pattern） ─────────────────

            # ValuePattern（Win32 Edit、WPF TextBox、Qt）
            try:
                vp = ctrl.GetValuePattern()
                if vp:
                    val = vp.Value
                    if val is not None:
                        return str(val)
            except Exception:
                pass

            # TextPattern（富文本、记事本、Word）
            try:
                tp = ctrl.GetTextPattern()
                if tp:
                    text = tp.DocumentRange.GetText(-1)
                    if text:
                        return str(text)
            except Exception:
                pass

            # LegacyIAccessible（fallback）
            try:
                ia = ctrl.GetLegacyIAccessiblePattern()
                if ia:
                    val = ia.Value
                    if val:
                        return str(val)
            except Exception:
                pass

        except Exception:
            pass
        return ""


# ════════════════════════════════════════════════════════════════
#  Language helpers
# ════════════════════════════════════════════════════════════════

def _is_chinese(c: str) -> bool:
    return "\u4e00" <= c <= "\u9fff"


def _get_display_language() -> str:
    if sys.platform != "win32":
        return "en"
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        imm32  = ctypes.WinDLL("imm32",  use_last_error=True)
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return "en"
        tid     = user32.GetWindowThreadProcessId(hwnd, None)
        hkl     = user32.GetKeyboardLayout(tid)
        lang_id = hkl & 0xFFFF
        if lang_id not in _LANG_ZH_IDS:
            return "en"
        ime_wnd = imm32.ImmGetDefaultIMEWnd(hwnd)
        if not ime_wnd:
            return "zh"
        conv = user32.SendMessageW(ime_wnd, _WM_IME_CONTROL,
                                   _IMC_GETCONVERSIONMODE, 0)
        return "zh" if (conv & _IME_CMODE_NATIVE) else "en"
    except Exception:
        return "en"


def _label_language(text: str) -> str:
    chars = [c for c in text if not c.isspace()]
    if not chars:
        return "en"
    cjk   = sum(1 for c in chars if _is_chinese(c))
    alpha = sum(1 for c in chars if c.isascii() and c.isalpha())
    return "zh" if (cjk >= alpha and cjk > 0) else "en"


def _is_pinyin_garbage(text: str) -> bool:
    """
    检测 pynput buffer 里的内容是否是拼音序列而非真实文本。

    判断规则：
      1. 含 IME 候选数字键 1-5
      2. 全 ASCII 无空格 → 拼音连字（如 nihao、woshi）
      3. 多词但平均词长 > 8 → 拼音分段（如 woxianzai shangban）
    """
    stripped = text.strip()
    if not stripped:
        return True
    if re.search(r'[1-5]', stripped):
        return True
    if not all(c.isascii() for c in stripped if not c.isspace()):
        return False
    words = stripped.split()
    if not words:
        return True
    if len(words) == 1:
        return True
    avg = sum(len(w) for w in words) / len(words)
    if avg > 8:
        return True
    return False


def _enter_should_learn(text: str) -> bool:
    s = text.strip()
    return bool(s) and ((" " in s) or (len(s) >= _ENTER_MIN_CHARS))


# ════════════════════════════════════════════════════════════════
#  KeyboardListener
# ════════════════════════════════════════════════════════════════

class KeyboardListener:
    """
    全局键盘监听，双轨文本捕获。

    EN：pynput buffer → 直接预测 + 学习
    ZH：pynput buffer（拼音）→ UIA 读取真实汉字 → 预测 + 学习

    安全：密码框双重检测（UIA IsPassword + Win32 ES_PASSWORD），
          密码内容既不触发预测，也不进入学习管线。
    """

    def __init__(
        self,
        on_predict:         Optional[Callable[[str, str], None]] = None,
        on_learn:           Optional[Callable[[str, str], None]] = None,
        on_toggle_language: Optional[Callable[[], None]]         = None,
        on_tab_accept:      Optional[Callable[[], None]]         = None,
    ):
        self._on_predict         = on_predict
        self._on_learn           = on_learn
        self._on_toggle_language = on_toggle_language
        self._on_tab_accept      = on_tab_accept

        self._buffer: str = ""
        self._lock        = threading.Lock()
        self._listener: Optional[kb.Listener] = None

        self._shift_pressed       = False
        self._key_pressed_w_shift = False
        self._lang_override: Optional[str] = None

        self._uia = UIACapture()
        threading.Thread(target=self._uia.take_snapshot, daemon=True).start()

    # ── Public API ────────────────────────────────────────────────

    def start(self) -> None:
        self._listener = kb.Listener(
            on_press   = self._on_press,
            on_release = self._on_release,
        )
        self._listener.daemon = True
        self._listener.start()

    def stop(self) -> None:
        if self._listener:
            self._listener.stop()
        self._uia.stop()

    def set_language(self, lang: str) -> None:
        self._lang_override = lang if lang in ("en", "zh") else None

    def clear_override(self) -> None:
        self._lang_override = None

    @property
    def buffer(self) -> str:
        with self._lock:
            return self._buffer

    @property
    def language(self) -> str:
        if self._lang_override:
            return self._lang_override
        return _get_display_language()

    def clear_buffer(self) -> None:
        with self._lock:
            self._buffer = ""

    # ── Key handling ──────────────────────────────────────────────

    def _on_press(self, key) -> None:
        if key in (kb.Key.shift, kb.Key.shift_r, kb.Key.shift_l):
            self._shift_pressed       = True
            self._key_pressed_w_shift = False
            return

        if self._shift_pressed:
            self._key_pressed_w_shift = True

        if key == kb.Key.backspace:
            with self._lock:
                if self._buffer:
                    self._buffer = self._buffer[:-1]
            self._trigger_predict()
            return

        if key == kb.Key.enter:
            self._commit_enter()
            return

        # Tab 键：触发插入第一个候选词，不写入 buffer，不学习
        if key == kb.Key.tab:
            if self._on_tab_accept:
                self._on_tab_accept()
            return

        if key in (
            kb.Key.esc,
            kb.Key.f1,  kb.Key.f2,  kb.Key.f3,  kb.Key.f4,
            kb.Key.f5,  kb.Key.f6,  kb.Key.f7,  kb.Key.f8,
            kb.Key.f9,  kb.Key.f10, kb.Key.f11, kb.Key.f12,
        ):
            with self._lock:
                self._buffer = ""
            threading.Thread(target=self._uia.take_snapshot, daemon=True).start()
            return

        try:
            char = key.char
            if char is None:
                return
        except AttributeError:
            return

        with self._lock:
            self._buffer += char
            if len(self._buffer) > _MAX_BUFFER:
                self._buffer = self._buffer[-_MAX_BUFFER:]

        if char in _COMMIT_CHARS:
            self._commit_punctuation()
        else:
            self._trigger_predict()

    def _on_release(self, key) -> None:
        if key not in (kb.Key.shift, kb.Key.shift_r, kb.Key.shift_l):
            return
        if self._shift_pressed and not self._key_pressed_w_shift:
            if self._on_toggle_language:
                self._on_toggle_language()
        self._shift_pressed = False

    # ── Prediction ────────────────────────────────────────────────

    def _trigger_predict(self) -> None:
        # ── 密码框检测（Win32 层）────────────────────────────────
        # UIA 层在 _read_now 里已检查 ctrl.IsPassword；
        # 这里用 Win32 ES_PASSWORD 补充检测传统控件，
        # 防止触发 N-gram 预测泄露上下文。
        if _is_focused_password_field():
            return

        display_lang = self.language

        if display_lang == "zh" and self._uia._uia_ok:
            def _on_uia_text(text: str):
                ctx = text[-200:] if text else ""
                if not ctx:
                    with self._lock:
                        ctx = self._buffer
                if len(ctx.strip()) >= _MIN_PREDICT and self._on_predict:
                    self._on_predict(ctx, "zh")
            self._uia.read_async(_on_uia_text)
        else:
            with self._lock:
                ctx = self._buffer
            if len(ctx.strip()) >= _MIN_PREDICT and self._on_predict:
                self._on_predict(ctx, display_lang)

    # ── Commit / learning ─────────────────────────────────────────

    def _commit_punctuation(self) -> None:
        with self._lock:
            raw = self._buffer.strip()
            self._buffer = ""
        self._dispatch_learn(raw)

    def _commit_enter(self) -> None:
        with self._lock:
            raw = self._buffer.strip()
            self._buffer = ""
        if _enter_should_learn(raw):
            self._dispatch_learn(raw)
        threading.Thread(target=self._uia.take_snapshot, daemon=True).start()

    def _dispatch_learn(self, raw_buffer: str) -> None:
        if not raw_buffer:
            return

        # ── 密码框检测（Win32 层）────────────────────────────────
        # 在 commit 触发学习的入口处再检查一次，
        # 确保即使 buffer 里积累了密码字符也不会写入数据库。
        if _is_focused_password_field():
            return

        # Buffer 含真实汉字
        if any(_is_chinese(c) for c in raw_buffer):
            lang = _label_language(raw_buffer)
            if self._on_learn:
                self._on_learn(raw_buffer, lang)
            return

        # 真实英文（含空格，非拼音形态）
        if not _is_pinyin_garbage(raw_buffer):
            lang = _label_language(raw_buffer)
            if self._on_learn:
                self._on_learn(raw_buffer, lang)
            return

        # 拼音 buffer → UIA 快照差分提取真实汉字
        threading.Thread(target=self._capture_via_uia, daemon=True).start()

    def _capture_via_uia(self) -> None:
        """等待 IME 上屏后，从 UIA 快照差分提取汉字并学习。"""
        time.sleep(_UIA_COMMIT_DELAY_S)
        delta = self._uia.read_delta()
        if delta and self._on_learn:
            lang = _label_language(delta)
            self._on_learn(delta, lang)
