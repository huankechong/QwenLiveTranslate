"""串行翻译 worker：句子进、译文出（分离式管线的 MT 侧执行器）。

设计（审计定稿 + G-审计 M3 整改）：
- 单线程串行 FIFO（顺序天然正确，无乱序回跳）
- queue maxsize=4：满则丢最旧（宁丢勿积压）
- 入队 >10s 未处理 → 过期跳过（软取消；LCT 的 Cancellation 降级版）
- 每句三段式重试：可重试错误退避 0.5/1.5/4s；auth/quota 立即放弃
- 全部失败 → on_error 上报（不进字幕正文/历史库），不拆会话
- utt_id 贯穿（G-审计 H6）：submit(text, utt_id) → 译文回调带同一 ID，
  console 按 ID 配对原文/译文（丢句不再导致后续全错位）
- stop()：置停止位后【在途译文不再回调】（G-审计 M3：旧版在途译文
  仍 emit，关闭/重启后会串进新会话）；退避等待用 Event.wait 可被打断
- drain(timeout)：等已入队的句子全部处理完（关闭顺序：先停输入→
  flush 入队→drain→stop）
"""

from __future__ import annotations

import queue
import threading
import time

from .mt.errors import TranslateError
from .sigutil import accepts_positional


class TranslationWorker:
    def __init__(self, translator, on_translation, on_error,
                 source_lang: str = "auto", target_lang: str = "zh",
                 max_queue: int = 4, stale_after_s: float = 10.0):
        """translator: 实现 translate(text, src, tgt, is_stale) -> str 的对象
        on_translation: (text, final=True, utt_id=None) 或旧的 2 元回调"""
        self.translator = translator
        self.on_translation = on_translation
        self.on_error = on_error
        self.source_lang = source_lang
        self.target_lang = target_lang
        self.stale_after_s = stale_after_s
        self._trn_takes_id = accepts_positional(on_translation, 3)

        self._q: queue.Queue = queue.Queue(maxsize=max_queue)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._dropped = 0
        # 未处理完的句子计数（队列中 + 在途）——drain 的完成条件
        self._cv = threading.Condition()
        self._outstanding = 0

    # ---------- 对外 ----------
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        with self._cv:   # R18 低-3：重启时清残留计数（上一轮 stop 时队列里
            self._outstanding = 0  # 可能还有未处理的项）
            # R19-M8：并排空残留队列（复用 worker 时旧句不得串进新会话）
            while True:
                try:
                    self._q.get_nowait()
                except queue.Empty:
                    break
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="mt-worker")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        with self._cv:
            self._cv.notify_all()   # R19-M8：唤醒 drain 等待者（旧版多等 0.1s）
        t = self._thread
        if t:
            t.join(timeout=3)

    def submit(self, text: str, utt_id=None) -> bool:
        """入队一句原文；队列满丢最旧再入（返回是否入队）。

        R18 低-3：已 stop 后不再入队（旧版仍会入队并计入 _outstanding，
        但线程已退 → 永不清零，drain 必超时）。"""
        item = (time.time(), utt_id, text)
        with self._cv:
            # R19-M8：stop 检查移入锁内（与 stop 的置位互斥，防检查后
            # 被 stop 抢先、句子入队却无人处理）
            if self._stop.is_set():
                return False
            while True:
                try:
                    self._q.put_nowait(item)
                    self._outstanding += 1
                    return True
                except queue.Full:
                    try:
                        self._q.get_nowait()  # 丢最旧
                        self._dropped += 1
                        self._outstanding -= 1
                    except queue.Empty:
                        pass

    def drain(self, timeout: float = 10.0) -> bool:
        """等已入队的句子全部译完。True=排空；False=超时/已停止。"""
        deadline = time.time() + max(0.0, timeout)
        with self._cv:
            while self._outstanding > 0:
                remaining = deadline - time.time()
                if remaining <= 0 or self._stop.is_set():
                    return False
                self._cv.wait(min(remaining, 0.1))
            return True

    # ---------- 内部 ----------
    def _done_one(self) -> None:
        with self._cv:
            self._outstanding = max(0, self._outstanding - 1)
            self._cv.notify_all()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                enq_t, utt_id, text = self._q.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                # 过期软取消：说话都过去 10s 了这句译文已无意义
                if time.time() - enq_t <= self.stale_after_s:
                    self._translate_one(text, utt_id)
            finally:
                self._done_one()

    def _emit_translation(self, out: str, utt_id) -> None:
        if self._trn_takes_id:
            self.on_translation(out, True, utt_id)
        else:
            self.on_translation(out, True)

    def _translate_one(self, text: str, utt_id=None) -> None:
        delays = (0.5, 1.5, 4.0)
        last_err: TranslateError | None = None
        for attempt in range(len(delays) + 1):
            if self._stop.is_set():
                return
            if attempt > 0:
                # 可被 stop 打断的退避等待（G-审计 M3：旧版 time.sleep
                # 让 stop() 最多白等 4s，关闭流程被拖长）
                if self._stop.wait(delays[attempt - 1]):
                    return
            try:
                out = self.translator.translate(
                    text, self.source_lang, self.target_lang,
                    is_stale=lambda: self._stop.is_set())
                # G-审计 M3：stop 之后在途译文不再回调（否则关闭/重启
                # 窗口里旧会话译文会串进新会话字幕）
                if out and not self._stop.is_set():
                    # R18 低-3：回调异常不能被下面的 except Exception 当成
                    # 翻译 API 网络错误重打 4 次付费接口——单独吞掉
                    try:
                        self._emit_translation(out, utt_id)
                    except Exception:  # noqa: BLE001
                        pass
                return  # 成功（或空结果/已停止静默）
            except TranslateError as e:
                if self._stop.is_set():
                    return
                last_err = e
                if not e.retryable:
                    break
            except Exception as e:  # noqa: BLE001 — 非分类异常按网络类处理
                if self._stop.is_set():
                    return
                last_err = TranslateError("network", str(e))
        # 重试耗尽/不可重试：上报但不拆会话
        if last_err is not None and not self._stop.is_set():
            try:
                self.on_error(f"翻译失败: {last_err.user_message()}")
            except Exception:  # noqa: BLE001
                pass
