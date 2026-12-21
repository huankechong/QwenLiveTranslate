"""会话控制器：管理 采集+WS客户端+推流线程 的完整生命周期，供 UI 调用。

UI 线程 <-> controller 全部经回调/信号交互，不阻塞。

收尾状态机（R20-H2 重做，替代 R19 的单 Event）：
- `_teardown_cv`（Condition，复用 `_lock`）+ `_teardown_active` 引用计数：
  只有【实际接管资源】的收尾者才计数；空资源的 stop 只推进 token 表达
  "取消意图"，绝不提前解除别人正在进行的收尾。
- 三类收尾者：① stop()/restart() 接管已安装会话；② _connect() 作废/
  失败路径清理自己私有的 client/capture（安装前资源不在 self 上，
  stop() 摸不到——必须自己计数，否则新 start 会与旧握手并发抢麦）；
  ③ 断线重连的旧会话清理。
- 等待者（start / stop 复入 / restart-wait）用 `_wait_teardown(timeout)`：
  超时返回 False 由调用方显式落 ERROR/IDLE，绝不静默卡死 ST_STOPPING。
- 超时口径：TEARDOWN_WAIT_S=35 ≥ 分离式 close 真实上限
  （ASR 15+2 + worker drain 6 + stop 3 ≈ 26s）+ 余量，正常 13s 尾句
  不会误报"关闭超时"。
"""

from __future__ import annotations

import threading
import time

from . import settings as st

from .capture import AudioCapture
from .providers import build_engine
from .providers.engine_io import engine_push_loop

# 会话状态
ST_IDLE = "idle"
ST_CONNECTING = "connecting"
ST_RUNNING = "running"
ST_STOPPING = "stopping"
ST_ERROR = "error"
ST_RECONNECTING = "reconnecting"   # R21-M2：断线退避期（UI 可「取消重连」）

# 等待收尾完成的上限（秒）。必须 ≥ 分离式 close 的真实上限（≈26s）：
# BatchAsrStream 阶段1 15s + 阶段2 2s + TranslationWorker.drain 6s + stop 3s。
TEARDOWN_WAIT_S = 35.0


class SessionController:
    def __init__(self, on_event):
        """on_event(kind, payload)：kind in source/translation/status/state/error
        source payload=(speaker,text,final[,utt_id])；translation=(text,final[,utt_id])"""
        self.on_event = on_event
        self.state = ST_IDLE
        self._client = None  # providers.LiveEngine | None（门面类型，第8轮审计L2）
        self._capture = None
        self._push_thread = None
        self._stop_flag = None
        self._lock = threading.Lock()
        # start 尝试令牌：stop/新 start 递增后，仍在连接中的旧尝试作废
        # （防"停止后会话自己连上"竞态，2026-09-20 审计抓到）
        self._start_token = 0
        # R20-H2：收尾引用计数 + Condition（替代 R19 单 Event 的四处缺陷：
        # 空资源 stop 提前置位 / start 等待后漏检 token / restart-wait 超时
        # 静默卡死 / 超时口径倒挂）
        self._teardown_cv = threading.Condition(self._lock)
        self._teardown_active = 0
        # R21-H1：在途握手的 client 句柄（_connect 私有资源安装前 stop 摸不到，
        # 登记到此供 stop/restart 锁外 close 立即中断 connect 等待）
        self._connecting_client = None
        # R21-H1：在途握手的 client 句柄（_connect 私有资源安装前 stop 摸不到，
        # 登记到此供 stop/restart 锁外 close 立即中断 connect 等待）
        self._connecting_client = None

    # ---------- 内部 ----------
    def _emit(self, kind, payload):
        try:
            self.on_event(kind, payload)
        except Exception:  # noqa: BLE001
            pass

    def _set_state(self, s):
        self.state = s
        self._emit("state", s)

    # ---------- 收尾状态机（R20-H2） ----------
    def _teardown_begin(self) -> None:
        """登记一个收尾者（调用方持 _lock）。只有实际接管资源者才调用。"""
        self._teardown_active += 1

    def _teardown_end(self) -> None:
        """收尾完成（锁内递减 + 唤醒所有等待者）。"""
        with self._teardown_cv:
            self._teardown_active = max(0, self._teardown_active - 1)
            self._teardown_cv.notify_all()

    def _wait_teardown(self, timeout: float | None = None) -> bool:
        """等所有收尾者完成。True=已无收尾；False=超时（调用方必须显式处置）。

        上限取实例属性 teardown_wait_s（默认 TEARDOWN_WAIT_S=35s，覆盖
        分离式 close 真实上限 ≈26s；测试可临时调小）。"""
        if timeout is None:
            timeout = getattr(self, "teardown_wait_s", TEARDOWN_WAIT_S)
        deadline = time.monotonic() + timeout
        with self._teardown_cv:
            while self._teardown_active > 0:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._teardown_cv.wait(remaining)
            return True

    def _teardown_resources(self, flag, client, capture, push_t) -> None:
        """锁外顺序收尾：停推流 → 关引擎 → 停采集。完成后递减计数。"""
        try:
            if flag is not None:
                flag.set()
            if push_t is not None and push_t is not threading.current_thread():
                push_t.join(timeout=1.0)
            if client is not None:
                try:
                    client.close()
                except Exception:  # noqa: BLE001
                    pass
            if capture is not None:
                try:
                    capture.stop()
                except Exception:  # noqa: BLE001
                    pass
        finally:
            self._teardown_end()

    def _wire_callbacks(self):
        # R19-H1：可选第 4/3 个参数 utt_id 必须写进签名——SeparatedPipeline
        # 用 sigutil.accepts_positional 探测，旧版 3/2 元签名导致 utt_id 在
        # 进 controller 前被静默剥离，分离式退回 FIFO 配对（丢句即错配）。
        def on_source(sp, text, final, utt_id=None):
            if utt_id is not None:
                self._emit("source", (sp, text, final, utt_id))
            else:
                self._emit("source", (sp, text, final))

        def on_translation(text, final, utt_id=None):
            if utt_id is not None:
                self._emit("translation", (text, final, utt_id))
            else:
                self._emit("translation", (text, final))

        def on_status(msg):
            self._emit("status", msg)

        def on_error(msg):
            self._emit("error", msg)

        def on_disconnect(code, msg):
            # 意外断线 → 自动重连引擎（ws 线程回调，注意别持锁做耗时操作）
            self._on_unexpected_disconnect(code, msg)

        return on_source, on_translation, on_status, on_error, on_disconnect

    # ---------- 对外 ----------
    @property
    def running(self) -> bool:
        return self.state == ST_RUNNING

    def start(self) -> bool:
        cfg = st.load()   # R21 低-2：磁盘读移出锁外
        with self._lock:
            if self.state in (ST_CONNECTING, ST_RUNNING):
                return True
            # R20：STOPPING 且已无收尾者（断线重连退避期）允许用户手动接管
            source = cfg["source"]
            lang = cfg["lang"]
            self._start_token += 1
            token = self._start_token
            self._set_state(ST_CONNECTING)
            self._emit("status", f"连接中…（{source} → {lang}）")
        # R20-H2：等所有收尾者完成再动音频设备；等待期间被取消（token 变化）
        # 则直接放弃——旧版醒来不校验 token，被取消的 start 仍开采集器占麦
        if not self._wait_teardown():
            with self._lock:
                current = self._start_token == token
                if current:
                    self._set_state(ST_ERROR)
            if current:
                self._emit("error", "上一会话关闭超时，请稍后重试")
            return False
        with self._lock:
            if self._start_token != token or self.state != ST_CONNECTING:
                return False  # 等待期间用户已 stop / 新 start 接管
        return self._connect(token, cfg)

    def _connect(self, token: int, cfg: dict) -> bool:
        """start() 的锁外耗时段（build→capture→connect→推流线程）。

        token = 发起本尝试时持有的 _start_token；任何失败分支都必须
        先校验 token 才允许改状态/发 error。
        R21-H1：握手期 client 登记到 self._connecting_client（锁内），
        stop()/restart() 可取到句柄锁外 close() 立即中断 connect 等待。
        R21-H4：build 后登记计数前校验 token；取消分支锁内只记布尔、
        锁外收尾；capture.start 失败补 client.close()。
        """
        callbacks = self._wire_callbacks()
        try:
            client = build_engine(cfg, callbacks)
        except Exception as e:  # noqa: BLE001
            with self._lock:
                current = self._start_token == token
                if current:
                    self._set_state(ST_ERROR)
            if current:
                self._emit("error", f"引擎构建失败: {e}")
            return False
        source = cfg["source"]
        client.source = source
        # R21-H4：build_engine 期间用户可能已 stop→start——登记计数前
        # 校验 token，作废则不增计数、锁外关 client 返回
        with self._lock:
            if self._start_token != token or self.state != ST_CONNECTING:
                cancelled_early = True
            else:
                cancelled_early = False
                self._teardown_begin()
                self._connecting_client = client   # R21-H1：在途握手句柄
        if cancelled_early:
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass
            return False
        capture = None
        installed = False   # 成功安装后计数已移交，finally 不得再递减
        try:
            try:
                capture = AudioCapture(source=source,
                                       sample_rate=client.audio_spec.sample_rate)
                capture.start()
            except Exception as e:  # noqa: BLE001
                if capture is not None:
                    try:
                        capture.stop()
                    except Exception:  # noqa: BLE001
                        pass
                try:
                    client.close()   # R21-H4：旧版漏关 client（ws 线程泄漏）
                except Exception:  # noqa: BLE001
                    pass
                with self._lock:
                    current = self._start_token == token
                    if current:
                        self._set_state(ST_ERROR)
                if current:
                    self._emit("error", f"音频采集启动失败: {e}")
                return False
            # 握手前再校验 token；R21-H4：锁内只记布尔，收尾在锁外
            with self._lock:
                cancelled = (self._start_token != token
                             or self.state != ST_CONNECTING)
            if cancelled:
                try:
                    client.close()
                except Exception:  # noqa: BLE001
                    pass
                try:
                    capture.stop()
                except Exception:  # noqa: BLE001
                    pass
                return False

            ok = client.connect(timeout=15)
            if not ok:
                try:
                    client.close()
                except Exception:  # noqa: BLE001
                    pass
                try:
                    capture.stop()
                except Exception:  # noqa: BLE001
                    pass
                with self._lock:
                    if self._start_token == token:
                        self._set_state(ST_ERROR)
                return False

            with self._lock:
                if self.state != ST_CONNECTING or self._start_token != token:
                    stale = True
                else:
                    stale = False
                    self._client = client
                    self._capture = capture
                    self._stop_flag = threading.Event()
                    self._push_thread = threading.Thread(
                        target=engine_push_loop,
                        args=(client, capture, self._stop_flag),
                        daemon=True,
                    )
                    try:
                        self._push_thread.start()
                    except Exception:
                        # R21 低-2：Thread.start 失败不得留脏字段卡 CONNECTING
                        self._client = self._capture = None
                        self._stop_flag = self._push_thread = None
                        stale = True
                    else:
                        self._set_state(ST_RUNNING)
            if not stale:
                installed = True
                self._teardown_end()
                return True
            # --- 作废尝试的收尾：锁外执行 ---
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass
            try:
                capture.stop()
            except Exception:  # noqa: BLE001
                pass
            with self._lock:
                if self._start_token == token and self.state == ST_CONNECTING:
                    self._set_state(ST_IDLE)
            return False
        finally:
            with self._lock:
                if self._connecting_client is client:
                    self._connecting_client = None
            if not installed:
                self._teardown_end()

    def stop(self):
        """停止当前会话（可在任意状态调用；幂等）。

        R21-H1：CONNECTING 中资源在 _connect 私有——取 _connecting_client
        句柄锁外 close() 立即中断握手（旧版 stop 干等 connect(15s) 超时，
        按钮锁死「停止中…」15s）。
        R21-H5：无资源等待分支置 IDLE 前必须 token 匹配且 active==0
        （否则会把新一轮收尾/新会话强覆 IDLE）。
        """
        with self._lock:
            self._start_token += 1
            token = self._start_token
            was_idle = self.state == ST_IDLE
            connecting = self._connecting_client
            self._connecting_client = None
            has_resources = False
            flag = client = capture = push_t = None
            if not was_idle:
                self._set_state(ST_STOPPING)
                flag, client, capture, push_t = (
                    self._stop_flag, self._client, self._capture, self._push_thread)
                self._stop_flag = self._client = self._capture = self._push_thread = None
                has_resources = (client is not None or capture is not None
                                 or push_t is not None or flag is not None)
                if has_resources:
                    self._teardown_begin()

        # 中断在途握手（锁外；_connect 的 finally 会清句柄并递减计数）
        if connecting is not None:
            try:
                connecting.close()
            except Exception:  # noqa: BLE001
                pass
        if was_idle:
            return
        if has_resources:
            self._teardown_resources(flag, client, capture, push_t)
            with self._lock:
                if self.state == ST_STOPPING and self._start_token == token:
                    self._set_state(ST_IDLE)
                elif self.state == ST_STOPPING and self._teardown_active == 0:
                    self._set_state(ST_IDLE)
            return

        # 无资源可接管：等现有收尾者（_connect 私有清理 / 前一 stop）完成
        if not self._wait_teardown():
            with self._lock:
                current = (self.state == ST_STOPPING
                           and self._start_token == token)
                if current:
                    self._set_state(ST_ERROR)
            if current:
                self._emit("error", "会话关闭超时，请重试")
            return
        with self._lock:
            # R21-H5：token 匹配 + 无收尾者才落 IDLE
            if (self.state == ST_STOPPING and self._start_token == token
                    and self._teardown_active == 0):
                self._set_state(ST_IDLE)

    def _atomic_start(self, token_hint: int | None = None) -> bool:
        """同一锁内原子推进 token + 置 CONNECTING，再锁外 _connect。

        R21-H5：替代"解锁再起线程调 start()"的 TOCTOU 窗口——用户在
        几毫秒间点 stop 会被新 token 作废，不会复活已停会话。
        token_hint 不为 None 时要求当前 token 仍等于它（等待者防抢占）。
        返回 False=被抢占/状态不符，调用方不得再起连接。"""
        cfg = st.load()   # R21 低-2：磁盘读移出锁外
        with self._lock:
            if token_hint is not None and self._start_token != token_hint:
                return False
            if self.state in (ST_CONNECTING, ST_RUNNING):
                return True   # 已有会话在连/跑，幂等
            self._start_token += 1
            token = self._start_token
            self._set_state(ST_CONNECTING)
            self._emit("status", f"连接中…（{cfg['source']} → {cfg['lang']}）")
        if not self._wait_teardown():
            with self._lock:
                if self._start_token == token:
                    self._set_state(ST_ERROR)
                    self._emit("error", "上一会话关闭超时，请稍后重试")
            return False
        with self._lock:
            if self._start_token != token or self.state != ST_CONNECTING:
                return False
        return self._connect(token, cfg)

    def restart(self):
        """设置变更后重建会话（限流 RPM 10，UI 侧会做频率保护）。

        R21-H5：CONNECTING 中资源在 _connect 私有——中断在途握手后走
        wait_then_start 等旧计数归零，不虚增计数立即递减；所有复活路径
        走 _atomic_start（同一锁内推 token+置 CONNECTING，消除 TOCTOU）。
        """
        with self._lock:
            if self.state in (ST_IDLE, ST_ERROR):
                base = self._start_token
                spawn = True
            else:
                spawn = False
                # CONNECTING / RUNNING / STOPPING / RECONNECTING 统一处理
                wait_then_start = self.state in (ST_STOPPING, ST_CONNECTING,
                                                 ST_RECONNECTING)
                connecting = self._connecting_client
                if not wait_then_start:
                    # RUNNING：接管已安装资源，自己收尾
                    self._start_token += 1
                    token = self._start_token
                    self._set_state(ST_STOPPING)
                    flag, client, capture, push_t = (
                        self._stop_flag, self._client, self._capture, self._push_thread)
                    self._stop_flag = self._client = self._capture = self._push_thread = None
                    self._teardown_begin()
                else:
                    # 收尾/握手/退避进行中：只登记"完成后重启"意图。
                    # CONNECTING 时中断在途握手（_connect 自己递减计数）
                    if self.state == ST_CONNECTING:
                        self._connecting_client = None
                    token = self._start_token
                    self._set_state(ST_STOPPING)
                    flag = client = capture = push_t = None

        if spawn:
            threading.Thread(target=self._atomic_start, daemon=True,
                             name="restart-spawn").start()
            return
        if connecting is not None and wait_then_start:
            try:
                connecting.close()   # 锁外中断握手
            except Exception:  # noqa: BLE001
                pass

        if wait_then_start:
            def _wait_and_start():
                if not self._wait_teardown():
                    with self._lock:
                        if self._start_token == token and self.state == ST_STOPPING:
                            self._set_state(ST_ERROR)
                            self._emit("error", "上一会话关闭超时，重启失败；请手动点「开始同传」")
                    return
                # R21-H5：原子复活（token_hint 防等待期被用户操作抢占）
                self._atomic_start(token_hint=token)
            threading.Thread(target=_wait_and_start, daemon=True,
                             name="restart-wait").start()
            return

        self._teardown_resources(flag, client, capture, push_t)
        # R21-H5：原子复活（收尾期间用户 stop 会推进 token → _atomic_start 拒绝）
        self._atomic_start(token_hint=token)

    # ---------- 意外断线自动重连（P0） ----------
    # 指数退避表（秒）：3 次尝试。RPM 10 限流下的安全节奏。
    RECONNECT_BACKOFF = (5.0, 15.0, 45.0)

    def _on_unexpected_disconnect(self, code, msg):
        """ws 线程回调：意外断线（非用户主动 stop/close）。

        不能在 ws 回调线程里直接做清理（capture.stop 等阻塞操作），
        挪到专用线程。用户介入（stop/start/restart 递增 token）后
        本引擎自动作废。
        R20-H2：清理期置 ST_STOPPING 并登记收尾计数（旧版保持 RUNNING，
        用户此刻 stop 会误以为无收尾在进行）。
        """
        with self._lock:
            if self.state != ST_RUNNING:
                return  # 已被 stop/restart 处理，不抢
            self._start_token += 1  # 作废当前会话身份
            token = self._start_token
            flag, client, capture, push_t = (
                self._stop_flag, self._client, self._capture, self._push_thread)
            self._stop_flag = self._client = self._capture = self._push_thread = None
            self._set_state(ST_STOPPING)
            self._teardown_begin()
        threading.Thread(
            target=self._reconnect_loop,
            args=(token, flag, client, capture, code, msg, push_t),
            daemon=True,
        ).start()

    def _reconnect_loop(self, token, flag, client, capture, code, msg, push_t=None):
        """退避重连循环（专用线程）：3 次尝试，任一失败条件即退出。

        退出条件：①重连成功 ②token 越过"循环自己发起的最近一次 start"
        （用户介入）③次数用尽。
        token 语义：每轮 start() 都会 +1，因此"循环基准 token"必须随轮
        更新为该轮 start 后的值；用户任何 stop/start/restart 都会越过它。
        """
        # 先清旧会话残留（锁外）。R19-M3：先等推流线程退出再关引擎/采集。
        # R20：清理后保持 ST_STOPPING 直到重连成功/耗尽/用户介入——
        # 不落 IDLE（M6 回归口径：重连途中闪 IDLE 会让 UI 按钮跳变），
        # 但 start() 允许在 STOPPING 且无收尾者时抢占（用户手动接管）。
        self._teardown_resources(flag, client, capture, push_t)
        with self._lock:
            # R21-M2：清理完成进入 RECONNECTING（UI 显示「取消重连」可点）
            if self._start_token == token and self.state == ST_STOPPING:
                self._set_state(ST_RECONNECTING)

        current = token  # 循环基准：随每轮重连更新
        for attempt, delay in enumerate(self.RECONNECT_BACKOFF, start=1):
            with self._lock:
                if self._start_token != current:
                    return  # 用户已介入
                if self.state not in (ST_RECONNECTING, ST_STOPPING, ST_IDLE, ST_ERROR):
                    return  # 用户已手动 start（CONNECTING/RUNNING）
            self._emit("status", f"连接断开 (code={code} {msg})，{delay:.0f}s 后自动重连（第 {attempt}/{len(self.RECONNECT_BACKOFF)} 次）" + ("…" if delay >= 1 else "（即将）"))
            slept = 0.0
            while slept < delay:
                time.sleep(0.2)
                slept += 0.2
                with self._lock:
                    if self._start_token != current:
                        return  # 等待期用户介入
            with self._lock:
                if self._start_token != current:
                    return
                # G-审计 M6：token 推进 + CONNECTING 置位同一锁内原子完成
                self._start_token += 1
                current = self._start_token
                self._set_state(ST_CONNECTING)
            cfg = st.load()   # R21 低-2：磁盘读移出锁外
            self._emit("status", f"连接中…（{cfg['source']} → {cfg['lang']}）")
            self._connect(current, cfg)
            with self._lock:
                if self.state == ST_RUNNING:
                    self._emit("status", f"已自动重连（第 {attempt} 次尝试成功）")
                    return
                if self._start_token != current:
                    return  # 用户介入（非本循环发起的 start）
                # R21-M2：本轮失败回 RECONNECTING（旧版落 ERROR，后两轮
                # 60s 退避期 UI 无取消重连入口）
                if self.state == ST_ERROR:
                    self._set_state(ST_RECONNECTING)
            # 本次失败：current 已是本循环最新基准，继续下一轮退避
        # 次数用尽：终态错误（lbl_err 可见通道）
        with self._lock:
            if self._start_token == current:
                self._set_state(ST_ERROR)
                self._emit("error", f"自动重连 {len(self.RECONNECT_BACKOFF)} 次仍失败：请检查网络/(key) 后手动点「开始同传」")
            elif self.state == ST_STOPPING and self._teardown_active == 0:
                self._set_state(ST_IDLE)  # 用户介入后的兜底：不卡 STOPPING
