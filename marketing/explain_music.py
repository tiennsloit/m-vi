"""Soundtrack for explain.html: python explain_music.py out.wav. Same instruments as music.py, 120 BPM.
Calm on purpose: someone may talk over it. Soft beat while the model trains, a lift at each phase."""
import sys

import numpy as np

from synth import SR, add, band, env, hat, hz, impact, kick, master, pluck, riser, rng, saw, tt

DUR = 240
N = SR * DUR
music, drums, fx = (np.zeros((N, 2)) for _ in range(3))
CARDS = [24, 106, 156, 188]  # phase cards in explain.html
SCENES = [6, 16, 28, 36, 44, 54, 66, 74, 86, 98, 110, 120, 130, 140, 150, 160, 170, 182, 192, 202, 210, 222]
BEAT = [(54, 98), (120, 140), (170, 182), (202, 222)]  # training, merging, export
beat = lambda t: any(a <= t < b for a, b in BEAT)
# Fmaj7  C/G  Am7  G, 4 s each
CH = [[53, 60, 64, 69, 72], [55, 60, 64, 67, 72], [57, 64, 67, 69, 72], [55, 59, 62, 67, 74]]
BASS = [29, 36, 33, 31]

for i in range(DUR // 4):
    t0, c = i * 4, CH[i % 4]
    if t0 >= 232:
        c = CH[1]
    for j, m in enumerate(c):  # slow pad
        x = (saw(hz(m), 5, 620, 7, j) + saw(hz(m), 5, 620, -7, 2 * j)) * env(5, .9, 1.4)
        add(music, t0, x, .05, (j - 2) * .3)
    add(music, t0, np.sin(2 * np.pi * hz(BASS[i % 4] + 12) * tt(4.4)) * env(4.4, .3, .8), .11)
    for s in range(16):  # sparse bells, fuller with the beat
        t = t0 + s * .25
        on = beat(t)
        if t >= 234 or (not on and s % 4 != (0 if s < 8 else 2)):
            continue
        x = pluck(c[(s * 3) % 5] + (24 if s % 8 == 4 else 12), 2000 if on else 1500, .5)
        for k in range(4):
            add(music, t + k * .375, x, (.045 if on else .06) * .5 ** k, (.5 if s % 2 else -.5) * (-1) ** k)
    for b in range(8):
        t = t0 + b * .5
        if beat(t):
            if b % 2 == 0:
                add(drums, t, kick(), .42)
            add(drums, t + .25, hat(.05), .07, .25)
            x = (saw(hz(BASS[i % 4]), .3, 320) + np.sin(2 * np.pi * hz(BASS[i % 4]) * tt(.3))) * env(.3, .006, .1)
            add(music, t + (.25 if b % 2 else 0), x, .10)

for c in CARDS + [232]:
    add(fx, c, impact(), .38)
    add(fx, c - 2, riser(2), .07)
    for k, m in enumerate((72, 76, 79, 84)):
        add(fx, c + k * .125, pluck(m, 4000, 1.4), .08, (k - 1.5) * .3)
for c in SCENES:  # soft whoosh between scenes
    d = .7
    x = band(rng.normal(size=int(d * SR)), 300, 2600) * np.sin(np.pi * tt(d) / d) ** 2
    add(fx, c - .35, x, .06)
for t in (55, 58.4, 61.8):  # the hidden word is revealed
    add(fx, t + 1.5, pluck(84, 5000, .8), .09)
for t in (202 + 2.15, 202 + 3.45, 202 + 4.75):  # layers merge
    add(fx, t, impact(), .3)
    add(fx, t, pluck(76, 5000, .8), .08)

master(music, drums, fx, sys.argv[1])
