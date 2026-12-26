"""静态配置：API 端点与音频参数（UI 可调项见 settings.py，此处只放协议/硬件级常量）。"""

# ============ 版本（SemVer；发布时与 git tag 对齐） ============
__version__ = "1.4.0"

# ============ API ============
API_KEY_ENV = "DASHSCOPE_API_KEY"
WS_URL = (
    "wss://dashscope.aliyuncs.com/api-ws/v1/realtime"
    "?model=qwen3.8-livetranslate-flash-realtime"
)
# 探活端点（test_connection 用；与 realtime 端点同源不同路径）
DASHSCOPE_MODELS_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1/models"

# ---- P3：Gemini 4 Live Translate（一体化，AI Studio API key 路径）----
GEMINI_API_KEY_ENV = "GEMINI_API_KEY"
GEMINI_LIVE_MODEL = "gemini-4-live-translate"
# Live API v1beta BidiGenerateContent WebSocket（AI Studio key 走 query 鉴权）
GEMINI_LIVE_WS = (
    "wss://generativelanguage.googleapis.com/ws/"
    "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
)
# 探活：列模型（AI Studio key）
GEMINI_MODELS_URL = "https://generativelanguage.googleapis.com/v1beta/models"

# ---- P3：DeepL Voice（一体化，Aure v2 会话符合条件时服务端自动启用）----
DEEPL_API_KEY_ENV = "DEEPL_AUTH_KEY"
DEEPL_VOICE_SESSION_URL = "https://api.deepl.com/v3/voice/realtime"
# 免费层 key 以 :fx 结尾，走 api-free 域
DEEPL_VOICE_SESSION_URL_FREE = "https://api-free.deepl.com/v3/voice/realtime"

# ============ 音频 ============
SAMPLE_RATE = 16000        # DashScope realtime 要求 16kHz
CHANNELS = 1
SAMPLE_WIDTH = 2           # 16-bit
CHUNK_MS = 100             # 每帧 100ms
CHUNK_SAMPLES = SAMPLE_RATE * CHUNK_MS // 1000   # 1600 samples = 3200 bytes
BYTES_PER_CHUNK = CHUNK_SAMPLES * SAMPLE_WIDTH * CHANNELS

# ============ 快捷键（keyboard 库全局热键） ============
HOTKEY_TOGGLE_CLICKTHROUGH = "ctrl+alt+space"   # 切换字幕点击穿透
HOTKEY_SWITCH_SOURCE = "ctrl+alt+s"             # 切换 麦克风 <-> 系统声音
HOTKEY_CLEAR_CAPTIONS = "ctrl+alt+backspace"   # 清空字幕条（当前+历史）
HOTKEY_TOGGLE_CAPTION = "ctrl+alt+b"           # 显示/隐藏字幕窗（会话保持）
