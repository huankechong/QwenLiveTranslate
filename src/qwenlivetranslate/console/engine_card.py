"""翻译引擎卡片、配置档 Key 管理与连通性测试（自 console.py 拆分）。"""

from __future__ import annotations

import os
import threading

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QLineEdit

from .. import settings as st


class _EngineTestRelay(QObject):
    """引擎测试线程 → Qt 主线程的结果中继（信号跨线程 emit 安全）。

    G-低：旧实现每次点击都在函数内定义一个局部 QObject 子类——同一
    进程反复动态建元对象（Qt 元对象系统为类名做全局注册，长期有泄漏
    与重名开销）。收敛为模块级单类，console 持一个实例复用。"""
    done = Signal(bool, str)


_ASR_PLACEHOLDERS = {
    "custom_openai_asr": (
        "https://api.openai.com/v1",
        "如 whisper-1 / gpt-4o-mini-transcribe / FunAudioLLM/SenseVoiceSmall",
        "识别 Key（必填，无环境变量回退）",
    ),
    "custom_gemini_asr": (
        "https://generativelanguage.googleapis.com",
        "如 gemini-2.5-flash",
        "Gemini Key（必填，无环境变量回退）",
    ),
}

_MT_PLACEHOLDERS = {
    "custom_openai": (
        "https://api.openai.com/v1",
        "如 gpt-4o-mini / deepseek-chat / glm-4.7-flash",
        "翻译 Key（必填，无环境变量回退）",
    ),
    "custom_anthropic": (
        "https://api.anthropic.com",
        "如 claude-sonnet-4-5",
        "Anthropic Key（必填，无环境变量回退）",
    ),
    "custom_gemini": (
        "https://generativelanguage.googleapis.com",
        "如 gemini-2.5-flash",
        "Gemini Key（必填，无环境变量回退）",
    ),
}


class ConsoleEngineCardMixin:
    """引擎模式/下拉选配、Key 状态灯推导、档内配置读写与测试连接。"""

    def _engine_key_ready(self, pid: str) -> bool:
        """单引擎 key 是否就绪（档内 → 该厂商 env；R20-M2）。"""
        from ..providers import registry as reg
        if self._profile_key(pid):
            return True
        spec = reg.get(pid)
        for env_name in (spec.env_keys if spec else ()):
            if os.environ.get(env_name, "").strip():
                return True
        return False

    def _custom_triplet_ready(self, pid: str) -> bool:
        """P4：分离式自定义引擎三项（端点/模型/Key）全填才就绪（无 env 回退）。"""
        prof = self._profile_ro(pid)
        return bool(
            (prof.get("base_url") or "").strip()
            and (prof.get("model") or "").strip()
            and (prof.get("api_key") or "").strip()
        )

    def _key_status(self) -> tuple[bool, str]:
        """按当前引擎模式推导 (是否就绪, 状态文案)。

        R20-M2：文案与颜色同源，按模式分支：
        - 一体化：qwen 档内 key → DASHSCOPE_API_KEY → 顶层 api_key
        - 分离式（P4）：识别三项全填 && 翻译三项全填才绿，缺哪侧文案指明。"""
        if self.cfg.get("engine_mode") == "separated":
            asr_pid = self.cfg.get("asr_provider") or "custom_openai_asr"
            mt_pid = self.cfg.get("mt_provider") or "custom_openai"
            asr_ok = self._custom_triplet_ready(asr_pid)
            mt_ok = self._custom_triplet_ready(mt_pid)
            if asr_ok and mt_ok:
                return True, "● 引擎配置就绪（识别+翻译）"
            missing = " / ".join(
                name for name, ok in (("识别", asr_ok), ("翻译", mt_ok)) if not ok)
            return False, f"● 缺 {missing} 配置（端点/模型/Key 必填）"
        # 一体化（P3：按所选引擎判 key）
        pid = self.cfg.get("provider") or "qwen_livetranslate"
        if pid == "qwen_livetranslate":
            # R21-M5：顺序与 _resolve 对齐——档 → env → 顶层 api_key
            if self._profile_key(pid):
                return True, "● Key 已保存（引擎配置档）"
            if os.environ.get("DASHSCOPE_API_KEY", "").strip():
                return True, "● Key 用环境变量（优先于本地保存）"
            if (self.cfg.get("api_key") or "").strip():
                return True, "● Key 已保存（本地 settings.json）"
            return False, "● 未配置 Key"
        # Gemini / DeepL：档内 key → 该厂商 env
        if self._engine_key_ready(pid):
            return True, "● 引擎 Key 已配置"
        return False, "● 未配置引擎 Key"

    def _has_any_key(self) -> bool:
        return self._key_status()[0]

    # ---------- 翻译引擎卡片（Phase 1 + P3）----------
    def _init_engine_card(self):
        """按 registry 填充一体化引擎/ASR/MT 下拉并回显当前配置。"""
        from ..providers import registry as reg
        # P3：一体化引擎下拉（Qwen / Gemini / DeepL）
        self.cmb_engine.blockSignals(True)
        self.cmb_engine.clear()
        for spec in reg.iter_by_kind("integrated"):
            self.cmb_engine.addItem(spec.display_name, spec.id)
        pid = self.cfg.get("provider") or "qwen_livetranslate"
        k = self.cmb_engine.findData(pid)
        if k >= 0:
            self.cmb_engine.setCurrentIndex(k)
        self.cmb_engine.currentIndexChanged.connect(self._on_integrated_pick)
        self.cmb_engine.blockSignals(False)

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
        asr_pid = self.cfg.get("asr_provider") or "custom_openai_asr"
        mt_pid = self.cfg.get("mt_provider") or "custom_openai"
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
        """一体化显示引擎下拉（非 Qwen 再显示引擎 Key）；分离式恒显示识别/翻译双三件套。"""
        sep = self.cmb_engine_mode.currentData() == "separated"
        for w in (self.lab_engine, self.cmb_engine):
            w.setVisible(not sep)
        sep_widgets = (
            self.lab_asr, self.cmb_asr,
            self.lab_aurl, self.edit_aurl,
            self.lab_amodel, self.edit_amodel,
            self.lab_ekey, self.edit_ekey,
            self.lab_mt, self.cmb_mt,
            self.lab_curl, self.edit_curl,
            self.lab_cmodel, self.edit_cmodel,
            self.lab_mkey, self.edit_mkey,
        )
        for w in sep_widgets:
            w.setVisible(sep)
        if sep:
            # P5：切分离式时隐藏一体化专用引擎 Key 行（旧版从 Gemini/DeepL 切来会残留 +38px）
            self.lab_ikey.setVisible(False)
            self.edit_ikey.setVisible(False)
            self._refresh_asr_fields()
            self._refresh_engine_key()
            self._refresh_mt_fields()
            self._refresh_mt_key()
        else:
            self._refresh_integrated_key()
        self._refresh_aure_hint()
        if hasattr(self, "card_engine"):
            self.card_engine.refresh_content_height()
            self._sync_window_height()

    def _profile_ro(self, pid: str) -> dict:
        """只读取指定引擎当前档（不建占位）。"""
        profs = self._engine_key_profiles_ro(pid)
        idx = (self.cfg.get("provider_indices") or {}).get(pid, 0)
        try:
            idx = max(0, min(int(idx or 0), len(profs) - 1)) if profs else 0
        except (TypeError, ValueError):
            idx = 0
        return profs[idx] if profs and isinstance(profs[idx], dict) else {}

    def _custom_profile(self) -> dict:
        """只读取当前选中 MT 自定义引擎档（兼容旧方法名）。"""
        mt_pid = (self.cmb_mt.currentData()
                  if hasattr(self, "cmb_mt") and self.cmb_mt.count() else "")
        return self._profile_ro(mt_pid or self.cfg.get("mt_provider") or "custom_openai")

    def _refresh_asr_fields(self):
        asr_pid = self.cmb_asr.currentData() or "custom_openai_asr"
        prof = self._profile_ro(asr_pid)
        ph_url, ph_model, _ = _ASR_PLACEHOLDERS.get(
            asr_pid, _ASR_PLACEHOLDERS["custom_openai_asr"])
        self.edit_aurl.setPlaceholderText(ph_url)
        self.edit_amodel.setPlaceholderText(ph_model)
        for edit, key in ((self.edit_aurl, "base_url"), (self.edit_amodel, "model")):
            val = prof.get(key) or ""
            if edit.text() != val:
                edit.setText(val)
                edit.setModified(False)

    def _refresh_mt_fields(self):
        mt_pid = self.cmb_mt.currentData() or "custom_openai"
        prof = self._profile_ro(mt_pid)
        ph_url, ph_model, _ = _MT_PLACEHOLDERS.get(
            mt_pid, _MT_PLACEHOLDERS["custom_openai"])
        self.edit_curl.setPlaceholderText(ph_url)
        self.edit_cmodel.setPlaceholderText(ph_model)
        for edit, key in ((self.edit_curl, "base_url"), (self.edit_cmodel, "model")):
            val = prof.get(key) or ""
            if edit.text() != val:
                edit.setText(val)
                edit.setModified(False)

    def _refresh_custom_fields(self):
        self._refresh_mt_fields()

    def _refresh_integrated_key(self):
        """P3：一体化引擎 Key 框——Qwen 隐藏（用通用 API Key），其余显示。"""
        pid = self.cmb_engine.currentData() or "qwen_livetranslate"
        show = pid != "qwen_livetranslate"
        self.lab_ikey.setVisible(show)
        self.edit_ikey.setVisible(show)
        if show:
            key = self._profile_key(pid)
            if self.edit_ikey.text() != key:
                self.edit_ikey.setText(key)
                self.edit_ikey.setModified(False)
            from ..providers import registry as reg
            spec = reg.get(pid)
            envs = " / ".join(spec.env_keys) if spec and spec.env_keys else "对应环境变量"
            self.edit_ikey.setPlaceholderText(f"留空则回退环境变量 {envs}")
        if hasattr(self, "card_engine"):
            self.card_engine.refresh_content_height()
            self._sync_window_height()

    def _refresh_aure_hint(self):
        """P3（grill 分支②）：DeepL + 源语言=自动时给一行轻提示。

        手选源语言（非 auto）时会话满足 Aure v2 加速条件，服务端自动
        启用；仅提示不强制，选其他引擎/手选源语言时隐藏。"""
        if not hasattr(self, "lab_aure_hint"):
            return
        pid = self.cmb_engine.currentData() or "qwen_livetranslate"
        sep = self.cmb_engine_mode.currentData() == "separated"
        show = (not sep and pid == "deepl_voice"
                and (self.cfg.get("source_lang", "auto") == "auto"))
        self.lab_aure_hint.setVisible(show)
        if show:
            self.lab_aure_hint.setText(
                "提示：手选源语言（如英语）可启用 DeepL Aure v2 加速；"
                "自动检测走标准引擎。")
        if hasattr(self, "card_engine"):
            self.card_engine.refresh_content_height()
            self._sync_window_height()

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

    def _refresh_engine_key(self):
        """回显 ASR 当前档的 key（仅显示，不落盘；与 MT 完全独立）。"""
        asr_pid = self.cmb_asr.currentData() or "custom_openai_asr"
        _, _, ph_key = _ASR_PLACEHOLDERS.get(
            asr_pid, _ASR_PLACEHOLDERS["custom_openai_asr"])
        self.edit_ekey.setPlaceholderText(ph_key)
        key = self._profile_key(asr_pid)
        if self.edit_ekey.text() != key:
            self.edit_ekey.setText(key)
            self.edit_ekey.setModified(False)

    def _refresh_mt_key(self):
        """回显 MT 当前档的 key（P4：彻底独立、永远可编辑，不与 ASR 同步）。"""
        mt_pid = self.cmb_mt.currentData() or "custom_openai"
        _, _, ph_key = _MT_PLACEHOLDERS.get(
            mt_pid, _MT_PLACEHOLDERS["custom_openai"])
        self.edit_mkey.setPlaceholderText(ph_key)
        key = self._profile_key(mt_pid)
        if self.edit_mkey.text() != key:
            self.edit_mkey.setText(key)
            self.edit_mkey.setModified(False)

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
        from ..providers import registry as reg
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
        """ASR Key 编辑完成：仅写入 ASR 当前档（P4：不再联动任何 MT 档）。

        G-审计 H4：st.mutate 持锁局部改 + provider_indices 当前档 + 值不变不重连。
        R18-M6：纯失焦（isModified()==False 且文本未变）直接返回。"""
        text = self.edit_ekey.text().strip()
        asr_pid = self.cmb_asr.currentData() or ""
        if not self.edit_ekey.isModified() and text == self._profile_key(asr_pid):
            return
        self.edit_ekey.setModified(False)
        self._write_profile_key([asr_pid] if asr_pid else [], text)

    def _on_mt_key_edited(self):
        """MT Key 编辑完成：仅写入 MT 当前档（P4：与识别 Key 彻底独立）。"""
        mt_pid = self.cmb_mt.currentData() or ""
        text = self.edit_mkey.text().strip()
        if not self.edit_mkey.isModified() and text == self._profile_key(mt_pid):
            return
        self.edit_mkey.setModified(False)
        self._write_profile_key([mt_pid] if mt_pid else [], text)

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
        # 切换协议后回显各自独立的端点/模型/Key 与官方占位提示
        self._refresh_asr_fields()
        self._refresh_engine_key()
        self._refresh_mt_fields()
        self._refresh_mt_key()
        if (asr_pid, mt_pid) == old:
            self.refresh_key_status()   # R20-M2：值未变也刷灯（档 key 可能刚改）
            return  # R18 低-5：值未变不写盘不重连
        st.update(asr_provider=asr_pid, mt_provider=mt_pid)
        self.refresh_key_status()
        self._restart_if_running()

    # ---------- P3：一体化引擎选择 / 引擎 Key / 自定义 MT ----------
    def _on_integrated_pick(self):
        pid = self.cmb_engine.currentData() or "qwen_livetranslate"
        old = self.cfg.get("provider") or "qwen_livetranslate"
        self.cfg["provider"] = pid
        self._refresh_integrated_key()
        self._refresh_aure_hint()
        self.refresh_key_status()
        if pid == old:
            return
        st.update(provider=pid)
        self._restart_if_running()

    def _on_integrated_key_edited(self):
        pid = self.cmb_engine.currentData() or "qwen_livetranslate"
        if pid == "qwen_livetranslate":
            return  # Qwen 用通用 API Key 框
        text = self.edit_ikey.text().strip()
        if not self.edit_ikey.isModified() and text == self._profile_key(pid):
            return
        self.edit_ikey.setModified(False)
        self._write_profile_key([pid], text)

    def _write_profile_fields(self, pid: str, base: str, model: str) -> None:
        """持锁写入指定引擎当前档的 base_url/model（仅真有变化才落盘）。"""
        if not pid:
            return

        def _mutate(data: dict) -> bool:
            cfgs = data.setdefault("provider_configs", {})
            indices = data.setdefault("provider_indices", {})
            profs = cfgs.get(pid)
            if not isinstance(profs, list) or not profs:
                profs = [{}]
            idx = indices.get(pid, 0)
            try:
                idx = max(0, min(int(idx or 0), len(profs) - 1))
            except (TypeError, ValueError):
                idx = 0
            p = profs[idx] if isinstance(profs[idx], dict) else {}
            profs[idx] = p
            changed = False
            if p.get("base_url") != base:
                p["base_url"] = base
                changed = True
            if p.get("model") != model:
                p["model"] = model
                changed = True
            cfgs[pid] = profs
            indices.setdefault(pid, idx)
            return changed

        data, changed = st.mutate(_mutate)
        self.cfg["provider_configs"] = data.get("provider_configs") or {}
        self.cfg["provider_indices"] = data.get("provider_indices") or {}
        self.refresh_key_status()
        if changed:
            self._restart_if_running()

    def _on_asr_field_edited(self):
        """自定义 ASR 端点/模型编辑完成 → 写入当前选中 ASR 引擎档。"""
        sender = self.sender()
        if sender is not None and not sender.isModified():
            return
        asr_pid = self.cmb_asr.currentData() or "custom_openai_asr"
        base = self.edit_aurl.text().strip()
        model = self.edit_amodel.text().strip()
        prof = self._profile_ro(asr_pid)
        if base == (prof.get("base_url") or "") and model == (prof.get("model") or ""):
            return
        self.edit_aurl.setModified(False)
        self.edit_amodel.setModified(False)
        self._write_profile_fields(asr_pid, base, model)

    def _on_custom_field_edited(self):
        """自定义 MT 端点/模型编辑完成 → 写入当前选中 MT 引擎档。"""
        sender = self.sender()
        if sender is not None and not sender.isModified():
            return
        mt_pid = self.cmb_mt.currentData() or "custom_openai"
        base = self.edit_curl.text().strip()
        model = self.edit_cmodel.text().strip()
        prof = self._profile_ro(mt_pid)
        if base == (prof.get("base_url") or "") and model == (prof.get("model") or ""):
            return
        self.edit_curl.setModified(False)
        self.edit_cmodel.setModified(False)
        self._write_profile_fields(mt_pid, base, model)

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
                from ..providers import build_engine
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
        self.lbl_key_hint.setText("key 仅存本机 settings.json。")
        if hasattr(self, "_refresh_engine_summary"):
            self._refresh_engine_summary()
            self._refresh_apikey_summary()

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
        # P3：一体化引擎 Key 框跟随明/掩码
        if hasattr(self, "edit_ikey"):
            self.edit_ikey.setEchoMode(mode)
        # 极简几何眼两态切换：显示态睁眼、隐藏态闭眼（一条弧线）
        try:
            from PySide6.QtGui import QIcon
            self.btn_key_eye.setIcon(
                QIcon(self._icon_eye["open" if shown else "closed"]))
        except Exception:  # noqa: BLE001
            pass
