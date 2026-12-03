"""Sound mix for French Toast Nik — The Swerve Hop. Writes out/mix.wav (48 kHz stereo)."""
import json, os
import numpy as np, soundfile as sf
from scipy.signal import butter, sosfilt

HERE = os.path.dirname(os.path.abspath(__file__))
SR = 48000
ev = json.load(open(os.path.join(HERE, 'events.json')))
DUR = ev['dur']
EV = ev['ev']
N = int((DUR + 0.5) * SR)
bus_music = np.zeros((N, 2)); bus_vox = np.zeros((N, 2)); bus_sfx = np.zeros((N, 2))

def load(p):
    x, sr = sf.read(p, always_2d=True)
    if x.shape[1] == 1: x = np.repeat(x, 2, 1)
    if sr != SR:
        import soxr; x = soxr.resample(x, sr, SR)
    return x

def place(bus, x, t, gain=1.0):
    i = int(t * SR); j = min(N, i + len(x))
    if j > i: bus[i:j] += x[:j - i] * gain

def fades(x, fi=0.03, fo=0.08):
    x = x.copy(); a, b = int(fi * SR), int(fo * SR)
    if a: x[:a] *= np.linspace(0, 1, a)[:, None]
    if b: x[-b:] *= np.linspace(1, 0, b)[:, None]
    return x

db = lambda d: 10 ** (d / 20)

# ---- picture edit (must match index.html SEG) ----
A, B, Cc = (load(os.path.join(HERE, 'audio', f + '.wav')) for f in 'abc')
SEG = [('a', 0, 12.875, db(0)), ('b', 0, 30.25, db(-5)), ('c', 0, 14.25, db(-5)), ('b', 33.4, 66.3, db(-5)), ('a', 0, 12.875, db(0))]
src = {'a': A, 'b': B, 'c': Cc}
t = 0.0
for k, s0, s1, gn in SEG:
    x = src[k][int(s0 * SR):int(s1 * SR)]
    place(bus_music, fades(x, .05, .25), t, gn)
    t += s1 - s0

# ---- voices ----
V = os.path.join(HERE, 'voices')
for e in EV:
    if e['type'] != 'voice': continue
    if e['id'] == 'mk':   # the twins together
        m, k = load(os.path.join(V, 'm2.wav')), load(os.path.join(V, 'k2.wav'))
        place(bus_vox, m * np.array([1.0, .75]), e['t']); place(bus_vox, k * np.array([.75, 1.0]), e['t'] + 0.04)
    else:
        x = load(os.path.join(V, e['id'] + '.wav'))
        pan = {'m': [1.0, .82], 'k': [.82, 1.0]}.get(e['id'][0], [1, 1])
        place(bus_vox, x * np.array(pan), e['t'])

# ---- sound effects (synthesised) ----
rng = np.random.default_rng(7)
def lp(x, f): return sosfilt(butter(2, f, 'low', fs=SR, output='sos'), x)
def bp(x, lo, hi): return sosfilt(butter(2, [lo, hi], 'band', fs=SR, output='sos'), x)
def boom():
    n = int(1.4 * SR); tt = np.arange(n) / SR
    f = 38 + 110 * np.exp(-tt * 9); body = np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-tt * 3.2)
    crack = lp(rng.standard_normal(n), 2500) * np.exp(-tt * 18) * .8
    tail = lp(rng.standard_normal(n), 700) * np.exp(-tt * 4) * .35
    y = np.tanh((body * 1.3 + crack + tail) * 1.6) * .9
    return np.stack([y, y], 1)
def whoosh(d=0.75, up=False):
    n = int(d * SR); tt = np.linspace(0, 1, n); x = rng.standard_normal(n)
    out = np.zeros(n); step = 1024
    for i in range(0, n, step):
        c = 400 + 3200 * (tt[i] if up else np.sin(np.pi * tt[i]))
        out[i:i + step] = bp(x[i:i + step], c * .6, min(c * 1.6, 20000))
    e = np.sin(np.pi * tt) ** 1.5
    y = out * e * .5
    return np.stack([y * (1 - tt * .6), y * (.4 + tt * .6)], 1)
def sparkle(d=1.6):
    n = int(d * SR); tt = np.arange(n) / SR; y = np.zeros(n)
    for i, f in enumerate([1568, 2093, 2637, 3136, 3951, 4186, 3136, 3951]):
        st = int(i * .09 * SR); seg = tt[:n - st]
        y[st:] += np.sin(2 * np.pi * f * seg) * np.exp(-seg * 7) * .18
    return np.stack([y, y], 1)
for e in EV:
    if e['type'] == 'boom': place(bus_sfx, boom(), e['t'] - 0.02, db(-3))
    if e['type'] == 'whoosh': place(bus_sfx, whoosh(), e['t'], db(-8))
    if e['type'] == 'air': place(bus_sfx, whoosh(0.9, up=True), e['t'] - 0.2, db(-10))
    if e['type'] == 'cheer': place(bus_sfx, sparkle(), e['t'], db(-6))

# ---- duck music under voices ----
env = np.abs(bus_vox).max(1)
win = int(0.05 * SR); env = np.convolve(env, np.ones(win) / win, 'same')
duck = np.where(env > 0.01, db(-9), 1.0)
# smooth the gain (attack 60 ms, release 350 ms)
g = np.ones(N); a, r = np.exp(-1 / (0.06 * SR)), np.exp(-1 / (0.35 * SR)); cur = 1.0
for i in range(0, N, 64):
    tgt = duck[i]; c = a if tgt < cur else r
    cur = tgt + (cur - tgt) * c ** 64; g[i:i + 64] = cur
mix = bus_music * g[:, None] + bus_vox * db(1.5) + bus_sfx
peak = np.abs(mix).max(); mix = mix / max(peak, 1e-9) * db(-1.5)
os.makedirs(os.path.join(HERE, 'out'), exist_ok=True)
sf.write(os.path.join(HERE, 'out', 'mix.wav'), mix[:int(DUR * SR)], SR, subtype='PCM_24')
print('mix.wav', round(DUR, 2), 's, peak normalised')
