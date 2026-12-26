# Qwen LiveTranslate

**English** | [简体中文](./README.md)

---

[![License: MIT](https://img.shields.io/badge/License-MIT-14B8A6.svg)](./LICENSE)
[![Platform: Windows](https://img.shields.io/badge/Platform-Windows%2010%2F11-0EA5E9.svg)]()
[![Python: 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)]()
[![Engines: Qwen / Gemini / DeepL / Custom](https://img.shields.io/badge/Engines-Qwen%20%7C%20Gemini%20%7C%20DeepL%20%7C%20Custom-6E56CF.svg)]()
[![CI](https://github.com/huankechong/QwenLiveTranslate/actions/workflows/ci.yml/badge.svg)](../../actions/workflows/ci.yml)

A real-time bilingual caption tool rendered as a **graphical console + always-on-top translucent overlay** showing source text and translation side by side — supporting both microphone and system-audio capture, continuous paragraph-style captions, dark/light themes, and live appearance tuning. The default engine is **Qwen3.8-LiveTranslate-Flash-Realtime** (Alibaba DashScope WebSocket API); since v1.4.0 you can switch to **Gemini 4 Live / DeepL Voice (Aure v2)** integrated engines, or a **fully-custom separated pipeline** (OpenAI / Anthropic / Gemini-compatible protocols — bring your own endpoint+model+key, works with DeepSeek/Ollama/vLLM/proxy gateways and more).

> Typical uses: real-time bilingual subtitles for foreign-language videos/meetings, classroom interpretation aid, or as an OBS/streaming caption bar. Windows only (system-audio capture relies on WASAPI loopback).
>
> v1.4.0: three integrated engines (Qwen / Gemini 4 Live / DeepL Voice Aure v2) + fully-custom separated protocols (OpenAI / Anthropic / Gemini-compatible, legacy configs auto-migrate) + collapsible console cards (all-collapsed ~392px, expand state persisted). 314 automated tests; earlier releases hardened through five independent code-audit rounds.

**Dark / Light themes:**

| ![Dark theme](assets/screenshot-dark-v2.png) | ![Light theme](assets/screenshot-light-v2.png) |
|:---:|:---:|
| Dark (default) | Light |



## Features

| Capability | Details |
|---|---|
| **Dual themes** | One-click sun/moon toggle in the title bar (preference remembered): teal→sky accent gradient (#14B8A6→#0EA5E9) with a cool neutral palette; overlay stays dark for readability over video |
| Console | Source (mic / system audio), source language (auto / de / en / zh / ja / fr / es / ru) & target language, one-click start/stop with live status |
| Key management | Paste keys in the console (masked input, stored locally in settings.json). Integrated per selected engine (falls back to env vars): Qwen `DASHSCOPE_API_KEY` / Gemini `GEMINI_API_KEY` / DeepL `DEEPL_AUTH_KEY` (Gemini/DeepL use the "Engine Key" field on the engine card). Separated (P4): fully custom protocols with **no presets, no env fallback, and no key syncing** — both ASR (endpoint/model/key) and MT (endpoint/model/key) must be filled independently |
| Caption cleanup | **🗑 Clear captions** button / `Ctrl+Alt+Backspace` clears current + history lines |
| **Self-healing connection** | Auto-reconnects on unexpected disconnect (backoff 5s/15s/45s, 3 attempts); captions preserved; multi-screen aware |
| Real-time interpretation | Speech → source transcript (ASR) → translation, streamed bilingually |
| Floating captions | Translucent rounded always-on-top window; draggable; fade in/out transitions; incremental streaming writes (flicker-free); click-through toggle via `Ctrl+Alt+Space` |
| **Edge resize** | Drag left/right edges for width, bottom/corner for height (persisted on release; double-click restores auto height) |
| Appearance tuning | Font scale 0.7~2.0× / opacity / line-count sliders live-adjusting (values shown instantly); show-original & latency toggles |
| Caption trimming | `display_sentences` slider (1–10): sentences merged into paragraphs (CJK seamless, smart Latin spacing), oldest trimmed beyond the limit |
| Multi-engine | Engine card in console: **integrated, pick one of three** — Qwen (default) / **Gemini 4 Live Translate** (AI Studio key) / **DeepL Voice** (Aure v2: auto-enabled when source language is manually selected); or **separated fully-custom pipeline** (2 ASR protocols: custom OpenAI-compatible / custom Gemini-compatible; 3 MT protocols: custom OpenAI-compatible / custom Anthropic-compatible / custom Gemini-compatible; independent endpoint/model/key on both sides, works with DeepSeek/SiliconFlow/Zhipu/Ollama/vLLM; legacy SiliconFlow/Zhipu configs auto-migrate once on load); one-click connection test, hot-switch while running |
| Vocabulary notebook | Auto-captures new words at sentence end (smart noise filter: top-5000 frequency words skipped, 75% noise removed in real classroom test); frequency ranking = review priority; one-click Anki TSV export (word + source sentence + translation) |
| History | SQLite per final sentence; double-click row to copy; one-click Excel (.xlsx, real datetime cells & styled) or CSV export (UTF-8-BOM) |
| Window memory | Caption position & size restored across launches |
| Latency badge | Optional per-sentence latency display (toggle in console; overlay top-left) |
| Dual sources | Microphone & system audio (WASAPI loopback) with 16 kHz resampling |
| Collapsible cards | Engine / API Key / Appearance cards collapse via clickable header (arrow + live config summary); expand state persisted across restarts; all-collapsed ~392px, separated engine-expanded 769px fits on screen |
| Settings persistence | settings.json next to the exe (whitelisted keys; auto-reconnect on changes) |
| Hotkeys | See table below |

## 1. Get an API Key (per selected engine)

**Qwen (default, paid & rate-limited)**:
1. Open https://bailian.console.aliyun.com/ (Alibaba Cloud Bailian, a.k.a. DashScope)
2. Sign up / log in → **API-KEY** → **Create** → copy the `sk-` key
3. The model is billed per call; rate limits: RPM 10 / TPM 100K

**Other engines**: get a Gemini key at [AI Studio](https://aistudio.google.com/apikey) (`GEMINI_API_KEY`); a DeepL key from your DeepL account API page (`DEEPL_AUTH_KEY`, `:fx` suffix = free tier); for the custom separated pipeline use any provider's key (OpenAI / Anthropic / Gemini / DeepSeek / SiliconFlow / local services) and paste it into the engine card fields.

## 2. Requirements

| Requirement | Detail |
|---|---|
| OS | Windows 10/11 (system audio uses WASAPI loopback) |
| Python | 3.10+ (not needed for the exe) |
| Network | Access to the selected provider: `dashscope.aliyuncs.com` (Qwen) / `generativelanguage.googleapis.com` (Gemini) / `api.deepl.com` (DeepL) / your configured OpenAI-, Anthropic-, or Gemini-compatible endpoints (separated) |

```powershell
pip install -r requirements.txt
```

## 3. Run

### Option A: exe (recommended)
Download `QwenLiveTranslate.exe` from [Releases](../../releases) (single file, no Python needed).
- Prerequisite: `DASHSCOPE_API_KEY` set via `setx` (user-level is fine)
- First launch is a few seconds slower (self-extracting); settings.json lives next to the exe
- To move machines: copy the exe + set the key on the new machine

### Option B: Python script
Double-click `start.bat`, or run `python main.py`.

### Build the exe from source
```powershell
pip install pyinstaller
pyinstaller --noconfirm --clean --onefile --windowed --name QwenLiveTranslate --add-data "config.py;." --add-data "theme.py;." --add-data "app.ico;." --add-data "freq_words.txt;." --icon app.ico main.py
```

---

After launch:
1. Pick the audio source: `🎤 Microphone` / `🔊 System audio`
2. Pick the target language (de/en/zh/ja/fr/es/ru)
3. Click **Start** → the caption overlay appears (key can also be pasted into the console's API Key field instead of setx)
4. Tune appearance live: font scale / opacity / line sliders, show-original & latency toggles, click-through button (resize by dragging overlay edges)
5. Closing the console window exits everything

## 4. Tips & Hotkeys

**Global hotkeys (available while running):**

| Hotkey | Action |
|---|---|
| `Ctrl+Alt+Space` | Toggle caption **click-through** |
| `Ctrl+Alt+B` | Show/hide caption window (session kept) |
| `Ctrl+Alt+Backspace` | Clear captions (current + history) |
| `Ctrl+Alt+S` | Switch audio source mic ↔ system audio (auto-reconnects) |

**Typical scenarios:**

- **Bilingual subtitles for videos**: source = *System audio*, target = *Chinese* → original + Chinese translation side by side
- **Classroom/meeting aid**: source = *Microphone* or *System audio*; enable *Show latency* to observe responsiveness
- **Watch & work**: position the bar, hit `Ctrl+Alt+Space` — captions float above without blocking interaction
- Changing source/language while running **auto-reconnects** (RPM 10 — don't spam)

## 5. Troubleshooting

| Symptom | Fix |
|---|---|
| "Key not set" | `setx DASHSCOPE_API_KEY "sk-xxx"` (open a **new** terminal afterwards); or paste into the console's Key field |
| Separated engine 401/unauthorized or unreachable | Click "Test connection" to see whether ASR or MT failed. All separated entries are custom with **no env fallback and no key sync** — fill ASR and MT keys independently. Verify base URLs match the protocol (OpenAI-compatible base like `/v1` or `/v4`, Anthropic `https://api.anthropic.com`, Gemini `https://generativelanguage.googleapis.com`; trailing `/v1` or `/v1beta` are normalized automatically) |
| Gemini/DeepL no captions or errors | Select the engine on the engine card, then fill the "Engine Key" field (or env vars `GEMINI_API_KEY` / `DEEPL_AUTH_KEY`). Get a Gemini key at [AI Studio](https://aistudio.google.com/apikey), a DeepL key from your DeepL account API page (`:fx` free-tier keys automatically use the api-free domain). For DeepL Aure v2 acceleration, **manually select the source language** (auto-detect uses the standard engine) |
| Custom separated engine not working | Both ASR (OpenAI/Gemini-compatible) and MT (OpenAI/Anthropic/Gemini-compatible) require endpoint / model / key — **all six fields, no preset defaults, no env fallback**. The status indicator names which side is missing. Start local Ollama/vLLM before testing. Legacy SiliconFlow/Zhipu configs auto-migrate once on first load |
| Connect/session timeout | Check network & key validity; RPM 10 — avoid rapid restarts |
| No captions | Check the console's key dot is green and the session shows "ready"; speak into the mic (mic mode) or make sure audio is actually playing (system-audio mode); if still nothing, Stop → Start to reconnect |
| Capture failure | Run `python src/qwenlivetranslate/capture.py --list-devices` (Bluetooth headsets must be connected to appear in loopback list) |

## 6. Project Layout

```
qwen-livetranslate/
├── main.py              # Entry: launches the console (injects src/ in source mode)
├── src/qwenlivetranslate/   # Application package
│   ├── console/         # Graphical console (ui/theme_sync/engine_card/events/actions/collapsible)
│   ├── overlay/         # Caption overlay (streaming/geometry/animation)
│   ├── controller.py    # Session controller (teardown refcount, cancellable handshake, auto-reconnect)
│   ├── realtime_client.py   # WebSocket protocol layer (qwen3.8 event routing)
│   ├── providers/       # Engine abstraction (LiveEngine facade, registry, qwen+gemini+deepl integrated + separated pipeline)
│   ├── capture.py       # Audio capture (mic / loopback + resampling)
│   ├── history.py / history_view.py     # History store (SQLite, CSV/xlsx) + window
│   ├── vocabulary.py / vocab_view.py    # Vocabulary notebook (noise filter, Anki TSV) + window
│   ├── settings.py      # settings.json persistence (deep coercion, atomic writes)
│   ├── config.py        # Static config (endpoint/audio/hotkeys/version)
│   └── theme.py         # Theme engine (tokens + QSS + geometric icons)
├── tests/               # pytest suite (314 tests, offscreen, no devices needed)
├── docs/                # HANDOFF.md / MIGRATION.md
├── tools/make_icon.py   # App icon generator (re-runnable)
├── samples/             # E2E test wav samples
├── freq_words.txt       # Built-in frequency list (google-10000, 9894 words)
├── app.ico              # App icon
├── QwenLiveTranslate.spec  # PyInstaller config (pathex=src + hiddenimports)
├── start.bat            # Double-click launcher
├── ci_judge.py          # CI test judge (reads pytest output)
├── requirements.txt / requirements-dev.txt
├── LICENSE / CONTRIBUTING.md / CODE_OF_CONDUCT.md / CHANGELOG.md
└── .gitignore / .gitattributes / .github/
```

## 7. Protocol Notes (qwen3.8-livetranslate-flash-realtime)

- Endpoint: `wss://dashscope.aliyuncs.com/api-ws/v1/realtime?model=qwen3.8-livetranslate-flash-realtime`
- Auth: `Authorization: Bearer $DASHSCOPE_API_KEY`
- Session: `session.update {output_modalities:["text"], translation:{language:...}, audio:{output:{voice:"Tina"}}}` (3.8 uses `output_modalities`; 3.5 uses `modalities`; **voice must be explicit** — default Chelsie returns 400)
- Audio: `input_audio_buffer.append {audio: base64(16kHz/16bit/mono PCM)}` at 100ms/frame
- Source: `conversation.item.input_audio_transcription.delta/.completed` (3.8 = `.delta` family; 3.5 = `.text`)
- Translation: `response.text.delta` → `response.text.done` (text modality)
- Teardown: `session.finish` → wait `session.finished` → close

## Development

```powershell
pip install -r requirements.txt -r requirements-dev.txt
pytest tests/ -q   # offscreen; no audio devices or API key needed
```

See [CONTRIBUTING](./CONTRIBUTING.md) for conventions and PR workflow.

## License

[MIT](./LICENSE) © 2026

## Privacy

- API keys stay on your machine (env var or local settings.json); connections go directly to the selected engine provider — integrated: Alibaba Cloud DashScope / Google Gemini / DeepL; separated: your configured OpenAI-, Anthropic-, or Gemini-compatible endpoints (including local Ollama/vLLM or compatible providers such as SiliconFlow/Zhipu). No third-party servers in between
- Translation history and the vocabulary notebook are stored in local SQLite only (`translation_history.db` / `vocabulary.db`), never uploaded
- Audio is streamed to the selected engine for recognition/translation in real time, never written to disk

## Changelog

See [CHANGELOG](./CHANGELOG.md).
