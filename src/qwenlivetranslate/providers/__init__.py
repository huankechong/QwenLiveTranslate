"""providers 包：多引擎抽象层（Phase 1：qwen 一体化 + 硅基流动分离式）。

build_engine(cfg, callbacks) 是 controller 的唯一工厂入口。
callbacks = (on_source, on_translation, on_status, on_error, on_disconnect)
——签名与 controller._wire_callbacks() 现状完全一致，零适配。

引擎模式（settings.engine_mode）：
- integrated（默认）：单 provider（qwen_livetranslate）端到端 WS
- separated：ASR（硅基流动 SenseVoice 批量）+ MT（openai_compat 系）自由组合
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

    key 回退顺序（R18-H1：旧版把顶层 DashScope key 无条件填给所有引擎
    且排在 env 之前——顶层存过 qwen key 时，分离式永远读不到
    SILICONFLOW_API_KEY，还把 DashScope key 发给硅基/智谱，稳定 401）：
      ① 档内 api_key
      ② 该 provider 的 env_keys（SILICONFLOW_API_KEY / ZHIPU_API_KEY …）
      ③ 仅 qwen_livetranslate 回退顶层旧 api_key（老用户平滑迁移）
    model / base_url 等非 key 字段：档内优先，缺省用 registry defaults
    （旧版不合并 defaults → 智谱/混元预设静默回落成硅基流动的
    Qwen2.5 模型，请求发错厂商——R18-H1 主诉）。"""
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
    return _apply_same_vendor_key(cfg, pid, prof)


def _apply_same_vendor_key(cfg: dict, pid: str, prof: dict) -> dict:
    """R21-M5：同厂商 MT 严格跟随 ASR 档 key（含空值）。

    在 _resolve 末尾与 _build_separated 统一调用——旧版只在 build 时
    同步，单独 _resolve(mt_pid)（测试连接/状态灯）仍读到残留旧 key。"""
    spec = registry.get(pid)
    if spec is None or spec.kind != "mt":
        return prof
    asr_pid = cfg.get("asr_provider") or "siliconflow_sensevoice"
    if pid == asr_pid:
        return prof
    asr_spec = registry.get(asr_pid)
    if asr_spec is None:
        return prof
    asr_prof = _resolve(cfg, asr_pid)
    if _same_host(asr_prof.get("base_url", ""), prof.get("base_url", "")):
        prof["api_key"] = asr_prof.get("api_key") or ""
    return prof


def _same_host(url_a: str, url_b: str) -> bool:
    """两个 base_url 是否同主机+同端口（R21 低-5：本机同 host 不同端口
    部署——127.0.0.1:8000 ASR + 127.0.0.1:11434 MT——不得误判同厂商）。"""
    import urllib.parse as _up

    def _hp(u):
        try:
            p = _up.urlsplit(u or "")
            port = p.port
        except ValueError:
            return None
        if port is None:
            port = {"https": 443, "http": 80}.get((p.scheme or "").lower())
        return ((p.hostname or "").lower(), port)
    a, b = _hp(url_a), _hp(url_b)
    return a is not None and a == b and bool(a[0])


def build_engine(cfg: dict, callbacks) -> LiveEngine:
    """按 settings 组装引擎（integrated | separated 分派）。"""
    mode = cfg.get("engine_mode", "integrated")
    if mode == "separated":
        return _build_separated(cfg, callbacks)
    pid = cfg.get("provider") or "qwen_livetranslate"
    q_cfg = _resolve(cfg, pid)
    return QwenEngine(
        cfg.get("lang", "zh"),
        *callbacks[:4],
        voice=q_cfg.get("voice") or "Tina",
        source_lang=cfg.get("source_lang", "auto"),
        api_key=q_cfg.get("api_key") or None,
        on_disconnect=callbacks[4],
        model=q_cfg.get("model") or None,
        ws_url=q_cfg.get("ws_url") or None,
    )


def _build_separated(cfg: dict, callbacks) -> SeparatedPipeline:
    from .asr.http_batch import HttpBatchAsr, BatchAsrStream

    asr_pid = cfg.get("asr_provider") or "siliconflow_sensevoice"
    mt_pid = cfg.get("mt_provider") or "siliconflow_chat"
    asr_cfg = _resolve(cfg, asr_pid)
    mt_cfg = _resolve(cfg, mt_pid)
    asr_client = HttpBatchAsr(
        api_key=asr_cfg.get("api_key") or "",
        model=asr_cfg.get("model") or "FunAudioLLM/SenseVoiceSmall",
        base_url=asr_cfg.get("base_url") or "https://api.siliconflow.cn/v1",
        language=None if cfg.get("source_lang", "auto") == "auto"
                   else cfg.get("source_lang"),
    )
    asr_stream = BatchAsrStream(
        asr_client,
        on_source=None,  # pipeline 接管
        on_status=callbacks[2],
        on_error=callbacks[3],
    )
    # MT：openai_compat 家族（预设 defaults 决定 base_url/model；档内可覆盖）
    from .mt.openai_compat import OpenAICompatTranslator
    translator = OpenAICompatTranslator(
        api_key=mt_cfg.get("api_key") or "",
        model=mt_cfg.get("model") or "Qwen/Qwen2.5-7B-Instruct",
        base_url=mt_cfg.get("base_url") or "https://api.siliconflow.cn/v1",
        prompt=mt_cfg.get("prompt") or None,
    )
    return SeparatedPipeline(
        asr_stream, translator, callbacks,
        source_lang=cfg.get("source_lang", "auto"),
        target_lang=cfg.get("lang", "zh"),
    )


__all__ = ["build_engine", "LiveEngine", "AudioSpec", "EngineCaps",
           "registry", "QwenEngine", "SeparatedPipeline"]
