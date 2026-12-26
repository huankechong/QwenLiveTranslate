# -*- coding: utf-8 -*-
"""P5：控制台 UI 可折叠分组（翻译引擎 / API Key / 外观）桩测试。

覆盖：
- 首次默认：引擎展开、API Key 与外观收起，箭头 ▶/▼ 正确
- 三卡点击折叠头切换、即时持久化到 settings.ui_collapsed、重启还原
- apply_ui_from_cfg 静默还原（不触发写盘/重连）
- settings DEFAULTS 白名单、deepcopy 隔离、坏值回退
- 收起态摘要实时刷新（一体化/分离式复用 _key_status、API Key 顶层口径、外观滑杆）
- 「收起 → 切模式 → 展开」子控件显隐正确恢复（含 DeepL→分离式隐藏 edit_ikey）
- offscreen 高度预算：全收起 ≤420、一体化 ≤700、分离式仅引擎展开 ≤820、ScrollArea 上限 480
- 控件属性全保留、门面重导出转发（R22-M1）、深/浅主题 QSS 覆盖、零额外定时器
"""
import json

import pytest


class TestP5SettingsUiCollapsed:
    def test_defaults_and_deepcopy(self):
        from qwenlivetranslate import settings as st
        assert "ui_collapsed" in st.DEFAULTS
        assert st.DEFAULTS["ui_collapsed"] == {
            "engine": False,
            "apikey": True,
            "appearance": True,
        }
        d = st.load()
        assert d["ui_collapsed"] == st.DEFAULTS["ui_collapsed"]
        assert d["ui_collapsed"] is not st.DEFAULTS["ui_collapsed"]
        d["ui_collapsed"]["engine"] = True
        assert st.DEFAULTS["ui_collapsed"]["engine"] is False

    @pytest.mark.parametrize("raw,expected", [
        ("bad", {"engine": False, "apikey": True, "appearance": True}),
        ([], {"engine": False, "apikey": True, "appearance": True}),
        (123, {"engine": False, "apikey": True, "appearance": True}),
        (None, {"engine": False, "apikey": True, "appearance": True}),
        ({"engine": "yes", "apikey": 1, "appearance": 0},
         {"engine": False, "apikey": True, "appearance": True}),
        ({"apikey": False},
         {"engine": False, "apikey": False, "appearance": True}),
        ({"engine": True, "apikey": False, "appearance": False, "unknown": True},
         {"engine": True, "apikey": False, "appearance": False}),
    ])
    def test_coerce_bad_values_fallback(self, raw, expected):
        from qwenlivetranslate import settings as st
        st.SETTINGS_PATH.write_text(json.dumps({"ui_collapsed": raw}), encoding="utf-8")
        d = st.load()
        assert d["ui_collapsed"] == expected
        # update 路径同样过 _coerce
        d2 = st.update(ui_collapsed=raw)
        assert d2["ui_collapsed"] == expected


class TestP5CollapsibleBehavior:
    def test_first_run_defaults_and_arrows(self, qapp):
        from qwenlivetranslate import console as C
        win = C.Console()
        win.show()
        qapp.processEvents()
        assert not win.card_engine.is_collapsed()
        assert win.card_apikey.is_collapsed()
        assert win.card_appearance.is_collapsed()
        assert win.card_engine.arrow_label.text() == "▼"
        assert win.card_apikey.arrow_label.text() == "▶"
        assert win.card_appearance.arrow_label.text() == "▶"
        assert win.card_engine.body.isVisible()
        assert not win.card_apikey.body.isVisible()
        assert not win.card_appearance.body.isVisible()
        win.overlay.close(); win.close()

    def test_click_toggle_persists_and_restores_on_restart(self, qapp):
        from qwenlivetranslate import console as C
        from qwenlivetranslate import settings as st

        win = C.Console()
        win.show()
        qapp.processEvents()

        # 逐卡点击标题行切换
        win.card_engine.header.click()
        qapp.processEvents()
        assert win.card_engine.is_collapsed()
        assert win.card_engine.arrow_label.text() == "▶"
        assert win.card_engine.header.property("collapsed") == "true"

        win.card_apikey.header.click()
        qapp.processEvents()
        assert not win.card_apikey.is_collapsed()
        assert win.card_apikey.arrow_label.text() == "▼"
        assert win.card_apikey.header.property("collapsed") == "false"

        win.card_appearance.header.click()
        qapp.processEvents()
        assert not win.card_appearance.is_collapsed()

        saved = st.load()["ui_collapsed"]
        assert saved == {"engine": True, "apikey": False, "appearance": False}
        win.overlay.close(); win.close()

        # 重启还原
        win2 = C.Console()
        win2.show()
        qapp.processEvents()
        assert win2.card_engine.is_collapsed()
        assert not win2.card_apikey.is_collapsed()
        assert not win2.card_appearance.is_collapsed()
        assert win2.card_engine.arrow_label.text() == "▶"
        assert win2.card_apikey.arrow_label.text() == "▼"
        assert win2.card_appearance.arrow_label.text() == "▼"
        win2.overlay.close(); win2.close()

    def test_apply_ui_from_cfg_does_not_write_disk(self, qapp, monkeypatch):
        from qwenlivetranslate import console as C
        from qwenlivetranslate import settings as st

        st.update(ui_collapsed={"engine": True, "apikey": False, "appearance": True})
        calls = []
        orig_update = st.update
        orig_mutate = st.mutate
        monkeypatch.setattr(st, "update", lambda **kw: (calls.append(("update", kw)), orig_update(**kw))[1])
        monkeypatch.setattr(st, "mutate", lambda fn: (calls.append(("mutate", fn)), orig_mutate(fn))[1])

        win = C.Console()
        win.show()
        qapp.processEvents()
        win.apply_ui_from_cfg()
        assert calls == [], f"初始化/回填不应写盘: {calls}"
        assert win.card_engine.is_collapsed()
        assert not win.card_apikey.is_collapsed()
        assert win.card_appearance.is_collapsed()
        win.overlay.close(); win.close()

    def test_no_extra_qtimer_in_cards(self, qapp):
        from PySide6.QtCore import QTimer
        from qwenlivetranslate import console as C
        win = C.Console()
        for card in (win.card_engine, win.card_apikey, win.card_appearance):
            assert card.findChildren(QTimer) == []
        win.overlay.close(); win.close()


class TestP5Summaries:
    def test_collapsed_summaries_and_live_refresh(self, qapp, monkeypatch):
        from qwenlivetranslate import console as C
        monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        monkeypatch.delenv("DEEPL_AUTH_KEY", raising=False)

        win = C.Console()
        win.show()
        qapp.processEvents()

        # 收起三张卡，验证摘要在收起态实时刷新
        win.card_engine.set_collapsed(True, emit=True)
        win.card_apikey.set_collapsed(True, emit=True)
        win.card_appearance.set_collapsed(True, emit=True)
        qapp.processEvents()

        assert win.card_engine.summary() == "一体化 · Qwen3.8 · 未配置 Key"
        assert win.card_apikey.summary() == "未配置"
        assert win.card_appearance.summary() == "字号 1.0x · 不透明度 90%"

        # 保存顶层 Qwen Key → 引擎卡 & API Key 卡同步
        win.edit_key.setText("sk-qwen-top")
        win._on_key_edited()
        assert win.card_apikey.summary() == "已保存"
        assert win.card_engine.summary() == "一体化 · Qwen3.8 · Key 已配置"

        # 切 Gemini 4（无 key）→ 引擎卡未配置，API Key 卡仍保持顶层 Qwen 口径「已保存」
        win.cmb_engine.setCurrentIndex(win.cmb_engine.findData("gemini_live_translate"))
        qapp.processEvents()
        assert win.card_engine.summary() == "一体化 · Gemini 4 · 未配置 Key"
        assert win.card_apikey.summary() == "已保存"

        # 填 Gemini key → 变已配置
        win.edit_ikey.setText("sk-gem")
        win.edit_ikey.setModified(True)
        win._on_integrated_key_edited()
        assert win.card_engine.summary() == "一体化 · Gemini 4 · Key 已配置"

        # 切分离式：OpenAI → Anthropic
        win.cmb_engine_mode.setCurrentIndex(1)
        win.cmb_mt.setCurrentIndex(win.cmb_mt.findData("custom_anthropic"))
        qapp.processEvents()
        assert win.card_engine.summary() == "分离式 · OpenAI→Anthropic · 缺识别/翻译配置"

        # 填识别三件套 → 缺翻译配置
        win.edit_aurl.setText("https://api.openai.com/v1")
        win.edit_aurl.setModified(True)
        win.edit_amodel.setText("whisper-1")
        win.edit_amodel.setModified(True)
        win._on_asr_field_edited()
        win.edit_ekey.setText("sk-asr")
        win.edit_ekey.setModified(True)
        win._on_engine_key_edited()
        assert win.card_engine.summary() == "分离式 · OpenAI→Anthropic · 缺翻译配置"

        # 填翻译三件套 → 已配置
        win.edit_curl.setText("https://api.anthropic.com")
        win.edit_curl.setModified(True)
        win.edit_cmodel.setText("claude-sonnet-4-5")
        win.edit_cmodel.setModified(True)
        win._on_custom_field_edited()
        win.edit_mkey.setText("sk-ant")
        win.edit_mkey.setModified(True)
        win._on_mt_key_edited()
        assert win.card_engine.summary() == "分离式 · OpenAI→Anthropic · 已配置"

        # 外观滑杆实时更新摘要
        win.sld_font.setValue(150)
        win.sld_opacity.setValue(75)
        assert win.card_appearance.summary() == "字号 1.5x · 不透明度 75%"
        win.overlay.close(); win.close()

    def test_integrated_env_key_reflected_in_summary(self, qapp, monkeypatch):
        from qwenlivetranslate import console as C
        monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-env")
        win = C.Console()
        win.show()
        qapp.processEvents()
        assert win.card_engine.summary() == "一体化 · Qwen3.8 · Key 已配置"
        # API Key 卡按顶层已保存口径，仍为未配置
        assert win.card_apikey.summary() == "未配置"
        win.overlay.close(); win.close()


class TestP5VisibilitySemantics:
    def test_collapse_switch_mode_expand_restores_visibility(self, qapp):
        """红线：收起 → 切模式 → 展开后，组内行显隐必须严格匹配新模式。"""
        from qwenlivetranslate import console as C
        win = C.Console()
        win.show()
        qapp.processEvents()

        # 先在展开态切到 DeepL（会显示 edit_ikey 和 lab_aure_hint）
        win.cmb_engine.setCurrentIndex(win.cmb_engine.findData("deepl_voice"))
        qapp.processEvents()
        assert win.edit_ikey.isVisible()
        assert win.lab_aure_hint.isVisible()

        # 收起引擎卡 → 切到分离式
        win.card_engine.set_collapsed(True, emit=True)
        win.cmb_engine_mode.setCurrentIndex(1)
        qapp.processEvents()
        # 收起态下子控件 isVisible() 均为 False，但自身 hidden 标志已更新
        assert not win.cmb_asr.isVisible()
        assert not win.cmb_asr.isHidden()
        assert win.cmb_engine.isHidden()
        assert win.edit_ikey.isHidden()
        assert win.lab_aure_hint.isHidden()

        # 展开引擎卡 → 分离式双三件套显示，一体化控件（含 edit_ikey/aure 提示）全部隐藏
        win.card_engine.set_collapsed(False, emit=True)
        qapp.processEvents()
        for w in (win.cmb_asr, win.edit_aurl, win.edit_amodel, win.edit_ekey,
                  win.cmb_mt, win.edit_curl, win.edit_cmodel, win.edit_mkey):
            assert w.isVisible()
        for w in (win.lab_engine, win.cmb_engine, win.lab_ikey, win.edit_ikey,
                  win.lab_aure_hint):
            assert not w.isVisible()

        # 再收起 → 切回一体化 DeepL → 展开
        win.card_engine.set_collapsed(True, emit=True)
        win.cmb_engine_mode.setCurrentIndex(0)
        qapp.processEvents()
        win.card_engine.set_collapsed(False, emit=True)
        qapp.processEvents()
        assert win.cmb_engine.isVisible()
        assert win.edit_ikey.isVisible()
        assert win.lab_aure_hint.isVisible()
        for w in (win.cmb_asr, win.edit_aurl, win.edit_curl, win.edit_ekey, win.edit_mkey):
            assert not w.isVisible()
        win.overlay.close(); win.close()


class TestP5HeightsAndScroll:
    def test_height_budgets_and_width(self, qapp):
        from qwenlivetranslate import console as C
        win = C.Console()
        win.show()
        qapp.processEvents()

        # 首次默认（仅引擎展开·一体化 Qwen）
        assert win.sizeHint().height() <= 700
        assert win.height() <= 700
        assert win.width() == 436
        # 三张折叠卡本身不得撑宽主窗；滚动区内容不得横向越界被裁切
        for card in (win.card_engine, win.card_apikey, win.card_appearance):
            assert card.minimumSizeHint().width() <= 400
        assert (win.card_engine._scroll_inner.width()
                <= win.card_engine._scroll.viewport().width())

        # 全收起 ≤ 420px
        win.card_engine.set_collapsed(True, emit=True)
        qapp.processEvents()
        assert win.sizeHint().height() <= 420, win.sizeHint().height()
        assert win.height() <= 420, win.height()

        # 仅引擎展开（一体化 DeepL+auto）≤ 700px
        win.card_engine.set_collapsed(False, emit=True)
        win.cmb_engine.setCurrentIndex(win.cmb_engine.findData("deepl_voice"))
        qapp.processEvents()
        assert win.sizeHint().height() <= 700, win.sizeHint().height()
        assert win.height() <= 700, win.height()

        # 仅引擎展开（分离式）≤ 820px（当前实现 ≤ 800px）
        win.cmb_engine_mode.setCurrentIndex(1)
        qapp.processEvents()
        assert win.sizeHint().height() <= 820, win.sizeHint().height()
        assert win.height() <= 820, win.height()
        assert win.width() == 436
        assert (win.card_engine._scroll_inner.width()
                <= win.card_engine._scroll.viewport().width())
        assert win.card_engine._scroll.maximumHeight() == 480
        win.overlay.close(); win.close()

    def test_scroll_area_caps_height_only_when_needed(self, qapp):
        from PySide6.QtWidgets import QWidget
        from qwenlivetranslate.console.collapsible import CollapsibleCard

        card = CollapsibleCard("测试", scroll_max_height=480)
        card.setFixedWidth(400)
        short = QWidget()
        short.setFixedHeight(120)
        card.body_layout.addWidget(short)
        card.refresh_content_height()
        card.adjustSize()
        card.show()
        qapp.processEvents()
        assert card._scroll.sizeHint().height() <= 200
        assert card._scroll.verticalScrollBar().maximum() == 0

        tall = QWidget()
        tall.setFixedHeight(600)
        card.body_layout.addWidget(tall)
        card.refresh_content_height()
        card.adjustSize()
        qapp.processEvents()
        assert card._scroll.sizeHint().height() == 480
        # sizeHint() 内的 layout.activate() 会排入延迟 LayoutRequest——
        # 滚动条 range 要再泵一轮事件才按新内容高更新（Qt 事件时序，非实现缺陷）
        qapp.processEvents()
        assert card._scroll.verticalScrollBar().maximum() > 0
        card.close()


class TestP5ContractsAndTheme:
    def test_all_required_widget_attrs_preserved(self, qapp):
        from qwenlivetranslate import console as C
        required = (
            "btn_start", "btn_clear", "btn_hist", "btn_vocab",
            "cmb_engine_mode", "cmb_engine", "cmb_asr", "cmb_mt",
            "edit_ikey", "edit_aurl", "edit_amodel", "edit_ekey",
            "edit_curl", "edit_cmodel", "edit_mkey",
            "edit_key", "btn_key_eye", "btn_key_save",
            "sld_font", "sld_opacity", "sld_hist", "sld_sent",
            "val_font", "val_opacity", "val_hist", "val_sent",
            "chk_orig", "chk_lat", "btn_caption", "btn_ct",
            "lbl_state", "lbl_err", "lbl_key", "lbl_key_hint",
            "lab_aure_hint", "btn_engine_test", "btn_theme",
            "card_engine", "card_apikey", "card_appearance",
        )
        win = C.Console()
        for attr in required:
            assert hasattr(win, attr), f"缺少控件属性: {attr}"
        win.overlay.close(); win.close()

    def test_facade_reexports_collapsible_card(self):
        from qwenlivetranslate import console as C
        from qwenlivetranslate.console import collapsible as COL
        assert "CollapsibleCard" in C.__all__
        assert C.CollapsibleCard is COL.CollapsibleCard
        orig = C.CollapsibleCard
        try:
            marker = object()
            C.CollapsibleCard = marker
            assert COL.CollapsibleCard is marker
        finally:
            C.CollapsibleCard = orig
        assert COL.CollapsibleCard is orig

    def test_theme_qss_contains_collapse_tokens_dark_and_light(self):
        from qwenlivetranslate import theme
        for name in ("dark", "light"):
            tk = theme.get(name)
            qss = theme.console_qss(tk)
            for sel in (
                "QPushButton#collapseHeader",
                'QPushButton#collapseHeader[collapsed="false"]',
                "QLabel#collapseArrow",
                "QLabel#collapseTitle",
                "QLabel#collapseSummary",
                "QScrollArea#collapseScroll",
            ):
                assert sel in qss, f"{name} 主题缺样式: {sel}"
            assert tk["hover"] in qss
            assert tk["fg_dim"] in qss
