"""CalculiX contrast of thermal, thermo-mechanical and non-linear-material runs (FASE 11.11), DB-free.

The linear exporter (``fem/export_deck.py``) writes linear static / modal / buckling decks only; the kernel runs that
need another CalculiX procedure are written here, for a **single body** (no ties, couplings, connectors, contact):

- ``thermal``: steady conduction → ``*HEAT TRANSFER, STEADY STATE``; temperature BCs → *BOUNDARY DOF 11; heat flux and
  heat sources → the kernel's consistent nodal heat loads (*CFLUX: the same load vector whatever CalculiX integrates);
  convection → *FILM per element face (F1..F4 = S1..S4) with h and T∞ (CalculiX integrates it with its own face rule:
  the one term that is not the kernel's exact one); *CONDUCTIVITY (TYPE=ORTHO along the material axes for k lists).
- ``thermo_mechanical``: the kernel's one-way coupling → ``*COUPLED TEMPERATURE-DISPLACEMENT, STEADY STATE`` (nothing
  heats from the deformation, so the coupled solve is the same one-way problem), *EXPANSION ZERO = T_ref (+ TYPE=ORTHO)
  and *INITIAL CONDITIONS TYPE=TEMPERATURE = T_ref (thermal strain α (T − T_ref), as the kernel).
- ``plastic``: J2 with isotropic hardening → *PLASTIC (σy, εp) table: perfect = one row, linear = two rows up to
  εp = ``EP_FAR``, table = the kernel's points (≤ ``MAX_PLASTIC_ROWS``: CalculiX silently drops rows beyond 200 — a
  401-row Voce table gave εp 6.4e-3 off, 200 rows 8e-6), Voce sampled with ``VOCE_POINTS`` rows (note); one *STEP per
  segment of the kernel's ``load_path`` (loads and prescribed values λ_k × the λ = 1 values, *CLOAD OP=NEW), fixed
  increments 1 / ``n_load_steps``; geometrically linear like the kernel.
- ``hyperelastic``: compressible Neo-Hookean → *HYPERELASTIC, NEO HOOKE with C10 = μ/2, D1 = 2/K (K = λ + 2μ/3) and
  NLGEOM: the same isochoric law and the same small-strain moduli, **another volumetric function** ((J − 1)²/D1
  against the kernel's −μ ln J + λ/2 (ln J)²: equal to first order, they part with |J − 1|) — a note in the contrast;
  CalculiX's S is the Cauchy stress, like the kernel's nodal σvM.
- ``orthotropic``: linear static orthotropic → *ELASTIC, TYPE=ENGINEERING CONSTANTS + *ORIENTATION (axis 1, axis 2 of
  the material) on the section.

Mechanical loads of every kind (face force, pressure, node forces, gravity, body force) go in as the kernel's nodal
load vector (``assemble_F``) on *CLOAD: they are dead loads, exactly the kernel's (CalculiX's *DLOAD pressure would
follow the deformed surface under NLGEOM).
"""
from __future__ import annotations

import numpy as np

from app.design.services.fem import assembler as asm
from app.design.services.fem import thermal as th
from app.design.services.fem.export_deck import (ExportError, _fnum, _prescribed_groups, _sets_lines,
                                                 face_elements)

KINDS = ('thermal', 'thermo_mechanical', 'plastic', 'hyperelastic', 'orthotropic')
LABELS = {'thermal': 'conducción estacionaria (*HEAT TRANSFER)',
          'thermo_mechanical': 'termomecánico (*COUPLED TEMPERATURE-DISPLACEMENT)',
          'plastic': 'plasticidad J2 (*PLASTIC)', 'hyperelastic': 'Neo-Hookean (*HYPERELASTIC, NLGEOM)',
          'orthotropic': 'elástico ortótropo (ENGINEERING CONSTANTS)'}
EP_FAR = 10.0           # last εp row of a linear hardening table (CalculiX is flat beyond the last row)
VOCE_POINTS = 150
MAX_PLASTIC_ROWS = 200     # CalculiX 2.24 keeps the first 200 *PLASTIC rows and ignores the rest without a word
ISO = (None, '', 'linear_elastic_isotropic', 'linear_elastic', 'isotropic', 'thermoelastic')
MECH_LOADS = ('force', 'force_per_node', 'pressure', 'gravity', 'body_force')
ASSEMBLY_KEYS = ('ties', 'couplings', 'connectors', 'contacts', 'welds', 'adhesives')


def kind_of(spec: dict) -> str | None:
    """The non-linear / thermal kind of a spec, None when the linear exporter writes it."""
    phys = sorted(spec.get('physics') or ['structural'])
    mt = (spec.get('material') or {}).get('type')
    if 'thermal' in phys:
        return 'thermal' if phys == ['thermal'] else 'thermo_mechanical'
    if mt == 'elastoplastic_vonmises':
        return 'plastic'
    if mt == 'hyperelastic_neohookean':
        return 'hyperelastic'
    if mt == 'linear_elastic_orthotropic':
        return 'orthotropic'
    return None


def check(spec: dict) -> str:
    """Raise ExportError unless CalculiX can solve the same thermal / non-linear problem; returns the kind."""
    kind = kind_of(spec)
    if kind is None:
        raise ExportError('Estudio lineal: lo escribe el exportador estándar.')
    phys = sorted(spec.get('physics') or ['structural'])
    if phys not in (['structural'], ['thermal'], ['structural', 'thermal']):
        raise ExportError(f'Física {", ".join(phys)}: el contraste con CalculiX cubre estructural y térmica.')
    mat = spec.get('material') or {}
    mt = mat.get('type')
    if kind in ('thermal', 'thermo_mechanical') and mt not in ISO + ('linear_elastic_orthotropic',):
        raise ExportError(f'Material «{mt}» con térmica: el contraste térmico cubre materiales elásticos lineales '
                          '(isótropos u ortótropos).')
    if (spec.get('analysis') or {}).get('type') not in (None, 'static'):
        raise ExportError('El contraste térmico / no lineal con CalculiX es estático (sin modal, pandeo ni dinámica).')
    if spec.get('time'):
        raise ExportError('Los estudios con historia temporal no se contrastan con CalculiX.')
    if spec.get('as_built') or spec.get('compensation'):
        raise ExportError('La geometría tal como se fabricó / compensada no se contrasta todavía.')
    if any(spec.get(k) for k in ASSEMBLY_KEYS):
        raise ExportError('El contraste térmico / no lineal con CalculiX es de un solo sólido: el modelo tiene '
                          'uniones, acoplamientos, conectores o contacto.')
    for i, bc in enumerate(spec.get('bcs') or []):
        if 'reference' in bc or not ({'face_set', 'node_set'} & set(bc)):
            raise ExportError(f'Condición {i + 1}: solo apoyos y temperaturas en caras o nodos.')
        if set(bc) & {'voltage', 'velocity', 'magnetic_potential', 'concentration', 'hydraulic_head', 'history'}:
            raise ExportError(f'Condición {i + 1}: tipo no contrastable con CalculiX.')
    for i, ld in enumerate(spec.get('loads') or []):
        if not (any(k in ld for k in MECH_LOADS) or th.is_thermal_load(ld)) or 'reference' in ld or 'moment' in ld:
            raise ExportError(f'Carga {i + 1} ({ld.get("label") or "sin nombre"}): no contrastable (fuerzas, '
                              'presión, gravedad, fuerza volumétrica, flujo de calor, convección, fuente de calor).')
        if 'history' in ld:
            raise ExportError(f'Carga {i + 1}: historia temporal.')
    if kind == 'plastic':
        if not float(mat.get('sigma_y') or 0) > 0:
            raise ExportError('El modelo elastoplástico no tiene σy.')
        _hardening_rows(mat)
    if mt == 'linear_elastic_orthotropic' and kind != 'thermal':
        miss = [k for k in ('E1', 'E2', 'E3', 'G12', 'G13', 'G23', 'nu12', 'nu13', 'nu23') if mat.get(k) is None]
        if miss:
            raise ExportError(f'Material ortótropo sin {", ".join(miss)}.')
    elif not mat.get('E') and kind != 'thermal':
        raise ExportError('El material no tiene E.')
    return kind


def _hardening_rows(mat: dict) -> tuple[list, list]:
    """(σy, εp) rows of *PLASTIC and notes."""
    sy = float(mat['sigma_y'])
    h = dict(mat.get('hardening') or {'type': 'perfect'})
    kind = h.get('type', 'perfect')
    H = float(h.get('H', 0.0) or 0.0)
    if kind == 'perfect':
        return [(sy, 0.0)], []
    if kind == 'linear':
        return [(sy, 0.0), (sy + H * EP_FAR, EP_FAR)], []
    if kind == 'table':
        ep = np.asarray(h['ep'], float)
        if len(ep) > MAX_PLASTIC_ROWS:
            raise ExportError(f'La curva de endurecimiento tiene {len(ep)} puntos: CalculiX lee como mucho '
                              f'{MAX_PLASTIC_ROWS} filas de *PLASTIC (ignora el resto sin avisar).')
        return list(zip(np.asarray(h['sy'], float), ep - ep[0])), []
    if kind == 'voce':
        Q, b = float(h.get('Q', 0.0) or 0.0), float(h.get('b', 0.0) or 0.0)
        e_end = min(EP_FAR, 12.0 / b) if b > 0 else EP_FAR
        ep = e_end * np.linspace(0.0, 1.0, VOCE_POINTS) ** 2          # dense where the curve bends
        if e_end < EP_FAR:
            ep = np.append(ep, EP_FAR)
        s = sy + Q * (1 - np.exp(-b * ep)) + H * ep
        return list(zip(s, ep)), [f'Endurecimiento de Voce muestreado en {len(ep)} puntos (tabla lineal a trozos '
                                  'de CalculiX).']
    raise ExportError(f'Endurecimiento «{kind}» no contrastable.')


def _cload(F, factor=1.0, op_new=False, keep=None):
    nz = np.argwhere(F != 0) if keep is None else keep
    out = ['*CLOAD, OP=NEW' if op_new else '*CLOAD'] if len(nz) else []
    out += [f'{n + 1}, {c + 1}, {_fnum(factor * F[n, c])}' for n, c in nz]
    return out


def write(mesh, spec: dict, title: str = '') -> tuple[str, dict]:
    """(.inp text, info {kind, notes, n_steps}) of a thermal / non-linear single-body study."""
    kind = check(spec)
    mat = spec['material']
    bcs = list(spec.get('bcs') or [])
    loads = list(spec.get('loads') or [])
    asm.resolve_free_faces(mesh, bcs + loads)
    thermal = kind in ('thermal', 'thermo_mechanical')
    mech = kind != 'thermal'
    notes: list = []
    N, NE = mesh.n_nodes, len(mesh.elements)
    etype = 'C3D10' if mesh.elements.shape[1] == 10 else 'C3D4'
    L = ['*HEADING', (title or 'CAE Viewer study')[:80],
         f'** CAE Viewer contrast deck: {LABELS[kind]}. Units: m, N, Pa, kg/m3, W, degC.',
         f'** {N} nodes, {NE} {etype} elements.', '*NODE, NSET=NALL']
    L += [f'{k + 1}, {_fnum(x)}, {_fnum(y)}, {_fnum(z)}' for k, (x, y, z) in enumerate(mesh.nodes)]
    L.append(f'*ELEMENT, TYPE={etype}, ELSET=EALL')
    L += [f'{k + 1}, ' + ', '.join(str(int(n) + 1) for n in e) for k, e in enumerate(mesh.elements)]

    # mechanical supports and the λ = 1 load vector (dead loads, the kernel's own nodal forces)
    mbcs = [b for b in bcs if not th.is_thermal_bc(b)]
    groups = _prescribed_groups(mesh, mbcs) if mech else []
    for i, d, v, nodes in groups:
        L.append(f'*NSET, NSET=BC{i + 1}_{"XYZ"[d]}')
        L += _sets_lines(nodes + 1)
    F = np.zeros((N, 3))
    if mech:
        rho = float(mat.get('rho') or 0.0)
        mloads = [({**ld, 'density': ld.get('density', rho)} if 'gravity' in ld else ld)
                  for ld in loads if not th.is_thermal_load(ld)]
        if mloads:
            F = asm.assemble_F(mesh, mloads).reshape(-1, 3)
    # thermal: fixed temperatures grouped by value, nodal heat loads, film faces
    tgroups, Q, films = [], np.zeros(N), []
    if thermal:
        tn, tv = th.temperature_dirichlet(mesh, [b for b in bcs if th.is_thermal_bc(b)])
        by: dict = {}
        for n, v in zip(tn, tv):
            by.setdefault(float(v), []).append(int(n))
        for k, (v, nodes) in enumerate(sorted(by.items())):
            L.append(f'*NSET, NSET=TEMP{k + 1}')
            L += _sets_lines(np.array(sorted(nodes)) + 1)
            tgroups.append((f'TEMP{k + 1}', v))
        for ld in loads:
            if 'heat_source' in ld:
                Q += th.source_vector(mesh.nodes, mesh.elements, float(ld['heat_source']), N)
            elif 'heat_flux' in ld:
                tris = asm._face_tris(mesh, ld['face_set'])
                from app.design.services.fem import tet_batch as tb
                NdA, _, _ = tb.surface_integrals(mesh.nodes, tris)
                np.add.at(Q, tris, NdA * float(ld['heat_flux']))
            elif 'convection' in ld:
                c = ld['convection']
                el, fc = face_elements(mesh.elements, asm._face_tris(mesh, ld['face_set']))
                films.append((float(c.get('h', 0.0)), float(c.get('T_inf', 0.0)), el, fc))
        if films:
            notes.append('Convección (*FILM) integrada con la regla de cara de CalculiX (el kernel la integra '
                         'exactamente).')

    # material
    L.append('*MATERIAL, NAME=MAT1')
    orient = None
    if mat.get('type') == 'linear_elastic_orthotropic':
        c = [float(mat[k]) for k in ('E1', 'E2', 'E3', 'nu12', 'nu13', 'nu23', 'G12', 'G13', 'G23')]
        L += ['*ELASTIC, TYPE=ENGINEERING CONSTANTS', ', '.join(_fnum(x) for x in c[:8]), _fnum(c[8])]
        orient = True
    elif mech or thermal:
        if mat.get('E'):
            E, nu = float(mat['E']), float(mat.get('nu') or 0.0)
            if kind == 'hyperelastic':
                mu, lam = E / (2 * (1 + nu)), E * nu / ((1 + nu) * (1 - 2 * nu))
                L += ['*HYPERELASTIC, NEO HOOKE', f'{_fnum(mu / 2)}, {_fnum(2.0 / (lam + 2 * mu / 3))}']
                notes.append('Neo-Hookean de CalculiX: misma ley isocórica y mismos módulos, función volumétrica '
                             '(J − 1)²/D1 en vez de −μ ln J + λ/2 (ln J)²: difieren con |J − 1| grande.')
            else:
                L += ['*ELASTIC', f'{_fnum(E)}, {_fnum(nu)}']
        if kind == 'plastic':
            rows, n2 = _hardening_rows(mat)
            notes += n2
            L.append('*PLASTIC')
            L += [f'{_fnum(s)}, {_fnum(e)}' for s, e in rows]
    if mat.get('rho'):
        L += ['*DENSITY', _fnum(float(mat['rho']))]
    T_ref = float(mat.get('T_ref') or 0.0)
    if thermal:
        k = mat.get('k')
        if isinstance(k, (list, tuple)):
            L += ['*CONDUCTIVITY, TYPE=ORTHO', ', '.join(_fnum(float(x)) for x in k)]
            orient = True
        else:
            L += ['*CONDUCTIVITY', _fnum(float(k or 0.0))]
        if mech:
            a = mat.get('alpha')
            if isinstance(a, (list, tuple)):
                L += [f'*EXPANSION, TYPE=ORTHO, ZERO={_fnum(T_ref)}', ', '.join(_fnum(float(x)) for x in a)]
                orient = True
            else:
                L += [f'*EXPANSION, ZERO={_fnum(T_ref)}', _fnum(float(a or 0.0))]
        L += ['*SPECIFIC HEAT', '1.']                      # steady state: unused, CalculiX asks for it
    if orient:
        from app.design.services.fem.constitutive import material_axes
        R = material_axes(mat)
        L += ['*ORIENTATION, NAME=OR1, SYSTEM=RECTANGULAR', ', '.join(_fnum(x) for x in np.r_[R[0], R[1]])]
        L.append('*SOLID SECTION, ELSET=EALL, MATERIAL=MAT1, ORIENTATION=OR1')
    else:
        L.append('*SOLID SECTION, ELSET=EALL, MATERIAL=MAT1')
    if kind == 'thermo_mechanical':
        L += ['*INITIAL CONDITIONS, TYPE=TEMPERATURE', f'NALL, {_fnum(T_ref)}']
    L.append('')

    def mech_bc(factor):
        out = ['*BOUNDARY'] if groups else []
        for i, d, v, _ in groups:
            out.append(f'BC{i + 1}_{"XYZ"[d]}, {d + 1}, {d + 1}' + (f', {_fnum(factor * v)}' if v != 0 else ''))
        return out

    def thermal_loads():
        out = []
        if tgroups:
            out.append('*BOUNDARY')
            out += [f'{nm}, 11, 11, {_fnum(v)}' for nm, v in tgroups]
        nzq = np.flatnonzero(Q)
        if len(nzq):
            out.append('*CFLUX')
            out += [f'{n + 1}, 11, {_fnum(Q[n])}' for n in nzq]
        if films:
            out.append('*FILM')
            for h, Tinf, el, fc in films:
                out += [f'{e + 1}, F{f + 1}, {_fnum(Tinf)}, {_fnum(h)}' for e, f in zip(el, fc)]
        return out

    node_out = (['U'] if mech else []) + (['NT'] if thermal else [])
    el_out = (['S'] if mech else []) + (['HFL'] if thermal else []) + (['PEEQ'] if kind == 'plastic' else [])
    outputs = ['*NODE FILE', ', '.join(node_out), '*EL FILE', ', '.join(el_out)]
    n_inc = int(spec.get('n_load_steps') or 10)
    if kind == 'thermal':
        L += ['*STEP', '*HEAT TRANSFER, STEADY STATE', '1., 1.'] + thermal_loads() + outputs + ['*END STEP', '']
        steps = 1
    elif kind in ('thermo_mechanical', 'orthotropic'):
        L += ['*STEP'] + (['*COUPLED TEMPERATURE-DISPLACEMENT, STEADY STATE', '1., 1.'] if thermal else ['*STATIC'])
        L += mech_bc(1.0) + thermal_loads() + _cload(F) + outputs + ['*END STEP', '']
        steps = 1
    elif kind == 'hyperelastic':
        L += ['*STEP, NLGEOM, INC=10000', '*STATIC', f'{_fnum(1.0 / n_inc)}, 1., 1e-05, {_fnum(1.0 / n_inc)}']
        L += mech_bc(1.0) + _cload(F) + outputs + ['*END STEP', '']
        steps = 1
    else:                                                  # plastic: one step per load-path segment
        path = [float(x) for x in (spec.get('load_path') or [1.0])]
        keep = np.argwhere(F != 0)
        for k, lam in enumerate(path):
            L += [f'** load-path segment {k + 1}: lambda -> {lam:g}', '*STEP, INC=10000', '*STATIC',
                  f'{_fnum(1.0 / n_inc)}, 1., 1e-05, {_fnum(1.0 / n_inc)}']
            L += mech_bc(lam) + _cload(F, lam, op_new=k > 0, keep=keep) + outputs + ['*END STEP', '']
        steps = len(path)
    return '\n'.join(L), {'kind': kind, 'notes': notes, 'n_steps': steps}


def kernel_fields(path: str) -> dict:
    """The kernel run's nodal fields the contrast needs (HDF5, step 0): u, vm, T, q (N, 3), ep — absent → None."""
    import h5py
    out = {}
    names = {'u': 'displacement', 'vm': 'von_mises_nodal', 'T': 'temperature', 'q': 'heat_flux_nodal',
             'ep': 'equivalent_plastic_strain'}
    with h5py.File(path, 'r') as f:
        for k, nm in names.items():
            key = f'fields/{nm}/step_0'
            out[k] = np.asarray(f[key][:], float) if key in f else None
    return out


def _rel(a, b):
    return float(a / b - 1) if b else None


def build_result(mesh, res: dict, kernel: dict | None, spec: dict, info: dict, kind: str) -> dict:
    """Kernel-format result from CalculiX's .frd of a thermal / non-linear deck (last step) + ``contrast``."""
    from app.design.services.traceability.hasher import array_hash, mesh_hash
    from . import frd
    from .service import CCXError, CCX_ADAPTER_VERSION
    N = mesh.n_nodes
    if not res['steps']:
        raise CCXError('El resultado de CalculiX no tiene pasos.')
    fl: dict = {}
    for st in res['steps']:                     # later steps overwrite: the final state of the last segment
        fl.update(st['fields'])
    thermal = kind in ('thermal', 'thermo_mechanical')
    mech = kind != 'thermal'
    s = {'n_nodes': N, 'n_elements': int(len(mesh.elements)), 'n_dof': (3 if mech else 0) * N + (N if thermal else 0),
         'element_type': mesh.element_type, 'converged': True, 'n_iterations': None, 'final_residual': None,
         'solver_method': 'calculix', 'wall_time_s': round(info['wall_s'], 3),
         'mesh_hash': mesh_hash(mesh.nodes, mesh.elements),
         'physics': ['thermal'] if kind == 'thermal' else (['structural', 'thermal'] if thermal else ['structural']),
         'calculix': {'version': info['version'], 'wall_s': info['wall_s'], 'command': info['command'],
                      'deck_lines': info.get('deck_lines'), 'warnings': info['warnings'],
                      'notes': info.get('notes') or [], 'procedure': LABELS[kind], 'kind': kind,
                      'adapter_version': CCX_ADAPTER_VERSION}}
    out = {'nodes': mesh.nodes.tolist(), 'elements': mesh.elements.tolist(),
           'surface_triangles': mesh.extract_surface_triangles(), 'summary': s}
    c = {'kind': kind}
    extra, extra_meta = {}, []
    hashes = []
    if thermal:
        if 'NDTEMP' not in fl:
            raise CCXError('El resultado de CalculiX no tiene temperaturas.')
        T = frd.nodal(*fl['NDTEMP'], N, 1)[:, 0]
        q = frd.nodal(*fl['FLUX'], N, 3) if 'FLUX' in fl else np.zeros((N, 3))
        qm = np.linalg.norm(q, axis=1)
        out.update(temperature=T.tolist(), heat_flux_nodal=q.tolist())
        s.update(max_temperature=float(T.max()), min_temperature=float(T.min()), max_heat_flux_w_m2=float(qm.max()),
                 thermal={'min_temperature': float(T.min()), 'max_temperature': float(T.max()),
                          'max_heat_flux_w_m2': float(qm.max())})
        hashes.append(T)
        if kernel and kernel.get('T') is not None:
            Tk, qk = kernel['T'], kernel['q']
            rng = float(Tk.max() - Tk.min()) or max(1.0, float(np.abs(Tk).max()))
            dT = T - Tk
            c.update(max_abs_dT=float(np.abs(dT).max()), rel_dT=float(np.abs(dT).max() / rng), T_range_kernel=rng,
                     max_T_kernel=float(Tk.max()), max_T_ccx=float(T.max()),
                     min_T_kernel=float(Tk.min()), min_T_ccx=float(T.min()))
            if qk is not None:
                qkm = np.linalg.norm(qk, axis=1)
                top = np.argsort(-qkm)[:max(1, N // 100)]
                c.update(peak_q_kernel=float(qkm.max()), peak_q_ccx=float(qm.max()),
                         rel_peak_q=_rel(qm.max(), qkm.max()),
                         rel_q_top1pct=float(np.abs(qm[top] - qkm[top]).max() / qkm.max()) if qkm.max() else None)
            extra['dT'] = dT.tolist()
            extra_meta.append({'key': 'dT', 'label': 'ΔT CalculiX − kernel', 'unit': '°C'})
    if mech:
        if 'DISP' not in fl:
            raise CCXError('El resultado de CalculiX no tiene desplazamientos.')
        u = frd.nodal(*fl['DISP'], N, 3)
        sig = frd.nodal(*fl['STRESS'], N, 6) if 'STRESS' in fl else np.zeros((N, 6))
        vm = frd.von_mises(sig)
        dmag = np.linalg.norm(u, axis=1)
        out.update(displacement=u.tolist(), displacement_magnitude=dmag.tolist(), von_mises_nodal=vm.tolist(),
                   von_mises_elemental=vm[mesh.elements].mean(axis=1).tolist(), stress_nodal=sig)
        s.update(max_displacement_m=float(dmag.max()), max_displacement_mm=round(float(dmag.max()) * 1e3, 6),
                 max_von_mises_pa=float(vm.max()), max_von_mises_mpa=round(float(vm.max()) / 1e6, 4),
                 max_von_mises_nodal_mpa=round(float(vm.max()) / 1e6, 4))
        hashes.append(u.ravel())
        if kernel and kernel.get('u') is not None:
            uk, vk = kernel['u'], kernel['vm']
            umax = float(np.linalg.norm(uk, axis=1).max()) or 1.0
            du = float(np.linalg.norm(u - uk, axis=1).max())
            top = np.argsort(-vk)[:max(1, len(vk) // 100)]
            c.update(max_abs_du_m=du, rel_du=du / umax, max_u_kernel_m=umax, max_u_ccx_m=float(dmag.max()),
                     peak_vm_kernel_pa=float(vk.max()), peak_vm_ccx_pa=float(vm.max()),
                     rel_peak_vm=_rel(vm.max(), vk.max()),
                     rel_vm_top1pct=float(np.abs(vm[top] - vk[top]).max() / vk.max()) if vk.max() > 0 else None)
        if kind == 'plastic':
            ep = np.maximum(frd.nodal(*fl['PE'], N, 1)[:, 0], 0.0) if 'PE' in fl else np.zeros(N)
            out['equivalent_plastic_strain'] = ep.tolist()
            out['equivalent_plastic_strain_elemental'] = ep[mesh.elements].mean(axis=1).tolist()
            s['max_equivalent_plastic_strain'] = float(ep.max())
            s['plasticity'] = {'max_equivalent_plastic_strain': float(ep.max()),
                               'load_path': [float(x) for x in (spec.get('load_path') or [1.0])]}
            if kernel and kernel.get('ep') is not None:
                ek = kernel['ep']
                c.update(max_ep_kernel=float(ek.max()), max_ep_ccx=float(ep.max()),
                         rel_max_ep=_rel(ep.max(), ek.max()),
                         rel_dep=float(np.abs(ep - ek).max() / ek.max()) if ek.max() > 0 else None)
    s['result_hash'] = array_hash(np.concatenate(hashes))
    if extra:
        out['extra_fields'] = extra
        s['extra_fields'] = extra_meta
    if kernel:
        s['contrast'] = c
    return out
