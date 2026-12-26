"""控制台 UI 构建与配置回填（自 console.py 拆分）。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QButtonGroup, QComboBox, QFrame, QHBoxLayout,
    QLabel, QLineEdit, QPushButton, QSlider, QVBoxLayout,
)

from .. import config
from .. import settings as st
from .collapsible import CollapsibleCard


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


class ConsoleUiMixin:
    """控件树搭建与 settings -> UI 控件回填。"""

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

        # ---- 翻译引擎（Phase 1：一体化/分离式切换 + ASR/MT 选配；P5 可折叠）----
        self.card_engine = CollapsibleCard(
            "翻译引擎",
            collapsed=bool(st.DEFAULTS["ui_collapsed"]["engine"]),
            body_margins=(16, 8, 16, 10),
            body_spacing=6,
            scroll_max_height=480,
        )
        ce = self.card_engine.body_layout
        self.card_engine.toggled.connect(
            lambda c: self._on_card_toggled("engine", c))

        row_mode = QHBoxLayout()
        row_mode.setSpacing(8)
        row_mode.addWidget(_lbl("模式"))
        self.cmb_engine_mode = QComboBox()
        self.cmb_engine_mode.setSizeAdjustPolicy(
            QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.cmb_engine_mode.setMinimumContentsLength(6)
        self.cmb_engine_mode.addItem("一体化（推荐）", "integrated")
        self.cmb_engine_mode.addItem("分离式组合（ASR+翻译）", "separated")
        self.cmb_engine_mode.currentIndexChanged.connect(self._on_engine_mode)
        row_mode.addWidget(self.cmb_engine_mode, 1)
        ce.addLayout(row_mode)

        # P3：一体化引擎选择（Qwen / Gemini 4 Live / DeepL Voice）
        row_engine = QHBoxLayout()
        row_engine.setSpacing(8)
        self.lab_engine = _lbl("引擎")
        self.cmb_engine = QComboBox()
        self.cmb_engine.setSizeAdjustPolicy(
            QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.cmb_engine.setMinimumContentsLength(6)
        row_engine.addWidget(self.lab_engine)
        row_engine.addWidget(self.cmb_engine, 1)
        ce.addLayout(row_engine)

        # P3：一体化引擎 Key（选 Gemini/DeepL 时显示；Qwen 用下方通用 API Key）
        row_ikey = QHBoxLayout()
        row_ikey.setSpacing(8)
        self.lab_ikey = _lbl("引擎 Key")
        self.edit_ikey = QLineEdit()
        self.edit_ikey.setEchoMode(QLineEdit.Password)
        self.edit_ikey.editingFinished.connect(self._on_integrated_key_edited)
        row_ikey.addWidget(self.lab_ikey)
        row_ikey.addWidget(self.edit_ikey, 1)
        ce.addLayout(row_ikey)

        # P3（grill 分支②）：DeepL 选中且源语言=自动时的轻提示——
        # 手选源语言可触发服务端 Aure v2 加速；不强制、不弹窗
        self.lab_aure_hint = QLabel("")
        self.lab_aure_hint.setObjectName("dim")
        self.lab_aure_hint.setWordWrap(True)
        ce.addWidget(self.lab_aure_hint)

        # P4：分离式识别（ASR）独立三件套（端点/模型/Key 全部自定义、无预设）
        row_asr = QHBoxLayout()
        row_asr.setSpacing(8)
        self.lab_asr = _lbl("识别")
        self.cmb_asr = QComboBox()
        self.cmb_asr.setSizeAdjustPolicy(
            QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.cmb_asr.setMinimumContentsLength(6)
        row_asr.addWidget(self.lab_asr)
        row_asr.addWidget(self.cmb_asr, 1)
        ce.addLayout(row_asr)

        row_aurl = QHBoxLayout()
        row_aurl.setSpacing(8)
        self.lab_aurl = _lbl("识别端点")
        self.edit_aurl = QLineEdit()
        self.edit_aurl.setPlaceholderText("https://api.openai.com/v1")
        self.edit_aurl.editingFinished.connect(self._on_asr_field_edited)
        row_aurl.addWidget(self.lab_aurl)
        row_aurl.addWidget(self.edit_aurl, 1)
        ce.addLayout(row_aurl)

        row_amodel = QHBoxLayout()
        row_amodel.setSpacing(8)
        self.lab_amodel = _lbl("识别模型")
        self.edit_amodel = QLineEdit()
        self.edit_amodel.setPlaceholderText("如 whisper-1 / gpt-4o-mini-transcribe")
        self.edit_amodel.editingFinished.connect(self._on_asr_field_edited)
        row_amodel.addWidget(self.lab_amodel)
        row_amodel.addWidget(self.edit_amodel, 1)
        ce.addLayout(row_amodel)

        row_ekey = QHBoxLayout()
        row_ekey.setSpacing(8)
        self.lab_ekey = _lbl("识别 Key")
        self.edit_ekey = QLineEdit()
        self.edit_ekey.setEchoMode(QLineEdit.Password)
        self.edit_ekey.setPlaceholderText("识别 Key（必填，无环境变量回退）")
        self.edit_ekey.editingFinished.connect(self._on_engine_key_edited)
        row_ekey.addWidget(self.lab_ekey)
        row_ekey.addWidget(self.edit_ekey, 1)
        ce.addLayout(row_ekey)

        # P4：分离式翻译（MT）独立三件套（三协议自定义、与识别侧完全独立）
        row_mt = QHBoxLayout()
        row_mt.setSpacing(8)
        self.lab_mt = _lbl("翻译")
        self.cmb_mt = QComboBox()
        self.cmb_mt.setSizeAdjustPolicy(
            QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.cmb_mt.setMinimumContentsLength(6)
        row_mt.addWidget(self.lab_mt)
        row_mt.addWidget(self.cmb_mt, 1)
        ce.addLayout(row_mt)

        row_curl = QHBoxLayout()
        row_curl.setSpacing(8)
        self.lab_curl = _lbl("翻译端点")
        self.edit_curl = QLineEdit()
        self.edit_curl.setPlaceholderText("https://api.openai.com/v1")
        self.edit_curl.editingFinished.connect(self._on_custom_field_edited)
        row_curl.addWidget(self.lab_curl)
        row_curl.addWidget(self.edit_curl, 1)
        ce.addLayout(row_curl)

        row_cmodel = QHBoxLayout()
        row_cmodel.setSpacing(8)
        self.lab_cmodel = _lbl("翻译模型")
        self.edit_cmodel = QLineEdit()
        self.edit_cmodel.setPlaceholderText("如 gpt-4o-mini")
        self.edit_cmodel.editingFinished.connect(self._on_custom_field_edited)
        row_cmodel.addWidget(self.lab_cmodel)
        row_cmodel.addWidget(self.edit_cmodel, 1)
        ce.addLayout(row_cmodel)

        row_mkey = QHBoxLayout()
        row_mkey.setSpacing(8)
        self.lab_mkey = _lbl("翻译 Key")
        self.edit_mkey = QLineEdit()
        self.edit_mkey.setEchoMode(QLineEdit.Password)
        self.edit_mkey.setPlaceholderText("翻译 Key（必填，无环境变量回退）")
        self.edit_mkey.editingFinished.connect(self._on_mt_key_edited)
        row_mkey.addWidget(self.lab_mkey)
        row_mkey.addWidget(self.edit_mkey, 1)
        ce.addLayout(row_mkey)

        self.btn_engine_test = _btn("测试连接")
        self.btn_engine_test.clicked.connect(self._on_engine_test)
        ce.addWidget(self.btn_engine_test)
        root.addWidget(self.card_engine)
        self._init_engine_card()

        # ---- API Key（P5 可折叠）----
        self.card_apikey = CollapsibleCard(
            "API Key",
            collapsed=bool(st.DEFAULTS["ui_collapsed"]["apikey"]),
            body_margins=(16, 8, 16, 10),
            body_spacing=8,
        )
        ck = self.card_apikey.body_layout
        self.card_apikey.toggled.connect(
            lambda c: self._on_card_toggled("apikey", c))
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
        root.addWidget(self.card_apikey)

        # ---- 外观（P5 可折叠）----
        self.card_appearance = CollapsibleCard(
            "外观",
            collapsed=bool(st.DEFAULTS["ui_collapsed"]["appearance"]),
            body_margins=(16, 10, 16, 12),
            body_spacing=10,
        )
        c2 = self.card_appearance.body_layout
        self.card_appearance.toggled.connect(
            lambda c: self._on_card_toggled("appearance", c))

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

        root.addWidget(self.card_appearance)

        # ---- 错误 ----
        self.lbl_err = QLabel("")
        self.lbl_err.setObjectName("dim")
        self.lbl_err.setTextFormat(Qt.PlainText)  # R18 低-4：网关报错含 HTML 也不渲染
        self.lbl_err.setWordWrap(True)
        root.addWidget(self.lbl_err)

        root.addStretch(1)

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
        self._apply_collapsed_from_cfg()   # P5：静默还原折叠态（不写盘）
        self._refresh_aure_hint()   # P3：启动/外部改档回填后同步 DeepL 提示
        self._refresh_card_summaries()
