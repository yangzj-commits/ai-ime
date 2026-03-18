"""
AI IME v3.9 — background mode entry point.

变更（v3.9）：
  - Ollama 预测传入 ngram_hints（N-gram 候选词），提升预测相关性
  - Tab 键快速插入：listener 捕获 Tab，调用 overlay.accept_top()
  - StatusWindow 独立状态监控窗口
  - _ollama_enabled 开关
"""

import os
import sys
import threading
from typing import List

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core.predictor           import Predictor
from background.listener      import KeyboardListener
from background.overlay       import Overlay
from background.tray          import TrayIcon
from background.settings      import SettingsWindow, load_ui_settings
from background.status_window import StatusWindow

_DEBOUNCE_S = 0.5


class App:
    def __init__(self):
        self.predictor = Predictor()
        ui = load_ui_settings(self.predictor.storage)

        self.overlay = Overlay(
            on_accept    = self._on_accept,
            width        = ui["overlay_w"],
            height       = ui["overlay_h"],
            alpha        = ui["overlay_alpha"],
            font_size    = ui["overlay_font"],
            font_family  = ui["global_font_family"],
        )
        self.settings = SettingsWindow(
            self.predictor,
            overlay             = self.overlay,
            on_key_saved        = self._on_key_saved,
            on_maintenance_done = self._on_maintenance_done,
        )
        self.status_win = StatusWindow(
            predictor          = self.predictor,
            overlay            = self.overlay,
            get_ollama_enabled = lambda: self._ollama_enabled,
            on_toggle_ollama   = self._toggle_ollama,
            on_open_settings   = self._on_open_settings,
        )
        self.listener = KeyboardListener(
            on_predict         = self._on_predict,
            on_learn           = self._on_learn,
            on_toggle_language = self._on_toggle_language,
            on_tab_accept      = self._on_tab_accept,   # Tab 键回调
        )
        self.tray = TrayIcon(
            on_pause         = self._on_pause,
            on_resume        = self._on_resume,
            on_quit          = self._on_quit,
            on_open_settings = self._on_open_settings,
            on_open_status   = self._on_open_status,
        )

        self._current_lang    = "en"
        self._debounce_timer: threading.Timer | None = None
        self._last_local:  List[str] = []
        self._last_ollama: List[str] = []
        self._last_ai:     List[str] = []
        self._last_lang:   str       = "en"
        self._ollama_enabled: bool   = True

    # ══════════════════════════════════════════════════════════════
    #  Tab 键插入
    # ══════════════════════════════════════════════════════════════

    def _on_tab_accept(self) -> None:
        """listener 捕获 Tab 后，在主线程里触发插入第一个候选词。"""
        self.overlay.root.after(0, self.overlay.accept_top)

    # ══════════════════════════════════════════════════════════════
    #  预测
    # ══════════════════════════════════════════════════════════════

    def _on_predict(self, context: str, language: str) -> None:
        self._current_lang = language
        self._last_lang    = language

        local = self.predictor.predict_local(context, language, top_k=4)
        self._last_local  = local
        self._last_ollama = []
        self._last_ai     = []

        self.overlay.root.after(
            0, lambda: self.overlay.show_predictions(local, [], [], language)
        )

        if self._debounce_timer is not None:
            self._debounce_timer.cancel()

        self._debounce_timer = threading.Timer(
            _DEBOUNCE_S, self._fire_async_predict,
            args=(context, language, local),
        )
        self._debounce_timer.daemon = True
        self._debounce_timer.start()

    def _fire_async_predict(
        self, context: str, language: str, local: List[str]
    ) -> None:
        # ── Ollama（传入 ngram_hints 提升预测质量）──────────────────
        if self._ollama_enabled and self.predictor.ollama_ok:
            def _ollama_cb(preds: List[str]):
                self._last_ollama = preds
                self.overlay.root.after(
                    0, lambda: self.overlay.show_predictions(
                        self._last_local, preds, self._last_ai, self._last_lang))

            def _ollama_st(state: str):
                self.overlay.root.after(
                    0, lambda: self.overlay.set_ollama_call_status(state))

            self.predictor.predict_ollama_async(
                context, language,
                ngram_hints      = local,   # ← N-gram 候选词注入 prompt
                callback         = _ollama_cb,
                on_ollama_status = _ollama_st,
            )

        # ── Gemini API ──────────────────────────────────────────────
        if self.predictor.api_key:
            def _api_cb(ai: List[str]):
                self._last_ai = ai
                self.overlay.root.after(
                    0, lambda: self.overlay.show_predictions(
                        self._last_local, self._last_ollama, ai, self._last_lang))

            def _api_st(state: str):
                self.overlay.root.after(
                    0, lambda: self.overlay.set_api_call_status(state))

            self.predictor.predict_api_async(
                context, language,
                callback      = _api_cb,
                on_api_status = _api_st,
            )

    # ══════════════════════════════════════════════════════════════
    #  学习
    # ══════════════════════════════════════════════════════════════

    def _on_learn(self, text: str, language: str) -> None:
        if self._debounce_timer:
            self._debounce_timer.cancel()
            self._debounce_timer = None
        def _do():
            self.predictor.learn(text, language)
            if len(text.strip()) >= 5:
                self.overlay.show_learned(text[:30], language)
        self.overlay.root.after(0, _do)

    # ══════════════════════════════════════════════════════════════
    #  Ollama 开关
    # ══════════════════════════════════════════════════════════════

    def _toggle_ollama(self) -> None:
        self._ollama_enabled = not self._ollama_enabled
        self.overlay.root.after(
            0, lambda: self.overlay.set_ollama_status(
                self.predictor.ollama_ok, self._ollama_enabled))
        print(f"[App] Ollama 层已{'启用' if self._ollama_enabled else '禁用'}")

    # ══════════════════════════════════════════════════════════════
    #  杂项回调
    # ══════════════════════════════════════════════════════════════

    def _on_toggle_language(self) -> None:
        lang = "zh" if self._current_lang == "en" else "en"
        self._current_lang = lang
        self.listener.set_language(lang)
        self.overlay.root.after(0, lambda: self.overlay.set_language(lang))

    def _on_accept(self, text: str) -> None:
        try:
            import pyperclip
            from pynput.keyboard import Controller, Key
            ctrl = Controller()
            old  = pyperclip.paste()
            pyperclip.copy(text + " ")
            with ctrl.pressed(Key.ctrl):
                ctrl.press("v"); ctrl.release("v")
            threading.Timer(0.3, lambda: pyperclip.copy(old)).start()
        except Exception as e:
            print(f"[accept] {e}")

    def _on_pause(self) -> None:
        if self._debounce_timer: self._debounce_timer.cancel()
        self.overlay.root.after(0, lambda: self.overlay.set_paused(True))
        self.listener.stop()

    def _on_resume(self) -> None:
        self.overlay.root.after(0, lambda: self.overlay.set_paused(False))
        self.listener.start()

    def _on_quit(self) -> None:
        if self._debounce_timer: self._debounce_timer.cancel()
        self.listener.stop()
        self.tray.stop()
        self.status_win.close()
        self.predictor.close()
        self.overlay.root.after(0, self.overlay.quit)

    def _on_open_settings(self) -> None:
        self.overlay.root.after(0, self.settings.open)

    def _on_open_status(self) -> None:
        self.overlay.root.after(0, self.status_win.open)

    def _on_key_saved(self, has_key: bool) -> None:
        self.overlay.root.after(0, lambda: self.overlay.set_api_status(has_key))

    def _on_maintenance_done(self, summary: dict) -> None:
        self.overlay.root.after(0, lambda: self.overlay.set_maintenance_done(summary))

    def _startup_maintenance(self) -> None:
        try:
            r = self.predictor.run_maintenance()
            if r["history_deleted"] > 0 or r["vacuumed"]:
                self.overlay.root.after(0, lambda: self.overlay.set_maintenance_done(r))
        except Exception as e:
            print(f"[maintenance] {e}")

    # ══════════════════════════════════════════════════════════════
    #  启动
    # ══════════════════════════════════════════════════════════════

    def run(self) -> None:
        self.tray.start()
        self.listener.start()

        stats = self.predictor.get_stats()
        self.overlay.set_initial_count(stats["total"])
        self.overlay.root.after(
            0, lambda: self.overlay.set_api_status(bool(self.predictor.api_key)))

        # Ollama 状态延迟 2 秒刷新（等后台检测线程完成）
        self.overlay.root.after(
            2000, lambda: self.overlay.set_ollama_status(
                self.predictor.ollama_ok, self._ollama_enabled))

        threading.Thread(target=self._startup_maintenance, daemon=True).start()

        k = f"…{self.predictor.api_key[-4:]}" if self.predictor.api_key else "未设置"
        print(f"AI IME v3.9  |  Gemini: {k}  |  UIA: {self.listener._uia._uia_ok}")
        self.overlay.run()


if __name__ == "__main__":
    App().run()
