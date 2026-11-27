"""OpenFOAM case of a transport study (FASE 10.8), DB-free: polyMesh from the study tets, scalarTransportFoam setup,
field reader.

Contrast of the advection–diffusion–reaction module (FASE 10.1 / 10.2) with OpenFOAM's ``scalarTransportFoam``
(cell-centred finite volumes): ∂T/∂t + ∇·(φT) − ∇·(D∇T) = S + Sp T, one case per species.

* Mesh: the study's tets (corner nodes; T10 mids dropped — straight faces) written as an OpenFOAM ``polyMesh``: every
  tet is a cell, internal faces in upper-triangular order (owner < neighbour, sorted), boundary triangles grouped in
  patches = the face sets used by conditions (first condition wins on a triangle), the rest ``walls``.
* Velocity: uniform ``velocity`` [m/s] only (U written uniform; the solver builds φ = flux(U) — exactly divergence-free
  for a uniform field). Velocity from a run → CaseError (a cell-averaged nodal field is not discretely solenoidal).
* Conditions: ``concentration`` → fixedValue; ``species_flux`` q (into the body) → fixedGradient q / D; free faces →
  zeroGradient (the FEM natural condition: no diffusive flux); ``species_source`` → fvOptions semiImplicitSource Su
  (specific); ``point_source`` → semiImplicitSource absolute in the cell holding the point; decay λ → a
  ``scalarCodedSource`` ``eqn -= fvm::Sp(λ, T)``: ESI's semiImplicitSource adds ``fvm::SuSp(Sp, T)`` on the right-hand
  side, so a sink (Sp < 0) is lagged explicitly — a steady problem without a fixed-value face was singular (PBiCGStab
  NaN) and decay only converged through the corrector loop. Coded sources compile with wmake (~10 s per case) and
  OpenFOAM refuses them as root: the Docker command runs the case as an unprivileged user.
  ``exchange``, reactions between species, porous media, histories → CaseError.
* Time: steady → ``steadyState`` (the linear problem in one solve, non-orthogonal correctors); transient → ``backward``
  (BDF2, the kernel's default) or ``Euler`` (kernel 'be'), Δt = t_end / n_steps, every step written.
* Schemes: div(phi,T) ``Gauss linearUpwind grad(T)`` (second order), laplacian ``Gauss linear corrected``, gradients
  ``leastSquares`` (exact for linear fields on tets; Gauss linear left 1.4e-2 on a linear profile). The non-orthogonal
  correction is deferred and converges linearly (linear solver GAMG / GaussSeidel to 1e-11: PBiCGStab / DILU broke
  down to NaN on a 48K-cell closed box with a point source, at any tolerance): steady = pseudo-iterations (``steadyState``, one solve each,
  relTol 0.05, ≤ ``STEADY_MAX_ITER``) until the initial residual < ``STEADY_RESIDUAL`` (``residualControl``; one
  step with 60 correctors at tolerance 1e-11 took 235 s on 48K cells), transient = ``TRANSIENT_CORRECTORS``
  correctors per step.
"""
from __future__ import annotations

import os
import types

import numpy as np

MAX_CELLS = 2_000_000
MAX_STEPS = 5_000
STEADY_MAX_ITER = 2000
STEADY_RESIDUAL = 1e-10
DECAY = '''decay
{
    type            scalarCodedSource;
    selectionMode   all;
    fields          (T);
    name            caeDecay;
    codeInclude
    #{
        #include "fvm.H"
    #};
    codeAddSup
    #{
        eqn -= fvm::Sp(dimensionedScalar(dimless/dimTime, LAMBDA), eqn.psi());
    #};
    codeCorrect
    #{
    #};
    codeConstrain
    #{
    #};
}
'''
TRANSIENT_CORRECTORS = 3


class CaseError(ValueError):
    pass


HEADER = """FoamFile
{{
    version     2.0;
    format      ascii;
    class       {cls};
    location    "{loc}";
    object      {obj};
}}
"""


def _hdr(cls, loc, obj):
    return HEADER.format(cls=cls, loc=loc, obj=obj)


# ── mesh ─────────────────────────────────────────────────────────────────────────────────────────────────────────
TET_FACES = ((1, 2, 3), (0, 3, 2), (0, 1, 3), (0, 2, 1))   # outward for positively oriented tets (opposite vertex i)


def poly_mesh(mesh, patch_of_face: dict) -> dict:
    """{'points', 'faces' (F,3), 'owner', 'neighbour', 'patches' [(name, start, n)], 'centres', 'volumes',
    'nodes_used'}. ``patch_of_face``: frozenset(boundary triangle corners) → patch name."""
    el = np.asarray(mesh.elements[:, :4], np.int64)
    used = np.unique(el)
    remap = -np.ones(mesh.n_nodes, np.int64)
    remap[used] = np.arange(len(used))
    P = mesh.nodes[used]
    E = remap[el]
    X = P[E]
    vol = np.einsum('ij,ij->i', X[:, 1] - X[:, 0], np.cross(X[:, 2] - X[:, 0], X[:, 3] - X[:, 0])) / 6.0
    neg = vol < 0
    if neg.any():                                          # orient every tet positively
        E[neg] = E[neg][:, [0, 2, 1, 3]]
        vol = np.abs(vol)
    m = len(E)
    if m > MAX_CELLS:
        raise CaseError(f'OpenFOAM: {m:,} celdas (máximo {MAX_CELLS:,}).')
    F = np.concatenate([E[:, list(f)] for f in TET_FACES])            # (4m, 3), outward of its cell
    cell = np.tile(np.arange(m), 4)
    key = np.sort(F, axis=1)
    order = np.lexsort(key.T[::-1])
    ks = key[order]
    same = np.all(ks[1:] == ks[:-1], axis=1)
    first = np.ones(len(ks), bool)
    first[1:] = ~same
    grp = np.cumsum(first) - 1
    counts = np.bincount(grp)
    if counts.max() > 2:
        raise CaseError('OpenFOAM: malla no conforme (una cara compartida por más de dos tetraedros).')
    idx_first = order[first]
    internal_g = np.flatnonzero(counts == 2)
    a = order[np.flatnonzero(first)[internal_g]]
    b = order[np.flatnonzero(first)[internal_g] + 1]
    ca, cb = cell[a], cell[b]
    own = np.minimum(ca, cb)
    nei = np.maximum(ca, cb)
    fint = np.where((ca < cb)[:, None], F[a], F[b])          # face as seen (outward) from the owner
    so = np.lexsort((nei, own))
    own, nei, fint = own[so], nei[so], fint[so]
    bnd_g = np.flatnonzero(counts == 1)
    bi = idx_first[bnd_g]
    fb, cbnd = F[bi], cell[bi]
    names = []
    pat = []
    inv = used
    for t in fb:
        name = patch_of_face.get(frozenset(inv[t].tolist()), 'walls')
        pat.append(name)
        if name not in names:
            names.append(name)
    names = [n for n in names if n != 'walls'] + (['walls'] if 'walls' in names else [])
    pat = np.asarray(pat)
    faces = [fint]
    owner = [own]
    patches = []
    start = len(fint)
    for n in names:
        sel = np.flatnonzero(pat == n)
        faces.append(fb[sel])
        owner.append(cbnd[sel])
        patches.append((n, start, len(sel)))
        start += len(sel)
    cen = X.mean(1) if not neg.any() else P[E].mean(1)
    return {'points': P, 'faces': np.concatenate(faces), 'owner': np.concatenate(owner), 'neighbour': nei,
            'patches': patches, 'centres': cen, 'volumes': vol, 'cells': E, 'nodes_used': used}


def _write_list(fh, items, fmt):
    fh.write(f'{len(items)}\n(\n')
    for it in items:
        fh.write(fmt(it) + '\n')
    fh.write(')\n')


def write_mesh(pm: dict, case: str) -> None:
    d = os.path.join(case, 'constant', 'polyMesh')
    os.makedirs(d, exist_ok=True)
    nc = len(pm['volumes'])
    with open(os.path.join(d, 'points'), 'w', newline='\n') as fh:
        fh.write(_hdr('vectorField', 'constant/polyMesh', 'points'))
        _write_list(fh, pm['points'], lambda p: f'({p[0]:.17g} {p[1]:.17g} {p[2]:.17g})')
    with open(os.path.join(d, 'faces'), 'w', newline='\n') as fh:
        fh.write(_hdr('faceList', 'constant/polyMesh', 'faces'))
        _write_list(fh, pm['faces'], lambda f: f'3({f[0]} {f[1]} {f[2]})')
    note = f'note "nPoints:{len(pm["points"])} nCells:{nc} nFaces:{len(pm["faces"])} nInternalFaces:{len(pm["neighbour"])}";'
    for name, data in (('owner', pm['owner']), ('neighbour', pm['neighbour'])):
        with open(os.path.join(d, name), 'w', newline='\n') as fh:
            fh.write(_hdr('labelList', 'constant/polyMesh', name).replace('}\n', f'    {note}\n}}\n', 1))
            _write_list(fh, data, str)
    with open(os.path.join(d, 'boundary'), 'w', newline='\n') as fh:
        fh.write(_hdr('polyBoundaryMesh', 'constant/polyMesh', 'boundary'))
        fh.write(f'{len(pm["patches"])}\n(\n')
        for name, start, n in pm['patches']:
            typ = 'wall' if name == 'walls' else 'patch'
            fh.write(f'    {name}\n    {{\n        type {typ};\n        nFaces {n};\n        startFace {start};\n    }}\n')
        fh.write(')\n')


# ── case ─────────────────────────────────────────────────────────────────────────────────────────────────────────
def _patch_name(face_set) -> str:
    s = ''.join(c if c.isalnum() else '_' for c in str(face_set))
    return ('p_' + s)[:60]


def check(spec: dict) -> None:
    mat = spec.get('material') or {}
    if mat.get('type') != 'scalar_transport':
        raise CaseError('OpenFOAM (scalarTransportFoam) contrasta estudios de transporte de especies.')
    if spec.get('mesh_source') in ('domain_2d', 'frame', 'shell'):
        raise CaseError('OpenFOAM necesita la malla 3-D del estudio.')
    v = mat.get('velocity')
    if not isinstance(v, (list, tuple)) or len(v) != 3:
        raise CaseError('OpenFOAM: el contraste usa velocidad uniforme (la de un run no es discretamente '
                        'solenoidal en celdas).')
    if mat.get('porous') or mat.get('reactions') or mat.get('reaction'):
        raise CaseError('OpenFOAM: medio poroso y reacciones entre especies no incluidos en el contraste.')
    for c in list(spec.get('bcs') or []) + list(spec.get('loads') or []):
        if c.get('history'):
            raise CaseError('OpenFOAM: condiciones variables en el tiempo (history) no incluidas.')
        if 'exchange' in c:
            raise CaseError('OpenFOAM: intercambio (Robin) no incluido en el contraste.')
    t = spec.get('time')
    if t:
        if float(t.get('dt_growth', 1.0) or 1.0) != 1.0:
            raise CaseError('OpenFOAM: paso de tiempo constante (sin dt_growth).')
        if t.get('scheme', 'bdf2') not in ('bdf2', 'be'):
            raise CaseError('OpenFOAM: esquemas bdf2 (backward) o be (Euler).')
        if int(t.get('n_steps', 0)) > MAX_STEPS:
            raise CaseError(f'OpenFOAM: como máximo {MAX_STEPS} pasos.')


def build(mesh, spec: dict) -> dict:
    """→ {'pm', 'species': [{'name', 'files': {path: text}}], 'transient', 'times'}."""
    from app.design.services.fem.assembler import _face_tris
    from app.design.services.fem.transport import TransportModel, initial_field
    check(spec)
    mat = spec['material']
    model = TransportModel(mat)
    bcs, loads = spec.get('bcs') or [], spec.get('loads') or []
    patch_of = {}
    patch_sets = {}
    for c in bcs + loads:
        if 'face_set' in c and ('concentration' in c or 'species_flux' in c):
            name = _patch_name(c['face_set'])
            patch_sets[name] = c['face_set']
            for t in _face_tris(mesh, c['face_set']):
                patch_of.setdefault(frozenset(int(x) for x in t[:3]), name)
        elif ('concentration' in c or 'species_flux' in c) and 'face_set' not in c:
            raise CaseError('OpenFOAM: concentración / flujo sobre caras (face_set), no sobre nodos.')
    pm = poly_mesh(mesh, patch_of)
    present = {n for n, _, k in pm['patches'] if k}
    v = np.asarray(mat['velocity'], float)
    time = spec.get('time')
    transient = bool(time)
    if transient:
        t_end, n = float(time['t_end']), int(time['n_steps'])
        dt = t_end / n
        ddt = 'backward' if time.get('scheme', 'bdf2') == 'bdf2' else 'Euler'
        n_out = max(1, min(int(time.get('n_output', min(n, 50))), n))     # = the kernel's output count
        every = n // n_out if n % n_out == 0 else 1
    else:
        t_end, dt, ddt, every = float(STEADY_MAX_ITER), 1.0, 'steadyState', STEADY_MAX_ITER
    for name, fs in patch_sets.items():          # a species flux on a face the flow crosses: FV adds phi c there
        if name in present and any('species_flux' in c and c.get('face_set') == fs for c in loads):
            sel = [f for f in pm['patches'] if f[0] == name][0]
            F = pm['points'][pm['faces'][sel[1]:sel[1] + sel[2]]]
            S = 0.5 * np.cross(F[:, 1] - F[:, 0], F[:, 2] - F[:, 0])
            if np.abs(S @ v).max() > 1e-9 * (np.linalg.norm(v) * np.linalg.norm(S, axis=1).max() + 1e-300):
                raise CaseError(f'OpenFOAM: flujo de especie en «{fs}», que atraviesa la corriente (el término '
                                'advectivo de entrada difiere entre las formulaciones): solo en caras sin flujo normal.')
    pseudo = types.SimpleNamespace(nodes=pm['centres'], n_nodes=len(pm['centres']))
    c0 = initial_field(pseudo, model, mat.get('initial'))
    nc = len(pm['volumes'])
    out = []
    for s, spc in enumerate(model.species):
        D = spc['D']
        f = {}
        f['constant/transportProperties'] = _hdr('dictionary', 'constant', 'transportProperties') + f'DT {D:.17g};\n'
        bf = []
        for name in [n for n, _, k in pm['patches']]:
            spec_bc = None
            for c in bcs + loads:
                if c.get('face_set') is not None and _patch_name(c['face_set']) == name and \
                        model.index(c.get('species')) == s:
                    spec_bc = c
                    break
            if spec_bc is None or name == 'walls':
                bf.append(f'    {name}\n    {{\n        type zeroGradient;\n    }}')
            elif 'concentration' in spec_bc:
                val = float(spec_bc['concentration'])
                bf.append(f'    {name}\n    {{\n        type fixedValue;\n        value uniform {val:.17g};\n    }}')
            else:
                if D <= 0:
                    raise CaseError('OpenFOAM: un flujo de especie necesita D > 0.')
                g = float(spec_bc['species_flux']) / D
                bf.append(f'    {name}\n    {{\n        type fixedGradient;\n        gradient uniform {g:.17g};\n    }}')
        cs = c0[s * nc:(s + 1) * nc]
        internal = (f'uniform {cs[0]:.17g}' if np.ptp(cs) == 0 else
                    'nonuniform List<scalar>\n' + f'{nc}\n(\n' + '\n'.join(f'{x:.17g}' for x in cs) + '\n)')
        f['0/T'] = (_hdr('volScalarField', '0', 'T') + 'dimensions [0 0 0 0 0 0 0];\n'
                    f'internalField {internal};\nboundaryField\n{{\n' + '\n'.join(bf) + '\n}\n')
        f['0/U'] = (_hdr('volVectorField', '0', 'U') + 'dimensions [0 1 -1 0 0 0 0];\n'
                    f'internalField uniform ({v[0]:.17g} {v[1]:.17g} {v[2]:.17g});\nboundaryField\n{{\n'
                    + '\n'.join(f'    {n}\n    {{\n        type fixedValue;\n        value uniform ({v[0]:.17g} '
                                f'{v[1]:.17g} {v[2]:.17g});\n    }}' for n, _, _ in pm['patches']) + '\n}\n')
        opts = []
        lam = spc['decay']
        su = sum(float(ld['species_source']) for ld in loads if 'species_source' in ld and model.index(ld.get('species')) == s)
        if su != 0:
            opts.append(('volumeSource', 'all', None, 'specific', su, 0.0))
        for k, ld in enumerate(loads):
            if 'point_source' in ld and model.index(ld.get('species')) == s:
                p = ld['point_source']
                opts.append((f'pointSource{k}', 'points', p['point'], 'absolute', float(p['rate']), 0.0))
        fvo = []
        for name, sel, pt, mode, su_, sp_ in opts:
            selection = ('        selectionMode   all;\n' if sel == 'all' else
                         f'        selectionMode   points;\n        points          (({pt[0]:.17g} {pt[1]:.17g} '
                         f'{pt[2]:.17g}));\n')
            fvo.append(f'{name}\n{{\n    type            scalarSemiImplicitSource;\n'
                       f'    volumeMode      {mode};\n{selection.replace("        ", "    ")}'
                       f'    sources\n    {{\n        T\n        {{\n            explicit {su_:.17g};\n'
                       f'            implicit {sp_:.17g};\n        }}\n    }}\n}}\n')
        if lam > 0:                              # implicit sink: semiImplicitSource would lag it (see above)
            fvo.append(DECAY.replace('LAMBDA', f'{lam:.17g}'))
        if fvo:
            f['system/fvOptions'] = _hdr('dictionary', 'system', 'fvOptions') + '\n'.join(fvo)
        n_steps = int(round(t_end / dt))
        f['system/controlDict'] = (_hdr('dictionary', 'system', 'controlDict') +
                                   'application scalarTransportFoam;\nstartFrom startTime;\nstartTime 0;\n'
                                   f'stopAt endTime;\nendTime {t_end:.17g};\ndeltaT {dt:.17g};\n'
                                   f'writeControl timeStep;\nwriteInterval {every};\npurgeWrite 0;\nwriteFormat ascii;\n'
                                   'writePrecision 15;\nwriteCompression off;\ntimeFormat general;\n'
                                   'timePrecision 15;\nrunTimeModifiable false;\n')
        div = 'Gauss linearUpwind grad(T)' if np.linalg.norm(v) > 0 else 'Gauss linear'
        f['system/fvSchemes'] = (_hdr('dictionary', 'system', 'fvSchemes') +
                                 f'ddtSchemes\n{{\n    default {ddt};\n}}\n'
                                 'gradSchemes\n{\n    default leastSquares;\n}\n'
                                 f'divSchemes\n{{\n    default none;\n    div(phi,T) {div};\n}}\n'
                                 'laplacianSchemes\n{\n    default Gauss linear corrected;\n}\n'
                                 'interpolationSchemes\n{\n    default linear;\n}\n'
                                 'snGradSchemes\n{\n    default corrected;\n}\n')
        f['system/fvSolution'] = (_hdr('dictionary', 'system', 'fvSolution') +
                                  'solvers\n{\n    T\n    {\n        solver GAMG;\n        smoother GaussSeidel;\n'
                                  f'        tolerance {1e-11 if transient else 1e-13};\n'
                                  f'        relTol {0 if transient else 0.05};\n        maxIter 2000;\n    }}\n}}\n'
                                  + (f'SIMPLE\n{{\n    nNonOrthogonalCorrectors {TRANSIENT_CORRECTORS};\n}}\n'
                                     if transient else
                                     f'SIMPLE\n{{\n    nNonOrthogonalCorrectors 0;\n    residualControl\n    {{\n'
                                     f'        T {STEADY_RESIDUAL:g};\n    }}\n}}\n'))
        out.append({'name': spc['name'], 'files': f, 'n_steps': n_steps})
    return {'pm': pm, 'species': out, 'transient': transient, 't_end': t_end, 'dt': dt, 'model': model,
            'patches': {n: patch_sets.get(n) for n in present}, 'scheme': ddt}


def write_case(pm: dict, files: dict, case: str) -> None:
    write_mesh(pm, case)
    for rel, text in files.items():
        p = os.path.join(case, *rel.split('/'))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'w', newline='\n', encoding='ascii') as fh:
            fh.write(text)


# ── output ───────────────────────────────────────────────────────────────────────────────────────────────────────
def read_scalar_field(path: str, n_cells: int) -> np.ndarray:
    with open(path, errors='replace') as fh:
        txt = fh.read()
    i = txt.index('internalField')
    rest = txt[i + len('internalField'):].lstrip()
    if rest.startswith('uniform'):
        return np.full(n_cells, float(rest.split()[1].rstrip(';')))
    j = rest.index('(')
    k = rest.index(')', j)
    vals = np.array(rest[j + 1:k].split(), float)
    if len(vals) != n_cells:
        raise CaseError(f'OpenFOAM: {len(vals)} valores en {path}, se esperaban {n_cells}.')
    return vals


def time_dirs(case: str) -> list:
    out = []
    for d in os.listdir(case):
        try:
            t = float(d)
        except ValueError:
            continue
        if os.path.exists(os.path.join(case, d, 'T')):
            out.append((t, d))
    return sorted(out)


def _lsq_fit(pts, cen, vals, node, cell, nn):
    """Per node: least-squares a + g·(x_c − x_n) over the (node, cell) pairs → (value, fitted mask)."""
    d = cen[cell] - pts[node]
    A = np.concatenate([np.ones((len(d), 1)), d], axis=1)
    M = np.zeros((nn, 4, 4))
    b = np.zeros((nn, 4))
    np.add.at(M, node, A[:, :, None] * A[:, None, :])
    np.add.at(b, node, A * vals[cell][:, None])
    val = b[:, 0] / np.maximum(M[:, 0, 0], 1e-300)
    fitted = np.zeros(nn, bool)
    ok = np.flatnonzero(np.bincount(node, minlength=nn) >= 4)
    if len(ok):
        scale = np.sqrt(np.maximum(np.einsum('nii->ni', M[ok]), 1e-300))     # column scaling (d ~ h, ones ~ 1)
        Ms = M[ok] / scale[:, :, None] / scale[:, None, :]
        good = np.linalg.cond(Ms) < 1e8
        idx = ok[good]
        if len(idx):
            sol = np.linalg.solve(Ms[good], (b[idx] / scale[good])[..., None])[..., 0] / scale[good]
            val[idx] = sol[:, 0]
            fitted[idx] = True
    return val, fitted


def to_nodes(pm: dict, vals: np.ndarray, n_nodes: int) -> np.ndarray:
    """Cell values → study corner nodes: per node, least-squares linear fit c ≈ a + g·(x_c − x_n) over the cells
    around it (exact for linear fields; a volume-weighted mean was 8 % off on a linear profile at h = L/4); where those
    cells do not determine a plane (box corners, one-layer meshes) the cells around the neighbouring nodes are added
    (2-ring), else the plain mean. Mid nodes (T10) are filled by the caller."""
    import scipy.sparse as sps
    E, cen, pts = pm['cells'], pm['centres'], pm['points']
    nn, m = len(pts), len(E)
    node = E.ravel()
    cell = np.repeat(np.arange(m), 4)
    val, fitted = _lsq_fit(pts, cen, vals, node, cell, nn)
    if not fitted.all():
        N2C = sps.csr_matrix((np.ones(len(node)), (node, cell)), shape=(nn, m))
        miss = np.flatnonzero(~fitted)
        R = ((N2C[miss] @ N2C.T) @ N2C).tocoo()                                 # 2-ring cells of those nodes
        v2, f2 = _lsq_fit(pts, cen, vals, miss[R.row], R.col, nn)
        val[miss] = v2[miss]
    out = np.full(n_nodes, np.nan)
    out[pm['nodes_used']] = val
    return out
