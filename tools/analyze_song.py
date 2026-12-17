"""Song analysis for a show: loudness envelopes (20 Hz, 0..1) and note onsets snapped
to an eighth-note grid. Needs librosa (pip install librosa).

    python3 tools/analyze_song.py song.mp3 > analysis.json
"""
import json
import sys

import librosa
import numpy as np

ENV_RATE = 20


def envelopes(y, sr):
    hop = sr // ENV_RATE
    S = np.abs(librosa.stft(y, n_fft=2048, hop_length=hop)) ** 2
    f = librosa.fft_frequencies(sr=sr, n_fft=2048)
    out = {}
    for name, lo, hi in (("all", 20, 16000), ("low", 20, 200), ("mid", 200, 2500), ("high", 2500, 16000)):
        e = S[(f >= lo) & (f < hi)].sum(axis=0)
        db = 10 * np.log10(e + 1e-10)
        top = np.percentile(db, 99.5)
        v = np.clip((db - (top - 45)) / 45, 0, 1)
        out[name] = [round(float(x), 2) for x in v]
    return out


def onsets(y, sr):
    hop = 128
    oenv = librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop)
    oenv = oenv / oenv.max()
    ons = librosa.onset.onset_detect(onset_envelope=oenv, sr=sr, hop_length=hop, units="time", delta=0.02, wait=2)
    st = np.array([oenv[librosa.time_to_frames(t, sr=sr, hop_length=hop)] for t in ons])
    best = None
    for p in np.arange(0.12, 0.40, 0.0001):   # eighth-note period
        z = np.sum(st * np.exp(2j * np.pi * ons / p))
        if best is None or abs(z) > best[0]:
            best = (abs(z), p, np.angle(z))
    _, period, ph = best
    off = (ph / (2 * np.pi)) * period % period
    slots = []
    n = int((len(y) / sr - off) / period) + 1
    for k in range(n):
        t = off + k * period
        a, b = librosa.time_to_frames([t - 0.04, t + 0.04], sr=sr, hop_length=hop)
        slots.append((round(float(t), 3), round(float(oenv[max(0, a):b + 1].max()), 2)))
    return period, off, slots


if __name__ == "__main__":
    y, sr = librosa.load(sys.argv[1], sr=22050, mono=True)
    period, off, slots = onsets(y, sr)
    json.dump({"duration": round(len(y) / sr, 2), "eighth": round(float(period), 5), "offset": round(float(off), 4),
               "slots": slots, "env": envelopes(y, sr)}, sys.stdout)
