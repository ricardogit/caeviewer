"""Code_Aster case of a kernel study (DB-free): mesh in Aster's native format (.mail) + command file (.comm).

The model is the one the CalculiX / Nastran decks write (``export_deck``): the kernel's mesh (T4 → TETRA4, T10 →
TETRA10; the kernel's canonical node order is Aster's: corners, then mids (1,2) (2,3) (3,1) (1,4) (2,4) (3,4)), linear
elastic isotropic E ν ρ, supports = ``assembler.dirichlet`` grouped by (condition, DOF, value) into GROUP_NO → DDL_IMPO
(later entries win, as in the kernel), and the loads
  * pressure on a face set → PRES_REP on the face's skin triangles (TRIA3 / TRIA6 built from the elements' faces,
    oriented outward by MODI_MAILLAGE ORIE_PEAU; positive = pushes into the body, as in the kernel);
  * total force on a face set → FORCE_FACE with the uniform traction F / A (the kernel spreads it by area: the same
    consistent load);
  * node / node-set forces → the kernel's nodal forces, one GROUP_NO per distinct force vector → FORCE_NODALE;
  * gravity → PESANTEUR (|g|, direction), body force → FORCE_INTERNE [N/m³].
Analyses: static (MECA_STATIQUE), modal (ASSEMBLAGE RIGI_MECA / MASS_MECA + CALC_MODES CENTRE at a negative
shift = the lowest modes, rigid ones included: PLUS_PETITE shifts at 0 and stops on free bodies), linear buckling
(static state → SIEF_ELGA → RIGI_GEOM, CALC_MODES TYPE_RESU MODE_FLAMB). Results go to a MED file (``DEPL`` +
``SIGM_NOEU``: Aster extrapolates and averages the stresses itself; eigenvalues = the steps' PDT).
Assemblies (ties, couplings, connectors, contact, welds, adhesives) are refused: the contrast covers one-body models.
"""
from __future__ import annotations

import numpy as np

from app.design.services.fem import assembler as asm
from app.design.services.fem import tet_batch as tb
from app.design.services.fem.export_deck import (FACE_LOCAL, ExportError, _prescribed_groups, check_spec,
                                                 face_elements)

EDGE_MID = {(0, 1): 4, (1, 2): 5, (0, 2): 6, (0, 3): 7, (1, 3): 8, (2, 3): 9}   # TETRA10 mid of a corner pair
MED_UNIT = 80


class AsterDeckError(ExportError):
    pass


def check(spec: dict) -> None:
    """What the Code_Aster case expresses (spec level). Raises ExportError / AsterDeckError."""
    from app.design.services.fem import connectors as cn
    check_spec(spec)
    a = (spec.get('analysis') or {}).get('type') or 'static'
    if a not in ('static', 'modal', 'buckling'):
        raise AsterDeckError(f'Análisis «{a}»: el contraste con Code_Aster cubre estático lineal, modal y pandeo '
                             'lineal.')
    if cn.has_connections(spec):
        raise AsterDeckError('Uniones, acoplamientos, contacto o puntos de referencia: el contraste con Code_Aster '
                             'cubre modelos de un sólido (usa CalculiX para los ensamblajes).')
    src = spec.get('mesh_source', 'inline')
    if src in ('graph', 'domain_2d', 'frame', 'shell'):
        raise AsterDeckError(f'Malla «{src}»: Code_Aster necesita la malla de tetraedros del estudio.')
    if src == 'inline' and not spec.get('nodes'):
        raise AsterDeckError('Malla en línea no guardada con el run: el trabajo no puede reconstruirla.')


def _f(v: float) -> str:
    return repr(float(v))


def skin(elements: np.ndarray, el: np.ndarray, fc: np.ndarray) -> np.ndarray:
    """Element faces (element index, local face) → skin triangles (corners, + mids (1,2) (2,3) (3,1) for T10)."""
    E = np.asarray(elements)
    loc = FACE_LOCAL[fc]                                            # (n, 3) local corner indices
    tri = np.take_along_axis(E[el], loc, axis=1)
    if E.shape[1] == 4:
        return tri
    mids = [np.array([EDGE_MID[tuple(sorted((int(a), int(b))))] for a, b in zip(loc[:, i], loc[:, (i + 1) % 3])])
            for i in range(3)]
    return np.hstack([tri] + [E[el, m][:, None] for m in mids])


def _loads(mesh, loads, rho):
    """(nodal F (N, 3), pressures [(label, p, tris)], tractions [(label, t, tris)], gravity [(label, g)],
    body [(label, b)], notes)."""
    F = np.zeros((mesh.n_nodes, 3))
    pres, trac, grav, body, notes = [], [], [], [], []
    for i, ld in enumerate(loads):
        label = ld.get('label') or f'Carga {i + 1}'
        if 'reference' in ld:
            raise AsterDeckError(f'{label}: cargas remotas en puntos de referencia no van a Code_Aster.')
        if 'face_set' in ld:
            tris = asm._face_tris(mesh, ld['face_set'])
            sk = skin(mesh.elements, *face_elements(mesh.elements, tris))
            if ld.get('pressure') is not None and float(ld['pressure']) != 0:
                pres.append((label, float(ld['pressure']), sk))
            if ld.get('force') is not None:
                _, area = tb.surface_load(mesh.nodes, mesh.elements, tris, mesh.n_dof_structural,
                                          total_force=ld['force'])
                trac.append((label, np.asarray(ld['force'], float) / area, sk))
                notes.append(f'{label}: fuerza total {list(map(float, ld["force"]))} N → tracción uniforme F/A '
                             f'(A = {area:.6g} m²), como la reparte el kernel')
        elif 'gravity' in ld:
            dens = float(ld.get('density', rho) or 0)
            if abs(dens - rho) > 1e-12 * max(abs(rho), 1.0):
                raise AsterDeckError(f'{label}: densidad de la carga ({dens}) distinta de la del material ({rho}).')
            grav.append((label, np.asarray(ld['gravity'], float)))
        elif 'body_force' in ld:
            body.append((label, np.asarray(ld['body_force'], float)))
        else:
            F += asm.assemble_F(mesh, [ld]).reshape(-1, 3)
    return F, pres, trac, grav, body, notes


def _names_lines(prefix, ids, per_line=8):
    ids = [f'{prefix}{int(i) + 1}' for i in ids]
    return [' ' + ' '.join(ids[k:k + per_line]) for k in range(0, len(ids), per_line)]


def write_case(mesh, spec: dict, title: str = '') -> dict:
    """{'mail', 'comm', 'kind', 'n_modes', 'notes'} of the study."""
    check(spec)
    mat = spec['material']
    rho = float(mat.get('rho') or 0.0)
    an = spec.get('analysis') or {}
    kind = an.get('type') or 'static'
    bcs = [b for b in spec.get('bcs') or [] if 'reference' not in b]
    groups = _prescribed_groups(mesh, bcs)
    F, pres, trac, grav, body, notes = _loads(mesh, spec.get('loads') or [], rho)
    if kind == 'modal' and rho <= 0:
        raise AsterDeckError('El análisis modal necesita la densidad ρ > 0.')
    t10 = mesh.elements.shape[1] == 10
    N, NE = mesh.n_nodes, len(mesh.elements)

    # ── mesh (.mail) ──
    L = ['TITRE', ' ' + (title or 'CAE Viewer study')[:72].replace('\n', ' '), 'FINSF', '%', 'COOR_3D']
    L += [f' N{k + 1} {_f(x)} {_f(y)} {_f(z)}' for k, (x, y, z) in enumerate(mesh.nodes)]
    L += ['FINSF', '%', 'TETRA10' if t10 else 'TETRA4']
    L += [f' M{k + 1} ' + ' '.join(f'N{int(n) + 1}' for n in e) for k, e in enumerate(mesh.elements)]
    L.append('FINSF')
    skins = [('P', k, s) for k, (_, _, s) in enumerate(pres)] + [('T', k, s) for k, (_, _, s) in enumerate(trac)]
    face_groups, nf = [], 0
    if skins:
        L += ['%', 'TRIA6' if t10 else 'TRIA3']
        for pre, k, s in skins:
            ids = []
            for tri in s:
                nf += 1
                ids.append(nf)
                L.append(f' F{nf} ' + ' '.join(f'N{int(n) + 1}' for n in tri))
            face_groups.append((f'{pre}{k + 1}', ids))
        L.append('FINSF')
    nodal = np.argwhere(np.abs(F).sum(axis=1) > 0).ravel()
    fgroups: dict = {}
    for n in nodal:
        fgroups.setdefault(tuple(F[n]), []).append(int(n))
    L += ['%', 'GROUP_MA', ' VOLUME'] + _names_lines('M', range(NE)) + ['FINSF']
    for name, ids in face_groups:
        L += ['GROUP_MA', f' {name}'] + [' ' + ' '.join(f'F{i}' for i in ids[j:j + 8]) for j in range(0, len(ids), 8)]
        L.append('FINSF')
    for i, d, v, nodes in groups:
        L += ['GROUP_NO', f' B{i + 1}{"XYZ"[d]}{_vtag(v, groups, i, d)}'] + _names_lines('N', nodes) + ['FINSF']
    for k, (fv, nodes) in enumerate(fgroups.items()):
        L += ['GROUP_NO', f' FN{k + 1}'] + _names_lines('N', nodes) + ['FINSF']
    L += ['FIN', '']
    mail = '\n'.join(L)

    # ── commands (.comm) ──
    C = ['# Code_Aster command file written by CAE Viewer. Units: m, N, Pa, kg/m3.',
         f'# {N} nodes, {NE} {"TETRA10" if t10 else "TETRA4"}; analysis {kind}.']
    C += [f'# {n}' for n in notes]
    C += ["DEBUT(LANG='EN')",
          "mesh = LIRE_MAILLAGE(FORMAT='ASTER', UNITE=20)"]
    if face_groups:
        C.append("mesh = MODI_MAILLAGE(reuse=mesh, MAILLAGE=mesh, ORIE_PEAU=_F(GROUP_MA_PEAU=("
                 + ', '.join(f"'{g}'" for g, _ in face_groups) + ",)))")
    C += ["model = AFFE_MODELE(MAILLAGE=mesh, AFFE=_F(TOUT='OUI', PHENOMENE='MECANIQUE', MODELISATION='3D'))",
          f"steel = DEFI_MATERIAU(ELAS=_F(E={_f(mat['E'])}, NU={_f(mat['nu'])}"
          + (f", RHO={_f(rho)}" if rho > 0 else '') + "))",
          "cmat = AFFE_MATERIAU(MAILLAGE=mesh, AFFE=_F(TOUT='OUI', MATER=steel))"]
    ddl = [f"_F(GROUP_NO='B{i + 1}{'XYZ'[d]}{_vtag(v, groups, i, d)}', D{'XYZ'[d]}={_f(v)})"
           for i, d, v, _ in groups]
    has_bc = bool(ddl)
    if has_bc:
        C.append('supp = AFFE_CHAR_MECA(MODELE=model, DDL_IMPO=(' + ', '.join(ddl) + ',))')
    parts = []
    if pres:
        parts.append('PRES_REP=(' + ', '.join(f"_F(GROUP_MA='P{k + 1}', PRES={_f(p)})"
                                              for k, (_, p, _) in enumerate(pres)) + ',)')
    if trac:
        parts.append('FORCE_FACE=(' + ', '.join(
            f"_F(GROUP_MA='T{k + 1}', FX={_f(t[0])}, FY={_f(t[1])}, FZ={_f(t[2])})"
            for k, (_, t, _) in enumerate(trac)) + ',)')
    if fgroups:
        parts.append('FORCE_NODALE=(' + ', '.join(
            f"_F(GROUP_NO='FN{k + 1}', FX={_f(fv[0])}, FY={_f(fv[1])}, FZ={_f(fv[2])})"
            for k, fv in enumerate(fgroups)) + ',)')
    gtot = sum((g for _, g in grav), np.zeros(3))
    if np.linalg.norm(gtot) > 0:
        gm = float(np.linalg.norm(gtot))
        parts.append(f'PESANTEUR=_F(GRAVITE={_f(gm)}, DIRECTION=({", ".join(_f(c / gm) for c in gtot)})),')
    btot = sum((b for _, b in body), np.zeros(3))
    if np.linalg.norm(btot) > 0:
        parts.append(f"FORCE_INTERNE=_F(TOUT='OUI', FX={_f(btot[0])}, FY={_f(btot[1])}, FZ={_f(btot[2])})")
    has_load = bool(parts)
    if has_load:
        C.append('load = AFFE_CHAR_MECA(MODELE=model, ' + ', '.join(p.rstrip(',') for p in parts) + ')')
    excit = (['_F(CHARGE=supp)'] if has_bc else []) + (['_F(CHARGE=load)'] if has_load else [])
    n_modes = int(an.get('n_modes') or (10 if kind == 'modal' else 4))
    if kind in ('static', 'buckling'):
        if not has_load:
            raise AsterDeckError('El estudio no tiene cargas.')
        C.append('stat = MECA_STATIQUE(MODELE=model, CHAM_MATER=cmat, EXCIT=(' + ', '.join(excit) + ',))')
    if kind == 'static':
        C += ["stat = CALC_CHAMP(reuse=stat, RESULTAT=stat, CONTRAINTE=('SIGM_NOEU',))",
              f"IMPR_RESU(FORMAT='MED', UNITE={MED_UNIT}, RESU=_F(RESULTAT=stat, NOM_CHAM=('DEPL', 'SIGM_NOEU')))"]
    else:
        charge = 'CHARGE=supp, ' if has_bc else ''
        if kind == 'modal':
            # the n modes nearest a negative shift = the n lowest; PLUS_PETITE shifts at 0, singular with rigid modes
            # (free bodies: ALGELINE3_81). Shift = 5 % of the bar frequency c / diagonal, c = √(E/ρ)
            diag = float(np.linalg.norm(np.ptp(mesh.nodes, axis=0)))
            shift = 0.05 * float(np.sqrt(float(mat['E']) / rho)) / diag
            C += [f"ASSEMBLAGE(MODELE=model, CHAM_MATER=cmat, {charge}NUME_DDL=CO('nddl'), MATR_ASSE=("
                  "_F(MATRICE=CO('kmat'), OPTION='RIGI_MECA'), _F(MATRICE=CO('mmat'), OPTION='MASS_MECA')))",
                  f"modes = CALC_MODES(MATR_RIGI=kmat, MATR_MASS=mmat, OPTION='CENTRE', "
                  f"CALC_FREQ=_F(FREQ={_f(-shift)}, NMAX_FREQ={n_modes}))"]
        else:
            # (K + λ K_G) φ = 0 with K_G of the static state: CHAR_CRIT = the kernel's λ (positive = the loads
            # buckle it); PLUS_PETITE sorts by |λ|, so twice the modes are asked for and the positive ones kept
            C += ["sig0 = CREA_CHAMP(TYPE_CHAM='ELGA_SIEF_R', OPERATION='EXTR', RESULTAT=stat, NOM_CHAM='SIEF_ELGA', "
                  "NUME_ORDRE=1)",
                  f"ASSEMBLAGE(MODELE=model, CHAM_MATER=cmat, {charge}NUME_DDL=CO('nddl'), MATR_ASSE=("
                  "_F(MATRICE=CO('kmat'), OPTION='RIGI_MECA'), "
                  "_F(MATRICE=CO('kgeo'), OPTION='RIGI_GEOM', SIEF_ELGA=sig0)))",
                  f"modes = CALC_MODES(TYPE_RESU='MODE_FLAMB', MATR_RIGI=kmat, MATR_RIGI_GEOM=kgeo, "
                  f"OPTION='PLUS_PETITE', CALC_CHAR_CRIT=_F(NMAX_CHAR_CRIT={2 * n_modes}))"]
        C += ["modes = CALC_CHAMP(reuse=modes, RESULTAT=modes, MODELE=model, CHAM_MATER=cmat, "
              "CONTRAINTE=('SIGM_NOEU',))",
              f"IMPR_RESU(FORMAT='MED', UNITE={MED_UNIT}, RESU=_F(RESULTAT=modes, NOM_CHAM=('DEPL', 'SIGM_NOEU')))"]
    C += ['FIN()', '']
    return {'mail': mail, 'comm': '\n'.join(C), 'kind': kind, 'n_modes': n_modes, 'notes': notes,
            'n_nodal_force_groups': len(fgroups)}


def _vtag(v, groups, i, d):
    """Suffix that keeps (condition, DOF) groups with several values apart (later entries win in dirichlet)."""
    same = [g for g in groups if g[0] == i and g[1] == d]
    return '' if len(same) == 1 else f'_{[g[2] for g in same].index(v) + 1}'


def export_file(job: str = 'job') -> str:
    """as_run export file: the .comm, the .mail on unit 20, the MED result on unit 80, the message file."""
    return '\n'.join([
        'P actions make_etude', 'P version stable', 'P memory_limit 4096', 'P time_limit 3600', 'P ncpus 1',
        'P mpi_nbcpu 1', 'P mode interactif',
        f'F comm {job}.comm D 1', f'F mail {job}.mail D 20', f'F rmed {job}.rmed R {MED_UNIT}',
        f'F mess {job}.mess R 6', ''])
