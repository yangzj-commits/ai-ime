"""
System tray icon — v3.1

变更（v3.1）：新增"状态监控"菜单项，支持 on_open_status 回调。
"""

import threading
from PIL import Image, ImageDraw
import pystray
from pystray import MenuItem as Item


def _make_icon(color: str = "#89b4fa") -> Image.Image:
    img  = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse([4, 4, 60, 60], fill=color)
    draw.ellipse([22, 22, 42, 42], fill="#1e1e2e")
    return img


class TrayIcon:
    def __init__(
        self,
        on_pause,
        on_resume,
        on_quit,
        on_open_settings,
        on_open_status=None,    # 新增：打开状态监控窗口
    ):
        self._on_pause    = on_pause
        self._on_resume   = on_resume
        self._on_quit     = on_quit
        self._on_settings = on_open_settings
        self._on_status   = on_open_status
        self._paused      = False
        self._icon        = None

    def _toggle_pause(self, icon, item):
        self._paused = not self._paused
        if self._paused:
            icon.icon = _make_icon("#6c7086")
            self._on_pause()
        else:
            icon.icon = _make_icon("#89b4fa")
            self._on_resume()
        icon.update_menu()

    def _build_menu(self):
        items = [
            Item(
                lambda _: "Resume  恢复" if self._paused else "Pause  暂停",
                self._toggle_pause,
            ),
        ]

        # 状态监控（可选）
        if self._on_status:
            items.append(
                Item("AI 状态监控", lambda *_: self._on_status())
            )

        items.append(
            Item("Settings / 设置", lambda *_: self._on_settings())
        )
        items.append(pystray.Menu.SEPARATOR)
        items.append(
            Item("Quit  退出", lambda *_: self._on_quit())
        )
        return pystray.Menu(*items)

    def start(self):
        self._icon = pystray.Icon(
            name  = "ai_ime",
            icon  = _make_icon(),
            title = "AI IME v3 — listening",
            menu  = self._build_menu(),
        )
        threading.Thread(target=self._icon.run, daemon=True).start()

    def stop(self):
        if self._icon:
            self._icon.stop()
