"""Outfall scenario ROM and exceedance probability (FASE 10.7 ↔ FASE 5 / FASE 6).

Passive transport on a given flow is **linear in the source mass**: the nodal concentration of a species is

    c(x, t) = c_bg(x, t; λ, D) + Σ_i m_i · G_i(x, t; λ, D)

with m_i the mass rate of outfall i [unit·m³/s = Q·c] and G_i its response to a unit mass rate (Green's function),
c_bg the part due to the initial field and the boundary inflows. The ROM computes the G_i once per wind scenario,
as passive tracers of **one** shallow-water run (2-D or σ-layer): one tracer per (candidate position, λ node, D node),
plus the background when needed. Scenario evaluation is then linear in the discharge and concentration of every
outfall and picks among the candidate positions; decay λ (T90) is interpolated **geometrically** between λ nodes
(log c linear in λ: exact for a single travel time, c ∝ e^{−λ·age}), D linearly. Approximations: superposition is
exact for a linear transport operator, the MUSCL slope limiter of the second-order scheme is not (≈ 2e-4 of the
peak on the estuary test); the outfall water Q stays at the nominal position and value (Q ≪ tidal flux); the
maximum in time is taken over the output steps. The build validates against a full run off the λ / D nodes.

Monte Carlo on the ROM: lognormal / normal / uniform / fixed variables for each outfall's Q and c, T90, D, a
categorical wind scenario (weights) and candidate position → P(max_t c > threshold) per node (map), at points
(Wilson interval), mean / p95 of the maximum, hours above the threshold, Spearman sensitivities.
"""
from __future__ import annotations

import copy
import math
import time

import numpy as np

LN10 = math.log(10.0)
MAX_TRACERS = 64
MAX_BYTES = 800e6
FLOOR = 1e-30


class ScenarioError(ValueError):
    pass


# ── settings → ROM layout and run specs ───────────────────────────────────────

def _species_index(mat: dict, name: str | None) -> int:
    tr = mat.get('tracers') or []
    if not tr:
        raise ScenarioError('El estudio no tiene especies (añada una especie con su umbral al material de agua).')
    if name:
        for k, t in enumerate(tr):
            if t.get('name') == name:
                return k
        raise ScenarioError(f'Especie «{name}» no definida; especies: {", ".join(t.get("name", "?") for t in tr)}.')
    return next((k for k, t in enumerate(tr) if t.get('threshold') is not None), 0)


def lam_grid(t90_range, lam0: float, n: int) -> np.ndarray:
    """λ nodes [1/s]: geometric between the T90 range (hours) or the species' λ alone."""
    if t90_range is None:
        return np.array([float(lam0)])
    lo, hi = sorted(float(v) for v in t90_range)
    if not lo > 0:
        raise ScenarioError('El rango de T90 debe ser positivo (horas).')
    n = max(2, int(n)) if hi > lo else 1
    l_hi, l_lo = LN10 / (lo * 3600.0), LN10 / (hi * 3600.0)
    return np.geomspace(l_lo, l_hi, n) if n > 1 else np.array([l_lo])


def d_grid(d_range, d0: float, n: int) -> np.ndarray:
    if d_range is None:
        return np.array([float(d0)])
    lo, hi = sorted(float(v) for v in d_range)
    if lo < 0:
        raise ScenarioError('La difusividad debe ser ≥ 0.')
    n = max(2, int(n)) if hi > lo else 1
    return np.linspace(lo, hi, n)


def layout(spec: dict, settings: dict) -> dict:
    """ROM layout from the study spec + settings: species, outfalls and candidates, λ / D grids, winds, tracers."""
    mat = spec.get('material') or {}
    if mat.get('type') != 'shallow_water':
        raise ScenarioError('Los escenarios de vertido necesitan un estudio de aguas someras (dominio 2D).')
    k = _species_index(mat, settings.get('species'))
    sp = mat['tracers'][k]
    outs = [ld for ld in spec.get('loads') or [] if 'outfall' in ld]
    if not outs:
        raise ScenarioError('El estudio no tiene vertidos (carga «Vertido»).')
    cand = settings.get('candidates') or {}
    outfalls, P = [], 0
    for i, ld in enumerate(outs):
        o = ld['outfall']
        lab = ld.get('label') or f'Vertido {i + 1}'
        pos = [[float(o['lon']), float(o['lat'])]]
        for c in cand.get(lab) or cand.get(str(i)) or []:
            pos.append([float(c[0]), float(c[1])])
        if o.get('mass_rate') is not None:
            m0 = float(o['mass_rate'][k])
            c0 = m0 / float(o['Q']) if o.get('Q') else None
        else:
            c0 = float((o.get('c') or [0.0] * (k + 1))[k])
            m0 = float(o.get('Q') or 0.0) * c0
        outfalls.append({'label': lab, 'Q': float(o.get('Q') or 0.0), 'c': c0, 'mass_rate': m0,
                         'positions': pos, 'first': P, 't_off_s': o.get('t_off_s')})
        P += len(pos)
    lam = lam_grid(settings.get('t90_h'), float(sp.get('decay') or 0.0), settings.get('n_t90') or 3)
    D = d_grid(settings.get('D'), float(sp.get('D') if sp.get('D') is not None else 1.0), settings.get('n_D') or 2)
    bcs = spec.get('bcs') or []
    bg = any(abs(float((b.get('c_in') or [0.0] * (k + 1))[k] or 0.0)) > 0 for b in bcs) \
        or abs(float(sp.get('c0') or 0.0)) > 0
    n_tr = (P + int(bg)) * len(lam) * len(D)
    if n_tr > MAX_TRACERS:
        raise ScenarioError(f'{n_tr} trazadores (posiciones × T90 × D): máximo {MAX_TRACERS}; reduzca los nodos de '
                            'T90 / D '
                            'o las posiciones candidatas.')
    winds = settings.get('winds')
    if winds:
        ws = []
        for j, w in enumerate(winds):
            wt = float(w.get('weight', 1.0))
            if wt < 0:
                raise ScenarioError('Los pesos de los escenarios de viento deben ser ≥ 0.')
            ws.append({'label': w.get('label') or f'Viento {j + 1}', 'speed': float(w.get('speed') or 0.0),
                       'direction': float(w.get('direction') or 0.0), 'weight': wt})
        tot = sum(w['weight'] for w in ws)
        if not tot > 0:
            raise ScenarioError('Algún escenario de viento debe tener peso > 0.')
        for w in ws:
            w['weight'] /= tot
    else:
        ws = [{'label': 'viento del estudio' if any('wind' in ld for ld in spec.get('loads') or []) else 'sin viento',
               'study': True, 'weight': 1.0}]
    three_d = int(mat.get('layers') or 1) > 1
    level = settings.get('level') or ('surface' if three_d else 'mean')
    if level not in ('mean', 'surface', 'bottom'):
        raise ScenarioError('Nivel: mean | surface | bottom.')
    return {'species_index': k, 'species': {'name': sp.get('name'), 'unit': sp.get('unit') or 'mg/L',
                                            'threshold': sp.get('threshold'), 'decay': float(sp.get('decay') or 0.0),
                                            'D': float(sp.get('D') if sp.get('D') is not None else 1.0)},
            'outfalls': outfalls, 'n_positions': P, 'lam': lam.tolist(), 'D': D.tolist(), 'background': bool(bg),
            'n_tracers': n_tr, 'winds': ws, 'three_d': three_d, 'level': level if three_d else 'mean'}


def tracer_index(lay: dict, p: int, j: int, li: int) -> int:
    """Tracer of candidate position p (global), λ node j, D node l; p = n_positions is the background."""
    M, L = len(lay['lam']), len(lay['D'])
    return (p * M + j) * L + li


def run_spec(spec: dict, lay: dict, w: int) -> dict:
    """Shallow-water spec of wind scenario w with the unit-response tracers."""
    s = copy.deepcopy({k: v for k, v in spec.items() if k not in ('env_rom', 'env_mc', 'graph_id')})
    mat = s['material']
    k = lay['species_index']
    sp = mat['tracers'][k]
    M, L, P = len(lay['lam']), len(lay['D']), lay['n_positions']
    T = lay['n_tracers']
    tr = [None] * T
    for p in range(P + int(lay['background'])):
        for j, lam in enumerate(lay['lam']):
            for l_, D in enumerate(lay['D']):
                i = tracer_index(lay, p, j, l_)
                tr[i] = {'name': f'g{i}', 'unit': lay['species']['unit'], 'D': float(D), 'decay': float(lam)}
                if p == P and sp.get('c0'):
                    tr[i]['c0'] = float(sp['c0'])
    mat['tracers'] = tr
    loads = [ld for ld in s.get('loads') or [] if 'outfall' not in ld
             and not ('wind' in ld and not lay['winds'][w].get('study'))]
    raw = [ld for ld in spec.get('loads') or [] if 'outfall' in ld]
    for o, ld in zip(lay['outfalls'], raw):
        for q, (lon, lat) in enumerate(o['positions']):
            m = np.zeros(T)
            for j in range(M):
                for l_ in range(L):
                    m[tracer_index(lay, o['first'] + q, j, l_)] = 1.0
            ent = {kk: vv for kk, vv in ld['outfall'].items() if kk not in ('c', 'mass_rate', 'lon', 'lat', 'Q')}
            if q:                                          # candidate positions: tracer mass only, no water / heat
                ent.pop('temperature', None)
                ent.pop('salinity', None)
            loads.append({'label': f'{o["label"]} · {q}',
                          'outfall': {**ent, 'lon': lon, 'lat': lat, 'Q': o['Q'] if q == 0 else 0.0,
                                      'mass_rate': m.tolist()}})
    wnd = lay['winds'][w]
    if not wnd.get('study') and wnd['speed'] > 0:
        loads.append({'label': wnd['label'], 'wind': {'speed': wnd['speed'], 'direction': wnd['direction']}})
    s['loads'] = loads
    for b in s.get('bcs') or []:
        if 'c_in' in b:
            v = float((b['c_in'] or [0.0] * (k + 1))[k] or 0.0)
            row = [0.0] * T
            if lay['background'] and v:
                for j in range(M):
                    for l_ in range(L):
                        row[tracer_index(lay, P, j, l_)] = v
            b['c_in'] = row
    return s


def field_key(lay: dict, i: int) -> str:
    return f'c{i}' + {'mean': '', 'surface': '_s', 'bottom': '_b'}[lay['level']]


def time_weights(times) -> np.ndarray:
    """Duration represented by each output step (trapezoid), seconds."""
    t = np.asarray(times, float)
    if len(t) < 2:
        return np.zeros(len(t))
    w = np.zeros(len(t))
    w[1:] += np.diff(t) / 2
    w[:-1] += np.diff(t) / 2
    return w


def _bracket(grid: np.ndarray, x: float):
    if len(grid) == 1:
        return 0, 0, 0.0
    x = min(max(x, grid[0]), grid[-1])
    j = int(np.clip(np.searchsorted(grid, x) - 1, 0, len(grid) - 2))
    a = (x - grid[j]) / (grid[j + 1] - grid[j])
    return j, j + 1, float(a)


# ── the ROM ───────────────────────────────────────────────────────────────────

class ScenarioROM:
    """G[w, tracer, step, node] float32 + layout; evaluate / sample scenarios."""

    def __init__(self, G: np.ndarray, times, lay: dict, nodes=None, tris=None, frame=None):
        self.G = G
        self.times = np.asarray(times, float)
        self.lay = lay
        self.lam = np.asarray(lay['lam'], float)
        self.D = np.asarray(lay['D'], float)
        self.nodes, self.tris, self.frame = nodes, tris, frame
        self.wt = time_weights(self.times)

    @classmethod
    def load(cls, path: str) -> 'ScenarioROM':
        import json
        z = np.load(path, allow_pickle=False)
        return cls(z['G'], z['times'], json.loads(str(z['layout_json'])), z['nodes'], z['tris'],
                   json.loads(str(z['frame_json'])))

    def save(self, path: str):
        import json
        import os
        tmp = path + '.tmp.npz'
        np.savez(tmp, G=self.G, times=self.times, nodes=self.nodes, tris=self.tris,
                 layout_json=np.array(json.dumps(self.lay)), frame_json=np.array(json.dumps(self.frame)))
        os.replace(tmp, path)

    def response(self, w: int, p: int, lam: float, D: float, nodes=None) -> np.ndarray:
        """(S, N) response of position p (or the background, p = n_positions) at λ, D (``nodes``: a subset)."""
        j0, j1, a = _bracket(self.lam, lam)
        l0, l1, b = _bracket(self.D, D)
        sl = slice(None) if nodes is None else nodes

        def at(j):
            g0 = self.G[w, tracer_index(self.lay, p, j, l0)][:, sl].astype(float)
            if b == 0.0:
                return g0
            return (1 - b) * g0 + b * self.G[w, tracer_index(self.lay, p, j, l1)][:, sl]
        c0 = at(j0)
        if a == 0.0:
            return c0
        c1 = at(j1)
        lin = (1 - a) * c0 + a * c1
        pos = (c0 > FLOOR) & (c1 > FLOOR)
        geo = np.exp((1 - a) * np.log(np.where(pos, c0, 1.0)) + a * np.log(np.where(pos, c1, 1.0)))
        return np.where(pos, geo, lin)

    def series(self, scenario: dict, nodes=None) -> np.ndarray:
        """c(t, x) (S, N) of a scenario: {'outfalls': [{'candidate', 'mass_rate' | 'Q' + 'c'}], 't90_h' | 'decay',
        'D', 'wind'}."""
        lay = self.lay
        lam = self._lam(scenario)
        D = float(scenario.get('D', lay['species']['D']))
        w = int(scenario.get('wind', 0))
        if not 0 <= w < self.G.shape[0]:
            raise ScenarioError(f'Escenario de viento {w} fuera de rango.')
        rows = scenario.get('outfalls') or [{} for _ in lay['outfalls']]
        if len(rows) != len(lay['outfalls']):
            raise ScenarioError(f'Se esperan {len(lay["outfalls"])} vertidos en el escenario.')
        shape = (self.G.shape[2], self.G.shape[3] if nodes is None else len(nodes))
        c = self.response(w, lay['n_positions'], lam, D, nodes) if lay['background'] else np.zeros(shape)
        for o, r in zip(lay['outfalls'], rows):
            q = int(r.get('candidate', 0))
            if not 0 <= q < len(o['positions']):
                raise ScenarioError(f'«{o["label"]}»: posición candidata {q} fuera de rango.')
            m = mass_rate(o, r)
            if m:
                c = c + m * self.response(w, o['first'] + q, lam, D, nodes)
        return c

    def _lam(self, scenario: dict) -> float:
        if scenario.get('decay') is not None:
            return float(scenario['decay'])
        if scenario.get('t90_h'):
            return LN10 / (float(scenario['t90_h']) * 3600.0)
        return self.lay['species']['decay']

    def evaluate(self, scenario: dict) -> dict:
        c = self.series(scenario)
        out = {'cmax': c.max(0), 'tmax_h': self.times[np.argmax(c, 0)] / 3600.0, 'c_final': c[-1], 'series': c}
        thr = self.lay['species']['threshold']
        if thr is not None:
            out['tabove_h'] = ((c > thr) * self.wt[:, None]).sum(0) / 3600.0
        return out


def mass_rate(o: dict, r: dict) -> float:
    if r.get('mass_rate') is not None:
        return float(r['mass_rate'])
    Q = float(r['Q']) if r.get('Q') is not None else o['Q']
    c = float(r['c']) if r.get('c') is not None else (o['c'] if o['c'] is not None else 0.0)
    return Q * c if (r.get('Q') is not None or r.get('c') is not None) else o['mass_rate']


# ── Monte Carlo ───────────────────────────────────────────────────────────────

def _draw(rng, d: dict | None, nominal: float, n: int, lo=None, hi=None) -> np.ndarray:
    """{dist: fixed | normal (mean, std | cv) | lognormal (median, cv) | uniform (min, max)}; truncated to [lo, hi]."""
    if not d or (d.get('dist') or 'fixed') == 'fixed':
        x = np.full(n, float(d['value']) if d and d.get('value') is not None else nominal)
    else:
        kind = d['dist']
        if kind == 'normal':
            mu = float(d.get('mean', nominal))
            sd = float(d['std']) if d.get('std') is not None else abs(mu) * float(d.get('cv', 0.1))
            x = rng.normal(mu, sd, n)
        elif kind == 'lognormal':
            med = float(d.get('median', nominal))
            if not med > 0:
                raise ScenarioError('Lognormal: la mediana debe ser > 0.')
            cv = float(d.get('cv', 0.3))
            x = med * np.exp(rng.normal(0.0, math.sqrt(math.log1p(cv * cv)), n))
        elif kind == 'uniform':
            a, b = float(d['min']), float(d['max'])
            x = rng.uniform(min(a, b), max(a, b), n)
        else:
            raise ScenarioError(f'Distribución desconocida «{kind}» (fixed | normal | lognormal | uniform).')
    lo_ = 0.0 if lo is None else lo
    return np.clip(x, lo_, hi if hi is not None else np.inf)


def wilson(k: int, n: int, z: float = 1.96):
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return (max(0.0, c - h), min(1.0, c + h))


def _spearman(x: np.ndarray, y: np.ndarray) -> float | None:
    if np.ptp(x) == 0 or np.ptp(y) == 0:
        return None
    rx = np.argsort(np.argsort(x)).astype(float)
    ry = np.argsort(np.argsort(y)).astype(float)
    return float(np.corrcoef(rx, ry)[0, 1])


def monte_carlo(rom: ScenarioROM, cfg: dict, points: list | None = None, progress=None, check_cancel=None) -> dict:
    """cfg: n_samples, seed, threshold (default the species'), outfalls [{Q: dist, c: dist, candidate_weights}],
    t90_h: dist (hours), D: dist, wind_weights (default the ROM's). points [{label, idx (N,3), w (N,3)}]."""
    lay = rom.lay
    thr = cfg.get('threshold', lay['species']['threshold'])
    if thr is None:
        raise ScenarioError('Indique el umbral (la especie no tiene umbral normativo).')
    thr = float(thr)
    n = int(cfg.get('n_samples') or 1000)
    S, N = rom.G.shape[2:]
    if not 10 <= n <= 20000:
        raise ScenarioError('Número de muestras entre 10 y 20 000.')
    if n * N > 6e7:
        raise ScenarioError(f'{n} muestras × {N} nodos: demasiado (máx. 6e7); reduzca las muestras.')
    rng = np.random.default_rng(int(cfg.get('seed', 12345)))
    t90_lo = LN10 / (rom.lam[-1] * 3600) if rom.lam[-1] > 0 else None
    t90_hi = LN10 / (rom.lam[0] * 3600) if rom.lam[0] > 0 else None
    lam_nom = lay['species']['decay']
    t90_nom = LN10 / (lam_nom * 3600) if lam_nom > 0 else None
    vars_ = {}
    if cfg.get('t90_h') and t90_nom is not None:
        vars_['T90 [h]'] = _draw(rng, cfg['t90_h'], t90_nom, n, t90_lo, t90_hi)
    if cfg.get('D'):
        vars_['D [m²/s]'] = _draw(rng, cfg['D'], lay['species']['D'], n, float(rom.D[0]), float(rom.D[-1]))
    W = rom.G.shape[0]
    ww = np.asarray(cfg.get('wind_weights') or [w['weight'] for w in lay['winds']], float)
    if len(ww) != W or not ww.sum() > 0:
        raise ScenarioError(f'Pesos de viento: {W} valores ≥ 0.')
    wind = rng.choice(W, size=n, p=ww / ww.sum()) if W > 1 else np.zeros(n, int)
    ocfg = cfg.get('outfalls') or [{} for _ in lay['outfalls']]
    m_s, cand_s = [], []
    for i, (o, oc) in enumerate(zip(lay['outfalls'], ocfg)):
        Q = _draw(rng, oc.get('Q'), o['Q'], n)
        c = _draw(rng, oc.get('c'), o['c'] or 0.0, n)
        if o['c'] is None and not oc.get('c'):
            m = np.full(n, o['mass_rate'])
        else:
            m = Q * c
        if oc.get('Q') and oc['Q'].get('dist', 'fixed') != 'fixed':
            vars_[f'Q {o["label"]}'] = Q
        if oc.get('c') and oc['c'].get('dist', 'fixed') != 'fixed':
            vars_[f'c {o["label"]}'] = c
        cw = oc.get('candidate_weights')
        if cw:
            cw = np.asarray(cw, float)
            if len(cw) != len(o['positions']) or not cw.sum() > 0:
                raise ScenarioError(f'«{o["label"]}»: {len(o["positions"])} pesos de posición.')
            cand = rng.choice(len(cw), size=n, p=cw / cw.sum())
            vars_[f'posición {o["label"]}'] = cand.astype(float)
        else:
            cand = np.full(n, int(oc.get('candidate', 0)))
        m_s.append(m)
        cand_s.append(cand)
    if W > 1:
        vars_['viento'] = wind.astype(float)
    t90 = vars_.get('T90 [h]')
    Dv = vars_.get('D [m²/s]')
    cmax = np.zeros((n, N), np.float32)
    tab = np.zeros(N)
    t0 = time.perf_counter()
    for s in range(n):
        sc = {'wind': int(wind[s]), 'outfalls': [{'candidate': int(cand_s[i][s]), 'mass_rate': float(m_s[i][s])}
                                                 for i in range(len(lay['outfalls']))]}
        if t90 is not None:
            sc['t90_h'] = float(t90[s])
        if Dv is not None:
            sc['D'] = float(Dv[s])
        c = rom.series(sc)
        cmax[s] = c.max(0)
        tab += ((c > thr) * rom.wt[:, None]).sum(0)
        if progress and (s + 1) % max(1, n // 50) == 0:
            progress(100.0 * (s + 1) / n, f'Monte Carlo {s + 1}/{n}')
        if check_cancel and s % 64 == 0:
            check_cancel()
    exceed = cmax > thr
    prob = exceed.mean(0)
    out = {'n_samples': n, 'threshold': thr, 'prob': prob, 'cmax_mean': cmax.mean(0),
           'cmax_p95': np.quantile(cmax, 0.95, axis=0), 'tabove_mean_h': tab / n / 3600.0,
           'eval_ms': 1000.0 * (time.perf_counter() - t0) / n,
           'variables': {k: {'mean': float(np.mean(v)), 'std': float(np.std(v)), 'min': float(np.min(v)),
                             'max': float(np.max(v))} for k, v in vars_.items()}}
    rows = []
    for p in points or []:
        val = np.einsum('sk,k->s', cmax[:, p['idx']], p['w'])
        k = int((val > thr).sum())
        ci = wilson(k, n)
        conv = [[int(m_), float((val[:m_] > thr).mean())] for m_ in np.unique(np.geomspace(10, n, 12).astype(int))]
        hist, edges = np.histogram(val, bins=30)
        rows.append({'label': p['label'], 'lon': p.get('lon'), 'lat': p.get('lat'), 'inside': p.get('inside', True),
                     'prob': k / n, 'prob_ci95': list(ci), 'cmax_mean': float(val.mean()),
                     'cmax_p50': float(np.median(val)), 'cmax_p95': float(np.quantile(val, 0.95)),
                     'convergence': conv, 'histogram': {'counts': hist.tolist(), 'edges': edges.tolist()},
                     'sensitivity': {kk: _spearman(v, val) for kk, v in vars_.items()}})
    out['points'] = rows
    return out
