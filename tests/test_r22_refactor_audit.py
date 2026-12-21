# -*- coding: utf-8 -*-
"""R22：重构审计（neon-xhigh）1 中 3 低修复回归。

M1 门面打桩转发 / L2 死入口删除 / L3 spec 去冗余 / L4 路径解析分支断言。
"""
import os
import sys
import types

import pytest


# ====================================================================
# R22-M1：包门面 monkeypatch 转发到子模块（恢复单文件时代语义）
# ====================================================================
class TestR22M1FacadeForwarding:
    def test_overlay_facade_patch_reaches_mixin(self, qapp):
        from qwenlivetranslate import overlay as O
        called = []
        orig = O._set_click_through
        try:
            O._set_click_through = lambda *a: called.append(1)
            o = O.CaptionOverlay({})
            o.toggle_click_through()
            assert called == [1], "门面打桩未转发到 geometry mixin"
            o.close()
        finally:
            O._set_click_through = orig

    def test_console_facade_patch_reaches_events(self, qapp):
        from qwenlivetranslate import console as C
        from qwenlivetranslate.console import events as E
        orig = C.SPEECH_STOPPED_MARK
        try:
            C.SPEECH_STOPPED_MARK = "PATCHED-MARK"
            assert E.SPEECH_STOPPED_MARK == "PATCHED-MARK"
        finally:
            C.SPEECH_STOPPED_MARK = orig
        assert E.SPEECH_STOPPED_MARK == orig

    def test_monkeypatch_fixture_undo_restores(self, qapp, monkeypatch):
        """pytest monkeypatch 的 undo 路径（setattr 回原值）同样经转发。"""
        from qwenlivetranslate import overlay as O
        from qwenlivetranslate.overlay import geometry as G
        orig = G._line_h
        monkeypatch.setattr(O, "_line_h", lambda px: 999)
        assert G._line_h(15) == 999
        monkeypatch.undo()
        assert G._line_h is orig

    def test_facade_is_still_module(self):
        from qwenlivetranslate import console as C, overlay as O
        assert isinstance(C, types.ModuleType)
        assert isinstance(O, types.ModuleType)

    def test_facade_private_attr_not_forwarded(self, qapp):
        """非重导出符号（门面私有）不受转发影响。"""
        from qwenlivetranslate import overlay as O
        O._some_private_test_attr = 42
        assert O._some_private_test_attr == 42
        del O._some_private_test_attr


# ====================================================================
# R22-L2：console 包死入口已删（main.py 是唯一入口）
# ====================================================================
class TestR22L2DeadEntry:
    def test_no_dunder_main_in_console_package(self):
        import qwenlivetranslate.console as C
        src = open(C.__file__, encoding="utf-8").read()
        assert 'if __name__ == "__main__"' not in src

    def test_root_main_entry_exists(self):
        from pathlib import Path
        root = Path(__file__).resolve().parent.parent
        assert (root / "main.py").exists()


# ====================================================================
# R22-L3：spec datas 不再冗余打包 config/theme 明文
# ====================================================================
class TestR22L3SpecDatas:
    def test_spec_datas_only_assets(self):
        from pathlib import Path
        root = Path(__file__).resolve().parent.parent
        spec = (root / "QwenLiveTranslate.spec").read_text(encoding="utf-8")
        i = spec.index("datas=[")
        j = spec.index("]", i)
        block = spec[i:j]
        assert "config.py" not in block
        assert "theme.py" not in block
        assert "app.ico" in block and "freq_words.txt" in block


# ====================================================================
# R22-L4：路径解析分支回归断言（源码/frozen 双分支）
# ====================================================================
class TestR22L4PathResolution:
    def test_base_dir_source_mode_points_to_repo_root(self, monkeypatch, tmp_path):
        """清缓存后 _detect_base_dir 源码分支必须指仓库根（parent×3）。"""
        import qwenlivetranslate.settings as st
        from pathlib import Path
        repo_root = Path(__file__).resolve().parent.parent
        monkeypatch.setattr(st, "_BASE_DIR_CACHE", None, raising=False)
        monkeypatch.setattr(sys, "frozen", False, raising=False)
        # 仓库根可写（正常开发环境）→ 应返回仓库根
        detected = st._detect_base_dir()
        assert detected.resolve() == repo_root.resolve(), \
            f"源码模式数据目录跑偏: {detected}"

    def test_base_dir_frozen_uses_exe_parent(self, monkeypatch, tmp_path):
        import qwenlivetranslate.settings as st
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "executable", str(tmp_path / "app.exe"))
        detected = st._detect_base_dir()
        assert detected == tmp_path

    def test_freq_words_source_mode_loads(self, monkeypatch):
        import qwenlivetranslate.vocabulary as V
        monkeypatch.setattr(sys, "frozen", False, raising=False)
        monkeypatch.setattr(V, "_FREQ_LIST", None, raising=False)
        monkeypatch.setattr(V, "_FREQ_CACHE_SET", None, raising=False)
        monkeypatch.setattr(V, "_FREQ_CACHE_CUTOFF", None, raising=False)
        words = V._load_freq_table_locked(100)
        assert len(words) > 50, "源码模式词表加载失败（路径层数错？）"

    def test_freq_words_frozen_meipass(self, monkeypatch, tmp_path):
        import qwenlivetranslate.vocabulary as V
        from pathlib import Path
        repo_root = Path(__file__).resolve().parent.parent
        # 模拟 _MEIPASS：拷词表到临时目录
        import shutil
        shutil.copy2(repo_root / "freq_words.txt", tmp_path / "freq_words.txt")
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
        monkeypatch.setattr(V, "_FREQ_LIST", None, raising=False)
        monkeypatch.setattr(V, "_FREQ_CACHE_SET", None, raising=False)
        monkeypatch.setattr(V, "_FREQ_CACHE_CUTOFF", None, raising=False)
        words = V._load_freq_table_locked(100)
        assert len(words) > 50, "frozen/_MEIPASS 词表加载失败"

    def test_console_icon_source_path_formula(self):
        """console.main 的 app.ico 源码路径公式（dirname×4）指仓库根。"""
        import qwenlivetranslate.console as C
        from pathlib import Path
        repo_root = Path(__file__).resolve().parent.parent
        # 复算 main() 内的路径公式
        _root = os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.dirname(os.path.abspath(C.__file__)))))
        assert Path(_root).resolve() == repo_root.resolve()
        assert (Path(_root) / "app.ico").exists()

    def test_main_src_injection_and_crash_path(self):
        """main.py 的 _SRC_DIR 注入与 crash.log 路径跟随数据目录。"""
        from pathlib import Path
        repo_root = Path(__file__).resolve().parent.parent
        src = (repo_root / "main.py").read_text(encoding="utf-8")
        assert "src" in src and "sys.path" in src
        assert (repo_root / "src" / "qwenlivetranslate").is_dir()
