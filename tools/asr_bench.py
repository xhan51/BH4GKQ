
# -*- coding: utf-8 -*-
import wave, time, os, sys
import numpy as np
import sherpa_onnx

MODELS = os.environ.get("HYSIMUL_MODELS", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "models"))
AUDIO  = os.environ.get("HYSIMUL_AUDIO", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "samples"))
SR = 16000

def read_wav(path):
    with wave.open(path, 'rb') as w:
        sr, ch, sw, n = w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getnframes()
        raw = w.readframes(n)
    if sw == 2:
        x = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    elif sw == 4:
        x = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
    else:
        raise ValueError("sampwidth %d" % sw)
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    return sr, x

def resample(x, sr, target=SR):
    if sr == target:
        return x
    n_out = int(round(len(x) / sr * target))
    idx = np.linspace(0, len(x) - 1, n_out, dtype=np.float64)
    return np.interp(idx, np.arange(len(x)), x).astype(np.float32)

print("=" * 78)
print("SENSEVOICE  (multilingual offline: zh / en / ja / ko / yue)")
print("=" * 78)
t0 = time.perf_counter()
rec = sherpa_onnx.OfflineRecognizer.from_sense_voice(
    model=os.path.join(MODELS, "sense-voice", "model.int8.onnx"),
    tokens=os.path.join(MODELS, "sense-voice", "tokens.txt"),
    num_threads=4, use_itn=True, language="auto", debug=False,
)
print("load: %.0f ms\n" % ((time.perf_counter() - t0) * 1000))

for f in ["zh_1.wav", "en_1.wav", "ja_1.wav", "zh_2.wav"]:
    p = os.path.join(AUDIO, f)
    sr, x = read_wav(p)
    x = resample(x, sr)
    dur = len(x) / SR
    st = rec.create_stream()
    st.accept_waveform(SR, x)
    t0 = time.perf_counter()
    rec.decode_stream(st)
    dt = time.perf_counter() - t0
    r = st.result
    lang = getattr(r, "lang", "?")
    emo = getattr(r, "emotion", "")
    print("[%s] dur=%.2fs  decode=%.0fms  RTF=%.3f  lang=%s %s" % (f, dur, dt * 1000, dt / dur, lang, emo))
    print("      -> %s" % r.text.strip())

print()
print("=" * 78)
print("STREAMING ZIPFORMER bilingual zh-en  (chunk = 200 ms, true streaming)")
print("=" * 78)
t0 = time.perf_counter()
orec = sherpa_onnx.OnlineRecognizer.from_transducer(
    tokens=os.path.join(MODELS, "zipformer-zh-en", "tokens.txt"),
    encoder=os.path.join(MODELS, "zipformer-zh-en", "encoder.int8.onnx"),
    decoder=os.path.join(MODELS, "zipformer-zh-en", "decoder.onnx"),
    joiner=os.path.join(MODELS, "zipformer-zh-en", "joiner.int8.onnx"),
    num_threads=4, sample_rate=SR, feature_dim=80,
    decoding_method="greedy_search",
)
print("load: %.0f ms\n" % ((time.perf_counter() - t0) * 1000))

for f in ["zh_1.wav", "en_1.wav"]:
    p = os.path.join(AUDIO, f)
    sr, x = read_wav(p)
    x = resample(x, sr)
    dur = len(x) / SR
    stream = orec.create_stream()
    chunk = int(0.2 * SR)
    first_partial_at = None
    total_compute = 0.0
    last = ""
    for i in range(0, len(x), chunk):
        seg = x[i:i + chunk]
        stream.accept_waveform(SR, seg)
        while orec.is_ready(stream):
            c0 = time.perf_counter()
            orec.decode_stream(stream)
            total_compute += time.perf_counter() - c0
        txt = orec.get_result(stream).strip()
        if txt and first_partial_at is None:
            first_partial_at = (i + len(seg)) / SR
        if txt:
            last = txt
    print("[%s] dur=%.2fs  compute=%.0fms  RTF=%.3f  first_partial_after=%.1fs audio" %
          (f, dur, total_compute * 1000, total_compute / dur, first_partial_at or -1))
    print("      -> %s" % last)
