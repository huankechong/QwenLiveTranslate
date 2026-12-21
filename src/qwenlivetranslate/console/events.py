"""事件泵、原文/译文 utt_id 配对与延迟计时（自 console.py 拆分）。"""

from __future__ import annotations

import queue
import time

from ..controller import (
    ST_IDLE, ST_CONNECTING, ST_ERROR, ST_RUNNING, ST_STOPPING, ST_RECONNECTING,
)
from ..providers.asr.http_batch import SEGMENT_DROPPED_MARK  # R21-M3：句丢弃对齐 t0

SPEECH_STARTED_MARK = "🎤 检测到语音"
SPEECH_STOPPED_MARK = "… 静音，翻译中"   # 断句判定：真实翻译延迟的计时起点


class ConsoleEventsMixin:
    """controller 事件队列消费、utt_id 精确配对、入库与状态映射。"""

    def _enqueue(self, kind, payload):
        self.events.put((kind, payload))

    def _drain(self):
        drained = 0
        while drained < 50:
            try:
                kind, payload = self.events.get_nowait()
            except queue.Empty:
                break
            drained += 1
            if kind == "state":
                self._on_state(payload)
            elif kind == "status":
                # VAD 状态（检测到语音/静音翻译中）只用于内部分句与计时，不显示
                if payload == SEGMENT_DROPPED_MARK:
                    # R21-M3：ASR 失败/空识别/丢段——丢弃队头断句计时，
                    # 防孤儿 t0 让后续每句延迟虚高（最长 30s）
                    if self._speech_t0_queue:
                        self._speech_t0_queue.pop(0)
                        self._speech_t0 = (self._speech_t0_queue[0]
                                           if self._speech_t0_queue else None)
                elif payload not in (SPEECH_STARTED_MARK, SPEECH_STOPPED_MARK):
                    self.lbl_state.setText(payload)
                    # 连接生命周期消息（断开/重连中/已重连）同步刷字幕窗底部
                    # 状态行——lbl_state 被隐藏，重连等待期（最长约110s）用户
                    # 需在字幕条上看到进度，否则"死了还是在恢复"无从判断
                    s = str(payload)
                    if any(k in s for k in ("断开", "重连")):
                        self.overlay.set_status(s)
                        # G-低：旧条件 `或 "就绪" in s` 不可达（"就绪 · …" 不含
                        # 断开/重连，进不到这一层）——只保留真正的重连成功
                        if "已自动重连" in s:
                            self._set_err("")  # 成功后清残留错误
                if payload == SPEECH_STARTED_MARK:
                    self.overlay.begin_utterance()
                elif payload == SPEECH_STOPPED_MARK:
                    # 延迟计时起点（A 口径）：静音断句 → 翻译完成，
                    # 不含说话时长，与 LiveCaptionsTranslator 同口径。
                    # R19：入队而非单槽覆盖（并发识别多句断句时不串）
                    now_pc = time.perf_counter()
                    # R20-M3：过期清理（>30s 的断句其译文大概率已丢）+ 上界
                    self._speech_t0_queue = [
                        t for t in self._speech_t0_queue if now_pc - t <= 30.0][-16:]
                    self._speech_t0_queue.append(now_pc)
                    if self._speech_t0 is None:
                        self._speech_t0 = self._speech_t0_queue[0]
            elif kind == "source":
                # payload: (speaker, text, final[, utt_id])——旧测试/老调用方
                # 只给 3 元时 utt_id 取 None（走 FIFO 兜底配对）
                speaker, text, final = payload[0], payload[1], payload[2]
                utt_id = payload[3] if len(payload) > 3 else None
                self.overlay.set_source(speaker, text)
                if final and text:
                    # 原文句终：复位段落状态，让下一个 item 的 delta 从
                    # 新段追加而非替换本句（diff 改造前旧实现靠"整段重写"
                    # 碰巧保留了旧句；diff 后必须显式分句，否则新句顶掉旧句
                    # ——只保留一句的回归即此因）
                    self.overlay.finalize_src_utterance()
                    # R20-M3：把断句时刻绑到原文条目（按 ID 配对时延迟精确；
                    # MT 丢句时该 t0 随条目一起被丢弃，不会漂移给下一句）
                    t0 = None
                    if self._speech_t0_queue:
                        t0 = self._speech_t0_queue.pop(0)
                        self._speech_t0 = (self._speech_t0_queue[0]
                                           if self._speech_t0_queue else None)
                    self._pending_srcs.append(
                        {"speaker": speaker, "text": text, "ts": time.time(),
                         "id": utt_id, "t0": t0})
            elif kind == "translation":
                # payload: (text, final[, utt_id])
                text, final = payload[0], payload[1]
                utt_id = payload[2] if len(payload) > 2 else None
                self.overlay.set_translation(text)
                if final and text:
                    self.overlay.finalize_utterance()
                    self._on_sentence_done(text, utt_id)
            elif kind == "error":
                self._set_err(str(payload)[:300])
        # 字幕可见性对齐（字幕窗 —/✕ 或热键路径改动后，按钮态跟随）。
        # R21-M1：淡出中 isVisible 仍 True 但目标是隐藏——不得把按钮拨回
        # 选中态（旧版 80ms 内翻回，用户再点被 Qt 翻成 False 重走淡出）
        shown = self.overlay.isVisible() and not self.overlay.is_fading_out
        if self.btn_caption.isChecked() != shown:
            self.btn_caption.blockSignals(True)
            self.btn_caption.setChecked(shown)
            self.btn_caption.blockSignals(False)

    def _pop_paired_src(self, utt_id=None) -> dict:
        """取与本次译文终稿配对的原文（宁缺勿错配）。

        - 译文带 utt_id（分离式管线，G-审计 H6）：只认同 ID 的原文；
          找不到（MT 丢句/超时/重连清空）返回 {}——旧版 FIFO 会把
          下一句的原文配给这句译文，丢一句后后续全错位。
        - 译文不带 ID（一体化 qwen）：FIFO 取最旧（原有行为）。
        两种路径都丢弃 >30s 的陈旧积压（其译文大概率已丢失）。"""
        now = time.time()
        self._pending_srcs = [p for p in self._pending_srcs
                              if now - p["ts"] <= 30.0]
        if not self._pending_srcs:
            return {}
        if utt_id is not None:
            for i, p in enumerate(self._pending_srcs):
                if p.get("id") == utt_id:
                    return self._pending_srcs.pop(i)
            return {}  # 对应原文已丢/已过期：宁缺勿错
        return self._pending_srcs.pop(0)

    def _on_sentence_done(self, translation_text: str, utt_id=None):
        """一句译文终稿：算延迟 + 配对原文 + 入库 + 刷新角标。"""
        # 延迟 = 静音断句(speech_stopped) -> 译文终稿（A 口径，不含说话时长）
        # R20-M3：优先用配对原文条目绑定的 t0（分离式按 ID 精确）；
        # 无条目（一体化）回退 FIFO 队列/单槽
        src = self._pop_paired_src(utt_id)
        t0 = src.get("t0")
        if t0 is None:
            if self._speech_t0_queue:
                t0 = self._speech_t0_queue.pop(0)
                self._speech_t0 = (self._speech_t0_queue[0]
                                   if self._speech_t0_queue else None)
            elif self._speech_t0 is not None:
                t0 = self._speech_t0
                self._speech_t0 = None
        self._latency_ms = (int((time.perf_counter() - t0) * 1000)
                            if t0 is not None else None)
        self.overlay.set_latency(self._latency_ms)
        # 入库（原文按 ID/FIFO 配对；乱序/缺失时宁可留空也不错配）
        try:
            self._hist_store.add(
                source_lang=self.cfg.get("source_lang", "auto"),
                target_lang=self.cfg.get("lang", ""),
                speaker=src.get("speaker"),
                original=src.get("text", ""),
                translation=translation_text,
                latency_ms=self._latency_ms,
            )
            # 生词本采集（P2：句终自动入生词库，失败不影响主流程）
            # 原文缺失（MT 丢句后按 ID 配对不到）时传空句：不采词但
            # 历史里的译文仍保留（旧版会把错位原文塞进生词本释义）
            if src.get("text"):
                try:
                    from .. import vocabulary as vocab
                    vocab.store().record_sentence(
                        src.get("text", ""), translation_text,
                        source=self.cfg.get("source", ""))
                except Exception:  # noqa: BLE001
                    pass
        except Exception:  # noqa: BLE001
            pass

    def _on_state(self, s):
        m = {
            ST_IDLE: ("开始同传", False),
            # R18-M1：连接期可点「取消连接」——旧版 disabled，15s 握手期
            # 用户完全无法取消（后台化后 controller.stop 已能安全中断连接）
            ST_CONNECTING: ("取消连接", False),
            ST_RUNNING: ("停止", False),
            ST_STOPPING: ("停止中…", True),
            # R21-M2：断线退避期可点「取消重连」（旧版首轮锁死「停止中…」、
            # 后两轮停在 ERROR 无取消入口）
            ST_RECONNECTING: ("取消重连", False),
            ST_ERROR: ("开始同传", False),
        }
        if s == ST_CONNECTING:
            # 新会话建立（含重连）：旧会话的待配对原文与新译文会错配
            # 入库（重连窗口 5-65s < 30s 新鲜度窗口，过滤拦不住）——
            # 连接开始即清空配对队列与延迟计时（第五轮审计 Bug2）
            self._pending_srcs.clear()
            self._speech_t0 = None
            self._speech_t0_queue.clear()
        if s in m:
            text, disabled = m[s]
            self.btn_start.setText(text)
            self.btn_start.setDisabled(disabled)
            if s != ST_ERROR:
                self._set_err("")
