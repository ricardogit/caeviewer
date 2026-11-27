"""TELEMAC-2D case of a shallow-water study (FASE 10.8), DB-free: the study's 2-D mesh (same nodes and triangles: P1
bed from the node depths, as the kernel's continuous bed) → geometry SELAFIN (BOTTOM + BOTTOM FRICTION per node),
boundary conditions file (.cli), liquid boundaries file (tide / level / discharge / tracer time series), steering
file and, with decay, a WAQTEL steering file (degradation law 2: first order, constant in 1/h).

Boundary kinds (sw_run.boundary_setup): tide / level → prescribed elevation (5 4 4), river → prescribed discharge
(4 5 5, velocity profile ∝ √h), free → free (4 4 4), wall → solid (2 2 2, slip). Tracers: prescribed value 5 on
tide / level / river sides (``c_in``, default 0 = clean water: TELEMAC applies it only where the flow enters) and on
free sides with ``c_in``, else free (4). A node takes the kind of the side that starts at it, a corner node of a
liquid side next to a wall is liquid (TELEMAC: a segment with one solid end is solid, so the wall side stays solid).
TELEMAC numbers the liquid boundaries itself (FRONT2: each contour from its south-westernmost node, a new boundary
at every solid → liquid transition or change of type): ``liquid_numbers`` replicates it, the runner checks the
listing against it.
"""
from __future__ import annotations

import math

import numpy as np

from . import selafin

RHO_AIR = 1.225                        # as shallow_water.RHO_AIR
CODES = {'wall': (2, 2, 2), 'tide': (5, 4, 4), 'level': (5, 4, 4), 'river': (4, 5, 5), 'free': (4, 4, 4)}
LIQ_SAMPLES_MAX = 20000


class ModelError(ValueError):
    pass


def ccw(nodes, tris):
    """Triangles counter-clockwise (TELEMAC needs positive areas)."""
    tris = np.array(tris, np.int64)
    a, b, c = (nodes[tris[:, k]] for k in range(3))
    s = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (c[:, 0] - a[:, 0])
    tris[s < 0] = tris[s < 0][:, [0, 2, 1]]
    return tris


def boundary_contours(nodes, tris, boundary: dict) -> tuple[list, dict]:
    """Closed boundary contours with the domain on the left (outer CCW, islands CW), outer first; each contour =
    list of nodes; ``edge_id`` {(a, b): boundary id} for the directed edges (unlisted edges → None = wall)."""
    E = np.concatenate([tris[:, [0, 1]], tris[:, [1, 2]], tris[:, [2, 0]]])
    key = np.sort(E, 1)
    _, inv, cnt = np.unique(key, axis=0, return_inverse=True, return_counts=True)
    bd = E[cnt[inv.ravel()] == 1]
    nxt = {}
    for a, b in bd:
        if int(a) in nxt:
            raise ModelError('Malla 2D: el contorno pasa dos veces por el mismo nodo (dominio no manifold).')
        nxt[int(a)] = int(b)
    ids = {}
    for bid, pairs in (boundary or {}).items():
        for a, b in np.asarray(pairs, np.int64).reshape(-1, 2):
            ids[(int(a), int(b))] = bid
            ids[(int(b), int(a))] = bid
    seen, contours = set(), []
    for s in sorted(nxt):
        if s in seen:
            continue
        c, k = [], s
        while k not in seen:
            seen.add(k)
            c.append(k)
            k = nxt[k]
        contours.append(c)
    area = [0.5 * sum(nodes[c[i], 0] * nodes[c[(i + 1) % len(c)], 1] - nodes[c[(i + 1) % len(c)], 0] * nodes[c[i], 1]
                      for i in range(len(c))) for c in contours]
    order = np.argsort(-np.asarray(area))           # outer (largest positive area) first
    contours = [contours[i] for i in order]
    edge_id = {(c[i], c[(i + 1) % len(c)]): ids.get((c[i], c[(i + 1) % len(c)])) for c in contours
               for i in range(len(c))}
    return contours, edge_id


def node_kinds(contours, edge_id, bnd: dict) -> dict:
    """{node: boundary id or None (wall)}: the side starting at the node, or the one ending there when that one is
    liquid and the starting one is a wall."""
    def kind(bid):
        return 'wall' if bid is None else (bnd.get(bid) or {}).get('kind', 'wall')
    out = {}
    for c in contours:
        n = len(c)
        for i, k in enumerate(c):
            b_out, b_in = edge_id[(k, c[(i + 1) % n])], edge_id[(c[i - 1], k)]
            out[k] = b_out if kind(b_out) != 'wall' or kind(b_in) == 'wall' else b_in
    return out


def tel_order(nodes, contours) -> list:
    """Contours in TELEMAC's FRONT2 order, each rotated to start at its start node: repeatedly the contour holding
    the south-westernmost remaining node (min x + y; ties within 1e-4 of the spread → the southernmost)."""
    left = [list(c) for c in contours]
    out = []
    while left:
        allk = np.array([k for c in left for k in c])
        ns = nodes[allk, 0] + nodes[allk, 1]
        eps = (ns.max() - ns.min()) * 1e-4
        best = int(allk[np.argmin(ns)])
        for k, v in zip(allk, ns):
            if abs(v - ns.min()) < eps and nodes[k, 1] < nodes[best, 1]:
                best = int(k)
        ci = next(i for i, c in enumerate(left) if best in c)
        c = left.pop(ci)
        i0 = c.index(best)
        out.append(c[i0:] + c[:i0])
    return out


def liquid_numbers(contours, codes: dict) -> tuple[dict, list]:
    """TELEMAC's liquid boundary number of each boundary node (0 = solid) and the boundaries [{nodes}], as FRONT2:
    a segment with a solid end is solid; a boundary starts at a solid → liquid transition or, between liquid
    nodes, where LIHBOR / LIUBOR change (the old one ends at the node, the new one starts at the next); the type is
    never tested at the start node, so a contour ending liquid where it started liquid merges the two."""
    deb, fin, of = {}, {}, {}
    nfr = 0
    for c in contours:
        n = len(c)
        L = [codes[k][0] for k in c]
        U = [codes[k][1] for k in c]
        liqd = L[0] != 2 and L[1 % n] != 2
        liq1 = None
        if liqd:
            nfr += 1
            liq1 = nfr
            deb[nfr], fin[nfr], of[nfr] = 0, 0, c
        liqf = solf = False
        for i in range(1, n):
            l1, l2, l3 = L[i - 1], L[i], L[(i + 1) % n]
            if l1 == 2 and l2 != 2 and l3 != 2:
                nfr += 1
                deb[nfr], of[nfr] = i, c
                liqf, solf = True, False
            elif l1 != 2 and l2 != 2 and l3 == 2:
                fin[nfr] = i
                liqf, solf = False, True
            elif l1 != 2 and l2 != 2 and l3 != 2:
                liqf, solf = True, False
                if l2 != l3 or U[i] != U[(i + 1) % n]:
                    fin[nfr] = i
                    nfr += 1
                    deb[nfr], of[nfr] = i + 1, c
            elif l1 == 2 and l2 != 2 and l3 == 2:
                raise ModelError('TELEMAC: un nodo líquido aislado entre dos sólidos en el contorno (lado demasiado '
                                 'corto: refine la malla en ese lado).')
            elif l1 != 2 and l2 == 2 and l3 != 2:
                raise ModelError('TELEMAC: un nodo sólido aislado entre dos líquidos en el contorno.')
        if liqf and liqd:
            if liq1 != nfr:
                deb[liq1] = deb[nfr]
                del deb[nfr], of[nfr]
                nfr -= 1
            else:
                fin[liq1] = n                       # whole contour liquid: closes on itself
        elif liqf and not liqd:
            fin[nfr] = n                            # ends at the start node
        elif solf and liqd:
            deb[liq1] = 0
    num, bounds = {}, []
    for b in range(1, nfr + 1):
        c = of[b]
        n = len(c)
        i, e = deb[b], fin[b]
        e = e if e >= i else e + n
        nodes_b = [c[j % n] for j in range(i, e + 1)]
        for k in nodes_b:
            num[k] = b
        bounds.append({'nodes': nodes_b})
    for c in contours:
        for k in c:
            num.setdefault(k, 0)
    return num, bounds


def _signal_samples(sig, t_end, dt):
    n = int(min(max(math.ceil(t_end / dt), 2), LIQ_SAMPLES_MAX))
    t = np.linspace(0.0, t_end, n + 1)
    return t, np.array([float(sig(x)) for x in t])


def _fmt(v):
    return f'{float(v):.10g}'


STEERING_WIDTH = 72                    # DAMOCLES reads 72 columns («QUOTE MISSING AT THE END OF THE STRING»)


def steering_lines(key: str, value) -> list:
    """``KEY = value`` within 72 columns: a long list goes one ``;`` item per line (DAMOCLES joins them)."""
    line = f'{key} = {value}'
    if len(line) <= STEERING_WIDTH:
        return [line]
    items = str(value).split(';')
    if any(len(it) + 1 > STEERING_WIDTH for it in items) or len(key) + 2 > STEERING_WIDTH:
        raise ModelError(f'TELEMAC: el valor de «{key}» no cabe en {STEERING_WIDTH} columnas.')
    out, cur = [f'{key} ='], ''
    for j, it in enumerate(items):
        piece = it + (';' if j < len(items) - 1 else '')
        if cur and len(cur) + len(piece) > STEERING_WIDTH:
            out.append(cur)
            cur = ''
        cur += piece
    out.append(cur)
    return out


def build(nodes, tris, depth, boundary: dict, bnd: dict, params: dict, *, t_end: float, n_out: int, eta0: float,
          wind=None, tracers=None, outfalls=None, settings: dict | None = None, initial: dict | None = None) -> dict:
    """``bnd`` {id: {kind, signal, label, c_in}} as ``sw_run.boundary_setup``; ``params`` {manning (scalar | per
    triangle), coriolis_f (scalar | per triangle), nu_t, h_dry, rho}; ``outfalls`` [{xy, Q, c, t_off, label}];
    ``settings`` {dt | courant}; ``initial`` {eta, u, v, c (ns, npoin)} per node (tests: the kernel study starts
    from rest at ``eta0``) → previous-computation file. → {files {name: bytes | str}, dt, n_steps, period, liquid,
    notes, …}."""
    st = dict(settings or {})
    nodes = np.asarray(nodes, float)[:, :2]
    tris = ccw(nodes, tris)
    depth = np.asarray(depth, float)
    npoin, nelem = len(nodes), len(tris)
    tracers = tracers or []
    ns = len(tracers)
    notes = []
    if not t_end > 0:
        raise ModelError('TELEMAC: la duración debe ser > 0.')
    # ── boundaries ───────────────────────────────────────────────────────────
    contours, edge_id = boundary_contours(nodes, tris, boundary)
    contours = tel_order(nodes, contours)
    owner = node_kinds(contours, edge_id, bnd)

    def kind_of(bid):
        return 'wall' if bid is None else (bnd.get(bid) or {}).get('kind', 'wall')
    codes = {}
    for k, bid in owner.items():
        codes[k] = CODES[kind_of(bid)]
    num, liquid = liquid_numbers(contours, codes)
    for j, lb in enumerate(liquid):                  # which of the study's sides each TELEMAC boundary is
        sides = sorted({owner[k] for k in lb['nodes'] if owner[k] is not None})
        kinds = {kind_of(b) for b in sides}
        if len(sides) != 1:
            sigs = {id(bnd[b].get('signal')) for b in sides}
            if len(kinds) > 1 or len(sigs) > 1:
                raise ModelError('TELEMAC une los contornos contiguos ' + ', '.join(
                    f'«{bnd[b]["label"]}»' for b in sides) + ' en uno solo: necesitan la misma condición.')
        lb.update({'number': j + 1, 'sides': sides, 'kind': kinds.pop(), 'label': bnd[sides[0]]['label']})
    # tracer boundary codes
    lit = {}
    for k, bid in owner.items():
        b = bnd.get(bid) or {}
        kd = kind_of(bid)
        if kd in ('tide', 'level', 'river') or (kd == 'free' and b.get('c_in') is not None):
            lit[k] = 5
        elif kd == 'free':
            lit[k] = 4
        else:
            lit[k] = 2
    # .cli: one line per boundary node in contour order (columns LIHBOR LIUBOR LIVBOR HBOR UBOR VBOR AUBOR LITBOR
    # TBOR ATBOR BTBOR N K)
    cli, rank = [], {}
    for c in contours:
        for k in c:
            rank[k] = len(rank) + 1
            h, u, v = codes[k]
            cli.append(f'{h} {u} {v} 0.0 0.0 0.0 0.0 {lit[k]} 0.0 0.0 0.0 {k + 1} {rank[k]}')
    ipobo = np.zeros(npoin, np.int64)
    for k, r in rank.items():
        ipobo[k] = r
    # ── time step ────────────────────────────────────────────────────────────
    period = t_end / n_out
    E = np.concatenate([tris[:, [0, 1]], tris[:, [1, 2]], tris[:, [2, 0]]])
    h_edge = float(np.linalg.norm(nodes[E[:, 0]] - nodes[E[:, 1]], axis=1).min())
    hmax = float(max(depth.max(), 0) + max(eta0, 0) + 1e-3)
    dt0 = float(st.get('dt') or st.get('courant', 1.0) * h_edge / math.sqrt(9.81 * hmax))
    k_per = max(1, math.ceil(period / dt0 - 1e-9))
    dt = period / k_per
    n_steps = k_per * n_out
    # ── friction, Coriolis, diffusion ────────────────────────────────────────
    man = np.broadcast_to(np.asarray(params.get('manning', 0.025), float), (nelem,))
    A = 0.5 * np.abs((nodes[tris[:, 1], 0] - nodes[tris[:, 0], 0]) * (nodes[tris[:, 2], 1] - nodes[tris[:, 0], 1])
                     - (nodes[tris[:, 1], 1] - nodes[tris[:, 0], 1]) * (nodes[tris[:, 2], 0] - nodes[tris[:, 0], 0]))
    wsum = np.bincount(tris.ravel(), np.repeat(A, 3), npoin)
    n_node = np.bincount(tris.ravel(), np.repeat(A * man, 3), npoin) / np.maximum(wsum, 1e-300)
    if np.ptp(man) > 0:
        notes.append('Manning por zonas: TELEMAC lo lee por nodo (media de los triángulos que lo rodean por área).')
    f = np.broadcast_to(np.asarray(params.get('coriolis_f', 0.0), float), (nelem,))
    f_mean = float(np.sum(f * A) / A.sum())
    if np.ptp(f) > 1e-3 * abs(f_mean) and abs(f_mean) > 0:
        notes.append(f'Coriolis constante en TELEMAC (f = {f_mean:.4g} 1/s, latitud media; el kernel la varía por '
                     f'celda: {f.min():.4g}…{f.max():.4g}).')
    nu = float(params.get('nu_t') or 0.0)
    if nu < 1e-6:
        notes.append('Viscosidad turbulenta: TELEMAC usa 1e-6 m²/s (mínimo; el kernel 0).')
        nu = 1e-6
    rho = float(params.get('rho') or 1025.0)
    h_dry = float(params.get('h_dry') or 0.01)
    # ── liquid boundaries file ───────────────────────────────────────────────
    cols, heads, units = [], ['T'], ['s']
    dt_liq = max(dt, t_end / LIQ_SAMPLES_MAX)
    t_s = None
    for lb in liquid:
        b = bnd[lb['sides'][0]]
        i = lb['number']
        if lb['kind'] in ('tide', 'level', 'river'):
            t_s, v = _signal_samples(b['signal'], t_end, dt_liq)
            heads.append(f'SL({i})' if lb['kind'] != 'river' else f'Q({i})')
            units.append('m' if lb['kind'] != 'river' else 'm3/s')
            cols.append(v)
    trac_vals = []
    for lb in liquid:
        b = bnd[lb['sides'][0]]
        cin = b.get('c_in')
        for s in range(ns):
            trac_vals.append(float(cin[s]) if cin is not None and s < len(cin) and cin[s] is not None else 0.0)
    files = {}
    if cols:
        lines = ['# CAE Viewer to TELEMAC-2D: liquid boundaries', ' '.join(heads), ' '.join(units)]
        for j, t in enumerate(t_s):
            lines.append(' '.join([_fmt(t)] + [_fmt(c[j]) for c in cols]))
        files['liq.txt'] = '\n'.join(lines) + '\n'
    # ── geometry ─────────────────────────────────────────────────────────────
    files['geo.slf'] = ('geometry', dict(title='CAE Viewer shallow-water study', variables=[
        ('BOTTOM', 'M'), ('BOTTOM FRICTION', '')], x=nodes[:, 0], y=nodes[:, 1], ikle=tris, ipobo=ipobo,
        frames=[(0.0, [-depth, n_node])]))
    files['geo.cli'] = '\n'.join(cli) + '\n'
    # ── steering ─────────────────────────────────────────────────────────────
    kw = {
        'GEOMETRY FILE': "'geo.slf'", 'BOUNDARY CONDITIONS FILE': "'geo.cli'", 'RESULTS FILE': "'res.slf'",
        'TIME STEP': _fmt(dt), 'NUMBER OF TIME STEPS': n_steps, 'GRAPHIC PRINTOUT PERIOD': k_per,
        'LISTING PRINTOUT PERIOD': k_per,
        'VARIABLES FOR GRAPHIC PRINTOUTS': "'" + ','.join(['U', 'V', 'H', 'S', 'B'] +
                                                          [f'T{s + 1}' for s in range(ns)]) + "'",
        'MASS-BALANCE': 'YES', 'INITIAL CONDITIONS': "'CONSTANT ELEVATION'", 'INITIAL ELEVATION': _fmt(eta0),
        'LAW OF BOTTOM FRICTION': 4, 'FRICTION COEFFICIENT': _fmt(float(np.mean(man))),
        'TURBULENCE MODEL': 1, 'VELOCITY DIFFUSIVITY': _fmt(nu),
        'TIDAL FLATS': 'YES', 'OPTION FOR THE TREATMENT OF TIDAL FLATS': 1, 'TREATMENT OF NEGATIVE DEPTHS': 2,
        'MASS-LUMPING ON H': '1.', 'CONTINUITY CORRECTION': 'YES', 'TREATMENT OF THE LINEAR SYSTEM': 2,
        'FREE SURFACE GRADIENT COMPATIBILITY': '0.9', 'SCHEME FOR ADVECTION OF VELOCITIES': 1,
        'SOLVER': 1, 'SOLVER ACCURACY': '1.E-8', 'MAXIMUM NUMBER OF ITERATIONS FOR SOLVER': 500,
        'IMPLICITATION FOR DEPTH': '0.6', 'IMPLICITATION FOR VELOCITY': '0.6',
        'WATER DENSITY': _fmt(rho),
    }
    if cols:
        kw['LIQUID BOUNDARIES FILE'] = "'liq.txt'"
    if liquid:
        kw['VELOCITY PROFILES'] = ';'.join('4' if lb['kind'] == 'river' else '1' for lb in liquid)
        # strong prescribed elevation (option 1, TELEMAC's default): Thompson (2) let the standing M2 wave of the hito
        # grow +6.4 % (+3.4 % at a quarter of the time step) against +0.2 % with option 1 and in the kernel
    if initial is not None:
        eta = np.asarray(initial['eta'], float)
        H = np.maximum(eta + depth, 0.0)
        arr = [np.asarray(initial.get('u', np.zeros(npoin)), float), np.asarray(initial.get('v', np.zeros(npoin)), float),
               H, H - depth]
        var = [('VELOCITY U', 'M/S'), ('VELOCITY V', 'M/S'), ('WATER DEPTH', 'M'), ('FREE SURFACE', 'M')]
        if ns:
            cc = np.broadcast_to(np.asarray(initial.get('c', np.zeros((ns, npoin))), float), (ns, npoin))
            arr += list(cc)
            var += [(f'TRACER{s + 1}', (tracers[s].get('unit') or 'mg/L')) for s in range(ns)]
        files['prev.slf'] = ('previous', dict(title='CAE Viewer initial state', variables=var, x=nodes[:, 0],
                                              y=nodes[:, 1], ikle=tris, ipobo=ipobo, frames=[(0.0, arr)]))
        kw.pop('INITIAL CONDITIONS')
        kw.pop('INITIAL ELEVATION')
        kw['PREVIOUS COMPUTATION FILE'] = "'prev.slf'"
        kw['INITIAL TIME SET TO ZERO'] = 'YES'
    if abs(f_mean) > 0:
        kw['CORIOLIS'] = 'YES'
        kw['CORIOLIS COEFFICIENT'] = _fmt(f_mean)
    if wind is not None:
        w0 = wind(0.0)
        if any(np.hypot(*np.subtract(wind(t), w0)) > 1e-9 for t in np.linspace(0, t_end, 25)):
            raise ModelError('TELEMAC: el contraste solo admite viento constante (sin serie temporal).')
        W = float(np.hypot(*w0))
        if W > 0:
            from app.design.services.fem.shallow_water import wind_drag
            kw.update({'WIND': 'YES', 'OPTION FOR WIND': 1, 'WIND VELOCITY ALONG X': _fmt(w0[0]),
                       'WIND VELOCITY ALONG Y': _fmt(w0[1]),
                       'COEFFICIENT OF WIND INFLUENCE FORMULA': 0,      # default 1 = Flather overrides it
                       'COEFFICIENT OF WIND INFLUENCE': _fmt(RHO_AIR / rho * wind_drag(W)),
                       'THRESHOLD DEPTH FOR WIND': _fmt(h_dry)})
    waq = None
    if ns:
        names = [(sp.get('name') or f'Tracer {s + 1}')[:16] for s, sp in enumerate(tracers)]
        kw.update({'NUMBER OF TRACERS': ns,
                   'NAMES OF TRACERS': ';'.join("'" + f'TRACER{s + 1}'.ljust(16) +
                                                (tracers[s].get('unit') or 'mg/L')[:16].ljust(16) + "'"
                                                for s in range(ns)),
                   'INITIAL VALUES OF TRACERS': ';'.join(_fmt(sp.get('c0') or 0.0) for sp in tracers),
                   'DIFFUSION OF TRACERS': 'YES',
                   'COEFFICIENT FOR DIFFUSION OF TRACERS': ';'.join(_fmt(max(float(sp.get('D') or 0.0), 0.0))
                                                                    for sp in tracers),
                   'OPTION FOR THE DIFFUSION OF TRACERS': 2,
                   'SCHEME FOR ADVECTION OF TRACERS': ';'.join(['14'] * ns)})
        if liquid:
            kw['PRESCRIBED TRACERS VALUES'] = ';'.join(_fmt(v) for v in trac_vals)
        lam = [float(sp.get('decay') or 0.0) for sp in tracers]
        if any(lam):
            kw['COUPLING WITH'] = "'WAQTEL'"
            kw['WATER QUALITY PROCESS'] = 17
            kw['WAQTEL STEERING FILE'] = "'waq.cas'"
            waq = ('/ CAE Viewer: first-order decay\n'
                   f"LAW OF TRACERS DEGRADATION = {';'.join('2' if x > 0 else '0' for x in lam)}\n"
                   f"COEFFICIENT 1 FOR LAW OF TRACERS DEGRADATION = {';'.join(_fmt(x * 3600.0) for x in lam)}\n")
        del names
    if outfalls:
        for o in outfalls:
            if not o.get('Q') or o['Q'] <= 0:
                raise ModelError(f'TELEMAC: el vertido «{o.get("label")}» necesita caudal > 0 (una fuente de masa sin '
                                 'agua no se representa).')
            if o.get('t_off') is not None:
                raise ModelError(f'TELEMAC: vertido «{o.get("label")}» con apagado (t_off): no soportado en el '
                                 'contraste.')
        kw['ABSCISSAE OF SOURCES'] = ';'.join(_fmt(o['xy'][0]) for o in outfalls)
        kw['ORDINATES OF SOURCES'] = ';'.join(_fmt(o['xy'][1]) for o in outfalls)
        kw['WATER DISCHARGE OF SOURCES'] = ';'.join(_fmt(o['Q']) for o in outfalls)
        if ns:
            kw['VALUES OF THE TRACERS AT THE SOURCES'] = ';'.join(
                _fmt((o.get('c') or [0.0] * ns)[s]) for o in outfalls for s in range(ns))
        notes.append('Vertido en el nodo más cercano (TELEMAC) frente a la celda que lo contiene (kernel).')
    kw.update(st.get('keywords') or {})            # tests / experiments only (the API does not pass them)
    lines = ['/ CAE Viewer to TELEMAC-2D (shallow-water contrast)']
    for k, v in kw.items():
        lines += steering_lines(k, v)
    files['t2d.cas'] = '\n'.join(lines) + '\n'
    if waq:
        files['waq.cas'] = waq
    return {'files': files, 'dt': dt, 'n_steps': n_steps, 'period_steps': k_per, 'output_period': period,
            'liquid': [{k: v for k, v in lb.items() if k != 'nodes'} | {'n_nodes': len(lb['nodes']), 'first': int(lb['nodes'][0]),
                                                                     'last': int(lb['nodes'][-1])} for lb in liquid],
            'notes': notes, 'n_boundary_nodes': len(rank), 'n_contours': len(contours), 'tris': tris,
            'h_edge_min': h_edge, 'ns': ns}


def write(model: dict, work: str):
    import os
    os.makedirs(work, exist_ok=True)
    for name, data in model['files'].items():
        p = os.path.join(work, name)
        if isinstance(data, tuple):
            selafin.write(p, **data[1])
        elif isinstance(data, bytes):
            open(p, 'wb').write(data)
        else:
            open(p, 'w', encoding='ascii', newline='\n').write(data)
