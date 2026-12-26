"""Provider 注册表：显式注册（非反射/非扫描），可 grep、PyInstaller 友好。

借鉴 LiveCaptionsTranslator 的"字典注册表 + 立即生效查表"，摒弃其命名
约定反射发现（类型安全差、打包易漏）。Phase 0 仅注册 qwen 一家。
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ProviderSpec:
    kind: str          # "integrated" | "asr" | "mt"（Phase 1+ 扩展后两类）
    id: str            # 注册表 id（settings 引用它）
    display_name: str  # UI/历史显示名
    defaults: dict = field(default_factory=dict)   # 配置档缺省字段
    env_keys: tuple = ()                             # key 回退环境变量


_REGISTRY: dict[str, ProviderSpec] = {}


def register(spec: ProviderSpec) -> ProviderSpec:
    if spec.id in _REGISTRY:
        raise ValueError(f"duplicate provider id: {spec.id}")
    _REGISTRY[spec.id] = spec
    return spec


def get(pid: str) -> ProviderSpec | None:
    return _REGISTRY.get(pid)


def iter_by_kind(kind: str) -> list[ProviderSpec]:
    return [s for s in _REGISTRY.values() if s.kind == kind]


# ---- qwen 一体化 ----
register(ProviderSpec(
    kind="integrated",
    id="qwen_livetranslate",
    display_name="Qwen3.8 同传（一体化）",
    env_keys=("DASHSCOPE_API_KEY",),
))

# ---- P3：Gemini 4 Live Translate 一体化（AI Studio key）----
register(ProviderSpec(
    kind="integrated",
    id="gemini_live_translate",
    display_name="Gemini 4 Live 同传（一体化）",
    defaults={"model": "gemini-4-live-translate"},
    env_keys=("GEMINI_API_KEY",),
))

# ---- P3：DeepL Voice 一体化（Aure v2 自动启用）----
register(ProviderSpec(
    kind="integrated",
    id="deepl_voice",
    display_name="DeepL Voice 同传（Aure v2）",
    env_keys=("DEEPL_AUTH_KEY",),
))

# ---- P4：分离式 ASR（全部自定义，无预设/无默认值/无环境变量回退）----
register(ProviderSpec(
    kind="asr",
    id="custom_openai_asr",
    display_name="自定义（OpenAI 兼容）",
    defaults={},
    env_keys=(),
))
register(ProviderSpec(
    kind="asr",
    id="custom_gemini_asr",
    display_name="自定义（Gemini 兼容）",
    defaults={},
    env_keys=(),
))

# ---- P4：分离式翻译（全部自定义，三协议兼容，无预设/无默认值/无环境变量回退）----
register(ProviderSpec(
    kind="mt",
    id="custom_openai",
    display_name="自定义（OpenAI 兼容）",
    defaults={},
    env_keys=(),
))
register(ProviderSpec(
    kind="mt",
    id="custom_anthropic",
    display_name="自定义（Anthropic 兼容）",
    defaults={},
    env_keys=(),
))
register(ProviderSpec(
    kind="mt",
    id="custom_gemini",
    display_name="自定义（Gemini 兼容）",
    defaults={},
    env_keys=(),
))
