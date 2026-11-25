"""Export a linear static study to an Abaqus / CalculiX input deck (.inp) or a Nastran bulk-data deck (.bdf, SOL 101).

What is written (SI units: m, N, Pa, kg/m³):
- mesh: T4 → C3D4 / CTETRA(4), T10 → C3D10 / CTETRA(10). The kernel's canonical element (positive volume: face 1-2-3
  seen counter-clockwise from node 4; mids 5:(1,2) 6:(2,3) 7:(3,1) 8:(1,4) 9:(2,4) 10:(3,4)) is the node order of
  both formats, so no permutation.
- material: linear elastic isotropic E, ν, ρ (*ELASTIC + *DENSITY / MAT1).
- supports: the prescribed values of ``assembler.dirichlet`` (later entries win, as in the kernel) grouped by
  (condition, DOF) into node sets → *BOUNDARY / SPC1 (zero) and SPC (non-zero).
- loads: pressure on a face set → element-face loads (*DSLOAD P / PLOAD4; positive = into the body in the kernel,
  Abaqus and Nastran solids alike); total force on a face set, node and node-set forces → the kernel's consistent
  nodal forces (*CLOAD / FORCE), so the deck reproduces the kernel's load vector exactly whatever the target code
  does with tractions; gravity and body forces → *DLOAD GRAV / GRAV (body force b = ρ·g).
- Abaqus only: every named face set of the mesh as an element surface ``FACE_<name>`` (+ node set) for editing.

Anything else (other physics, non-isotropic or non-linear materials, time, thermal strains) → ExportError: the deck
must solve the same problem as the kernel or not be written.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

import numpy as np

from app.design.services.fem import assembler as asm
from app.design.services.fem import tet_batch as tb

FORMATS = {'inp': 'Abaqus / CalculiX', 'bdf': 'Nastran (SOL 101)'}
FACE_LOCAL = np.array([[0, 1, 2], [0, 3, 1], [1, 3, 2], [2, 3, 0]])   # Abaqus S1..S4 (corner indices)
OPPOSITE = np.array([3, 2, 0, 1])                                     # corner not on face S1..S4 (Nastran G34)
ISOTROPIC = (None, '', 'linear_elastic_isotropic', 'linear_elastic', 'isotropic')
# keys that make a condition belong to another physics or to a time history (informative keys pass)
FOREIGN_KEYS = {'temperature', 'heat_flux', 'convection', 'heat_source', 'voltage', 'surface_charge', 'velocity',
                'magnetic_potential', 'magnetic_flux', 'coil', 'concentration', 'species_flux', 'exchange',
                'species_source', 'point_source', 'hydraulic_head', 'recharge', 'well', 'leakage', 'sw_bc', 'wind',
                'outfall', 'history', 't_ramp', 'tide', 'discharge'}
LOAD_VALUES = ('force', 'force_per_node', 'pressure', 'gravity', 'body_force')


class ExportError(ValueError):
    pass


# ── spec checks ───────────────────────────────────────────────────────────────

def check_spec(spec: dict) -> None:
    """Raise ExportError unless the spec is a linear static structural study the decks can express."""
    phys = [p for p in (spec.get('physics') or ['structural'])]
    if phys != ['structural']:
        raise ExportError(f'Solo se exportan estudios estructurales estáticos lineales (física: {", ".join(phys)}).')
    mat = spec.get('material') or {}
    if mat.get('type') not in ISOTROPIC:
        raise ExportError(f'Material «{mat.get("type")}»: la exportación solo admite elástico lineal isótropo.')
    if not mat.get('E') or mat.get('nu') is None:
        raise ExportError('El material no tiene E y ν.')
    if spec.get('time'):
        raise ExportError('Los estudios transitorios no se exportan.')
    if spec.get('ties') or spec.get('couplings') or spec.get('connectors') or spec.get('contacts'):
        raise ExportError('Las uniones (tie, contacto, acoplamientos, muelles, tornillos) aún no se exportan.')
    for i, bc in enumerate(spec.get('bcs') or []):
        extra = set(bc) & FOREIGN_KEYS
        if extra or not ({'face_set', 'node_set'} & set(bc)):
            raise ExportError(f'Condición {i + 1} ({bc.get("label") or "sin nombre"}): no exportable '
                              f'{sorted(extra)} (solo apoyos y desplazamientos impuestos en caras o nodos).')
    for i, ld in enumerate(spec.get('loads') or []):
        extra = set(ld) & FOREIGN_KEYS
        if extra or not any(k in ld for k in LOAD_VALUES):
            raise ExportError(f'Carga {i + 1} ({ld.get("label") or "sin nombre"}): no exportable '
                              f'{sorted(extra)} (solo fuerzas, presión, gravedad y fuerza volumétrica).')


# ── mesh helpers ─────────────────────────────────────────────────────────────

def face_elements(elements: np.ndarray, tris: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Boundary triangles → (element index, local face 0..3 = Abaqus S1..S4)."""
    corners = np.asarray(elements)[:, :4]
    keys = np.sort(corners[:, FACE_LOCAL].reshape(-1, 3), axis=1)
    tk = np.sort(np.asarray(tris)[:, :3], axis=1)
    _, inv = np.unique(np.concatenate([keys, tk]), axis=0, return_inverse=True)
    inv = inv.ravel()
    lookup = np.full(int(inv.max()) + 1, -1, np.int64)
    lookup[inv[:len(keys)]] = np.arange(len(keys))
    idx = lookup[inv[len(keys):]]
    if (idx < 0).any():
        raise ExportError(f'{int((idx < 0).sum())} triángulos de un conjunto de caras no son caras de elementos.')
    return idx // 4, idx % 4


def _name(s: str) -> str:
    s = re.sub(r'[^A-Za-z0-9_]', '_', str(s)).upper()
    return (s if s[:1].isalpha() else 'S' + s)[:60]


def _prescribed_groups(mesh, bcs):
    """[(bc index, dof 0..2, value, nodes)] from the kernel's dirichlet() result (later entries win)."""
    dofs, vals = asm.dirichlet(mesh, bcs)
    owner = {}
    for i, bc in enumerate(bcs):
        nodes = (np.unique(asm._face_tris(mesh, bc['face_set'])) if 'face_set' in bc
                 else asm._node_set(mesh, bc.get('node_set', '')))
        for d in [int(d) for d in bc.get('dofs', [0, 1, 2]) if int(d) in (0, 1, 2)]:
            for n in nodes:
                owner[3 * int(n) + d] = i
    groups: dict = {}
    for dof, v in zip(dofs, vals):
        groups.setdefault((owner[int(dof)], int(dof) % 3, float(v)), []).append(int(dof) // 3)
    return [(i, d, v, np.array(sorted(n), np.int64)) for (i, d, v), n in sorted(groups.items())]


def _loads(mesh, loads, rho):
    """Split the loads: nodal force vector (N, 3), pressures [(label, p, elem, face)], gravity [(label, g vector)]."""
    F = np.zeros((mesh.n_nodes, 3))
    pressures, grav, notes = [], [], []
    for i, ld in enumerate(loads):
        label = ld.get('label') or f'Carga {i + 1}'
        if 'face_set' in ld:
            tris = asm._face_tris(mesh, ld['face_set'])
            if ld.get('pressure') is not None and float(ld['pressure']) != 0:
                el, fc = face_elements(mesh.elements, tris)
                pressures.append((label, float(ld['pressure']), el, fc))
            if ld.get('force') is not None:
                Fi, area = tb.surface_load(mesh.nodes, mesh.elements, tris, mesh.n_dof_structural,
                                           total_force=ld['force'])
                F += Fi.reshape(-1, 3)
                notes.append(f'{label}: fuerza total {list(map(float, ld["force"]))} N repartida por área '
                             f'({area:.6g} m²) → fuerzas nodales consistentes')
        elif 'gravity' in ld or 'body_force' in ld:
            dens = float(ld.get('density', rho) or 0)
            if 'body_force' in ld:
                if dens <= 0:
                    raise ExportError(f'{label}: fuerza volumétrica sin densidad del material (GRAV = b/ρ).')
                g = np.asarray(ld['body_force'], float) / dens
            else:
                g = np.asarray(ld['gravity'], float)
            if abs(dens - rho) > 1e-12 * max(abs(rho), 1.0):
                raise ExportError(f'{label}: densidad de la carga ({dens}) distinta de la del material ({rho}).')
            grav.append((label, g))
        else:
            Fi = asm.assemble_F(mesh, [ld])
            F += Fi.reshape(-1, 3)
    return F, pressures, grav, notes


def _sets_lines(ids, per_line=16):
    return [', '.join(str(int(x)) for x in ids[k:k + per_line]) for k in range(0, len(ids), per_line)]


def _fnum(v: float) -> str:
    return repr(float(v))


# ── Abaqus / CalculiX ────────────────────────────────────────────────────────

def write_inp(mesh, spec: dict, title: str = '') -> str:
    check_spec(spec)
    mat = spec['material']
    rho = float(mat.get('rho') or 0.0)
    bcs, loads = spec.get('bcs') or [], spec.get('loads') or []
    groups = _prescribed_groups(mesh, bcs)
    F, pressures, grav, notes = _loads(mesh, loads, rho)
    etype = 'C3D10' if mesh.elements.shape[1] == 10 else 'C3D4'
    L = ['*HEADING', (title or 'CAE Viewer study')[:80],
         f'** Exported by CAE Viewer {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC. Units: m, N, Pa, kg/m3.',
         f'** {mesh.n_nodes} nodes, {len(mesh.elements)} {etype} elements. Linear static.']
    L += [f'** {n}' for n in notes]
    L.append('*NODE, NSET=NALL')
    L += [f'{k + 1}, {_fnum(x)}, {_fnum(y)}, {_fnum(z)}' for k, (x, y, z) in enumerate(mesh.nodes)]
    L.append(f'*ELEMENT, TYPE={etype}, ELSET=EALL')
    L += [f'{k + 1}, ' + ', '.join(str(int(n) + 1) for n in e) for k, e in enumerate(mesh.elements)]

    for fs in sorted(mesh.face_sets):                                  # named faces, for editing in the target code
        tris = np.asarray(mesh.face_sets[fs])
        if not len(tris):
            continue
        nm = 'FACE_' + _name(fs)
        L += _surface(nm, *face_elements(mesh.elements, tris))
        L.append(f'*NSET, NSET={nm}')
        L += _sets_lines(np.unique(tris) + 1)

    for i, d, v, nodes in groups:
        L.append(f'*NSET, NSET=BC{i + 1}_{"XYZ"[d]}')
        L += _sets_lines(nodes + 1)
    for k, (label, p, el, fc) in enumerate(pressures):
        L.append(f'** pressure: {label}')
        L += _surface(f'PRESS{k + 1}', el, fc)

    L += ['*MATERIAL, NAME=MAT1', '*ELASTIC', f'{_fnum(mat["E"])}, {_fnum(mat["nu"])}']
    if rho > 0:
        L += ['*DENSITY', _fnum(rho)]
    L += ['*SOLID SECTION, ELSET=EALL, MATERIAL=MAT1', '',
          '*STEP', '*STATIC']
    if groups:
        L.append('*BOUNDARY')
        for i, d, v, _ in groups:
            L.append(f'BC{i + 1}_{"XYZ"[d]}, {d + 1}, {d + 1}' + (f', {_fnum(v)}' if v != 0 else ''))
    nz = np.argwhere(F != 0)
    if len(nz):
        L.append('*CLOAD')
        L += [f'{n + 1}, {c + 1}, {_fnum(F[n, c])}' for n, c in nz]
    if pressures:
        L.append('*DSLOAD')
        L += [f'PRESS{k + 1}, P, {_fnum(p)}' for k, (_, p, _, _) in enumerate(pressures)]
    if grav:
        L.append('*DLOAD')
        for label, g in grav:
            gm = float(np.linalg.norm(g))
            if gm > 0:
                L.append(f'EALL, GRAV, {_fnum(gm)}, ' + ', '.join(_fnum(c / gm) for c in g))
    L += ['*NODE FILE', 'U, RF', '*EL FILE', 'S, E', '*END STEP', '']
    return '\n'.join(L)


def _surface(name, el, fc):
    out = []
    for f in range(4):
        sel = el[fc == f]
        if len(sel):
            out.append(f'*ELSET, ELSET={name}_S{f + 1}')
            out += _sets_lines(np.sort(sel) + 1)
    out.append(f'*SURFACE, TYPE=ELEMENT, NAME={name}')
    out += [f'{name}_S{f + 1}, S{f + 1}' for f in range(4) if (fc == f).any()]
    return out


# ── Nastran ──────────────────────────────────────────────────────────────────

def _r16(v) -> str:
    if v is None:
        return ''
    if isinstance(v, (int, np.integer)):
        return str(int(v))
    s = f'{float(v):.9E}'                                  # 10 digits fit 16 characters with a 2-digit exponent
    return s if len(s) <= 16 else f'{float(v):.8E}'


def _large(card: str, fields: list) -> list[str]:
    """Large-field card: 4 fields of 16 characters per line, continuation lines start with '*'."""
    f = [_r16(x) for x in fields]
    lines = []
    for k in range(0, max(len(f), 1), 4):
        head = f'{card}*' if k == 0 else '*'
        lines.append(f'{head:<8}' + ''.join(f'{x:>16}' for x in f[k:k + 4]))
    return lines


def _small(card: str, fields: list) -> list[str]:
    """Small-field card of integers: 8 fields of 8 characters per line, '+' continuations."""
    f = [str(int(x)) for x in fields]
    lines = []
    for k in range(0, max(len(f), 1), 8):
        head = card if k == 0 else '+'
        lines.append(f'{head:<8}' + ''.join(f'{x:>8}' for x in f[k:k + 8]))
    return lines


def write_bdf(mesh, spec: dict, title: str = '') -> str:
    check_spec(spec)
    mat = spec['material']
    rho = float(mat.get('rho') or 0.0)
    bcs, loads = spec.get('bcs') or [], spec.get('loads') or []
    groups = _prescribed_groups(mesh, bcs)
    F, pressures, grav, notes = _loads(mesh, loads, rho)
    has_static = bool(np.any(F != 0) or pressures)
    grav = [(lb, g) for lb, g in grav if np.linalg.norm(g) > 0]
    load_sid = 2 if (has_static and grav) else (100 if has_static else 101)
    L = [f'$ Exported by CAE Viewer {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC. Units: m, N, Pa, kg/m3.',
         f'$ {mesh.n_nodes} nodes, {len(mesh.elements)} CTETRA({mesh.elements.shape[1]}). Linear static (SOL 101).']
    L += [f'$ {n}' for n in notes]
    L += ['SOL 101', 'CEND', f'TITLE = {(title or "CAE Viewer study")[:64]}', 'ECHO = NONE', 'SUBCASE 1']
    if groups:
        L.append('  SPC = 1')
    if has_static or grav:
        L.append(f'  LOAD = {load_sid}')
    L += ['  DISPLACEMENT = ALL', '  STRESS = ALL', '  SPCFORCES = ALL', 'BEGIN BULK', 'PARAM,POST,-1']
    for k, (x, y, z) in enumerate(mesh.nodes):
        L += _large('GRID', [k + 1, 0, x, y, z, 0])
    L += _small('PSOLID', [1, 1])
    L += _large('MAT1', [1, float(mat['E']), None, float(mat['nu']), rho])
    for k, e in enumerate(mesh.elements):
        L += _small('CTETRA', [k + 1, 1] + [int(n) + 1 for n in e])
    for i, d, v, nodes in groups:
        L.append(f'$ support {bcs[i].get("label") or i + 1}, DOF {d + 1}' + (f' = {v:g} m' if v else ''))
        if v == 0:
            L += _small('SPC1', [1, d + 1] + list(nodes + 1))
        else:
            for n in nodes:
                L += _large('SPC', [1, int(n) + 1, d + 1, v])
    for n in np.flatnonzero(np.any(F != 0, axis=1)):
        L += _large('FORCE', [100, int(n) + 1, 0, 1.0, F[n, 0], F[n, 1], F[n, 2]])
    for label, p, el, fc in pressures:
        L.append(f'$ pressure {label}')
        corners = mesh.elements[el, :4]
        g1 = corners[np.arange(len(el)), FACE_LOCAL[fc, 0]]
        g34 = corners[np.arange(len(el)), OPPOSITE[fc]]
        for e, a, b in zip(el, g1, g34):
            L += _large('PLOAD4', [100, int(e) + 1, p, None, None, None, int(a) + 1, int(b) + 1])
    for label, g in grav:
        gm = float(np.linalg.norm(g))
        L.append(f'$ {label}')
        L += _large('GRAV', [101, 0, gm, g[0] / gm, g[1] / gm, g[2] / gm])
    if has_static and grav:
        L += _large('LOAD', [2, 1.0, 1.0, 100, 1.0, 101])
    L += ['ENDDATA', '']
    return '\n'.join(L)


def write_deck(mesh, spec: dict, fmt: str, title: str = '') -> str:
    if fmt not in FORMATS:
        raise ExportError(f'Formato «{fmt}» desconocido (inp | bdf).')
    return (write_inp if fmt == 'inp' else write_bdf)(mesh, spec, title)
