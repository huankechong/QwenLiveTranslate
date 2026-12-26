"""用户设置持久化（settings.json）。

API key 说明：默认走环境变量；用户在控制台明确粘贴保存时才落盘
settings.json（仅存本机，git 已忽略该文件）。环境变量始终优先供连接使用。
"""

import json
import os
import sys
import threading
from pathlib import Path


def _writable_dir(p: Path) -> bool:
    """目录可写探测（Program Files 等 UAC 保护目录会 False）。"""
    try:
        probe = p / ".write_probe"
        probe.write_text("", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


# 数据目录探测结果缓存（G-低：此前每次 _base_dir() 调用都在盘上建/删
# 探测文件，而 record_sentence / history / vocabulary 每次落库都会走到）
_BASE_DIR_CACHE: Path | None = None
_BASE_DIR_LOCK = threading.Lock()


def _base_dir() -> Path:
    """数据目录策略（第 11 轮审计 M1：exe 装进 Program Files 时写盘静默失败）。

    优先 exe 旁/脚本旁（绿色便携，历史行为）；目录只读时回退
    %APPDATA%\\QwenLiveTranslate（一次性迁移旧 settings.json，
    用户零感知）。crash.log / translation_history.db 同目录受益。
    结果进程内缓存（目录归属不会在运行中变化；G-低：消除每次探测写盘）。
    """
    global _BASE_DIR_CACHE
    if _BASE_DIR_CACHE is not None:
        return _BASE_DIR_CACHE
    with _BASE_DIR_LOCK:
        if _BASE_DIR_CACHE is not None:
            return _BASE_DIR_CACHE
        _BASE_DIR_CACHE = _detect_base_dir()
        return _BASE_DIR_CACHE


def _reset_base_dir_cache() -> None:
    """测试/特殊场景手动失效缓存。"""
    global _BASE_DIR_CACHE
    with _BASE_DIR_LOCK:
        _BASE_DIR_CACHE = None


def _detect_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        base = Path(sys.executable).parent
    else:
        base = Path(__file__).resolve().parent.parent.parent
    if _writable_dir(base):
        return base
    # 只读回退：APPDATA（连 APPDATA 都不可写时退回原目录，save 的
    # except 兜底——极端情况设置不持久但不崩）
    fallback = Path(os.environ.get("APPDATA", str(base))) / "QwenLiveTranslate"
    try:
        fallback.mkdir(parents=True, exist_ok=True)
    except OSError:
        return base
    if not _writable_dir(fallback):
        return base
    # 一次性迁移旧配置（存在且目标缺才搬）
    old = base / "settings.json"
    new = fallback / "settings.json"
    try:
        if old.exists() and not new.exists():
            import shutil
            shutil.copy2(old, new)
    except OSError:
        pass
    return fallback


SETTINGS_PATH = _base_dir() / "settings.json"

# 读-改-写序列互斥（第 8 轮审计 M2：UI 线程 update 与重连/worker 线程
# resolve 交错时有丢失更新窗口；load/save 各自原子但序列不互斥）
_RW_LOCK = threading.RLock()  # R18-M5：可重入（load 也持锁，mutate 内再调 load）

DEFAULTS = {
    "source": "mic",            # mic | loopback
    "source_lang": "auto",      # 源语言：auto=自动识别，或语种代码
    "lang": "zh",               # 目标语种代码（默认中文）
    "api_key": "",              # DashScope key（用户明确要求可存此处；env 变量优先）
    "font_scale": 1.0,          # 字号缩放 0.7~2.0
    "bg_opacity": 0.9,          # 字幕背景不透明度 0.4~1.0
    "width": 820,               # 字幕窗宽度 600~1400
    "show_original": True,      # 显示原文块
    "theme": "dark",            # 界面主题 dark | light（字幕窗恒深色）
    # show_speaker 已移除（2026-09-20）：qwen3.8 不下发说话人字段，功能从未生效
    "max_lines": 8,             # 连续速录：原文+译文合计最大行数 4~12
    "display_sentences": 4,     # （已弃用 UI，保留兼容）每块保留句数上限
    "height": None,             # 字幕窗用户高度（None=按字号行数自适应；拖拽后生效）
    "show_latency": False,      # 在字幕窗显示每句延迟（ms）
    "win_x": None,              # 字幕窗上次位置（None=默认右下角）
    "win_y": None,
    # ---- 多引擎（Phase 0 预留；P4 起分离式全自定义三协议）----
    "engine_mode": "integrated",        # integrated=一体化 | separated=分离式组合
    "provider": "qwen_livetranslate",   # integrated 模式的引擎 id
    "asr_provider": "custom_openai_asr",  # separated 模式：ASR 引擎 id
    "mt_provider": "custom_openai",       # separated 模式：翻译引擎 id
    "provider_configs": {},        # 每引擎多套配置档 {engine_id: [profile,...]}
    # ---- 生词本（P2+） ----
    "vocab_freq_cutoff": 5000,      # B 方案高频过滤档位：词频表前 N 不收（0=关闭）
    "provider_indices": {},        # 每引擎当前用第几档 {engine_id: int}
    # ---- 控制台折叠分组记忆（P5：True=收起，首次默认仅引擎卡展开）----
    "ui_collapsed": {
        "engine": False,
        "apikey": True,
        "appearance": True,
    },
}

# P4：老预设 id → (新自定义 id, 原默认 base_url, 原默认 model)
_LEGACY_ASR_PRESETS = {
    "siliconflow_sensevoice": (
        "custom_openai_asr",
        "https://api.siliconflow.cn/v1",
        "FunAudioLLM/SenseVoiceSmall",
    ),
}

_LEGACY_MT_PRESETS = {
    "siliconflow_chat": (
        "custom_openai",
        "https://api.siliconflow.cn/v1",
        "Qwen/Qwen2.5-7B-Instruct",
    ),
    "siliconflow_hunyuan_mt": (
        "custom_openai",
        "https://api.siliconflow.cn/v1",
        "tencent/Hunyuan-MT-7B",
    ),
    "bigmodel_glm4flash": (
        "custom_openai",
        "https://open.bigmodel.cn/api/paas/v4",
        "glm-4.7-flash",
    ),
}

# 控制台语言选项（代码 -> 中文名）
LANGUAGES = {
    "de": "德语",
    "en": "英语",
    "zh": "中文",
    "ja": "日语",
    "fr": "法语",
    "es": "西班牙语",
    "ru": "俄语",
}

# 源语言选项 = 自动识别 + 上述全部
SOURCE_LANGUAGES = {"auto": "自动识别", **LANGUAGES}


# 数值字段合法区间（R18-M5：旧版只验类型不验范围/NaN——手改坏的
# font_scale=NaN 会在 int() 处崩、bg_opacity=5 让背景全不透明）
_RANGES = {
    "font_scale": (0.7, 2.0),
    "bg_opacity": (0.4, 1.0),
    "width": (500, 1600),
    "max_lines": (4, 12),
    "display_sentences": (1, 10),
    "vocab_freq_cutoff": (0, 50000),
}


def _clean_float(v, lo: float, hi: float, default: float) -> float:
    import math
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return default
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(f):
        return default
    return max(lo, min(hi, f))


def _clean_int(v, lo: int, hi: int, default: int) -> int:
    import math
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return default
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(f):
        return default
    return max(lo, min(hi, int(f)))


def _clean_provider_configs(v) -> dict:
    """嵌套清洗：{pid: [profile_dict, ...]}；丢弃非 dict 档/非 list 值。"""
    out: dict = {}
    if not isinstance(v, dict):
        return out
    for pid, profs in v.items():
        if not isinstance(pid, str) or not isinstance(profs, list):
            continue
        cleaned = []
        for p in profs:
            if isinstance(p, dict):
                prof = {}
                for k, val in p.items():
                    if not isinstance(k, str):
                        continue
                    # R20-M7：已知字符串字段强制 str（旧版放行 int/bool，
                    # api_key:12345 会让 setText/.strip() 在启动即崩）
                    if k in ("api_key", "base_url", "model", "ws_url",
                             "voice", "prompt", "language"):
                        if not isinstance(val, str):
                            continue
                    if isinstance(val, float):
                        # R19-H3：NaN/Inf 会让 save() 的 allow_nan=False 抛
                        # ValueError，此后所有设置写入静默失败
                        import math
                        if not math.isfinite(val):
                            continue
                    if isinstance(val, (str, int, float, bool)):
                        prof[k] = val
                cleaned.append(prof)
            else:
                cleaned.append({})  # 占位保住档位序号（下标对齐 provider_indices）
        if cleaned:
            out[pid] = cleaned
    return out


def _clean_provider_indices(v) -> dict:
    out: dict = {}
    if not isinstance(v, dict):
        return out
    for pid, idx in v.items():
        if not isinstance(pid, str):
            continue
        try:
            if isinstance(idx, bool):
                raise ValueError
            out[pid] = max(0, int(idx))
        except (TypeError, ValueError, OverflowError):
            continue
    return out


def _clean_ui_collapsed(v) -> dict:
    """P5：控制台折叠状态校验——缺键/非 bool/非 dict 一律回退 DEFAULTS。"""
    out = dict(DEFAULTS["ui_collapsed"])
    if not isinstance(v, dict):
        return out
    for key in out:
        val = v.get(key)
        if isinstance(val, bool):
            out[key] = val
    return out


def _coerce(k, v):
    """字段类型 + 范围校验（R18-M5：旧版只验顶层类型、无范围/NaN/嵌套清洗）。

    规则：类型不符或越界/NaN → 回退 DEFAULTS[k]（数值越界夹紧到区间边界）；
    provider_configs / provider_indices 做嵌套元素清洗。"""
    d = DEFAULTS[k]
    if k in ("height", "win_x", "win_y"):
        # None 或有限数；坐标允许负数（副屏在主屏左/上方）
        if v is None:
            return None
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return None
        try:
            f = float(v)
        except (TypeError, ValueError, OverflowError):
            return None
        import math
        if not math.isfinite(f):
            return None
        iv = int(f)
        return max(0, min(8000, iv)) if k == "height" else max(-20000, min(20000, iv))
    if k == "provider_configs":
        return _clean_provider_configs(v)
    if k == "provider_indices":
        return _clean_provider_indices(v)
    if k == "ui_collapsed":
        return _clean_ui_collapsed(v)
    if isinstance(d, bool):
        if isinstance(v, bool):
            return v
        if isinstance(v, (int, float)) and v in (0, 1):
            return bool(v)
        return bool(d)
    if k in _RANGES:
        lo, hi = _RANGES[k]
        if isinstance(d, int):
            return _clean_int(v, int(lo), int(hi), int(d))
        return _clean_float(v, float(lo), float(hi), float(d))
    if isinstance(d, int):
        return _clean_int(v, -10**9, 10**9, d)
    if isinstance(d, float):
        return _clean_float(v, -1e12, 1e12, d)
    if isinstance(d, str):
        return v if isinstance(v, str) else d
    if isinstance(d, dict):
        return v if isinstance(v, dict) else dict(d)
    return v


def _clamp_idx(raw_idx, n: int) -> int:
    if n <= 0:
        return 0
    try:
        idx = int(raw_idx or 0)
    except (TypeError, ValueError):
        idx = 0
    return max(0, min(idx, n - 1))


def _fill_profile_defaults(prof: dict, base_url: str, model: str) -> bool:
    """仅在字段缺失或空白时填入旧预设默认值，绝不覆盖用户已有值。"""
    changed = False
    if not (prof.get("base_url") or "").strip():
        prof["base_url"] = base_url
        changed = True
    if not (prof.get("model") or "").strip():
        prof["model"] = model
        changed = True
    return changed


def _migrate_preset_group(
    data: dict,
    field: str,
    mapping: dict[str, tuple[str, str, str]],
) -> tuple[bool, str, bool]:
    """迁移一组旧预设（ASR 或 MT）到对应新自定义 id。

    返回 (changed, active_migrated_key, active_had_profile)。
    """
    cfgs = data.setdefault("provider_configs", {})
    indices = data.setdefault("provider_indices", {})
    old_active = data.get(field) or ""
    had_active_profile = old_active in cfgs
    changed = False
    active_key = ""

    # 先处理当前选中的旧预设，确保 provider_indices 指向迁入后的原生效档
    ordered_ids = [old_active] if old_active in mapping else []
    ordered_ids.extend(k for k in mapping if k != old_active)

    for old_id in ordered_ids:
        new_id, def_url, def_model = mapping[old_id]
        is_active = (old_active == old_id)
        if old_id in cfgs:
            old_profs = cfgs.pop(old_id)
            old_idx = _clamp_idx(indices.pop(old_id, 0), len(old_profs))
            migrated: list[dict] = []
            for p in old_profs:
                prof = dict(p) if isinstance(p, dict) else {}
                _fill_profile_defaults(prof, def_url, def_model)
                migrated.append(prof)
            if is_active and migrated:
                active_key = (migrated[old_idx].get("api_key") or "").strip()
            if new_id not in cfgs or not cfgs[new_id]:
                cfgs[new_id] = migrated
                indices[new_id] = old_idx
            else:
                base_len = len(cfgs[new_id])
                cfgs[new_id].extend(migrated)
                if is_active:
                    indices[new_id] = base_len + old_idx
            changed = True
        if is_active:
            data[field] = new_id
            profs = cfgs.get(new_id)
            if not isinstance(profs, list) or not profs:
                profs = [{}]
                cfgs[new_id] = profs
            idx = _clamp_idx(indices.get(new_id, 0), len(profs))
            prof = profs[idx] if isinstance(profs[idx], dict) else {}
            profs[idx] = prof
            _fill_profile_defaults(prof, def_url, def_model)
            indices.setdefault(new_id, idx)
            if not active_key:
                active_key = (prof.get("api_key") or "").strip()
            changed = True
        if old_id in indices:
            indices.pop(old_id, None)
            changed = True
    return changed, active_key, had_active_profile


def migrate_legacy(data: dict) -> bool:
    """P4：一次性幂等迁移旧预设 id 与配置档。

    返回 True 表示发生了旧预设迁移（调用方应写回磁盘）；空串默认仅做内存归一。
    """
    old_asr = data.get("asr_provider") or ""
    old_mt = data.get("mt_provider") or ""
    asr_changed, asr_key, _ = _migrate_preset_group(
        data, "asr_provider", _LEGACY_ASR_PRESETS)
    mt_changed, _, mt_had_profile = _migrate_preset_group(
        data, "mt_provider", _LEGACY_MT_PRESETS)
    changed = asr_changed or mt_changed

    # 若旧配置同用硅基流动且仅 ASR 档存了 key（MT 无独立档，依赖旧版同域同步），
    # 迁移时一次性拷给 MT 档以保持升级后开箱可用；此后两档彻底独立、不再联动。
    if (old_asr == "siliconflow_sensevoice"
            and old_mt in ("siliconflow_chat", "siliconflow_hunyuan_mt")
            and not mt_had_profile
            and asr_key):
        cfgs = data.get("provider_configs") or {}
        profs = cfgs.get("custom_openai") or []
        if profs:
            idx = _clamp_idx((data.get("provider_indices") or {}).get("custom_openai", 0), len(profs))
            prof = profs[idx]
            if (isinstance(prof, dict)
                    and not (prof.get("api_key") or "").strip()
                    and (prof.get("base_url") or "").rstrip("/") == "https://api.siliconflow.cn/v1"):
                prof["api_key"] = asr_key
                changed = True

    if not data.get("asr_provider"):
        data["asr_provider"] = DEFAULTS["asr_provider"]
    if not data.get("mt_provider"):
        data["mt_provider"] = DEFAULTS["mt_provider"]
    return changed


def load() -> dict:
    # R18-M5：读也在 _RW_LOCK（RLock 可重入，供 mutate/update 内部调用）
    with _RW_LOCK:
        # R21-H2：深拷贝——旧版 dict(DEFAULTS) 浅拷贝让返回值的嵌套 dict
        # 与全局 DEFAULTS 共享引用，mutate/UI 就地写直接脏化全局默认，
        # 文件缺失回退默认时泄漏旧数据（跨配置/跨测试污染）
        import copy
        data = copy.deepcopy(DEFAULTS)
        migrated = False
        try:
            if SETTINGS_PATH.exists():
                with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
                    user = json.load(f)
                if not isinstance(user, dict):
                    return data
                for k in DEFAULTS:
                    if k in user:
                        data[k] = _coerce(k, user[k])
                migrated = migrate_legacy(data)
        except Exception:  # noqa: BLE001
            pass
        if migrated:
            _save_locked(data)
        return data


def save(data: dict):
    """原子写盘：先写临时文件再 os.replace——直接 open("w") 会在写入
    瞬间截断原文件，崩溃/断电时 settings.json 变空文件，全部设置丢失
    （第 7 轮审计 H1）。R18-M5：PermissionError 短退避重试 3 次。
    R21 低-5：单独调用也持 _RW_LOCK（RLock 可重入，update/mutate 内调不炸）。"""
    with _RW_LOCK:
        _save_locked(data)


def _save_locked(data: dict):
    import os
    import tempfile
    import time as _time
    try:
        payload = {k: data.get(k) for k in DEFAULTS}
        fd, tmp = tempfile.mkstemp(
            dir=str(SETTINGS_PATH.parent), suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2,
                          allow_nan=False)
            for attempt in range(3):
                try:
                    os.replace(tmp, SETTINGS_PATH)  # 原子替换，无截断窗口
                    break
                except PermissionError:
                    if attempt == 2:
                        raise
                    _time.sleep(0.02 * (attempt + 1))
            # R21-H3：invalidate_freq_cache 移到 update/mutate 释放 _RW_LOCK
            # 之后触发——save 在锁内回调 vocabulary 会与其 _FREQ_LOCK 形成
            # AB-BA 锁序反转死锁（_freq_cutoff 持 _FREQ_LOCK 调 st.load）
        except Exception:  # noqa: BLE001
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except Exception as e:  # noqa: BLE001
        # R19-H3：旧版完全静默——配置档混入 NaN 等非法值时，之后所有设置
        # 改动都无声丢失。至少留一行 stderr 痕迹（不打断 UI）
        try:
            import sys as _sys
            print(f"[settings] WARNING: save failed: {e!r}", file=_sys.stderr)
        except Exception:  # noqa: BLE001
            pass


def _notify_settings_saved() -> None:
    """落盘后通知（R21-H3：必须在释放 _RW_LOCK 后调用，防 AB-BA 死锁）。"""
    try:
        import sys as _sys
        _v = _sys.modules.get("qwenlivetranslate.vocabulary")
        if _v is not None and hasattr(_v, "invalidate_freq_cache"):
            _v.invalidate_freq_cache()
    except Exception:  # noqa: BLE001
        pass


def update(**kwargs) -> dict:
    """单键/多键更新（整份快照写回；只允许顶层 DEFAULTS 键）。"""
    with _RW_LOCK:
        data = load()
        for k, v in kwargs.items():
            if k in DEFAULTS:
                data[k] = _coerce(k, v)   # R21 低-5：入参也过类型/范围校验
        save(data)
    _notify_settings_saved()
    return data


def mutate(fn) -> tuple[dict, bool]:
    """持锁的读-改-写（G-审计 H4）：fn(data) 就地修改，返回 bool 表示
    是否真的有变化。返回 (新数据, 是否变化)。

    与 update(**) 的区别：嵌套结构（provider_configs / provider_indices）
    可以局部改字段而不是整包覆盖，且整个读改写在同一把 _RW_LOCK 内
    完成——UI 线程与重连/采集线程交错时不会把对方的改动回滚。"""
    with _RW_LOCK:
        data = load()
        changed = bool(fn(data))
        if changed:
            save(data)
    if changed:
        _notify_settings_saved()   # R21-H3：锁外通知
    return data, changed


def resolve_provider_cfg(pid: str) -> dict:
    """取引擎 pid 的生效配置档（三级回退，向后兼容）：

    ① provider_configs[pid][provider_indices[pid]]  —— 新多档结构
    ② 顶层旧 api_key（qwen 专属回退，老用户零感知升级）
    ③ 空档 → 引擎层自会回退环境变量（DASHSCOPE_API_KEY 等）
    """
    with _RW_LOCK:
        return _resolve_provider_cfg_unlocked(pid)


def _resolve_provider_cfg_unlocked(pid: str) -> dict:
    """只取【档】本身（不做顶层 key 预填）。

    R19-H2：旧版对 qwen 会把顶层 api_key 提前塞进 prof["api_key"]，导致
    providers._resolve 的 env_keys 永远轮不到（档内已非空）。第三级回退
    统一由 providers._resolve 在 env_keys 之后做。"""
    data = load()
    profiles = (data.get("provider_configs") or {}).get(pid) or []
    if profiles:
        idx = (data.get("provider_indices") or {}).get(pid, 0)
        try:
            idx = int(idx or 0)
        except (TypeError, ValueError):
            idx = 0
        idx = max(0, min(idx, len(profiles) - 1))
        prof = profiles[idx]
        return dict(prof) if isinstance(prof, dict) else {}
    return {}
