"""启停交互、节流重连、子窗口管理与全局热键（自 console.py 拆分）。"""

from __future__ import annotations

import threading
import time

from PySide6.QtCore import QObject, QTimer, Signal

from .. import config
from .. import settings as st
from ..controller import ST_CONNECTING, ST_STOPPING, ST_RECONNECTING


class _HotkeyRelay(QObject):
    """keyboard 库回调线程 → Qt 主线程的信号中继（GUI 线程安全）。"""
    toggle_ct = Signal()
    switch_source = Signal()
    clear_captions = Signal()
    toggle_caption = Signal()


class ConsoleActionsMixin:
    """后台启停、3s 节流重连、来源/语种/外观交互、子窗与热键注册。"""

    def _restart_if_running(self):
        """带 3 秒节流的重连（限流 RPM 10：连续改设置会撞限额 → 服务端 400）。

        耗时的 restart（先 close 旧引擎再连新的，最长十几秒）在后台线程
        执行（G-审计 H3：主线程同步调用会假死 UI）。节流门按【发起时刻】
        记：节流窗内排队的重连真正执行时也刷新 _restart_gate_ms（G-低：
        旧版 _do_restart 不更新门，导致 3s 后又立刻再来一轮）。"""
        # R21-M7：空闲态早退——旧版 IDLE 下连改设置会挂 3.2s 定时器，
        # 用户随后开播刚连上就被无故重启
        if not (self.ctrl.running or self.ctrl.state == ST_CONNECTING
                or self.ctrl.state == ST_RECONNECTING):
            return
        now = time.perf_counter()
        if now - self._restart_gate_ms < 3.0:
            self.lbl_state.setText("设置已改（限流缓冲 3s 内合并重连）…")
            if self._restart_pending:
                return
            self._restart_pending = True

            def _do_restart():
                self._restart_pending = False
                self._restart_gate_ms = time.perf_counter()
                if (self.ctrl.running or self.ctrl.state == ST_CONNECTING
                        or self.ctrl.state == ST_RECONNECTING):
                    self._run_ctrl_async("restart")
            # 绑定 self 生命周期：窗口销毁后定时器随之取消（G-审计 M10）
            QTimer.singleShot(3200, self, _do_restart)
            return
        self._restart_gate_ms = now
        if (self.ctrl.running or self.ctrl.state == ST_CONNECTING
                or self.ctrl.state == ST_RECONNECTING):
            self.lbl_state.setText("设置已改，重连会话…（限流 RPM 10，稍候）")
            self._run_ctrl_async("restart")

    # ---------- 后台启停（G-审计 H3：主线程不做耗时生命周期操作） ----------
    def _run_ctrl_async(self, op: str):
        """在后台线程执行 ctrl.start()/stop()/restart()。

        连接最长 15s、关闭时分离式还要等在途 HTTP ASR（G-审计 H3：旧版
        在主线程同步调 ctrl.*，界面冻结、用户连"停止"都点不了）。
        controller 本身线程安全（内部锁 + _start_token 竞态防护 + 事件
        队列），这里只起线程；旧线程被新指令抢先时的正确性由 controller
        的 token 校验保证（H5 已补齐失败分支的 token 检查）。"""
        # R20-M4 / R21 低-3：操作序号化 + 锁保护（跨线程 check-then-set）
        with self._op_lock:
            self._op_seq = getattr(self, "_op_seq", 0) + 1
            seq = self._op_seq
            self._op_pending = seq
        if op == "stop":
            # 即时反馈：按钮切"停止中…"（真实态由 controller 的 state
            # 事件回流；避免用户以为没点上而反复点）
            self.btn_start.setText("停止中…")
            self.btn_start.setDisabled(True)

        def _work():
            try:
                if op == "stop":
                    self.ctrl.stop()
                elif op == "restart":
                    self.ctrl.restart()
                else:
                    self.ctrl.start()
            except Exception as e:  # noqa: BLE001
                self._enqueue("error", f"会话操作失败: {e}")
            finally:
                # 仅当本操作仍是最新时才清守卫（序号匹配，锁内）
                with self._op_lock:
                    if getattr(self, "_op_pending", 0) == seq:
                        self._op_pending = 0

        t = threading.Thread(target=_work, daemon=True, name=f"ctrl-{op}")
        self._ctrl_op_threads.append(t)
        if len(self._ctrl_op_threads) > 8:  # 只留最近几条，防长会话列表堆积
            self._ctrl_op_threads = [x for x in self._ctrl_op_threads if x.is_alive()]
        t.start()

    def _on_source_changed(self):
        new = "mic" if self.btn_mic.isChecked() else "loopback"
        if new == self.cfg["source"]:
            return
        self.cfg["source"] = new
        st.update(source=new)
        self._restart_if_running()

    def _on_source_lang_changed(self, _idx):
        new = self.cmb_source_lang.currentData()
        if new == self.cfg.get("source_lang", "auto"):
            return
        self.cfg["source_lang"] = new
        st.update(source_lang=new)
        self._refresh_aure_hint()   # P3：auto↔手选切换时更新 DeepL 加速提示
        self._restart_if_running()

    def _on_lang_changed(self, _idx):
        new = self.cmb_lang.currentData()
        if new == self.cfg.get("lang"):
            return  # R18 低-5：值未变不写盘不重连
        self.cfg["lang"] = new
        st.update(lang=new)
        self._restart_if_running()

    # ---------- 清空字幕 ----------
    def _clear_captions(self):
        self.overlay.clear_all()
        self.lbl_state.setText("字幕已清空")

    # ---------- 历史窗口 ----------
    def _open_vocab(self):
        """打开生词本窗口（浏览/搜索/删除/Anki 导出）。

        独立顶级窗口（无 parent）——带 parent 会嵌入主窗无法关闭。
        单例：已开则聚焦，避免多窗并存（R14-L1）。"""
        try:
            vw = getattr(self, "_vocab_win", None)
            if vw is not None:
                # R20-H1：WA_DeleteOnClose 销毁后 Python 包装仍在——
                # isVisible() 会抛 RuntimeError，先探测并清失效引用
                try:
                    alive = vw.isVisible()
                except RuntimeError:
                    alive = False
                    self._vocab_win = None
                if alive:
                    if hasattr(vw, "_reload_current"):
                        vw._reload_current()  # R18 低-5：已开也刷新
                    vw.raise_()
                    vw.activateWindow()
                    return
            from ..vocab_view import VocabView
            from PySide6.QtCore import Qt as _Qt
            self._vocab_win = VocabView()
            self._vocab_win.setAttribute(_Qt.WA_DeleteOnClose, True)  # R19 低-18
            # R20-H1：销毁即清引用（对照 history_view._on_win_destroyed）
            self._vocab_win.destroyed.connect(self._on_vocab_destroyed)
            self._vocab_win.show()
            self._sync_child_titlebar(self._vocab_win)
        except Exception as e:  # noqa: BLE001
            self._set_err(f"生词本打开失败: {e}")

    def _on_vocab_destroyed(self, *_a):
        self._vocab_win = None

    def _open_history(self):
        try:
            from .. import history_view
            w = history_view.open_window()
            if w is not None:
                self._sync_child_titlebar(w)
        except Exception as e:  # noqa: BLE001
            self._set_err(f"历史窗口打开失败: {e}")

    # ---------- 显示/隐藏字幕 ----------
    def _toggle_caption_visible(self):
        """热键路径（Ctrl+Alt+B）：切换并同步按钮态。

        R21-M1：淡出中 caption_hidden 仍 False（isVisible True）——
        必须把"正在淡出"视同已隐藏，热键才能撤回。"""
        self._apply_caption_visibility(
            self.overlay.caption_hidden or self.overlay.is_fading_out)

    def _toggle_caption(self, _checked=False):
        """按钮路径：按钮 checked 态已由 Qt 翻转，这里按目标态执行。
        checked=True -> 显示；False -> 隐藏。"""
        self._apply_caption_visibility(self.btn_caption.isChecked())

    def _apply_caption_visibility(self, show: bool):
        """目标态与当前动画目标一致时跳过——快速连按/热键+按钮双路径
        并发时防抖（淡出进行中再点显示会取消动画恢复，反之亦然；
        一致则零开销）。"""
        if show:
            if (self.overlay.isVisible() and self.overlay.windowOpacity() > 0.5
                    and not self.overlay.is_fading_out):
                return  # 已显示（或淡入中），不重启动画
            # R20-M5：淡出前半段（仍可见且 opacity>0.5）的「显示」请求
            # 必须取消淡出——旧版早退后动画结束仍 hide
            self.overlay.show_caption()
            self.lbl_state.setText("字幕已显示")
        else:
            if not self.overlay.isVisible():
                return  # 已隐藏
            self.overlay.fade_out_and_hide()
            self.lbl_state.setText("字幕已隐藏（Ctrl+Alt+B 或「显示字幕」按钮再显示）")
        # 双路径同步按钮态（blockSignals 防回环）
        self.btn_caption.blockSignals(True)
        self.btn_caption.setChecked(show)
        self.btn_caption.blockSignals(False)

    def _on_slider(self, key, value, val_lbl, fmt):
        val_lbl.setText(fmt.format(value))
        self.cfg[key] = value
        st.update(**{key: value})
        self.overlay.apply_cfg(self.cfg)
        if hasattr(self, "_refresh_appearance_summary"):
            self._refresh_appearance_summary()

    def _on_check(self, key, value):
        self.cfg[key] = value
        st.update(**{key: value})
        self.overlay.apply_cfg(self.cfg)

    def _toggle_ct(self):
        on = self.overlay.toggle_click_through()
        self.btn_ct.setChecked(on)

    def _on_start_stop(self):
        """启停按钮：只发指令，不在主线程做连接/关闭（G-审计 H3）。

        旧实现在主线程直接 ctrl.start()/stop()：connect 最长 15s、分离式
        close 还要等在途 HTTP ASR——期间界面完全冻结（按钮 disabled、
        窗口不重绘，用户连"停止"都点不了）。现在：
        - 点击即时反馈（按钮文字/禁用态）；
        - 后台线程跑 ctrl.*；真实状态由 controller 的 state 事件回流；
        - 连点保护：停止指令一到，尚未完成的旧 start 线程醒来会因
          controller 的 token 校验自动作废（H5 已保证不覆盖状态）。"""
        pending = getattr(self, "_op_pending", 0)
        if (self.ctrl.running or self.ctrl.state == ST_CONNECTING
                or self.ctrl.state == ST_RECONNECTING):
            self.overlay.set_status("已停止")
            self._run_ctrl_async("stop")
        elif pending and self.btn_start.text() == "取消连接":
            # R20-M4：start 已发出但 ctrl.state 尚未置 CONNECTING 的窗口——
            # 按钮已是「取消连接」，此时点击应发 stop（取消），旧版被
            # _op_pending 守卫静默吞掉。ctrl.stop() 会推进 token 作废在飞 start。
            self.overlay.set_status("已停止")
            self._run_ctrl_async("stop")
        elif self.ctrl.state == ST_STOPPING or pending:
            # 收尾中 / 已有 stop/restart 在飞：忽略连点
            return
        else:
            self._set_err("")
            self.overlay.clear_all()
            # 点击即进入"连接中…"视觉态（state 事件到达前不可重复点开始；
            # 但按钮保持可点——再点一次等价于「取消连接」，见 _on_state）
            self.btn_start.setText("取消连接")
            self._run_ctrl_async("start")

    # ================= 热键 =================
    def _register_hotkeys(self):
        try:
            import keyboard
            # 跨线程中继：keyboard 回调线程只 emit 信号 -> Qt 主线程执行动作
            # （回调线程直接碰 GUI 控件是未定义行为，间歇崩溃根源）
            self._hotkey_relay = _HotkeyRelay(self)  # R18 低-5：挂 parent
            self._hotkey_relay.toggle_ct.connect(self._toggle_ct)
            self._hotkey_relay.switch_source.connect(self._hotkey_switch_source)
            self._hotkey_relay.clear_captions.connect(self._clear_captions)
            self._hotkey_relay.toggle_caption.connect(self._toggle_caption_visible)
            keyboard.add_hotkey(config.HOTKEY_TOGGLE_CLICKTHROUGH,
                                self._hotkey_relay.toggle_ct.emit)
            keyboard.add_hotkey(config.HOTKEY_SWITCH_SOURCE,
                                self._hotkey_relay.switch_source.emit)
            keyboard.add_hotkey(config.HOTKEY_CLEAR_CAPTIONS,
                                self._hotkey_relay.clear_captions.emit)
            keyboard.add_hotkey(config.HOTKEY_TOGGLE_CAPTION,
                                self._hotkey_relay.toggle_caption.emit)
        except Exception as e:  # noqa: BLE001
            # 不再全静默：无管理员权限等场景热键注册会失败，用户需要
            # 知道热键不可用（否则以为快捷键坏了到处找），控制台按钮仍可用
            self._set_err(f"全局热键不可用（权限不足？按钮仍可正常用）: {e}"[:200])

    def _hotkey_switch_source(self):
        new = "loopback" if self.cfg["source"] == "mic" else "mic"
        self.cfg["source"] = new
        st.update(source=new)
        self.btn_mic.setChecked(new == "mic")
        self.btn_loop.setChecked(new == "loopback")
        self._restart_if_running()
