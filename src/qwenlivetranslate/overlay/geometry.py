"""几何布局、多屏恢复、拖拽、点击穿透与 Windows nativeEvent（自 overlay.py 拆分）。"""

from __future__ import annotations

import ctypes
import ctypes.wintypes

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtGui import QFont, QFontMetrics, QGuiApplication

from .. import theme

GWL_EX_STYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_NOACTIVATE = 0x08000000

FONT_FAMILY = "Microsoft YaHei UI"

# 边缘缩放热区（px，物理像素；16px 手感宽松，8px 需要太精准）
EDGE_MARGIN = 16
MIN_W, MAX_W_EXTRA = 500, 1600   # 宽度范围（MAX 与屏幕钳制取小）
MIN_H, MAX_H = 90, 1200          # 高度范围

# Windows 原生边缘缩放（WM_NCHITTEST）
WM_NCHITTEST = 0x0084
WM_ENTERSIZEMOVE = 0x0231
WM_EXITSIZEMOVE = 0x0232
HTLEFT = 10
HTRIGHT = 11
HTTOP = 12
HTTOPLEFT = 13
HTTOPRIGHT = 14
HTBOTTOM = 15
HTBOTTOMLEFT = 16
HTBOTTOMRIGHT = 17


def _set_click_through(hwnd: int, enable: bool):
    style = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_EX_STYLE)
    if enable:
        style |= WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE
    else:
        style &= ~WS_EX_TRANSPARENT
        style &= ~WS_EX_NOACTIVATE
    ctypes.windll.user32.SetWindowLongW(hwnd, GWL_EX_STYLE, style)


def _line_h(px: int) -> int:
    f = QFont(FONT_FAMILY)
    f.setPixelSize(px)
    return QFontMetrics(f).height()


class OverlayGeometryMixin:
    """外观/高度分配、多屏位置恢复、原生边缘缩放、拖拽与点击穿透。"""

    def _restore_or_default_pos(self, screen):
        """优先恢复上次位置，否则默认右下角。

        R19-M1：边界校验不能只用传入 screen（init_ui 在 move 前取到的永远
        是主屏矩形）——先按记忆坐标查它实际落在哪块屏上再验证，都不命中
        才回退主屏。"""
        x, y = self.cfg.get("win_x"), self.cfg.get("win_y")
        if x is not None and y is not None:
            geo = None
            try:
                from PySide6.QtCore import QPoint as _QP
                # 用窗口中心点（而不是左上角）判断落在哪块屏
                scr = QGuiApplication.screenAt(_QP(x + self.width() // 2,
                                                   y + 40))
                if scr is not None:
                    geo = scr.availableGeometry()
                else:
                    for s in QGuiApplication.screens():
                        g = s.availableGeometry()
                        if g.contains(x + self.width() // 2, y + 40):
                            geo = g
                            break
            except Exception:  # noqa: BLE001
                geo = None
            if geo is None:
                geo = screen  # 屏拓扑变了（记忆屏已拔）：回退传入屏校验
            if (geo.left() <= x <= geo.right() + 1 - 120
                    and geo.top() <= y <= geo.bottom() + 1 - 60):
                self.move(x, y)
                return
        w = self.width()
        self.move(max(screen.left(), screen.right() - w - 40),
                  max(screen.top(), screen.bottom() - 280))

    # ---------- 外观/尺寸 ----------
    def apply_cfg(self, cfg: dict):
        self.cfg = cfg
        screen = self._current_screen_geo()
        width = min(int(cfg.get("width", 820)), screen.width() - 80)
        scale = float(cfg.get("font_scale", 1.0))
        opacity = float(cfg.get("bg_opacity", 0.9))
        max_lines = int(cfg.get("max_lines", 8))
        show_orig = bool(cfg.get("show_original", True))

        alpha = int(round(opacity * 255))
        self.frame.setStyleSheet(
            f"#captionFrame {{"
            f" background: rgba(16,18,24,{alpha});"
            f" border-radius: {theme.R_WINDOW}px;"
            f" border: 1px solid rgba(120,128,160,{int(alpha * 0.28)});"
            f"}}"
        )

        fs_orig = max(10, int(15 * scale))   # 原文基准 13→15px（用户反馈偏小）
        fs_trans = max(11, int(17 * scale))
        src_lines = max(2, round(max_lines * 0.4))
        trans_lines = max(2, max_lines - src_lines)
        src_h = src_lines * _line_h(fs_orig) + 4
        trans_h = trans_lines * _line_h(fs_trans) + 4

        status_h = 16
        btn_h = 24
        pads = 8 + 4 + 4 + 8 + 4   # 上下边距+间距
        auto_total = pads + btn_h + status_h + trans_h + (src_h if show_orig else 0)
        # 用户拖出的高度优先（None=自适应）；至少能装下按钮行+状态行。
        # 极端矮窗护栏：用户高度装不下"两块各一行+固定件"时，忽略用户
        # 高度、退回自适应（原文只显示一两句的最终解——窗口太矮是物理
        # 无解，撑到能装下为止）
        min_total = pads + btn_h + status_h + 40
        if show_orig:
            bare_min = (pads + btn_h + status_h
                        + (_line_h(fs_orig) + 4) + (_line_h(fs_trans) + 4))
            min_total = max(min_total, bare_min)
        total = max(min_total, int(cfg["height"])) if cfg.get("height") else auto_total

        # ---------- 文本块高度分配（修复拖小时重叠） ----------
        # 可用空间 = 总高 - 非文本部分。旧代码只处理"拖大给译文"，
        # 拖小时 src/trn 固定高度之和超出可用空间 → 布局压缩重叠。
        # 现按需求分配：富余全给译文；不足时按【需求比例】削减（各保底
        # 2 行）——按需削减会把原文削到 1 行（用户实测"原文只能显示
        # 一两句"），比例削减保住原文的合理占比。
        avail = total - (pads + btn_h + status_h)
        if show_orig:
            floor2_src = 2 * _line_h(fs_orig) + 4   # 目标保底：两行（v1.0.4 反馈）
            floor2_trn = 2 * _line_h(fs_trans) + 4
            floor1_src = _line_h(fs_orig) + 4       # 极端下限：一行
            floor1_trn = _line_h(fs_trans) + 4
            # 保底优先级（空间紧张时逐级退让，译文先让路）：
            # both2 → src2+trn1 → both1（bare_min 护栏保证 both1 恒可达）
            if floor2_src + floor2_trn <= avail:
                h_min_src, h_min_trn = floor2_src, floor2_trn
            elif floor2_src + floor1_trn <= avail:
                h_min_src, h_min_trn = floor2_src, floor1_trn
            else:
                h_min_src, h_min_trn = floor1_src, floor1_trn
            want_src = max(h_min_src, src_h)
            want_trn = max(h_min_trn, trans_h)
            if want_src + want_trn <= avail:
                src_alloc = want_src            # 富余（拖大）：增量全给译文
                trn_alloc = avail - want_src
            else:                               # 不足（拖小）：按需求比例削减
                over = want_src + want_trn - avail
                cut_src = max(h_min_src,
                              want_src - round(over * want_src / (want_src + want_trn)))
                cut_trn = max(h_min_trn,
                              want_trn - round(over * want_trn / (want_src + want_trn)))
                # 比例削完仍超（某块已到保底）：剩余缺口从【另一块】扣，
                # 且被扣块自身不许击穿保底——击穿则本块回吐（宁超不叠）
                rest = cut_src + cut_trn - avail
                while rest > 0:
                    moved = False
                    if cut_src > h_min_src:
                        give = min(rest, cut_src - h_min_src)
                        cut_src -= give; rest -= give; moved = True
                    if cut_trn > h_min_trn:
                        give = min(rest, cut_trn - h_min_trn)
                        cut_trn -= give; rest -= give; moved = True
                    if not moved:
                        break  # 双双保底仍超（极端矮窗）：layout 已尽力，接受
                src_alloc = cut_src
                trn_alloc = cut_trn
            self.src_browser.setFixedHeight(src_alloc)
            self.trn_browser.setFixedHeight(trn_alloc)
        else:
            self.trn_browser.setFixedHeight(max(_line_h(fs_trans) + 4, avail))
        self.src_browser.setVisible(show_orig)
        self.src_browser.setStyleSheet(
            f"background:transparent; border:none; padding:0; margin:0;"
            f" font-family:'{FONT_FAMILY}'; font-size:{fs_orig}px;"
        )
        self.trn_browser.setStyleSheet(
            f"background:transparent; border:none; padding:0; margin:0;"
            f" font-family:'{FONT_FAMILY}'; font-size:{fs_trans}px;"
        )
        self._apply_latency_badge()

        # 不用 setFixed*：钉死尺寸会让 OS 原生边缘缩放（WM_NCHITTEST 路径）被
        # 布局约束弹回。改为 min 限制下限 + max 留足缩放空间。
        self.setMinimumWidth(min(MIN_W, width))
        self.setMinimumHeight(min(MIN_H, total))
        self.setMaximumWidth(min(MAX_W_EXTRA, screen.width()))
        self.setMaximumHeight(MAX_H)
        self.resize(width, total)
        # 钳制到屏幕内；记忆位置由 g.x()/g.y() 保持（只钳制，不重排锚点）
        g = self.geometry()
        self.move(
            max(screen.left(), min(g.x(), screen.right() + 1 - width)),
            max(screen.top(), min(g.y(), screen.bottom() + 1 - total)),
        )

    # ---------- Windows 原生边缘缩放 ----------
    def nativeEvent(self, event_type, message):
        """WM_NCHITTEST：把窗口边缘上报为原生缩放边框（OS 接管拖拽）。

        真机可靠方案——此前 Qt 手动 mousePress/Move 分流方案在真实事件
        分发链上被子控件遮挡不可靠（offscreen 直调处理器掩盖了该问题）。

        坐标全程用物理像素（GetWindowRect + lParam 均为物理），
        天然规避高 DPI 下逻辑/物理像素错位的热区偏移。
        """
        if self._click_through:
            return super().nativeEvent(event_type, message)
        try:
            # Qt/Windows 原生事件类型串是大写 MSG（写成小写会静默不匹配）
            if event_type == "windows_generic_MSG":
                msg = ctypes.wintypes.MSG.from_address(int(message))
                if msg.message == WM_NCHITTEST:
                    rect = ctypes.wintypes.RECT()
                    hwnd = int(self.winId())
                    if ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                        sx = ctypes.c_short(msg.lParam & 0xFFFF).value
                        sy = ctypes.c_short((msg.lParam >> 16) & 0xFFFF).value
                        px, py = sx - rect.left, sy - rect.top
                        w, h = rect.right - rect.left, rect.bottom - rect.top
                        m = EDGE_MARGIN
                        near_l = px <= m
                        near_r = px >= w - m
                        near_t = py <= m
                        near_b = py >= h - m
                        if near_r and near_b:
                            return True, HTBOTTOMRIGHT
                        if near_l and near_b:
                            return True, HTBOTTOMLEFT
                        if near_l and near_t:
                            return True, HTTOPLEFT
                        if near_r and near_t:
                            return True, HTTOPRIGHT
                        if near_l:
                            return True, HTLEFT
                        if near_r:
                            return True, HTRIGHT
                        if near_t:
                            return True, HTTOP
                        if near_b:
                            return True, HTBOTTOM
                elif msg.message == WM_EXITSIZEMOVE:
                    # OS 缩放/移动循环结束 → 此刻直接落盘几何。
                    # G-审计 M10：纯移动不写 height。
                    # R21 低-4：先停在飞防抖定时器（旧版 600ms 后再写一次）
                    if self._geo_save_timer is not None:
                        self._geo_save_timer.stop()
                    moved_only = (self._size_at_enter == (self.width(), self.height()))
                    self._persist_geometry(keep_height=moved_only)
                elif msg.message == WM_ENTERSIZEMOVE:
                    # 进入缩放循环：取消可能在飞的防抖保存（结束时会统一存）
                    self._size_at_enter = (self.width(), self.height())
                    if self._geo_save_timer is not None:
                        self._geo_save_timer.stop()
        except Exception:  # noqa: BLE001
            pass
        return super().nativeEvent(event_type, message)

    # ---------- 多屏支持 ----------
    def _current_screen_geo(self):
        """字幕窗所在屏的可用区（多屏正确）；取不到回退主屏。"""
        scr = QGuiApplication.screenAt(self.frameGeometry().center())
        if scr is None:
            scr = QGuiApplication.primaryScreen()
        return scr.availableGeometry()

    def _edge_at(self, pos):
        """返回命中边缘：'left'/'right'/'bottom'/'bottom_left'/'bottom_right'，中央 None。"""
        w, h = self.width(), self.height()
        m = EDGE_MARGIN
        near_l = pos.x() <= m
        near_r = pos.x() >= w - m
        near_b = pos.y() >= h - m
        if near_r and near_b:
            return "bottom_right"
        if near_l and near_b:
            return "bottom_left"
        if near_l:
            return "left"
        if near_r:
            return "right"
        if near_b:
            return "bottom"
        return None

    def event(self, e):
        """Qt 路径（整窗拖动）的几何持久化（防抖 600ms）。

        原生缩放走 WM_EXITSIZEMOVE 直接落盘，不经此路径；
        程序性 resize（启动 apply_cfg/双击恢复）时 mouseButtons 为空，天然不触发。
        """
        if e.type() == QEvent.Resize and self.isVisible():
            if QGuiApplication.mouseButtons() != Qt.NoButton:
                if self._geo_save_timer is None:
                    self._geo_save_timer = QTimer(self)
                    self._geo_save_timer.setSingleShot(True)
                    self._geo_save_timer.timeout.connect(self._persist_geometry)
                self._geo_save_timer.start(600)
        return super().event(e)

    def _persist_geometry(self, keep_height: bool = False):
        """把用户缩放/移动后的几何写回 settings（防抖后调用）。

        宽度钳制到 MIN_W..MAX_W_EXTRA（与窗口约束同口径，G-审计 M10：
        原 600~1400 与 MIN_W=500/MAX_W_EXTRA=1600 不一致）。
        keep_height=True：仅移动未改尺寸——不写 height，保住 height=None
        的自适应模式。"""
        try:
            from .. import settings as st
            w = max(MIN_W, min(MAX_W_EXTRA, self.width()))
            upd = {"width": int(w), "win_x": self.x(), "win_y": self.y()}
            if not keep_height:
                upd["height"] = int(self.height())
            st.update(**upd)
            self.cfg["width"] = int(w)
            # R21 低-4：坐标同步进 cfg（旧版只写盘，下次 apply_cfg 用旧坐标）
            self.cfg["win_x"] = self.x()
            self.cfg["win_y"] = self.y()
            if not keep_height:
                self.cfg["height"] = int(self.height())
        except Exception:  # noqa: BLE001
            pass

    def _relayout_browsers(self):
        """窗口高度变化后，把增量分配给译文块（原文块保持行数高度）。

        只处理【拖大】（avail 有富余全给译文）；拖小由 apply_cfg 的
        比例分配负责——这里若抢着 setFixedHeight 会把 apply_cfg 刚算好
        的原文两行保底压回一行（v1.0.4 后续反馈的根因之一）。
        译文保底两行，不足则不动（等下次 apply_cfg）。"""
        pads = 8 + 4 + 4 + 8 + 4
        fixed = pads + 24 + 16  # 按钮+状态行
        src_h = (self.src_browser.height()
                 if self.cfg.get("show_original", True) else 0)
        rest = self.height() - fixed - src_h
        if rest > 2 * _line_h(max(11, int(17 * float(self.cfg.get("font_scale", 1.0))))) + 4:
            self.trn_browser.setFixedHeight(rest)

    def resizeEvent(self, e):
        """OS 原生缩放驱动的高度变化分配给译文块。"""
        super().resizeEvent(e)
        # 延迟到布局稳定后重分配（resize 中 height() 可能是旧值）。
        # 绑定 self 生命周期（G-审计 M10：窗口销毁后挂起回调不执行）
        from PySide6.QtCore import QTimer as _QTimer
        _QTimer.singleShot(0, self, self._relayout_browsers)

    # ---------- 拖动 & 穿透 ----------
    def mousePressEvent(self, e):
        if self._click_through or e.button() != Qt.LeftButton:
            return
        self._press_pos = e.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, e):
        if self._press_pos is not None and e.buttons() & Qt.LeftButton:
            # R20-M6：按【鼠标全局位置】查目标屏（旧版按窗口当前中心查屏
            # 并钳制——窗口永远越不过屏边界，根本拖不到副屏）
            gp = e.globalPosition().toPoint()
            scr = QGuiApplication.screenAt(gp)
            screen = (scr.availableGeometry() if scr is not None
                      else self._current_screen_geo())
            g = self.frameGeometry()
            target = gp - self._press_pos
            x = max(screen.left(), min(target.x(), screen.right() + 1 - g.width()))
            y = max(screen.top(), min(target.y(), screen.bottom() + 1 - g.height()))
            self.move(x, y)

    def mouseReleaseEvent(self, _e):
        if self._press_pos is not None:
            try:
                from .. import settings as st
                st.update(win_x=self.x(), win_y=self.y())
                self.cfg["win_x"] = self.x()   # R21 低-4：cfg 同步
                self.cfg["win_y"] = self.y()
            except Exception:  # noqa: BLE001
                pass
        self._press_pos = None

    def mouseDoubleClickEvent(self, e):
        """双击非边缘区：高度恢复自适应（清除用户高度）。"""
        if self._edge_at(e.position().toPoint()) is None:
            try:
                from .. import settings as st
                # 先停掉可能在飞的防抖保存，防止旧高度在 600ms 后回写
                if self._geo_save_timer is not None:
                    self._geo_save_timer.stop()
                st.update(height=None)
                self.cfg["height"] = None
                self.apply_cfg(self.cfg)
                self.set_status("高度已恢复自适应")
            except Exception:  # noqa: BLE001
                pass

    def toggle_click_through(self) -> bool:
        self._click_through = not self._click_through
        _set_click_through(int(self.winId()), self._click_through)
        self._refresh_status()
        return self._click_through

    @property
    def click_through(self) -> bool:
        return self._click_through
