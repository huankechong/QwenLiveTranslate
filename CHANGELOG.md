# Changelog

本项目的显著变更记录于此。格式基于 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本遵循 [SemVer](https://semver.org/lang/zh-CN/)。

## [Unreleased]

## [1.4.0] - 2026-12-26

多引擎大版本：一体化三选一（Qwen / Gemini 4 Live / DeepL Voice Aure v2）+ 分离式全自定义三协议（OpenAI / Anthropic / Gemini 兼容）+ 控制台折叠分组。314 测试全绿。

### P5 控制台折叠分组

治窗口过长（P4 后分离式实测 1000px 超出 800px 屏幕）。新增 `tests/test_p5_collapsible.py` 20 项桩测试。

### Added
- **三卡可折叠**（`console/collapsible.py`：`CollapsibleCard` + `ConsoleCollapseMixin`）：翻译引擎 / API Key / 外观三张卡标题行变折叠头（▶/▼ 箭头 + 组名 + 当前配置摘要），点整行展开/收起；摘要实时刷新（引擎「分离式 · OpenAI→Anthropic · 已配置」、Key「已保存/未配置」、外观「字号 1.0x · 不透明度 90%」），复用 `_key_status` 单一判定口径
- **展开状态记忆**：settings 新键 `ui_collapsed`（进 DEFAULTS 白名单 + `_coerce` 坏值回退），切换即存、重启还原；首次默认引擎展开、API Key/外观收起
- **引擎展开区高度上限**：`_AutoHeightScrollArea` 内容自适应、超 480px 才出纵向滚动条；主窗实测全收起 392px / 仅引擎展开一体化 515px / 分离式 769px（≤800px 屏幕内）
- 折叠头/箭头/摘要/滚动区 QSS 进 theme.py 深浅两套 token；spec 补 `console.collapsible` hiddenimport；门面 `_install_facade` 登记 `CollapsibleCard`（R22-M1）

### Fixed
- 一体化引擎下拉在滚动区内撑宽至 459px 裁切右侧——`QComboBox` 设 `AdjustToMinimumContentsLengthWithIcon`，inner 宽 398px 与 viewport 齐平
- Gemini/DeepL 切分离式时「引擎 Key」行残留 38px——`_sync_engine_visibility` 分离式分支补隐藏 `lab_ikey`/`edit_ikey`

### 已知限制（P5）
- 三卡同时全展开分离式约 1032px 仍超屏（默认态与单卡展开态均达标；全展开是用户显式选择）
- 真机 DPI/字体缩放下折叠头渲染未目验（offscreen 断言通过）

---

### P4 分离式引擎全面自定义化

移除硅基流动/智谱预设与同域 Key 跟随，识别侧 2 协议（OpenAI / Gemini 兼容）、翻译侧 3 协议（OpenAI / Anthropic / Gemini 兼容），端点/模型/Key 彻底独立，老配置自动一次性幂等迁移。新增 `tests/test_p4_custom_protocols.py` 46 项桩测试。

### Added
- **Anthropic 兼容翻译引擎**（`providers/mt/anthropic_compat.py`）：`POST {base_url}/v1/messages`（兼容已带 `/v1` 与尾斜杠归一化），`x-api-key` + `anthropic-version: 2023-06-01`，`max_tokens: 1024`，拼接 `content[]` 中 `type=="text"` 块；`test_connection` 走 `max_tokens=1` 探活；错误分类复用 `mt/errors.py`
- **Gemini 兼容翻译引擎与公共协议辅助**（`providers/mt/gemini_compat.py`）：`POST {base_url}/v1beta/models/{model}:generateContent`（兼容 `/v1beta`、`/v1beta/models` 与 `models/` 前缀归一化），`x-goog-api-key` 头，拼接 `candidates[0].content.parts[].text`；`test_connection` 走 `GET /v1beta/models?key=`
- **Gemini 兼容批量 ASR 适配器**（`providers/asr/gemini_batch.py`）：组合复用 `BatchAsrStream`（VAD/队列/worker/重试骨架），WAV → base64 `inline_data` 喂 `generateContent` 纯转写提示词，含 20MB 请求体上限保护
- **识别侧独立端点/模型输入框**：分离式模式恒显示「识别（端点/模型/Key）」与「翻译（端点/模型/Key）」双三件套，占位提示给出各协议官方端点与模型示例；Key 状态灯须六项全填才亮绿并指明缺哪侧
- **老配置一次性幂等迁移**（`settings.migrate_legacy`）：`siliconflow_sensevoice` → `custom_openai_asr`，`siliconflow_chat` / `siliconflow_hunyuan_mt` / `bigmodel_glm4flash` → `custom_openai`，保留已有 `api_key` / 自定义端点与多档，仅在缺省时补旧默认并写回磁盘；`DEFAULTS` 的 `asr_provider`/`mt_provider` 改为新 id；同用硅基流动且 MT 无独立档时一次性继承 ASR key（此后彻底独立）
- spec `hiddenimports` 补 `providers.asr.gemini_batch`、`providers.mt.anthropic_compat`、`providers.mt.gemini_compat`

### Changed / Removed
- **删除分离式全部厂商预设**：`registry` 移除 `siliconflow_sensevoice`、`siliconflow_chat`、`siliconflow_hunyuan_mt`、`bigmodel_glm4flash`；废弃 `SILICONFLOW_API_KEY` / `ZHIPU_API_KEY` / `GLM_API_KEY` 环境变量回退——分离式全部自定义项无 `defaults`、无 `env_keys`，端点/模型/Key 三项必填
- **删除同域 Key 跟随逻辑**：移除 `providers._apply_same_vendor_key`、`providers._same_host`、`console._same_domain` 以及 `edit_mkey` 只读联动与「自动同步」占位；识别/翻译 Key 各自独立编辑、各自写档
- `OpenAICompatTranslator` / `HttpBatchAsr` 默认 `base_url` 由硅基流动改为空串；`BatchAsrStream.connect` 与 `SeparatedPipeline.connect` 预检补空端点/空模型提示并移除环境变量措辞
- 既有测试中依赖旧预设/同域跟随的用例（`test_ui_smoke`、`test_p3_engines`、`test_r17–r21_audit`）按等价新契约改写，覆盖面不缩水

### 已知限制（P4）
- 新增 OpenAI/Anthropic/Gemini 自定义协议适配仅经桩 HTTP 测试验证，**真实端点连通验证待用户持 key 实测**

---

### P3 多引擎扩展

新增 Gemini 4 Live Translate 与 DeepL Voice（Aure v2）两个一体化引擎 + 自定义 OpenAI 兼容翻译引擎。新增 28 项 P3 桩测试。

### Added
- **Gemini 4 Live 同传（一体化）**：Google Gemini Live API v1beta WebSocket（`gemini-4-live-translate` 模型），语音直进模型出双语字幕（纯字幕模式，不生成音频）；inputTranscription/outputTranscription 增量累积、turnComplete 终稿；goAway 优雅断开走自动重连；Key 用 AI Studio `GEMINI_API_KEY`（引擎卡片「引擎 Key」框或环境变量）
- **DeepL Voice 同传（一体化，Aure v2）**：DeepL Voice API v3——HTTP 建会话拿 streaming_url+token 再 WS 推流；source/target_transcript_update 的 concluded+tentative 流式刷新；`:fx` 免费层 key 自动走 api-free 域；**手选源语言（非 auto）时服务端自动启用 Aure v2 加速**，UI 在 DeepL+自动检测时给轻提示（不强制）；Key 用 `DEEPL_AUTH_KEY`
- **自定义翻译引擎（分离式 MT）**：「自定义（OpenAI 兼容）」预设——选中才显示端点/模型输入框，用户自填 base_url/model/api_key（三项必填，无环境变量回退、不回落硅基默认）；适配 DeepSeek、本地 Ollama/vLLM 等任意 OpenAI 兼容端点
- **一体化引擎下拉**：翻译引擎卡片新增引擎选择（Qwen / Gemini 4 Live / DeepL Voice），选谁显示谁的「引擎 Key」框（Qwen 仍用通用 API Key 框）；Key 状态灯按所选引擎判定
- spec hiddenimports 补 `providers.gemini_live` / `providers.deepl_voice`

### 已知限制（P3）
- 两个新引擎仅经协议层桩测试验证（假 WS 流），**真实连通验证待用户持 key 实测**；DeepL Aure v2 需固定源语言且语言对在其支持列表（en/de/fr/es/ja/ko 等）

## [1.3.0] - 2026-12-22

架构重构版：src/ 包化 + God-class 拆分（行为零变化），重构审计修复与文档同步。220 测试全绿。

### Changed
- **src/ 包布局**：39 个平铺运行模块移入 `src/qwenlivetranslate/` 包；main.py 留根（源码模式注入 src/）；spec pathex=src + 36 hiddenimports；tests/conftest 注入 src/
- **console.py（1489 行）拆为 console/ 包 6 模块**（ui/theme_sync/engine_card/events/actions mixin 组合，129–409 行）；**overlay.py（822 行）拆为 overlay/ 包 4 模块**（streaming/geometry/animation，78–412 行）；controller.py 未拆（仅相对导入）
- 目录归类：HANDOFF/MIGRATION → docs/、make_icon → tools/、wav 样本 → samples/；构建产物清理（build/__pycache__/.pytest_cache）
- API Key 提示行精简（删优先级前半句，保留「key 仅存本机 settings.json」）

### Fixed（重构审计 R22，neon-xhigh 复审，1 中 3 低）

### Fixed
- **包门面 monkeypatch 转发**：console/overlay 门面装 ModuleType 子类拦截 setattr/delattr，重导出符号的打桩自动同步源子模块（恢复单文件时代语义；旧版门面打桩静默失效，mixin 仍用子模块旧绑定）
- console 包残留不可达 `__main__` 死入口删除（main.py 是唯一入口）
- spec datas 去冗余：config.py/theme.py 已编入 PYZ，不再重复打包明文（app.ico/freq_words.txt 运行时实读保留）
- 补路径解析分支回归断言（源码 parent×3 / frozen exe 旁 / _MEIPASS 词表 / 图标路径公式），防止将来改包层级写错层数测试不报警
- 文档同步 src/ 布局（CLAUDE.md 红线/命令、README 双语目录树、CONTRIBUTING 布局约定、HANDOFF §3、MIGRATION 路径）

## [1.2.1] - 2026-12-20

稳定性大修：五轮独立第三方审计（Gemini helium/neon 系列）累计修复 19 高 / 52 中 / 数十低危问题——会话生命周期状态机重做（收尾引用计数 + 握手可取消 + 原子复活 + 可取消重连）、多引擎 key 解析统一、settings 深校验与锁序加固、字幕交互与生词本体验修正。206 测试全绿。

第五轮独立审计（Gemini gemini-4-neon-xhigh 深思考，实跑 176 测试+内存复现）5 高 / 8 中 / 低危修复（R21）。

### Added
- **ST_RECONNECTING 状态**：断线退避期 UI 显示可点的「取消重连」（旧版首轮锁死「停止中…」5s、后两轮停在 ERROR 无取消入口共 60s）；每轮重连失败回 RECONNECTING，仅次数耗尽落 ERROR

### Fixed（高）
- **握手可取消**：`LiveTranslateClient` 新增 `_connect_done` Event（session.updated/ws 关闭/ws 错误/abort/close 均唤醒）——401/DNS 秒败不再白等 15s、真实错误不被「连接超时」文案覆盖；controller 锁内登记在途 `_connecting_client`，stop/restart 锁外 close 立即中断握手（旧版取消连接/关窗冻结 15s）
- **`settings.load()` 深拷贝 DEFAULTS**：旧版浅拷贝让嵌套 dict 与全局共享引用，mutate/UI 就地写脏化全局默认，文件缺失回退时泄漏旧数据（跨配置/跨测试污染）
- **AB-BA 锁序死锁**（R20-L8 回归）：`_freq_cutoff` 的 `st.load()` 移出 `_FREQ_LOCK`；`invalidate_freq_cache` 从 `save()`（持 `_RW_LOCK`）移到 update/mutate 释放锁后触发——后台 record_sentence × 主线程改设置并发不再死锁（50×50 探针验证）
- **`_connect` 原子化**：build_engine 后登记计数前校验 token（build 期间被取消不再开采集器）；取消分支锁内只记布尔、锁外 close/stop（回退 R18 锁外收尾原则的回归）；capture.start 失败补 client.close；Thread.start 失败清脏字段
- **stop/restart 收口**：stop 无资源等待分支置 IDLE 前必须 token 匹配且 active==0；restart 在 CONNECTING 中断在途握手后走 wait_then_start（不再虚增计数立即递减）；所有复活路径走 `_atomic_start`（同一锁内推 token+置 CONNECTING 再锁外 _connect，消除三处解锁再 start 的 TOCTOU 复活窗口）

### Fixed（中）
- **淡出三连**（R20-M5 回归）：finished 槽先清 `_fade_hide_on` 再 hide；`is_fading_out` 同时校验动画 Running；`_drain` 按钮对齐排除淡出中；热键把淡出视同已隐藏可撤回
- **孤儿 t0**：ASR 失败/空识别/队列丢段发 `SEGMENT_DROPPED_MARK`，console 收到即丢队头计时（旧版只修 MT 丢句，杂音误触发仍让后续延迟虚高最长 30s）
- **MT 侧连接预检**：`SeparatedPipeline.connect()` 对称校验翻译 key/https（跨厂商漏填 key 不再照常 RUNNING 逐句 401；本机回环无 key 服务放行；测试桩鸭子类型兼容）
- **key 语义统一**：同域 MT 严格跟随 ASR key 含空值（清空 ASR 后残留旧 key 不再隐形生效）；跟随逻辑统一到 `_resolve`（测试连接/状态灯同口径）；`_profile_key` strip；一体化状态灯顺序对齐 `_resolve` 实际优先级（档→env→顶层）+ 提示文案同步
- **生词本**：中英混排先按 CJK 切段再提词（「用Python写代码」不再整段入库）；search 查询词 casefold（'Élève' 能搜到 'élève'）
- **`_restart_if_running` IDLE 早退**：空闲期改设置不再消耗节流门/挂 3.2s 定时器（旧版开播刚连上被无故重启）
- **测试假绿重写**：close 期 HTTP 断言改 `calls==1`（旧版 `<6` 在 maxsize=3 下数学恒真）且 gate 到 close 后才放；worker 重启提交 3 条保证队列残留；scroll timer 测试设 WA_DeleteOnClose+deleteLater 真销毁

### Fixed（低）
- `response_id:null` 口径统一加清理；item_id/response_id 非 str 防御；env key strip；QwenEngine 探活校验 ws_url
- controller 锁内磁盘读移出（start/_atomic_start/重连循环）；`_op_pending` 加锁；WM_EXITSIZEMOVE 先停防抖定时器；落盘/拖动同步 cfg 坐标；隐藏态裁剪仅按句数
- capture.stop_stream 异常不跳过 close；同 host 不同端口不误判同厂商（_same_host 比主机+端口，console 同口径）；ASR 状态回调移出 gate 锁；translate 使用 is_stale 跳过过期句；history CSV ts=None 保护；settings.save 单独调用持锁 + update 入参过 _coerce；theme.history_qss 补 QLineEdit（深色搜索框）；start.bat key 缺失改提示不阻断

第四轮独立审计（Gemini gemini-4-neon-high，换模型独立视角）3 高 / 10 中 / 低危修复（R20）。

### Changed（架构）
- **会话收尾状态机重做**（按审计建议，替代 R19 单 Event）：`_teardown_active` 引用计数 + Condition——只有实际接管资源的收尾者才计数；空资源 stop 只推进 token 表达取消意图，绝不提前解除别人的收尾；`_connect` 私有 client/capture（安装前 stop 摸不到）自行登记计数，新 start 必须等旧握手释放；等待上限统一 35s（≥ 分离式 close 真实上限 ≈26s，正常 13s 尾句不再误报关闭超时）；restart-wait 超时显式落 ERROR（不再静默卡死「停止中…」）；断线清理置 STOPPING 并计入收尾；start 等待后二次校验 token（被取消的 start 不再开采集器占麦）

### Fixed（高）
- **生词窗关闭后永久打不开**（R19 回归）：`WA_DeleteOnClose` 销毁后 Python 包装仍在，`isVisible()` 抛 RuntimeError 且引用永不清空——绑 `destroyed` 清引用 + 全路径（主题/标题栏/关窗）防失效引用
- **同厂商切换 MT 预设后 key 丢失且输入框锁死**（R19 回归）：解析层同域 MT 恒跟随 ASR 档 key（`_build_separated` 内回退，无写盘副作用）——切混元/切回 chat/残留旧 key 三路径全兜住；跨厂商严格隔离不变，MT 独立 key 不被空 ASR 覆盖

### Fixed（中）
- `BatchAsrStream.close()`：`_drain_tail` 先于 `_closing` 置位 + worker 读两标志持 gate 锁（消除丢尾句窗口）；断句状态移到入队时发（延迟口径含 ASR 排队耗时）
- Key 状态灯按引擎模式分支（文案与颜色同源）：分离式不再被顶层 DashScope key 劫持文案、ASR/MT 分别判缺哪侧、同域 MT 跟随口径与解析层一致；一体化查档内 key；切模式/预设即刷灯
- 延迟计时：t0 绑定原文条目（按 ID 精确），丢句/空识别不再让队头永久滞留导致整场延迟虚高；队列 30s 过期 + 上界 16
- 启停操作序号化：旧线程结束不得清掉新操作的防连点守卫；启动瞬间点「取消连接」正确发 stop（旧版被守卫静默吞掉）
- 淡出前半段「显示字幕」撤回不再被防抖吞掉（overlay 暴露 `is_fading_out`）
- 字幕窗拖拽按【鼠标全局位置】查目标屏——可以拖到副屏了（旧版按窗口中心查屏并钳制，永远越不过屏边界）
- settings 配置档已知字符串字段（api_key/base_url/model/ws_url/voice/prompt/language）强制 str——`api_key:12345` 不再启动即崩
- `ws_url` 校验统一走 `netutil.is_secure_ws_url`（补齐反斜杠把戏与 CRLF 拦截）
- MT `test_connection`：非 dict JSON 不再假绿、`data:null` 不再误报网络异常
- 测试清理：R19 遗留的 `RECONNECT_BACKOFF` 先直改再 monkeypatch 污染、`or True` 恒真断言、closeEvent drain 无入库断言、key 灯只测布尔不测文案——全部修正

### Fixed（低）
- 错误行统一 `_set_err`（文案与颜色同源，测试连接成功后运行时报错不再显示绿色）；探活线程关窗后 emit 防 RuntimeError
- 纯空白首帧不写空 span；句间智能空格认 Unicode 字母（德 ü/法 é/西 ñ，排除 CJK）
- `item_id:null` 口径统一；`_compose_ws_url` 用 urlsplit+parse_qsl 精确替换 model（`other_model=` 不再误命中）
- 自定义 prompt 非法花括号 → permanent（不再当网络错重试 4 次）；历史窗启动双 refresh 去重；词频缓存加锁；no_network 的 connect_ex 放行回环

第三轮独立审计（Gemini gemini-helium-xhigh，实跑测试+边界复现）3 高 / 9 中 / 低危修复（R19）。

### Fixed（高）
- **utt_id 配对真正贯通**：`controller._wire_callbacks` 的回调签名补上可选 `utt_id`（旧版 3/2 元签名使 SeparatedPipeline 的签名探测判 False，utt_id 进 controller 前被剥离——分离式实际仍走 FIFO，丢句即错配；补经 SessionController 的端到端回归测试）
- **`_resolve` 空配置档语义**：调用方显式带 `provider_configs`（含 `{}`）一律以内联为准不读盘；`settings.resolve_provider_cfg` 不再预填顶层 key——环境变量 `DASHSCOPE_API_KEY` 恢复覆盖旧顶层 key 的能力，结果不再随无关引擎是否存在而反转
- **settings 重复定义段删除 + NaN 砖化修复**：`_RANGES/_clean_*` 重复两遍的问题清除；嵌套配置档里的 NaN/Inf 浮点被丢弃（旧版会让 `allow_nan=False` 的 save 永久静默失败，此后所有设置改动丢失）；save 失败输出 stderr 告警

### Fixed（中）
- 多屏位置恢复按记忆坐标查实际所在屏（`screenAt`/遍历 screens），不再被 init_ui 先取到的主屏矩形挡回
- 会话收尾串行化：`_teardown_done` 事件统一 stop/restart/断线清理三条路径；新 start 等上一轮收尾完成才动音频设备；`restart()` 在 ST_STOPPING 下登记"收尾后重启"而非并发开新会话；断线重连清理先 join 推流线程
- `realtime_client`：`transcription.failed` 的 `error:null`、非字符串 delta/text 防御；`session.finished` 判 ws 非 None；`ws_url` 仅放行 wss://（回环 ws:// 例外）；model 名 URL 编码
- console：启停连点守卫（`_op_pending`，state 仍 IDLE 时不再塞第二个 ctrl-start）；同域判定改按【生效 base_url 主机名】（urlsplit，含档内自定义端点与 user@host 把戏）；同厂商时「翻译 Key」框只读；closeEvent 只 join stop/restart 线程且退出前完全排空事件队列；`_on_engine_test` 深拷贝 cfg
- 分离式 key 状态灯不再被顶层 DashScope key 误导；档查询拆出无副作用只读版
- `BatchAsrStream`：入队与关闭置位/投哨兵共用 gate 锁；两阶段收尾（先 flush 尾句并限时处理已入队段，再放弃余段投哨兵）——关闭期不再逐段打满 HTTP；`on_speech_started` 受 `_closed` 门控；`test_connection` 校验 JSON 对象
- `TranslationWorker`：submit 的 stop 检查移入锁内；stop 唤醒 drain 等待者；复用 start 排空残留队列
- `_resolve` 纯空白 model/base_url 不覆盖 defaults

### Fixed（低 / 文档 / 测试）
- `overlay.lbl_status` 设 PlainText；字幕文本换行归一为空格（防 HTML 折叠与 diff 错位）
- `history._safe_cell` 删 \t/\r 死分支（lstrip 判定已覆盖）；语种列同样过防注入
- 引擎模式下拉回显屏蔽信号（分离式启动不再无谓重写 settings.json）；眼睛图标绘制去重（统一 _apply_theme）；`_on_key_edited` 值未变早退；明/掩码切换联动引擎 Key 两框；生词窗 WA_DeleteOnClose；DWM 标题栏三处重复收敛 + 子窗口初开即同步；历史窗 retheme 重刷原文列颜色；延迟计时改 FIFO 队列（并发识别不串句）
- `netutil`：显式默认端口与缺省视为同源（:443 不再误拒）；坏端口安全拒绝不抛 ValueError；is_secure_url 拒 CR/LF
- `vocabulary`：词表 open 用 with；缓存注释与实现对齐；Anki TSV 转义 & < >（防 Anki 按 HTML 吞原文尖括号）
- `ci_judge`："no tests ran" 只查汇总行（测试 stdout 同形字面量不再误判红）；group(2) 为 None 防御
- ASR 缺 key 提示的 env 名按注册表动态取；theme 死赋值清理
- 测试：`RECONNECT_BACKOFF` 全部 monkeypatch 还原；mkdtemp 泄漏改 tmp_path；弱断言（or→and、恒真式）修正；未用变量清理
- README 双语：延迟口径改 speech_stopped、Key 文案同步「识别/翻译 Key」、隐私声明补硅基流动/智谱；HANDOFF key 回退描述与实现对齐；.gitignore 补 *.xlsx / vocabulary_*.txt / *.tmp

第二轮独立审计（Gemini gemini-helium-xhigh）2 高 / 10 中 / 低危修复（R18）。

### Fixed（高）
- **跨厂商 Key 泄露 + 分离式预设静默回落**：`_resolve` 现以 registry `defaults` 打底（智谱 GLM / 混元 MT 预设的 model/base_url 真正生效）；key 回退链改为「档内 key → 该厂商 env_keys → 仅 qwen 回退顶层 api_key」——顶层存过 DashScope key 时不再把它发给硅基/智谱，也读得到 `ZHIPU_API_KEY` / `SILICONFLOW_API_KEY`；支持 cfg 内联 `provider_configs`；控制台新增**「翻译 Key」独立输入框**（跨厂商组合可分别填 key，同厂商自动跟随）
- **会话状态机并发竞态**：`_connect` 收尾（`client.close()`/`capture.stop()`）移出锁外且只在 token 仍归属本尝试时才置回 `ST_IDLE`（不再把刚起的新会话误杀）；`stop()` 在任何状态都推进 token（restart 关闭中用户点停止 → restart 不再复活会话）；`restart()` 收尾后校验 token 才决定是否重启；失败分支的 `error` 事件随 token 校验；`AudioCapture(...)` 纳入 `try`

### Fixed（中）
- 连接期按钮改为**「取消连接」且可点**（旧版 disabled，最长 15s 无法取消）；`closeEvent` 先 join 在飞的后台启停线程（不再丢分离式 drain 中的末句入库）
- `BatchAsrStream`：`on_source` 用 `_safe` 包裹 + worker 外层 `try/except`（回调抛异常不再杀死识别线程）；`_closing` 后拒收新段（不再插到哨兵之后被遗弃）；`dropped` 自增加锁；`stop()` 先 join 推流线程再关引擎
- 一体化引擎透传配置档的 `model` / `ws_url` / `voice`（`LiveTranslateClient` 支持 `model`/`ws_url` 参数，`ws_url` 自动拼/替换 `model=`）；`realtime_client` 对 `session:null`、`delta:null`、`error:null`、非对象 JSON 防御；`_send` 失败在已关闭后静默
- `settings` 深校验：数值范围夹紧 + `NaN/Inf` 拦截 + `provider_configs`/`provider_indices` 嵌套元素清洗；`load()` 持可重入锁；`save()` 遇 `PermissionError` 短退避重试 3 次、`allow_nan=False`
- Key 编辑：未实际编辑（`isModified()==False`）且值未变时不再因失焦覆盖同域 MT 档里另填的 key
- 多屏钳制下界改 `screen.left()/top()`（副屏在主屏左/上方时负坐标位置不再被拉回 0）
- WASAPI loopback 按设备原生 `maxInputChannels` 打开（不再钳 1..2；5.1/7.1 设备可用），下混支持任意声道
- 生词提取先 NFC 归一（NFD 形式的 `élève` 不再被切碎）；档位缓存键加 `size` 且 `save()` 后主动失效（消除 NTFS 时间戳同刻碰撞）
- `is_secure_url` 改 `urlsplit`（`https://` 无主机名、反斜杠把戏不再放行）；新增 `safe_urlopen` 禁止跨源/降级重定向（防 Bearer key 被 302 带到 http）；Authorization 头统一清 CR/LF

### Fixed（低 / 安全 / CI / 文档）
- 翻译 worker：外部回调异常不再被当作网络错重试 4 次；stop 后 `submit` 拒收、`start` 清零计数
- `QLabel` 统一 `Qt.PlainText`（网关 HTML 报错/搜索词不再被渲染成富文本）
- CSV/xlsx 导出：前导空白后跟 `=+-@` 也加 `'` 前缀；xlsx 前剔除 XML 非法控制字符
- 生词本：候选为空不拿锁不 commit；`cutoff=0` 时 `purge_common()` 仍清停用词；`store()` 返回类型补 `_NullVocab`
- 主题切换：眼睛图标按当前明文/掩码态保持；`_key_color`/`refresh_key_status` 识别分离式引擎 key 与各厂商 env；key 已配置时状态灯变绿；确认对话框/继电器挂 parent；语言/引擎下拉值未变不写盘不重连；生词窗重开刷新 + DWM 标题栏联动；清空搜索框回车回最近列表；`history_view` 定时器绑 `self`
- 空首帧（`text=""`）不写空 `<span>`（避免后续增量继承默认色）；VAD `_flush` 复位 `_silence_run`；`capture.start` 失败释放 PyAudio；`ci_judge` 锚定 `in X.XXs`；release 脚本随机 `CHANGELOG_` 分隔符；`test_connection` 非 JSON 响应单独报错
- 清理未使用导入与死代码（`clean_multipart_quoted` 等）；`tests/test_r17_audit.py` 去掉重复的测试类与恒真断言；README 修正（"不存 key"表述、手工打包命令补 `freq_words.txt`、目录树补生词本/CI/交接文档）、英文 README 延迟快捷键表述；HANDOFF 行数与目录同步

第三方审计（Antigravity/Gemini）6 高 / 15 中 / 若干低问题的系统性修复（R17）。

### Fixed（高）
- **流式字幕前缀 diff 真生效**：此前拿带 `</span>` 的完整快照比前缀恒不匹配，每帧都退整句重写；改比转义体 + `insertText` 增量追加（保留实体与前导空格）
- **隐藏→显示字幕条崩溃**：`QPropertyAnimation` 结束后对象被 Qt 删除，再次 `stop()` 抛 RuntimeError；改复用同一动画对象
- **启停不再冻结界面**：主线程同步 `ctrl.start()/stop()`（connect 最长 15s、分离式关闭还要等在途 HTTP）→ 后台线程 + 即时按钮反馈
- **分离式关闭丢末句译文**：关闭顺序改为 停输入 → VAD flush 入队 → drain 在途译文 → 停 worker；VAD 回调移出锁外
- **编辑引擎 Key 不再回滚其它设置**：整包快照写回（无锁）→ `settings.mutate()` 持锁局部改；按 `provider_indices` 写当前档；值不变不触发重连
- **`start()` 失败分支补齐令牌校验**：用户已停止/重启的旧尝试不再把状态覆盖成 ERROR
- **分离式原文/译文错配**：引入递增 `utt_id` 贯穿 ASR→MT→入库，丢句后不再连锁错位（一体化路径仍走 FIFO 兼容）

### Fixed（中）
- `response.text.done` 带 `text` 时聚合字典不清理（长会话内存泄漏）
- 批量 ASR 改为后台 worker 线程 + 有界队列（满丢最旧）；429/5xx 也参与退避重试；无 key / 非 https 端点 connect 即失败
- 翻译 worker：stop 后在途译文不再回调；退避等待可被 stop 打断；新增 `drain()`
- 翻译响应 `content: null` 不再抛 TypeError 误触发重试（归为 permanent）
- 握手期 `close()` 也关闭 WS；主动关闭后的迟到错误不再上报
- 自动重连原子化（token 推进与 CONNECTING 置位同锁完成，不再闪 IDLE）
- 生词窗：搜索态删除保留查询词；行 id 走 UserRole；主题跟随主窗
- 生词提取 Unicode 感知：`Mädchen`/`élève`/西里尔词不再被截断；中日韩明确不采集
- 一体化 `build_engine` 统一走 `_resolve()`（配置档/环境变量生效）
- 定时器绑定窗口生命周期（`QTimer.singleShot(…, self, …)`）；纯移动窗口不固化高度；宽度钳制与窗口约束同口径
- 降级空实现接口补齐（`_NullStore.export_xlsx` / `_NullVocab.purge_common`）
- 测试全隔离：settings/历史库/生词库指向用例专属 tmp；探活用例拦截外网
- `.gitignore` 补 `vocabulary.db-shm/-wal`、`crash.log`、`pytest_out.txt`
- WASAPI loopback 按设备声道数打开并下混单声道；整数倍重采样改组均值

### Fixed（低 / 安全 / CI）
- CSV/xlsx 导出防公式注入（`= + - @` 前缀加 `'`）；Anki TSV 转义补 `\r`
- 自定义 `base_url` 拒绝非 https（本机回环放行）；multipart 字段清 CR/LF 防头注入
- 主题图标 PNG 改进程私有临时目录（退出清理），不再写固定名到 %TEMP%
- `settings.load()` 字段类型校验；`_base_dir()` 结果缓存（不再每次探测写盘）
- `ci_judge.py` 只看最后一行汇总判绿；CI release job 统一 checkout@v5
- `_on_engine_test` 继电器改模块级单实例；切换预设刷新 key 回显；节流后重连刷新节流门；不可达的"就绪"分支清理
- `HANDOFF.md` 刷新（目录树去重 / 测试数 94 / 多引擎现状）

## [1.2.0] - 2026-10-08

生词本时代：听课自动攒生词，Anki 一键导入，智能去噪。

### Added
- **生词本**：同传句终自动分词采集，SQLite 落库（word/出处句/译文/出现次数）；浏览窗支持最近/高频/搜索三视图、删除；**一键导出 Anki TSV**（word + 出处句 + 释义，File → Import 直进牌组）
- **智能去噪（A+B 双层过滤）**：内置通用词频表（google-10000 公开数据集），默认词频前 5000 的已会词自动跳过（实测一节课 1265 词 → 339 真生词，去噪 75%）；档位可调（`vocab_freq_cutoff`，0=关闭）；缩写碎词（don't 切出的 don 等）永久过滤；`purge_common()` 支持存量库一键回溯清洗
- 高频词自动浮现：重复出现的词只计次不重插，按出现次数排序即复习优先级

### Fixed
- 生词窗口无法关闭（构造时误传 parent 被渲染为嵌入式子控件）
- 主窗关闭时生词窗成孤儿窗口、库连接不释放（补齐与历史窗对称的收尾链）
- 重复点击"生词"按钮叠加多窗（改单例聚焦）
- "测试连接"点击无反应（后台线程调 QTimer 被 Qt 静默丢弃，改 Signal 中继）
- 测试连接后 API Key 输入框被"选中"（editingFinished 链上无谓 setText 重置光标；同值不再回写）

### Changed
- 单文件 exe 体积 49MB → 64MB（内嵌词频表）

## [1.1.1] - 2026-10-01

多引擎体验收口：每引擎独立 Key、真连网测试、审计加固。

### Added
- **每引擎独立 Key 输入**：分离式模式引擎卡片内直接填 key（掩码显示），自动写入所选引擎的配置档；同厂商的 ASR/翻译档自动同步，跨厂商严格隔离互不污染
- **测试连接升级为真探活**：一体化引擎直连 DashScope /models 验证 key 真伪（假 key 立即 401），分离式汇总识别+翻译两侧结果；UI 不再触及引擎内部实现

### Fixed
- 跨厂商组合（硅基识别 + 智谱翻译）时 key 串档导致测试连接必然失败的问题（第 12 轮审计 H1）
- 服务端返回非 JSON（网关 HTML 错误页）时被误判为网络错误空耗三轮重试——现归类为永久错误直接放弃（H2）
- VAD 对奇数字节音频帧的协议面防御（M1）

### Known Issues
- 停止同传的瞬间（约 0.2 秒窗口）恰好提交的末句翻译会被静默丢弃——停止语义下可接受，留待后续 drain 优化

## [1.1.0] - 2026-10-01

多引擎时代：除 Qwen 一体化外，新增"分离式组合"模式——硅基流动 SenseVoice 识别 + 3 个免费翻译引擎任选。

### Added
- **多引擎架构**：控制台新增"翻译引擎"卡片——模式切换（Qwen 一体化 ⇄ 分离式组合）、识别/翻译引擎下拉选配、**测试连接**按钮、运行中热切换（3s 节流重连）
- **分离式管线**：能量 VAD 智能分句（自适应噪声底，静音 300ms 断句，超 8s 强切）→ 批量语音识别 → 串行翻译队列（背压丢旧 + 10s 过期取消 + 0.5/1.5/4s 退避重试）
- **翻译引擎预设 ×3（全部免费）**：硅基流动 Qwen2.5-7B / 腾讯混元翻译专用 / 智谱 GLM-4.7-Flash；OpenAI 兼容协议一个实现全盖（DeepSeek 等可自行填档接入）
- 引擎 key 三级回退：配置档 → 通用 API Key → 环境变量（`SILICONFLOW_API_KEY` / `ZHIPU_API_KEY`）
- 翻译失败智能处理：key 无效/余额不足立即放弃并提示（不重试不刷屏），网络错退避重试，单句失败不影响后续（不再拆会话）

### Fixed
- 崩溃不再"无声消失"：未捕获异常写入 crash.log 并弹窗提示（R11-H1）
- exe 放入 Program Files 等只读目录时配置自动迁移 %APPDATA%（R11-M1）
- PySide6 依赖加上 <7 上界（防大版本破坏性升级）

### Changed
- 原文/译文块高度分配改为保底优先级算法（拖小窗口时译文先让路，原文保住行数）

## [1.0.5] - 2026-09-24

原文区显示行数修复：窗口较矮时原文不再只剩一两句。

### Fixed
- 原文区只剩一两句（用户实测）：三层根因叠加修复——
  ① resizeEvent 的旧布局逻辑覆盖 apply_cfg 的分配（现只处理拖大，译文保底校验后延迟执行）
  ② 空间不足时按比例削减击穿原文保底（现按优先级退让：原文2行+译文2行 → 原文2行+译文1行 → 各1行，译文先让路）
  ③ 窗高物理装不下"两块各一行"时自动撑高（bare_min 护栏，不再硬塞挤压）
- 滚动到底改为布局完成后执行（消除新句首行被遮）

## [1.0.4] - 2026-09-23

字幕显示修复：折行长句不再遮挡顶部行；README 与实现全面对齐。

### Fixed
- 长句折行时顶部行被遮挡（用户实测"原文第二行遮第一行"）：`display_sentences` 只限句数，折行句占多显示行导致保留内容超出视口。现按**显示高度**双层裁剪（句数 ≤ 上限 且 文档高 ≤ 视口），任何行不再被滚出视野；单句超视口时保底不裁（句内滚动始终显示最新内容）
- 流式滚动到底改为布局完成后执行（此前 `setValue(max)` 拿到的是排版前的旧上限）
- README 双语与实现同步：xlsx 导出 / providers 架构层 / 字幕淡入淡出与零闪烁流式特性如实呈现

## [1.0.3] - 2026-09-22

字幕体验专项 + 两轮审计加固 + 引擎抽象层（为多模型铺路）。

### Added
- 字幕条淡入淡出过渡（显示 150ms / 隐藏 120ms，快速来回切换无状态错乱）
- 流式字幕前缀 diff 追加：高频 delta 只追加新增尾部，不再整段重写（消闪烁）
- 历史导出真 Excel（.xlsx，真日期单元格 + 样式列宽；CSV 仍可选）——修复 Excel 区域设置导致的显示错乱
- 多引擎抽象层（providers/）：统一引擎门面 + 显式注册表 + 通用推流循环，qwen 无缝迁入，为后续多模型支持铺路（对用户无感）

### Fixed
- 字幕条拖小时原文/译文互相重叠：文本块高度分配补"缩小"分支，各保底一行
- 原文多句只保留最后一句的回归（流式改造后句终需显式分段）
- 原文字号 13→15px 基准（视觉层级保留：译文 17px）
- settings.json 原子写盘（temp + os.replace）：崩溃/断电不再导致配置清空
- 长会话内存缓慢增长：ASR 失败 item 与中断 response 的聚合字典泄漏清理
- 全局热键注册失败静默：现在在控制台可见提示（按钮仍可用）
- 引擎构建异常不再崩 start 线程（落入 ERROR 态）；settings 并发读写加锁

### Changed
- 推流循环引擎无关化（协议信封内收进 client.push_audio）

## [1.0.2] - 2026-09-21

（本段补记——v1.0.2 发布时 CHANGELOG 漏更。）历史导出升级为 Excel（.xlsx）真日期单元格格式。

### Added
- export_xlsx：时间列为真 datetime 单元格（yyyy-mm-dd hh:mm:ss）+ 表头样式 + 列宽预设；导出对话框默认 .xlsx，CSV 仍可选

## [1.0.1] - 2026-09-20

第五/六轮审计修复（含退出与重连场景的数据完整性）。

### Fixed
- 退出时最后一句译文静默丢失：closeEvent 现在先停事件泵并 drain 完队列再关历史库
- 断线重连窗口（5-65s）内旧会话原文可能被新会话译文错配入库：进入连接态即清空配对队列与延迟计时
- 意外断线时"连接断开"提示双发导致字幕窗状态行闪烁：统一由重连引擎单点发布（含退避进度）
- ERROR 态下 restart 走完整收尾绕路：现与 IDLE 同路径直达重连
- 句子裁剪起点理论负偏移：前移量加 0 下界钳制，防裁剪窗口错位
- close() 在从未连接时不再起多余收尾线程；close 后迟到的服务器消息不再污染新会话
- restart() 的 0.6s sleep 竞态窗：改为锁内原子换持
- 连接期间点停止后会话自行复活（启停竞态）；连接超时后 WebSocket 幽灵线程
- 停止时误报"音频读取失败"；主动停止被误报"连接断开"；重连进度现显示在字幕窗状态行

### Added
- 会话边界回归测试（退出 drain / 配对队列清理），累计 26 用例

## [1.0.0] - 2026-09-20

首个公开版本（对应 git tag `v1.0.0`，含 Release exe）。

### Added
- 实时双语字幕：Qwen3.8-LiveTranslate-Flash-Realtime（DashScope WebSocket）
- 麦克风/系统声音（WASAPI loopback）双来源，16kHz 重采样
- 悬浮字幕窗：连续速录、句数裁剪、拖拽/边缘缩放+位置记忆、点击穿透、延迟角标
- 深/浅双主题（QSS token 引擎）、翻译历史（SQLite+CSV 导出）、全局热键
- 图形控制台：来源/语种/启停/外观实时调节、API key 管理
- 断线自动重连：意外断开后指数退避重连 3 次（5s/15s/45s），重连期间可被用户操作打断；次数用尽落入可见错误态；重连进度显示在字幕窗
- 多屏支持：字幕窗按所在屏幕（而非主屏）钳制位置与宽度
- 测试套件（pytest，offscreen 无头可跑）：controller 生命周期/竞态回归、UI 冒烟、历史存储，共 24 用例
- CI（GitHub Actions）：push 跑测试 + 构建 exe artifact；打 `v*` tag 自动发布 Release

### Fixed
- 连接期间点"停止"后会话可能自行恢复运行（启停竞态）
- 连接超时后 WebSocket 线程残留（幽灵会话）
- 停止时控制台误报"音频读取失败"
- 主动停止被误报"连接断开"
- 历史窗刷新每行读取一次 settings.json（500 行=500 次磁盘读）
