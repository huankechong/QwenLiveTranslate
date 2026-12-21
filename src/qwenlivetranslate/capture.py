"""音频采集层：麦克风 或 系统声音（WASAPI loopback），基于 PyAudioWPatch。

用法：
    python capture.py --list-devices          # 枚举设备，找输入设备索引
    来源选择在控制台 UI（settings.json）里配置：mic / loopback。
"""

import argparse
import sys

try:
    import pyaudiowpatch as pyaudio
except ImportError:
    print("缺少依赖 PyAudioWPatch：pip install PyAudioWPatch")
    sys.exit(1)


def list_devices():
    """打印全部输入/输出设备与默认 loopback 设备，便于配置索引。"""
    p = pyaudio.PyAudio()
    print("=" * 72)
    print("输入/输出设备（Input / Output）：")
    print("=" * 72)
    try:
        default_in = p.get_default_input_device_info()
        print(f"[默认输入] #{default_in['index']} {default_in['name']}")
    except Exception:
        print("[默认输入] 未检测到")
    try:
        default_out = p.get_default_output_device_info()
        print(f"[默认输出] #{default_out['index']} {default_out['name']}")
    except Exception:
        print("[默认输出] 未检测到")
    print("-" * 72)
    wasapi = p.get_host_api_info_by_type(pyaudio.paWASAPI)
    default_loop = None
    try:
        default_loop = p.get_default_wasapi_loopback()
        print(f"[默认Loopback] #{default_loop['index']} {default_loop['name']}")
    except Exception:
        pass
    print("-" * 72)
    for i in range(p.get_device_count()):
        info = p.get_device_info_by_index(i)
        tag = ""
        if default_loop is not None and info["index"] == default_loop["index"]:
            tag = "  <-- 默认loopback"
        try:
            if info.get("is_loopback"):
                tag += "  [loopback]"
        except Exception:
            pass
        ch_in = info.get("maxInputChannels", 0)
        ch_out = info.get("maxOutputChannels", 0)
        kind = f"in:{ch_in}/out:{ch_out}"
        print(f"#{i:2d} {kind:<14} {info['name']}{tag}")
    print("=" * 72)
    print(f"WASAPI host api: {wasapi.get('name')} (devices: {wasapi.get('deviceCount')})")
    p.terminate()


class AudioCapture:
    """统一的音频采集器。yield 16kHz/16bit/mono 的 bytes 帧。"""

    def __init__(self, source: str = "mic", input_device_index: int | None = None,
                 loopback_device_index: int | None = None,
                 sample_rate: int = 16000):
        self.source = source
        self.input_device_index = input_device_index
        self.loopback_device_index = loopback_device_index
        # 引擎要求的输出采样率（providers AudioSpec；OpenAI Realtime
        # 需 24k，qwen 16k）。默认 16000 = 原行为不变。
        self.sample_rate = sample_rate
        self._pa = None
        self._stream = None
        self._loop_channels = 1

    # ---------- 内部 ----------
    def _open_mic(self):
        return self._pa.open(
            format=pyaudio.paInt16,
            channels=1,
            rate=self.sample_rate,
            input=True,
            input_device_index=self.input_device_index,  # None=默认麦克风
            frames_per_buffer=int(self.sample_rate * 0.1),  # 100ms
        )

    def _open_loopback(self):
        dev = self.loopback_device_index
        if dev is None:
            dev = self._pa.get_default_wasapi_loopback()["index"]
        info = self._pa.get_device_info_by_index(dev)
        loop_rate = int(info.get("defaultSampleRate", 48000))
        # G-审计 M15：旧版硬编码 channels=1——部分设备/驱动（尤其
        # 共享模式下的多声道输出）只接受设备原生声道数，打开即
        # OSError(-9997)/Invalid sample rate 或只拿到第一声道。
        # R18-M8：按设备原生 maxInputChannels 打开（不再钳到 2——5.1/7.1
        # 设备同样只认原生声道数），读回后由 _downmix_to_mono 统一转单声道
        ch = int(info.get("maxInputChannels", 1) or 1)
        self._loop_channels = max(1, ch)
        return self._pa.open(
            format=pyaudio.paInt16,
            channels=self._loop_channels,
            rate=loop_rate,          # loopback 常为 48k，需重采样到 16k
            input=True,
            input_device_index=dev,
            frames_per_buffer=int(loop_rate * 0.1),  # 100ms
        ), loop_rate

    @staticmethod
    def _downmix_to_mono(pcm: bytes, channels: int) -> bytes:
        """多声道 16bit PCM → 单声道（各声道取平均，防削波）。"""
        if channels <= 1:
            return pcm
        import array
        src = array.array("h")
        src.frombytes(pcm[: len(pcm) // (2 * channels) * 2 * channels])
        if not src:
            return b""
        frames = len(src) // channels
        out = array.array("h", [0]) * frames
        if channels == 2:
            a, b = src[0::2], src[1::2]
            for i in range(frames):
                out[i] = (a[i] + b[i]) // 2
        else:
            for i in range(frames):
                base = i * channels
                out[i] = sum(src[base:base + channels]) // channels
        return out.tobytes()

    def _resample(self, pcm: bytes, src_rate: int, dst_rate: int) -> bytes:
        """重采样到目标采样率。

        整数倍抽取（48k→16k、96k→16k）按组取均值（G-低：旧版逐采样
        浮点插值，48k→16k 每 100ms 帧跑 4800 次 Python 循环；组均值
        既是 C 级切片 sum 又捎带抗混叠）；非整数倍走线性插值。"""
        if src_rate == dst_rate:
            return pcm
        import array
        src = array.array("h")
        src.frombytes(pcm[: len(pcm) // 2 * 2])
        n = len(src)
        if n == 0:
            return b""
        if src_rate % dst_rate == 0 and src_rate // dst_rate > 1:
            factor = src_rate // dst_rate
            out = array.array("h", (
                sum(src[i:i + factor]) // factor
                for i in range(0, n - factor + 1, factor)
            ))
            return out.tobytes()
        step = src_rate / dst_rate
        out_len = int(n / step)
        out = array.array("h")
        pos = 0.0
        for _ in range(out_len):
            i = int(pos)
            frac = pos - i
            if i + 1 < n:
                v = src[i] * (1 - frac) + src[i + 1] * frac
            else:
                v = src[i]
            out.append(int(max(-32768, min(32767, v))))
            pos += step
        return out.tobytes()

    # ---------- 对外 ----------
    def start(self):
        self._pa = pyaudio.PyAudio()
        try:
            if self.source == "loopback":
                self._stream, self._loop_rate = self._open_loopback()
            else:
                self._stream = self._open_mic()
                self._loop_rate = self.sample_rate
        except Exception:
            # R18 低-11：打开失败时释放 PyAudio 实例（旧版泄漏 _pa）
            try:
                self._pa.terminate()
            except Exception:  # noqa: BLE001
                pass
            self._pa = None
            raise

    def read_chunk(self) -> bytes:
        """读一帧（约100ms）目标采样率 16bit/mono bytes；loopback 自动重采样。"""
        data = self._stream.read(
            int(self._loop_rate * 0.1),
            exception_on_overflow=False)
        if self.source == "loopback" and self._loop_channels > 1:
            data = self._downmix_to_mono(data, self._loop_channels)
        if self._loop_rate != self.sample_rate:
            data = self._resample(data, self._loop_rate, self.sample_rate)
        return data

    def stop(self):
        if self._stream is not None:
            try:
                self._stream.stop_stream()
            except Exception:  # noqa: BLE001
                pass   # R21 低-5：stop_stream 抛异常不得跳过 close
            try:
                self._stream.close()
            finally:
                self._stream = None
        if self._pa is not None:
            try:
                self._pa.terminate()
            finally:
                self._pa = None


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--list-devices", action="store_true")
    args = ap.parse_args()
    if args.list_devices:
        list_devices()
    else:
        print("用法：python capture.py --list-devices")
