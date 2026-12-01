"""D-Flow FM (Delft3D FM Suite) case of a 2-D shallow-water study (FASE 10.8), DB-free.

The study's 2-D mesh (same nodes and triangles) becomes the D-Flow FM network: ``net.nc`` (classic NetCDF, the
``NetNode`` / ``NetLink`` / ``NetElemNode`` layout D-Flow FM writes itself) with the bed at the nodes (``NetNode_z`` =
−depth, BedlevType 6: cell bed = mean of its three nodes = the kernel's cell bed, so volumes and depths agree; links
take the higher of their two cells). The mesh must be orthogonal for D-Flow FM (``orthogonality``: two right triangles
sharing a circumcentre, or obtuse ones whose centre is clipped into the cell, are refused above |cos φ| 0.5).
D-Flow FM is a staggered finite-volume code (water level at the triangle circumcentres, normal velocity at the edges,
semi-implicit θ scheme) — the kernel is a collocated Godunov finite-volume code on the same triangles, so both have
one water level per triangle: the contrast maps each code's cell values to the nodes in the same way (area-weighted
average, η over wet cells only, as ``sw_run``).

Boundaries: one polyline (``.pli``) per connected piece of each liquid side of the study (tide / level → water-level
boundary, river → discharge boundary split between the pieces ∝ Σ L H₀^{5/3}, free → Neumann water level). D-Flow FM
opens a boundary edge when the probe segment from its cell's circumcentre outward across the edge crosses the
polyline (``selectelset``): the polylines run through the side's nodes shifted outward by a quarter of the adjacent
edge length, so they cut the probes of the side's edges and never those of the walls that continue it. Forcing =
time series sampled from the kernel's own signals (``.bc``, linear in time) at the first support point (D-Flow FM
extends it along the polyline). Tracers (passive: no density coupling, as the kernel's 2-D tracers) =
``tracerbnd<name>`` on every liquid piece (``c_in``, default 0 = clean water), initial value by an ``initialtracer``
block, first-order decay by ``tracerDecayTime`` = 1/λ (D-Flow FM: implicit Euler c / (1 + Δt/T)). Outfalls =
``[SourceSink]`` at the outfall point (discharge, ``tracer<name>Delta`` = the concentration). Wind = uniform
magnitude / direction (``uniMagDir``), C_d constant = the kernel's Wu (1982) value at that speed, ρ_air as the kernel.
Coriolis: one latitude (``AngLat`` from the area-mean f, note). Manning: uniform coefficient = the area mean (zones →
note).
"""
from __future__ import annotations

import io
import math

import numpy as np

from app.design.services.telemac.case import boundary_contours, ccw

RHO_AIR = 1.225                     # as shallow_water.RHO_AIR
REF_DATE = '20000101'
BC_SAMPLES_MAX = 5000
BC_DT_MAX = 60.0                    # s between boundary samples (linear interpolation in time)
POLY_OFFSET = 0.25                  # outward shift of the boundary polylines, in adjacent edge lengths
LIQUID = ('tide', 'level', 'river', 'free')


DT_MAX_DEFAULT = 60.0     # s: with the θ scheme only the advective CFL limits Δt (M2 wave: +0.69 % at Δt 710 s, +0.17 % at 72 s)
# Cell bed = mean of its net nodes (setbobs, BEDLEV_TYPE_WATERLEVEL6) = the kernel's cell bed → same volumes and
# depths. Type 3 (velocity points at the node mean, cells = MIN of their links) put the tidal-flat case 7 % deeper
# (volume +5.1e-2, gained +3.6 %; type 6: −3.2e-4 / −0.06 %); Manning channel S 1e-3: +0.054 % → −0.002 %.
BEDLEV_TYPE = 6
COSPHI_MAX = 0.5          # D-Flow FM's default Cosphiutrsh (cosphiunetcheck: «network is not orthogonal»)


class ModelError(ValueError):
    pass


def _f(v) -> str:
    return f'{float(v):.12g}'


# ── network file ─────────────────────────────────────────────────────────────

def net_bytes(nodes, tris, z) -> bytes:
    """Classic NetCDF network (NetNode_x/y/z, NetLink, NetLinkType 2, NetElemNode, BndLink), 1-based."""
    from scipy.io import netcdf_file
    nodes = np.asarray(nodes, float)
    tris = np.asarray(tris, np.int64)
    E = np.concatenate([tris[:, [0, 1]], tris[:, [1, 2]], tris[:, [2, 0]]])
    key = np.sort(E, 1)
    uniq, inv, cnt = np.unique(key, axis=0, return_inverse=True, return_counts=True)
    bnd_links = np.flatnonzero(cnt == 1)
    buf = io.BytesIO()
    f = netcdf_file(buf, 'w', version=2)
    f.institution = 'CAE Viewer'
    f.source = 'CAE Viewer shallow-water study'
    f.Conventions = 'CF-1.5:Deltares-0.1'
    f.createDimension('nNetNode', len(nodes))
    f.createDimension('nNetLink', len(uniq))
    f.createDimension('nNetLinkPts', 2)
    f.createDimension('nBndLink', max(len(bnd_links), 1))
    f.createDimension('nNetElem', len(tris))
    f.createDimension('nNetElemMaxNode', 3)
    pcs = f.createVariable('projected_coordinate_system', 'i4', ())
    pcs.name = 'Unknown projected'
    pcs.epsg = np.int32(0)
    pcs.grid_mapping_name = 'Unknown projected'
    for nm, col, sn in (('NetNode_x', 0, 'projection_x_coordinate'), ('NetNode_y', 1, 'projection_y_coordinate')):
        v = f.createVariable(nm, 'f8', ('nNetNode',))
        v.units = 'm'
        v.standard_name = sn
        v.long_name = f'{"x" if col == 0 else "y"}-coordinate of net nodes'
        v.grid_mapping = 'projected_coordinate_system'
        v[:] = nodes[:, col]
    v = f.createVariable('NetNode_z', 'f8', ('nNetNode',))
    v.units = 'm'
    v.positive = 'up'
    v.standard_name = 'sea_floor_depth'
    v.long_name = "Bottom level at net nodes (flow element's corners)"
    v.coordinates = 'NetNode_x NetNode_y'
    v.grid_mapping = 'projected_coordinate_system'
    v[:] = np.asarray(z, float)
    v = f.createVariable('NetLink', 'i4', ('nNetLink', 'nNetLinkPts'))
    v.standard_name = 'netlink'
    v.long_name = 'link between two netnodes'
    v[:] = (uniq + 1).astype(np.int32)
    v = f.createVariable('NetLinkType', 'i4', ('nNetLink',))
    v.long_name = 'type of netlink'
    v.valid_range = np.array([0, 2], np.int32)
    v.flag_values = np.array([0, 1, 2], np.int32)
    v.flag_meanings = 'closed_link_between_2D_nodes link_between_1D_nodes link_between_2D_nodes'
    v[:] = np.full(len(uniq), 2, np.int32)
    v = f.createVariable('NetElemNode', 'i4', ('nNetElem', 'nNetElemMaxNode'))
    v.long_name = 'Mapping from net cell to net nodes.'
    v[:] = (tris + 1).astype(np.int32)
    v = f.createVariable('BndLink', 'i4', ('nBndLink',))
    v.long_name = 'Netlinks that compose the net boundary.'
    v[:] = (bnd_links + 1).astype(np.int32) if len(bnd_links) else np.zeros(1, np.int32)
    f.flush()
    data = buf.getvalue()
    f.close()
    return data


# ── boundaries ───────────────────────────────────────────────────────────────

def side_chains(nodes, tris, boundary: dict) -> dict:
    """{side id: [chains]}: each chain = the side's boundary nodes in contour order (domain on the left)."""
    contours, edge_id = boundary_contours(nodes, tris, boundary)
    nxt = {}
    for c in contours:
        n = len(c)
        for i, a in enumerate(c):
            b = c[(i + 1) % n]
            bid = edge_id[(a, b)]
            if bid is not None:
                nxt.setdefault(bid, {})[a] = b
    out = {}
    for bid, m in nxt.items():
        starts = [a for a in m if a not in set(m.values())]
        chains, used = [], set()
        for s in sorted(starts) or [min(m)]:
            ch, k = [s], s
            while k in m and m[k] not in used and m[k] != s:
                used.add(k)
                k = m[k]
                ch.append(k)
            if len(ch) > 1:
                chains.append(ch)
        if not starts:                               # a whole closed contour (an island fully open: rare)
            chains[-1].append(chains[-1][0])
        out[bid] = chains
    return out


def offset_polyline(nodes, chain) -> np.ndarray:
    """The chain's nodes shifted outward (to the right of the contour direction) by POLY_OFFSET × adjacent edge."""
    P = nodes[chain]
    d = np.diff(P, axis=0)
    L = np.linalg.norm(d, axis=1)
    nrm = np.column_stack([d[:, 1], -d[:, 0]]) / L[:, None]      # right of a → b = outward
    out = []
    for j in range(len(P)):
        ns, ls = [], []
        if j > 0:
            ns.append(nrm[j - 1])
            ls.append(L[j - 1])
        if j < len(d):
            ns.append(nrm[j])
            ls.append(L[j])
        n = np.sum(ns, axis=0)
        n /= max(np.linalg.norm(n), 1e-300)
        out.append(P[j] + POLY_OFFSET * min(ls) * n)
    return np.array(out)


def pli_text(name: str, pts) -> str:
    lines = [name, f'    {len(pts)}    2']
    lines += [f'{_f(x)}  {_f(y)}  {name}_{j + 1:04d}' for j, (x, y) in enumerate(pts)]
    return '\n'.join(lines) + '\n'


def _samples(sig, t_end: float):
    # past TStop: D-Flow FM asks the EC module for the forcing one step after the end («Error found in EC-module»)
    t_span = t_end + max(0.05 * t_end, 3600.0)
    n = int(min(max(math.ceil(t_span / BC_DT_MAX), 2), BC_SAMPLES_MAX))
    t = np.linspace(0.0, t_span, n + 1)
    return t, np.array([float(sig(x)) for x in t])


def bc_block(point: str, quantity: str, unit: str, t=None, v=None, constant=None) -> str:
    if constant is not None:
        return (f'[Forcing]\nname = {point}\nfunction = constant\nquantity = {quantity}\nunit = {unit}\n'
                f'{_f(constant)}\n')
    head = (f'[Forcing]\nname = {point}\nfunction = timeseries\ntimeInterpolation = linear\nquantity = time\n'
            f'unit = seconds since {REF_DATE[:4]}-{REF_DATE[4:6]}-{REF_DATE[6:]} 00:00:00\nquantity = {quantity}\n'
            f'unit = {unit}\n')
    return head + ''.join(f'{_f(a)}  {_f(b)}\n' for a, b in zip(t, v))


def _xyz(nodes, v) -> str:
    v = np.broadcast_to(np.asarray(v, float), (len(nodes),))
    return ''.join(f'{_f(x)}  {_f(y)}  {_f(z)}\n' for (x, y), z in zip(nodes, v))


def cell_centres(nodes, tris) -> np.ndarray:
    """D-Flow FM's flow-node position of each triangle (``GETCIRCUMCENTER``): the circumcentre, moved onto the
    triangle boundary along centroid → circumcentre when it lies outside (obtuse triangles)."""
    P = np.asarray(nodes, float)[:, :2]
    a, b, c = P[tris[:, 0]], P[tris[:, 1]], P[tris[:, 2]]
    d = 2 * (a[:, 0] * (b[:, 1] - c[:, 1]) + b[:, 0] * (c[:, 1] - a[:, 1]) + c[:, 0] * (a[:, 1] - b[:, 1]))
    na, nb, nc = (a ** 2).sum(1), (b ** 2).sum(1), (c ** 2).sum(1)
    cc = np.column_stack([(na * (b[:, 1] - c[:, 1]) + nb * (c[:, 1] - a[:, 1]) + nc * (a[:, 1] - b[:, 1])) / d,
                          (na * (c[:, 0] - b[:, 0]) + nb * (a[:, 0] - c[:, 0]) + nc * (b[:, 0] - a[:, 0])) / d])
    g = (a + b + c) / 3.0
    # barycentric coordinates of the circumcentre; outside → largest t in [0, 1] with g + t (cc − g) inside
    V = [a, b, c]
    t = np.ones(len(tris))
    for k in range(3):
        p, q, r = V[k], V[(k + 1) % 3], V[(k + 2) % 3]
        n = np.column_stack([q[:, 1] - p[:, 1], p[:, 0] - q[:, 0]])          # edge normal (side of r: inside)
        s_r = ((r - p) * n).sum(1)
        f_g = ((g - p) * n).sum(1) / s_r                                     # > 0 inside
        f_c = ((cc - p) * n).sum(1) / s_r
        out = f_c < 0
        t[out] = np.minimum(t[out], f_g[out] / (f_g[out] - f_c[out]))
    return g + t[:, None] * (cc - g)


def orthogonality(nodes, tris) -> dict:
    """|cos φ| between each interior edge and the link joining its two cells' D-Flow FM centres (``cosphiunet``):
    0 = orthogonal; D-Flow FM refuses the network above ``Cosphiutrsh`` (0.5) and loses accuracy well before."""
    P = np.asarray(nodes, float)[:, :2]
    tris = np.asarray(tris, np.int64)
    xz = cell_centres(P, tris)
    E = np.sort(np.concatenate([tris[:, [0, 1]], tris[:, [1, 2]], tris[:, [2, 0]]]), axis=1)
    cell = np.tile(np.arange(len(tris)), 3)
    order = np.lexsort((E[:, 1], E[:, 0]))
    E, cell = E[order], cell[order]
    same = (E[1:] == E[:-1]).all(1)
    i = np.where(same)[0]
    e, c1, c2 = E[i], cell[i], cell[i + 1]
    fl = xz[c2] - xz[c1]
    nl = P[e[:, 1]] - P[e[:, 0]]
    lf = np.linalg.norm(fl, axis=1)
    cs = np.abs((fl * nl).sum(1)) / np.maximum(lf * np.linalg.norm(nl, axis=1), 1e-300)
    cs[lf < 1e-9 * np.linalg.norm(nl, axis=1)] = 1.0                         # coincident centres (right triangles)
    return {'max_cos': float(cs.max()) if len(cs) else 0.0, 'n_over_0_1': int((cs > 0.1).sum()),
            'n_over_0_5': int((cs > 0.5).sum()), 'n_links': int(len(cs)), 'cos': cs}


def tracer_name(s: int) -> str:
    return f'c{s + 1}'


# ── the case ─────────────────────────────────────────────────────────────────

def build(nodes, tris, depth, boundary: dict, bnd: dict, params: dict, *, t_end: float, n_out: int, eta0: float,
          wind=None, tracers=None, outfalls=None, settings: dict | None = None, initial: dict | None = None) -> dict:
    """``bnd`` {id: {kind, signal, label, c_in}} as ``sw_run.boundary_setup``; ``params`` {manning (scalar | per
    triangle), coriolis_f (scalar | per triangle), nu_t, h_dry, rho, g}; ``outfalls`` [{xy, Q, c, t_off, label}];
    ``settings`` {dt_max, cfl, keywords {section: {key: value}} (tests)}; ``initial`` (tests / hito) {eta, u, v, c [ns]}
    nodal arrays → sample files interpolated by triangulation (``IniFieldFile``) → {files, liquid, notes, …}."""
    from app.design.services.fem.shallow_water import OMEGA, wind_drag
    st = dict(settings or {})
    nodes = np.asarray(nodes, float)[:, :2]
    tris = ccw(nodes, tris)
    depth = np.asarray(depth, float)
    nelem = len(tris)
    tracers = tracers or []
    ns = len(tracers)
    notes = []
    if not t_end > 0:
        raise ModelError('D-Flow FM: la duración debe ser > 0.')
    period = t_end / n_out
    A = 0.5 * np.abs((nodes[tris[:, 1], 0] - nodes[tris[:, 0], 0]) * (nodes[tris[:, 2], 1] - nodes[tris[:, 0], 1])
                     - (nodes[tris[:, 1], 1] - nodes[tris[:, 0], 1]) * (nodes[tris[:, 2], 0] - nodes[tris[:, 0], 0]))
    ortho = orthogonality(nodes, tris)
    if ortho['max_cos'] > COSPHI_MAX:
        raise ModelError(f'D-Flow FM: la malla no es ortogonal (|cos φ| máx {ortho["max_cos"]:.2f} > {COSPHI_MAX} en '
                         f'{ortho["n_over_0_5"]} aristas: triángulos rectos u obtusos cuyos circuncentros coinciden o '
                         'caen fuera de la celda). Regenera la malla del dominio con triángulos más regulares.')
    if ortho['n_over_0_1']:
        notes.append(f'Ortogonalidad: {ortho["n_over_0_1"]} de {ortho["n_links"]} aristas con |cos φ| > 0.1 (máx '
                     f'{ortho["max_cos"]:.2f}, triángulos obtusos): D-Flow FM pierde precisión local ahí; el kernel '
                     '(volúmenes centrados en la celda) no lo necesita.')
    files = {'net.nc': net_bytes(nodes, tris, -depth)}
    ext = ['[General]', 'fileVersion = 3.00', 'fileType = extForce', '']
    bc = ['[General]', 'fileVersion = 1.01', 'fileType = boundConds', '']
    rho = float(params.get('rho') or 1025.0)
    h_dry = float(params.get('h_dry') or 0.01)
    # ── liquid boundaries ────────────────────────────────────────────────────
    chains = side_chains(nodes, tris, boundary)
    liquid = []
    for bid in sorted(chains):
        b = bnd.get(bid) or {}
        kind = b.get('kind', 'wall')
        if kind not in LIQUID:
            continue
        pieces = chains[bid]
        w = []
        for ch in pieces:
            P = nodes[ch]
            L = np.linalg.norm(np.diff(P, axis=0), axis=1)
            Hm = np.maximum(eta0 + 0.5 * (depth[ch[:-1]] + depth[ch[1:]]), 0.0)
            w.append(float(np.sum(L * Hm ** (5.0 / 3.0))))
        wsum = sum(w) or 1.0
        if kind == 'river' and len(pieces) > 1:
            notes.append(f'Río «{b.get("label")}» en {len(pieces)} tramos: D-Flow FM reparte el caudal por tramo '
                         '(∝ Σ L H₀^5/3, el kernel lo reparte por celda en cada paso).')
        for j, ch in enumerate(pieces):
            name = f'{bid}_{j + 1}'.replace(' ', '_')
            pts = offset_polyline(nodes, ch)
            files[f'{name}.pli'] = pli_text(name, pts)
            p1 = f'{name}_0001'
            if kind in ('tide', 'level'):
                q, unit = 'waterlevelbnd', 'm'
                t, v = _samples(b['signal'], t_end)
                bc.append(bc_block(p1, q, unit, t, v))
            elif kind == 'river':
                q, unit = 'dischargebnd', 'm3/s'
                t, v = _samples(b['signal'], t_end)
                bc.append(bc_block(p1, q, unit, t, v * (w[j] / wsum)))
            else:
                q = 'neumannbnd'
                bc.append(bc_block(p1, q, '-', constant=0.0))
            ext += ['[Boundary]', f'quantity = {q}', f'locationFile = {name}.pli', 'forcingFile = bnd.bc', '']
            liquid.append({'side': bid, 'piece': j + 1, 'name': name, 'kind': kind, 'label': b.get('label'),
                           'n_edges': len(ch) - 1, 'quantity': q, 'share': w[j] / wsum})
    # ── tracers ──────────────────────────────────────────────────────────────
    if ns:
        Ds = {round(float(sp.get('D') or 0.0), 12) for sp in tracers}
        if len(Ds) > 1:
            raise ModelError('D-Flow FM usa una sola difusividad horizontal (Dicouv) para todos los trazadores: '
                             'las especies del estudio tienen D distintas.')
    D = float(next(iter(Ds))) if ns else 0.0
    lam = [float(sp.get('decay') or 0.0) for sp in tracers]
    free_no_c = False
    for s in range(ns):
        nm = tracer_name(s)
        decay = [f'tracerDecayTime = {_f(1.0 / lam[s])}'] if lam[s] > 0 else []
        for lb in liquid:
            b = bnd[lb['side']]
            cin = b.get('c_in')
            if lb['kind'] == 'free' and cin is None:
                free_no_c = True
                continue
            val = float(cin[s]) if cin is not None and s < len(cin) and cin[s] is not None else 0.0
            bc.append(bc_block(f'{lb["name"]}_0001', f'tracerbnd{nm}', tracers[s].get('unit') or '-',
                               constant=val))
            ext += ['[Boundary]', f'quantity = tracerbnd{nm}', f'locationFile = {lb["name"]}.pli',
                    'forcingFile = bnd.bc'] + decay + ['']
    if free_no_c:
        notes.append('Contorno libre sin concentración de entrada: el kernel usa gradiente nulo; D-Flow FM no tiene '
                     'condición de trazador en ese contorno (entra sin trazador).')
    if ns:
        lo, hi = nodes.min(0), nodes.max(0)
        pad = 0.01 * float(np.ptp(nodes, axis=0).max()) + 1.0
        files['domain.pol'] = ('domain\n    4    2\n' + ''.join(
            f'{_f(x)}  {_f(y)}\n' for x, y in ((lo[0] - pad, lo[1] - pad), (hi[0] + pad, lo[1] - pad),
                                                 (hi[0] + pad, hi[1] + pad), (lo[0] - pad, hi[1] + pad))))
        ini_c = (initial or {}).get('c')
        for s in range(ns):
            nm = tracer_name(s)
            if ini_c is not None:
                files[f'ini_{nm}.xyz'] = _xyz(nodes, ini_c[s])
                ext += ['[Spatial]', f'quantity = initialtracer{nm}', f'dataFile = ini_{nm}.xyz',
                        'dataFileType = sample', 'interpolationMethod = triangulation', 'operand = override']
            else:
                ext += ['[Spatial]', f'quantity = initialtracer{nm}', 'targetMaskFile = domain.pol',
                        'interpolationMethod = constant', 'operand = override',
                        f'dataValue = {_f(tracers[s].get("c0") or 0.0)}']
            if lam[s] > 0:
                ext.append(f'tracerDecayTime = {_f(1.0 / lam[s])}')
            ext.append('')
        if any(lam):
            notes.append('Decaimiento en D-Flow FM: Euler implícito c/(1 + Δt/T) con T = 1/λ (el kernel lo integra '
                         'exacto en cada paso).')
    # ── outfalls ─────────────────────────────────────────────────────────────
    for i, o in enumerate(outfalls or []):
        if not o.get('Q') or o['Q'] <= 0:
            raise ModelError(f'D-Flow FM: el vertido «{o.get("label")}» necesita caudal > 0.')
        if o.get('t_off') is not None:
            raise ModelError(f'D-Flow FM: vertido «{o.get("label")}» con apagado (t_off): no soportado en el '
                             'contraste.')
        name = f'src{i + 1}'
        files[f'{name}.pli'] = f'{name}\n    1    2\n{_f(o["xy"][0])}  {_f(o["xy"][1])}\n'
        ext += ['[SourceSink]', f'id = {name}', f'locationFile = {name}.pli', f'discharge = {_f(o["Q"])}']
        cc = list(o.get('c') or [0.0] * ns)
        for s in range(ns):
            ext.append(f'tracer{tracer_name(s)}Delta = {_f(cc[s] if s < len(cc) else 0.0)}')
        ext += list(o.get('ext') or [])                         # 3-D: zSource, salinityDelta, temperatureDelta
        ext.append('')
    if outfalls:
        notes.append('Vertidos: D-Flow FM los pone en la celda que contiene el punto, como el kernel.')
    # ── wind ─────────────────────────────────────────────────────────────────
    cd = None
    if wind is not None:
        w0 = np.asarray(wind(0.0), float)
        if any(np.hypot(*(np.asarray(wind(t), float) - w0)) > 1e-9 for t in np.linspace(0, t_end, 25)):
            raise ModelError('D-Flow FM: el contraste solo admite viento constante (sin serie temporal).')
        W = float(np.hypot(*w0))
        if W > 0:
            direc = (math.degrees(math.atan2(-w0[0], -w0[1])) + 360.0) % 360.0      # nautical: where it comes from
            tmin = t_end / 60.0 + 1.0
            files['wind.wnd'] = f'0  {_f(W)}  {_f(direc)}\n{_f(tmin)}  {_f(W)}  {_f(direc)}\n'
            ext += ['[Meteo]', 'quantity = windxy', 'forcingFile = wind.wnd', 'forcingFileType = uniMagDir',
                    'interpolationMethod = linearSpaceTime', 'operand = override', '']
            cd = wind_drag(W)
    # ── friction, Coriolis ───────────────────────────────────────────────────
    man = np.broadcast_to(np.asarray(params.get('manning', 0.025), float), (nelem,))
    n_mean = float(np.sum(man * A) / A.sum())
    if np.ptp(man) > 1e-12:
        notes.append(f'Manning por zonas ({man.min():.4g}…{man.max():.4g}): D-Flow FM con n uniforme = media por '
                     f'área ({n_mean:.4g}).')
    f = np.broadcast_to(np.asarray(params.get('coriolis_f', 0.0), float), (nelem,))
    f_mean = float(np.sum(f * A) / A.sum())
    anglat = math.degrees(math.asin(max(-1.0, min(1.0, f_mean / (2 * OMEGA))))) if abs(f_mean) > 0 else 0.0
    if abs(f_mean) > 0 and np.ptp(f) > 1e-3 * abs(f_mean):
        notes.append(f'Coriolis con una latitud en D-Flow FM ({anglat:.4f}°, f media; el kernel la varía por celda).')
    # ── time ─────────────────────────────────────────────────────────────────
    E = np.concatenate([tris[:, [0, 1]], tris[:, [1, 2]], tris[:, [2, 0]]])
    h_edge = float(np.linalg.norm(nodes[E[:, 0]] - nodes[E[:, 1]], axis=1).min())
    dt_max = float(st.get('dt_max') or min(period, DT_MAX_DEFAULT))
    k_user = max(1, math.ceil(period / min(dt_max, period) - 1e-9))
    dt_user = period / k_user
    g = float(params.get('g') or 9.80665)
    # ── MDU ──────────────────────────────────────────────────────────────────
    mdu = {
        'General': {'Program': 'D-Flow FM', 'fileVersion': '1.09', 'fileType': 'modelDef', 'AutoStart': 0,
                    'PathsRelativeToParent': 0},
        'geometry': {'NetFile': 'net.nc', 'BedlevType': BEDLEV_TYPE, 'WaterLevIni': _f(eta0), 'AngLat': _f(anglat),
                     'AngLon': 0, 'Kmx': 0, 'Conveyance2D': -1, 'RenumberFlowNodes': 0, 'UseCaching': 0,
                     'OpenBoundaryTolerance': 3},
        'numerics': {'CFLMax': _f(st.get('cfl') or 0.7), 'AdvecType': 33, 'TimeStepType': 2, 'Teta0': '0.55',
                     'Limtypmom': 4, 'Limtypsa': 4, 'Icgsolver': 4, 'Izbndpos': 1, 'Epshu': _f(h_dry),
                     'Tlfsmo': 0},
        'physics': {'UnifFrictCoef': _f(n_mean), 'UnifFrictType': 1, 'Vicouv': _f(float(params.get('nu_t') or 0.0)),
                    'Dicouv': _f(D), 'Smagorinsky': 0, 'Elder': 0, 'Irov': 0, 'Rhomean': _f(rho), 'Ag': _f(g),
                    'Idensform': 0, 'Salinity': 0, 'Temperature': 0, 'TidalForcing': 0},
        'wind': ({'ICdtyp': 1, 'Cdbreakpoints': _f(cd), 'Windspeedbreakpoints': '0', 'Rhoair': _f(RHO_AIR),
                  'PavBnd': 0, 'PavIni': 0} if cd is not None else {'ICdtyp': 1, 'Cdbreakpoints': '0.0'}),
        'time': {'RefDate': REF_DATE, 'Tunit': 'S', 'TStart': 0, 'TStop': _f(t_end), 'DtUser': _f(dt_user),
                 'DtMax': _f(min(dt_max, dt_user)), 'DtInit': _f(min(1.0, dt_user)), 'AutoTimestep': 1},
        'restart': {'RestartFile': ''},
        'external forcing': {'ExtForceFile': '', 'ExtForceFileNew': 'fm.ext'},
        'output': {'OutputDir': 'output', 'MapFile': 'fm_map.nc', 'MapFormat': 4, 'NcFormat': 4,
                   'MapInterval': _f(period), 'HisFile': 'fm_his.nc', 'HisInterval': _f(period),
                   'Wrihis_balance': 1, 'RstInterval': 0, 'StatsInterval': 0, 'TimingsInterval': 0,
                   'WaqInterval': 0, 'ClassMapInterval': 0},
    }
    if initial:
        ini = ['[General]', 'fileVersion = 2.00', 'fileType = iniField', '']
        for key, q in (('eta', 'waterlevel'), ('u', 'initialvelocityx'), ('v', 'initialvelocityy')):
            if initial.get(key) is not None:
                files[f'ini_{key}.xyz'] = _xyz(nodes, initial[key])
                ini += ['[Initial]', f'quantity = {q}', f'dataFile = ini_{key}.xyz', 'dataFileType = sample',
                        'interpolationMethod = triangulation', 'operand = O', '']
        files['fm_ini.ini'] = '\n'.join(ini) + '\n'
        mdu['geometry']['IniFieldFile'] = 'fm_ini.ini'
    n_bnd_edges = sum(lb['n_edges'] for lb in liquid)
    model = {'files': files, 'liquid': liquid, 'notes': notes, 'ns': ns, 'tris': tris, 'output_period': period,
             'dt_user': dt_user, 'dt_max': float(min(dt_max, dt_user)), 'h_edge_min': h_edge,
             'n_bnd_edges': n_bnd_edges, 'tracer_names': [tracer_name(s) for s in range(ns)], 'anglat': anglat,
             'manning_mean': n_mean, 'wind_cd': cd, 'orthogonality': {k: v for k, v in ortho.items() if k != 'cos'},
             'mdu': mdu, 'ext': ext, 'bc': bc, 'keywords': st.get('keywords') or {}}
    if not st.get('defer_render'):
        render(model)
    return model


def render(model: dict):
    """MDU / ext / bc structures → ``files`` (``keywords`` of the settings last: tests / experiments only)."""
    mdu = model['mdu']
    for sec, kv in (model.get('keywords') or {}).items():
        mdu.setdefault(sec, {}).update(kv)
    lines = ['# CAE Viewer to D-Flow FM (shallow-water contrast)']
    for sec, kv in mdu.items():
        lines.append(f'[{sec}]')
        lines += [f'{k:<26} = {v}' for k, v in kv.items()]
        lines.append('')
    model['files']['fm.mdu'] = '\n'.join(lines)
    model['files']['fm.ext'] = '\n'.join(model['ext']) + '\n'
    model['files']['bnd.bc'] = '\n'.join(model['bc']) + '\n'


def write(model: dict, work: str):
    import os
    os.makedirs(work, exist_ok=True)
    for name, data in model['files'].items():
        p = os.path.join(work, name)
        if isinstance(data, bytes):
            open(p, 'wb').write(data)
        else:
            open(p, 'w', encoding='ascii', newline='\n').write(data)
