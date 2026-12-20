"""图形控制台：来源/语种选择、启停控制、外观实时调节、key 状态提示。

main.py 现在直接启动本控制台；字幕窗由本窗管理。
"""

from __future__ import annotations

import os
import queue
import sys
import threading
import time

from PySide6.QtCore import QObject, QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QComboBox, QFrame, QHBoxLayout,
    QLabel, QLineEdit, QPushButton, QSlider, QVBoxLayout, QWidget,
)

import settings as st
import config
import history
import theme
from controller import (
    ST_IDLE, ST_CONNECTING, ST_ERROR, ST_RUNNING, ST_STOPPING, ST_RECONNECTING,
    SessionController,
)
from overlay import CaptionOverlay

SPEECH_STARTED_MARK = "🎤 检测到语音"
SPEECH_STOPPED_MARK = "… 静音，翻译中"   # 断句判定：真实翻译延迟的计时起点
from providers.asr.http_batch import SEGMENT_DROPPED_MARK  # R21-M3：句丢弃对齐 t0


class _HotkeyRelay(QObject):
    """keyboard 库回调线程 → Qt 主线程的信号中继（GUI 线程安全）。"""
    toggle_ct = Signal()
    switch_source = Signal()
    clear_captions = Signal()
    toggle_caption = Signal()


class _EngineTestRelay(QObject):
    """引擎测试线程 → Qt 主线程的结果中继（信号跨线程 emit 安全）。

    G-低：旧实现每次点击都在函数内定义一个局部 QObject 子类——同一
    进程反复动态建元对象（Qt 元对象系统为类名做全局注册，长期有泄漏
    与重名开销）。收敛为模块级单类，console 持一个实例复用。"""
    done = Signal(bool, str)


def _btn(text, checkable=False):
    b = QPushButton(text)
    b.setCheckable(checkable)
    b.setCursor(Qt.PointingHandCursor)
    return b


def _lbl(text, w=72):
    """字段标签：只读按钮实现（QLabel 的 QSS 背景不裁圆角），
    圆角胶囊底 + 居中；禁用交互但不用 disabled 态（会换灰样式）。"""
    from PySide6.QtWidgets import QPushButton
    b = QPushButton(text)
    b.setObjectName("fieldLabel")
    b.setFixedWidth(w)
    b.setCursor(Qt.ArrowCursor)
    b.setFocusPolicy(Qt.NoFocus)
    b.setAttribute(Qt.WA_TransparentForMouseEvents, True)  # 鼠标完全穿透
    return b


def _val_lbl():
    """数值标签（滑杆右侧）：同 _lbl 病根——QLabel 背景不裁圆角且被全局
    QWidget 背景渲染成直角色块，改只读按钮胶囊。固定 48px 右对齐数值。"""
    from PySide6.QtWidgets import QPushButton
    b = QPushButton("")
    b.setObjectName("val")
    b.setFixedWidth(48)
    b.setCursor(Qt.ArrowCursor)
    b.setFocusPolicy(Qt.NoFocus)
    b.setAttribute(Qt.WA_TransparentForMouseEvents, True)
    return b


class Console(QWidget):
    def __init__(self):
        super().__init__()
        self.cfg = st.load()
        self.events: queue.Queue = queue.Queue()
        self.ctrl = SessionController(on_event=self._enqueue)
        # 上次重连时刻（perf_counter）；-inf 保证首次调用不被误节流
        # （perf_counter 原点接近 0 的系统上，0.0 初值会误拦第一次重连）
        self._restart_gate_ms = float("-inf")
        self._restart_pending = False        # 节流窗内已有排队重连
        # 历史入库 + 延迟计时状态
        self._hist_store = history.get_store()
        # 原文配对队列：分离式管线带 utt_id，按 ID 精确配对（G-审计 H6：
        # 旧版纯 FIFO 在 MT 丢句后会让后续原文/译文全部错位入库 + 生词本
        # 释义错配）；一体化引擎不带 ID（utt_id=None），仍走 FIFO。
        # 超过 30s 未消费视为陈旧，宁缺勿错。
        self._pending_srcs: list[dict] = []
        self._speech_t0: float | None = None  # 本句 speech_started 时间戳
        self._latency_ms: int | None = None
        # R19 低-18：分离式并发识别时单槽 t0 会串句——按到达顺序排队，
        # 译文终稿 FIFO 消费（worker 串行出译文，顺序天然对齐）。
        # R20-M3：加 30s 过期 + 上界 16（丢句/空识别不再让队头永久滞留，
        # 后续延迟角标不再整场虚高）
        self._speech_t0_queue: list[float] = []
        # 后台启停线程计数（仅诊断/测试观察用；主线程只发指令不阻塞，G-审计 H3）
        self._ctrl_op_threads: list[threading.Thread] = []
        self._op_lock = threading.Lock()   # R21 低-3：_op_seq/_op_pending 跨线程保护
        self._op_seq = 0
        self._op_pending = 0

        self.overlay = CaptionOverlay(self.cfg)
        self.overlay.show()

        self.init_ui()
        self.apply_ui_from_cfg()
        self._apply_theme()
        self.refresh_key_status()

        # 事件泵：controller 线程 -> Qt 主线程
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._drain)
        self.timer.start(80)

        self._register_hotkeys()

    # ================= UI =================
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
            import theme as _th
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

    def _engine_key_ready(self, pid: str) -> bool:
        """单引擎 key 是否就绪（档内 → 该厂商 env；R20-M2）。"""
        import providers.registry as reg
        if self._profile_key(pid):
            return True
        spec = reg.get(pid)
        for env_name in (spec.env_keys if spec else ()):
            if os.environ.get(env_name, "").strip():
                return True
        return False

    def _key_status(self) -> tuple[bool, str]:
        """按当前引擎模式推导 (是否就绪, 状态文案)。

        R20-M2：旧版文案无条件先查顶层 DashScope key——分离式只存过
        DashScope key 时红灯配「Key 已保存」文案；且一体化不查档内 key、
        分离式 or 判断跨厂商只配一侧也亮绿灯。现按模式分支：
        - 一体化：qwen 档内 key → 顶层 api_key → DASHSCOPE_API_KEY
        - 分离式：ASR 与 MT 分别判（同域 MT 跟随 ASR，R20-H3 口径），
          缺一侧文案指明缺哪侧。"""
        import providers.registry as reg
        if self.cfg.get("engine_mode") == "separated":
            asr_pid = self.cfg.get("asr_provider") or "siliconflow_sensevoice"
            mt_pid = self.cfg.get("mt_provider") or "siliconflow_chat"
            asr_ok = self._engine_key_ready(asr_pid)
            # 同域 MT 跟随 ASR key（解析层 R20-H3 同口径）
            mt_ok = self._engine_key_ready(mt_pid) or (
                asr_ok and self._same_domain(reg, asr_pid, mt_pid))
            if asr_ok and mt_ok:
                return True, "● 引擎 Key 已配置（识别+翻译）"
            missing = " / ".join(
                name for name, ok in (("识别", asr_ok), ("翻译", mt_ok)) if not ok)
            return False, f"● 缺 {missing} Key（分离式）"
        # 一体化（R21-M5：顺序与 providers._resolve 实际优先级对齐——
        # 档 → DASHSCOPE_API_KEY → 顶层 api_key；旧版先判顶层，env 存在
        # 旧 key 时界面显示「已保存」实际连接仍用 env，误导用户）
        if self._profile_key("qwen_livetranslate"):
            return True, "● Key 已保存（引擎配置档）"
        if os.environ.get(config.API_KEY_ENV, "").strip():
            return True, "● Key 用环境变量（优先于本地保存）"
        if (self.cfg.get("api_key") or "").strip():
            return True, "● Key 已保存（本地 settings.json）"
        return False, "● 未配置 Key"

    def _has_any_key(self) -> bool:
        return self._key_status()[0]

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
            import history_view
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
            import history_view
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

    def init_ui(self):
        self.setWindowTitle(f"Qwen LiveTranslate v{config.__version__} · 同传字幕")
        self.setFixedWidth(436)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        # ---- 标题 + 主题切换 + key 状态 ----
        top = QHBoxLayout()
        top.setSpacing(8)
        # 真居中：左右对称 stretch 包夹标题（label 自身 AlignCenter 不伸展无效）
        top.addStretch(1)
        title = QLabel("实时同传字幕")
        title.setObjectName("title")
        title.setAlignment(Qt.AlignCenter)
        top.addWidget(title)
        top.addStretch(1)
        # 主题切换：几何太阳/月亮 PNG（emoji 14px 下塌成彩点，弃用）
        self.btn_theme = _btn("")
        self.btn_theme.setFocusPolicy(Qt.NoFocus)  # 全态无边框：不参与键盘焦点
        self.btn_theme.setObjectName("icon")
        self.btn_theme.setFixedSize(32, 32)
        self.btn_theme.setCursor(Qt.PointingHandCursor)
        self.btn_theme.clicked.connect(self._toggle_theme)
        top.addWidget(self.btn_theme)
        self.lbl_key = QLabel("●")
        self.lbl_key.setTextFormat(Qt.PlainText)
        self.lbl_key.setStyleSheet("font-size:11px;")
        top.addWidget(self.lbl_key)
        root.addLayout(top)

        card = QFrame()
        card.setObjectName("card")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(16, 12, 16, 12)
        cl.setSpacing(12)

        # ---- 来源 ----
        row1 = QHBoxLayout()
        row1.setSpacing(8)
        lab1 = _lbl("声音来源")
        self.btn_mic = _btn("麦克风", checkable=True)
        self.btn_loop = _btn("系统声音", checkable=True)
        grp = QButtonGroup(self)
        grp.addButton(self.btn_mic)
        grp.addButton(self.btn_loop)
        self.btn_mic.toggled.connect(lambda _c: self._on_source_changed())
        self.btn_loop.toggled.connect(lambda _c: self._on_source_changed())
        row1.addWidget(lab1)
        row1.addWidget(self.btn_mic, 1)
        row1.addWidget(self.btn_loop, 1)
        cl.addLayout(row1)

        # ---- 源语言 → 目标语言 ----
        row_lang = QHBoxLayout()
        row_lang.setSpacing(8)
        lab_s = _lbl("源语言")
        self.cmb_source_lang = QComboBox()
        for code, name in st.SOURCE_LANGUAGES.items():
            self.cmb_source_lang.addItem(f"{name}", code)
        self.cmb_source_lang.currentIndexChanged.connect(self._on_source_lang_changed)
        lab_t = _lbl("目标", w=48)
        self.cmb_lang = QComboBox()
        for code, name in st.LANGUAGES.items():
            self.cmb_lang.addItem(f"{name} ({code})", code)
        self.cmb_lang.currentIndexChanged.connect(self._on_lang_changed)
        row_lang.addWidget(lab_s)
        row_lang.addWidget(self.cmb_source_lang, 1)
        row_lang.addWidget(lab_t)
        row_lang.addWidget(self.cmb_lang, 1)
        cl.addLayout(row_lang)

        # ---- 启停 + 清空 + 历史 ----
        row_ctl = QHBoxLayout()
        row_ctl.setSpacing(8)
        self.btn_start = _btn("开始同传")
        self.btn_start.setObjectName("primary")
        self.btn_start.setCursor(Qt.PointingHandCursor)
        self.btn_start.clicked.connect(self._on_start_stop)
        self.btn_clear = _btn("清空")
        self.btn_clear.setToolTip("清空悬浮窗当前与历史字幕（快捷键 Ctrl+Alt+Backspace）")
        self.btn_clear.clicked.connect(self._clear_captions)
        self.btn_hist = _btn("历史")
        self.btn_hist.setToolTip("查看/导出翻译历史（SQLite 落库）")
        self.btn_hist.clicked.connect(self._open_history)
        self.btn_vocab = _btn("生词")
        self.btn_vocab.setToolTip("生词本：句终自动采集，支持 Anki 导出")
        self.btn_vocab.clicked.connect(self._open_vocab)
        row_ctl.addWidget(self.btn_start, 3)
        row_ctl.addWidget(self.btn_clear, 1)
        row_ctl.addWidget(self.btn_hist, 1)
        row_ctl.addWidget(self.btn_vocab, 1)
        cl.addLayout(row_ctl)

        # ---- 状态（领导要求整行不显示：隐藏控件，保留引用防十余处 setText 报错）----
        self.lbl_state = QLabel("")
        self.lbl_state.setObjectName("dim")
        self.lbl_state.setTextFormat(Qt.PlainText)  # R18 低-4：不解析富文本
        self.lbl_state.setWordWrap(True)
        self.lbl_state.hide()
        cl.addWidget(self.lbl_state)

        root.addWidget(card)

        # ---- 翻译引擎（Phase 1：一体化/分离式切换 + ASR/MT 选配）----
        card_e = QFrame()
        card_e.setObjectName("card")
        ce = QVBoxLayout(card_e)
        ce.setContentsMargins(16, 12, 16, 12)
        ce.setSpacing(8)
        ce.addWidget(_lbl("翻译引擎"))

        row_mode = QHBoxLayout()
        row_mode.setSpacing(8)
        row_mode.addWidget(_lbl("模式"))
        self.cmb_engine_mode = QComboBox()
        self.cmb_engine_mode.addItem("Qwen 一体化（推荐）", "integrated")
        self.cmb_engine_mode.addItem("分离式组合（ASR+翻译）", "separated")
        self.cmb_engine_mode.currentIndexChanged.connect(self._on_engine_mode)
        row_mode.addWidget(self.cmb_engine_mode, 1)
        ce.addLayout(row_mode)

        row_asr = QHBoxLayout()
        row_asr.setSpacing(8)
        self.lab_asr = _lbl("识别")
        self.cmb_asr = QComboBox()
        row_asr.addWidget(self.lab_asr)
        row_asr.addWidget(self.cmb_asr, 1)
        ce.addLayout(row_asr)

        row_mt = QHBoxLayout()
        row_mt.setSpacing(8)
        self.lab_mt = _lbl("翻译")
        self.cmb_mt = QComboBox()
        row_mt.addWidget(self.lab_mt)
        row_mt.addWidget(self.cmb_mt, 1)
        ce.addLayout(row_mt)

        # 引擎 Key（ASR 档；同域 MT 档自动同步；分离式时显示）
        row_ekey = QHBoxLayout()
        row_ekey.setSpacing(8)
        self.lab_ekey = _lbl("识别 Key")
        self.edit_ekey = QLineEdit()
        self.edit_ekey.setEchoMode(QLineEdit.Password)
        self.edit_ekey.setPlaceholderText("留空则回退环境变量 SILICONFLOW_API_KEY")
        self.edit_ekey.editingFinished.connect(self._on_engine_key_edited)
        row_ekey.addWidget(self.lab_ekey)
        row_ekey.addWidget(self.edit_ekey, 1)
        ce.addLayout(row_ekey)

        # 翻译 Key（跨厂商时单独填；同厂商自动跟随识别 Key。R18-H1：
        # 旧版没有这个输入框——选智谱/混元时用户无处填 key，只能手改
        # settings.json，且 _resolve 会静默回落到硅基流动）
        row_mkey = QHBoxLayout()
        row_mkey.setSpacing(8)
        self.lab_mkey = _lbl("翻译 Key")
        self.edit_mkey = QLineEdit()
        self.edit_mkey.setEchoMode(QLineEdit.Password)
        self.edit_mkey.setPlaceholderText("留空则回退环境变量 ZHIPU_API_KEY / SILICONFLOW_API_KEY")
        self.edit_mkey.editingFinished.connect(self._on_mt_key_edited)
        row_mkey.addWidget(self.lab_mkey)
        row_mkey.addWidget(self.edit_mkey, 1)
        ce.addLayout(row_mkey)

        self.btn_engine_test = _btn("测试连接")
        self.btn_engine_test.clicked.connect(self._on_engine_test)
        ce.addWidget(self.btn_engine_test)
        root.addWidget(card_e)
        self._init_engine_card()

        # ---- API Key ----
        card_k = QFrame()
        card_k.setObjectName("card")
        ck = QVBoxLayout(card_k)
        ck.setContentsMargins(16, 12, 16, 12)
        ck.setSpacing(8)
        row_k = QHBoxLayout()
        row_k.setSpacing(8)
        lab_k = _lbl("API Key")
        self.edit_key = QLineEdit()
        self.edit_key.setEchoMode(QLineEdit.Password)
        self.edit_key.editingFinished.connect(self._on_key_edited)
        self.btn_key_eye = _btn("👁")
        self.btn_key_eye.setObjectName("icon")
        self.btn_key_eye.setFixedSize(32, 32)
        self.btn_key_eye.setCheckable(True)
        self.btn_key_eye.setFocusPolicy(Qt.NoFocus)
        self.btn_key_eye.toggled.connect(self._toggle_key_visible)
        # 极简几何眼（QPainter 画的两态 PNG，抽象不吓人）。
        # R19 低-18：图标绘制统一交给启动尾部的 _apply_theme()——
        # 旧版 init_ui 先画一遍、_apply_theme 再画一遍（重复 IO）
        from PySide6.QtGui import QIcon
        from PySide6.QtCore import QSize
        self._icon_eye = None
        self.btn_key_eye.setIcon(QIcon())
        self.btn_key_eye.setIconSize(QSize(18, 12))
        self.btn_key_eye.setText("")
        self.btn_key_save = _btn("保存")
        self.btn_key_save.clicked.connect(self._on_key_edited)
        row_k.addWidget(lab_k)
        row_k.addWidget(self.edit_key, 1)
        row_k.addWidget(self.btn_key_eye)
        row_k.addWidget(self.btn_key_save)
        ck.addLayout(row_k)
        self.lbl_key_hint = QLabel(" ")
        self.lbl_key_hint.setTextFormat(Qt.PlainText)
        self.lbl_key_hint.setObjectName("keyHint")
        self.lbl_key_hint.setAlignment(Qt.AlignCenter)
        ck.addWidget(self.lbl_key_hint)
        root.addWidget(card_k)

        # ---- 外观 ----
        card2 = QFrame()
        card2.setObjectName("card")
        c2 = QVBoxLayout(card2)
        c2.setContentsMargins(16, 12, 16, 12)
        c2.setSpacing(12)

        def labeled_slider(text, lo, hi, scale=100):
            row = QHBoxLayout()
            row.setSpacing(8)
            # 标签保持 fieldLabel 胶囊（勿改 objectName，否则掉出胶囊样式）
            lab = _lbl(text)
            sld = QSlider(Qt.Horizontal)
            sld.setRange(lo * scale, hi * scale)
            val = _val_lbl()  # 只读按钮胶囊（QLabel 直角色块病根）
            row.addWidget(lab)
            row.addWidget(sld, 1)
            row.addWidget(val)
            return sld, val, row

        self.sld_font, self.val_font, r = labeled_slider("字号", 0.7, 2.0)
        self.sld_font.valueChanged.connect(
            lambda v: self._on_slider("font_scale", v / 100, self.val_font, "{:.1f}x"))
        c2.addLayout(r)

        self.sld_opacity, self.val_opacity, r = labeled_slider("不透明度", 0.4, 1.0)
        self.sld_opacity.valueChanged.connect(
            lambda v: self._on_slider("bg_opacity", v / 100, self.val_opacity, "{:.0%}"))
        c2.addLayout(r)

        # 字幕宽度滑杆已移除（2026-09-20）：宽度走更直观的路径——
        # 拖字幕条左右边缘缩放（overlay 边缘热区 + _persist_geometry 持久化）

        self.sld_hist, self.val_hist, r = labeled_slider("最大行数", 4, 12, scale=1)
        self.sld_hist.valueChanged.connect(
            lambda v: self._on_slider("max_lines", int(v), self.val_hist, "{}"))
        c2.addLayout(r)

        self.sld_sent, self.val_sent, r = labeled_slider("保留句数", 1, 10, scale=1)
        self.sld_sent.setToolTip("连成整段后原文/译文各自保留的句数（超出删最旧）")
        self.sld_sent.valueChanged.connect(
            lambda v: self._on_slider("display_sentences", int(v), self.val_sent, "{}"))
        c2.addLayout(r)

        # 切换胶囊（原复选框）：圆角胶囊底，选中态着色（QCheckBox 背景不裁角故弃用）
        self.chk_orig = _btn("显示原文", checkable=True)
        self.chk_orig.setObjectName("togglePill")
        self.chk_orig.setCursor(Qt.PointingHandCursor)
        self.chk_orig.setToolTip("悬浮字幕上半部分显示识别原文")
        self.chk_lat = _btn("显示延迟", checkable=True)
        self.chk_lat.setObjectName("togglePill")
        self.chk_lat.setCursor(Qt.PointingHandCursor)
        self.chk_lat.setToolTip("字幕窗显示翻译延迟：说完话（静音断句）→ 译文完成")
        self.chk_orig.toggled.connect(lambda v: self._on_check("show_original", v))
        self.chk_lat.toggled.connect(lambda v: self._on_check("show_latency", v))

        row3 = QHBoxLayout()
        row3.setSpacing(8)
        row3.addWidget(self.chk_orig)
        row3.addWidget(self.chk_lat)
        row3.addStretch(1)
        c2.addLayout(row3)

        row4 = QHBoxLayout()
        row4.setSpacing(8)
        self.btn_caption = _btn("显示字幕", checkable=True)
        self.btn_caption.setObjectName("togglePill")
        self.btn_caption.setToolTip("显示/隐藏悬浮字幕条（最小化后从这里唤回；快捷键 Ctrl+Alt+B）")
        self.btn_caption.clicked.connect(self._toggle_caption)
        self.btn_ct = _btn("点击穿透", checkable=True)
        self.btn_ct.setObjectName("togglePill")
        self.btn_ct.setToolTip(f"快捷键 {config.HOTKEY_TOGGLE_CLICKTHROUGH}")
        self.btn_ct.clicked.connect(self._toggle_ct)
        row4.addWidget(self.btn_caption)
        row4.addWidget(self.btn_ct)
        row4.addStretch(1)
        c2.addLayout(row4)

        root.addWidget(card2)

        # ---- 错误 ----
        self.lbl_err = QLabel("")
        self.lbl_err.setObjectName("dim")
        self.lbl_err.setTextFormat(Qt.PlainText)  # R18 低-4：网关报错含 HTML 也不渲染
        self.lbl_err.setWordWrap(True)
        root.addWidget(self.lbl_err)

        root.addStretch(1)

    # ================= 初始化辅助 =================
    # ---------- 翻译引擎卡片（Phase 1）----------
    def _init_engine_card(self):
        """按 registry 填充 ASR/MT 下拉并回显当前配置。"""
        import providers.registry as reg
        self.cmb_asr.blockSignals(True)
        self.cmb_mt.blockSignals(True)
        self.cmb_asr.clear()
        self.cmb_mt.clear()
        for spec in reg.iter_by_kind("asr"):
            self.cmb_asr.addItem(spec.display_name, spec.id)
        for spec in reg.iter_by_kind("mt"):
            self.cmb_mt.addItem(spec.display_name, spec.id)
        # 回显（R19 低-15：屏蔽模式下拉信号——分离式启动时 setCurrentIndex
        # 会触发 _on_engine_mode 无谓重写一次 settings.json）
        mode = self.cfg.get("engine_mode", "integrated")
        self.cmb_engine_mode.blockSignals(True)
        self.cmb_engine_mode.setCurrentIndex(1 if mode == "separated" else 0)
        self.cmb_engine_mode.blockSignals(False)
        asr_pid = self.cfg.get("asr_provider") or "siliconflow_sensevoice"
        mt_pid = self.cfg.get("mt_provider") or "siliconflow_chat"
        i = self.cmb_asr.findData(asr_pid)
        if i >= 0:
            self.cmb_asr.setCurrentIndex(i)
        j = self.cmb_mt.findData(mt_pid)
        if j >= 0:
            self.cmb_mt.setCurrentIndex(j)
        self.cmb_asr.currentIndexChanged.connect(self._on_engine_pick)
        self.cmb_mt.currentIndexChanged.connect(self._on_engine_pick)
        self.cmb_asr.blockSignals(False)
        self.cmb_mt.blockSignals(False)
        self._sync_engine_visibility()

    def _sync_engine_visibility(self):
        """分离式才显示 ASR/MT/Key 行；一体化折叠。"""
        sep = self.cmb_engine_mode.currentData() == "separated"
        for w in (self.lab_asr, self.cmb_asr, self.lab_mt, self.cmb_mt,
                  self.lab_ekey, self.edit_ekey, self.lab_mkey, self.edit_mkey):
            w.setVisible(sep)
        if sep:
            self._refresh_engine_key()
            self._refresh_mt_key()

    def _engine_key_profiles(self, pid: str | None = None) -> list:
        """取/建设置里某引擎的配置档列表（P1.5b：引擎卡片独立 key）。

        注意：会就地建 [{}] 占位（供编辑路径用）；只读检查请用
        _engine_key_profiles_ro（R19-M6：状态灯检查不应有写副作用）。"""
        pid = pid or (self.cmb_asr.currentData() if self.cmb_asr.count() else "")
        if not pid:
            return []
        cfgs = self.cfg.get("provider_configs") or {}
        profs = cfgs.get(pid)
        if not isinstance(profs, list) or not profs:
            profs = [{}]
            cfgs[pid] = profs
            self.cfg["provider_configs"] = cfgs
        return profs

    def _engine_key_profiles_ro(self, pid: str) -> list:
        """只读取档列表（不建占位、不改 self.cfg）。"""
        if not pid:
            return []
        cfgs = self.cfg.get("provider_configs") or {}
        profs = cfgs.get(pid)
        return profs if isinstance(profs, list) else []

    def _same_domain(self, reg, a: str, b: str) -> bool:
        """两引擎【生效配置】的 base_url 是否同主机（R19-M5：旧版只看
        registry 默认且手工切串——user@host 把戏/档内自定义端点全误判）。"""
        if not a or not b:
            return False
        from providers import _same_host

        def _url(pid):
            spec = reg.get(pid)
            url = (spec.defaults or {}).get("base_url", "") if spec else ""
            profs = self._engine_key_profiles_ro(pid)
            if profs:
                idx = (self.cfg.get("provider_indices") or {}).get(pid, 0)
                try:
                    idx = max(0, min(int(idx or 0), len(profs) - 1))
                except (TypeError, ValueError):
                    idx = 0
                p = profs[idx] if isinstance(profs[idx], dict) else {}
                if (p.get("base_url") or "").strip():
                    url = p["base_url"].strip()
            return url
        # R21 低-5：与解析层 _same_host 同口径（主机+端口）
        return _same_host(_url(a), _url(b))

    def _refresh_engine_key(self):
        """回显 ASR 当前档的 key（仅显示，不落盘）。"""
        import providers.registry as reg
        asr_pid = self.cmb_asr.currentData() or ""
        mt_pid = self.cmb_mt.currentData() or ""
        key = self._profile_key(asr_pid)
        if self.edit_ekey.text() != key:
            self.edit_ekey.setText(key)
            self.edit_ekey.setModified(False)
            self.edit_ekey.setPlaceholderText("留空则回退环境变量 SILICONFLOW_API_KEY")

    def _refresh_mt_key(self):
        """回显 MT 当前档的 key；同厂商时提示自动同步（只读展示 ASR 值）。

        R18-H1：跨厂商（ASR=硅基、MT=智谱）时显示 MT 自己的档值；同厂商
        则沿用 ASR 框的 key（占位提示跟随）。"""
        import providers.registry as reg
        asr_pid = self.cmb_asr.currentData() or ""
        mt_pid = self.cmb_mt.currentData() or ""
        same = self._same_domain(reg, asr_pid, mt_pid)
        key = "" if same else self._profile_key(mt_pid)
        if self.edit_mkey.text() != key:
            self.edit_mkey.setText(key)
            self.edit_mkey.setModified(False)
        # R19-M5：同域时设只读（旧版可键入但回车被静默丢弃，用户困惑）
        self.edit_mkey.setReadOnly(same)
        if same:
            self.edit_mkey.setPlaceholderText("与识别 Key 同厂商：自动同步（不可单独填）")
        else:
            self.edit_mkey.setPlaceholderText("留空则回退环境变量 ZHIPU_API_KEY")

    def _profile_key(self, pid: str) -> str:
        profs = self._engine_key_profiles_ro(pid)   # R19-M6：只读
        idx = (self.cfg.get("provider_indices") or {}).get(pid, 0)
        try:
            idx = int(idx or 0)
        except (TypeError, ValueError):
            idx = 0
        if profs:
            idx = max(0, min(idx, len(profs) - 1))
        # R21-M5：strip——纯空白档 key 不得让状态灯亮绿而 _resolve 判空
        return ((profs[idx].get("api_key") or "").strip()
                if profs else "")

    def _write_profile_key(self, pids: list, text: str) -> None:
        """把 key 写入给定引擎的当前配置档（持锁局部改，仅真有变化才落盘）。"""
        import providers.registry as reg
        if not pids:
            return

        def _mutate(data: dict) -> bool:
            cfgs = data.get("provider_configs")
            if not isinstance(cfgs, dict):
                cfgs = {}
                data["provider_configs"] = cfgs
            indices = data.get("provider_indices")
            if not isinstance(indices, dict):
                indices = {}
                data["provider_indices"] = indices
            changed = False
            for pid in pids:
                profs = cfgs.get(pid)
                if not isinstance(profs, list) or not profs:
                    profs = []
                idx = indices.get(pid, 0)
                try:
                    idx = int(idx or 0)
                except (TypeError, ValueError):
                    idx = 0
                idx = max(0, min(idx, len(profs) - 1 if profs else 0))
                while len(profs) <= idx:
                    profs.append({})
                prof = profs[idx] if isinstance(profs[idx], dict) else {}
                profs[idx] = prof
                if prof.get("api_key") != text:
                    prof["api_key"] = text
                    changed = True
                spec = reg.get(pid) if pid else None
                if spec:
                    for k, v in (spec.defaults or {}).items():
                        if k not in prof:
                            prof[k] = v
                cfgs[pid] = profs
                indices.setdefault(pid, idx)
            return changed

        data, changed = st.mutate(_mutate)
        self.cfg["provider_configs"] = data.get("provider_configs") or {}
        self.cfg["provider_indices"] = data.get("provider_indices") or {}
        self.refresh_key_status()   # R19：key 落档后状态灯即时刷新
        if changed:
            self._restart_if_running()

    def _on_engine_key_edited(self):
        """ASR Key 编辑完成：写入 ASR 当前档；与 ASR 同厂商域的 MT 档同步。

        R12-H1：跨厂商组合时硅基 key 不写进智谱档。
        G-审计 H4：st.mutate 持锁局部改（不整包回滚其它设置）+ provider_indices
        当前档 + 值不变不重连。
        R18-M6：`editingFinished` 在失焦时也会触发（包括点「测试连接」）——
        未实际编辑（isModified()==False）就直接返回，否则会把 ASR 框的值
        覆盖掉同域 MT 档里另填的 key。"""
        import providers.registry as reg
        text = self.edit_ekey.text().strip()
        asr_pid = self.cmb_asr.currentData() or ""
        mt_pid = self.cmb_mt.currentData() or ""
        # R18-M6：未编辑（isModified False）且文本与已存值相同 → 纯失焦事件
        # （点「测试连接」/切窗），直接返回，不能拿 ASR 框的值去覆盖同域 MT 档
        if not self.edit_ekey.isModified() and text == self._profile_key(asr_pid):
            return
        targets = [asr_pid] if asr_pid else []
        if (mt_pid and mt_pid != asr_pid
                and self._same_domain(reg, asr_pid, mt_pid)):
            targets.append(mt_pid)
        self.edit_ekey.setModified(False)
        self._write_profile_key(targets, text)
        self._refresh_mt_key()

    def _on_mt_key_edited(self):
        """MT Key 编辑完成（跨厂商时独立填写；同厂商忽略——跟随识别 Key）。"""
        import providers.registry as reg
        asr_pid = self.cmb_asr.currentData() or ""
        mt_pid = self.cmb_mt.currentData() or ""
        text = self.edit_mkey.text().strip()
        if not self.edit_mkey.isModified() and text == self._profile_key(mt_pid):
            return
        self.edit_mkey.setModified(False)
        if not mt_pid or mt_pid == asr_pid or self._same_domain(reg, asr_pid, mt_pid):
            return
        self._write_profile_key([mt_pid], self.edit_mkey.text().strip())

    def _on_engine_mode(self):
        mode = self.cmb_engine_mode.currentData()
        self.cfg["engine_mode"] = mode
        st.update(engine_mode=mode)
        self._sync_engine_visibility()
        self.refresh_key_status()   # R20-M2：切模式即刷灯
        self._restart_if_running()

    def _on_engine_pick(self):
        asr_pid = self.cmb_asr.currentData() or ""
        mt_pid = self.cmb_mt.currentData() or ""
        old = (self.cfg.get("asr_provider") or "", self.cfg.get("mt_provider") or "")
        self.cfg["asr_provider"] = asr_pid
        self.cfg["mt_provider"] = mt_pid
        # 切换预设后回显该引擎档的 key（G-低）；同域/跨域决定 MT 框是否独立
        self._refresh_engine_key()
        self._refresh_mt_key()
        if (asr_pid, mt_pid) == old:
            self.refresh_key_status()   # R20-M2：值未变也刷灯（档 key 可能刚改）
            return  # R18 低-5：值未变不写盘不重连
        st.update(asr_provider=asr_pid, mt_provider=mt_pid)
        self.refresh_key_status()
        self._restart_if_running()

    def _on_engine_test(self):
        """后台线程测试当前引擎连通性（结果经 Qt Signal 回主线程显示）。

        R15 修复：原实现在线程里调 QTimer.singleShot——Qt 禁止跨线程
        操作 timer（静默丢弃回调）→ 用户点按钮"无反应"。Signal 的
        emit 跨线程安全，槽在主线程执行。

        G-低：继电器改为模块级 _EngineTestRelay 单实例（旧版每次点击
        动态定义一个 QObject 子类，反复注册元对象）。"""
        import copy as _copy
        cfg = _copy.deepcopy(self.cfg)   # R19：浅拷贝与 UI 线程共享嵌套 dict
        self.btn_engine_test.setEnabled(False)
        self.btn_engine_test.setText("测试中…")
        relay = getattr(self, "_test_relay", None)
        if relay is None:
            relay = _EngineTestRelay(self)  # R18 低-5：挂 parent 防悬空
            relay.done.connect(self._show_engine_test_result)
            self._test_relay = relay

        def _test():
            ok, text, eng = False, "", None
            try:
                from providers import build_engine
                cb = (lambda *a: None,) * 4 + (lambda *a: None,)
                eng = build_engine(cfg, cb)
                ok, text = eng.test_connection()  # 门面方法（P1.5a）
            except Exception as e:  # noqa: BLE001
                ok, text = False, f"测试失败: {e}"
            finally:
                # 探活用的引擎不进会话，但连接对象要收尾（分离式会 flush/停线程）
                if eng is not None:
                    try:
                        eng.close()
                    except Exception:  # noqa: BLE001
                        pass
            try:
                relay.done.emit(ok, text)  # Signal emit 跨线程安全
            except RuntimeError:
                pass  # R20-L2：主窗已关闭、relay 随 parent 销毁

        threading.Thread(target=_test, daemon=True, name="engine-test").start()

    def _show_engine_test_result(self, ok: bool, text: str):
        """测试结果落 UI（主线程槽函数）。"""
        self.btn_engine_test.setEnabled(True)
        self.btn_engine_test.setText("测试连接")
        self._set_err(("✅ " if ok else "⚠️ ") + text, ok=ok)
        # 用户反馈：点击测试连接后 key 框被"选中"——链路是 editingFinished
        # → refresh_key_status 的 setText 在 Password 框上重置了光标/选区。
        # 测试流程结束即主动清除选区并归还焦点给按钮，保持视觉干净。
        self.edit_key.deselect()
        self.btn_engine_test.clearFocus()

    def refresh_key_status(self):
        """key 状态灯：按当前引擎模式推导（R20-M2，文案与颜色同源）。"""
        saved = self.cfg.get("api_key", "").strip()
        ok, text = self._key_status()
        self.lbl_key.setText(text)
        self.lbl_key.setStyleSheet(
            f"color:{self.tk['ok'] if ok else self.tk['bad']};"
            " font-size:11px; font-weight:600;")
        # key 输入框回显（脱敏显示）——仅当值真变化时 setText：
        # 无差别重置会让 Password 框光标/选区跳变（用户反馈的"被选中"观感）
        if self.edit_key.text() != saved:
            self.edit_key.setText(saved)
        self.lbl_key_hint.setText(
            "优先级：引擎配置档 > 环境变量 > 此处保存。key 仅存本机 settings.json。"
        )

    def apply_ui_from_cfg(self):
        """把 settings 回填到控件。

        必须屏蔽控件信号：否则 setCurrentIndex/setValue 会触发
        _on_lang_changed 等处理器——初始化期多余写 settings.json，
        更会把重启节流门 _restart_gate_ms 污染成真实时间戳，
        导致首次合法重连被误节流 3s（offscreen 回归测试抓到）。
        """
        from PySide6.QtCore import QSignalBlocker
        widgets = (
            self.btn_mic, self.btn_loop,
            self.cmb_source_lang, self.cmb_lang,
            self.sld_font, self.sld_opacity,
            self.sld_hist, self.sld_sent,
            self.chk_orig, self.chk_lat,
        )
        blockers = [QSignalBlocker(w) for w in widgets]  # noqa: F841
        self.btn_mic.setChecked(self.cfg["source"] == "mic")
        self.btn_loop.setChecked(self.cfg["source"] == "loopback")
        idx = list(st.SOURCE_LANGUAGES.keys()).index(self.cfg.get("source_lang", "auto")) \
            if self.cfg.get("source_lang", "auto") in st.SOURCE_LANGUAGES else 0
        self.cmb_source_lang.setCurrentIndex(idx)
        idx = list(st.LANGUAGES.keys()).index(self.cfg["lang"]) \
            if self.cfg["lang"] in st.LANGUAGES else 0
        self.cmb_lang.setCurrentIndex(idx)
        self.sld_font.setValue(int(self.cfg["font_scale"] * 100))
        self.sld_opacity.setValue(int(self.cfg["bg_opacity"] * 100))
        self.sld_hist.setValue(int(self.cfg.get("max_lines", 8)))
        self.sld_sent.setValue(int(self.cfg.get("display_sentences", 4)))
        self.chk_orig.setChecked(bool(self.cfg["show_original"]))
        self.chk_lat.setChecked(bool(self.cfg.get("show_latency", False)))
        self.btn_caption.setChecked(self.overlay.isVisible())
        del blockers  # 解除信号屏蔽（del 触发 QSignalBlocker 析构 = unblock）
        # 信号被屏蔽期间 valueChanged 不会触发 → 数值标签必须主动回填
        self.val_font.setText(f"{self.cfg['font_scale']:.1f}x")
        self.val_opacity.setText(f"{self.cfg['bg_opacity']:.0%}")
        self.val_hist.setText(f"{int(self.cfg.get('max_lines', 8))}")
        self.val_sent.setText(f"{int(self.cfg.get('display_sentences', 4))}")

    # ================= 事件泵 =================
    def _enqueue(self, kind, payload):
        self.events.put((kind, payload))

    def _drain(self):
        drained = 0
        while drained < 50:
            try:
                kind, payload = self.events.get_nowait()
            except queue.Empty:
                break
            drained += 1
            if kind == "state":
                self._on_state(payload)
            elif kind == "status":
                # VAD 状态（检测到语音/静音翻译中）只用于内部分句与计时，不显示
                if payload == SEGMENT_DROPPED_MARK:
                    # R21-M3：ASR 失败/空识别/丢段——丢弃队头断句计时，
                    # 防孤儿 t0 让后续每句延迟虚高（最长 30s）
                    if self._speech_t0_queue:
                        self._speech_t0_queue.pop(0)
                        self._speech_t0 = (self._speech_t0_queue[0]
                                           if self._speech_t0_queue else None)
                elif payload not in (SPEECH_STARTED_MARK, SPEECH_STOPPED_MARK):
                    self.lbl_state.setText(payload)
                    # 连接生命周期消息（断开/重连中/已重连）同步刷字幕窗底部
                    # 状态行——lbl_state 被隐藏，重连等待期（最长约110s）用户
                    # 需在字幕条上看到进度，否则"死了还是在恢复"无从判断
                    s = str(payload)
                    if any(k in s for k in ("断开", "重连")):
                        self.overlay.set_status(s)
                        # G-低：旧条件 `或 "就绪" in s` 不可达（"就绪 · …" 不含
                        # 断开/重连，进不到这一层）——只保留真正的重连成功
                        if "已自动重连" in s:
                            self._set_err("")  # 成功后清残留错误
                if payload == SPEECH_STARTED_MARK:
                    self.overlay.begin_utterance()
                elif payload == SPEECH_STOPPED_MARK:
                    # 延迟计时起点（A 口径）：静音断句 → 翻译完成，
                    # 不含说话时长，与 LiveCaptionsTranslator 同口径。
                    # R19：入队而非单槽覆盖（并发识别多句断句时不串）
                    now_pc = time.perf_counter()
                    # R20-M3：过期清理（>30s 的断句其译文大概率已丢）+ 上界
                    self._speech_t0_queue = [
                        t for t in self._speech_t0_queue if now_pc - t <= 30.0][-16:]
                    self._speech_t0_queue.append(now_pc)
                    if self._speech_t0 is None:
                        self._speech_t0 = self._speech_t0_queue[0]
            elif kind == "source":
                # payload: (speaker, text, final[, utt_id])——旧测试/老调用方
                # 只给 3 元时 utt_id 取 None（走 FIFO 兜底配对）
                speaker, text, final = payload[0], payload[1], payload[2]
                utt_id = payload[3] if len(payload) > 3 else None
                self.overlay.set_source(speaker, text)
                if final and text:
                    # 原文句终：复位段落状态，让下一个 item 的 delta 从
                    # 新段追加而非替换本句（diff 改造前旧实现靠"整段重写"
                    # 碰巧保留了旧句；diff 后必须显式分句，否则新句顶掉旧句
                    # ——只保留一句的回归即此因）
                    self.overlay.finalize_src_utterance()
                    # R20-M3：把断句时刻绑到原文条目（按 ID 配对时延迟精确；
                    # MT 丢句时该 t0 随条目一起被丢弃，不会漂移给下一句）
                    t0 = None
                    if self._speech_t0_queue:
                        t0 = self._speech_t0_queue.pop(0)
                        self._speech_t0 = (self._speech_t0_queue[0]
                                           if self._speech_t0_queue else None)
                    self._pending_srcs.append(
                        {"speaker": speaker, "text": text, "ts": time.time(),
                         "id": utt_id, "t0": t0})
            elif kind == "translation":
                # payload: (text, final[, utt_id])
                text, final = payload[0], payload[1]
                utt_id = payload[2] if len(payload) > 2 else None
                self.overlay.set_translation(text)
                if final and text:
                    self.overlay.finalize_utterance()
                    self._on_sentence_done(text, utt_id)
            elif kind == "error":
                self._set_err(str(payload)[:300])
        # 字幕可见性对齐（字幕窗 —/✕ 或热键路径改动后，按钮态跟随）。
        # R21-M1：淡出中 isVisible 仍 True 但目标是隐藏——不得把按钮拨回
        # 选中态（旧版 80ms 内翻回，用户再点被 Qt 翻成 False 重走淡出）
        shown = self.overlay.isVisible() and not self.overlay.is_fading_out
        if self.btn_caption.isChecked() != shown:
            self.btn_caption.blockSignals(True)
            self.btn_caption.setChecked(shown)
            self.btn_caption.blockSignals(False)

    def _pop_paired_src(self, utt_id=None) -> dict:
        """取与本次译文终稿配对的原文（宁缺勿错配）。

        - 译文带 utt_id（分离式管线，G-审计 H6）：只认同 ID 的原文；
          找不到（MT 丢句/超时/重连清空）返回 {}——旧版 FIFO 会把
          下一句的原文配给这句译文，丢一句后后续全错位。
        - 译文不带 ID（一体化 qwen）：FIFO 取最旧（原有行为）。
        两种路径都丢弃 >30s 的陈旧积压（其译文大概率已丢失）。"""
        now = time.time()
        self._pending_srcs = [p for p in self._pending_srcs
                              if now - p["ts"] <= 30.0]
        if not self._pending_srcs:
            return {}
        if utt_id is not None:
            for i, p in enumerate(self._pending_srcs):
                if p.get("id") == utt_id:
                    return self._pending_srcs.pop(i)
            return {}  # 对应原文已丢/已过期：宁缺勿错
        return self._pending_srcs.pop(0)

    def _on_sentence_done(self, translation_text: str, utt_id=None):
        """一句译文终稿：算延迟 + 配对原文 + 入库 + 刷新角标。"""
        # 延迟 = 静音断句(speech_stopped) -> 译文终稿（A 口径，不含说话时长）
        # R20-M3：优先用配对原文条目绑定的 t0（分离式按 ID 精确）；
        # 无条目（一体化）回退 FIFO 队列/单槽
        src = self._pop_paired_src(utt_id)
        t0 = src.get("t0")
        if t0 is None:
            if self._speech_t0_queue:
                t0 = self._speech_t0_queue.pop(0)
                self._speech_t0 = (self._speech_t0_queue[0]
                                   if self._speech_t0_queue else None)
            elif self._speech_t0 is not None:
                t0 = self._speech_t0
                self._speech_t0 = None
        self._latency_ms = (int((time.perf_counter() - t0) * 1000)
                            if t0 is not None else None)
        self.overlay.set_latency(self._latency_ms)
        # 入库（原文按 ID/FIFO 配对；乱序/缺失时宁可留空也不错配）
        try:
            self._hist_store.add(
                source_lang=self.cfg.get("source_lang", "auto"),
                target_lang=self.cfg.get("lang", ""),
                speaker=src.get("speaker"),
                original=src.get("text", ""),
                translation=translation_text,
                latency_ms=self._latency_ms,
            )
            # 生词本采集（P2：句终自动入生词库，失败不影响主流程）
            # 原文缺失（MT 丢句后按 ID 配对不到）时传空句：不采词但
            # 历史里的译文仍保留（旧版会把错位原文塞进生词本释义）
            if src.get("text"):
                try:
                    import vocabulary as vocab
                    vocab.store().record_sentence(
                        src.get("text", ""), translation_text,
                        source=self.cfg.get("source", ""))
                except Exception:  # noqa: BLE001
                    pass
        except Exception:  # noqa: BLE001
            pass

    def _on_state(self, s):
        m = {
            ST_IDLE: ("开始同传", False),
            # R18-M1：连接期可点「取消连接」——旧版 disabled，15s 握手期
            # 用户完全无法取消（后台化后 controller.stop 已能安全中断连接）
            ST_CONNECTING: ("取消连接", False),
            ST_RUNNING: ("停止", False),
            ST_STOPPING: ("停止中…", True),
            # R21-M2：断线退避期可点「取消重连」（旧版首轮锁死「停止中…」、
            # 后两轮停在 ERROR 无取消入口）
            ST_RECONNECTING: ("取消重连", False),
            ST_ERROR: ("开始同传", False),
        }
        if s == ST_CONNECTING:
            # 新会话建立（含重连）：旧会话的待配对原文与新译文会错配
            # 入库（重连窗口 5-65s < 30s 新鲜度窗口，过滤拦不住）——
            # 连接开始即清空配对队列与延迟计时（第五轮审计 Bug2）
            self._pending_srcs.clear()
            self._speech_t0 = None
            self._speech_t0_queue.clear()
        if s in m:
            text, disabled = m[s]
            self.btn_start.setText(text)
            self.btn_start.setDisabled(disabled)
            if s != ST_ERROR:
                self._set_err("")

    # ================= 交互 =================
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
        self._restart_if_running()

    def _on_lang_changed(self, _idx):
        new = self.cmb_lang.currentData()
        if new == self.cfg.get("lang"):
            return  # R18 低-5：值未变不写盘不重连
        self.cfg["lang"] = new
        st.update(lang=new)
        self._restart_if_running()

    # ---------- key ----------
    def _on_key_edited(self):
        text = self.edit_key.text().strip()
        if text == (self.cfg.get("api_key") or ""):
            return  # R19 低-18：值未变不写盘（失焦+点保存双触发）
        self.cfg["api_key"] = text
        st.update(api_key=text)
        self.refresh_key_status()

    def _toggle_key_visible(self, shown):
        self.edit_key.setEchoMode(QLineEdit.Normal if shown else QLineEdit.Password)
        # R19 低-18：引擎 Key 两框跟随明/掩码切换
        mode = QLineEdit.Normal if shown else QLineEdit.Password
        self.edit_ekey.setEchoMode(mode)
        self.edit_mkey.setEchoMode(mode)
        # 极简几何眼两态切换：显示态睁眼、隐藏态闭眼（一条弧线）
        try:
            from PySide6.QtGui import QIcon
            self.btn_key_eye.setIcon(
                QIcon(self._icon_eye["open" if shown else "closed"]))
        except Exception:  # noqa: BLE001
            pass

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
            from vocab_view import VocabView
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
            import history_view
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

    # ================= 退出 =================
    def closeEvent(self, e):
        # R18-M1：先等在飞的后台启停线程收口（分离式 stop 正在 drain 末句时
        # 直接关窗会丢最后一句入库）；ctrl.stop() 本身幂等（ST_STOPPING 中
        # 也会推进 token，不会忽略）。
        # R19-M5：只等 stop/restart 收尾线程（ctrl-start 可能卡在 15s 握手，
        # 无差别 join 会拖慢关窗 8s）；start 线程由 ctrl.stop() 的 token
        # 作废机制收尾
        for t in list(getattr(self, "_ctrl_op_threads", [])):
            if (t.is_alive() and t is not threading.current_thread()
                    and t.name in ("ctrl-stop", "ctrl-restart")):
                t.join(timeout=8.0)
        self.ctrl.stop()
        # 先停事件泵再最后 drain 一次：关闭时队列里可能有迟到的译文终稿，
        # 不 drain 直接 shutdown 会静默丢最后一句入库（第五轮审计 Bug1）。
        # R19-M5：完全排空（旧版 _drain 每轮上限 50 条，积压时退出丢尾）
        self.timer.stop()
        try:
            while not self.events.empty():
                self._drain()
        except Exception:  # noqa: BLE001
            pass
        self.overlay.close()
        # 历史窗若开着：同步关闭（否则 app 因它存活变僵尸，且 store 已关会崩）
        try:
            import history_view
            if history_view._WIN is not None:
                history_view._WIN.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            history.shutdown()
        except Exception:  # noqa: BLE001
            pass
        # 生词窗同样处理（R14-M1：对照历史窗模式，否则孤儿窗口+连接不关）
        try:
            if getattr(self, "_vocab_win", None) is not None:
                self._vocab_win.close()
        except RuntimeError:
            self._vocab_win = None   # R20-H1：已销毁
        except Exception:  # noqa: BLE001
            pass
        try:
            import vocabulary
            vocabulary.shutdown()
        except Exception:  # noqa: BLE001
            pass
        try:
            import keyboard
            keyboard.unhook_all()
        except Exception:  # noqa: BLE001
            pass
        super().closeEvent(e)


def main():
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(True)
    # 应用图标（任务栏/标题栏）：teal→sky 渐变「译」
    try:
        import os as _os
        from PySide6.QtGui import QIcon
        _ico = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "app.ico")
        if not _os.path.exists(_ico):  # PyInstaller onefile 解包目录
            _ico = _os.path.join(sys._MEIPASS, "app.ico")  # type: ignore[attr-defined]
        app.setWindowIcon(QIcon(_ico))
    except Exception:  # noqa: BLE001
        pass
    w = Console()
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
