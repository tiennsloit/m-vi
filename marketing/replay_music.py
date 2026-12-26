"""Soundtrack for replay.html: python replay_music.py out.wav. Same instruments as music.py, 120 BPM.
Key clicks follow the typing, then the beat comes in when Enter is pressed."""
import sys

import numpy as np

from synth import SR, add, band, clap, env, hat, hz, impact, kick, master, pluck, riser, rng, saw, tt

DUR = 52
N = SR * DUR
music, drums, fx = (np.zeros((N, 2)) for _ in range(3))
TYPING = [(4, 35, 205, 10.5), (25, 26, 86, 29)]  # start, characters a second, characters, Enter (as in replay.html)
CH = [[53, 60, 64, 69, 72], [55, 60, 64, 67, 74], [57, 64, 67, 71, 72], [52, 59, 64, 67, 71]]  # F  C/G  Am  Em
BASS = [29, 36, 33, 28]
beat_on = lambda t: 10.5 <= t < 24 or 29 <= t < 46
full = lambda t: 16 <= t < 24 or 36 <= t < 46

for bar in range(26):
    t0, c = bar * 2, CH[bar % 4]
    for j, m in enumerate(c):
        x = (saw(hz(m), 2.25, 1900 if full(t0) else 750, 8, j) + saw(hz(m), 2.25, 1900 if full(t0) else 750, -8, 2 * j)) * env(2.25, .12, .3)
        add(music, t0, x, .036, (j - 2) * .3)
    for s in range(16):
        t = t0 + s * .125
        if not beat_on(t) and s % 4 or t >= 49:
            continue
        x = pluck(c[(s * 3) % 5] + (24 if s % 8 > 4 else 12), 3600 if full(t) else 1700)
        for k in range(4):
            add(music, t + k * .375, x, (.06 if beat_on(t) else .07) * .45 ** k, (.5 if s % 2 else -.5) * (-1) ** k)
    for s in range(8):
        t = t0 + s * .25
        if beat_on(t):
            m = BASS[bar % 4] + (12 if s in (3, 6) else 0)
            add(music, t, (saw(hz(m), .22, 480) + .8 * np.sin(2 * np.pi * hz(m) * tt(.22))) * env(.22, .004, .05), .2)
            if s % 2 == 0:
                add(drums, t, kick(), .72)
            else:
                add(drums, t, hat(.07), .15, .2)
            if s % 4 == 2:
                add(drums, t, clap(), .3)
            if full(t):
                add(drums, t + .125, hat(.022), .07, -.3)

for start, cps, n, enter in TYPING:
    for i in range(n):
        d = .03
        x = band(rng.normal(size=int(d * SR)), 1200, 6500) * np.exp(-tt(d) * 170) + .5 * np.sin(2 * np.pi * rng.uniform(170, 230) * tt(d)) * np.exp(-tt(d) * 120)
        add(fx, start + (i + 1) / cps, x, rng.uniform(.10, .17), rng.uniform(-.35, .35))
    add(fx, enter, impact(), .5)
    add(fx, enter, pluck(81, 7000, .8), .14)
    add(fx, enter - 1, riser(1), .09)
for t, g in ((.1, .4), (3, .25), (16, .5), (24, .25), (36, .6), (46, .5)):
    add(fx, t, impact(), g)
for t, d in ((3, 1), (16, 2), (36, 2), (46, 1)):
    add(fx, t - d, riser(d), .12)
add(fx, 19, riser(1), .1)  # red wipes to indigo
for k, m in enumerate((72, 76, 79, 84)):
    add(fx, 20 + k * .0625, pluck(m, 6000, 1), .1, (k - 1.5) * .3)
for t in (38, 40, 42, 44):
    add(fx, t, impact(), .28)
for t in (46.5, 47):
    add(fx, t, pluck(84 if t < 47 else 88, 6000, 1.2), .14)

duck = np.ones(N)
shape = 1 - .6 * np.exp(-tt(.45) * 8.5)
for b in range(DUR * 2):
    if beat_on(b * .5):
        i = int(b * .5 * SR)
        duck[i:i + len(shape)] = shape[: N - i]
music *= duck[:, None]
master(music, drums, fx, sys.argv[1])
