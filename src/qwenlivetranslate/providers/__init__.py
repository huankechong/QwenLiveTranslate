"""providers 包：多引擎抽象层（P4：一体化三引擎 + 分离式全自定义三协议）。

build_engine(cfg, callbacks) 是 controller 的唯一工厂入口。
callbacks = (on_source, on_translation, on_status, on_error, on_disconnect)
——签名与 controller._wire_callbacks() 现状完全一致，零适配。

引擎模式（settings.engine_mode）：
- integrated（默认）：单 provider（qwen / gemini_live_translate / deepl_voice）
- separated：自定义 ASR（OpenAI/Gemini 兼容）+ 自定义 MT（OpenAI/Anthropic/Gemini 兼容）
  自由组合；端点/模型/Key 彻底独立、无预设默认、无环境变量回退
"""

from __future__ import annotations

from .base import AudioSpec, EngineCaps, LiveEngine
from . import registry
from .qwen_livetranslate import QwenEngine
from .pipeline import SeparatedPipeline


def _stored_profile(cfg: dict, pid: str) -> dict:
    """取 pid 的已存配置档（不合并 defaults）。

    优先用调用方传入 cfg 内联的 provider_configs/provider_indices
    （R18-H1：旧版无条件读盘 st.resolve_provider_cfg，忽略调用方刚
    改过还没落盘的快照）；cfg 未带（测试/脚本常只传零散字段）才回退
    读 settings。"""
    if "provider_configs" in cfg and isinstance(cfg.get("provider_configs"), dict):
        # R19-H2：调用方显式带了 provider_configs（哪怕 {}）就以它为准——
        # 旧版 `if cfgs:` 在空 dict（新用户/纯 qwen 常态）时悄悄读盘，
        # 把本机旧档/旧顶层 key 灌进来，调用方的覆盖/清空被吞，且结果随
        # 无关引擎是否存在而反转
        cfgs = cfg["provider_configs"]
        profs = cfgs.get(pid)
        if isinstance(profs, list) and profs:
            idx = (cfg.get("provider_indices") or {}).get(pid, 0)
            try:
                idx = int(idx or 0)
            except (TypeError, ValueError):
                idx = 0
            idx = max(0, min(idx, len(profs) - 1))
            p = profs[idx]
            return dict(p) if isinstance(p, dict) else {}
        return {}
    try:
        from .. import settings as st
        prof = st.resolve_provider_cfg(pid)
        return dict(prof) if isinstance(prof, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _resolve(cfg: dict, pid: str) -> dict:
    """取引擎生效配置：registry defaults 打底 → 档内字段覆盖 → key 回退链。

    key 回退顺序（R18-H1；P4 移除分离式预设与同域跟随）：
      ① 档内 api_key
      ② 该 provider 的 env_keys（仅一体化引擎有 env_keys）
      ③ 仅 qwen_livetranslate 回退顶层旧 api_key（老用户平滑迁移）
    model / base_url 等非 key 字段：档内优先，缺省用 registry defaults
    （分离式自定义项 defaults={}，无回退；纯空白不覆盖 defaults）。"""
    import os

    spec = registry.get(pid)
    prof: dict = dict(spec.defaults or {}) if spec else {}
    stored = _stored_profile(cfg, pid)
    for k, v in stored.items():
        if v is None or v == "":
            continue
        if isinstance(v, str) and not v.strip():
            continue  # R19：纯空白 model/base_url 不覆盖 defaults
        prof[k] = v.strip() if isinstance(v, str) else v
    if not (prof.get("api_key") or "").strip():
        key = ""
        for env_name in (spec.env_keys if spec else ()):
            key = os.environ.get(env_name, "").strip()
            if key:
                break
        if key:
            prof["api_key"] = key
    if not (prof.get("api_key") or "").strip() and pid == "qwen_livetranslate":
        prof["api_key"] = (cfg.get("api_key") or "").strip()
    prof.setdefault("api_key", "")
    return prof


def build_engine(cfg: dict, callbacks) -> LiveEngine:
    """按 settings 组装引擎（integrated | separated 分派）。

    P3：一体化支持多引擎（qwen / gemini_live_translate / deepl_voice），
    按 provider id 分派到对应 LiveEngine 包装。"""
    mode = cfg.get("engine_mode", "integrated")
    if mode == "separated":
        return _build_separated(cfg, callbacks)
    pid = cfg.get("provider") or "qwen_livetranslate"
    prof = _resolve(cfg, pid)
    common = dict(
        source_lang=cfg.get("source_lang", "auto"),
        api_key=prof.get("api_key") or None,
        on_disconnect=callbacks[4],
    )
    if pid == "gemini_live_translate":
        from .gemini_live import GeminiLiveEngine
        return GeminiLiveEngine(
            cfg.get("lang", "zh"), *callbacks[:4],
            model=prof.get("model") or None,
            ws_url=prof.get("ws_url") or None, **common)
    if pid == "deepl_voice":
        from .deepl_voice import DeepLVoiceEngine
        return DeepLVoiceEngine(
            cfg.get("lang", "zh"), *callbacks[:4],
            session_url=prof.get("session_url") or None, **common)
    # 默认 qwen 一体化
    return QwenEngine(
        cfg.get("lang", "zh"),
        *callbacks[:4],
        voice=prof.get("voice") or "Tina",
        model=prof.get("model") or None,
        ws_url=prof.get("ws_url") or None,
        **common,
    )


def _build_separated(cfg: dict, callbacks) -> SeparatedPipeline:
    from .asr.gemini_batch import GeminiBatchAsr
    from .asr.http_batch import BatchAsrStream, HttpBatchAsr
    from .mt.anthropic_compat import AnthropicCompatTranslator
    from .mt.gemini_compat import GeminiCompatTranslator
    from .mt.openai_compat import OpenAICompatTranslator

    asr_pid = cfg.get("asr_provider") or "custom_openai_asr"
    mt_pid = cfg.get("mt_provider") or "custom_openai"
    asr_cfg = _resolve(cfg, asr_pid)
    mt_cfg = _resolve(cfg, mt_pid)
    lang = None if cfg.get("source_lang", "auto") == "auto" else cfg.get("source_lang")

    # P4：分离式 ASR 全部自定义（无预设默认，端点/模型/Key 由用户档提供）
    asr_cls = GeminiBatchAsr if asr_pid == "custom_gemini_asr" else HttpBatchAsr
    asr_client = asr_cls(
        api_key=asr_cfg.get("api_key") or "",
        model=asr_cfg.get("model") or "",
        base_url=asr_cfg.get("base_url") or "",
        language=lang,
    )
    asr_stream = BatchAsrStream(
        asr_client,
        on_source=None,  # pipeline 接管
        on_status=callbacks[2],
        on_error=callbacks[3],
    )

    # P4：分离式 MT 三协议独立（无预设默认，端点/模型/Key 由用户档提供）
    mt_kw = dict(
        api_key=mt_cfg.get("api_key") or "",
        model=mt_cfg.get("model") or "",
        base_url=mt_cfg.get("base_url") or "",
        prompt=mt_cfg.get("prompt") or None,
    )
    if mt_pid == "custom_anthropic":
        translator = AnthropicCompatTranslator(**mt_kw)
    elif mt_pid == "custom_gemini":
        translator = GeminiCompatTranslator(**mt_kw)
    else:
        translator = OpenAICompatTranslator(**mt_kw)
    return SeparatedPipeline(
        asr_stream, translator, callbacks,
        source_lang=cfg.get("source_lang", "auto"),
        target_lang=cfg.get("lang", "zh"),
    )


__all__ = ["build_engine", "LiveEngine", "AudioSpec", "EngineCaps",
           "registry", "QwenEngine", "SeparatedPipeline"]
