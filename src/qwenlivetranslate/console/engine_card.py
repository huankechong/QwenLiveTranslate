"""翻译引擎卡片、配置档 Key 管理与连通性测试（自 console.py 拆分）。"""

from __future__ import annotations

import os
import threading

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QLineEdit

from .. import config
from .. import settings as st


class _EngineTestRelay(QObject):
    """引擎测试线程 → Qt 主线程的结果中继（信号跨线程 emit 安全）。

    G-低：旧实现每次点击都在函数内定义一个局部 QObject 子类——同一
    进程反复动态建元对象（Qt 元对象系统为类名做全局注册，长期有泄漏
    与重名开销）。收敛为模块级单类，console 持一个实例复用。"""
    done = Signal(bool, str)


class ConsoleEngineCardMixin:
    """引擎模式/下拉选配、Key 状态灯推导、档内 Key 读写与测试连接。"""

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

    def _key_status(self) -> tuple[bool, str]:
        """按当前引擎模式推导 (是否就绪, 状态文案)。

        R20-M2：旧版文案无条件先查顶层 DashScope key——分离式只存过
        DashScope key 时红灯配「Key 已保存」文案；且一体化不查档内 key、
        分离式 or 判断跨厂商只配一侧也亮绿灯。现按模式分支：
        - 一体化：qwen 档内 key → 顶层 api_key → DASHSCOPE_API_KEY
        - 分离式：ASR 与 MT 分别判（同域 MT 跟随 ASR，R20-H3 口径），
          缺一侧文案指明缺哪侧。"""
        from ..providers import registry as reg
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

    # ---------- 翻译引擎卡片（Phase 1）----------
    def _init_engine_card(self):
        """按 registry 填充 ASR/MT 下拉并回显当前配置。"""
        from ..providers import registry as reg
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
        from ..providers import _same_host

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
        from ..providers import registry as reg  # noqa: F401
        asr_pid = self.cmb_asr.currentData() or ""
        mt_pid = self.cmb_mt.currentData() or ""  # noqa: F841
        key = self._profile_key(asr_pid)
        if self.edit_ekey.text() != key:
            self.edit_ekey.setText(key)
            self.edit_ekey.setModified(False)
            self.edit_ekey.setPlaceholderText("留空则回退环境变量 SILICONFLOW_API_KEY")

    def _refresh_mt_key(self):
        """回显 MT 当前档的 key；同厂商时提示自动同步（只读展示 ASR 值）。

        R18-H1：跨厂商（ASR=硅基、MT=智谱）时显示 MT 自己的档值；同厂商
        则沿用 ASR 框的 key（占位提示跟随）。"""
        from ..providers import registry as reg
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
        """ASR Key 编辑完成：写入 ASR 当前档；与 ASR 同厂商域的 MT 档同步。

        R12-H1：跨厂商组合时硅基 key 不写进智谱档。
        G-审计 H4：st.mutate 持锁局部改（不整包回滚其它设置）+ provider_indices
        当前档 + 值不变不重连。
        R18-M6：`editingFinished` 在失焦时也会触发（包括点「测试连接」）——
        未实际编辑（isModified()==False）就直接返回，否则会把 ASR 框的值
        覆盖掉同域 MT 档里另填的 key。"""
        from ..providers import registry as reg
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
        from ..providers import registry as reg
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
