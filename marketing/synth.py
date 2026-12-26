"""The instruments and the final mix shared by music.py and replay_music.py."""
import wave

import numpy as np

SR = 48000
rng = np.random.default_rng(7)
hz = lambda m: 440 * 2 ** ((m - 69) / 12)


def add(bus, t, x, gain=1.0, pan=0.0):
    i = int(t * SR)
    x = x[: max(0, len(bus) - i)]
    bus[i:i + len(x), 0] += x * gain * np.cos((pan + 1) * np.pi / 4) * 1.414
    bus[i:i + len(x), 1] += x * gain * np.sin((pan + 1) * np.pi / 4) * 1.414


def tt(d):
    return np.arange(int(d * SR)) / SR


def band(x, lo, hi):
    f = np.fft.rfft(x)
    q = np.fft.rfftfreq(len(x), 1 / SR)
    f *= 1 / (1 + (q / hi) ** 4) * (1 - 1 / (1 + (q / max(lo, 1)) ** 4))
    return np.fft.irfft(f, len(x))


def saw(f, d, cut, det=0.0, phase=0.0):
    """Band-limited saw: harmonics fade out above `cut`."""
    t = tt(d)
    f = f * 2 ** (det / 1200)
    k = np.arange(1, min(40, int(16000 / f)) + 1)
    return sum(np.sin(2 * np.pi * f * n * t + phase * n) / n / (1 + (f * n / cut) ** 3) for n in k)


def env(d, a, r):
    t = tt(d)
    return np.minimum(1, t / a) * np.minimum(1, np.maximum(0, d - t) / r)


def kick():
    t = tt(.42)
    return np.sin(2 * np.pi * (47 * t + 125 / 32 * (1 - np.exp(-32 * t)))) * np.exp(-7.5 * t) + rng.normal(size=len(t)) * np.exp(-420 * t) * .25


def clap():
    t = tt(.3)
    e = sum(np.exp(-90 * np.maximum(0, t - d)) * (t >= d) for d in (0, .011, .023)) * .5 + np.exp(-17 * t) * .5
    return band(rng.normal(size=len(t)), 900, 7000) * e


def hat(d=.05):
    t = tt(.25)
    return band(rng.normal(size=len(t)), 7500, 15000) * np.exp(-t / d)


def impact():
    t = tt(2.6)
    return np.sin(2 * np.pi * (36 * t + 6 * (1 - np.exp(-6 * t)))) * np.exp(-1.9 * t) + band(rng.normal(size=len(t)), 60, 2600) * np.exp(-4.5 * t) * .5


def riser(d):
    t = tt(d)
    p = t / d
    n = rng.normal(size=len(t))
    return (band(n, 300, 1500) * (1 - p) + band(n, 2500, 11000) * p) * p ** 2.4 * np.minimum(1, (d - t) / .012)


def pluck(m, cut=3200, d=.42):
    t = tt(d)
    return (saw(hz(m), d, cut, 5) + saw(hz(m), d, cut, -5, 1)) * np.exp(-8 * t) * np.minimum(1, t / .003) * np.minimum(1, (d - t) / .02)


def master(music, drums, fx, path):
    """Reverb, glue, level (about -14 LUFS), fade out, write a 16-bit WAV."""
    N = len(music)
    # stereo reverb: convolve with decaying noise
    ir = np.stack([band(rng.normal(size=int(2.2 * SR)), 250, 6000) * np.exp(-tt(2.2) * 2.7) for _ in range(2)], 1)
    ir /= np.sqrt((ir ** 2).sum(0))
    send = music * .5 + fx * .5 + drums * .05
    L = 2 ** int(np.ceil(np.log2(N + len(ir))))
    wet = np.stack([np.fft.irfft(np.fft.rfft(send[:, c], L) * np.fft.rfft(ir[:, c], L), L)[:N] for c in range(2)], 1)
    mix = music + drums + fx + wet * .32
    mix = np.tanh(mix * 1.15)
    mix *= .66 / np.abs(mix).max()
    f = int(1.8 * SR)
    mix[-f:] *= np.linspace(1, 0, f)[:, None] ** 1.5
    with wave.open(path, "wb") as w:
        w.setnchannels(2), w.setsampwidth(2), w.setframerate(SR)
        w.writeframes((mix * 32767).astype("<i2").tobytes())
    print("wrote", path)
