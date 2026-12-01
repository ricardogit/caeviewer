"""MODFLOW 6 model of a Darcy study (FASE 10.8), DB-free: structured grid, input files, head file reader.

A study (``mesh`` + the ``porous_medium`` spec of FASE 10.6) that is a **box aligned with the axes** (parametric
grid / cantilever / any tet mesh whose volume is its bounding box) gets a DIS grid (confined: ``icelltype`` 0,
``iconvert`` 0); any other vertical prism in plan (curved / re-entrant walls, sloping base) gets a DISV grid
(``disv.py``: Voronoi cells of a lattice clipped to the footprint × layers, same conditions). DIS: the cell lines are the structured study mesh's grid lines (``grid_lines``: the unique
corner coordinates when they form a tensor grid), else ``cells`` per axis; ``refine`` subdivides.

Conditions, all applied **at the box faces** like the finite elements do:
  * prescribed head h̄ on a face → GHB with the conductance of the half cell, K_n A / (Δ/2): the head is imposed at the
    face, not at the cell centre (a CHD there would move the boundary by Δ/2);
  * leakage {conductance C, head} → GHB with C A in series with the half cell, 1 / (1/(C A) + Δ/(2 K_n A));
  * recharge R on a face → WEL +R·A per cell face; well on a face set → WEL −Q·A_f/A; point well → WEL −Q in the cell
    holding the point.
A cell face belongs to a face set when its centre lies on one of the set's triangles. K: scalar or diagonal tensor
(rotated material axes → ModelError), zones by cell centre (last wins, as the kernel); S_s → STO (transient);
constant conditions only (``history`` → ModelError). Time: one stress period, ``n_steps`` steps, TSMULT =
``dt_growth``, backward Euler (MODFLOW's only scheme; the kernel uses BDF2 by default).
"""
from __future__ import annotations

import os
import struct

import numpy as np

MAX_CELLS = 2_000_000
SIDES = {'x0': (0, 0), 'x1': (0, 1), 'y0': (1, 0), 'y1': (1, 1), 'z0': (2, 0), 'z1': (2, 1)}


class ModelError(ValueError):
    pass


# ── grid ─────────────────────────────────────────────────────────────────────────────────────────────────────────
def box_of(mesh) -> np.ndarray:
    lo, hi = mesh.nodes.min(0), mesh.nodes.max(0)
    from app.design.services.fem import tet_batch as tb
    vol = float(np.abs(tb.volumes(mesh.nodes, mesh.elements)).sum())
    bvol = float(np.prod(hi - lo))
    if bvol <= 0 or abs(vol / bvol - 1) > 1e-6:
        raise ModelError('MODFLOW 6 se contrasta en acuíferos prismáticos alineados con los ejes (rejilla '
                         f'estructurada): el volumen de la malla es {vol / bvol:.4f} veces su caja envolvente.')
    return np.array([lo, hi])


def grid_lines(mesh, box, cells=None, refine: int = 1) -> list:
    """Cell edges per axis: the study mesh's tensor grid lines, else ``cells`` (or the mean edge) uniform."""
    corners = np.unique(mesh.elements[:, :4])
    P = mesh.nodes[corners]
    lines = []
    tol = 1e-9 * float(np.abs(box).max() or 1.0)
    for a in range(3):
        u = np.unique(np.round(P[:, a] / tol) * tol)
        lines.append(u)
    tensor = len(corners) == np.prod([len(u) for u in lines]) and cells is None
    if not tensor:
        if cells is None:            # one cell per distinct corner coordinate, between extent / h and 4 extent / h
            X = mesh.nodes[mesh.elements[:, :2]]      # (an unstructured mesh has ~ a distinct coordinate per node:
            h = float(np.linalg.norm(X[:, 1] - X[:, 0], axis=1).mean())    # uncapped that was 617K cells for 1.9K tets)
            cells = []
            for a in range(3):
                e = (box[1, a] - box[0, a]) / h
                cells.append(max(1, int(round(e)), min(len(lines[a]) - 1, int(np.ceil(4 * e)))))
        lines = [np.linspace(box[0, a], box[1, a], int(cells[a]) + 1) for a in range(3)]
    if refine > 1:
        lines = [np.concatenate([np.linspace(u[i], u[i + 1], refine + 1)[:-1] for i in range(len(u) - 1)] + [u[-1:]])
                 for u in lines]
    n = np.prod([len(u) - 1 for u in lines])
    if n > MAX_CELLS:
        raise ModelError(f'MODFLOW 6: {n:,} celdas (máximo {MAX_CELLS:,}).')
    return lines


class Grid:
    """Tensor grid; index (i, j, k) along x, y, z. MODFLOW: column = i, row = ny − j (row 1 at max y), layer = nz − k
    (layer 1 on top)."""
    kind = 'DIS'

    def __init__(self, lines):
        self.lines = [np.asarray(u, float) for u in lines]
        self.d = [np.diff(u) for u in self.lines]
        self.c = [0.5 * (u[1:] + u[:-1]) for u in self.lines]
        self.n = tuple(len(x) for x in self.d)
        self.hmax = max(float(d.max()) for d in self.d)

    def mf_order(self, A) -> np.ndarray:
        """(nx, ny, nz) → MODFLOW order (layer, row, column)."""
        return np.transpose(np.asarray(A).reshape(self.n)[:, ::-1, ::-1], (2, 1, 0)).ravel()

    def store(self, H, vals, nrow, ncol, ilay):
        H[:, :, self.n[2] - ilay] = vals.reshape(nrow, ncol)[::-1].T

    def volumes(self) -> np.ndarray:
        return np.einsum('i,j,k->ijk', *self.d).reshape(-1)

    def dis_text(self, box) -> str:
        nx, ny, nz = self.n
        (x0, y0, z0), _ = box
        zl = self.lines[2]
        return (f'BEGIN options\n  LENGTH_UNITS meters\n  XORIGIN {x0:.15g}\n  YORIGIN {y0:.15g}\nEND options\n'
                f'BEGIN dimensions\n  NLAY {nz}\n  NROW {ny}\n  NCOL {nx}\nEND dimensions\n'
                'BEGIN griddata\n  delr\n    INTERNAL\n' + _arr(self.d[0]) + '\n  delc\n    INTERNAL\n'
                + _arr(self.d[1][::-1]) + f'\n  top\n    CONSTANT {zl[-1]:.15g}\n  botm LAYERED\n'
                + '\n'.join(f'    CONSTANT {z:.15g}' for z in zl[-2::-1]) + '\nEND griddata\n')

    def centres(self) -> np.ndarray:
        X, Y, Z = np.meshgrid(*self.c, indexing='ij')
        return np.column_stack([X.ravel(), Y.ravel(), Z.ravel()])

    def mf(self, i, j, k) -> tuple:
        nx, ny, nz = self.n
        return (nz - k, ny - j, i + 1)

    def cell_of(self, p) -> tuple:
        return tuple(int(np.clip(np.searchsorted(self.lines[a], p[a], side='right') - 1, 0, self.n[a] - 1))
                     for a in range(3))

    def side_faces(self, side):
        """(cell index tuples (m,3), face centres (m,3), areas (m,), normal half-width (m,)) on a box side."""
        a, end = SIDES[side]
        b, c = [x for x in range(3) if x != a]
        B, C = np.meshgrid(np.arange(self.n[b]), np.arange(self.n[c]), indexing='ij')
        B, C = B.ravel(), C.ravel()
        idx = np.zeros((len(B), 3), int)
        idx[:, a] = 0 if end == 0 else self.n[a] - 1
        idx[:, b], idx[:, c] = B, C
        cen = np.zeros((len(B), 3))
        cen[:, a] = self.lines[a][0] if end == 0 else self.lines[a][-1]
        cen[:, b], cen[:, c] = self.c[b][B], self.c[c][C]
        area = self.d[b][B] * self.d[c][C]
        half = 0.5 * self.d[a][idx[:, a]]
        return idx, cen, area, half


def on_triangles(points, nodes, tris, tol) -> np.ndarray:
    """Points lying on any of the triangles (distance ≤ tol, inside)."""
    from scipy.spatial import cKDTree
    T = nodes[tris[:, :3]]
    cent = T.mean(1)
    rad = np.linalg.norm(T - cent[:, None], axis=2).max(1)
    tree = cKDTree(cent)
    out = np.zeros(len(points), bool)
    cand = tree.query_ball_point(points, r=float(rad.max()) + tol)
    for n, cs in enumerate(cand):
        for t in cs:
            a, b, c = T[t]
            nrm = np.cross(b - a, c - a)
            A2 = np.linalg.norm(nrm)
            if A2 == 0:
                continue
            nrm = nrm / A2
            p = points[n]
            if abs((p - a) @ nrm) > tol:
                continue
            w1 = np.cross(c - b, p - b) @ nrm
            w2 = np.cross(a - c, p - c) @ nrm
            w3 = np.cross(b - a, p - a) @ nrm
            e = -tol * np.sqrt(A2)
            if w1 >= e and w2 >= e and w3 >= e:
                out[n] = True
                break
    return out


def face_cells(grid, mesh, face_set, K=None):
    """Boundary cell faces whose centre lies on the face set → [(idx (m,3) | (m,2), areas, half widths, K normal to
    the face (None without ``K``))]."""
    from app.design.services.fem.assembler import _face_tris
    tris = _face_tris(mesh, face_set)
    tol = 1e-6 * float(np.ptp(mesh.nodes, axis=0).max())
    out = []
    if grid.kind == 'DISV':
        idx, cen, area, half, kn, lat = grid.candidate_faces(K if K is not None else np.ones(grid.n + (3,)))
        m = np.zeros(len(idx), bool)
        m[~lat] = on_triangles(cen[~lat], mesh.nodes, tris, tol)
        m[lat] = grid.wall_member(cen[lat], tris)
        if m.any():
            out.append((idx[m], area[m], half[m], kn[m]))
    else:
        for side in SIDES:
            idx, cen, area, half = grid.side_faces(side)
            m = on_triangles(cen, mesh.nodes, tris, tol)
            if m.any():
                ax = SIDES[side][0]
                kn = K[idx[m, 0], idx[m, 1], idx[m, 2], ax] if K is not None else None
                out.append((idx[m], area[m], half[m], kn))
    if not out:
        raise ModelError(f'MODFLOW 6: las caras «{face_set}» no están en el contorno del acuífero.')
    return out


def make_grid(mesh, settings: dict):
    """(grid, box): DIS on the study box when the mesh fills its bounding box, else DISV (vertical prism in plan);
    ``settings['grid']`` 'dis' | 'disv' forces one (DISV on a box = the DIS cells)."""
    kind = (settings.get('grid') or '').lower() or None
    try:
        box = box_of(mesh)
    except ModelError:
        if kind == 'dis':
            raise
        box = None
    if box is not None and kind != 'disv':
        return Grid(grid_lines(mesh, box, settings.get('cells'), int(settings.get('refine') or 1))), box
    from .disv import PrismError, build_grid
    try:
        g = build_grid(mesh, settings)
    except PrismError as e:
        raise ModelError(str(e)) from None
    if g.ncpl * g.nlay > MAX_CELLS:
        raise ModelError(f'MODFLOW 6: {g.ncpl * g.nlay:,} celdas (máximo {MAX_CELLS:,}).')
    return g, box


# ── properties ───────────────────────────────────────────────────────────────────────────────────────────────────
def cell_K(grid: Grid, mat: dict) -> np.ndarray:
    """(nx, ny, nz, 3) principal K per cell (diagonal tensor in global axes)."""
    from app.design.services.fem.darcy import PorousMedium
    med = PorousMedium(mat)

    def diag(Kt, what):
        Kt = np.asarray(Kt, float)
        if np.abs(Kt - np.diag(np.diag(Kt))).max() > 1e-12 * np.abs(Kt).max():
            raise ModelError(f'MODFLOW 6: K {what} con ejes girados respecto a la rejilla (use ejes globales).')
        return np.diag(Kt)
    K = np.broadcast_to(diag(med.K, 'del material'), grid.n + (3,)).copy()
    if med.zones:
        C = grid.centres().reshape(grid.n + (3,))
        for box, Kt, lab in med.zones:
            tol = 1e-9 * max(1.0, float(np.abs(box).max()))
            inside = np.all((C >= box[0] - tol) & (C <= box[1] + tol), axis=-1)
            K[inside] = diag(Kt, f'de la zona «{lab}»')
    return K, med


# ── input files ──────────────────────────────────────────────────────────────────────────────────────────────────
def _arr(a, per_line=10) -> str:
    a = np.asarray(a, float).ravel()
    return '\n'.join('    ' + ' '.join(f'{v:.15g}' for v in a[i:i + per_line]) for i in range(0, len(a), per_line))


def _layered(K3d, grid) -> str:
    """Values in MODFLOW order (layer, row, column | layer, cell) from the grid's cell array."""
    return _arr(grid.mf_order(K3d))


def build(mesh, spec: dict, settings: dict | None = None) -> dict:
    """→ {'files': {name: text}, 'grid': Grid, 'wells': [cell idx of point wells], 'notes': [...], 'transient'}."""
    settings = settings or {}
    mat = spec.get('material') or {}
    if mat.get('type') != 'porous_medium':
        raise ModelError('MODFLOW 6 contrasta estudios de flujo subterráneo (material medio poroso).')
    for c in list(spec.get('bcs') or []) + list(spec.get('loads') or []):
        if c.get('history'):
            raise ModelError('MODFLOW 6: condiciones variables en el tiempo (history) no incluidas en el contraste.')
    grid, box = make_grid(mesh, settings)
    K, med = cell_K(grid, mat)
    ghb, wel, wells, notes = [], [], [], []
    if grid.kind == 'DISV':
        notes.append(f'Rejilla DISV: {grid.ncpl} celdas de Voronoi en planta × {grid.nlay} capas (el acuífero no es '
                     'una caja).')
    for b in spec.get('bcs') or []:
        if 'hydraulic_head' not in b:
            raise ModelError('MODFLOW 6: solo carga hidráulica impuesta como condición de contorno.')
        if 'face_set' not in b:
            raise ModelError('MODFLOW 6: carga impuesta sobre caras (face_set), no sobre conjuntos de nodos.')
        for idx, area, half, Kn in face_cells(grid, mesh, b['face_set'], K):
            for t, A, hh, kn in zip(idx, area, half, Kn):
                ghb.append((tuple(t), float(b['hydraulic_head']), kn * A / hh, 'head', b['face_set']))
    for ld in spec.get('loads') or []:
        if 'well' in ld:
            w = ld['well']
            q = -float(w.get('rate', 0.0))
            if w.get('point') is not None:
                t = grid.cell_of(np.asarray(w['point'], float))
                wel.append((t, q, 'well', None))
                wells.append(t)
            else:
                parts = face_cells(grid, mesh, ld['face_set'])
                At = sum(float(a.sum()) for _, a, _, _ in parts)
                for idx, area, _, _ in parts:
                    for t, A in zip(idx, area):
                        wel.append((tuple(t), q * A / At, 'well', ld['face_set']))
        elif 'recharge' in ld:
            for idx, area, _, _ in face_cells(grid, mesh, ld['face_set']):
                for t, A in zip(idx, area):
                    wel.append((tuple(t), float(ld['recharge']) * A, 'recharge', ld['face_set']))
        elif 'leakage' in ld:
            C, he = float(ld['leakage'].get('conductance', 0.0)), float(ld['leakage'].get('head', 0.0))
            for idx, area, half, Kn in face_cells(grid, mesh, ld['face_set'], K):
                for t, A, hh, kn in zip(idx, area, half, Kn):
                    if C > 0:
                        ghb.append((tuple(t), he, 1.0 / (1.0 / (C * A) + hh / (kn * A)), 'leakage',
                                    ld['face_set']))
        else:
            raise ModelError('MODFLOW 6: carga no reconocida (recarga, pozo o goteo).')
    if not ghb and med.Ss <= 0 and not spec.get('time'):
        raise ModelError('MODFLOW 6: el estacionario necesita una carga impuesta o un goteo.')
    time = spec.get('time')
    transient = bool(time)
    if transient and med.Ss <= 0:
        raise ModelError('MODFLOW 6: el transitorio necesita S_s > 0.')
    h0 = med.initial_head
    if isinstance(h0, (list, tuple, np.ndarray)):
        raise ModelError('MODFLOW 6: carga inicial por nodo no incluida (use un valor).')
    h0 = float(h0 or 0.0)
    f = {}
    f['mfsim.nam'] = ('BEGIN options\nEND options\nBEGIN timing\n  TDIS6 sim.tdis\nEND timing\n'
                      'BEGIN models\n  gwf6 gwf.nam gwf\nEND models\nBEGIN exchanges\nEND exchanges\n'
                      'BEGIN solutiongroup 1\n  ims6 sim.ims gwf\nEND solutiongroup\n')
    if transient:
        from app.design.services.fem.darcy import time_settings
        ts = time_settings(time)
        per = f"  {ts['t_end']:.15g} {ts['n_steps']} {ts['dt_growth']:.15g}\n"
    else:
        per = '  1.0 1 1.0\n'
    f['sim.tdis'] = ('BEGIN options\n  TIME_UNITS seconds\nEND options\nBEGIN dimensions\n  NPER 1\nEND dimensions\n'
                     f'BEGIN perioddata\n{per}END perioddata\n')
    f['sim.ims'] = ('BEGIN options\n  COMPLEXITY SIMPLE\nEND options\n'
                    'BEGIN nonlinear\n  OUTER_DVCLOSE 1e-9\n  OUTER_MAXIMUM 50\nEND nonlinear\n'
                    'BEGIN linear\n  INNER_MAXIMUM 2000\n  INNER_DVCLOSE 1e-10\n  INNER_RCLOSE 1e-11\n'
                    '  LINEAR_ACCELERATION CG\nEND linear\n')
    pk = ['  DISV6 gwf.disv disv' if grid.kind == 'DISV' else '  DIS6 gwf.dis dis', '  NPF6 gwf.npf npf', '  IC6 gwf.ic ic']
    if transient:
        pk.append('  STO6 gwf.sto sto')
    if ghb:
        pk.append('  GHB6 gwf.ghb ghb')
    if wel:
        pk.append('  WEL6 gwf.wel wel')
    pk.append('  OC6 gwf.oc oc')
    f['gwf.nam'] = 'BEGIN options\nEND options\nBEGIN packages\n' + '\n'.join(pk) + '\nEND packages\n'
    if grid.kind == 'DISV':
        f['gwf.disv'] = grid.dis_text()
    else:
        f['gwf.dis'] = grid.dis_text(box)
    f['gwf.npf'] = ('BEGIN options\nEND options\nBEGIN griddata\n  icelltype\n    CONSTANT 0\n'
                    '  k\n    INTERNAL\n' + _layered(K[..., 0], grid) + '\n  k22\n    INTERNAL\n'
                    + _layered(K[..., 1], grid) + '\n  k33\n    INTERNAL\n' + _layered(K[..., 2], grid)
                    + '\nEND griddata\n')
    f['gwf.ic'] = f'BEGIN options\nEND options\nBEGIN griddata\n  strt\n    CONSTANT {h0:.15g}\nEND griddata\n'
    if transient:
        f['gwf.sto'] = ('BEGIN options\nEND options\nBEGIN griddata\n  iconvert\n    CONSTANT 0\n'
                        f'  ss\n    CONSTANT {med.Ss:.15g}\n  sy\n    CONSTANT 0\nEND griddata\n'
                        'BEGIN period 1\n  TRANSIENT\nEND period\n')

    if ghb:
        f['gwf.ghb'] = ghb_text(grid, ghb)
    if wel:
        f['gwf.wel'] = wel_text(grid, wel)
    f['gwf.oc'] = ('BEGIN options\n  HEAD FILEOUT gwf.hds\nEND options\nBEGIN period 1\n  SAVE HEAD ALL\n'
                   '  PRINT BUDGET LAST\nEND period\n')
    return {'files': f, 'grid': grid, 'wells': wells, 'notes': notes, 'transient': transient, 'n_ghb': len(ghb),
            'n_wel': len(wel), 'h0': h0, 'ghb': ghb, 'wel': wel, 'box': box}


def _cid(grid, t):
    return ' '.join(str(v) for v in grid.mf(*t))


def ghb_text(grid, rows, aux: list | None = None) -> str:
    """GHB package; ``aux`` = per-row lists of auxiliary values (concentrations for GWT's SSM)."""
    na = len(aux[0]) if aux else 0
    opt = '  AUXILIARY ' + ' '.join(f'conc{i}' for i in range(na)) + '\n' if na else ''
    return (f'BEGIN options\n{opt}  BOUNDNAMES\nEND options\nBEGIN dimensions\n  MAXBOUND {len(rows)}\n'
            'END dimensions\nBEGIN period 1\n'
            + '\n'.join(f'  {_cid(grid, r[0])} {r[1]:.15g} {r[2]:.15g}'
                         + ''.join(f' {a:.15g}' for a in (aux[i] if na else [])) + f' {r[3]}'
                         for i, r in enumerate(rows)) + '\nEND period\n')


def wel_text(grid, rows, aux: list | None = None) -> str:
    na = len(aux[0]) if aux else 0
    opt = '  AUXILIARY ' + ' '.join(f'conc{i}' for i in range(na)) + '\n' if na else ''
    return (f'BEGIN options\n{opt}  BOUNDNAMES\nEND options\nBEGIN dimensions\n  MAXBOUND {len(rows)}\n'
            'END dimensions\nBEGIN period 1\n'
            + '\n'.join(f'  {_cid(grid, r[0])} {r[1]:.15g}' + ''.join(f' {a:.15g}' for a in (aux[i] if na else []))
                         + f' {r[2]}' for i, r in enumerate(rows)) + '\nEND period\n')


def write(model: dict, workdir: str) -> None:
    for name, text in model['files'].items():
        with open(os.path.join(workdir, name), 'w', encoding='ascii', newline='\n') as fh:
            fh.write(text)


# ── output ───────────────────────────────────────────────────────────────────────────────────────────────────────
def read_heads(path: str, grid: Grid, text: bytes = b'HEAD') -> list:
    """[(totim, H (nx, ny, nz))] from a binary head / concentration file (double precision, one record per layer;
    ``text`` = the record label to keep: HEAD, CONCENTRATION)."""
    out = {}
    with open(path, 'rb') as fh:
        data = fh.read()
    pos = 0
    hdr = struct.Struct('<iidd16siii')
    while pos + hdr.size <= len(data):
        kstp, kper, pertim, totim, label, ncol, nrow, ilay = hdr.unpack_from(data, pos)
        pos += hdr.size
        n = ncol * nrow
        vals = np.frombuffer(data, '<f8', n, pos)
        pos += 8 * n
        if text not in label.upper():
            continue
        H = out.setdefault(totim, np.zeros(grid.n))
        grid.store(H, vals, nrow, ncol, ilay)
    return sorted(out.items())


def read_budget_discrepancy(lst_path: str) -> float | None:
    """Last «PERCENT DISCREPANCY» of the list file [%]."""
    try:
        with open(lst_path, errors='replace') as fh:
            vals = [ln for ln in fh if 'PERCENT DISCREPANCY' in ln]
    except OSError:
        return None
    if not vals:
        return None
    try:
        return float(vals[-1].split('=')[1].split()[0])
    except (IndexError, ValueError):
        return None


def interpolate(grid: Grid, H: np.ndarray, pts: np.ndarray) -> np.ndarray:
    """Trilinear interpolation of cell-centred heads (linear extrapolation in the outer half cells); DISV grids
    interpolate themselves (plan Delaunay of the generators × layers)."""
    if grid.kind == 'DISV':
        return grid.interpolate(H, pts)
    from scipy.interpolate import RegularGridInterpolator
    axes, Hx = [], H
    for a in range(3):
        c = grid.c[a]
        if len(c) == 1:                        # one cell along an axis: constant
            c = np.array([grid.lines[a][0], grid.lines[a][-1]])
            Hx = np.repeat(Hx, 2, axis=a)
        axes.append(c)
    f = RegularGridInterpolator(axes, Hx, method='linear', bounds_error=False, fill_value=None)
    return f(np.asarray(pts, float))
