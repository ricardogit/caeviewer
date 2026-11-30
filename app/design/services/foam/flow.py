"""OpenFOAM case of a laminar Navier–Stokes study (FASE 10.8), DB-free: simpleFoam (steady) / pimpleFoam (transient).

Contrast of the kernel's Taylor–Hood P2-P1 Navier–Stokes (``stokes.solve_ns``, ``ns_transient``) with OpenFOAM's
cell-centred finite volumes on the same geometry.

* Mesh: every T10 is split into its 8 corner / octahedron sub-tets (``rans.SUB_TETS``: all 10 nodes become vertices,
  so the FV mesh has as many points as the kernel's velocity unknowns and follows curved T10 faces with 4 facets),
  written as a ``polyMesh`` by ``case.poly_mesh``. Boundary sub-triangles are grouped by condition.
* Conditions (per kernel boundary face): a face of a BC prescribing all three velocity components → ``fixedValue``
  (uniform = the BC's values when the BC is on a face set — inlet / wall / moving lid —, else the mean of the kernel's
  nodal prescribed values on the sub-triangle: node-set profiles such as a parabolic inflow), p ``zeroGradient``; a
  face of a BC prescribing one component with value 0 whose normal is that axis → ``slip`` (the kernel's roller: side
  faces of a slab); a ``pressure`` load P (positive pushes into the fluid) → p ``fixedValue`` P/ρ, U ``zeroGradient``;
  free faces → p 0, U ``zeroGradient`` = the kernel's natural condition of the Laplacian form μ∂v/∂n − p n = −P n.
  Closed domains (no pressure face) → ``pRefCell 0`` and the pressure is compared up to its mean.
* Histories (``history`` [[t, f]], ``t_ramp``) → ``uniformFixedValue`` tables (uniform face-set BCs and pressure loads
  only). Initial state at rest only.
* Steady: SIMPLEC (``consistent``), ``residualControl`` p / U ``STEADY_RESIDUAL``; transient: PIMPLE with
  up to ``TRANSIENT_OUTER`` outer correctors (``outerCorrectorResidualControl`` U, p ``TRANSIENT_OUTER_TOL``: with
  2 the start-up of a channel flow lagged 20 %) and ``TRANSIENT_CORRECTORS`` pressure correctors, ``backward``
  (BDF2, the kernel's default) | ``Euler`` (be), Δt = the kernel's, written at the kernel's output steps
  (``ns_transient.output_steps``).
* Schemes: div(phi,U) ``linearUpwind grad(U)`` (second order; ``bounded`` when steady) — the central ``Gauss
  linear`` made SIMPLE diverge (floating point exception) on a channel with cell Reynolds ~8; laplacian ``Gauss
  linear corrected``, gradients ``leastSquares``.
* Function objects: ``forces`` per velocity patch (ρ = rhoInf; fluid on the patch: the kernel's −reaction) and
  ``surfaceFieldValue`` sum(phi) per patch (outward flow rate).
* Not included (→ CaseError): Stokes (OpenFOAM's solvers keep the convective term), RANS, SUPG is accepted with a
  note, gravity / body force, node-set BCs with a history, non-zero / oblique partial BCs, initial fields.
"""
from __future__ import annotations

import os
import types

import numpy as np

from .case import CaseError, MAX_STEPS, _hdr, _patch_name, poly_mesh

STEADY_MAX_ITER = 4000
STEADY_RESIDUAL = 1e-9
TRANSIENT_OUTER = 50                 # PIMPLE outer loop until the residual (2 outer: the start-up came 20 % late)
TRANSIENT_OUTER_TOL = 1e-7
DIV_U_STEADY = 'bounded Gauss linearUpwind grad(U)'
DIV_U_TRANSIENT = 'Gauss linearUpwind grad(U)'
TRANSIENT_CORRECTORS = 3
NORMAL_TOL = 1e-6           # a slip face must be normal to its constrained axis to this (1 − |n_c|)


def is_flow(spec: dict) -> bool:
    return (spec.get('material') or {}).get('type') == 'newtonian_fluid'


def check(spec: dict) -> None:
    mat = spec.get('material') or {}
    if mat.get('type') != 'newtonian_fluid':
        raise CaseError('OpenFOAM (simpleFoam / pimpleFoam) contrasta estudios de fluido newtoniano.')
    if spec.get('mesh_source') in ('domain_2d', 'frame', 'shell'):
        raise CaseError('OpenFOAM necesita la malla 3-D del estudio.')
    if not mat.get('inertia'):
        raise CaseError('OpenFOAM resuelve Navier–Stokes (con el término convectivo): el estudio es de Stokes; '
                        'active Navier–Stokes en el material para contrastarlo.')
    if mat.get('turbulence'):
        raise CaseError('OpenFOAM: el contraste de flujo es laminar (RANS con funciones de pared distintas en cada '
                        'código: no incluido).')
    for b in spec.get('bcs') or []:
        if 'reference' in b or not ('dofs' in b or 'values' in b):
            raise CaseError(f'OpenFOAM: condición no admitida en el contraste de flujo ({b.get("label") or b}).')
        if b.get('history') and 'face_set' not in b:
            raise CaseError('OpenFOAM: una velocidad variable en el tiempo tiene que estar en una cara (no en nodos).')
    for ld in spec.get('loads') or []:
        if 'pressure' not in ld or 'face_set' not in ld:
            raise CaseError('OpenFOAM: el contraste de flujo admite presiones en caras (sin gravedad ni fuerzas de '
                            'volumen: OpenFOAM las mete en la presión de otra forma).')
    if spec.get('initial_velocity') is not None:
        raise CaseError('OpenFOAM: el contraste transitorio parte del reposo (sin campo inicial).')
    t = spec.get('time')
    if t:
        if (t.get('scheme') or 'bdf2').lower() not in ('bdf2', 'be'):
            raise CaseError('OpenFOAM: esquemas bdf2 (backward) o be (Euler).')
        if _n_steps(t) > MAX_STEPS:
            raise CaseError(f'OpenFOAM: como máximo {MAX_STEPS} pasos.')


def _n_steps(t: dict) -> int:
    t_end = float(t.get('t_end') or 0.0)
    return max(1, int(round(t_end / float(t['dt'])))) if t.get('dt') else int(t.get('n_steps') or 0)


def _table(hist, value, vector: bool) -> str:
    rows = []
    for tt, f in hist:
        v = np.asarray(value, float) * float(f)
        rows.append(f'({float(tt):.17g} ({v[0]:.17g} {v[1]:.17g} {v[2]:.17g}))' if vector
                    else f'({float(tt):.17g} {float(v):.17g})')
    return 'uniformFixedValue;\n        uniformValue table\n        (\n            ' + '\n            '.join(rows) + \
        '\n        );\n        value $internalField'


def _vec(v) -> str:
    return f'({v[0]:.17g} {v[1]:.17g} {v[2]:.17g})'


def _field_text(cls, obj, dim, internal, bcl):
    s = _hdr(cls, '0', obj) + f'dimensions {dim};\n\ninternalField uniform {internal};\n\nboundaryField\n{{\n'
    for nm, txt in bcl:
        s += f'    {nm}\n    {{\n        type {txt};\n    }}\n'
    return s + '}\n'


def _sub_triangles(f6):
    a, b, c, ab, bc, ca = (int(x) for x in f6)
    return ((a, ab, ca), (ab, b, bc), (ca, bc, c), (ab, bc, ca))


def build(mesh, spec: dict) -> dict:
    """→ {'pm', 'files', 'patches' [{name, kind, face_set, label}], 'transient', 'time', 'write_steps', 'enclosed',
    'rho', 'nu', 'notes', 'sub_parent', 'sub_type'}."""
    from app.design.services.fem import tet_batch as tb
    from app.design.services.fem.assembler import _face_tris, dirichlet, resolve_free_faces
    from app.design.services.fem.rans import SUB_TETS
    check(spec)
    if mesh.element_type != 'T10':
        raise CaseError('OpenFOAM: el fluido del kernel usa malla T10.')
    mat = spec['material']
    rho, mu = float(mat['rho']), float(mat['mu'])
    nu = mu / rho
    bcs = [dict(b) for b in spec.get('bcs') or []]
    loads = [dict(ld) for ld in spec.get('loads') or []]
    resolve_free_faces(mesh, bcs + loads)
    notes = []
    if mat.get('stabilization'):
        notes.append('El run del kernel usa SUPG (estabilización residual): OpenFOAM resuelve Galerkin FV; la '
                     'diferencia incluye la de la estabilización.')
    # kernel nodal prescription (later entries win, as the kernel's dirichlet)
    N = mesh.n_nodes
    pres = np.zeros((N, 3), bool)
    pval = np.zeros((N, 3))
    for b in bcs:
        d, v = dirichlet(mesh, [b])
        pres.ravel()[d] = True
        pval.ravel()[d] = v
    kf = tb.boundary_faces(mesh.elements)                              # (F, 6) T6, outward
    key = {tuple(sorted(int(x) for x in f[:3])): i for i, f in enumerate(kf)}
    owner = [None] * len(kf)                                           # (kind, entry index)

    def faces_of(fs):
        out = []
        for f in _face_tris(mesh, fs):
            i = key.get(tuple(sorted(int(x) for x in f[:3])))
            if i is not None:
                out.append(i)
        return out
    # 1) face-set BCs prescribing all components, 2) slip BCs, 3) pressure loads (first entry wins on a face)
    for j, b in enumerate(bcs):
        if 'face_set' in b and sorted({int(x) for x in b.get('dofs', [0, 1, 2])}) == [0, 1, 2]:
            for i in faces_of(b['face_set']):
                owner[i] = owner[i] or ('velocity', j)
    for j, b in enumerate(bcs):
        d = sorted({int(x) for x in b.get('dofs', [0, 1, 2])})
        if 'face_set' not in b or d == [0, 1, 2]:
            continue
        vals = np.asarray(b.get('values') or [0.0] * len(d), float)
        if len(d) != 1 or np.any(np.abs(vals) > 0):
            raise CaseError(f'OpenFOAM: «{b.get("label") or b["face_set"]}» prescribe {len(d)} componente(s) con '
                            'valor no nulo: solo se traduce el deslizamiento (una componente normal = 0).')
        for i in faces_of(b['face_set']):
            if owner[i] is None:
                owner[i] = ('slip', j)
    for j, ld in enumerate(loads):
        for i in faces_of(ld['face_set']):
            if owner[i] is None:
                owner[i] = ('pressure', j)
    full = pres.all(axis=1)
    for i, f in enumerate(kf):                                         # node-set velocity profiles
        if owner[i] is None and full[f].all():
            owner[i] = ('nodal', -1)
    patch_of, nodal_tris, patches, pidx = {}, {}, [], {}

    def patch_for(kind, j):
        if (kind, j) in pidx:
            return pidx[(kind, j)]
        if kind == 'free':
            name, fs, lab = 'p_outlet', '@free', 'caras libres (p = 0)'
        elif kind == 'nodal':
            name, fs, lab = 'p_nodal_velocity', None, 'velocidad nodal'
        else:
            e = bcs[j] if kind != 'pressure' else loads[j]
            fs = e['face_set']
            lab = e.get('label') or (fs if isinstance(fs, str) else f'{len(fs)} caras')
            name = _patch_name(f'{kind[0]}{j}_{fs if isinstance(fs, str) else "faces"}')
        pidx[(kind, j)] = name
        patches.append({'name': name, 'kind': kind, 'entry': j, 'face_set': fs if isinstance(fs, str) else None,
                        'label': lab})
        return name
    X = mesh.nodes
    for i, f in enumerate(kf):
        kind, j = owner[i] or ('free', -1)
        name = patch_for(kind, j)
        for t in _sub_triangles(f):
            fz = frozenset(t)
            patch_of[fz] = name
            if kind == 'slip':
                c = int(bcs[j]['dofs'][0])
                n = np.cross(X[t[1]] - X[t[0]], X[t[2]] - X[t[0]])
                n /= np.linalg.norm(n)
                if 1.0 - abs(n[c]) > NORMAL_TOL:
                    raise CaseError(f'OpenFOAM: «{bcs[j].get("label") or bcs[j]["face_set"]}» fija la componente '
                                    f'{"xyz"[c]} en caras no normales a ese eje: no es un deslizamiento.')
            elif kind == 'nodal':
                nodal_tris.setdefault(name, []).append(t)
    if any(p['kind'] == 'nodal' for p in patches) and any(b.get('history') for b in bcs):
        raise CaseError('OpenFOAM: perfiles de velocidad nodales con historia temporal no incluidos.')
    sub = mesh.elements[:, SUB_TETS].reshape(-1, 4)
    pm = poly_mesh(types.SimpleNamespace(nodes=X, elements=sub, n_nodes=N), patch_of)
    names = [p[0] for p in pm['patches']]
    patches = [p for p in patches if p['name'] in names]
    for p in patches:
        p['n_faces'] = next(n for nm, _, n in pm['patches'] if nm == p['name'])
    enclosed = not any(p['kind'] in ('pressure', 'free') for p in patches)
    # ── fields ──
    U_bc, p_bc = [], []
    for p in patches:
        nm, kind, j = p['name'], p['kind'], p['entry']
        if kind == 'velocity':
            b = bcs[j]
            v = np.asarray(b.get('values') or [0.0, 0.0, 0.0], float)
            if b.get('history'):
                u = _table(b['history'], v, True)
            else:
                u = f'fixedValue;\n        value uniform {_vec(v)}'
            U_bc.append((nm, u))
            p_bc.append((nm, 'zeroGradient'))
        elif kind == 'nodal':                    # values written after polyDualMesh, on its boundary faces
            U_bc.append((nm, 'fixedValue;\n        value uniform (0 0 0)'))
            p_bc.append((nm, 'zeroGradient'))
        elif kind == 'slip':
            U_bc.append((nm, 'slip'))
            p_bc.append((nm, 'zeroGradient'))
        elif kind == 'pressure':
            ld = loads[j]
            P = float(ld['pressure']) / rho
            U_bc.append((nm, 'zeroGradient'))
            p_bc.append((nm, _table(ld['history'], P, False) if ld.get('history')
                         else f'fixedValue;\n        value uniform {P:.17g}'))
        else:
            U_bc.append((nm, 'zeroGradient'))
            p_bc.append((nm, 'fixedValue;\n        value uniform 0'))

    field = _field_text
    files = {'0/U': field('volVectorField', 'U', '[0 1 -1 0 0 0 0]', '(0 0 0)', U_bc),
             '0/p': field('volScalarField', 'p', '[0 2 -2 0 0 0 0]', '0', p_bc),
             'constant/transportProperties': _hdr('dictionary', 'constant', 'transportProperties') +
             f'transportModel Newtonian;\n\nnu {nu:.17g};\n',
             'constant/turbulenceProperties': _hdr('dictionary', 'constant', 'turbulenceProperties') +
             'simulationType laminar;\n'}
    t = spec.get('time')
    transient = bool(t)
    funcs = ''
    for p in patches:
        if p['kind'] in ('velocity', 'nodal'):
            funcs += (f'    forces_{p["name"]}\n    {{\n        type forces;\n        libs (forces);\n'
                      f'        writeControl timeStep;\n        writeInterval 1;\n        patches ({p["name"]});\n'
                      f'        rho rhoInf;\n        rhoInf {rho:.17g};\n        CofR (0 0 0);\n        log false;\n'
                      '    }\n')
        funcs += (f'    flow_{p["name"]}\n    {{\n        type surfaceFieldValue;\n'
                  '        libs (fieldFunctionObjects);\n'
                  f'        writeControl timeStep;\n        writeInterval 1;\n        log false;\n'
                  f'        writeFields false;\n        regionType patch;\n        name {p["name"]};\n'
                  '        operation sum;\n        fields (phi);\n    }\n')
    ref = '    pRefCell 0;\n    pRefValue 0;\n' if enclosed else ''
    solvers = ('solvers\n{\n    p\n    {\n        solver GAMG;\n        smoother GaussSeidel;\n'
               '        tolerance 1e-12;\n        relTol 0.01;\n    }\n'
               '    pFinal\n    {\n        $p;\n        relTol 0;\n    }\n'
               '    "(U|UFinal)"\n    {\n        solver smoothSolver;\n        smoother symGaussSeidel;\n'
               '        tolerance 1e-13;\n        relTol 0.01;\n    }\n}\n\n')
    schemes_tail = ('gradSchemes\n{\n    default leastSquares;\n}\n\ndivSchemes\n{\n    default none;\n'
                    f'    div(phi,U) {DIV_U_TRANSIENT if transient else DIV_U_STEADY};\n'
                    '    div((nuEff*dev2(T(grad(U))))) Gauss linear;\n}\n\n'
                    'laplacianSchemes\n{\n    default Gauss linear corrected;\n}\n\n'
                    'interpolationSchemes\n{\n    default linear;\n}\n\nsnGradSchemes\n{\n    default corrected;\n}\n')
    write_steps, dt = [], None
    if transient:
        from app.design.services.fem.ns_transient import TimeSettings, output_steps
        ts = TimeSettings(t)
        dt = ts.dt
        write_steps = sorted(output_steps(ts.n_steps, ts.n_output))
        g = int(np.gcd.reduce(np.asarray(write_steps, np.int64)))
        app = 'pimpleFoam'
        ctrl = (f'application {app};\nstartFrom startTime;\nstartTime 0;\nstopAt endTime;\nendTime {ts.t_end:.17g};\n'
                f'deltaT {dt:.17g};\nwriteControl timeStep;\nwriteInterval {g};\npurgeWrite 0;\nwriteFormat ascii;\n'
                'writePrecision 12;\nwriteCompression off;\ntimeFormat general;\ntimePrecision 12;\n'
                'runTimeModifiable false;\nadjustTimeStep no;\n')
        ddt = 'backward' if ts.scheme == 'bdf2' else 'Euler'
        files['system/fvSolution'] = (_hdr('dictionary', 'system', 'fvSolution') + solvers +
                                      'PIMPLE\n{\n    momentumPredictor yes;\n'
                                      f'    nOuterCorrectors {TRANSIENT_OUTER};\n'
                                      f'    nCorrectors {TRANSIENT_CORRECTORS};\n    nNonOrthogonalCorrectors 1;\n'
                                      '    outerCorrectorResidualControl\n    {\n        "(U|p)"\n        {\n'
                                      f'            tolerance {TRANSIENT_OUTER_TOL:g};\n            relTol 0;\n'
                                      '        }\n    }\n'
                                      f'{ref}}}\n\nrelaxationFactors\n{{\n    equations\n    {{\n        ".*" 1;\n'
                                      '    }\n}\n')
        time_info = ts.to_dict()
    else:
        app = 'simpleFoam'
        ctrl = (f'application {app};\nstartFrom startTime;\nstartTime 0;\nstopAt endTime;\nendTime {STEADY_MAX_ITER};\n'
                f'deltaT 1;\nwriteControl timeStep;\nwriteInterval {STEADY_MAX_ITER};\npurgeWrite 0;\n'
                'writeFormat ascii;\nwritePrecision 12;\nwriteCompression off;\ntimeFormat general;\n'
                'timePrecision 8;\nrunTimeModifiable false;\n')
        ddt = 'steadyState'
        files['system/fvSolution'] = (_hdr('dictionary', 'system', 'fvSolution') +
                                      solvers.replace('relTol 0.01;\n    }\n    pFinal',
                                                      'relTol 0.05;\n    }\n    pFinal') +
                                      'SIMPLE\n{\n    consistent yes;\n    nNonOrthogonalCorrectors 1;\n'
                                      f'{ref}    residualControl\n    {{\n        p {STEADY_RESIDUAL:g};\n'
                                      f'        U {STEADY_RESIDUAL:g};\n    }}\n}}\n\n'
                                      'relaxationFactors\n{\n    equations\n    {\n        U 0.9;\n    }\n}\n')
        time_info = None
    files['system/controlDict'] = _hdr('dictionary', 'system', 'controlDict') + ctrl + \
        f'\nfunctions\n{{\n{funcs}}}\n'
    files['system/fvSchemes'] = _hdr('dictionary', 'system', 'fvSchemes') + \
        f'ddtSchemes\n{{\n    default {ddt};\n}}\n\n' + schemes_tail
    nodal = {nm: {'tris': np.asarray(t, np.int64), 'values': pval} for nm, t in nodal_tris.items()}
    return {'pm': pm, 'files': files, 'patches': patches, 'transient': transient, 'time': time_info,
            'write_steps': write_steps, 'dt': dt, 'enclosed': enclosed, 'rho': rho, 'nu': nu, 'mu': mu,
            'notes': notes, 'application': app, 'scheme': ddt, 'U_bc': U_bc, 'nodal': nodal, 'nodes': X}


# ── output ───────────────────────────────────────────────────────────────────────────────────────────────────────
def read_vector_field(path: str, n_cells: int) -> np.ndarray:
    with open(path, errors='replace') as fh:
        txt = fh.read()
    i = txt.index('internalField')
    rest = txt[i + len('internalField'):].lstrip()
    if rest.startswith('uniform'):
        a = rest.index('(')
        return np.tile(np.array(rest[a + 1:rest.index(')', a)].split(), float), (n_cells, 1))
    j = rest.index('(')
    k = rest.index('\n)', j)
    vals = np.array(rest[j + 1:k].replace('(', ' ').replace(')', ' ').split(), float)
    if len(vals) != 3 * n_cells:
        raise CaseError(f'OpenFOAM: {len(vals) // 3} vectores en {path}, se esperaban {n_cells}.')
    return vals.reshape(-1, 3)


def time_dirs(case: str) -> list:
    out = []
    for d in os.listdir(case):
        try:
            t = float(d)
        except ValueError:
            continue
        if t > 0 and os.path.exists(os.path.join(case, d, 'U')):
            out.append((t, d))
    return sorted(out)


def _dat(path: str) -> np.ndarray:
    rows = []
    with open(path, errors='replace') as fh:
        for ln in fh:
            if ln.startswith('#') or not ln.strip():
                continue
            rows.append([float(x) for x in ln.replace('(', ' ').replace(')', ' ').split()])
    return np.asarray(rows, float)


def read_function_objects(case: str, patches: list) -> dict:
    """{patch name: {'force': (n_t, 4) t Fx Fy Fz | None, 'flow': (n_t, 2) t Q | None}} from postProcessing."""
    out = {}
    base = os.path.join(case, 'postProcessing')
    for p in patches:
        d = {'force': None, 'flow': None}
        for kind, sub, fname in (('force', f'forces_{p["name"]}', 'force.dat'),
                                 ('flow', f'flow_{p["name"]}', 'surfaceFieldValue.dat')):
            root = os.path.join(base, sub)
            if not os.path.isdir(root):
                continue
            for tdir in sorted(os.listdir(root), key=lambda s: float(s) if s.replace('.', '', 1).isdigit() else 0):
                f = os.path.join(root, tdir, fname)
                if os.path.exists(f):
                    a = _dat(f)
                    if len(a):
                        d[kind] = a[:, :4] if kind == 'force' else a[:, :2]
        out[p['name']] = d
    return out


# ── dual mesh ────────────────────────────────────────────────────────────────────────────────────────────────────
def _foam_list(path: str) -> tuple[int, str]:
    import re
    with open(path, errors='replace') as fh:
        t = fh.read()
    t = t[t.index('}', t.index('FoamFile')) + 1:]
    t = re.sub(r'//[^\n]*', '', t)
    m = re.search(r'(\d+)\s*\(', t)
    return int(m.group(1)), t[m.end():t.rindex(')')]


def read_dual_boundary(case: str) -> dict:
    """{patch name: (n, 3) face centres} of the (dual) polyMesh written by polyDualMesh."""
    import re
    d = os.path.join(case, 'constant', 'polyMesh')
    _, b = _foam_list(os.path.join(d, 'points'))
    pts = np.array(b.replace('(', ' ').replace(')', ' ').split(), float).reshape(-1, 3)
    n, b = _foam_list(os.path.join(d, 'faces'))
    tok = re.findall(r'\(|\)|[^\s()]+', b)
    faces, i = [], 0
    while i < len(tok):                               # n(a b c …) — long faces may span lines
        k = int(tok[i])
        faces.append([int(x) for x in tok[i + 2:i + 2 + k]])
        i += 3 + k
    with open(os.path.join(d, 'boundary'), errors='replace') as fh:
        bt = fh.read()
    out = {}
    for name, body in re.findall(r'\n\s*(\w+)\s*\{([^}]*)\}', bt[bt.index('}', bt.index('FoamFile')) + 1:]):
        nf = int(re.search(r'nFaces\s+(\d+)', body).group(1))
        sf = int(re.search(r'startFace\s+(\d+)', body).group(1))
        out[name] = np.array([pts[f].mean(axis=0) for f in faces[sf:sf + nf]]).reshape(-1, 3)
    return out


def boundary_cells(case: str, n_cells: int) -> np.ndarray:
    """Mask of the cells owning a boundary face (the interior contrast leaves them out: half cells at walls and
    pressure inlets carry the boundary scheme's own error)."""
    import re
    d = os.path.join(case, 'constant', 'polyMesh')
    _, b = _foam_list(os.path.join(d, 'owner'))
    own = np.array(b.split(), int)
    with open(os.path.join(d, 'boundary'), errors='replace') as fh:
        bt = fh.read()
    starts = [int(x) for x in re.findall(r'startFace\s+(\d+)', bt)]
    mask = np.zeros(n_cells, bool)
    if starts:
        mask[own[min(starts):]] = True
    return mask


def nodal_patch_values(nodes, tris, pval, centres) -> np.ndarray:
    """Prescribed velocity at the dual faces' centres: linear on the kernel's boundary sub-triangle nearest to each
    centre (barycentric of the projection, clipped)."""
    A, B, C = nodes[tris[:, 0]], nodes[tris[:, 1]], nodes[tris[:, 2]]
    out = np.zeros((len(centres), 3))
    cen = (A + B + C) / 3.0
    from scipy.spatial import cKDTree
    _, cand = cKDTree(cen).query(centres, k=min(8, len(tris)))
    cand = np.atleast_2d(cand)
    for i, x in enumerate(centres):
        best, bw, bd = None, None, np.inf
        for t in cand[i]:
            e0, e1 = B[t] - A[t], C[t] - A[t]
            M = np.array([[e0 @ e0, e0 @ e1], [e0 @ e1, e1 @ e1]])
            r = np.linalg.solve(M, [e0 @ (x - A[t]), e1 @ (x - A[t])])
            w = np.array([1 - r.sum(), r[0], r[1]])
            wc = np.clip(w, 0, None)
            wc /= wc.sum()
            dist = np.linalg.norm(wc[0] * A[t] + wc[1] * B[t] + wc[2] * C[t] - x)
            if dist < bd:
                best, bw, bd = t, wc, dist
        out[i] = bw @ pval[tris[best]]
    return out


DUAL_FEATURE_ANGLE = 80
DUAL_COMMAND = (f'polyDualMesh {DUAL_FEATURE_ANGLE} -overwrite && postProcess -func writeCellCentres -time 0 && '
                'postProcess -func writeCellVolumes -time 0')


# ── run + result ─────────────────────────────────────────────────────────────────────────────────────────────────
def run(model: dict, work: str, run_case) -> dict:
    """Writes the sub-tet case, converts it to its polyhedral dual (``polyDualMesh``: one cell per kernel node, far
    better orthogonality than the tets — a plane Poiseuille flow on the sub-tets themselves was +9.5 % off in flow
    rate, first order, on the dual +0.8 %), writes the node-set velocity profiles on the dual boundary faces, runs the
    solver → {'times', 'U' [(nc,3)], 'p' [(nc,)] Pa, 'C' (nc,3), 'V' (nc,), 'fo', 'info'}."""
    from .case import read_scalar_field, write_case
    write_case(model['pm'], model['files'], work)
    dual = run_case(work, app=DUAL_COMMAND)
    C = read_vector_field(os.path.join(work, '0', 'C'), _n_cells(work))
    V = read_scalar_field(os.path.join(work, '0', 'V'), len(C))
    if model['nodal']:
        bnd = read_dual_boundary(work)
        bcl = []
        for nm, txt in model['U_bc']:
            nd = model['nodal'].get(nm)
            if nd is not None and nm in bnd:
                vals = nodal_patch_values(model['nodes'], nd['tris'], nd['values'], bnd[nm])
                txt = (f'fixedValue;\n        value nonuniform List<vector> {len(vals)}\n        (\n'
                       + ''.join(f'            {_vec(v)}\n' for v in vals) + '        )')
            bcl.append((nm, txt))
        with open(os.path.join(work, '0', 'U'), 'w', newline='\n', encoding='ascii') as fh:
            fh.write(_field_text('volVectorField', 'U', '[0 1 -1 0 0 0 0]', '(0 0 0)', bcl))
    for extra in ('C', 'Cx', 'Cy', 'Cz', 'V'):                       # not fields of the solve
        try:
            os.remove(os.path.join(work, '0', extra))
        except OSError:
            pass
    info = run_case(work, app=model['application'])
    info['wall_s'] += dual['wall_s']
    info['dual_wall_s'] = dual['wall_s']
    nc = len(C)
    dirs = time_dirs(work)
    if not dirs:
        raise CaseError('OpenFOAM no escribió ningún campo U.')
    if model['transient']:
        want = {int(s) for s in model['write_steps']}
        dirs = [(t, d) for t, d in dirs if int(round(t / model['dt'])) in want]
        if len(dirs) != len(want):
            raise CaseError(f'OpenFOAM escribió {len(dirs)} de los {len(want)} instantes de salida del kernel.')
    else:
        dirs = dirs[-1:]
    U = [read_vector_field(os.path.join(work, d, 'U'), nc) for _, d in dirs]
    p = [read_scalar_field(os.path.join(work, d, 'p'), nc) * model['rho'] for _, d in dirs]
    return {'times': [t for t, _ in dirs], 'U': U, 'p': p, 'C': C, 'V': V, 'boundary': boundary_cells(work, nc),
            'fo': read_function_objects(work, model['patches']), 'info': info}


def _n_cells(case: str) -> int:
    with open(os.path.join(case, 'constant', 'polyMesh', 'owner'), errors='replace') as fh:
        head = fh.read(2000)
    import re
    m = re.search(r'nCells:\s*(\d+)', head)
    if m:
        return int(m.group(1))
    _, b = _foam_list(os.path.join(case, 'constant', 'polyMesh', 'owner'))
    return int(np.array(b.split(), int).max()) + 1


def kernel_flow(path: str) -> dict | None:
    """Kernel fluid run from its HDF5: {'times' | None, 'V' (n_t, N, 3) m/s, 'P' (n_t, N) Pa, 'summary'}."""
    import json
    import h5py
    with h5py.File(path, 'r') as f:
        if 'fields/x_vx' not in f:
            return None
        summ = json.loads(f.attrs['summary_json']) if 'summary_json' in f.attrs else {}
        g = f['fields/x_vx']
        if 'final_step' in g.attrs:
            steps = [f'step_{i}' for i in range(int(g.attrs['final_step']) + 1)]
        else:
            steps = ['step_0']
        times = [float(t) for t in g.attrs['times']] if 'times' in g.attrs else None
        V = np.stack([np.stack([f[f'fields/x_v{c}/{s}'][:] for c in 'xyz'], axis=1) for s in steps]) / 1e3
        P = np.stack([f[f'fields/x_p/{s}'][:] for s in steps])
    return {'times': times, 'V': V, 'P': P, 'summary': summ}


def kernel_from_result(res: dict) -> dict:
    """Same dict from an in-memory kernel result (tests / hito)."""
    ser = res.get('time_series')
    ex = res['extra_fields']
    if ser:
        V = np.stack([ser['fields'][f'v{c}'] for c in 'xyz'], axis=2) / 1e3
        return {'times': ser['times'], 'V': V, 'P': np.asarray(ser['fields']['p']), 'summary': res['summary']}
    V = np.column_stack([ex[f'v{c}'] for c in 'xyz'])[None] / 1e3
    return {'times': None, 'V': V, 'P': np.asarray(ex['p'])[None], 'summary': res['summary']}


class _AtCells:
    """Kernel P2 field at the FV cell centroids (shape functions of the element holding each centroid)."""

    def __init__(self, mesh, C):
        from app.design.services.post.compare import locate, shape_values
        el, L, _ = locate(mesh.nodes, mesh.elements, C)
        self.conn = mesh.elements[el]
        self.N = shape_values(L, mesh.elements.shape[1])

    def __call__(self, f):
        return np.einsum('cj,cj...->c...', self.N, f[self.conn])


def to_nodes_from_cells(nodes, C, vals, k: int = 12) -> np.ndarray:
    """Cell values → nodes: per node, least-squares linear fit over its k nearest cell centroids (exact for linear
    fields; the dual cells are numbered in their own order, not by node)."""
    from scipy.spatial import cKDTree
    from .case import _lsq_fit
    k = min(k, len(C))
    _, idx = cKDTree(C).query(nodes, k=k)
    nn = len(nodes)
    node = np.repeat(np.arange(nn), k)
    val, _ = _lsq_fit(nodes, C, vals, node, idx.ravel(), nn)
    return val


def _contrast_state(at, vol, enclosed, vf, pf, vk_nodes, pk_nodes, inner=None):
    vk, pk = at(vk_nodes), at(pk_nodes)
    dv = np.linalg.norm(vf - vk, axis=1)
    vmax = float(np.linalg.norm(vk, axis=1).max()) or 1.0
    off = float(np.sum((pf - pk) * vol) / vol.sum()) if enclosed else 0.0
    dp = pf - off - pk
    prng = float(np.ptp(pk)) or 1.0
    inner = np.ones(len(vf), bool) if inner is None or not inner.any() else inner
    return {'max_v_kernel_m_s': vmax, 'max_v_foam_m_s': float(np.linalg.norm(vf, axis=1).max()),
            'max_abs_dv_m_s': float(dv.max()), 'rel_dv': float(dv.max()) / vmax,
            'rel_rms_dv': float(np.sqrt(np.sum(dv ** 2 * vol) / vol.sum())) / vmax,
            'rel_dv_interior': float(dv[inner].max()) / vmax,
            'rel_dp_interior': float(np.abs(dp[inner]).max()) / prng, 'n_interior_cells': int(inner.sum()),
            'p_range_kernel_pa': prng, 'max_abs_dp_pa': float(np.abs(dp).max()),
            'rel_dp': float(np.abs(dp).max()) / prng,
            'rel_rms_dp': float(np.sqrt(np.sum(dp ** 2 * vol) / vol.sum())) / prng, 'pressure_offset_pa': off}, off


def build_result(mesh, model: dict, foam: dict, kernel: dict | None, adapter_version: int) -> dict:
    """OpenFOAM fields on the kernel's nodes + the contrast at the FV cell centroids (kernel field by its P2 shape
    functions), flow rates and forces per face set."""
    from app.design.services.traceability.hasher import array_hash, mesh_hash
    N = mesh.n_nodes
    C, vol = foam['C'], foam['V']
    nc = len(C)
    transient = model['transient']

    def nodal(vals):
        return to_nodes_from_cells(mesh.nodes, C, vals)
    VN = [np.column_stack([nodal(U[:, c]) for c in range(3)]) for U in foam['U']]
    PN = [nodal(p) for p in foam['p']]
    vf, pf = foam['U'][-1], foam['p'][-1]
    info = foam['info']
    flows, forces = [], []
    for p in model['patches']:
        d = foam['fo'].get(p['name']) or {}
        if d.get('flow') is not None:
            flows.append({'face_set': p['face_set'] or p['name'], 'label': p['label'], 'kind': p['kind'],
                          'flow_m3_s': float(d['flow'][-1, 1])})
        if d.get('force') is not None:
            forces.append({'face_set': p['face_set'] or p['name'], 'label': p['label'],
                           'force_N': [float(x) for x in d['force'][-1, 1:4]],
                           'curve': d['force'][::max(1, len(d['force']) // 500)].tolist() if transient else None})
    extra = {'vmag': np.linalg.norm(VN[-1], axis=1) * 1e3, 'vx': VN[-1][:, 0] * 1e3, 'vy': VN[-1][:, 1] * 1e3,
             'vz': VN[-1][:, 2] * 1e3, 'p': PN[-1]}
    fields = [{'key': 'vmag', 'label': '|v| velocidad (OpenFOAM)', 'unit': 'mm/s'},
              {'key': 'vx', 'label': 'vx (OpenFOAM)', 'unit': 'mm/s'},
              {'key': 'vy', 'label': 'vy (OpenFOAM)', 'unit': 'mm/s'},
              {'key': 'vz', 'label': 'vz (OpenFOAM)', 'unit': 'mm/s'},
              {'key': 'p', 'label': 'Presión (OpenFOAM)', 'unit': 'Pa'}]
    series = None
    if transient:
        for f_ in fields:
            f_['series'] = True
        series = {'times': foam['times'], 'fields': {
            'vmag': np.stack([np.linalg.norm(v, axis=1) * 1e3 for v in VN]),
            'vx': np.stack([v[:, 0] * 1e3 for v in VN]), 'vy': np.stack([v[:, 1] * 1e3 for v in VN]),
            'vz': np.stack([v[:, 2] * 1e3 for v in VN]), 'p': np.stack(PN)}}
    s = {'physics': ['fluid'], 'n_nodes': N, 'n_elements': mesh.n_elements, 'n_dof': 4 * nc,
         'element_type': mesh.element_type, 'converged': True, 'final_residual': None,
         'n_iterations': info.get('steady_iterations') or len(foam['times']), 'solver_method': 'openfoam',
         'wall_time_s': round(info['wall_s'], 3), 'material_model': 'newtonian_fluid',
         'mesh_hash': mesh_hash(mesh.nodes, mesh.elements),
         'result_hash': array_hash(np.concatenate([vf.ravel(), pf])),
         'fluid': {'model': 'navier_stokes', 'mu': model['mu'], 'rho': model['rho'],
                   'max_velocity_m_s': float(np.linalg.norm(vf, axis=1).max()),
                   'min_pressure_pa': float(pf.min()), 'max_pressure_pa': float(pf.max()),
                   'flow_rates': [{k: f[k] for k in ('face_set', 'label', 'flow_m3_s')} for f in flows],
                   'forces': [{k: f[k] for k in ('face_set', 'label', 'force_N')} for f in forces]},
         'openfoam': {'version': info.get('version'), 'wall_s': info['wall_s'], 'command': info.get('command'),
                      'solver': model['application'], 'cells': nc, 'mesh': 'polyDualMesh',
                      'sub_tets': len(model['pm']['volumes']), 'scheme': model['scheme'], 'dt': model['dt'],
                      'steady_iterations': info.get('steady_iterations'),
                      'steady_converged': info.get('steady_converged'), 'enclosed': model['enclosed'],
                      'patches': [{k: p[k] for k in ('name', 'kind', 'label', 'face_set')} for p in model['patches']],
                      'notes': model['notes'], 'adapter_version': adapter_version},
         'extra_fields': fields}
    if transient:
        s['fluid']['transient'] = {'times': foam['times'], 'dt': model['dt'], 'scheme': model['time']['scheme'],
                                   'n_steps': model['time']['n_steps'],
                                   'forces': [{'label': f['label'], 'face_set': f['face_set'], 'curve': f['curve'],
                                               'final_N': f['force_N']} for f in forces]}
    warnings = list(model['notes'])
    if not transient and not info.get('steady_converged'):
        s['converged'] = False
        warnings.append(f'OpenFOAM no alcanzó el residuo {STEADY_RESIDUAL:g} en {STEADY_MAX_ITER} iteraciones SIMPLE: '
                        'el contraste usa la última iteración.')
    if kernel is not None:
        at = _AtCells(mesh, C)
        inner = ~foam['boundary'] if foam.get('boundary') is not None else None
        c, off = _contrast_state(at, vol, model['enclosed'], vf, pf, kernel['V'][-1], kernel['P'][-1], inner)
        c['kind'] = 'flow'
        c['enclosed'] = model['enclosed']
        if transient and kernel['times']:
            kt = np.asarray(kernel['times'], float)              # the kernel's series starts at t = 0: pair by time
            per = []
            for i, t in enumerate(foam['times']):
                j = int(np.argmin(np.abs(kt - t)))
                if abs(kt[j] - t) <= 1e-6 * max(abs(t), model['dt'] or 1.0):
                    per.append(_contrast_state(at, vol, model['enclosed'], foam['U'][i], foam['p'][i],
                                               kernel['V'][j], kernel['P'][j], inner)[0])
            c['n_series_compared'] = len(per)
            per = per or [c]
            c['max_rel_dv_series'] = max(r['rel_dv'] for r in per)
            c['max_rel_dp_series'] = max(r['rel_dp'] for r in per)
        kf = kernel['summary'].get('fluid') or {}
        kflows = {str(f.get('face_set')): f for f in kf.get('flow_rates') or []}
        rows = []
        for f in flows:
            k = kflows.get(str(f['face_set']))
            if k is not None:
                rows.append({'face_set': f['face_set'], 'label': f['label'], 'q_kernel_m3_s': k['flow_m3_s'],
                             'q_foam_m3_s': f['flow_m3_s']})
        qs = max([abs(r['q_kernel_m3_s']) for r in rows] + [1e-300])
        for r in rows:
            r['rel_dq'] = (r['q_foam_m3_s'] - r['q_kernel_m3_s']) / qs
        c['flows'] = rows
        kforces = {str(f['face_set']): f for f in (kf.get('forces') or (kf.get('transient') or {}).get('forces') or [])}
        frows = []
        for f in forces:
            k = kforces.get(str(f['face_set']))
            if k is None:
                continue
            fk = np.asarray(k.get('force_N') or k.get('final_N'), float)
            ff = np.asarray(f['force_N'], float)
            frows.append({'face_set': f['face_set'], 'label': f['label'], 'force_kernel_N': fk.tolist(),
                          'force_foam_N': ff.tolist(),
                          'rel_df': float(np.linalg.norm(ff - fk) / max(np.linalg.norm(fk), 1e-300))})
        c['forces'] = frows
        if not frows and forces:
            c['forces_note'] = 'El run del kernel no guarda las fuerzas por cara (anterior a este contraste): repítalo.'
        s['contrast'] = c
        extra['dv'] = np.linalg.norm(VN[-1] - kernel['V'][-1], axis=1) * 1e3
        extra['dp'] = PN[-1] - off - kernel['P'][-1]
        fields += [{'key': 'dv', 'label': '|Δv| OpenFOAM − kernel', 'unit': 'mm/s'},
                   {'key': 'dp', 'label': 'Δp OpenFOAM − kernel', 'unit': 'Pa'}]
    if warnings:
        s['warnings'] = warnings
    return {'velocity': VN[-1], 'pressure': PN[-1], 'extra_fields': extra, 'time_series': series,
            'surface_triangles': mesh.extract_surface_triangles(), 'nodes': mesh.nodes.tolist(),
            'elements': mesh.elements.tolist(), 'summary': s,
            'solve_info': {'method': 'openfoam', 'converged': s['converged'], 'final_residual': None}}
