"""Field data of the environmental module (FASE 10.7 ↔ FASE 8): tide gauges, current meters and concentration
samples by point and date, correlated with a shallow-water run, and recalibration of Manning n, D and λ (T90).

CSV (``;`` or ``,``, decimal comma accepted, Spanish or English headers):
    label | punto, lon, lat, time | tiempo | hora | fecha, quantity | magnitud | variable, value | valor [, std]
- time: a number in hours (unit in the header: ``[s]``, ``[min]``, ``[h]``, ``[d]``) or an ISO date/time, then relative
  to ``start`` (the simulation start, ISO) or, if none, to the first date of the file;
- quantity: ``eta`` (nivel, m), ``speed`` (velocidad, m/s), ``u`` / ``v`` (m/s), or a species name (optionally
  ``@surface`` / ``@bottom`` for σ-layer runs; default the surface in 3-D, the depth mean in 2-D).

Sampling: P1 interpolation in space (barycentric in the run's triangles), linear in time between the run's output
steps; observations outside the simulated period or the water are reported, not compared. Concentrations are
compared in log10 (bacteria span decades) and linearly; levels and currents linearly.

Calibration:
- λ (T90) and D from concentrations on a **scenario ROM** of the study (fast: no reruns): grid + golden-section on
  the log10 misfit inside the ROM's ranges;
- Manning n from levels / currents by **reruns** of the study (golden-section on log n, a job).
"""
from __future__ import annotations

import csv
import io
import math
import re
from datetime import datetime

import numpy as np

HEADERS = {
    'label': ('label', 'punto', 'estacion', 'estación', 'station', 'id', 'nombre', 'name'),
    'lon': ('lon', 'longitud', 'longitude', 'x'),
    'lat': ('lat', 'latitud', 'latitude', 'y'),
    'time': ('time', 'tiempo', 'hora', 'fecha', 'date', 'datetime', 't'),
    'quantity': ('quantity', 'magnitud', 'variable', 'parametro', 'parámetro', 'parameter'),
    'value': ('value', 'valor', 'medida', 'measured'),
    'std': ('std', 'sigma', 'desviacion', 'desviación', 'incertidumbre'),
}
QUANT = {'eta': 'eta', 'nivel': 'eta', 'level': 'eta', 'marea': 'eta', 'speed': 'speed', 'velocidad': 'speed',
         '|u|': 'speed', 'u': 'u', 'v': 'v'}
TIME_UNITS = {'s': 1.0, 'seg': 1.0, 'min': 60.0, 'h': 3600.0, 'hora': 3600.0, 'horas': 3600.0, 'd': 86400.0,
              'dia': 86400.0, 'día': 86400.0, 'días': 86400.0}


class FieldDataError(ValueError):
    pass


def _num(s: str) -> float:
    s = str(s).strip().replace(' ', '')
    if s.count(',') == 1 and '.' not in s:
        s = s.replace(',', '.')
    return float(s)


def _header_key(h: str):
    base = re.sub(r'\[.*?\]|\(.*?\)', '', h).strip().lower()
    for k, names in HEADERS.items():
        if base in names:
            return k
    return None


def _time_unit(h: str) -> float:
    m = re.search(r'[\[(]\s*([^\])]+)\s*[\])]', h)
    if not m:
        return 3600.0
    u = m.group(1).strip().lower()
    if u not in TIME_UNITS:
        raise FieldDataError(f'Unidad de tiempo «{u}» no reconocida (s, min, h, d).')
    return TIME_UNITS[u]


def _parse_date(s: str):
    s = s.strip().replace('Z', '+00:00')
    for fmt in (None, '%d/%m/%Y %H:%M', '%d/%m/%Y %H:%M:%S', '%d/%m/%Y', '%Y-%m-%d %H:%M'):
        try:
            return datetime.fromisoformat(s) if fmt is None else datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def parse_field_csv(text: str, species: list[str], start: str | None = None, three_d: bool = False) -> dict:
    """{'observations': [...], 'warnings': [...], 'quantities': {name: n}}."""
    text = text.lstrip(chr(0xFEFF))
    first = text.split('\n', 1)[0]
    delim = ';' if ';' in first else '\t' if '\t' in first else ','
    rows = list(csv.reader(io.StringIO(text), delimiter=delim))
    rows = [r for r in rows if any(c.strip() for c in r)]
    if len(rows) < 2:
        raise FieldDataError('El archivo no tiene datos (cabecera + filas).')
    head = rows[0]
    cols = {}
    for i, h in enumerate(head):
        k = _header_key(h)
        if k and k not in cols:
            cols[k] = i
    missing = [k for k in ('lon', 'lat', 'time', 'quantity', 'value') if k not in cols]
    if missing:
        raise FieldDataError(f'Faltan columnas: {", ".join(missing)} (cabecera: {", ".join(head)}).')
    tscale = _time_unit(head[cols['time']])
    t0 = _parse_date(start) if start else None
    if start and t0 is None:
        raise FieldDataError(f'Fecha de inicio «{start}» no reconocida (ISO, p. ej. 2026-07-01T00:00).')
    names = {s.lower(): k for k, s in enumerate(species)}
    obs, warnings, raw_dates = [], [], []
    for ln, r in enumerate(rows[1:], start=2):
        try:
            lon, lat = _num(r[cols['lon']]), _num(r[cols['lat']])
            val = _num(r[cols['value']])
        except (ValueError, IndexError):
            warnings.append(f'Fila {ln}: lon / lat / valor no numéricos; se ignora.')
            continue
        tok = r[cols['time']].strip()
        try:
            t, date = _num(tok) * tscale, None
        except ValueError:
            date = _parse_date(tok)
            if date is None:
                warnings.append(f'Fila {ln}: tiempo «{tok}» no reconocido; se ignora.')
                continue
            t = None
        q = r[cols['quantity']].strip()
        level = None
        if '@' in q:
            q, level = (x.strip() for x in q.split('@', 1))
            level = {'superficie': 'surface', 'fondo': 'bottom', 'media': 'mean'}.get(level.lower(), level.lower())
            if level not in ('surface', 'bottom', 'mean'):
                warnings.append(f'Fila {ln}: nivel «{level}» desconocido (surface | bottom | mean); se ignora.')
                continue
        kind, sp = QUANT.get(q.lower()), None
        if kind is None:
            if q.lower() not in names:
                warnings.append(f'Fila {ln}: magnitud «{q}» no es eta / speed / u / v ni una especie del estudio.')
                continue
            kind, sp = 'c', names[q.lower()]
        o = {'label': (r[cols['label']].strip() if 'label' in cols else '') or f'{lon:.4f},{lat:.4f}',
             'lon': lon, 'lat': lat, 't_s': t, 'quantity': kind, 'species': sp,
             'level': level or ('surface' if three_d else 'mean'), 'value': val, 'row': ln}
        if 'std' in cols and r[cols['std']].strip():
            try:
                o['std'] = _num(r[cols['std']])
            except ValueError:
                pass
        if date is not None:
            o['date'] = date.isoformat()
            raw_dates.append((len(obs), date))
        obs.append(o)
    if raw_dates:
        ref = t0 or min(d for _, d in raw_dates)
        if t0 is None:
            warnings.append(f'Sin fecha de inicio: el tiempo se cuenta desde la primera fecha ({ref.isoformat()}).')
        for i, d in raw_dates:
            if (d.tzinfo is None) != (ref.tzinfo is None):
                d = d.replace(tzinfo=ref.tzinfo)
            obs[i]['t_s'] = (d - ref).total_seconds()
    if not obs:
        raise FieldDataError('Ninguna observación válida.' + (f' {warnings[0]}' if warnings else ''))
    qn = {}
    for o in obs:
        key = o['quantity'] if o['species'] is None else species[o['species']]
        qn[key] = qn.get(key, 0) + 1
    return {'observations': obs, 'warnings': warnings, 'quantities': qn}


# ── sampling a run ────────────────────────────────────────────────────────────

def field_key(o: dict, three_d: bool) -> str:
    q = o['quantity']
    if q == 'c':
        return f'c{o["species"]}' + ({'surface': '_s', 'bottom': '_b'}.get(o['level'], '') if three_d else '')
    if not three_d or o['level'] == 'mean':
        return q
    return {'speed': {'surface': 'speed_s', 'bottom': 'speed'}, 'u': {'surface': 'us', 'bottom': 'ub'},
            'v': {'surface': 'vs', 'bottom': 'vb'}}.get(q, {}).get(o['level'], q)


class Locator:
    """Space (barycentric) + time (linear between output steps) interpolation weights of observations."""

    def __init__(self, nodes, tris, frame, times, obs: list[dict]):
        from app.geodata.export import TriLocator
        lon = np.array([o['lon'] for o in obs], float)
        lat = np.array([o['lat'] for o in obs], float)
        x, y = frame.from_lonlat(lon, lat)
        self.idx, self.w, self.inside = TriLocator(np.asarray(nodes, float), np.asarray(tris)).weights(
            np.column_stack([x, y]))
        t = np.array([o['t_s'] for o in obs], float)
        times = np.asarray(times, float)
        self.in_time = (t >= times[0] - 1e-6) & (t <= times[-1] + 1e-6) if len(times) else np.zeros(len(obs), bool)
        k = np.clip(np.searchsorted(times, t) - 1, 0, max(len(times) - 2, 0))
        span = np.where(len(times) > 1, times[np.minimum(k + 1, len(times) - 1)] - times[k], 1.0)
        a = np.clip((t - times[k]) / np.where(span > 0, span, 1.0), 0, 1) if len(times) > 1 else np.zeros(len(t))
        self.k, self.a = k, a
        self.ok = self.inside & self.in_time

    def sample(self, series: np.ndarray, rows: np.ndarray) -> np.ndarray:
        """series (S, N) or (N,); rows = observation indices → values."""
        s = np.asarray(series, float)
        if s.ndim == 1:
            return np.einsum('ij,ij->i', s[self.idx[rows]], self.w[rows])
        S = s.shape[0]
        k1 = np.minimum(self.k[rows] + 1, S - 1)
        v0 = np.einsum('ij,ij->i', s[self.k[rows][:, None], self.idx[rows]], self.w[rows])
        v1 = np.einsum('ij,ij->i', s[k1[:, None], self.idx[rows]], self.w[rows])
        return (1 - self.a[rows]) * v0 + self.a[rows] * v1


def _log_floor(values) -> float:
    v = np.abs(np.asarray(values, float))
    pos = v[v > 0]
    return float(max(np.min(pos) * 0.1, 1e-3 * pos.max())) if len(pos) else 1e-12


def compare(obs: list[dict], sim: np.ndarray, ok: np.ndarray, species: list[str]) -> dict:
    """Metrics per quantity (eta / speed / u / v / species) + rows."""
    from app.design.services.validation.correlator import correlation_metrics
    rows, groups = [], {}
    for i, o in enumerate(obs):
        key = o['quantity'] if o['species'] is None else species[o['species']]
        r = {'label': o['label'], 'quantity': key, 't_h': o['t_s'] / 3600.0, 'measured': o['value'],
             'simulated': float(sim[i]) if ok[i] else None, 'lon': o['lon'], 'lat': o['lat']}
        if not ok[i]:
            r['excluded'] = 'fuera del agua' if not np.isfinite(sim[i]) else 'fuera del periodo o del dominio'
        rows.append(r)
        if ok[i]:
            groups.setdefault(key, []).append(i)
    out = {}
    for key, ii in groups.items():
        m = np.array([obs[i]['value'] for i in ii])
        s = np.array([sim[i] for i in ii])
        met = {k: v for k, v in correlation_metrics(m, s).items() if k != 'relative_errors'}
        met['bias'] = float(np.mean(s - m))
        if obs[ii[0]]['quantity'] == 'c':
            f = _log_floor(m)
            lm, ls = np.log10(np.maximum(m, 0) + f), np.log10(np.maximum(s, 0) + f)
            met['log10_rmse'] = float(np.sqrt(np.mean((ls - lm) ** 2)))
            met['log10_bias'] = float(np.mean(ls - lm))
            met['factor2_fraction'] = float(np.mean(np.abs(ls - lm) <= math.log10(2)))
        out[key] = met
    return {'metrics': out, 'rows': rows, 'n_compared': int(ok.sum()), 'n_excluded': int((~ok).sum())}


def correlate_run(rf, obs: list[dict]) -> dict:
    """rf = export.RunFields of a finished shallow-water run."""
    sw = rf.sw
    three_d = bool(sw.get('stratified'))
    species = [t.get('name') for t in sw.get('tracers') or []]
    loc = Locator(rf.nodes, rf.tris, rf.frame, rf.times or [0.0], obs)
    sim = np.full(len(obs), np.nan)
    for key in {field_key(o, three_d) for o in obs}:
        rows = np.array([i for i, o in enumerate(obs) if field_key(o, three_d) == key])
        if key not in rf.data:
            continue
        sim[rows] = loc.sample(rf.data[key], rows)
    ok = loc.ok & np.isfinite(sim)
    res = compare(obs, sim, ok, species)
    res['three_d'] = three_d
    return res


# ── calibration of λ (T90) and D on a scenario ROM ───────────────────────────

def _golden(f, a, b, tol=1e-3, it=40):
    g = (math.sqrt(5) - 1) / 2
    c, d = b - g * (b - a), a + g * (b - a)
    fc, fd = f(c), f(d)
    for _ in range(it):
        if abs(b - a) < tol * (abs(a) + abs(b) + 1e-300):
            break
        if fc < fd:
            b, d, fd = d, c, fc
            c = b - g * (b - a)
            fc = f(c)
        else:
            a, c, fc = c, d, fd
            d = a + g * (b - a)
            fd = f(d)
    return (c, fc) if fc < fd else (d, fd)


def calibrate_on_rom(rom, obs: list[dict], params=('t90',), scenario: dict | None = None) -> dict:
    """Best T90 [h] and / or D [m²/s] (inside the ROM ranges) for the concentration observations of the ROM's
    species: minimises the log10 RMSE. Returns best values, misfit before (study values) / after, the curve."""
    from app.geodata.crs import LocalFrame
    lay = rom.lay
    k = lay['species_index']
    rows = np.array([i for i, o in enumerate(obs) if o['quantity'] == 'c' and o['species'] == k
                     and (not lay.get('three_d') or o['level'] == lay['level'])])
    if not len(rows):
        raise FieldDataError(f'No hay observaciones de «{lay["species"]["name"]}» para calibrar'
                             + (f' en el nivel {lay["level"]}' if lay.get('three_d') else '') + '.')
    fr = LocalFrame(rom.frame['epsg'], rom.frame['origin'])
    sub = [obs[i] for i in rows]
    loc = Locator(rom.nodes, rom.tris, fr, rom.times, sub)
    good = np.flatnonzero(loc.ok)
    if not len(good):
        raise FieldDataError('Ninguna observación cae dentro del agua y del periodo simulado.')
    nodes = np.unique(loc.idx[good])
    pos = {n: j for j, n in enumerate(nodes)}
    loc.idx = np.vectorize(lambda n: pos.get(n, 0))(loc.idx)
    meas = np.array([sub[i]['value'] for i in good])
    f = _log_floor(meas)
    lm = np.log10(np.maximum(meas, 0) + f)
    base = dict(scenario or {})

    def misfit(t90=None, D=None):
        s = dict(base)
        if t90 is not None:
            s['t90_h'] = t90
        if D is not None:
            s['D'] = D
        c = rom.series(s, nodes=nodes)
        v = loc.sample(c, good)
        return float(np.sqrt(np.mean((np.log10(np.maximum(v, 0) + f) - lm) ** 2)))
    lam = rom.lam
    t90r = sorted(math.log(10) / l_ / 3600 for l_ in (lam[0], lam[-1])) if lam[0] > 0 else None
    Dr = (float(rom.D[0]), float(rom.D[-1]))
    want_t = 't90' in params and t90r and t90r[1] > t90r[0]
    want_d = 'D' in params and Dr[1] > Dr[0]
    if not (want_t or want_d):
        raise FieldDataError('El ROM no tiene rango de T90 ni de D: constrúyalo con T90 (o D) variable.')
    t90_0 = math.log(10) / lay['species']['decay'] / 3600 if lay['species']['decay'] > 0 else None
    before = misfit()
    curve = []
    best_t, best_d = (t90_0 if want_t else None), (lay['species']['D'] if want_d else None)
    for _ in range(2 if (want_t and want_d) else 1):           # coordinate descent (2 sweeps when both)
        if want_t:
            grid = np.geomspace(t90r[0], t90r[1], 25)
            vals = [misfit(t, best_d) for t in grid]
            curve = [[float(t), float(v)] for t, v in zip(grid, vals)]
            j = int(np.argmin(vals))
            lo, hi = math.log(grid[max(j - 1, 0)]), math.log(grid[min(j + 1, len(grid) - 1)])
            x, _ = _golden(lambda z: misfit(math.exp(z), best_d), lo, hi, tol=1e-4)
            best_t = math.exp(x)
        if want_d:
            grid = np.linspace(Dr[0], Dr[1], 13)
            vals = [misfit(best_t, d) for d in grid]
            j = int(np.argmin(vals))
            x, _ = _golden(lambda z: misfit(best_t, z), grid[max(j - 1, 0)], grid[min(j + 1, len(grid) - 1)], tol=1e-4)
            best_d = x
    after = misfit(best_t, best_d)
    at_edge = []
    if want_t and (abs(best_t - t90r[0]) < 1e-3 * t90r[0] or abs(best_t - t90r[1]) < 1e-3 * t90r[1]):
        at_edge.append('T90')
    if want_d and (abs(best_d - Dr[0]) < 1e-6 + 1e-3 * Dr[1] or abs(best_d - Dr[1]) < 1e-3 * Dr[1]):
        at_edge.append('D')
    return {'species': lay['species']['name'], 'n_observations': int(len(good)), 'log10_rmse_before': before,
            'log10_rmse_after': after, 't90_h': best_t if want_t else None, 'D': best_d if want_d else None,
            't90_h_study': t90_0, 'D_study': lay['species']['D'], 'curve_t90': curve,
            'range_t90_h': t90r, 'range_D': list(Dr), 'at_range_edge': at_edge}


# ── Manning by reruns ─────────────────────────────────────────────────────────

class ResultFields:
    """RunFields-like view of an in-memory shallow-water result (``sw_run.run``), for the Manning reruns."""

    def __init__(self, result: dict):
        from app.geodata.crs import LocalFrame
        self.summary = result['summary']
        self.sw = self.summary['shallow_water']
        self.nodes = np.asarray(result['nodes'], float)[:, :2]
        self.tris = np.asarray(result['surface_triangles'], np.int64)
        ts = result.get('time_series') or {}
        self.times = list(ts.get('times') or [])
        self.data = {k: np.asarray(v, float) for k, v in (result.get('extra_fields') or {}).items()}
        self.data.update({k: np.asarray(v, float) for k, v in (ts.get('fields') or {}).items()})
        fr = self.sw['frame']
        self.frame = LocalFrame(fr['epsg'], fr['origin'])


def obs_misfit(rf, obs: list[dict]) -> tuple[float, dict]:
    """Pooled normalised RMSE of eta / speed / u / v observations (each quantity scaled by its measured spread)."""
    r = correlate_run(rf, obs)
    tot, n = 0.0, 0
    for key, met in r['metrics'].items():
        if key in ('eta', 'speed', 'u', 'v'):
            m = np.array([x['measured'] for x in r['rows'] if x['quantity'] == key and x.get('simulated') is not None])
            sc = float(np.std(m)) or float(np.abs(m).max()) or 1.0
            tot += (met['rmse'] / sc) ** 2 * met['n']
            n += met['n']
    if not n:
        raise FieldDataError('No hay observaciones de nivel o corriente dentro del agua y del periodo simulado.')
    return math.sqrt(tot / n), r['metrics']
