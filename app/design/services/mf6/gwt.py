"""MODFLOW 6 groundwater transport (GWT) model of an aquifer transport study (FASE 10.8), DB-free.

Contrast of the porous-medium transport (FASE 10.6: material ``scalar_transport`` + ``porous``, velocity of a Darcy run)
with MODFLOW 6's GWT model: one simulation with the flow model of the Darcy run (``model.build``, steady) and one GWT
model per species, coupled by GWF6-GWT6 exchanges (MODFLOW computes its own flow: the contrast is of the whole chain
Darcy → transport).

* ADV ``TVD``; DSP Bear–Scheidegger like the kernel: diffc = D_m, alh = alv = α_L, ath1 = ath2 = atv = α_T (XT3D full
  tensor); MST porosity n_e (the transport material's, else the Darcy run's), FIRST_ORDER_DECAY λ on the dissolved and
  the sorbed phase (the kernel decays both), linear sorption for R: bulk density 1, K_d = (R − 1) n_e.
* Concentration BC on a face → the inflow concentration of that face's GHB rows (SSM auxiliary ``conc<s>``): MODFLOW
  lets water enter at that concentration (a flux condition), the kernel fixes c on the face — they meet as the cells
  shrink and when dispersion at the face is small (flux- vs fixed-type inlet: 3.5e-2 apart at α_L/L 0.01). Setting
  ``inlet: 'fixed'`` (or a concentration face without GHB rows) → CNC in the face's cells instead (fixed c half a
  cell inside: noted). GHB inflows without a concentration (and every other source) enter clean (c = 0).
* ``point_source`` → SRC mass rate in its cell; ``species_source`` → SRC S·V in every cell. Recharge / injection wells
  (water entering through WEL) → ModelError: the kernel's natural condition lets that water enter at the local
  concentration, MODFLOW at a prescribed one. ``species_flux`` / ``exchange`` / reactions between species / histories
  → ModelError.
* TDIS: the transport's t_end, n_steps (MODFLOW: backward Euler only — run the kernel with scheme ``be`` for a strict
  contrast); concentrations saved at the kernel's output steps.
"""
from __future__ import annotations

import types

import numpy as np

from . import model as mm
from .model import ModelError


def check_transport(spec: dict) -> None:
    mat = spec.get('material') or {}
    if mat.get('type') != 'scalar_transport' or not mat.get('porous'):
        raise ModelError('MODFLOW 6 (GWT) contrasta transporte en medio poroso (material de transporte con «porous»).')
    v = mat.get('velocity')
    if not (isinstance(v, dict) and v.get('run_id')):
        raise ModelError('MODFLOW 6 (GWT): la velocidad debe venir de un run de Darcy (MODFLOW calcula su propio flujo).')
    ini = mat.get('initial')
    if any(isinstance(ic, (list, tuple)) and len(ic) and not isinstance(ic[0], dict)
           for ic in (ini if isinstance(ini, list) else [ini])):
        raise ModelError('MODFLOW 6 (GWT): condición inicial por nodo no incluida (valor o pulso gaussiano).')
    if mat.get('reactions') or mat.get('reaction'):
        raise ModelError('MODFLOW 6 (GWT): reacciones entre especies no incluidas en el contraste (sí el decaimiento).')
    if not spec.get('time'):
        raise ModelError('MODFLOW 6 (GWT): el contraste es transitorio (defina t_end y pasos).')
    t = spec['time']
    if float(t.get('dt_growth', 1.0) or 1.0) != 1.0:
        raise ModelError('MODFLOW 6 (GWT): paso constante (sin dt_growth).')
    for c in list(spec.get('bcs') or []) + list(spec.get('loads') or []):
        if c.get('history'):
            raise ModelError('MODFLOW 6 (GWT): condiciones variables en el tiempo (history) no incluidas.')
        if 'species_flux' in c or 'exchange' in c:
            raise ModelError('MODFLOW 6 (GWT): flujo de especie / intercambio en caras no incluidos (concentración '
                             'impuesta en caras de entrada, fuentes puntuales y volumétricas sí).')
        if 'concentration' in c and 'face_set' not in c:
            raise ModelError('MODFLOW 6 (GWT): concentración impuesta sobre caras (face_set).')


def _cells_of(grid, mesh, face_set) -> set:
    return {tuple(t) for idx, _, _, _ in mm.face_cells(grid, mesh, face_set) for t in idx}


def build(mesh, flow_spec: dict, spec: dict, porosity_flow=None, settings: dict | None = None) -> dict:
    """Flow model of the Darcy run + GWT models of the transport study → model dict (``files``, ``grid``, …)."""
    from app.design.services.fem.transport import TransportModel, initial_field
    check_transport(spec)
    if flow_spec.get('time'):
        raise ModelError('MODFLOW 6 (GWT): el run de Darcy debe ser estacionario.')
    flow = mm.build(mesh, flow_spec, settings)
    if flow['grid'].kind != 'DIS':
        raise ModelError('MODFLOW 6 (GWT): el transporte se contrasta en acuíferos en caja (rejilla DIS); la rejilla '
                         'DISV de dominios no prismáticos solo cubre el flujo.')
    inlet = (settings or {}).get('inlet') or 'inflow'
    if inlet not in ('inflow', 'fixed'):
        raise ModelError("MODFLOW 6 (GWT): inlet 'inflow' | 'fixed'.")
    grid, f = flow['grid'], dict(flow['files'])
    mat = spec['material']
    ne = float((mat.get('porous') or {}).get('porosity') or porosity_flow or 0.0)
    if not 0 < ne <= 1:
        raise ModelError('MODFLOW 6 (GWT): porosidad eficaz desconocida (ni en el transporte ni en el run de Darcy).')
    mat = {**mat, 'porous': {**mat['porous'], 'porosity': ne}}          # the kernel takes it from the Darcy run too
    tm = TransportModel(mat)
    aL, aT = float(mat['porous'].get('alpha_L') or 0.0), float(mat['porous'].get('alpha_T') or 0.0)
    if any(r[1] > 0 for r in flow['wel']):
        raise ModelError('MODFLOW 6 (GWT): recarga o pozos de inyección (el agua que entra por ellos lleva la '
                         'concentración local en el kernel y una prescrita en MODFLOW): solo extracción.')
    ns = tm.n_species
    bcs, loads = spec.get('bcs') or [], spec.get('loads') or []
    ghb = flow['ghb']
    aux = [[0.0] * ns for _ in ghb]
    cnc = {s: [] for s in range(ns)}
    notes = list(flow['notes'])
    for b in bcs:
        if 'concentration' not in b:
            raise ModelError('MODFLOW 6 (GWT): condición de contorno no reconocida (concentración impuesta).')
        s = tm.index(b.get('species'))
        cells = _cells_of(grid, mesh, b['face_set'])
        hit = [i for i, r in enumerate(ghb) if r[0] in cells]
        if hit and inlet != 'fixed':
            for i in hit:
                aux[i][s] = float(b['concentration'])
        else:
            cnc[s] += [(t, float(b['concentration'])) for t in sorted(cells)]
            notes.append(f'Concentración en «{b["face_set"]}»: CNC en las celdas de la cara (½ celda dentro)'
                         + ('.' if inlet == 'fixed' else ' — la cara no tiene entrada de agua.'))
    src = {s: {} for s in range(ns)}
    V = np.einsum('i,j,k->ijk', *grid.d)
    for ld in loads:
        s = tm.index(ld.get('species'))
        if 'point_source' in ld:
            t = grid.cell_of(np.asarray(ld['point_source']['point'], float))
            src[s][t] = src[s].get(t, 0.0) + float(ld['point_source']['rate'])
        elif 'species_source' in ld:
            for t in np.ndindex(*grid.n):
                src[s][t] = src[s].get(t, 0.0) + float(ld['species_source']) * V[t]
        elif not any(k in ld for k in ('well', 'recharge', 'leakage')):
            raise ModelError('MODFLOW 6 (GWT): carga de transporte no reconocida.')
    if ghb:
        f['gwf.ghb'] = mm.ghb_text(grid, ghb, aux)
    t = spec['time']
    T, n = float(t['t_end']), int(t['n_steps'])
    n_out = max(1, min(int(t.get('n_output', min(n, 50))), n))
    every = n // n_out if n % n_out == 0 else 1
    f['sim.tdis'] = ('BEGIN options\n  TIME_UNITS seconds\nEND options\nBEGIN dimensions\n  NPER 1\nEND dimensions\n'
                     f'BEGIN perioddata\n  {T:.15g} {n} 1.0\nEND perioddata\n')
    names = [f'gwt{s}' for s in range(ns)]
    f['mfsim.nam'] = ('BEGIN options\nEND options\nBEGIN timing\n  TDIS6 sim.tdis\nEND timing\nBEGIN models\n'
                      '  gwf6 gwf.nam gwf\n' + ''.join(f'  gwt6 {m}.nam {m}\n' for m in names) + 'END models\n'
                      'BEGIN exchanges\n' + ''.join(f'  GWF6-GWT6 gwf_{m}.exg gwf {m}\n' for m in names)
                      + 'END exchanges\nBEGIN solutiongroup 1\n  ims6 sim.ims gwf\n  ims6 gwt.ims '
                      + ' '.join(names) + '\nEND solutiongroup\n')
    # closure scaled by the concentrations of the problem: absolute 1e-12 on c ~ 50 never converged (caps every step:
    # 560 s for 13K cells × 120 steps → 38 s, results 2e-8 of the range apart)
    V_box = float(np.prod([u[-1] - u[0] for u in grid.lines]))
    c_init = initial_field(types.SimpleNamespace(nodes=grid.centres(), n_nodes=int(np.prod(grid.n))), tm,
                           mat.get('initial'))
    c_scale = max([abs(float(b.get('concentration', 0.0))) for b in bcs] + [float(np.abs(c_init).max())]
                  + [abs(sum(v.values())) * T / (ne * V_box) for v in src.values()] + [1e-30])
    f['gwt.ims'] = ('BEGIN options\n  COMPLEXITY SIMPLE\nEND options\n'
                    f'BEGIN nonlinear\n  OUTER_DVCLOSE {1e-9 * c_scale:.6g}\n  OUTER_MAXIMUM 50\nEND nonlinear\n'
                    f'BEGIN linear\n  INNER_MAXIMUM 300\n  INNER_DVCLOSE {1e-10 * c_scale:.6g}\n'
                    '  INNER_RCLOSE 1e-8 RELATIVE_RCLOSE\n  LINEAR_ACCELERATION BICGSTAB\nEND linear\n')
    dis = f['gwf.dis']
    pseudo = types.SimpleNamespace(nodes=grid.centres(), n_nodes=int(np.prod(grid.n)))
    c0 = initial_field(pseudo, tm, mat.get('initial'))
    nc = int(np.prod(grid.n))
    has_src = []
    for s, sp_ in enumerate(tm.species):
        m = names[s]
        lam, R, D = sp_['decay'], sp_['retardation'], sp_['D']
        pk = [f'  DIS6 {m}.dis dis', f'  IC6 {m}.ic ic', f'  ADV6 {m}.adv adv', f'  DSP6 {m}.dsp dsp',
              f'  MST6 {m}.mst mst', f'  SSM6 {m}.ssm ssm', f'  OC6 {m}.oc oc']
        f[f'{m}.dis'] = dis
        cs = c0[s * nc:(s + 1) * nc].reshape(grid.n)           # (nx, ny, nz) in centre order
        f[f'{m}.ic'] = ('BEGIN options\nEND options\nBEGIN griddata\n  strt\n'
                        + (f'    CONSTANT {float(cs.flat[0]):.15g}\n' if np.ptp(cs) == 0 else
                           '    INTERNAL\n' + mm._layered(cs, grid) + '\n') + 'END griddata\n')
        f[f'{m}.adv'] = 'BEGIN options\n  SCHEME TVD\nEND options\n'
        f[f'{m}.dsp'] = ('BEGIN options\nEND options\nBEGIN griddata\n'
                         f'  diffc\n    CONSTANT {D:.15g}\n  alh\n    CONSTANT {aL:.15g}\n'
                         f'  alv\n    CONSTANT {aL:.15g}\n  ath1\n    CONSTANT {aT:.15g}\n'
                         f'  ath2\n    CONSTANT {aT:.15g}\n  atv\n    CONSTANT {aT:.15g}\nEND griddata\n')
        opts = ''
        grids = f'  porosity\n    CONSTANT {ne:.15g}\n'
        if lam > 0:
            opts += '  FIRST_ORDER_DECAY\n'
            grids += f'  decay\n    CONSTANT {lam:.15g}\n'
        if R > 1:
            opts += '  SORPTION LINEAR\n'
            grids += f'  bulk_density\n    CONSTANT 1.0\n  distcoef\n    CONSTANT {(R - 1.0) * ne:.15g}\n'
            if lam > 0:
                grids += f'  decay_sorbed\n    CONSTANT {lam:.15g}\n'
        f[f'{m}.mst'] = f'BEGIN options\n{opts}END options\nBEGIN griddata\n{grids}END griddata\n'
        srcs = []
        if ghb:
            srcs.append(f'  ghb AUX conc{s}')
        f[f'{m}.ssm'] = 'BEGIN options\nEND options\nBEGIN sources\n' + '\n'.join(srcs) + '\nEND sources\n'
        if cnc[s]:
            pk.append(f'  CNC6 {m}.cnc cnc')
            f[f'{m}.cnc'] = (f'BEGIN options\nEND options\nBEGIN dimensions\n  MAXBOUND {len(cnc[s])}\nEND dimensions\n'
                             'BEGIN period 1\n' + '\n'.join(f'  {mm._cid(grid, t)} {c:.15g}' for t, c in cnc[s])
                             + '\nEND period\n')
        if src[s]:
            pk.append(f'  SRC6 {m}.src src')
            has_src.append(s)
            f[f'{m}.src'] = (f'BEGIN options\nEND options\nBEGIN dimensions\n  MAXBOUND {len(src[s])}\nEND dimensions\n'
                             'BEGIN period 1\n' + '\n'.join(f'  {mm._cid(grid, t)} {q:.15g}' for t, q in src[s].items())
                             + '\nEND period\n')
        f[f'{m}.oc'] = (f'BEGIN options\n  CONCENTRATION FILEOUT {m}.ucn\nEND options\nBEGIN period 1\n'
                        f'  SAVE CONCENTRATION FREQUENCY {every}\n  SAVE CONCENTRATION LAST\n  PRINT BUDGET LAST\n'
                        'END period\n')
        f[f'{m}.nam'] = 'BEGIN options\nEND options\nBEGIN packages\n' + '\n'.join(pk) + '\nEND packages\n'
        f[f'gwf_{m}.exg'] = 'BEGIN options\nEND options\n'
    if flow['wel']:                                         # extraction only: SSM needs no concentration for sinks
        f['gwf.wel'] = mm.wel_text(grid, flow['wel'])
    return {**flow, 'files': f, 'notes': notes, 'species': [sp_['name'] for sp_ in tm.species], 'model': tm,
            'porosity': ne, 'alpha_L': aL, 'alpha_T': aT, 'gwt_names': names, 'n_cnc': sum(map(len, cnc.values())),
            'n_src': sum(map(len, src.values())), 'dt': T / n, 'n_steps': n, 'transient': True, 'inlet': inlet,
            'initial': c0.reshape(ns, nc)}
