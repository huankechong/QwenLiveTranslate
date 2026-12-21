"""主题同步、DWM 标题栏暗色化与错误提示行写入口（自 console.py 拆分）。"""

from __future__ import annotations

import sys

from PySide6.QtCore import QSize

from .. import settings as st
from .. import theme


class ConsoleThemeMixin:
    """主题应用/切换、Windows DWM 标题栏与错误行统一写入口。"""

    def _apply_theme(self):
        """按当前 cfg.theme 应用整套 QSS（切换主题即调此方法）。"""
        self.tk = theme.get(self.cfg.get("theme", "dark"))
        self.setStyleSheet(theme.console_qss(self.tk))
        # 语义色相关的独立控件同步
        self.lbl_key.setStyleSheet(
            f"color:{self._key_color()}; font-size:11px; font-weight:600;")
        self.lbl_err.setStyleSheet(
            f"color:{self.tk['bad']}; font-size:11px;")
        self.btn_theme.setToolTip(
            "切换浅色主题" if self.tk["name"] == "dark" else "切换深色主题")
        # 几何太阳/月亮图标（随主题切换 & 换色）
        try:
            from PySide6.QtGui import QIcon
            self._icons_theme = theme.sun_moon_icons(self.tk)
            # 暗色主题显示"太阳"（点了去亮）；亮色显示"月亮"
            self.btn_theme.setIcon(QIcon(self._icons_theme[
                "sun" if self.tk["name"] == "dark" else "moon"]))
            self.btn_theme.setIconSize(QSize(18, 18))
        except Exception:  # noqa: BLE001
            pass
        # 系统标题栏/边框随主题暗色化（Windows DWM，仅 Windows 生效）
        self._apply_titlebar_theme()
        # 眼睛图标随主题换色（fg_dim 不同）——按当前明文/掩码态选图标
        # （R18 低-5：旧版无条件重置为 closed，明文显示中切主题图标翻回闭眼）
        try:
            from .. import theme as _th
            from PySide6.QtGui import QIcon
            self._icon_eye = _th.eye_icons(self.tk)
            shown = self.btn_key_eye.isChecked()
            self.btn_key_eye.setIcon(QIcon(self._icon_eye["open" if shown else "closed"]))
        except Exception:  # noqa: BLE001
            pass

    def _set_err(self, msg: str, ok: bool = False) -> None:
        """错误/提示行统一写入口（R20-L1：文案与颜色同源——旧版测试连接
        成功后 lbl_err 变绿，后续运行时报错只 setText 不换色，红字显示成绿）。"""
        self.lbl_err.setText(msg)
        color = self.tk["ok"] if ok else self.tk["bad"]
        self.lbl_err.setStyleSheet(f"color:{color}; font-size:11px;"
                                   + (" font-weight:600;" if ok else ""))

    def _key_color(self) -> str:
        return self.tk["ok"] if self._has_any_key() else self.tk["bad"]

    @staticmethod
    def _dwm_dark(hwnd: int, dark: bool) -> None:
        """单窗口 DWM 暗色标题栏（R19 低-18：三处重复循环收敛为一个函数）。"""
        import ctypes
        for attr in (20, 19):  # 新版属性号优先，失败回退旧版
            r = ctypes.c_int(1 if dark else 0)
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    hwnd, attr, ctypes.byref(r), 4) == 0:
                break

    def _apply_titlebar_theme(self):
        """Windows DWM 标题栏/边框暗色化，与主题联动。

        DWMWA_USE_IMMERSIVE_DARK_MODE=20（Win10 1809+；旧系统回退 19），
        非 Windows 平台静默跳过。历史窗/生词窗（若开着）同步处理。
        """
        if sys.platform != "win32":
            return
        dark = self.tk["name"] == "dark"
        self._dwm_dark(int(self.winId()), dark)
        # 历史窗若开着，跟随（winId() 调用会强制 native，安全）
        try:
            from .. import history_view
            if history_view._WIN is not None:
                self._dwm_dark(int(history_view._WIN.winId()), dark)
        except Exception:  # noqa: BLE001
            pass
        # 生词窗同样联动（R18 低-5：旧版漏了它）
        try:
            vw = getattr(self, "_vocab_win", None)
            if vw is not None:
                self._dwm_dark(int(vw.winId()), dark)
        except RuntimeError:
            self._vocab_win = None   # R20-H1
        except Exception:  # noqa: BLE001
            pass

    def _sync_child_titlebar(self, win) -> None:
        """新开的子窗口立即同步当前主题标题栏（R19 低-18：旧版要等下次
        切主题才暗色化）。"""
        if sys.platform != "win32":
            return
        try:
            self._dwm_dark(int(win.winId()), self.tk["name"] == "dark")
        except Exception:  # noqa: BLE001
            pass

    def _toggle_theme(self):
        new = "light" if self.cfg.get("theme", "dark") == "dark" else "dark"
        self.cfg["theme"] = new
        st.update(theme=new)
        self._apply_theme()
        # 历史窗若开着，跟随重刷
        try:
            from .. import history_view
            if history_view._WIN is not None:
                history_view._WIN.retheme()
        except Exception:  # noqa: BLE001
            pass
        # 生词窗若开着，同样跟随（G-低：旧版漏联动，切主题后生词窗
        # 仍是旧色，且 vocab_view 构造时硬编码 dark 主题）
        try:
            vw = getattr(self, "_vocab_win", None)
            if vw is not None and hasattr(vw, "retheme"):
                vw.retheme()
        except RuntimeError:
            self._vocab_win = None   # R20-H1：已销毁的引用清掉
        except Exception:  # noqa: BLE001
            pass
