#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
BH4GKQ  ——  本地实时同声传译
音频 -> VAD -> SenseVoice(多语言识别) -> Hy-MT3(GPU 翻译) -> 双语字幕

纯本地、离线运行。翻译走本机 llama.cpp (127.0.0.1:9931)。
用法:
    python simul.py                      # 图形界面
    python simul.py --selftest           # 无界面自检(用内置测试音频)
    python simul.py --wav a.wav --text   # 命令行模式翻译音频文件
"""
import argparse
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import wave

import numpy as np

# ---------------------------------------------------------------- 配置
def app_dir():
    """程序所在目录（打包后在 exe 旁边）。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def resolve_models_dir():
    for c in (os.environ.get("HYSIMUL_MODELS"),
              os.path.join(app_dir(), "models"),
              os.path.join(getattr(sys, "_MEIPASS", ""), "models")):
        if c and os.path.exists(os.path.join(c, "sense-voice", "tokens.txt")):
            return c
    return os.path.join(app_dir(), "models")


def _first_existing(paths):
    for p in paths:
        if p and os.path.exists(p):
            return p
    return None


MODELS = resolve_models_dir()
MT_URL = os.environ.get("HYSIMUL_MT", "http://127.0.0.1:9931/v1/chat/completions")
MT_MODEL = os.environ.get("HYSIMUL_MT_MODEL", "Hy-MT3 1.8B")

LLAMA_SERVER = _first_existing([
    os.environ.get("HYSIMUL_LLAMA_SERVER"),
    os.path.join(app_dir(), "llama", "llama-server.exe"),
])
MT_GGUF = _first_existing([
    os.environ.get("HYSIMUL_MT_PATH"),
    os.path.join(app_dir(), "models", "Hy-MT3-1.8B-Q8_0.gguf"),
])

SENSE_VOICE = os.path.join(MODELS, "sense-voice", "model.int8.onnx")
SENSE_TOKENS = os.path.join(MODELS, "sense-voice", "tokens.txt")
ZIP_DIR = os.path.join(MODELS, "zipformer-zh-en")
VAD_MODEL = os.path.join(MODELS, "vad", "silero_vad.onnx")

SR = 16000

# 语言代码 -> 提示词里用的英文名
LANGS = {
    "zh": "Chinese", "en": "English", "ja": "Japanese", "ko": "Korean",
    "yue": "Cantonese", "fr": "French", "de": "German", "es": "Spanish",
    "ru": "Russian", "ar": "Arabic", "pt": "Portuguese", "it": "Italian",
}
LANG_CN = {
    "zh": "中文", "en": "English", "ja": "日本語", "ko": "한국어",
    "yue": "粤语", "fr": "Français", "de": "Deutsch", "es": "Español",
    "ru": "Русский", "ar": "العربية", "pt": "Português", "it": "Italiano",
}


def log(*a):
    print(*a, flush=True)


def normalize_caps(t):
    """流式模型对英文全大写输出，转成正常大小写以提升翻译质量。"""
    if not t:
        return t
    ascii_letters = [c for c in t if c.isascii() and c.isalpha()]
    if len(ascii_letters) < 12:
        return t
    upper = sum(1 for c in ascii_letters if c.isupper())
    if upper / len(ascii_letters) < 0.9:
        return t
    t = t.lower()
    for i, c in enumerate(t):
        if c.isalpha():
            return t[:i] + c.upper() + t[i + 1:]
    return t


# ---------------------------------------------------------------- 重采样
class Resampler:
    """流式线性插值重采样，保留跨块相位。"""

    def __init__(self, sr_in, sr_out=SR):
        self.ratio = float(sr_in) / float(sr_out)
        self.buf = np.zeros(0, dtype=np.float32)
        self.pos = 0.0

    def process(self, x):
        if abs(self.ratio - 1.0) < 1e-9:
            return x.astype(np.float32, copy=False)
        if len(x):
            self.buf = np.concatenate([self.buf, np.asarray(x, dtype=np.float32)])
        out = []
        n = len(self.buf)
        while True:
            i = int(self.pos)
            if i + 1 >= n:
                break
            frac = self.pos - i
            out.append(self.buf[i] * (1.0 - frac) + self.buf[i + 1] * frac)
            self.pos += self.ratio
        consumed = int(self.pos)
        if consumed > 0:
            self.buf = self.buf[consumed:]
            self.pos -= consumed
        return np.asarray(out, dtype=np.float32) if out else np.zeros(0, np.float32)


def read_wav(path):
    with wave.open(path, "rb") as w:
        sr, ch, sw, n = w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getnframes()
        raw = w.readframes(n)
    if sw == 2:
        x = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    elif sw == 4:
        x = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
    else:
        raise ValueError("不支持的采样位宽: %d" % sw)
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    if sr != SR:
        n_out = int(round(len(x) / sr * SR))
        x = np.interp(np.linspace(0, len(x) - 1, n_out),
                      np.arange(len(x)), x).astype(np.float32)
    return x


# ---------------------------------------------------------------- 翻译服务管理
class MTServer:
    """自动拉起/关闭本机 llama.cpp 翻译服务，用户不必手动开窗口。"""

    def __init__(self, url=MT_URL, status=None):
        self.base = url.rsplit("/v1/", 1)[0]
        self.health = self.base + "/health"
        self.status = status or (lambda t: None)
        self.proc = None
        self._spawned = False

    def is_up(self, timeout=2.0):
        try:
            with urllib.request.urlopen(self.health, timeout=timeout) as r:
                return getattr(r, "status", 200) == 200
        except Exception:  # noqa: BLE001
            return False

    def ensure(self, wait_s=150):
        if self.is_up():
            return True
        if not LLAMA_SERVER or not MT_GGUF:
            self.status("缺少翻译引擎或模型文件，请检查安装")
            log("[MT] LLAMA_SERVER=", LLAMA_SERVER, " MT_GGUF=", MT_GGUF)
            return False
        self.status("正在启动翻译服务…（首次约 10-30 秒）")
        log("[MT] 启动:", LLAMA_SERVER)
        log("[MT] 模型:", MT_GGUF)
        flags = 0x08000000 if os.name == "nt" else 0
        logpath = os.path.join(tempfile.gettempdir(), "hy-simul-mt.log")
        try:
            logf = open(logpath, "ab")
        except Exception:  # noqa: BLE001
            logf = subprocess.DEVNULL
        args = [LLAMA_SERVER, "-m", MT_GGUF, "-c", "4096", "-ngl", "auto",
                "--host", "127.0.0.1", "--port", "9931", "--alias", MT_MODEL,
                "--fit", "on", "-fa", "auto", "--parallel", "1",
                "--device", "CUDA0", "--split-mode", "layer", "--fit-target", "512"]
        try:
            self.proc = subprocess.Popen(
                args, cwd=os.path.dirname(LLAMA_SERVER),
                stdout=logf, stderr=subprocess.STDOUT, creationflags=flags)
            self._spawned = True
        except Exception as e:  # noqa: BLE001
            self.status("启动翻译服务失败: %s" % e)
            return False
        t0 = time.time()
        while time.time() - t0 < wait_s:
            if self.is_up(1.0):
                log("[MT] 服务就绪，用时 %.1f 秒" % (time.time() - t0))
                return True
            if self.proc.poll() is not None:
                self.status("翻译服务启动失败，日志: %s" % logpath)
                return False
            time.sleep(0.5)
        self.status("翻译服务启动超时，日志: %s" % logpath)
        return False

    def shutdown(self):
        if self._spawned and self.proc and self.proc.poll() is None:
            log("[MT] 关闭翻译服务")
            try:
                self.proc.terminate()
                self.proc.wait(timeout=8)
            except Exception:  # noqa: BLE001
                try:
                    self.proc.kill()
                except Exception:  # noqa: BLE001
                    pass


_SERVER = {}


def get_server(status=None):
    """全局共享一个翻译服务实例，避免重复拉起。"""
    s = _SERVER.get("mt")
    if s is None:
        s = MTServer()
        _SERVER["mt"] = s
    if status is not None:
        s.status = status
    return s


# ---------------------------------------------------------------- 翻译
class MTClient:
    """调用本机 llama.cpp 的 Hy-MT3 做流式翻译。"""

    def __init__(self, url=MT_URL, model=MT_MODEL):
        self.url = url
        self.model = model

    def translate(self, text, target="en", on_delta=None, max_tokens=512, timeout=120):
        """返回 (译文, 首字耗时ms, 总耗时ms)"""
        tgt = LANGS.get(target, target)
        sys_p = "Translate the following segment into %s, without additional explanation." % tgt
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": sys_p},
                {"role": "user", "content": text},
            ],
            "temperature": 0.1,
            "max_tokens": max_tokens,
            "stream": on_delta is not None,
        }
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            self.url, data=body,
            headers={"Content-Type": "application/json; charset=utf-8"},
        )
        t0 = time.perf_counter()
        ttft = None
        if on_delta is None:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                obj = json.loads(r.read().decode("utf-8"))
            dt = (time.perf_counter() - t0) * 1000
            return obj["choices"][0]["message"]["content"].strip(), dt, dt

        parts = []
        with urllib.request.urlopen(req, timeout=timeout) as r:
            for raw in r:
                line = raw.decode("utf-8", "ignore").strip()
                if not line.startswith("data: "):
                    continue
                data = line[6:]
                if data == "[DONE]":
                    break
                try:
                    obj = json.loads(data)
                except json.JSONDecodeError:
                    continue
                ch = obj.get("choices", [{}])[0].get("delta", {}).get("content")
                if ch:
                    if ttft is None:
                        ttft = (time.perf_counter() - t0) * 1000
                    parts.append(ch)
                    on_delta("".join(parts))
        total = (time.perf_counter() - t0) * 1000
        return "".join(parts).strip(), (ttft or total), total

    def warmup(self):
        t0 = time.perf_counter()
        try:
            self.translate("你好", "en", max_tokens=8, timeout=180)
            return (time.perf_counter() - t0) * 1000
        except Exception as e:  # noqa: BLE001
            log("[MT] 预热失败:", e)
            return -1.0


# ---------------------------------------------------------------- 识别
class SenseVoiceASR:
    """SenseVoice: 中/英/日/韩/粤 多语言，自动判别语种。"""

    name = "SenseVoice 多语言"

    def __init__(self, source_lang="auto", threads=4):
        import sherpa_onnx
        for p in (SENSE_VOICE, SENSE_TOKENS):
            if not os.path.exists(p):
                raise FileNotFoundError("缺少识别模型: %s" % p)
        t0 = time.perf_counter()
        self.rec = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=SENSE_VOICE, tokens=SENSE_TOKENS,
            num_threads=threads, use_itn=True,
            language="auto" if source_lang in ("auto", "", None) else source_lang,
            debug=False,
        )
        self.load_ms = (time.perf_counter() - t0) * 1000

    def transcribe(self, samples):
        st = self.rec.create_stream()
        st.accept_waveform(SR, samples)
        t0 = time.perf_counter()
        self.rec.decode_stream(st)
        ms = (time.perf_counter() - t0) * 1000
        r = st.result
        lang = getattr(r, "lang", "") or ""
        lang = lang.strip("<>|").replace("|", "")
        return r.text.strip(), lang, ms


class StreamingASR:
    """流式 Zipformer 双语(中/英)：边听边出字，端点自动断句。"""

    name = "流式中英"

    def __init__(self, threads=4):
        import sherpa_onnx
        files = {
            "tokens": os.path.join(ZIP_DIR, "tokens.txt"),
            "encoder": os.path.join(ZIP_DIR, "encoder.int8.onnx"),
            "decoder": os.path.join(ZIP_DIR, "decoder.onnx"),
            "joiner": os.path.join(ZIP_DIR, "joiner.int8.onnx"),
        }
        for p in files.values():
            if not os.path.exists(p):
                raise FileNotFoundError("缺少识别模型: %s" % p)
        t0 = time.perf_counter()
        self.rec = sherpa_onnx.OnlineRecognizer.from_transducer(
            tokens=files["tokens"], encoder=files["encoder"],
            decoder=files["decoder"], joiner=files["joiner"],
            num_threads=threads, sample_rate=SR, feature_dim=80,
            decoding_method="greedy_search",
            enable_endpoint_detection=True,
            rule1_min_trailing_silence=2.4,
            rule2_min_trailing_silence=0.55,
            rule3_min_utterance_length=3.0,
        )
        self.load_ms = (time.perf_counter() - t0) * 1000
        self.stream = self.rec.create_stream()

    def feed(self, block):
        self.stream.accept_waveform(SR, block)
        while self.rec.is_ready(self.stream):
            self.rec.decode_stream(self.stream)
        txt = self.rec.get_result(self.stream).strip()
        ended = self.rec.is_endpoint(self.stream)
        if ended:
            self.rec.reset(self.stream)
        return txt, ended


def split_segment(x, max_s=2.0, min_s=1.2):
    """把过长的语音段切成 ≤max_s 的小块，切点选在能量最低处，避免切在字中间。"""
    n = len(x)
    lim = int(SR * max_s)
    if n <= lim:
        return [x]
    x = np.asarray(x, dtype=np.float32)
    out, i = [], 0
    win = max(int(SR * 0.04), 1)
    while n - i > lim:
        a = i + int(SR * min_s)
        b = i + lim
        if b - a < win * 2:
            break
        seg = x[a:b]
        best, bestv = b, None
        for j in range(0, len(seg) - win, win):
            e = float(np.abs(seg[j:j + win]).mean())
            if bestv is None or e < bestv:
                bestv, best = e, a + j
        out.append(x[i:best])
        i = best
    tail = x[i:]
    if len(tail) > int(SR * 0.25):
        out.append(tail)
    return out


def prep_segment(samples, min_rms_db=-55.0, target_peak=0.9, max_gain=20.0):
    """送识别前处理一段音频：去直流、按峰值归一化、过小的纯噪声段直接丢弃。"""
    x = np.asarray(samples, dtype=np.float32).ravel()
    if x.size < int(SR * 0.12):
        return None
    x = x - float(x.mean())
    peak = float(np.abs(x).max())
    rms = float(np.sqrt(np.mean(x * x)) + 1e-12)
    if 20.0 * np.log10(rms) < min_rms_db or peak < 1e-4:
        return None                      # 纯噪声，不送去识别（避免瞎猜一行字）
    gain = min(target_peak / peak, max_gain) if peak > 1e-6 else 1.0
    if gain > 1.0:
        x = x * gain
    x = np.concatenate([x, np.zeros(int(SR * 0.12), dtype=np.float32)])   # 尾部补静音
    return np.clip(x, -1.0, 1.0)


class VAD:
    """Silero VAD：判定一段话什么时候说完，并把被触发延迟吃掉的开头补回来。"""

    PRE_MAX = 0.45          # 最多补回开头多少秒
    PRE_FLOOR_K = 1.8       # 超过环境噪声底多少倍才算“被吃掉的语音”

    def __init__(self, min_silence=0.34, min_speech=0.10):
        import sherpa_onnx
        if not os.path.exists(VAD_MODEL):
            raise FileNotFoundError("缺少 VAD 模型: %s" % VAD_MODEL)
        cfg = sherpa_onnx.VadModelConfig()
        cfg.silero_vad.model = VAD_MODEL
        cfg.silero_vad.threshold = 0.25
        cfg.silero_vad.min_silence_duration = min_silence
        cfg.silero_vad.min_speech_duration = min_speech
        cfg.silero_vad.max_speech_duration = 12.0
        cfg.sample_rate = SR
        cfg.num_threads = 1
        self.vad = sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=30)
        self.pre = []           # 最近 0.4 秒的 (电平, 音频块)
        self.pre_n = 0
        self.floor = None       # 环境噪声底
        self.pending = None     # 这一段待补的前卷

    # -- 自适应前卷 ------------------------------------------------
    def _push(self, block):
        r = float(np.sqrt(np.mean(np.square(block))) + 1e-9)
        self.pre.append((r, block))
        self.pre_n += len(block)
        lim = int(SR * 0.40)
        while len(self.pre) > 1 and self.pre_n - len(self.pre[0][1]) >= lim:
            self.pre_n -= len(self.pre[0][1])
            self.pre.pop(0)
        return r

    def _pick(self):
        """触发点之前、比噪声底明显高的连续音频 = VAD 可能漏掉的开头。"""
        if self.floor is None or len(self.pre) < 2:
            return None
        thr = max(self.floor * self.PRE_FLOOR_K, 1e-4)
        take, tot = [], 0
        for r, b in reversed(self.pre[:-1]):          # 不含刚触发的那一块
            if r < thr:
                break
            take.append(b)
            tot += len(b)
            if tot >= int(SR * self.PRE_MAX):
                break
        if not take:
            return None
        take.reverse()
        return np.concatenate(take)

    def _attach(self, seg):
        if self.pending is not None and len(self.pending):
            seg = np.concatenate([self.pending, seg])
        self.pending = None
        return seg

    def feed(self, block):
        """返回本次新增的完整语音段样本列表。"""
        block = np.asarray(block, dtype=np.float32)
        was = self.vad.is_speech_detected()
        r = self._push(block)
        self.vad.accept_waveform(block)
        now = self.vad.is_speech_detected()
        if (not was) and now and self.pending is None:
            self.pending = self._pick()
        if not now:
            self.floor = r if self.floor is None else 0.995 * self.floor + 0.005 * r
        out = []
        while not self.vad.empty():
            out.append(self._attach(np.asarray(self.vad.front.samples, dtype=np.float32)))
            self.vad.pop()
        return out

    def flush(self):
        self.vad.flush()
        out = []
        while not self.vad.empty():
            out.append(self._attach(np.asarray(self.vad.front.samples, dtype=np.float32)))
            self.vad.pop()
        return out


# ---------------------------------------------------------------- 引擎
class Pipeline:
    """音频 -> 识别 -> 翻译，事件通过回调抛出。"""

    def __init__(self, asr_mode="multilingual", source_lang="auto", target_lang="en",
                 on_partial=None, on_source=None, on_target=None, on_status=None):
        self._gain = 1.0
        self._last_gain = 1.0
        self.asr_mode = asr_mode
        self.source_lang = source_lang
        self.target_lang = target_lang
        self.on_partial = on_partial or (lambda t: None)
        self.on_source = on_source or (lambda t, m: None)
        self.on_target = on_target or (lambda t, m: None)
        self.on_status = on_status or (lambda t: None)
        self.mt = MTClient()
        self.server = get_server(status=lambda t: self.on_status(t))
        self.asr = None
        self.vad = None
        self._lock = threading.Lock()
        self.seg_queue = queue.Queue()
        self._stop = threading.Event()
        self._pv_lock = threading.Lock()
        self._pv_buf = []          # 当前这段还没结束的音频，用于边说边出字
        self._pv_thread = None
        self._pv_text = ""
        self._asr_lock = threading.Lock()
        self._mt_lock = threading.Lock()
        self._pv_mt_t = 0.0
        self._worker = None

    def load(self):
        if not self.server.ensure():
            raise RuntimeError("翻译服务未能启动")
        self.on_status("预热翻译模型…")
        ms = self.mt.warmup()
        log("[MT] 预热 %.0f ms" % ms)
        self.on_status("加载识别模型…")
        if self.asr_mode == "streaming":
            self.asr = StreamingASR()
        else:
            self.asr = SenseVoiceASR(self.source_lang)
            self.vad = VAD()
        log("[ASR] %s 载入 %.0f ms" % (self.asr.name, self.asr.load_ms))
        self._worker = threading.Thread(target=self._translate_loop, daemon=True)
        self._worker.start()
        self._pv_thread = threading.Thread(target=self._preview_loop, daemon=True)
        self._pv_thread.start()

    # -- 音频喂入 --------------------------------------------------
    def _agc(self, block):
        """轻量自动增益：小声说话时抬高电平，让 VAD 的触发点和正常音量一致。"""
        x = np.asarray(block, dtype=np.float32)
        rms = float(np.sqrt(np.mean(x * x)) + 1e-9)
        db = 20.0 * np.log10(rms)
        need = 1.0
        if -62.0 < db < -28.0:
            need = float(min(10.0 ** ((-26.0 - db) / 20.0), 4.0))
        if need > self._gain:          # 立刻抬起来，别让开头小声的字溜走
            self._gain = need
        else:
            self._gain += 0.05 * (need - self._gain)
        return x * self._gain

    def push_audio(self, block):
        if self._stop.is_set():
            return
        block = self._agc(block)
        self._last_gain = self._gain
        if self.asr_mode == "streaming":
            txt, ended = self.asr.feed(block)
            if txt:
                _t = normalize_caps(txt)
                self.on_partial(_t)
                self._preview_translate(_t, time.perf_counter())
            if ended and txt:
                self._emit_segment(normalize_caps(txt))
        else:
            segs = self.vad.feed(block)
            if segs:
                with self._pv_lock:
                    self._pv_buf = []
                    self._pv_text = ""
                for seg in segs:
                    self.on_partial("")
                    self.seg_queue.put(seg)
            else:
                with self._pv_lock:
                    self._pv_buf.append(block)
                    total = sum(len(b) for b in self._pv_buf)
                    if total > SR * 8:          # 只留最近 6 秒，够预览用
                        keep, acc = [], 0
                        for b in reversed(self._pv_buf):
                            keep.append(b)
                            acc += len(b)
                            if acc >= SR * 6:
                                break
                        self._pv_buf = list(reversed(keep))

    def flush(self):
        if self.asr_mode == "multilingual":
            for seg in self.vad.flush():
                self.seg_queue.put(seg)
        else:
            txt = normalize_caps(self.asr.rec.get_result(self.asr.stream).strip())
            if txt:
                self._emit_segment(txt)
                self.asr.rec.reset(self.asr.stream)

    def _emit_segment(self, text):
        text = text.strip()
        if not text:
            return
        self.seg_queue.put(("text", text, time.perf_counter()))

    # -- 翻译线程 --------------------------------------------------
    # -- 运行中切换语言 / 引擎 --------------------------------------
    def _clear_pending(self):
        try:
            while True:
                self.seg_queue.get_nowait()
        except queue.Empty:
            pass
        with self._pv_lock:
            self._pv_buf = []
        self._pv_text = ""

    def set_target_lang(self, lang):
        """目标语言立刻生效：下一句就用新语言翻。"""
        if not lang or lang == self.target_lang:
            return False
        self.target_lang = lang
        self._clear_pending()          # 丢掉旧语言还没翻完的内容
        return True

    def set_source_lang(self, lang):
        """切换识别语言：重载识别模型（约 2~3 秒），音频不断流。"""
        if not lang or lang == self.source_lang or self.asr_mode != "multilingual":
            return False
        self._clear_pending()
        with self._asr_lock:
            self.asr = SenseVoiceASR(lang)
        self.source_lang = lang
        return True

    def set_engine(self, mode):
        if not mode or mode == self.asr_mode:
            return False
        self._clear_pending()
        with self._asr_lock:
            if mode == "streaming":
                self.asr = StreamingASR()
            else:
                self.asr = SenseVoiceASR(self.source_lang)
                self.vad = VAD()
        self.asr_mode = mode
        return True

    def _preview_translate(self, txt, now, gap=0.6, min_chars=4):
        """把“已经说到的内容”先翻一遍，作为预览行；正式段一到就覆盖它。"""
        if len(txt) < min_chars or now - self._pv_mt_t < gap:
            return
        if not self.seg_queue.empty():
            return
        self._pv_mt_t = now
        try:
            with self._mt_lock:
                out, _t1, _t2 = self.mt.translate(txt, self.target_lang)
        except Exception as e:  # noqa: BLE001
            log("[预览翻译] 失败:", e)
            return
        out = out.strip()
        if out and self.seg_queue.empty():
            self.on_target(out + "\u258c", 0)

    def _preview_loop(self):
        """说话过程中滚动识别已说的部分，让原文跟着走（不用等句子结束）。"""
        last = 0.0
        while not self._stop.is_set():
            time.sleep(0.12)
            if self.asr_mode != "multilingual":
                continue
            now = time.perf_counter()
            if now - last < 0.70:
                continue
            with self._pv_lock:
                buf = list(self._pv_buf)
            if not buf or sum(len(b) for b in buf) < int(SR * 0.9):
                continue
            last = now
            audio = np.concatenate(buf)[-int(SR * 6):]
            gate = -62.0 + 20.0 * np.log10(max(self._last_gain, 1e-3))
            seg = prep_segment(audio, min_rms_db=gate)
            if seg is None:
                continue
            try:
                with self._asr_lock:
                    txt, _lang, _ms = self.asr.transcribe(seg)
            except Exception as e:  # noqa: BLE001
                log("[预览] 失败:", e)
                continue
            txt = txt.strip()
            if not txt or txt == self._pv_text:
                continue
            self._pv_text = txt
            self.on_partial(txt)                     # 原文跟着走
            self._preview_translate(txt, now)

    def _translate_loop(self):
        """把 VAD 切出来的碎片先攒成"整句"，再识别 + 翻译。

        连续说话时 VAD 会在每个小停顿切一刀，切出来的半句直接翻就会断得很难看。
        这里用"队列静默 0.25 秒"判定句子结束，攒够整句再翻；最多合并 7 秒。
        """
        pending = []
        pend_n = 0

        def flush():
            nonlocal pending, pend_n
            if not pending:
                return
            raw = np.concatenate(pending) if len(pending) > 1 else pending[0]
            pending, pend_n = [], 0
            self._finish_segment(raw)

        while not self._stop.is_set():
            try:
                item = self.seg_queue.get(timeout=0.25)
            except queue.Empty:
                flush()
                continue
            if item is None:
                flush()
                break
            if isinstance(item, tuple):
                flush()
                self._finish_text(item[1], item[2])
                continue
            raw = np.asarray(item, dtype=np.float32)
            pending.append(raw)
            pend_n += len(raw)
            if pend_n >= int(SR * 7.0) or self.seg_queue.qsize() >= 2:
                flush()

    def _finish_segment(self, raw):
        if len(raw) < int(SR * 0.45):       # 不到半秒的碎片基本是噪声
            return
        gate_db = -62.0 + 20.0 * np.log10(max(self._last_gain, 1e-3))
        seg = prep_segment(raw, min_rms_db=gate_db)
        if seg is None:
            seg = raw - float(np.mean(raw))
        t_end = time.perf_counter()
        try:
            with self._asr_lock:
                text, lang, ms = self.asr.transcribe(seg)
        except Exception as e:  # noqa: BLE001
            log("[ASR] 失败:", e)
            return
        self._finish_text(text, t_end, ms)

    def _finish_text(self, text, t_end, t_asr=0.0):
        text = (text or "").strip()
        if not text:
            return
        probe = text.strip(" .。,，!?！？…")
        if len(probe) < 2:
            return
        if probe.isascii() and len(probe.split()) < 2:
            log("[跳过] 碎片:", text)
            return
        self.on_source(text, t_asr)
        box = {}

        def on_delta(partial, _box=box):
            _box["t"] = time.perf_counter()
            self.on_target(partial + "▌", 0)

        try:
            with self._mt_lock:
                out, ttft, total = self.mt.translate(text, self.target_lang, on_delta=on_delta)
        except Exception as e:  # noqa: BLE001
            log("[MT] 失败:", e)
            self.on_status("翻译失败: %s" % e)
            return
        first = box.get("t")
        lag = (first - t_end) * 1000 if first else None
        self.on_target(out, total)
        tag = ("端到端 %0.f ms" % lag) if lag is not None else ("%0.f ms" % total)
        log("[译] %.0fms 首次 / %.0fms 完成 → %s" % (ttft, total, out))
        self.on_status("%s  |  译文首字延迟 %.0f ms" % (tag, ttft))

    def stop(self):
        self._stop.set()
        self.seg_queue.put(None)

    def close(self):
        """退出程序时调用：停线程并关掉自己拉起的翻译服务。"""
        self.stop()
        self.server.shutdown()


# ---------------------------------------------------------------- 图形界面
def run_gui_old(args):
    import tkinter as tk
    from tkinter import ttk, scrolledtext

    root = tk.Tk()
    root.title("BH4GKQ · 本地同声传译 / Local Live Interpreter")
    root.geometry("1240x720")
    root.minsize(1000, 600)
    root.configure(bg="#12141a")

    BG, FG, DIM, ACC = "#12141a", "#e8ecf1", "#8b98a8", "#4ade80"
    PANEL = "#191d26"
    WARN, ERR = "#fbbf24", "#ef4444"

    # ---------- 双语语言表 ----------
    AUTO_LABEL = "自动识别 / Auto"
    LANG_LABEL = {
        "zh": "中文 / Chinese", "en": "英语 / English", "ja": "日语 / Japanese",
        "ko": "韩语 / Korean", "yue": "粤语 / Cantonese", "fr": "法语 / French",
        "de": "德语 / German", "es": "西班牙语 / Spanish", "ru": "俄语 / Russian",
        "ar": "阿拉伯语 / Arabic", "pt": "葡萄牙语 / Portuguese", "it": "意大利语 / Italian",
    }
    LABEL2CODE = {v: k for k, v in LANG_LABEL.items()}
    LABEL2CODE[AUTO_LABEL] = "auto"

    def code_of(cb, default="auto"):
        return LABEL2CODE.get(cb.get(), default)

    def set_code(cb, code):
        for lab, c in LABEL2CODE.items():
            if c == code:
                cb.set(lab)
                return
        cb.set(AUTO_LABEL)

    top = tk.Frame(root, bg=PANEL)
    top.pack(fill="x", side="top")

    def label(parent, text, fg=DIM, size=9, bold=False):
        f = ("Microsoft YaHei UI", size, "bold") if bold else ("Microsoft YaHei UI", size)
        return tk.Label(parent, text=text, bg=parent["bg"], fg=fg, font=f)

    row1 = tk.Frame(top, bg=PANEL)
    row1.pack(fill="x")
    row2 = tk.Frame(top, bg=PANEL)
    row2.pack(fill="x")

    # ---- 右侧：状态灯 + 动作按钮（固定靠右，永不被挤出窗口）----
    lbl_state = label(row1, "未开始 / Idle", fg=DIM, size=10, bold=True)
    lbl_state.pack(side="right", padx=(4, 12), pady=(8, 2))
    status_dot = tk.Canvas(row1, width=14, height=14, bg=PANEL, highlightthickness=0)
    status_dot.pack(side="right", padx=(2, 0), pady=(8, 2))
    dot_id = status_dot.create_oval(3, 3, 12, 12, fill="#6b7280", outline="")

    btn_top = tk.Button(row1, text="置顶 / On Top", bg="#374151", fg=FG, bd=0, padx=10, pady=4,
                        font=("Microsoft YaHei UI", 9))
    btn_top.pack(side="right", padx=4, pady=(8, 2))
    btn_clear = tk.Button(row1, text="清屏 / Clear", bg="#374151", fg=FG, bd=0, padx=10, pady=4,
                          font=("Microsoft YaHei UI", 9))
    btn_clear.pack(side="right", padx=4, pady=(8, 2))
    btn_stop = tk.Button(row1, text="■ 停止 / Stop", command=lambda: None, bg="#4b5563",
                         fg="#ffffff", bd=0, padx=14, pady=4,
                         font=("Microsoft YaHei UI", 10, "bold"))
    btn_stop.pack(side="right", padx=4, pady=(8, 2))
    btn_start = tk.Button(row1, text="▶ 开始 / Start", command=lambda: None, bg="#22c55e",
                          fg="#0b1220", bd=0, padx=14, pady=4,
                          font=("Microsoft YaHei UI", 10, "bold"))
    btn_start.pack(side="right", padx=4, pady=(8, 2))

    # ---- 左侧：输入设备 ----
    label(row1, "输入设备 / Device").pack(side="left", padx=(12, 4), pady=(8, 2))
    devices = []
    default_dev = None
    try:
        import sounddevice as sd
        apis = sd.query_hostapis()
        wasapi = [i for i, a in enumerate(apis) if "WASAPI" in a["name"].upper()]
        try:
            default_dev = int(sd.default.device[0])
        except Exception:  # noqa: BLE001
            default_dev = None
        seen = set()
        all_devs = list(sd.query_devices())
        # 先列 WASAPI 设备（音质和延迟最好）
        for i, d in enumerate(all_devs):
            if d["max_input_channels"] <= 0 or (wasapi and d["hostapi"] not in wasapi):
                continue
            name = d["name"].strip()
            if not name or name in seen:
                continue
            seen.add(name)
            devices.append("%d: %s" % (i, name))
        # 再补上能抓系统声音的回环类设备（立体声混音 / CABLE / VoiceMeeter）
        keys = ("立体声混音", "stereo mix", "loopback", "cable", "voicemeeter")
        for i, d in enumerate(all_devs):
            if d["max_input_channels"] <= 0:
                continue
            name = d["name"].strip()
            low = name.lower()
            if not name or name in seen or not any(k in low or k in name for k in keys):
                continue
            seen.add(name)
            devices.append("%d: %s" % (i, name))
    except Exception as e:  # noqa: BLE001
        log("枚举音频设备失败:", e)
    dev_cb = ttk.Combobox(row1, values=devices, width=28, state="readonly")
    if devices:
        sel = 0
        if default_dev is not None:
            for k, item in enumerate(devices):
                if item.split(":")[0] == str(default_dev):
                    sel = k
                    break
        dev_cb.current(sel)
    dev_cb.pack(side="left", padx=4, pady=(8, 2))

    btn_test = tk.Button(row1, text="试音 / Test", bg="#374151", fg=FG, bd=0,
                         padx=10, pady=3, font=("Microsoft YaHei UI", 9))
    btn_test.pack(side="left", padx=(4, 10), pady=(8, 2))

    # ---- 第二行：语言 + 引擎 ----
    label(row2, "源语言 / From").pack(side="left", padx=(12, 4), pady=(2, 8))
    src_cb = ttk.Combobox(row2, values=[AUTO_LABEL] + [LANG_LABEL[c] for c in LANGS],
                          width=20, state="readonly")
    set_code(src_cb, args.source)
    src_cb.pack(side="left", padx=4, pady=(2, 8))
    label(row2, "→").pack(side="left", padx=2, pady=(2, 8))
    label(row2, "目标语言 / To").pack(side="left", padx=(6, 4), pady=(2, 8))
    tgt_cb = ttk.Combobox(row2, values=[LANG_LABEL[c] for c in LANGS], width=20, state="readonly")
    set_code(tgt_cb, args.target)
    tgt_cb.pack(side="left", padx=4, pady=(2, 8))
    label(row2, "识别引擎 / Engine").pack(side="left", padx=(16, 4), pady=(2, 8))
    eng_cb = ttk.Combobox(row2, values=["多语言精准 / Multilingual", "流式中英 / Streaming zh-en"],
                          width=24, state="readonly")
    eng_cb.current(0 if args.engine == "multilingual" else 1)
    eng_cb.pack(side="left", padx=4, pady=(2, 8))

    # ---------- 波形 / 电平 ----------
    meter_bar = tk.Frame(root, bg=PANEL)
    meter_bar.pack(fill="x")
    wave_cv = tk.Canvas(meter_bar, height=72, bg="#0f1218", highlightthickness=0)
    wave_cv.pack(fill="x", padx=12, pady=(4, 2))
    lbl_level = label(meter_bar, "输入电平 / Input level：—", fg=DIM, size=9)
    lbl_level.pack(anchor="w", padx=14, pady=(0, 4))

    METER = {"buf": np.zeros(4800, dtype=np.float32), "rms": 0.0, "peak": 0.0}
    TESTREC = {"rec": [], "n": 0, "rate": 48000}
    peak_hold = {"v": 0.0, "t": 0.0}

    def meter_feed(y):
        if y is None or len(y) == 0:
            return
        if state.get("test_stream") is not None:            # 试音时留一份录音
            TESTREC["rec"].append(np.asarray(y, dtype=np.float32).copy())
            TESTREC["n"] += len(y)
            while TESTREC["n"] > int(TESTREC["rate"] * 20) and len(TESTREC["rec"]) > 1:
                TESTREC["n"] -= len(TESTREC["rec"].pop(0))
        buf = METER["buf"]
        n = len(buf)
        if len(y) >= n:
            buf[:] = y[-n:]
        else:
            buf[:n - len(y)] = buf[len(y):]
            buf[n - len(y):] = y
        METER["rms"] = float(np.sqrt(np.mean(buf * buf)))
        METER["peak"] = float(np.abs(buf).max())

    def meter_clear():
        METER["buf"][:] = 0.0
        METER["rms"] = 0.0
        METER["peak"] = 0.0

    def draw_meter():
        c = wave_cv
        c.delete("all")
        w = max(c.winfo_width(), 100)
        h = max(c.winfo_height(), 40)
        mid = h / 2
        for frac in (0.25, 0.5, 0.75):
            c.create_line(0, h * frac, w, h * frac, fill="#1b212c")
        c.create_line(0, mid, w, mid, fill="#2a3340")
        buf = METER["buf"]
        peak = METER["peak"]
        gain = max(0.02, peak * 1.15)
        pts = []
        stride = 2
        for px in range(0, w, stride):
            i = int(px * len(buf) / w)
            if i >= len(buf):
                break
            v = float(buf[i]) / gain
            if v > 1.0:
                v = 1.0
            elif v < -1.0:
                v = -1.0
            pts.extend([px, mid - v * (mid - 5)])
        if len(pts) >= 4:
            c.create_line(*pts, fill=ACC if peak > 0.005 else "#3b4657", width=1.4)
        db = 20.0 * np.log10(max(METER["rms"], 1e-7))
        lvl = max(0.0, min(1.0, (db + 60.0) / 60.0))
        c.create_rectangle(0, h - 5, w * lvl, h, fill=ACC if lvl > 0.10 else "#374151", outline="")
        now = time.time()
        if peak >= peak_hold["v"]:
            peak_hold["v"], peak_hold["t"] = peak, now
        elif now - peak_hold["t"] > 1.5:
            peak_hold["v"] *= 0.9
        pk_db = 20.0 * np.log10(max(peak_hold["v"], 1e-7))
        pk_x = w * max(0.0, min(1.0, (pk_db + 60.0) / 60.0))
        c.create_line(pk_x, h - 8, pk_x, h, fill=WARN, width=2)
        if peak < 0.002:
            txt, col = "静音 / Silent", ERR
            if state["running"]:
                txt += "  ← 收不到声音，识别会出错，请检查设备"
        elif peak < 0.02:
            txt, col = "偏小 / Low", WARN
            if state["running"]:
                txt += "  ← 请靠近麦克风或调大录音音量，否则容易听错"
        else:
            txt, col = "正常 / Good", ACC
        lbl_level.configure(text="输入电平 / Input level：%.0f dB   峰值 %.0f dB   %s"
                            % (db, pk_db, txt), fg=col)

    state = {"pipe": None, "stream": None, "running": False, "loading": False,
             "dev": 0, "test_stream": None, "t0": 0.0, "n_seg": 0, "n_tr": 0}
    disp = queue.Queue()

    bottom = tk.Frame(root, bg=PANEL)
    bottom.pack(fill="x", side="bottom")
    status = tk.Label(bottom, text="就绪 / Ready", bg=PANEL, fg=DIM, anchor="w",
                      font=("Microsoft YaHei UI", 9), padx=12, pady=5)
    status.pack(side="left", fill="x", expand=True)
    lbl_timer = tk.Label(bottom, text="", bg=PANEL, fg=DIM, anchor="e",
                         font=("Microsoft YaHei UI", 9, "bold"), padx=12, pady=5)
    lbl_timer.pack(side="right")

    body = tk.Frame(root, bg=BG)
    body.pack(fill="both", expand=True, padx=10, pady=(6, 0))
    body.columnconfigure(0, weight=1)
    body.columnconfigure(1, weight=1)
    body.rowconfigure(1, weight=1)

    tk.Label(body, text="原文 / Source", bg=BG, fg=DIM,
             font=("Microsoft YaHei UI", 9)).grid(row=0, column=0, sticky="w")
    tk.Label(body, text="译文 / Translation", bg=BG, fg=DIM,
             font=("Microsoft YaHei UI", 9)).grid(row=0, column=1, sticky="w")

    left = scrolledtext.ScrolledText(body, wrap="word", bg="#181c24", fg="#c9d6e4",
                                     font=("Microsoft YaHei UI", 15), bd=0, padx=12, pady=10)
    left.grid(row=1, column=0, sticky="nsew", padx=(0, 5))
    right = scrolledtext.ScrolledText(body, wrap="word", bg="#181c24", fg=ACC,
                                      font=("Microsoft YaHei UI", 15), bd=0, padx=12, pady=10)
    right.grid(row=1, column=1, sticky="nsew", padx=(5, 0))
    for w in (left, right):
        w.configure(state="disabled")

    def ui_append(widget, text):
        widget.configure(state="normal")
        widget.insert("end", text + "\n")
        widget.see("end")
        widget.configure(state="disabled")

    def ui_replace_last(widget, text):
        widget.configure(state="normal")
        widget.delete("end-2l", "end-1l")
        widget.insert("end", text + "\n")
        widget.see("end")
        widget.configure(state="disabled")

    ui_state = {"partial": False, "tpart": False}

    def set_state(kind, detail=None):
        conf = {
            "idle": ("#6b7280", "未开始 / Idle"),
            "loading": (WARN, "启动中 / Starting"),
            "running": ("#22c55e", "正在聆听 / Listening"),
            "test": ("#38bdf8", "试音中 / Testing mic"),
            "error": (ERR, "出错 / Error"),
            "stopped": ("#6b7280", "已停止 / Stopped"),
        }
        color, text = conf.get(kind, conf["idle"])
        if detail:
            text = detail
        status_dot.itemconfigure(dot_id, fill=color)
        lbl_state.configure(text=text, fg=color if kind != "idle" else DIM)
        if kind in ("idle", "stopped", "error"):
            root.title("BH4GKQ · 本地同声传译 / Local Live Interpreter")
        elif kind == "running":
            root.title("● BH4GKQ · 正在聆听 / Listening")
        elif kind == "loading":
            root.title("… BH4GKQ · 启动中 / Starting")
        elif kind == "test":
            root.title("◉ BH4GKQ · 试音中 / Mic test")

        if kind in ("idle", "stopped", "error"):
            btn_start.configure(state="normal", text="▶  开始 / Start", bg="#22c55e")
            btn_stop.configure(state="disabled", bg="#4b5563")
            btn_test.configure(state="normal", bg="#374151")
            lbl_timer.configure(text="")
        elif kind == "loading":
            btn_start.configure(state="disabled", text="启动中… / Starting", bg="#2f6b46")
            btn_stop.configure(state="normal", bg=ERR)
            btn_test.configure(state="disabled")
        elif kind == "running":
            btn_start.configure(state="disabled", text="● 聆听中 / Live", bg="#2f6b46")
            btn_stop.configure(state="normal", bg=ERR)
            btn_test.configure(state="disabled")
        elif kind == "test":
            btn_start.configure(state="disabled")
            btn_stop.configure(state="disabled", bg="#4b5563")
            btn_test.configure(state="normal", bg="#38bdf8")

    def tick():
        if state["running"] and state["t0"]:
            sec = int(time.time() - state["t0"])
            lbl_timer.configure(
                text="已聆听 / Elapsed  %02d:%02d    语音段 / Segments %d    译文 / Translations %d"
                     % (sec // 60, sec % 60, state["n_seg"], state["n_tr"]),
                fg=ACC)
        draw_meter()

    def live_change(*_a):
        """运行中改语言/引擎立刻生效；没在跑就留到点开始时用。"""
        p = state.get("pipe")
        if not state["running"] or p is None:
            return
        src, tgt = code_of(src_cb), code_of(tgt_cb)
        eng = "multilingual" if eng_cb.current() == 0 else "streaming"
        ui_state["partial"] = False
        ui_state["tpart"] = False
        status.configure(text="正在切换语言… / Switching…")
        p.set_target_lang(tgt)

        def work():
            try:
                p.set_engine(eng)
                p.set_source_lang(src)
                disp.put(("switched", "%s → %s%s" % (
                    "自动 / Auto" if src == "auto" else LANG_LABEL.get(src, src),
                    LANG_LABEL.get(tgt, tgt),
                    "　（流式中英）" if eng == "streaming" else "")))
            except Exception as e:  # noqa: BLE001
                disp.put(("status", "切换失败 / Switch failed: %s" % e))

        threading.Thread(target=work, daemon=True).start()

    for _cb in (src_cb, tgt_cb, eng_cb):
        _cb.bind("<<ComboboxSelected>>", live_change)

    def pump():
        try:
            while True:
                kind, payload = disp.get_nowait()
                if kind == "source":
                    state["n_seg"] += 1
                    if ui_state["partial"]:
                        ui_replace_last(left, payload)
                        ui_state["partial"] = False
                    else:
                        ui_append(left, payload)
                elif kind == "target":
                    if payload.endswith("▌"):          # 流式中间结果：原地刷新一行
                        if ui_state.get("tpart"):
                            ui_replace_last(right, payload)
                        else:
                            ui_append(right, payload)
                            ui_state["tpart"] = True
                    else:                                   # 句末定稿
                        if ui_state.get("tpart"):
                            ui_replace_last(right, payload)
                            ui_state["tpart"] = False
                        else:
                            ui_append(right, payload)
                        state["n_tr"] += 1
                elif kind == "partial":
                    if payload:
                        if ui_state["partial"]:
                            ui_replace_last(left, payload)
                        else:
                            ui_append(left, payload)
                            ui_state["partial"] = True
                elif kind == "loaded":
                    state.update(running=True, loading=False, t0=time.time(),
                                 n_seg=0, n_tr=0)
                    set_state("running")
                    status.configure(text="正在聆听 / Listening —— 设备 %s @ %d Hz，请说话"
                                     % (dev_cb.get(), payload or 0))
                elif kind == "loadfail":
                    status.configure(text="加载失败 / Load failed: %s" % payload)
                    set_state("error")
                    try:
                        if state.get("stream") is not None:
                            state["stream"].stop()
                            state["stream"].close()
                    except Exception:  # noqa: BLE001
                        pass
                    state.update(loading=False, stream=None, pipe=None)
                elif kind == "switched":
                    ui_append(left, "———— 已切换 / Switched：%s ————" % payload)
                    ui_append(right, "———— 已切换 / Switched：%s ————" % payload)
                    ui_state["partial"] = False
                    ui_state["tpart"] = False
                    status.configure(text="已切换 / Switched：%s　继续说话即可" % payload)
                elif kind == "status":
                    status.configure(text=payload)
        except queue.Empty:
            pass
        tick()
        root.after(60, pump)

    def on_block(y):
        meter_feed(y)
        if state["pipe"] is not None and state["running"]:
            state["pipe"].push_audio(y)

    def open_stream(dev_index, cb_block):
        """打开输入设备并回调 16k 单声道音频；打不开时自动重初始化 PortAudio。"""
        holder = {"r": None}

        def cb(indata, frames, t, stat):  # noqa: ARG001
            x = indata[:, 0].copy()
            y = holder["r"].process(x) if holder["r"] is not None else x
            cb_block(y)

        stream, err, rate = open_input_stream(dev_index, cb)
        if stream is None:
            return None, err, None
        holder["r"] = None if rate == SR else Resampler(rate, SR)
        return stream, None, rate

    def start():
        if state["running"] or state["loading"]:
            return
        stop_test()
        idx = dev_cb.current()
        if idx < 0 or not devices:
            status.configure(text="没有可用输入设备 / No input device")
            set_state("error")
            return
        dev_index = int(devices[idx].split(":")[0])
        eng = "streaming" if eng_cb.get().startswith("流式") else "multilingual"
        pipe = Pipeline(
            asr_mode=eng,
            source_lang=code_of(src_cb, "auto"),
            target_lang=code_of(tgt_cb, "en"),
            on_partial=lambda t: disp.put(("partial", t)),
            on_source=lambda t, ms: disp.put(("source", t)),
            on_target=lambda t, ms: disp.put(("target", t)),
            on_status=lambda t: disp.put(("status", t)),
        )
        state.update(pipe=pipe, dev=dev_index)

        # 关键：先打开麦克风，再加载识别模型。
        # 打包后的 onnxruntime 会干扰 PortAudio，导致之后再开流全部失败。
        meter_clear()
        stream, err, rate = open_stream(dev_index, on_block)
        if stream is None:
            status.configure(text="打开输入设备失败 / Cannot open device: %s" % err)
            set_state("error")
            state.update(pipe=None)
            return
        state.update(stream=stream, loading=True)
        set_state("loading")
        status.configure(text="麦克风已打开 @ %d Hz，正在加载翻译与识别引擎…（首次约 1 分钟）" % rate)

        def work():
            try:
                pipe.load()
                disp.put(("loaded", rate))
            except Exception as e:  # noqa: BLE001
                disp.put(("loadfail", str(e)))

        threading.Thread(target=work, daemon=True).start()

    def stop():
        if state["loading"] and not state["running"]:
            state.update(loading=False)
            try:
                state["pipe"].stop()
            except Exception:  # noqa: BLE001
                pass
            set_state("stopped")
            status.configure(text="已取消 / Cancelled")
            return
        if not state["running"]:
            return
        try:
            state["stream"].stop()
            state["stream"].close()
        except Exception:  # noqa: BLE001
            pass
        try:
            state["pipe"].flush()
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.2)
        try:
            state["pipe"].stop()
        except Exception:  # noqa: BLE001
            pass
        state.update(running=False, stream=None)
        set_state("stopped")
        status.configure(text="已停止 / Stopped —— 共 %d 段，%d 条译文"
                         % (state["n_seg"], state["n_tr"]))

    def stop_test():
        if state["test_stream"] is not None:
            try:
                state["test_stream"].stop()
                state["test_stream"].close()
            except Exception:  # noqa: BLE001
                pass
            state["test_stream"] = None
            btn_test.configure(text="试音 / Test", bg="#374151")
            if not state["running"] and not state["loading"]:
                set_state("idle")

    def save_test_wav():
        if not TESTREC["rec"]:
            return None
        try:
            data = np.concatenate(TESTREC["rec"])
            path = os.path.join(app_dir(), "mic_test.wav")
            with wave.open(path, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(int(TESTREC["rate"]))
                w.writeframes((np.clip(data, -1, 1) * 32767).astype(np.int16).tobytes())
            return path
        except Exception:  # noqa: BLE001
            return None
        finally:
            TESTREC["rec"] = []
            TESTREC["n"] = 0

    def toggle_test():
        if state["test_stream"] is not None:
            stop_test()
            saved = save_test_wav()
            if saved:
                status.configure(text="试音结束，录音已存为 mic_test.wav（若识别丢字，把这个文件发出来）")
            else:
                status.configure(text="试音结束 / Mic test stopped")
            return
        if state["running"] or state["loading"]:
            status.configure(text="正在翻译中，先停止再试音 / Stop listening first")
            return
        idx = dev_cb.current()
        if idx < 0 or not devices:
            status.configure(text="没有可用输入设备 / No input device")
            return
        dev_index = int(devices[idx].split(":")[0])
        meter_clear()
        stream, err, rate = open_stream(dev_index, meter_feed)
        if stream is None:
            status.configure(text="打开设备失败 / Cannot open device: %s" % err)
            set_state("error")
            return
        state["test_stream"] = stream
        TESTREC["rate"] = int(rate or 48000)
        TESTREC["rec"] = []
        TESTREC["n"] = 0
        btn_test.configure(text="停止试音 / Stop", bg="#38bdf8")
        set_state("test")
        status.configure(text="试音中 / Mic test：对着麦克风说话，看下方波形是否跳动，"
                              "电平显示「正常」即可。设备 %s @ %d Hz" % (dev_cb.get(), rate))

    def clear():
        for w in (left, right):
            w.configure(state="normal")
            w.delete("1.0", "end")
            w.configure(state="disabled")
        ui_state["partial"] = False
        state.update(n_seg=0, n_tr=0)
        lbl_timer.configure(text="")

    def toggle_top():
        new = not bool(root.attributes("-topmost"))
        root.attributes("-topmost", new)
        btn_top.configure(bg="#22c55e" if new else "#374151", fg="#0b1220" if new else FG)

    def on_close():
        try:
            stop_test()
        except Exception:  # noqa: BLE001
            pass
        try:
            stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            if state.get("pipe") is not None:
                state["pipe"].close()
        except Exception:  # noqa: BLE001
            pass
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    btn_start.configure(command=start)
    btn_stop.configure(command=stop)
    btn_test.configure(command=toggle_test)
    btn_clear.configure(command=clear)
    btn_top.configure(command=toggle_top)

    def prewarm():
        """程序一打开就在后台把翻译引擎准备好，用户点开始时几乎零等待。"""
        try:
            srv = get_server()
            if srv.is_up():
                disp.put(("status", "翻译服务已就绪 / Service ready，正在预热引擎…"))
            else:
                disp.put(("status", "正在后台启动翻译服务…（约 10–30 秒） / Starting service…"))
                if not srv.ensure():
                    disp.put(("status", "翻译服务启动失败 / Service failed，点开始时将重试"))
                    return
            t0 = time.perf_counter()
            MTClient().warmup()
            disp.put(("status", "翻译引擎就绪（预热 %.0f 秒）/ Engine ready —— 可点「开始」，"
                                "或先点「试音」检查麦克风" % (time.perf_counter() - t0)))
        except Exception as e:  # noqa: BLE001
            disp.put(("status", "翻译引擎准备失败 / Engine error: %s" % e))

    set_state("idle")
    status.configure(text="就绪 / Ready —— 点「试音」可先确认麦克风有声音")
    if not args.gui_smoke:
        threading.Thread(target=prewarm, daemon=True).start()

    pump()
    if args.gui_smoke:
        root.after(1200, root.destroy)
    elif getattr(args, "gui_demo", False):
        root.after(1500, toggle_test)
    elif getattr(args, "gui_run", False):
        root.after(1500, start)
    root.mainloop()


def run_headless(args, files):
    src = args.source
    pipe = Pipeline(asr_mode=args.engine, source_lang=src, target_lang=args.target,
                    on_partial=lambda t: None,
                    on_source=lambda t, ms: log("  [识别 %.0fms] %s" % (ms, t)),
                    on_target=lambda t, ms: log("  [译文] %s" % t),
                    on_status=lambda t: log("  " + t))
    log("加载模型…")
    pipe.load()
    for f in files:
        log("\n▶ %s  (目标: %s)" % (f, LANG_CN.get(args.target, args.target)))
        x = read_wav(f)
        dur = len(x) / SR
        t0 = time.perf_counter()
        block = int(0.1 * SR)
        for i in range(0, len(x), block):
            pipe.push_audio(x[i:i + block])
            if not args.fast:
                time.sleep(0.1)
        pipe.flush()
        time.sleep(0.4)
        while not pipe.seg_queue.empty():
            time.sleep(0.1)
        log("  处理 %.2fs 音频 用时 %.2fs" % (dur, time.perf_counter() - t0))
    pipe.stop()


def supported_rates(dev_index, channels=1, prefer=SR):
    """用 check_input_settings 问声卡支持哪些采样率（不真的开流）。"""
    import sounddevice as sd
    try:
        native = int(sd.query_devices(dev_index)["default_samplerate"]) or 48000
    except Exception:  # noqa: BLE001
        native = 48000
    cands = []
    for r in (prefer, native, 48000, 44100, 32000, 22050):
        if r and int(r) not in cands:
            cands.append(int(r))
    ok = []
    for r in cands:
        try:
            sd.check_input_settings(device=dev_index, channels=channels,
                                    samplerate=r, dtype="float32")
            ok.append(r)
        except Exception:  # noqa: BLE001
            pass
    if prefer in ok:
        return [prefer] + [r for r in ok if r != prefer]
    return ok


def input_candidates(dev_index):
    """候选设备：(索引, 名称, 主机API)。WASAPI 打不开时回退到同名设备的 MME/DirectSound。"""
    import sounddevice as sd
    try:
        devs = list(sd.query_devices())
        apis = [a["name"] for a in sd.query_hostapis()]
    except Exception:  # noqa: BLE001
        return [(dev_index, "?", "?")]
    out = []
    seen = set()

    def add(idx):
        if idx is None:
            return
        try:
            idx = int(idx)
        except Exception:  # noqa: BLE001
            return
        if idx < 0 or idx >= len(devs) or idx in seen:
            return
        d = devs[idx]
        if d["max_input_channels"] <= 0:
            return
        seen.add(idx)
        api = apis[d["hostapi"]] if d["hostapi"] < len(apis) else "?"
        out.append((idx, d["name"].strip(), api))

    add(dev_index)
    base = devs[dev_index]["name"].strip() if 0 <= dev_index < len(devs) else ""
    if base:
        # 加上同名设备（其它主机 API，例如 MME 版）
        for k, d in enumerate(devs):
            if d["max_input_channels"] > 0 and d["name"].strip() == base:
                add(k)
    try:
        add(sd.default.device[0])
    except Exception:  # noqa: BLE001
        pass
    # 最后兜底：任何 MME 输入设备
    for k, d in enumerate(devs):
        if d["max_input_channels"] > 0 and "MME" in apis[d["hostapi"]] and len(out) < 6:
            add(k)
    return out or [(dev_index, "?", "?")]


def open_input_stream(dev_index, callback, channels=1, rates=None):
    """打开输入流：先试首选设备的可用采样率，失败则换主机 API（MME 等）再试。"""
    import sounddevice as sd
    tried = []
    for idx, nm, api in input_candidates(dev_index):
        seq = list(rates) if rates else []
        if not seq:
            seq = [SR] + supported_rates(idx, channels)
            try:
                nat = int(sd.query_devices(idx)["default_samplerate"]) or 48000
                for r in (nat, 48000, 44100, 16000):
                    if r not in seq:
                        seq.append(r)
            except Exception:  # noqa: BLE001
                pass
        for rate in seq:
            if (idx, rate) in tried:
                continue
            tried.append((idx, rate))
            try:
                stream = sd.InputStream(device=idx, channels=channels, samplerate=rate,
                                        dtype="float32", callback=callback,
                                        blocksize=max(int(rate * 0.1), 160))
                stream.start()
                log("[AUDIO] 打开成功: #%d %s [%s] @ %d Hz" % (idx, nm, api, rate))
                return stream, None, rate
            except Exception as e:  # noqa: BLE001
                last = e
    log("[AUDIO] 所有候选都失败: %s" % last)
    return None, last, None


def run_devices(args):
    """列出可用的输入设备（含系统声音回环），便于排查。"""
    lines = []
    try:
        import sounddevice as sd
        lines.append("麦克风 / 输入设备:")
        for i, d in enumerate(sd.query_devices()):
            if d["max_input_channels"] > 0:
                lines.append("  %3d  %s  (%d ch @ %d Hz)"
                             % (i, d["name"], d["max_input_channels"], d["default_samplerate"]))
    except Exception as e:  # noqa: BLE001
        lines.append("枚举麦克风失败: %s" % e)
    lines.append("")
    try:
        import pyaudiowpatch as pa
        p = pa.PyAudio()
        lines.append("系统声音（WASAPI 回环，可直接翻译本机播放的声音）:")
        n = 0
        for i in range(p.get_device_count()):
            d = p.get_device_info_by_index(i)
            if d.get("isLoopbackDevice"):
                n += 1
                lines.append("  %3d  %s  @ %d Hz"
                             % (int(d["index"]), str(d["name"]).replace("[Loopback]", "").strip(),
                                int(d["defaultSampleRate"])))
        if n == 0:
            lines.append("  （没有找到回环设备）")
        p.terminate()
    except Exception as e:  # noqa: BLE001
        lines.append("枚举系统声音失败: %s" % e)
    text = "\n".join(lines)
    print(text)
    try:
        with open(os.path.join(app_dir(), "devices.txt"), "w", encoding="utf-8") as f:
            f.write(text)
    except Exception:  # noqa: BLE001
        pass
    return 0


def run_audiodiag(args):
    """深度音频诊断：写入 audio_diag.txt，用于排查打包后打不开麦克风的问题。"""
    lines = []

    def rec(t):
        lines.append(str(t))
        log(t)

    rec("=== 音频诊断 ===")
    rec("frozen   : %s" % getattr(sys, "frozen", False))
    rec("MEIPASS  : %s" % getattr(sys, "_MEIPASS", "-"))
    rec("exe      : %s" % sys.executable)

    try:
        import sounddevice as sd
        rec("sounddevice: %s" % sd.__version__)
        rec("sd.__file__: %s" % getattr(sd, "__file__", "-"))
        try:
            rec("sd._libname: %s" % getattr(sd, "_libname", "-"))
        except Exception as e:  # noqa: BLE001
            rec("sd._libname 读取失败: %r" % e)
        try:
            import _sounddevice_data
            rec("_sounddevice_data: %s" % list(_sounddevice_data.__path__))
        except Exception as e:  # noqa: BLE001
            rec("_sounddevice_data 导入失败: %r" % e)
        try:
            rec("PortAudio: %s" % (sd.get_portaudio_version(),))
        except Exception as e:  # noqa: BLE001
            rec("PortAudio 版本失败: %r" % e)
        rec("")
        for ai, a in enumerate(sd.query_hostapis()):
            rec("API %d %-22s devices=%d default_in=%s"
                % (ai, a["name"], len(a["devices"]), a.get("default_input_device")))
        rec("")
        try:
            rec("default.device = %r" % (sd.default.device,))
        except Exception as e:  # noqa: BLE001
            rec("default.device 失败: %r" % e)
        rec("")
        for idx in (40, 41, 48):
            try:
                d = sd.query_devices(idx)
                rec("dev %d: %s  in_ch=%d sr=%d api=%s"
                    % (idx, d["name"], d["max_input_channels"],
                       d["default_samplerate"],
                       sd.query_hostapis(d["hostapi"])["name"]))
                for ch in (1, 2):
                    for rate in (16000, 44100, 48000):
                        try:
                            sd.check_input_settings(device=idx, channels=ch,
                                                    samplerate=rate, dtype="float32")
                            rec("   check ch=%d %5d Hz OK" % (ch, rate))
                        except Exception as e:  # noqa: BLE001
                            rec("   check ch=%d %5d Hz FAIL %s" % (ch, rate, str(e)[:70]))
            except Exception as e:  # noqa: BLE001
                rec("dev %d 查询失败: %r" % (idx, e))
        rec("")
        rec("--- 实际打开尝试 (dev 40, ch=1) ---")
        for rate in (48000, 44100, 16000):
            got = {"n": 0}

            def _cb(indata, frames, t, st):  # noqa: ARG001
                got["n"] += frames

            try:
                st = sd.InputStream(device=40, channels=1, samplerate=rate,
                                    dtype="float32", callback=_cb,
                                    blocksize=int(rate * 0.1))
                st.start()
                time.sleep(0.5)
                st.stop()
                st.close()
                rec("  %5d Hz OK frames=%d" % (rate, got["n"]))
            except Exception as e:  # noqa: BLE001
                rec("  %5d Hz FAIL %s" % (rate, e))
    except Exception as e:  # noqa: BLE001
        rec("sounddevice 诊断中断: %r" % e)

    rec("")
    rec("=== PyAudio 备选 ===")
    try:
        import pyaudio
        pa = pyaudio.PyAudio()
        rec("PyAudio %s 设备数=%d" % (pyaudio.__version__, pa.get_device_count()))
        for i in range(pa.get_device_count()):
            try:
                info = pa.get_device_info_by_index(i)
                if info.get("maxInputChannels", 0) <= 0:
                    continue
                rec("  %3d ch=%d sr=%.0f %s"
                    % (i, info["maxInputChannels"], info["defaultSampleRate"], info["name"]))
            except Exception:  # noqa: BLE001
                continue
        for rate in (48000, 44100, 16000):
            try:
                st = pa.open(format=pyaudio.paFloat32, channels=1, rate=rate,
                             input=True, input_device_index=40, frames_per_buffer=int(rate * 0.1))
                st.close()
                rec("  %5d Hz 打开成功" % rate)
            except Exception as e:  # noqa: BLE001
                rec("  %5d Hz 失败 %s" % (rate, str(e)[:80]))
        pa.terminate()
    except Exception as e:  # noqa: BLE001
        rec("PyAudio 不可用: %r" % e)

    path = os.path.join(app_dir(), "audio_diag.txt")
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
        log("诊断已写入:", path)
    except Exception as e:  # noqa: BLE001
        log("写诊断失败:", e)


def run_doctor(args):
    """打包后自检：把结果写到 exe 旁边的 doctor_report.txt（无控制台也能查）。"""
    lines = []

    def rec(s):
        lines.append(s)
        log(s)

    rec("BH4GKQ 自检报告")
    rec("=" * 60)
    rec("app_dir : %s" % app_dir())
    rec("models  : %s" % MODELS)
    rec("llama   : %s" % LLAMA_SERVER)
    rec("gguf    : %s" % MT_GGUF)
    rec("mt_url  : %s" % MT_URL)
    rec("")
    ok = True
    checks = [
        ("sense_voice", SENSE_VOICE),
        ("sv_tokens", SENSE_TOKENS),
        ("vad", VAD_MODEL),
        ("zip_encoder", os.path.join(ZIP_DIR, "encoder.int8.onnx")),
        ("llama_server", LLAMA_SERVER),
        ("gguf", MT_GGUF),
    ]
    for name, p in checks:
        good = bool(p) and os.path.exists(p)
        ok = ok and good
        rec("  %-12s %-7s %s" % (name, "OK" if good else "MISSING", p or "(未找到)"))
    rec("")

    # ---- 音频设备与麦克风电平 ----
    rec("")
    try:
        import sounddevice as sd
        apis = sd.query_hostapis()
        wasapi = [i for i, a in enumerate(apis) if "WASAPI" in a["name"].upper()]
        seen = set()
        devs = []
        for i, d in enumerate(sd.query_devices()):
            if d["max_input_channels"] <= 0 or (wasapi and d["hostapi"] not in wasapi):
                continue
            nm = d["name"].strip()
            if not nm or nm in seen:
                continue
            seen.add(nm)
            devs.append((i, nm))
        rec("输入设备 (WASAPI):")
        for i, nm in devs[:12]:
            rec("  %3d  %s" % (i, nm))
        if not devs:
            ok = False
            rec("  (没有可用输入设备)")
        else:
            try:
                di = int(sd.default.device[0])
            except Exception:  # noqa: BLE001
                di = None
            target = None
            for i, nm in devs:
                if di is not None and i == di:
                    target = (i, nm)
                    break
            if target is None:
                target = devs[0]
            rec("")
            rec("麦克风电平测试 (2 秒): %d  %s" % target)
            got = {"n": 0, "peak": 0.0}

            def _cb(indata, frames, t, st):  # noqa: ARG001
                got["n"] += frames
                got["peak"] = max(got["peak"], float(np.abs(indata).max()))

            stream, err0, rate0 = open_input_stream(target[0], _cb)
            if stream is not None:
                rec("  打开成功 @ %d Hz" % rate0)
                time.sleep(2.0)
                stream.stop()
                stream.close()
                db = 20.0 * np.log10(max(got["peak"], 1e-7))
                rec("  收到 %d 帧，峰值 %.4f (%.0f dBFS)  %s"
                    % (got["n"], got["peak"], db,
                       "有声音" if got["peak"] > 0.01 else "静音/极小"))
            else:
                rec("  打不开: %s" % err0)
                rec("  逐个设备探测:")
                any_ok = False
                for di2, nm2 in devs[:8]:
                    g2 = {"n": 0, "peak": 0.0}

                    def _cb2(indata, frames, t, st, g2=g2):  # noqa: ARG001
                        g2["n"] += frames
                        g2["peak"] = max(g2["peak"], float(np.abs(indata).max()))

                    st2, e2, r2 = open_input_stream(di2, _cb2)
                    if st2 is None:
                        rec("    %3d %-38s 失败: %s" % (di2, nm2[:38], str(e2)[:60]))
                    else:
                        time.sleep(0.6)
                        st2.stop()
                        st2.close()
                        any_ok = True
                        rec("    %3d %-38s OK @ %d Hz peak=%.4f"
                            % (di2, nm2[:38], r2, g2["peak"]))
                if not any_ok:
                    ok = False
                    rec("  结论: 没有任何输入设备能打开")
    except Exception as e:  # noqa: BLE001
        ok = False
        rec("音频子系统测试失败: %r" % e)



    srv = get_server()
    rec("翻译服务当前状态: %s" % ("运行中" if srv.is_up() else "未运行"))
    up = srv.ensure()
    rec("ensure(): %s" % up)
    if not up:
        ok = False

    try:
        mt = MTClient()
        ms = mt.warmup()
        rec("预热耗时: %.0f ms" % ms)
        out, ttft, total = mt.translate("今天天气不错，我们去公园散步。", "en")
        rec("翻译测试(中→英): %s   [%.0f ms]" % (out, total))
    except Exception as e:  # noqa: BLE001
        ok = False
        rec("翻译失败: %r" % e)

    wav = os.path.join(app_dir(), "samples", "zh_1.wav")
    if os.path.exists(wav):
        try:
            asr = SenseVoiceASR()
            x = read_wav(wav)
            t0 = time.perf_counter()
            text, lang, ms = asr.transcribe(x)
            rec("识别测试(%.2fs 音频): %.0f ms  lang=%s" % (len(x) / SR, ms, lang))
            rec("   -> %s" % text)
        except Exception as e:  # noqa: BLE001
            ok = False
            rec("识别失败: %r" % e)
    else:
        rec("(找不到测试音频，跳过识别)")

    rec("")
    rec("加载识别模型后再测一次音频（验证 onnxruntime 是否干扰声卡）:")
    try:
        import sounddevice as sd
        try:
            sd.check_input_settings(device=target[0] if devs else 0, channels=1,
                                    samplerate=(supported_rates(devs[0][0]) or [48000])[0],
                                    dtype="float32")
            rec("  check_input_settings: OK")
        except Exception as e:  # noqa: BLE001
            rec("  check_input_settings 失败: %s" % e)
        g3 = {"n": 0}

        def _cb3(indata, frames, t, st):  # noqa: ARG001
            g3["n"] += frames

        if devs:
            st3, e3, r3 = open_input_stream(devs[0][0], _cb3)
            if st3 is None:
                rec("  再次开流失败: %s  ← 这就是必须先开麦再加载模型的原因" % e3)
            else:
                time.sleep(0.5)
                st3.stop()
                st3.close()
                rec("  再次开流 OK @ %d Hz" % r3)
    except Exception as e:  # noqa: BLE001
        rec("  复测异常: %r" % e)
    rec("")
    rec("结论: %s" % ("PASS" if ok else "FAIL"))
    path = os.path.join(app_dir(), "doctor_report.txt")
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
        log("报告已写入:", path)
    except Exception as e:  # noqa: BLE001
        log("写报告失败:", e)


def run_mic(args):
    """从真实声卡设备采集若干秒并翻译，用于端到端联调。"""
    import sounddevice as sd
    dev = int(args.mic)
    info = sd.query_devices(dev)
    fs = int(info["default_samplerate"]) or 48000
    log("设备: %d  %s" % (dev, info["name"]))
    pipe = Pipeline(
        asr_mode=args.engine, source_lang=args.source, target_lang=args.target,
        on_partial=lambda t: (sys.stdout.write("\r  预览: " + t + "          ") if t else None),
        on_source=lambda t, ms: log("\n  [识别 %.0fms] %s" % (ms, t)),
        on_target=lambda t, ms: log("  [译文] %s" % t),
        on_status=lambda t: log("  " + t),
    )
    log("加载模型…")
    pipe.load()

    rs = {"r": None}
    peak = {"v": 0.0}

    def cb(indata, frames, t, stat):  # noqa: ARG001
        x = indata[:, 0].copy()
        peak["v"] = max(peak["v"], float(np.abs(x).max()) if len(x) else 0.0)
        pipe.push_audio(rs["r"].process(x) if rs["r"] else x)

    stream, last_err = None, None
    for rate in (SR, fs, 44100, 48000):
        try:
            stream = sd.InputStream(device=dev, channels=1, samplerate=rate,
                                    dtype="float32", callback=cb,
                                    blocksize=max(int(rate * 0.1), 160))
            stream.start()
            rs["r"] = None if rate == SR else Resampler(rate, SR)
            log("开始采集 @ %d Hz，持续 %.0f 秒…" % (rate, args.seconds))
            break
        except Exception as e:  # noqa: BLE001
            stream, last_err = None, e
    if stream is None:
        log("打开设备失败: %s" % last_err)
        return

    t0 = time.perf_counter()
    try:
        while time.perf_counter() - t0 < args.seconds:
            time.sleep(0.2)
    except KeyboardInterrupt:
        log("\n中断")
    stream.stop()
    stream.close()
    log("\n采集结束，峰值电平 %.3f %s" % (peak["v"], "(有声音)" if peak["v"] > 0.01 else "(几乎静音!)"))
    pipe.flush()
    time.sleep(2.0)
    pipe.stop()


def run_selftest(args):
    """无界面端到端自检：自己拉起内置引擎 → 翻译 → 识别，结果写入 selftest.txt。"""
    lines = []

    def rec(msg):
        lines.append(str(msg))
        log(msg)

    ok = True
    rec("BH4GKQ 端到端自检  " + time.strftime("%Y-%m-%d %H:%M:%S"))
    rec("=" * 56)
    rec("app_dir: %s" % app_dir())
    rec("llama  : %s" % LLAMA_SERVER)
    rec("gguf   : %s" % MT_GGUF)
    rec("models : %s" % MODELS)
    try:
        srv = get_server(status=lambda t: log(t))
        if not srv.ensure():
            ok = False
            rec("翻译服务启动失败")
        else:
            mt = MTClient()
            ms = mt.warmup()
            rec("预热: %.0f ms" % ms)
            out, _t1, total = mt.translate("今天的会议推迟到下午三点。", "en")
            rec("zh→en: %s   (%.0f ms)" % (out, total))
            out2, _t2, total2 = mt.translate("The deadline is next Friday.", "zh")
            rec("en→zh: %s   (%.0f ms)" % (out2, total2))
            if not (out.strip() and out2.strip()):
                ok = False
                rec("翻译没有输出")
    except Exception as e:  # noqa: BLE001
        ok = False
        rec("翻译失败: %s" % e)

    cand = [os.path.join(app_dir(), "samples", "zh_1.wav")]
    wav = None
    for p in cand:
        if os.path.exists(p):
            wav = p
            break
    if wav is None:
        ok = False
        rec("没有找到测试音频（samples\zh_1.wav）")
    else:
        try:
            rec("测试音频: %s" % wav)
            asr = SenseVoiceASR("zh")
            x = read_wav(wav)
            t0 = time.perf_counter()
            txt, lang, _ms = asr.transcribe(x)
            rec("识别(%.0f ms): %s" % ((time.perf_counter() - t0) * 1000, txt))
            if not txt.strip():
                ok = False
                rec("识别没有输出")
        except Exception as e:  # noqa: BLE001
            ok = False
            rec("识别失败: %s" % e)

    rec("结论: " + ("PASS —— 引擎与模型都在程序目录内，可直接使用" if ok else "FAIL"))
    try:
        with open(os.path.join(app_dir(), "selftest.txt"), "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    except Exception:  # noqa: BLE001
        pass
    return 0 if ok else 1


def crash_log(text):
    """把出错信息写到 exe 旁边的 crash.log，保证“打不开”也有据可查。"""
    try:
        with open(os.path.join(app_dir(), "crash.log"), "a", encoding="utf-8") as f:
            f.write("%s\n%s\n\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), text))
    except Exception:  # noqa: BLE001
        pass


def fatal_dialog(text):
    crash_log(text)
    try:
        import tkinter as tk
        from tkinter import messagebox
        r = tk.Tk()
        r.withdraw()
        messagebox.showerror(
            "BH4GKQ 启动失败 / Startup failed",
            "程序启动时出错，详细信息已写入 crash.log。\n\n" + text[-1200:])
        r.destroy()
    except Exception:  # noqa: BLE001
        pass



def run_gui(args):
    """新界面（ui_v2）；任何异常都退回旧界面，保证能用。"""
    try:
        import ui_v2
        return ui_v2.run(args, sys.modules[__name__])
    except Exception as e:  # noqa: BLE001
        log("[UI] 新界面不可用，回退旧界面:", e)
        import traceback
        traceback.print_exc()
        return run_gui_old(args)


def main():
    try:
        _main()
    except SystemExit:
        raise
    except KeyboardInterrupt:
        pass
    except BaseException:  # noqa: BLE001
        import traceback
        fatal_dialog(traceback.format_exc())


def _main():
    ap = argparse.ArgumentParser(description="BH4GKQ 本地同声传译")
    ap.add_argument("--engine", choices=["multilingual", "streaming"], default="multilingual",
                    help="multilingual=SenseVoice(中英日韩粤)  streaming=流式中英低延迟")
    ap.add_argument("--source", default="auto", help="源语言代码, auto 为自动判别")
    ap.add_argument("--target", default="en", help="目标语言代码")
    ap.add_argument("--selftest", action="store_true", help="无界面自检")
    ap.add_argument("--wav", nargs="*", help="命令行翻译音频文件")
    ap.add_argument("--fast", action="store_true", help="不按实时速度喂入")
    ap.add_argument("--gui-smoke", action="store_true", help="界面自检(1.2 秒后自动关闭)")
    ap.add_argument("--gui-demo", action="store_true", help="界面演示(自动开始试音)")
    ap.add_argument("--gui-run", action="store_true", help="界面演示(自动点开始)")
    ap.add_argument("--doctor", action="store_true", help="自检并把报告写到程序目录")
    ap.add_argument("--audiodiag", action="store_true", help="音频子系统深度诊断")
    ap.add_argument("--devices", action="store_true", help="列出麦克风与系统声音设备后退出")
    ap.add_argument("--mic", type=int, help="从指定设备实时采集并翻译（设备号见 --gui 列表）")
    ap.add_argument("--seconds", type=float, default=15.0, help="--mic 模式采集时长")
    args = ap.parse_args()

    if args.devices:
        return run_devices(args)
    if args.audiodiag:
        run_audiodiag(args)
        return
    if args.doctor:
        run_doctor(args)
        return
    if args.selftest:
        return run_selftest(args)
        return
    if args.mic is not None:
        run_mic(args)
        return
    if args.wav:
        run_headless(args, args.wav)
        return
    run_gui(args)


if __name__ == "__main__":
    main()
