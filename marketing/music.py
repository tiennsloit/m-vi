"""Original soundtrack for video.html, synthesized from scratch: python music.py out.wav
120 BPM, so a bar is 2 s and every scene cut lands on a downbeat."""
import sys

import numpy as np

from synth import SR, add, band, env, hat, hz, clap, impact, kick, master, pluck, riser, rng, saw, tt

DUR = 52
N = SR * DUR
CUTS = [4, 8, 12, 16, 22, 26, 32, 36, 42, 46]
music, drums, fx = (np.zeros((N, 2)) for _ in range(3))

# Am9  Fmaj7  C  G, one bar each
CH = [[57, 64, 67, 71, 72], [53, 60, 64, 69, 72], [55, 60, 64, 67, 74], [55, 59, 62, 67, 74]]
BASS = [33, 29, 36, 31]
PAUSE = (28, 30)  # the video pauses training here, so the beat stops too
inside = lambda t, a, b: a <= t < b

for bar in range(26):
    t0, c = bar * 2, CH[bar % 4]
    if t0 >= 48:
        c = CH[0]
    lift = 700 if t0 < 4 or inside(t0, 36, 42) or inside(t0, *PAUSE) else 1900
    for j, m in enumerate(c):
        e = env(2.25, .12, .3)
        x = (saw(hz(m), 2.25, lift, 8, j) + saw(hz(m), 2.25, lift, -8, j * 2)) * e
        add(music, t0, x, .038, (j - 2) * .3)
    quiet = t0 < 4 or inside(t0, 36, 42) or inside(t0, *PAUSE) or t0 >= 46
    for s in range(8):  # arpeggio, sixteenths once the beat is in
        for h in ((0,) if quiet else (0, .125)):
            t = t0 + s * .25 + h
            if t0 >= 48 or (t0 < 2 and s % 2):
                continue
            m = c[(s * 2 + int(h > 0)) % 5] + (12 if s % 4 > 1 else 0) + 12
            x = pluck(m, 1500 if quiet else 3400)
            pan = .55 if (s + int(h > 0)) % 2 else -.55
            for k in range(4):  # ping-pong echo
                add(music, t + k * .375, x, (.075 if quiet else .062) * .45 ** k, pan * (-1) ** k)
    if not quiet:
        for s in range(8):
            t = t0 + s * .25
            if s % 2 or t0 >= 16:
                d = .22
                m = BASS[bar % 4] + (12 if s == 7 else 0)
                x = (saw(hz(m), d, 480) + .8 * np.sin(2 * np.pi * hz(m) * tt(d))) * env(d, .004, .05)
                add(music, t, x, .2)
        for b in range(4):
            t = t0 + b * .5
            add(drums, t, kick(), .74)
            add(drums, t + .25, hat(.07), .15, .2)
            if b % 2 and t0 >= 8:
                add(drums, t, clap(), .3)
            if t0 >= 16:
                for h in (0, .125, .375):
                    add(drums, t + h, hat(.022), .07, -.3)

# sound design tied to what is on screen
for c in CUTS:
    add(fx, c, impact(), .5 if c in (4, 16, 42, 46) else .3)
    d = 2 if c in (4, 16, 42, 46) else 1
    add(fx, c - d, riser(d), .13 if d == 2 else .08)
for t in (2, 2.5):  # tone marks land
    add(fx, t, impact(), .5)
    add(fx, t, pluck(88, 7000, .8), .15)
for i in range(6):  # packages stack up
    add(fx, 8.25 + i * .5, kick()[: int(.2 * SR)] * np.linspace(1, 0, int(.2 * SR)), .3)
    add(fx, 8.25 + i * .5, pluck(69 + [0, 3, 5, 7, 10, 12][i], 5000), .13)
add(fx, 13.5, pluck(84, 7000, .7), .12)
add(fx, 13.62, pluck(91, 7000, .7), .12)
add(fx, 33.7, pluck(88, 7000, .7), .12)
t = tt(.7)  # power down, then back up
sweep = np.sin(2 * np.pi * (520 * t - 330 * t ** 2)) * np.exp(-3 * t)
add(fx, 28, sweep, .16)
add(fx, 29.3, sweep[::-1], .16)
for i in range(38):  # typing
    x = band(rng.normal(size=int(.018 * SR)), 1800, 7000) * np.linspace(1, 0, int(.018 * SR))
    add(fx, 38.1 + i * .068 + rng.uniform(0, .02), x, .07, rng.uniform(-.2, .2))
add(fx, 43.85, impact(), .55)
for k, m in enumerate((69, 76, 81, 84, 88)):
    add(fx, 46 + k * .125, pluck(m, 5000, 1.6), .13, (k - 2) * .25)

# the kick ducks the music
duck = np.ones(N)
shape = 1 - .62 * np.exp(-tt(.45) * 8.5)
for bar in range(26):
    t0 = bar * 2
    if not (t0 < 4 or inside(t0, 36, 42) or inside(t0, *PAUSE) or t0 >= 46):
        for b in range(4):
            i = int((t0 + b * .5) * SR)
            duck[i:i + len(shape)] = shape
music *= duck[:, None]

master(music, drums, fx, sys.argv[1])
