# Qwen LiveTranslate 悬浮字幕客户端

[English](./README.en.md) | **简体中文**

[![License: MIT](https://img.shields.io/badge/License-MIT-14B8A6.svg)](./LICENSE)
[![Platform: Windows](https://img.shields.io/badge/Platform-Windows%2010%2F11-0EA5E9.svg)]()
[![Python: 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)]()
[![Engines: Qwen / Gemini / DeepL / Custom](https://img.shields.io/badge/Engines-Qwen%20%7C%20Gemini%20%7C%20DeepL%20%7C%20Custom-6E56CF.svg)]()
[![CI](https://github.com/huankechong/QwenLiveTranslate/actions/workflows/ci.yml/badge.svg)](../../actions/workflows/ci.yml)

实时双语字幕工具，形态类似 Live Captions Translator：**图形控制台 + 透明置顶悬浮双语字幕**，支持麦克风与系统声音双来源、整段连续字幕、深/浅双主题、外观实时调节。默认引擎为阿里云百炼 **Qwen3.8-LiveTranslate-Flash-Realtime**（DashScope WebSocket API），v1.4.0 起可切换 **Gemini 4 Live / DeepL Voice（Aure v2）** 一体化引擎，或用**分离式全自定义组合**（OpenAI / Anthropic / Gemini 兼容协议，自填端点+模型+Key，接 DeepSeek/Ollama/vLLM/中转站等任意服务）。

> 适合场景：看外语视频/会议实时出双语字幕、外语课堂同传辅助、给 OBS/直播叠加字幕条。仅 Windows（依赖 WASAPI 系统声音采集）。
>
> v1.4.0：一体化三引擎（Qwen / Gemini 4 Live / DeepL Voice Aure v2）+ 分离式全自定义三协议（OpenAI / Anthropic / Gemini 兼容，老配置自动迁移）+ 控制台三卡折叠分组（全收起约 392px，展开状态记忆）。314 项自动化测试；前序版本经五轮独立代码审计加固。

**深色 / 浅色主题：**

| ![深色主题](assets/screenshot-dark-v2.png) | ![浅色主题](assets/screenshot-light-v2.png) |
|:---:|:---:|
| 深色（默认） | 浅色 |

## 功能一览

| 能力 | 说明 |
|---|---|
| **深/浅双主题** | 标题栏 ☀/🌙 一键切换（记忆偏好）：teal→sky 渐变强调色（#14B8A6→#0EA5E9，主按钮/滑杆/选中态）+ 冷调青灰中性色阶；全控件文字居中；字幕窗恒深色保证叠视频可读 |
| 图形控制台 | 来源（麦克风/系统声音）、**源语言（自动识别/德/英/中/日/法/西/俄）**与目标语种点选即存，一键启停，状态实时显示 |
| Key 管理 | 控制台内直接粘贴保存 key（密码框可显隐，存本地 settings.json）。一体化按所选引擎（留空回退环境变量）：Qwen `DASHSCOPE_API_KEY` / Gemini `GEMINI_API_KEY` / DeepL `DEEPL_AUTH_KEY`（Gemini/DeepL 用引擎卡片「引擎 Key」框）；分离式（P4）：全部为自定义协议，**无预设、无环境变量回退、不同域同步**——「识别（端点/模型/Key）」与「翻译（端点/模型/Key）」六项各自独立必填 |
| 字幕清理 | **🗑 清空字幕**按钮 / 快捷键 Ctrl+Alt+Backspace，一键清除当前+历史字幕条 |
| 实时同传 | 语音 → 原文（ASR）→ 译文，双语同屏流式刷新 |
| **断线自愈** | 意外断开自动重连（5s/15s/45s 退避 ×3），重连期间字幕保留、可随时手动接管；多屏按所在屏钳制 |
| 悬浮字幕 | 透明圆角置顶窗，可拖动；显示/隐藏淡入淡出过渡；流式增量写入（高频更新零闪烁），Ctrl+Alt+Space 或控制台按钮切换点击穿透 |
| **边缘缩放** | **拖字幕条左/右边缘调宽度、下边缘/右下角调高度**（所见即所得，松手持久化；双击字幕条恢复自适应高度；宽度钳制屏内） |
| 字幕增强 | 字号 0.7~2.0x、背景不透明度、最大行数实时滑杆调节（**启动即显数值**）；显示原文/延迟开关（宽度直接拖字幕条边缘） |
| 保留句数上限 | **display_sentences 滑杆（1~10）**：整段化后原文/译文各自保留的句数（超出删最旧整句）；句子**连成整段**——CJK 无缝、拉丁句间智能空格 |
| 多引擎 | 控制台"翻译引擎"卡片：**一体化三选一**——Qwen（默认）/ **Gemini 4 Live 同传**（AI Studio key）/ **DeepL Voice 同传**（Aure v2：手选源语言自动加速）；或**分离式全自定义组合**（识别 2 协议：自定义 OpenAI 兼容 / 自定义 Gemini 兼容；翻译 3 协议：自定义 OpenAI 兼容 / 自定义 Anthropic 兼容 / 自定义 Gemini 兼容；端点/模型/Key 各自独立必填，兼容 DeepSeek/硅基流动/智谱/Ollama/vLLM 等；旧版硅基/智谱配置启动时自动一次性迁移）；一键测试连接、运行中热切换 |
| 生词本 | 句终自动采集生词（智能去噪：词频前 5000 已会词不收，实测去噪 75%）；高频排序即复习优先级；**一键导出 Anki TSV**（word + 出处句 + 释义） |
| 翻译历史 | **🕘 历史**按钮打开历史窗：SQLite 落库每句终稿（时间/语种/原文/译文/延迟），双击行复制译文，一键导出 Excel(.xlsx)（真日期单元格+样式列宽，Excel 打开不乱）/ CSV（UTF-8-BOM），可清空 |
| 窗口位置记忆 | 字幕窗拖到哪，下次启动在哪（松手即存 settings.json；含屏幕边界校验） |
| 显示延迟 | **⚡ 显示延迟**开关：字幕窗左上角实时显示每句翻译延迟（静音断句 speech_stopped → 译文终稿，毫秒，不含说话时长） |
| 双来源 | 麦克风（对话/口语练习）/ 系统声音 loopback（网课/视频/会议），运行中热切换自动重连 |
| 折叠分组 | 引擎/API Key/外观三卡可折叠（点卡片头整行切换，带当前配置摘要）；展开状态记忆重启还原；全收起约 392px，分离式引擎展开 769px 不超屏 |
| 设置持久化 | settings.json 自动保存（key 仅在本机 settings.json，已 git 忽略；留空则走环境变量），下次启动记住全部偏好 |

## 1. 申请 API Key（按所选引擎）

**Qwen（默认，付费注意限流）**：
1. 打开 https://bailian.console.aliyun.com/ （阿里云百炼，即 DashScope）
2. 注册/登录 → 左侧「API-KEY」→「创建新的 API-KEY」→ 复制 `sk-` 开头的 key
3. 该模型为付费调用（无免费额度时需充值少量金额），限流 RPM 10 / TPM 100K

**其他引擎**：Gemini 在 [AI Studio](https://aistudio.google.com/apikey) 申请（`GEMINI_API_KEY`）；DeepL 在 DeepL 账户 API 页申请（`DEEPL_AUTH_KEY`，`:fx` 结尾为免费层）；分离式自定义引擎用你自选服务商的 key（OpenAI / Anthropic / Gemini / DeepSeek / 硅基流动 / 本地服务等），填进引擎卡片对应输入框即可

## 2. 环境依赖与安装

| 依赖 | 要求 |
|---|---|
| 操作系统 | Windows 10/11（系统声音采集依赖 WASAPI loopback） |
| Python | 3.10+（exe 方式无需） |
| 网络 | 能访问所选引擎服务商：`dashscope.aliyuncs.com`（Qwen）/ `generativelanguage.googleapis.com`（Gemini）/ `api.deepl.com`（DeepL）/ 你自填的 OpenAI·Anthropic·Gemini 兼容端点（分离式） |

```powershell
pip install -r requirements.txt
```

依赖：`websocket-client`（协议）、`PySide6`（悬浮窗）、`PyAudioWPatch`（采集，含 WASAPI loopback）、`keyboard`（全局热键）。开发/测试额外依赖见 `requirements-dev.txt`（pytest、pyinstaller）。

## 3. 运行

### 方式一：exe（推荐）
从 [Releases](../../releases) 下载 `QwenLiveTranslate.exe`（约 69MB 单文件，无需 Python 环境）。
- 前提：系统环境变量 `DASHSCOPE_API_KEY` 已 setx（用户级即可）
- 首次启动比脚本慢几秒（自解压）；settings.json 存在 exe 同目录
- 换电脑：拷 exe + 在新机 setx key 即可

### 方式二：Python 脚本
双击 `start.bat` 或命令行 `python main.py`（同样进 UI）。

### 从源码打包 exe
```powershell
pip install pyinstaller
pyinstaller --noconfirm --clean --onefile --windowed --name QwenLiveTranslate --add-data "config.py;." --add-data "theme.py;." --add-data "app.ico;." --add-data "freq_words.txt;." --icon app.ico main.py
```

---

启动后：
1. 选声音来源：`🎤 麦克风` / `🔊 系统声音`
2. 选目标语种（德/英/中/日/法/西/俄）
3. 点 **开 始 同 传** → 右下角悬浮字幕窗出现（key 也可不 setx，直接粘进控制台 API Key 框保存）
4. 外观卡片区实时调：字号/不透明度/行数滑杆，显示原文、延迟开关，点击穿透按钮（宽度拖字幕条边缘）
5. 关闭控制台窗口即全部退出

## 4. 使用技巧与快捷键

**全局热键（运行中随时可用）：**

| 快捷键 | 功能 |
|---|---|
| `Ctrl+Alt+Space` | 切换字幕**点击穿透**（穿透时鼠标可点穿字幕操作底下窗口） |
| `Ctrl+Alt+B` | 显示/隐藏字幕窗（会话保持） |
| `Ctrl+Alt+Backspace` | 清空字幕条（当前+历史） |
| `Ctrl+Alt+S` | 切换声音来源 麦克风 ↔ 系统声音（自动重连） |

**典型场景：**

- **看外语视频出双语字幕**：来源选「系统声音」→ 目标语种选「中文」→ 播放视频即出「原文+中文译文」同屏字幕
- **网课/会议同传辅助**：来源选「麦克风」放讲台音，或「系统声音」听远端；开「显示延迟」可观察翻译实时性
- **边看边干别的**：字幕条拖到合适位置后按 `Ctrl+Alt+Space` 开穿透——字幕浮在上层但完全不挡操作
- 运行中改来源/语种会**自动重连**（限流 RPM 10，别频繁切）
- 原文行浅蓝、译文行白色大字；翻译历史点控制台「历史」查看/导出 Excel(.xlsx) 或 CSV

## 5. 排障

| 现象 | 处理 |
|---|---|
| 提示未设置 key | 确认已 `setx DASHSCOPE_API_KEY "sk-xxx"`（用户级，setx 后需**新开**终端/双击才生效；脚本方式也可当前会话 `$env:` 临时设） |
| 分离式引擎 401/未授权或无法连接 | 用引擎卡片「测试连接」定位是识别还是翻译侧：分离式全部自定义、**无环境变量回退、不同域同步**，识别 Key 与翻译 Key 需分别填写各自配置档；检查端点路径是否匹配协议（OpenAI 兼容填带 `/v1` 或 `/v4` 基址、Anthropic 填 `https://api.anthropic.com`、Gemini 填 `https://generativelanguage.googleapis.com`，已带 `/v1` 或 `/v1beta` 也会自动归一化） |
| Gemini/DeepL 无字幕或报错 | 引擎卡片选对引擎后在「引擎 Key」框填 key（或环境变量 `GEMINI_API_KEY` / `DEEPL_AUTH_KEY`）；Gemini key 在 [AI Studio](https://aistudio.google.com/apikey) 申请，DeepL key 在 DeepL 账户 API 页申请（`:fx` 结尾免费层自动走 api-free 域）；DeepL 想启用 Aure v2 加速需**手选源语言**（自动检测走标准引擎） |
| 自定义分离式引擎不生效 | 识别侧（OpenAI/Gemini 兼容）与翻译侧（OpenAI/Anthropic/Gemini 兼容）的端点/模型/Key **六项均必填**（无预设默认、无环境变量回退）；状态灯会指明缺「识别」还是「翻译」；本机 Ollama/vLLM 请先启动服务；用「测试连接」验证；旧版硅基/智谱配置升级后首次加载会自动迁入自定义档 |
| 连接/会话超时 | 检查网络；确认 key 有效（百炼控制台可查）；限流 RPM 10，别高频重启 |
| 无字幕 | 先看控制台 API Key 指示点是否为绿色、连接是否"就绪"；对着麦克风说话测试（麦克风模式），或确认电脑正在出声（系统声音模式）；仍无输出则点"停止"→"开始同传"重连一次 |
| 采集失败 | 运行 `python -m qwenlivetranslate.capture --list-devices`（需先把 src/ 加入 PYTHONPATH，或 `python src/qwenlivetranslate/capture.py --list-devices`）检查设备（蓝牙耳机需处于连接状态才会出现在 loopback 列表） |

## 6. 文件结构

```
qwen-livetranslate/
├── main.py              # 入口：启动图形控制台（源码模式自动注入 src/）
├── src/qwenlivetranslate/   # 运行源码包
│   ├── console/         # 图形控制台（ui/theme_sync/engine_card/events/actions/collapsible 分模块）
│   ├── overlay/         # 悬浮双语字幕窗（streaming/geometry/animation 分模块）
│   ├── controller.py    # 会话控制器（收尾引用计数+握手可取消+原子复活+自动重连）
│   ├── realtime_client.py   # WebSocket 协议层（qwen3.8 事件流路由）
│   ├── providers/       # 多引擎抽象层（LiveEngine 门面/注册表/qwen+gemini+deepl 一体化+分离式管线）
│   ├── capture.py       # 音频采集（mic / loopback + 重采样；--list-devices 枚举设备）
│   ├── history.py / history_view.py     # 翻译历史 SQLite 存储 + 查看窗
│   ├── vocabulary.py / vocab_view.py    # 生词本存储（去噪/Anki TSV）+ 浏览窗
│   ├── settings.py      # 设置持久化 settings.json（深校验+原子写+持锁局部改）
│   ├── config.py        # 静态配置（端点/采样参数/热键/版本号）
│   └── theme.py         # 主题引擎（深/浅 token + QSS 生成 + 几何图标）
├── tests/               # pytest 套件（314 用例，offscreen 无设备/key 可跑）
├── docs/                # HANDOFF.md（交接）/ MIGRATION.md（迁移）
├── tools/make_icon.py   # 应用图标生成脚本（可重跑再生 app.ico）
├── samples/             # 端到端测试样本 wav（中/英）
├── freq_words.txt       # 内置词频表（google-10000，9894 词）
├── app.ico              # 应用图标（渐变「译」字，多尺寸）
├── QwenLiveTranslate.spec  # PyInstaller 打包配置（pathex=src + hiddenimports）
├── start.bat            # 双击启动（脚本方式）
├── ci_judge.py          # CI 测试裁决器（读 pytest 输出判绿）
├── requirements.txt / requirements-dev.txt
├── README.en.md / CHANGELOG.md
├── LICENSE / CONTRIBUTING.md / CODE_OF_CONDUCT.md
└── .gitignore / .gitattributes / .github/
```

重新打包：见上文「从源码打包 exe」完整命令。或直接 `pyinstaller --noconfirm QwenLiveTranslate.spec`（spec 已含全部 `--add-data` 与图标配置；**必须带 `theme.py`**，否则 exe 缺主题引擎启动即崩）

## 7. 踩坑实录（2026-09-19 真机联调验证）

| 坑 | 解法 |
|---|---|
| **qwen3.8 默认音色 Chelsie 触发 400**（`InternalError.Algo.InvalidParameter: Voice 'Chelsie' is not supported`） | `session.update` 必须显式指定 `audio.output.voice`（已内置 `"Tina"`，验证可用） |
| 断线后推流线程盲发报错刷屏 | `_send` 前检查连接状态 + 推流循环断线即退（已修复） |
| **推流循环曾加 0.1s sleep → 半速推流**（每 200ms 墙钟只推 100ms 音频，长会话延迟无限增长——短样本 E2E 测不出，真机长会话才暴露） | 节拍由 read_chunk 阻塞读天然保证（~10帧/s 实测），**严禁再加 sleep**（2026-09-20 审计修复） |
| **`<br>` 不是 QTextBlock**（QTextBrowser 连续速录版句数裁剪踩坑） | `<br>` 是块内软换行（U+2028），按 block 数段落永远是 1，裁剪静默失效；必须按字符级行分隔符扫描后用 QTextCursor 删头部区间（2026-09-19 offscreen 测试抓到） |
| PySide6 `characterAt()` 返回 str 不是 QChar | 用 `ord(ch)` 取码点，不能 `.unicode()` |
| E2E 验证结果 | ① 中→德：6.65s 中文 TTS 样本 → ASR 原文逐字正确 → 德语译文完整；② 英→中：英语样本 → 英语原文 + 中文字幕两轮完整输出，逐句对应；③ 体验包四件套（句数裁剪/历史/位置记忆/延迟）offscreen 全过（2026-09-19；验证日志已按临时文件守则清理，结论保留于此） |

## 8. 协议速查（qwen3.8-livetranslate-flash-realtime）

- 端点：`wss://dashscope.aliyuncs.com/api-ws/v1/realtime?model=qwen3.8-livetranslate-flash-realtime`
- 鉴权：`Authorization: Bearer $DASHSCOPE_API_KEY`
- 会话：`session.update {output_modalities:["text"], translation:{language:"de"}, audio:{output:{voice:"Tina"}}}`（3.8 的 ASR 常开免费；注意 3.8 用 `output_modalities`，3.5 才是 `modalities`；**voice 必须显式指定**，默认 Chelsie 会 400）
- 推流：`input_audio_buffer.append {audio: base64(16kHz/16bit/mono PCM)}`，100ms/帧
- 原文：`conversation.item.input_audio_transcription.delta/.completed`（3.8 是 `.delta` 系；3.5 是 `.text` 系）
- 译文：`response.text.delta` → `response.text.done`（文本模态）
- 结束：`session.finish` → 等 `session.finished` → 断开

---

## License

[MIT](./LICENSE) © 2026

## 隐私说明

- API key 仅存本机（环境变量或 settings.json），不经过任何第三方服务器，直连所选引擎服务商：一体化为阿里云 DashScope / Google Gemini / DeepL；分离式直连你自填的 OpenAI / Anthropic / Gemini 兼容端点（含本机 Ollama/vLLM 或硅基流动、智谱等兼容服务）
- 翻译历史与生词本存本地 SQLite（`translation_history.db` / `vocabulary.db`），不上传
- 音频仅实时推流至所选引擎做识别翻译，不落盘

## 开发与测试

```powershell
pip install -r requirements.txt -r requirements-dev.txt
pytest tests/ -q   # offscreen 无头运行，无需音频设备与 API key
```

## 参与贡献

欢迎 PR 与 Issue！开发约定（环境要求/代码规范/测试要求）见 [CONTRIBUTING](./CONTRIBUTING.md)；行为准则见 [Code of Conduct](./CODE_OF_CONDUCT.md)。

## 更新日志

见 [CHANGELOG](./CHANGELOG.md)。
