"""Hito FASE 10.8 (MODFLOW 6) — groundwater contrast of the Darcy module (FASE 10.6) with MODFLOW 6 from the queue.

1. Adapter without DB (mf6 local or Docker image caeviewer-mf6): the study box → DIS grid, heads at the faces through
   half-cell GHB conductances, wells / recharge as WEL, leakage as series GHB:
   a. steady flow between two head faces through three K zones in series + recharge: both vs the exact 1-D solution
      and against each other, at two grid sizes (they converge to the same field);
   b. leaky top face (series GHB) + head face: kernel = MODFLOW;
   c. point well between two head faces (steady): far field equal, near-well cells excluded;
   d. Theis: fully penetrating well in a one-layer slab (transient, geometric steps) — drawdown at 30 / 60 / 120 m vs
      W(u) for both codes (BE in both).
2. Server (app in process + worker): Darcy graph study (aquifer 1000 × 50 × 50 m, heads at both ends, recharge,
   pumping well) → «Contrastar con MODFLOW 6» (POST /solver/<run>/modflow → job mf6.solve) → contrast + field dh in the
   run; a structural run → 422.

    python validate_modflow.py [--no-server] [--keep]
"""
from __future__ import annotations

import argparse
import logging
import shutil
import sys
import tempfile
import time

import numpy as np

OK = True


def check(cond, msg):
    global OK
    OK &= bool(cond)
    print(f'   {"✓" if cond else "✗"} {msg}')


def inline(m, **kw):
    s = {'mesh_source': 'inline', 'nodes': m.nodes.tolist(), 'elements': m.elements.tolist(),
         'face_sets': {k: np.asarray(v).tolist() for k, v in m.face_sets.items()}, 'tier': 2, 'physics': ['darcy']}
    s.update(kw)
    return s


class _KH:
    pass


def contrast(spec, settings=None, keep=False):
    """(kernel heads at nodes, mf6 result dict, mesh, model) for a spec."""
    from app.design.services.fem.kernel import FEMKernel
    from app.design.services.mf6 import model as mm, service as svc
    k = FEMKernel()
    res = k.solve_sync(spec)
    mesh, _ = k._build_mesh(spec)
    h = np.asarray(res['extra_fields']['h'])
    ser = res.get('time_series')
    kh = ((ser['times'], list(ser['fields']['h'])) if ser else (None, [h]))
    model = mm.build(mesh, spec, settings)
    work = tempfile.mkdtemp(prefix='mf6h_')
    try:
        info = svc.run_mf6(model, work)
        info['discrepancy'] = mm.read_budget_discrepancy(info['lst'])
        heads = mm.read_heads(info['hds'], model['grid'])
    finally:
        if not keep:
            shutil.rmtree(work, ignore_errors=True)
    out = svc.build_result(mesh, model, heads, kh, spec, info)
    return h, out, mesh, model, heads, res


def local(keep):
    from scipy.special import exp1
    from app.design.services.fem.mesh import FEMMesh
    from app.design.services.mf6 import model as mm
    print('1. Adaptador: caja del estudio → rejilla DIS de MODFLOW 6, contraste con el kernel')
    # a. three zones in series (exact: piecewise linear), recharge on a uniform aquifer (exact: parabola)
    K1, K2, R, Lx, bz = 1e-4, 1e-5, 2e-8, 300.0, 10.0
    for nx in (30, 60):
        m = FEMMesh.generate_grid(np.linspace(0, Lx, nx + 1), np.linspace(0, 20, 3), np.linspace(0, bz, 3), order=2)
        spec = inline(m, material={'type': 'porous_medium', 'K': K1,
                                   'K_zones': [{'box': [[100, 0, 0], [200, 20, 10]], 'K': K2}]},
                      bcs=[{'face_set': 'x0', 'hydraulic_head': 20.0}, {'face_set': 'x1', 'hydraulic_head': 10.0}])
        h, out, mesh, model, heads, _ = contrast(spec, keep=keep)
        q = 10.0 / (100 / K1 + 100 / K2 + 100 / K1)

        def exact(x):
            return np.where(x <= 100, 20 - q * x / K1, np.where(x <= 200, 20 - q * 100 / K1 - q * (x - 100) / K2,
                                                                 10 + q * (Lx - x) / K1))
        C = model['grid'].centres()
        e_k = float(np.abs(h - exact(mesh.nodes[:, 0])).max() / 10.0)
        e_m = float(np.abs(heads[-1][1].reshape(-1) - exact(C[:, 0])).max() / 10.0)
        c = out['summary']['contrast']
        check(e_k < 1e-12 and max(e_m, c['rel_max']) < 1e-8,                # MODFLOW: IMS closure 1e-10 m
              f'3 zonas de K en serie, {nx} celdas: kernel vs exacta {e_k:.1e}, MODFLOW vs exacta {e_m:.1e}, '
              f'kernel ↔ MODFLOW {c["rel_max"]:.1e} del rango')
        spec = inline(m, material={'type': 'porous_medium', 'K': K1},
                      bcs=[{'face_set': 'x0', 'hydraulic_head': 20.0}, {'face_set': 'x1', 'hydraulic_head': 10.0}],
                      loads=[{'face_set': 'z1', 'recharge': R}])
        h, out, mesh, model, heads, _ = contrast(spec, keep=keep)

        def par(x):
            return 20 - 10 * x / Lx + R / (2 * K1 * bz) * x * (Lx - x)
        e_k = float(np.abs(h - par(mesh.nodes[:, 0])).max() / 10.0)
        e_m = float(np.abs(heads[-1][1].reshape(-1) - par(C[:, 0])).max() / 10.0)
        c = out['summary']['contrast']
        # the parabola is Dupuit's (recharge spread over the depth); the top-face recharge adds a vertical
        # gradient of order R b / K33 — both codes see it, so they agree better with each other than with it
        check(e_k < 2e-4 and e_m < 2e-4 and c['rel_max'] < 1e-4,
              f'recarga en la cara superior, {nx} celdas: kernel vs parábola de Dupuit {e_k:.1e}, MODFLOW {e_m:.1e}, '
              f'kernel ↔ MODFLOW {c["rel_max"]:.1e}, balance {out["summary"]["modflow"]["budget_discrepancy_pct"]} %')
    # b. leaky top + head face
    m = FEMMesh.generate_grid(np.linspace(0, 200, 21), np.linspace(0, 20, 3), np.linspace(0, 20, 5), order=2)
    spec = inline(m, material={'type': 'porous_medium', 'K': [1e-4, 1e-4, 1e-5]},
                  bcs=[{'face_set': 'x0', 'hydraulic_head': 5.0}],
                  loads=[{'face_set': 'z1', 'leakage': {'conductance': 1e-7, 'head': 8.0}},
                         {'face_set': 'x1', 'recharge': -1e-6}])
    h, out, *_ = contrast(spec, keep=keep)
    c = out['summary']['contrast']
    # the maximum sits on the edge where the 5 m head face meets the 8 m leaky face (singular gradient: O(h) there,
    # halves when the grid is refined; RMS falls ×3.5)
    check(c['rel_rms'] < 2e-3 and c['rel_max'] < 2e-2,
          f'goteo en la cara superior (GHB en serie con media celda) + extracción lateral: RMS {c["rel_rms"]:.1e}, '
          f'máx {c["rel_max"]:.1e} del rango {c["head_range_m"]:.3f} m (arista carga impuesta / goteo)')
    # c. point well between two head faces (steady), piezometers away from the well
    m = FEMMesh.generate_grid(np.linspace(0, 400, 41), np.linspace(0, 400, 41), np.linspace(0, 10, 2), order=2)
    probes = [{'label': f'r{r}', 'point': [200.0 + r, 200.0, 5.0]} for r in (40, 80, 150)]
    spec = inline(m, material={'type': 'porous_medium', 'K': 1e-4},
                  bcs=[{'face_set': 'x0', 'hydraulic_head': 10.0}, {'face_set': 'x1', 'hydraulic_head': 10.0}],
                  loads=[{'well': {'rate': 5e-3, 'point': [205.0, 205.0, 5.0]}}], probes=probes)
    h, out, *_ = contrast(spec, keep=keep)
    c = out['summary']['contrast']
    pr = ', '.join(f'{p["label"]} {p["head_kernel_m"]:.4f}/{p["head_mf6_m"]:.4f}' for p in c['probes'])
    dmax = max(abs(p['head_kernel_m'] - p['head_mf6_m']) for p in c['probes'])
    check(c['rel_max'] < 1e-2 and dmax < 5e-3 * c['head_range_m'],
          f'pozo puntual estacionario (40 × 40 celdas): campo lejano máx {c["rel_max"]:.1e} del rango '
          f'{c["head_range_m"]:.3f} m ({c["excluded_near_wells"]} celdas junto al pozo excluidas); piezómetros {pr} m')
    # d. Theis in a one-layer slab (fully penetrating: the point well spans the 1 element / 1 cell thickness)
    T, S, Q, b = 1e-3, 1e-4, 4e-3, 1.0
    L = 2000.0
    xs = np.concatenate([-np.geomspace(L / 2, 2.5, 22)[:-1], [-2.5, 2.5], np.geomspace(2.5, L / 2, 22)[1:]])
    xs = np.unique(np.round(xs, 6))
    m = FEMMesh.generate_grid(xs, xs, np.array([0.0, b]), order=2)
    probes = [{'label': f'r{r}', 'point': [float(r), 0.0, 0.5]} for r in (30, 60, 120)]
    t_end = 4 * 3600.0
    spec = inline(m, material={'type': 'porous_medium', 'K': T / b, 'Ss': S / b, 'initial_head': 0.0},
                  bcs=[{'face_set': f, 'hydraulic_head': 0.0} for f in ('x0', 'x1', 'y0', 'y1')],
                  loads=[{'well': {'rate': Q, 'point': [0.0, 0.0, 0.5]}}], probes=probes,
                  time={'t_end': t_end, 'n_steps': 60, 'dt_growth': 1.1, 'scheme': 'be', 'n_output': 60})
    h, out, mesh, model, heads, res = contrast(spec, keep=keep)
    rows = []
    worst = 0.0
    for p in out['summary']['contrast']['probes']:
        r = p['point'][0]
        sT = Q / (4 * np.pi * T) * exp1(r * r * S / (4 * T * t_end))
        ek, em = p['drawdown_kernel_m'] / sT - 1, p['drawdown_mf6_m'] / sT - 1
        worst = max(worst, abs(ek), abs(em))
        rows.append(f'{r:.0f} m: Theis {sT:.4f}, kernel {ek:+.1%}, MODFLOW {em:+.1%}')
    check(worst < 0.03, 'Theis (losa de una capa, 60 pasos geométricos, BE en ambos): ' + '; '.join(rows))
    disv_cases(keep)


def _l_mesh():
    """L-shaped aquifer: two 300 × 100 m arms (the square x, y > 100 removed), 20 m thick, faces lake (x = 300),
    river (y = 300), top."""
    from app.design.services.fem import tet_batch as tb
    from app.design.services.fem.mesh import FEMMesh
    m0 = FEMMesh.generate_grid(np.linspace(0, 300, 31), np.linspace(0, 300, 31), np.linspace(0, 20, 5), order=2)
    E = m0.elements
    cen = m0.nodes[E[:, :4]].mean(1)
    E = E[~((cen[:, 0] > 100) & (cen[:, 1] > 100))]
    used = np.unique(E)
    remap = -np.ones(len(m0.nodes), int)
    remap[used] = np.arange(len(used))
    X, E = m0.nodes[used], remap[E]
    bf = tb.boundary_faces(E)
    P = X[bf[:, :3]]
    fs = {'lake': bf[np.all(np.abs(P[:, :, 0] - 300) < 1e-9, 1)], 'river': bf[np.all(np.abs(P[:, :, 1] - 300) < 1e-9, 1)],
          'top': bf[np.all(np.abs(P[:, :, 2] - 20) < 1e-9, 1)]}
    return FEMMesh(X, E, face_sets=fs, canonical=True)


def _island_mesh(a, b, h):
    """Unstructured T10 cylinder (Gmsh, curved wall) of radius a, thickness b; faces wall, top, bottom."""
    import gmsh
    from app.design.services.fem import tet_batch as tb
    from app.design.services.fem.mesh import FEMMesh
    from app.design.services.fem.tet_batch import GMSH_TET10_TO_INTERNAL
    gmsh.initialize()
    try:
        gmsh.option.setNumber('General.Terminal', 0)
        gmsh.option.setNumber('General.NumThreads', 1)
        gmsh.model.occ.addCylinder(0, 0, 0, 0, 0, b, a)
        gmsh.model.occ.synchronize()
        gmsh.option.setNumber('Mesh.MeshSizeMax', h)
        gmsh.option.setNumber('Mesh.MeshSizeMin', h)
        gmsh.model.mesh.generate(3)
        gmsh.model.mesh.setOrder(2)
        tags, xyz, _ = gmsh.model.mesh.getNodes()
        X = np.zeros((int(tags.max()) + 1, 3))
        X[tags.astype(int)] = xyz.reshape(-1, 3)
        _, _, en = gmsh.model.mesh.getElements(3)
        E = en[0].astype(int).reshape(-1, 10)[:, GMSH_TET10_TO_INTERNAL]
    finally:
        gmsh.finalize()
    used = np.unique(E)
    remap = -np.ones(len(X), int)
    remap[used] = np.arange(len(used))
    X, E = X[used], remap[E]
    E = tb.canonicalize(X, E)
    bf = tb.boundary_faces(E)
    T = X[bf[:, :3]]
    nz = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
    nz = nz[:, 2] / np.linalg.norm(nz, axis=1)
    fs = {'top': bf[nz > 0.5], 'bottom': bf[nz < -0.5], 'wall': bf[np.abs(nz) <= 0.5]}
    return FEMMesh(X, E, face_sets=fs, canonical=True)


def disv_cases(keep):
    from app.design.services.fem.mesh import FEMMesh
    from app.design.services.mf6 import model as mm
    print('1e. Dominios que no son una caja → rejilla DISV (celdas de Voronoi de una retícula recortadas a la planta '
          '× capas)')
    # e1. DISV on a box = the DIS grid (same cells, conditions, heads)
    m = FEMMesh.generate_grid(np.linspace(0, 300, 31), np.linspace(0, 40, 5), np.linspace(0, 10, 3), order=2)
    spec = inline(m, material={'type': 'porous_medium', 'K': [1e-4, 5e-5, 1e-5]},
                  bcs=[{'hydraulic_head': 10.0, 'face_set': 'x0'}, {'hydraulic_head': 5.0, 'face_set': 'x1'}],
                  loads=[{'recharge': 2e-8, 'face_set': 'z1'}, {'well': {'rate': 1e-3, 'point': [152, 21, 5]}}])
    _, out_d, _, md, hd, _ = contrast(spec, keep=keep)
    _, out_v, _, mv, hv, _ = contrast(spec, {'grid': 'disv', 'cells': [30, 4, 2]}, keep=keep)
    from scipy.spatial import cKDTree
    dc, j = cKDTree(md['grid'].centres()).query(mv['grid'].centres())
    dh = float(np.abs(hv[-1][1].reshape(-1) - hd[-1][1].reshape(-1)[j]).max())
    check(dc.max() < 1e-6 and dh < 1e-6 and (md['n_ghb'], md['n_wel']) == (mv['n_ghb'], mv['n_wel']),
          f'DISV sobre la caja = DIS: {mv["grid"].ncpl} celdas × {mv["grid"].nlay} capas en los mismos centros '
          f'({dc.max():.0e} m), {mv["n_ghb"]} GHB / {mv["n_wel"]} WEL iguales, |Δh| {dh:.1e} m (IMS 1e-10)')
    # e2. annulus between two head cylinders (curved walls): Thiem
    r1, R, b, h1, h2 = 50.0, 200.0, 10.0, 10.0, 20.0

    def sector(P):
        return np.column_stack([P[:, 0] * np.cos(P[:, 1]), P[:, 0] * np.sin(P[:, 1]), P[:, 2]])
    m = FEMMesh.generate_grid(np.geomspace(r1, R, 41), np.linspace(0, np.pi / 2, 41), [0, b], order=2, transform=sector)
    spec = inline(m, material={'type': 'porous_medium', 'K': 1e-4},
                  bcs=[{'hydraulic_head': h1, 'face_set': 'x0'}, {'hydraulic_head': h2, 'face_set': 'x1'}])

    def thiem(P):
        return h1 + (h2 - h1) * np.log(np.hypot(P[:, 0], P[:, 1]) / r1) / np.log(R / r1)
    em, cm, rows = [], [], []
    for cs in (10.0, 5.0, 2.5):
        h, out, mesh, model, heads, _ = contrast(spec, {'cells': [int(R / cs), int(R / cs), 1]}, keep=keep)
        e = float(np.abs(heads[-1][1].reshape(-1) - thiem(model['grid'].centres())).max() / (h2 - h1))
        em.append(e)
        cm.append(out['summary']['contrast']['rel_max'])
        rows.append(f'{cs:g} m ({model["grid"].ncpl} celdas): MODFLOW {e:.1e}, kernel ↔ MODFLOW {cm[-1]:.1e}')
    ek = float(np.abs(h - thiem(mesh.nodes)).max() / (h2 - h1))
    order = np.log2(em[0] / em[2]) / 2
    check(ek < 1e-5 and order > 1.6 and em[-1] < 1e-3 and cm[-1] < 1e-3 and cm[0] / cm[-1] > 8,
          f'corona entre dos cilindros de carga (Thiem), kernel {ek:.1e}: ' + '; '.join(rows)
          + f' (orden {order:.2f}; celdas cortadas por las paredes curvas)')
    # e3. sloping base: thickness b0 → bL, heads at the two ends → Dupuit h = h1 + Δh ln(b/b0) / ln(bL/b0)
    L, b0, bL, h1, h2 = 400.0, 5.0, 25.0, 30.0, 20.0

    def tr(P):
        return np.column_stack([P[:, 0], P[:, 1], 30.0 - (b0 + (bL - b0) * P[:, 0] / L) * (1 - P[:, 2])])
    m = FEMMesh.generate_grid(np.linspace(0, L, 41), np.linspace(0, 40, 5), np.linspace(0, 1, 5), order=2, transform=tr)
    spec = inline(m, material={'type': 'porous_medium', 'K': 1e-4},
                  bcs=[{'hydraulic_head': h1, 'face_set': 'x0'}, {'hydraulic_head': h2, 'face_set': 'x1'}])

    def dup(P):
        return h1 + (h2 - h1) * np.log((b0 + (bL - b0) * P[:, 0] / L) / b0) / np.log(bL / b0)
    em, rows = [], []
    for nx in (20, 40, 80):
        h, out, mesh, model, heads, _ = contrast(spec, {'cells': [nx, 4, 4]}, keep=keep)
        em.append(float(np.abs(heads[-1][1].reshape(-1) - dup(model['grid'].centres())).max() / abs(h2 - h1)))
        rows.append(f'{nx} columnas: MODFLOW {em[-1]:.1e}, kernel ↔ MODFLOW {out["summary"]["contrast"]["rel_max"]:.1e}')
    ek = float(np.abs(h - dup(mesh.nodes)).max() / abs(h2 - h1))
    c = out['summary']['contrast']
    check(em[-1] < 5e-4 and np.log2(em[0] / em[2]) / 2 > 1.6 and c['rel_max'] < 1e-3,
          'base inclinada (espesor 5 → 25 m, top / botm por celda): ' + '; '.join(rows)
          + f'; kernel 3-D vs Dupuit {ek:.1e} (flujo vertical que Dupuit ignora)')
    # e4. L-shaped aquifer: lake, leaky river, recharge (re-entrant corner)
    spec = inline(_l_mesh(), material={'type': 'porous_medium', 'K': [2e-4, 2e-4, 2e-5]},
                  bcs=[{'hydraulic_head': 50.0, 'face_set': 'lake'}],
                  loads=[{'recharge': 1e-8, 'face_set': 'top'},
                         {'leakage': {'conductance': 1e-6, 'head': 52.0}, 'face_set': 'river'}])
    rows, cs_ = [], []
    for cs in (10.0, 5.0):
        _, out, _, model, _, _ = contrast(spec, {'cells': [int(300 / cs), int(300 / cs), 4]}, keep=keep)
        c = out['summary']['contrast']
        cs_.append(c)
        rows.append(f'{cs:g} m ({model["grid"].ncpl} × {model["grid"].nlay}): máx {c["rel_max"]:.1e} / RMS '
                    f'{c["rel_rms"]:.1e}')
    check(cs_[-1]['rel_rms'] < 1e-3 and cs_[-1]['rel_max'] < 6e-3 and cs_[-1]['rel_rms'] < cs_[0]['rel_rms'],
          f'acuífero en L (lago, río con goteo, recarga; rango {cs_[-1]["head_range_m"]:.2f} m): ' + '; '.join(rows)
          + ' (el máximo en la esquina entrante)')
    # e5. unstructured T10 island (Gmsh, curved wall): recharge on top, sea level on the wall → Dupuit
    #     h = h0 + R (a² − r²) / (4 K b)
    a, b, K, Rr, h0 = 500.0, 20.0, 1e-4, 1e-8, 0.0
    mesh_i = _island_mesh(a, b, 40.0)
    spec = inline(mesh_i, material={'type': 'porous_medium', 'K': K},
                  bcs=[{'hydraulic_head': h0, 'face_set': 'wall'}], loads=[{'recharge': Rr, 'face_set': 'top'}])
    hmax = Rr * a * a / (4 * K * b)
    rows, cs_ = [], []
    for cells in (50, 100):
        h, out, mesh, model, heads, _ = contrast(spec, {'cells': [cells, cells, 2]}, keep=keep)
        c = out['summary']['contrast']
        cs_.append(c)
        C = model['grid'].centres()
        em = float(np.abs(heads[-1][1].reshape(-1) - (h0 + Rr * (a * a - (C[:, 0] ** 2 + C[:, 1] ** 2)) / (4 * K * b)))
                   .max() / hmax)
        rows.append(f'{2 * a / cells:g} m ({model["grid"].ncpl} × 2): MODFLOW vs Dupuit {em:.1e}, kernel ↔ MODFLOW '
                    f'{c["rel_max"]:.1e} / RMS {c["rel_rms"]:.1e}')
    rk = np.hypot(mesh.nodes[:, 0], mesh.nodes[:, 1])
    ek = float(np.abs(h - (h0 + Rr * (a * a - rk ** 2) / (4 * K * b))).max() / hmax)
    # both codes sit ~2e-3 off Dupuit (the top recharge adds a vertical gradient Dupuit ignores) and the kernel mesh is
    # 40 m: the contrast does not keep falling with the MODFLOW cell size, it stays inside that band
    check(all(c_['rel_max'] < 5e-3 for c_ in cs_) and em < 5e-3,
          f'isla circular, malla T10 de Gmsh ({mesh_i.n_elements} tets, pared curva), recarga y nivel del mar: '
          + '; '.join(rows) + f'; kernel vs Dupuit {ek:.1e}')
    # e6. a quarter ring standing on its base → DISV; a slab with a cavity (a vertical line crosses it twice) → refused
    ring = FEMMesh.generate_ring(inner_radius=10.0, outer_radius=20.0, thickness=5.0, mesh_size=3.0, order=1)
    m = FEMMesh.generate_grid(np.linspace(0, 100, 11), np.linspace(0, 20, 3), np.linspace(0, 30, 7), order=1)
    cen = m.nodes[m.elements].mean(1)
    E = m.elements[~((cen[:, 0] > 30) & (cen[:, 0] < 70) & (cen[:, 2] > 10) & (cen[:, 2] < 20))]
    cavity = FEMMesh(m.nodes, E, canonical=True)
    try:
        g = mm.make_grid(ring, {})[0]
        g_ok = g.kind == 'DISV'
    except mm.ModelError:
        g_ok = False
    try:
        mm.make_grid(cavity, {})
        check(False, 'losa con cavidad rechazada')
    except mm.ModelError as e:
        check(g_ok, f'cuarto de anillo apoyado en su base → DISV; losa con una cavidad interior rechazada: '
              f'«{str(e)[:90]}…»')

def server():
    from app import create_app
    from app.extensions import db
    app = create_app()
    logging.getLogger('sqlalchemy.engine').setLevel(logging.WARNING)
    with app.app_context():
        db.engine.echo = False
    c = app.test_client()
    G, V = '/api/design/graph', '/api/design/solver'
    created = []
    print('2. Servidor: run Darcy del kernel → «Contrastar con MODFLOW 6» (job mf6.solve en el worker)')

    def wait(rid, limit=900):
        for _ in range(limit):
            st = c.get(f'{V}/{rid}/status').get_json()['status']
            if st in ('done', 'failed', 'cancelled'):
                return st
            time.sleep(1)
        return 'timeout'
    try:
        gid = c.post(f'{G}/', json={'name': 'HITO 10.8 acuífero MODFLOW', 'tier': 1}).get_json()['id']
        created.append(gid)

        def add(t, label, props):
            r = c.post(f'{G}/{gid}/nodes', json={'node_type': t, 'label': label, 'properties': props})
            assert r.status_code == 201, r.get_json()
            return r.get_json()['node_id']
        geo = add('GEOMETRY', 'Acuífero', {'shape': 'beam', 'length_mm': 1_000_000, 'width_mm': 50_000,
                                           'height_mm': 50_000, 'n_div': 20, 'element_order': 2})
        mat = add('MATERIAL', 'Arena', {'model_type': 'porous_medium', 'K': 2e-4, 'K_unit': 'm/s', 'porosity': 0.25,
                                        'probes': [{'label': 'P1', 'x': 300_000, 'y': 25_000, 'z': 25_000},
                                                   {'label': 'P2', 'x': 800_000, 'y': 25_000, 'z': 25_000}]})
        nodes = [add('BC', 'Río h = 12 m', {'bc_type': 'hydraulic_head', 'head': 12.0, 'face_set': 'fixed'}),
                 add('BC', 'Lago h = 10 m', {'bc_type': 'hydraulic_head', 'head': 10.0, 'face_set': 'tip'}),
                 add('LOAD', 'Lluvia', {'load_type': 'recharge', 'magnitude': 0.5, 'unit': 'mm/d'}),
                 add('LOAD', 'Pozo', {'load_type': 'well', 'magnitude': 5, 'unit': 'L/s', 'at_point': True,
                                      'x': 525_000, 'y': 25_000, 'z': 25_000})]
        edges = [(mat, geo, 'CONSTRAINS_MATERIAL')] + [(n, geo, 'CONSTRAINS_BC' if i < 2 else 'APPLIED_TO')
                                                       for i, n in enumerate(nodes)]
        for s, t, k in edges:
            assert c.post(f'{G}/{gid}/edges', json={'source_id': s, 'target_id': t, 'edge_type': k}).status_code == 201
        rid = c.post(f'{V}/{gid}/run', json={}).get_json()['run_id']
        st = wait(rid)
        r = c.post(f'{V}/{rid}/modflow')
        check(st == 'done' and r.status_code == 202, f'run Darcy {st}; POST /modflow → {r.status_code}')
        if r.status_code == 202:
            mid = r.get_json()['run_id']
            st = wait(mid)
            res = c.get(f'{V}/{mid}/results').get_json()
            s = res.get('summary') or {}
            k = s.get('contrast') or {}
            mf = s.get('modflow') or {}
            ok = st == 'done' and k.get('rel_max') is not None and k['rel_max'] < 1e-2
            pr = ', '.join(f'{p["label"]} {p["head_kernel_m"]:.4f}/{p["head_mf6_m"]:.4f}' for p in k.get('probes', []))
            check(ok, f'por la cola: MODFLOW {mf.get("version")} {mf.get("cells")} celdas {mf.get("wall_s", 0):.1f} s '
                  f'({mf.get("command")}), |Δh| máx {k.get("rel_max", float("nan")):.1e} / RMS '
                  f'{k.get("rel_rms", float("nan")):.1e} del rango {k.get("head_range_m", 0):.3f} m, piezómetros {pr} m'
                  + ('' if st == 'done' else f' — {st}: {res.get("error_message")}'))
            keys = [f['key'] for f in s.get('extra_fields') or []]
            sf = c.get(f'{V}/{mid}/surface')
            check('dh' in keys and sf.status_code == 200, f'campos del run MODFLOW {keys}, /surface {sf.status_code}')
            runs = c.get(f'{V}/runs?graph_id={gid}').get_json()['runs']
            mr = next(x for x in runs if x['run_id'] == mid)
            check(mr['purpose'] == 'mf6' and mr['parent_run_id'] == rid, 'el run MODFLOW cuelga del run del kernel')
            # the same aquifer on a DISV grid (Voronoi cells of the lattice: here the box, so rectangles)
            r = c.post(f'{V}/{rid}/modflow', json={'settings': {'grid': 'disv'}})
            if r.status_code == 202:
                vid = r.get_json()['run_id']
                st = wait(vid)
                rv = c.get(f'{V}/{vid}/results').get_json()
                sv = rv.get('summary') or {}
                kv, mv = sv.get('contrast') or {}, sv.get('modflow') or {}
                check(st == 'done' and mv.get('discretization') == 'DISV' and (kv.get('rel_max') or 1) < 1e-2,
                      f'rejilla DISV por la cola: {mv.get("grid")} (celdas × capas), |Δh| máx '
                      f'{kv.get("rel_max", float("nan")):.1e} / RMS {kv.get("rel_rms", float("nan")):.1e} del rango; '
                      f'run distinto del DIS ({vid != mid})' + ('' if st == 'done' else f' — {st}: {rv.get("error_message")}'))
            else:
                check(False, f'POST /modflow con grid disv → {r.status_code} {r.get_json()}')
            r = c.post(f'{V}/{rid}/modflow', json={'settings': {'grid': 'disu'}})
            check(r.status_code == 422, f'settings grid «disu» → {r.status_code}')
        r = c.post(f'{V}/{rid}/calculix')
        check(r.status_code == 422, f'CalculiX sobre un run Darcy → {r.status_code}')
        g2 = c.post(f'{G}/', json={'name': 'HITO 10.8 viga', 'tier': 1}).get_json()['id']
        created.append(g2)
        n_geo = c.post(f'{G}/{g2}/nodes', json={'node_type': 'GEOMETRY', 'label': 'v', 'properties': {
            'shape': 'beam', 'length_mm': 200, 'width_mm': 20, 'height_mm': 20, 'n_div': 4}}).get_json()['node_id']
        for t, p, e in (('MATERIAL', {'model_type': 'linear_elastic_isotropic', 'E': 210e9, 'nu': 0.3, 'rho': 7850},
                         'CONSTRAINS_MATERIAL'), ('BC', {'bc_type': 'fixed'}, 'CONSTRAINS_BC'),
                        ('LOAD', {'load_type': 'force', 'magnitude': 100, 'unit': 'N', 'dir_x': 0, 'dir_y': 0,
                                  'dir_z': -1}, 'APPLIED_TO')):
            n = c.post(f'{G}/{g2}/nodes', json={'node_type': t, 'label': t, 'properties': p}).get_json()['node_id']
            c.post(f'{G}/{g2}/edges', json={'source_id': n, 'target_id': n_geo, 'edge_type': e})
        r2 = c.post(f'{V}/{g2}/run', json={}).get_json()['run_id']
        wait(r2)
        r = c.post(f'{V}/{r2}/modflow')
        check(r.status_code == 422, f'MODFLOW sobre un run estructural → {r.status_code} «{r.get_json()["error"][:60]}…»')
    finally:
        for g in created:
            c.delete(f'{G}/{g}', query_string={'cascade': 1})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--no-server', action='store_true')
    ap.add_argument('--keep', action='store_true')
    ap.add_argument('--disv-only', action='store_true', help='solo la sección 1e (DISV) y el servidor')
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding='utf-8')
    t0 = time.perf_counter()
    if a.disv_only:
        disv_cases(a.keep)
    else:
        local(a.keep)
    if not a.no_server:
        server()
    print(f'({time.perf_counter() - t0:.0f} s)')
    print('HITO OK' if OK else 'HITO FALLA')
    return 0 if OK else 1


if __name__ == '__main__':
    sys.exit(main())
