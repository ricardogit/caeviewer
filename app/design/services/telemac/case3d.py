"""TELEMAC-3D case of a stratified σ-layer shallow-water study (FASE 10.8, contrast of FASE 10.4 ``sw3d``). DB-free.

The 2-D parts (contours, FRONT2 liquid numbering, ``.cli``, liquid boundaries file, time step, geometry) come from
``case.build``; this module writes the TELEMAC-3D steering. The kernel's L σ layers become L + 1 planes (MESH
TRANSFORMATION 1, uniform σ), so each kernel layer is one TELEMAC element layer: its mean = the mean of its two planes.

Mapping: tracers TEMPERATURE / SALINITY (identified by their names, ``lecdon_telemac3d``) + the passive species;
linear equation of state → DENSITY LAW 4 (ρ = ρ0 (1 − Σ β_i (c_i − c_i0)), exact), UNESCO → law 6 (Jackett et al.
2006: a note); closure constant → vertical model 1 (ν_v, κ_v), k-ε → model 3 (molecular 1e-6, rough bottom); bed: log
law with z₀ → Nikuradse k_s = 30 z₀ per node (BOTTOM FRICTION of the geometry); outfalls at the bed / surface plane
(ELEVATIONS OF SOURCES; a whole-column release has no TELEMAC equivalent → refused); decay → WAQTEL as in 2-D.
"""
from __future__ import annotations

import numpy as np

from . import case as tc
from .case import ModelError, _fmt, steering_lines

RELEASES = ('bottom', 'surface')


def prisms(tris, npoin2: int, nplan: int):
    """3-D connectivity (nelem2 (nplan − 1), 6), 0-based, nodes numbered plane by plane (TELEMAC's convention)."""
    tris = np.asarray(tris, np.int64)
    out = [np.hstack([tris + p * npoin2, tris + (p + 1) * npoin2]) for p in range(nplan - 1)]
    return np.vstack(out)


def build3d(nodes, tris, depth, boundary: dict, bnd: dict, params: dict, *, t_end: float, n_out: int, eta0: float,
            layers: int, active: dict, tracers=None, wind=None, outfalls=None, settings: dict | None = None,
            initial: dict | None = None) -> dict:
    """``bnd`` {id: {kind, signal, label, c_in [T?, S?, passive…]}} (``sw3d_run``'s rows: None = zero gradient →
    refused); ``params`` {manning (per triangle), z0 (per triangle | None), coriolis_f, nu_t, h_dry, rho, closure,
    nu_v, kappa_v, D_h, eos {model, …}}; ``active`` {'T': initial | None, 'S': initial | None} (scalar; profiles need
    ``initial``); ``tracers`` passive [{name, unit, D, decay}]; ``outfalls`` [{xy, Q, c [T?, S?, passive…], release,
    z (bed elevation at the source), label}]; ``initial`` (tests) {eta, u, v (npoin,), c (nt, nplan, npoin)}."""
    st = dict(settings or {})
    L = int(layers)
    if not 2 <= L <= 100:
        raise ModelError('TELEMAC-3D: entre 2 y 100 capas σ.')
    nplan = L + 1
    names, units, D_h, c0 = [], [], [], []
    for key, nm, unit in (('T', 'TEMPERATURE', 'C'), ('S', 'SALINITY', 'PSU')):
        if key in active:
            v = active[key]
            if v is not None and not isinstance(v, (int, float)) and initial is None:
                raise ModelError(f'TELEMAC-3D: el perfil inicial de {"temperatura" if key == "T" else "salinidad"} '
                                 'no se transfiere (solo valores uniformes).')
            names.append(nm)
            units.append(unit)
            D_h.append(float(params.get('D_h') or 0.0))
            c0.append(float(v) if isinstance(v, (int, float)) else 0.0)
    n_act = len(names)
    for sp in tracers or []:
        names.append(f'TRACER{len(names) - n_act + 1}')
        units.append((sp.get('unit') or 'mg/L')[:16])
        D_h.append(float(sp.get('D') or 0.0))
        c0.append(float(sp.get('c0') or 0.0))
    nt = len(names)
    for b, row in bnd.items():
        if row.get('kind') in ('tide', 'level', 'river') and row.get('c_in') is not None and \
                any(v is None for v in row['c_in']):
            raise ModelError(f'TELEMAC-3D: el contorno «{row.get("label")}» deja entrar agua sin temperatura / '
                             'salinidad dada (gradiente nulo en el kernel): indique T_in / S_in.')
    all_tr = [{'name': n_, 'unit': u_, 'D': d_, 'c0': c_} for n_, u_, d_, c_ in zip(names, units, D_h, c0)]
    p2 = {k: v for k, v in params.items() if k in ('manning', 'coriolis_f', 'nu_t', 'h_dry', 'rho')}
    m = tc.build(nodes, tris, depth, boundary, bnd, p2, t_end=t_end, n_out=n_out, eta0=eta0, wind=wind,
                 tracers=all_tr, settings=st)
    files = {k: v for k, v in m['files'].items() if k in ('geo.cli', 'liq.txt')}
    notes = [n for n in m['notes'] if not n.startswith('Vertido')]
    if nt and any(row.get('kind') == 'river' and row.get('c_in') for row in bnd.values()):
        notes.append('Río con trazadores prescritos: en TELEMAC-3D 9.1 el contenido de trazador no se conserva en '
                     'ese contorno (hito: −18 % de sal con un río dulce, sin depender del esquema de advección ni del '
                     'perfil de velocidad); véase «trazador perdido» en el balance de TELEMAC.')
    tris = m['tris']
    nodes = np.asarray(nodes, float)[:, :2]
    npoin = len(nodes)
    # bed roughness per node: log law z0 → Nikuradse k_s = 30 z0
    A = 0.5 * np.abs((nodes[tris[:, 1], 0] - nodes[tris[:, 0], 0]) * (nodes[tris[:, 2], 1] - nodes[tris[:, 0], 1])
                     - (nodes[tris[:, 1], 1] - nodes[tris[:, 0], 1]) * (nodes[tris[:, 2], 0] - nodes[tris[:, 0], 0]))
    z0 = params.get('z0')
    if z0 is None:
        man = np.broadcast_to(np.asarray(params.get('manning', 0.025), float), (len(tris),))
        z0 = (21.1 * man) ** 6 / 30.0                       # sw3d.roughness_from_manning (Strickler)
    z0 = np.maximum(np.broadcast_to(np.asarray(z0, float), (len(tris),)), 1e-6)
    wsum = np.bincount(tris.ravel(), np.repeat(A, 3), npoin)
    ks = 30.0 * np.bincount(tris.ravel(), np.repeat(A * z0, 3), npoin) / np.maximum(wsum, 1e-300)
    geo = dict(m['files']['geo.slf'][1])
    geo['frames'] = [(0.0, [geo['frames'][0][1][0], ks])]
    files['geo.slf'] = ('geometry', geo)
    rho = float(params.get('rho') or 1025.0)
    h_dry = float(params.get('h_dry') or 0.01)
    closure = params.get('closure') or 'k_epsilon'
    eos = dict(params.get('eos') or {'model': 'unesco'})
    kw = {
        'GEOMETRY FILE': "'geo.slf'", 'BOUNDARY CONDITIONS FILE': "'geo.cli'",
        '3D RESULT FILE': "'res3d.slf'", '2D RESULT FILE': "'res2d.slf'",
        'TIME STEP': _fmt(m['dt']), 'NUMBER OF TIME STEPS': m['n_steps'],
        'GRAPHIC PRINTOUT PERIOD': m['period_steps'], 'LISTING PRINTOUT PERIOD': m['period_steps'],
        'VARIABLES FOR 3D GRAPHIC PRINTOUTS': "'Z,U,V,W" + (',TA*' if 0 < nt <= 9 else '') + "'",
        'VARIABLES FOR 2D GRAPHIC PRINTOUTS': "'U,V,H,S,B'",
        'MASS-BALANCE': 'YES', 'INITIAL CONDITIONS': "'CONSTANT ELEVATION'", 'INITIAL ELEVATION': _fmt(eta0),
        'NUMBER OF HORIZONTAL LEVELS': nplan, 'MESH TRANSFORMATION': 1, 'NON-HYDROSTATIC VERSION': 'NO',
        'LAW OF BOTTOM FRICTION': 5, 'FRICTION COEFFICIENT FOR THE BOTTOM': _fmt(float(np.mean(ks))),
        'LAW OF FRICTION ON LATERAL BOUNDARIES': 0, 'AVERAGE WATER DENSITY': _fmt(rho),
        'HORIZONTAL TURBULENCE MODEL': 1,
        'COEFFICIENT FOR HORIZONTAL DIFFUSION OF VELOCITIES': _fmt(max(float(params.get('nu_t') or 0.0), 1e-6)),
        'TIDAL FLATS': 'YES', 'OPTION FOR THE TREATMENT OF TIDAL FLATS': 1, 'TREATMENT OF NEGATIVE DEPTHS': 2,
        'MINIMAL VALUE FOR DEPTH': _fmt(h_dry), 'MASS-LUMPING FOR DEPTH': '1.',
        'FREE SURFACE GRADIENT COMPATIBILITY': '0.9', 'ACCURACY FOR PROPAGATION': '1.E-8',
        'IMPLICITATION FOR DEPTH': '0.6', 'IMPLICITATION FOR VELOCITIES': '0.6',
    }
    if closure == 'constant':
        kw.update({'VERTICAL TURBULENCE MODEL': 1,
                   'COEFFICIENT FOR VERTICAL DIFFUSION OF VELOCITIES': _fmt(float(params.get('nu_v') or 1e-3))})
        kappa = float(params.get('kappa_v') if params.get('kappa_v') is not None else (params.get('nu_v') or 1e-3))
    elif closure == 'k_epsilon':
        kw.update({'VERTICAL TURBULENCE MODEL': 3, 'TURBULENCE REGIME FOR THE BOTTOM': 2,
                   'COEFFICIENT FOR VERTICAL DIFFUSION OF VELOCITIES': _fmt(float(params.get('nu_v') or 1e-6))})
        kappa = float(params.get('kappa_v') if params.get('kappa_v') is not None else 1e-6)
        notes.append('k-ε de TELEMAC-3D (constantes y condiciones de contorno propias; el kernel usa Patankar, '
                     'c₃⁻ por Ri y el límite de Galperin).')
    else:
        raise ModelError(f'TELEMAC-3D: cierre vertical «{closure}» no soportado (constant | k_epsilon).')
    if m['liquid']:
        kw['LIQUID BOUNDARIES FILE'] = "'liq.txt'"
        kw['VELOCITY PROFILES'] = ';'.join('4' if lb['kind'] == 'river' else '1' for lb in m['liquid'])
        # TELEMAC-3D reads SL(i) / Q(i) from the file only when these keywords exist (NCOTE / NDEBIT ≠ 0: bord3d);
        # TELEMAC-2D needs none. One value per liquid boundary (the file overrides them).
        kw['PRESCRIBED ELEVATIONS'] = ';'.join(_fmt(eta0) for _ in m['liquid'])
        kw['PRESCRIBED FLOWRATES'] = ';'.join('0.' for _ in m['liquid'])
    f_ = np.broadcast_to(np.asarray(params.get('coriolis_f', 0.0), float), (len(tris),))
    f_mean = float(np.sum(f_ * A) / A.sum())
    if abs(f_mean) > 0:
        kw['CORIOLIS'] = 'YES'
        kw['CORIOLIS COEFFICIENT'] = _fmt(f_mean)
    for k_ in ('WIND', 'OPTION FOR WIND', 'WIND VELOCITY ALONG X', 'WIND VELOCITY ALONG Y',
               'COEFFICIENT OF WIND INFLUENCE FORMULA', 'COEFFICIENT OF WIND INFLUENCE', 'THRESHOLD DEPTH FOR WIND'):
        v = _cas_value(m['files']['t2d.cas'], k_)
        if v is not None:
            kw[k_] = v
    if nt:
        kw.update({'NUMBER OF TRACERS': nt,
                   'NAMES OF TRACERS': ';'.join("'" + n_.ljust(16)[:16] + u_.ljust(16)[:16] + "'"
                                                for n_, u_ in zip(names, units)),
                   'INITIAL VALUES OF TRACERS': ';'.join(_fmt(c) for c in c0),
                   'COEFFICIENT FOR HORIZONTAL DIFFUSION OF TRACERS': ';'.join(_fmt(max(d, 1e-6)) for d in D_h),
                   'COEFFICIENT FOR VERTICAL DIFFUSION OF TRACERS': ';'.join(_fmt(kappa) for _ in range(nt))})
        if m['liquid']:
            kw['PRESCRIBED TRACERS VALUES'] = _cas_value(m['files']['t2d.cas'], 'PRESCRIBED TRACERS VALUES')
            kw['TRACERS VERTICAL PROFILES'] = ';'.join(['1'] * (nt * len(m['liquid'])))
        if n_act:
            model = eos.get('model', 'unesco')
            if model == 'linear':
                al, be = float(eos.get('alpha', 2e-4)), float(eos.get('beta', 7.6e-4))
                T0, S0 = float(eos.get('T_ref', 10.0)), float(eos.get('S_ref', 35.0))
                beta, std = [], []
                if 'T' in active:
                    beta.append(al)
                    std.append(T0)
                if 'S' in active:
                    beta.append(-be)
                    std.append(S0)
                beta += [0.0] * (nt - n_act)
                std += [0.0] * (nt - n_act)
                kw.update({'DENSITY LAW': 4, 'BETA EXPANSION COEFFICIENT FOR TRACERS': ';'.join(_fmt(b) for b in beta),
                           'STANDARD VALUES FOR TRACERS': ';'.join(_fmt(s) for s in std),
                           'AVERAGE WATER DENSITY': _fmt(float(eos.get('rho_ref', rho)))})
            else:
                kw['DENSITY LAW'] = 6
                notes.append('Ecuación de estado: Jackett et al. 2006 en TELEMAC-3D (ley 6) frente a UNESCO 1981 a '
                             'p = 0 en el kernel.')
        else:
            kw['DENSITY LAW'] = 0
        lam = [0.0] * n_act + [float(sp.get('decay') or 0.0) for sp in tracers or []]
        waq = _cas_value_block(m['files'], lam)
        if waq:
            kw['COUPLING WITH'] = "'WAQTEL'"
            kw['WATER QUALITY PROCESS'] = 17
            kw['WAQTEL STEERING FILE'] = "'waq.cas'"
            files['waq.cas'] = waq
    if outfalls:
        for o in outfalls:
            if not o.get('Q') or o['Q'] <= 0:
                raise ModelError(f'TELEMAC-3D: el vertido «{o.get("label")}» necesita caudal > 0.')
            if (o.get('release') or 'bottom') not in RELEASES:
                raise ModelError(f'TELEMAC-3D: vertido «{o.get("label")}» repartido en toda la columna: TELEMAC-3D '
                                 'pone cada fuente en un plano (use bottom | surface).')
        kw['ABSCISSAE OF SOURCES'] = ';'.join(_fmt(o['xy'][0]) for o in outfalls)
        kw['ORDINATES OF SOURCES'] = ';'.join(_fmt(o['xy'][1]) for o in outfalls)
        kw['ELEVATIONS OF SOURCES'] = ';'.join(_fmt(o['z'] if (o.get('release') or 'bottom') == 'bottom' else eta0)
                                              for o in outfalls)
        kw['WATER DISCHARGE OF SOURCES'] = ';'.join(_fmt(o['Q']) for o in outfalls)
        if nt:
            kw['VALUE OF THE TRACERS AT THE SOURCES'] = ';'.join(
                _fmt((o.get('c') or [0.0] * nt)[s]) for o in outfalls for s in range(nt))
        notes.append('Vertido en el nodo más cercano y en el plano del fondo / de la superficie (TELEMAC-3D) frente a '
                     'la celda y la capa del fondo / de la superficie (kernel).')
    if initial is not None:
        eta = np.asarray(initial['eta'], float)
        H = np.maximum(eta + np.asarray(depth, float), 0.0)
        sig = np.linspace(0.0, 1.0, nplan)
        z = (-np.asarray(depth, float))[None, :] + sig[:, None] * H[None, :]
        u = np.broadcast_to(np.asarray(initial.get('u', 0.0), float), (npoin,))
        v = np.broadcast_to(np.asarray(initial.get('v', 0.0), float), (npoin,))
        arr = [z.ravel(), np.tile(u, nplan), np.tile(v, nplan), np.zeros(npoin * nplan)]
        var = [('ELEVATION Z', 'M'), ('VELOCITY U', 'M/S'), ('VELOCITY V', 'M/S'), ('VELOCITY W', 'M/S')]
        if nt:
            cc = np.broadcast_to(np.asarray(initial.get('c', np.zeros((nt, nplan, npoin))), float),
                                 (nt, nplan, npoin))
            arr += [c.ravel() for c in cc]
            var += [(n_, u_) for n_, u_ in zip(names, units)]
        files['prev.slf'] = ('previous', dict(
            title='CAE Viewer initial state', variables=var, x=np.tile(nodes[:, 0], nplan),
            y=np.tile(nodes[:, 1], nplan), ikle=prisms(tris, npoin, nplan), ipobo=np.zeros(npoin * nplan, int),
            frames=[(0.0, arr)], nplan=nplan))
        for k_ in ('INITIAL CONDITIONS', 'INITIAL ELEVATION'):
            kw.pop(k_)
        kw['PREVIOUS COMPUTATION FILE'] = "'prev.slf'"
        kw['INITIAL TIME SET TO ZERO'] = 'YES'
    if params.get('bottom_drag') is False:              # tests: frictionless bed (kernel ``bottom_drag: False``)
        kw['LAW OF BOTTOM FRICTION'] = 0
        kw.pop('FRICTION COEFFICIENT FOR THE BOTTOM')
    kw.update(st.get('keywords') or {})
    lines = ['/ CAE Viewer to TELEMAC-3D (stratified sigma-layer contrast)']
    for k_, v in kw.items():
        lines += steering_lines(k_, v)
    files['t3d.cas'] = '\n'.join(lines) + '\n'
    return {'files': files, 'dt': m['dt'], 'n_steps': m['n_steps'], 'period_steps': m['period_steps'],
            'output_period': m['output_period'], 'liquid': m['liquid'], 'notes': notes,
            'n_boundary_nodes': m['n_boundary_nodes'], 'n_contours': m['n_contours'], 'tris': tris,
            'h_edge_min': m['h_edge_min'], 'ns': nt - n_act, 'n_active': n_act, 'names': names, 'nplan': nplan,
            'layers': L, 'steering': 't3d.cas', 'three_d': True}


def _cas_value(cas: str, key: str):
    """Value of ``key`` in a steering text written by ``steering_lines`` (one line or continued lines)."""
    lines = cas.splitlines()
    for i, ln in enumerate(lines):
        if ln.startswith(key + ' ='):
            rest = ln[len(key) + 2:].strip()
            if rest:
                return rest
            out = ''
            for nxt in lines[i + 1:]:
                if ' = ' in nxt or nxt.startswith('/'):
                    break
                out += nxt
            return out
    return None


def _cas_value_block(files: dict, lam: list):
    if not any(lam):
        return None
    return ('/ CAE Viewer: first-order decay\n'
            f"LAW OF TRACERS DEGRADATION = {';'.join('2' if x > 0 else '0' for x in lam)}\n"
            f"COEFFICIENT 1 FOR LAW OF TRACERS DEGRADATION = {';'.join(_fmt(x * 3600.0) for x in lam)}\n")
