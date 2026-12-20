# QwenLiveTranslate 项目交接文档

> 生成日期：2026-09-24 ｜ 更新：2026-12-20（R17~R21 五轮审计修复落地，206 测试全绿）｜ 目标读者：接手本项目的下一个 AI Agent 或人类开发者
> 配套记忆：`.workbuddy/memory/2026-*.md`（每日开发日志，含全部决策上下文）

---

## 1. 项目定位与一句话概括

**Windows 实时同传字幕工具**：采集麦克风或系统声音（loopback），推流到云端实时引擎做"语音→翻译"，流式渲染到悬浮双语字幕条。两种引擎拓扑可选：

- **一体化**（默认）：阿里云 DashScope `qwen3.8-livetranslate-flash-realtime` WebSocket 端到端；
- **分离式**：VAD 分句 + 硅基流动 SenseVoice 批量 ASR + 免费 Chat 翻译（硅基 Qwen2.5-7B / 混元 MT / 智谱 GLM-4.7-Flash 任选）。

PySide6 桌面应用 + PyInstaller 单文件 exe 发布。

- 仓库：https://github.com/huankechong/QwenLiveTranslate（master 已推平，CI windows-latest + Python 3.13）
- 状态：**v1.2.1 已发布**（R17~R21 五轮第三方审计修复：19 高 / 52 中 / 低若干），206 测试全绿，20 轮审计完成
- 定位双目标：开源热度（对标 SakiRinn/LiveCaptions-Translator 3746★）+ 作者作品集

## 2. 技术栈与依赖

| 类别 | 内容 |
|------|------|
| 语言 | Python 3.13（CI 固定），本地同版本 |
| UI | PySide6 ≥6.7（QTextBrowser 流式渲染 / QPropertyAnimation / QSS 主题） |
| 音频 | PyAudioWPatch ≥0.2.12（WASAPI loopback 是它家的独有能力） |
| 网络协议 | websocket-client ≥1.8（同步 WS，无 asyncio——**线程模型是全项目根基**）；HTTP 侧全用标准库 urllib |
| 导出 | openpyxl ≥3.1（历史 xlsx） |
| 其他 | keyboard ≥0.13.5（全局热键，Windows 需管理员权限才可靠） |
| 打包 | PyInstaller ≥6.0，spec：`QwenLiveTranslate.spec`（onefile+windowed，datas 含 freq_words.txt/app.ico 等） |

**requirements.txt 与实际 import 逐一对齐，无冗余依赖。**

## 3. 目录结构与模块职责（约 8100 行 Python，含测试）

```
qwen-livetranslate/
├── main.py               # 入口：装配 Console
├── console.py            # 主控制台 UI（设置/启停/热键/引擎卡片/历史与生词入口/延迟计时口径A）
├── overlay.py            # 悬浮字幕窗（最复杂：前缀 diff 流式/双约束裁剪/高度分配/动画/拖拽缩放/穿透）
├── controller.py         # SessionController 状态机（IDLE/CONNECTING/RUNNING/STOPPING/ERROR
│                         #   + _start_token 竞态防护 + _connect() 失败分支 token 校验 + 5/15/45s×3 重连）
├── providers/            # 多引擎抽象层：qwen 一体化 + 分离式组合
│   ├── base.py           #   LiveEngine 门面 + AudioSpec/EngineCaps
│   ├── registry.py       #   显式注册表（5 预设：1 integrated + 1 ASR + 3 免费 MT）
│   ├── engine_io.py      #   engine_push_loop 通用推流循环
│   ├── qwen_livetranslate.py  # QwenEngine：一体化包装（client 类零改动）
│   ├── vad.py            #   能量 VAD 分句器（自适应噪声底；回调一律锁外执行）
│   ├── translation_worker.py  # 串行翻译 worker（退避可打断/stop 后在途不回调/drain/utt_id 透传）
│   ├── pipeline.py       #   SeparatedPipeline：ASR+MT 缝合；utt_id 分配；close 顺序 停输入→drain→停 worker
│   ├── sigutil.py        #   回调签名探测（utt_id 扩展对旧 2/3 元回调向后兼容）
│   ├── netutil.py        #   base_url https 校验（回环放行）+ multipart 字段清洗
│   ├── asr/http_batch.py #   OpenAI 兼容批量 ASR（后台 worker + 队列满丢最旧 + 可重试错误退避）
│   ├── mt/openai_compat.py # 通用 Chat 翻译（content 空 → permanent；https 校验）
│   ├── mt/errors.py      #   TranslateError 分类（timeout/network/http/auth/quota/permanent）
│   └── __init__.py       #   build_engine(cfg, callbacks) 唯一工厂入口；两模式统一走 _resolve()
├── realtime_client.py    # qwen3.8 WS 协议层（事件路由/聚合字典/信封内收 push_audio/握手期可关）
├── capture.py            # AudioCapture（mic/loopback；loopback 按设备声道数打开并下混单声道；整数倍组均值重采样）
├── history.py            # SQLite 历史（WAL+锁；CSV/xlsx 共用 _export_rows；公式注入防护；降级空实现接口齐全）
├── history_view.py       # 历史窗 UI
├── settings.py           # settings.json 持久化（DEFAULTS + 原子写 + _RW_LOCK + mutate() 持锁局部改
│                         #   + resolve_provider_cfg 三级回退 + 字段类型校验 + _base_dir 缓存）
├── config.py             # 静态常量（__version__/端点/热键）
├── theme.py              # 深浅主题 token + QSS 生成（图标 PNG 写进程私有临时目录，退出清理）
├── vocabulary.py         # 生词本存储（Unicode 词提取/A+B 噪音过滤/高频计次/Anki TSV/存量清洗）
├── vocab_view.py         # 生词本浏览窗（最近/高频/搜索/删除/导出；行 id 走 UserRole；主题联动）
├── freq_words.txt        # B 层词频表（google-10000 公开数据集，9894 词）
├── ci_judge.py           # CI 裁决器：只看最后一行 summary（不加载 Qt，退出码可信）
├── tests/                # 206 测试（pytest，offscreen 可跑，无需音频设备/key；autouse 全隔离）
│   ├── conftest.py       #   qapp / isolate_user_data / no_network / fakes（patch CTRL.build_engine）
│   ├── test_controller.py    # 状态机/重连/竞态
│   ├── test_history.py       # 存储/导出/原子写/字典清理
│   ├── test_ui_smoke.py      # UI 冒烟/动画/布局/引擎组件
│   ├── test_r17_audit.py     # R17 审计修复逐项回归（H1~H6/M1~M15/低危）
│   ├── test_r18_audit.py     # R18 第二轮审计修复回归（H1/H2/M1~M10/低危）
│   ├── test_r19_audit.py     # R19 第三轮审计修复回归（含穿透装配层的端到端断言）
│   ├── test_r20_audit.py     # R20 第四轮审计修复回归（操作序列级 + 收尾状态机并发路径）
│   └── test_r21_audit.py     # R21 第五轮审计修复回归（握手取消/深拷贝/锁序/原子化/RECONNECTING）
├── .github/workflows/ci.yml  # test（offscreen pytest + ci_judge）→ build → release（打 tag 触发）
├── README.md / README.en.md  # 中英双语（与实现对齐）
├── HANDOFF.md            # 本文档
├── CHANGELOG.md          # Keep a Changelog，1.0.0 起完整
└── QwenLiveTranslate.spec
```

**模块依赖方向（勿破坏）**：`console → controller → providers.build_engine → realtime_client`；`console/overlay → settings`；`history/vocabulary ← console/history_view/vocab_view`。`providers/` 不依赖 PySide6。

## 4. 核心执行流程（读代码的推荐顺序）

```
main → Console(UI) → 用户点"开始"（_on_start_stop 只发指令；后台线程跑 ctrl.start）
  → SessionController.start()（锁内：幂等检查+token+1+置 CONNECTING）→ _connect(token, cfg)（锁外）
  → build_engine(cfg, callbacks)（integrated→QwenEngine；separated→SeparatedPipeline）
  → AudioCapture.start()（按 engine.audio_spec.sample_rate）
  → engine.connect(15s) → engine_push_loop 线程（100ms/帧实时节拍，严禁 sleep）
  → 一体化 WS: session.update → append → transcription.delta/completed(原文)
       + response.text.delta/done(译文) + speech_started/stopped(VAD)
  → 分离式：push_audio → VAD 切句 → 队列 → ASR worker → 终稿(带 utt_id) → TranslationWorker(带 utt_id)
  → controller._emit → console._enqueue（事件泵，QTimer 80ms drain）
  → overlay.set_source/set_translation（前缀 diff 增量写入，转义体比较 + insertText；singleShot(0, self, scroll)）
  → _trim_lines 裁剪（句数+视口高度双约束；保底优先级 both2→src2+trn1→both1）
  → 译文终稿 → _pop_paired_src(utt_id)（有 ID 按 ID，无 ID FIFO；30s 新鲜度）→ history.add + 生词本采集
意外断线 → on_disconnect → 重连线程（锁内原子推进 token+置 CONNECTING，5/15/45s 退避，3 次耗尽 → ERROR）
```

**关闭流程**：`console.closeEvent` → `ctrl.stop()`（后台已停则 join）→ 停事件泵 → 最后 drain 一次 → 关 overlay/历史窗/生词窗 → `history.shutdown()` / `vocabulary.shutdown()`。分离式 `engine.close()` 顺序固定：`asr.close()`（停输入+flush 尾句入队+join ASR worker）→ `worker.drain(6s)` → `worker.stop()`。

## 5. 构建 / 运行 / 测试

```powershell
# 运行（源码）
pip install -r requirements.txt
python main.py            # 或 start.bat（需已 setx key）

# 测试（offscreen，无音频/key/外网要求）
pytest tests/ -q          # 206 用例，约 36s

# 打包
pyinstaller --noconfirm QwenLiveTranslate.spec
dist\QwenLiveTranslate.exe   # 约 64MB 单文件（含 freq_words.txt）
```

**真机验证套路**（改 UI/布局必做）：`dist` 下启动 exe → EnumWindows 抓标题栏核对版本号 → tasklist 确认进程。

**offscreen 测试坑**：改代码后若疑似跑到旧逻辑，先清 `__pycache__`（`find . -name __pycache__ -type d -prune -exec rm -rf {} +`）。

## 6. 配置与环境变量

| 项 | 位置 | 说明 |
|---|---|---|
| `DASHSCOPE_API_KEY` | 环境变量 | qwen 一体化 key 回退（第三级） |
| `SILICONFLOW_API_KEY` | 环境变量 | 硅基流动 ASR/MT key 回退 |
| `ZHIPU_API_KEY` / `GLM_API_KEY` | 环境变量 | 智谱 MT key 回退 |
| settings.json | exe 旁 / 脚本同目录（只读时回退 %APPDATA%\QwenLiveTranslate） | DEFAULTS 白名单过滤——**新增任何 key 必须同步加进 DEFAULTS，否则 save 时静默丢弃**；load 会做类型校验（坏值回退默认） |
| 关键键 | — | source/source_lang/lang/api_key/height/width/font_scale/max_lines/display_sentences/engine_mode/provider/asr_provider/mt_provider/provider_configs/provider_indices/vocab_freq_cutoff |

**key 三级回退（R18/R19 定稿）**：`provider_configs[pid][provider_indices[pid]]` → 该厂商的环境变量（按 registry 的 env_keys）→ 仅 `qwen_livetranslate` 回退顶层 `api_key`（调用方 cfg 的顶层 key 优先于磁盘旧值）。`_resolve` 合并 registry defaults（model/base_url，纯空白不覆盖）；调用方显式带 `provider_configs`（含 `{}`）时一律以内联为准、不读盘。分离式 UI 有「识别 Key」「翻译 Key」两个独立输入框（同厂商自动跟随且只读，跨厂商独立填）；同域判定按【生效 base_url 的主机名】（urlsplit，含档内自定义端点）。

**注意**：settings.json 含用户明文 key，**git 已忽略，永不入库**。

## 7. 已完成功能

1. 核心同传（双音频源 / 流式双语字幕 / 延迟角标）
2. 历史 + xlsx/CSV 双导出（真日期单元格；公式注入防护）
3. 字幕体验：淡入淡出、前缀 diff 流式（R17 修复后真生效）、字号 15px 基准、点击穿透、拖拽缩放
4. 稳定性：16 轮审计累计修 50+ bug
5. **v1.0.4/v1.0.5 字幕布局双修复**：折行长句遮顶行 + 原文只剩一两句（三层根因 + bare_min 护栏）
6. providers 抽象层（Phase 0，零行为变化）
7. **Phase 1 多引擎**：硅基流动分离式管线 + 引擎卡片（模式切换/下拉选配/测试连接/运行中热切换）
8. **P1.5**：每引擎独立 key 输入 + 统一 `test_connection()` 门面
9. **P2 生词本**：句终自动采集、A+B 去噪、浏览窗（最近/高频/搜索/删除）、Anki TSV 导出、存量清洗
10. **R17~R21 审计修复**（见 CHANGELOG Unreleased 与本文件 §11 第 6 条）：逐项回归在 `tests/test_r17_audit.py` ~ `test_r21_audit.py`
11. 开源基建：双语 README / CI / Issue 模板 / 社区规范 / 隐私声明 / 截图

## 8. 进行中 / 待办（按优先级）

| 优先级 | 任务 | 状态 |
|--------|------|------|
| 🟡 P2' | OBS Browser Source 网页字幕条（传播引爆点） | 未开工 |
| 🟡 | console.py 与 overlay.py 继续拆分（God-class 债） | 未开工 |
| ⚪ P3 | winget 发布 / 延迟统计图 / GPT-Realtime-Translate / 豆包同传 / 本地 whisper | 远期 |

**v1.2.1 已发布**（2026-12-20）：R17~R21 五轮审计修复，206 测试全绿。

## 9. 已知问题与技术债

| 级别 | 项 | 说明 |
|------|---|------|
| 🟡 | capture.stop() 非线程安全 | `_stream=None` 无锁，靠 PyAudio 异常+推流侧兜底；第 8 轮审计决定注记不修 |
| 🟡 | `_relayout_browsers` 与 `apply_cfg` 双重写权 | 已去覆盖化（只处理拖大），两写点并存仍是复杂度来源——下次动布局合并为单一分配函数 |
| 🟡 | 测试盲区 | `resizeEvent`/WM_NCHITTEST 拖拽缩放无自动化——改 overlay 布局必须真机验证 |
| 🟡 | 硅基流动 ASR 尾延迟 | 5s 段正常 8-14s、偶发 30s+（服务端）；已有 30s 超时 + 重试退避兜底 |
| 🟡 | 关闭时长的上限 | `BatchAsrStream.close()` join 上限 10s、`worker.drain` 6s：在途长 HTTP 超过上限时提示可能滞后，但进程退出不受阻（daemon 线程 + `_closed` 屏蔽迟到回调） |
| 🟢 | `_NullStore` / `_NullVocab` | 只读目录降级实现已补齐接口（export_xlsx / purge_common） |
| 🟢 | Qt 退出期崩溃污染退出码 | CI 由 `ci_judge.py` 读 pytest 输出裁决（只看最后一行 summary） |
| 🟢 | `__pycache__` 陷阱 | 改代码后若疑似旧字节码，清 `__pycache__` 重跑 |

## 10. 潜在风险与红线

1. **qwen 不再是唯一引擎**：一体化 + 分离式双拓扑；但一体化仍是默认，阿里协议变更时用户可切分离式兜底
2. **settings 白名单吞键**：每次加配置键，DEFAULTS 同步是硬约束
3. **PyInstaller 收集**：providers/ 若改为懒加载导入，spec 的 hiddenimports 必须显式加
4. **叠加时序坑**：overlay 的 `resizeEvent`/`_relayout_browsers`/`apply_cfg` 三者都写高度——**改布局前先 grep 所有 setFixedHeight 调用点**
5. **线程边界**：`providers/` 里 HTTP 一律不在 VAD 锁内、不在推流线程；GUI 控件只在主线程碰（后台结果经 Signal 回主线程）；`QTimer.singleShot` 必须带 `self` 做 context
6. **用户审批制**：commit/push/tag/Release 必须先列改动清单获用户明示批准（用户红线第 0 条）
7. **隐私**：settings.json/translation_history.db/vocabulary.db 含用户数据，任何调试产物不得入库

## 11. 迁移注意事项与建议交接顺序

### 必须保留的关键上下文（否则重蹈覆辙）

1. **回调签名冻结 + 可选扩展**：`on_source(speaker, text, final[, utt_id])`、`on_translation(text, final[, utt_id])` 等五回调兼容旧 2/3 元签名（`providers/sigutil.py` 探测）；改引擎时不得破坏向后兼容
2. **`display_sentences` 限句数 vs 视口限显示行**是两回事——裁剪必须双约束
3. **推流循环严禁加 sleep**（吞吐<实时=延迟无限涨）
4. **测试桩打的是 build_engine 工厂**，不是 client 类
5. **端到端验证要用 WAV 样本推流**（麦克风环境静音时零事件是正常现象）
6. **R17/R18 修复的根因模式**（再改相关代码时对照 `tests/test_r17_audit.py` / `tests/test_r18_audit.py`）：
   - 前缀 diff 必须比转义体（`body`），不是整段 HTML；
   - 动画对象不交给 Qt 删（避免悬空引用）；
   - 主线程不做 connect/close；VAD 回调在锁外；controller 收尾（close/stop）也在锁外，回 IDLE 前必须校验 token 归属；
   - 嵌套配置用 `st.mutate()` 持锁局部改，不要整包 `update(**data)`；`load()` 也持可重入锁；
   - 原文/译文配对靠 `utt_id`，不要纯 FIFO；
   - `_resolve` 是唯一配置解析入口：registry defaults 打底 → 档覆盖 → 档内 key → 该厂商 env → 仅 qwen 回退顶层 key；调用方显式带 provider_configs（含 {}）以内联为准不读盘；
   - 带 key 的 HTTP 一律走 `providers.netutil.safe_urlopen`（禁跨源/降级重定向），base_url 用 `is_secure_url` 校验；WS 端点仅 wss://（回环例外）；
   - **测试必须穿透装配层**（R19 教训）：回调签名扩展要测 controller._wire_callbacks 的真实签名；多屏恢复要走 init_ui 真实路径；_resolve 要测空 provider_configs 语义——只测内层函数会假绿；
   - 会话收尾统一走 `_teardown_active` 引用计数 + Condition（R20 重做，R21 收口）：只有实际接管资源者计数；空资源 stop 只推进 token；`_connect` 私有资源自行登记 + 在途握手句柄 `_connecting_client` 供 stop 锁外 close 中断；等待上限 35s；等待后二次校验 token；复活一律走 `_atomic_start`（同一锁内推 token+置 CONNECTING）；断线退避期为 ST_RECONNECTING（UI 可取消重连）；
   - 跨模块锁序：`_FREQ_LOCK` 内不得调 `st.load()`；`invalidate_freq_cache` 必须在释放 `_RW_LOCK` 后触发（R21 AB-BA 教训）；`settings.load()` 深拷贝 DEFAULTS。

### 建议交接顺序

```
第 1 步：读本交接文档 + 记忆文件
第 2 步：跑 pytest tests/ -q 确认 206 绿（基线健康检查）
第 3 步：真机跑一遍 dist exe（R17 涉及 overlay 动画/启停/分离式关闭——见 §8 已完成待发）
第 4 步：下一版按四件套（CHANGELOG / 版本号 / README / HANDOFF）+ 真机走查
第 5 步：每次发版走既定节奏：测试→打包→真机验版本号→暂存→用户批三连→CI→Release
```

### 快速验证清单（接手后 10 分钟自检）

```bash
git log --oneline -3          # 应见最近发布/修复提交
git status --short            # 干净（无未提交/未跟踪文件）
pytest tests/ -q              # 206 passed
python -c "import config; print(config.__version__)"
```

## 12. 外部服务依赖

| 服务 | 用途 | 依赖方式 |
|------|------|---------|
| 阿里云 DashScope | qwen3.8 同传 WS（一体化） | `wss://dashscope.aliyuncs.com/api-ws/v1/realtime` |
| 硅基流动 | 分离式 ASR（SenseVoice）+ MT（Qwen2.5-7B / 混元 MT） | OpenAI 兼容协议（`/audio/transcriptions`、`/chat/completions`） |
| 智谱 GLM | 分离式 MT（glm-4.7-flash） | OpenAI 兼容 `/chat/completions` |
| GitHub Actions | CI + Release 自动构建 | windows-latest + Py 3.13，打 tag 触发 release job |

**无其他外部服务**。历史数据/设置/生词库全部本地。
