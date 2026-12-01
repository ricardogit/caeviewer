"""D-Flow FM case of a stratified σ-layer shallow-water study (FASE 10.8, contrast of FASE 10.4 ``sw3d``). DB-free.

The 2-D parts (network, boundary polylines, forcing, passive tracers, outfalls, wind, Coriolis, time) come from
``case.build``; this module adds the vertical: ``Kmx`` = L uniform σ layers (``Layertype`` 1, ``StretchType`` 0) — the
kernel's layers exactly (same triangles, same σ fractions, one value per cell and layer in both codes).

Mapping (from the D-Flow FM 1.2.184 sources):
  * temperature / salinity → ``Temperature 1`` (transport only, no heat flux: the kernel has none) / ``Salinity 1``,
    uniform initial values (``InitialTemperature`` / ``InitialSalinity``) or the kernel's [[depth, value]] profile as
    ``initialvertical…profile`` (z polyline at the initial flat surface: z = η₀ − d, ends held as in the kernel);
    when one is not modelled, ``Backgroundwatertemperature`` / ``Backgroundsalinity`` = the kernel's constants (10 °C,
    0 psu; D-Flow FM's defaults are 20 °C, 30 psu);
  * equation of state: UNESCO → ``Idensform 2`` (``calculate_density_unesco`` = UNESCO 1981 at p = 0, the kernel's
    function); a linear law has no D-Flow FM equivalent → refused;
  * closure constant → ``Turbulencemodel 1`` (no eddy viscosity: ``Vicoww`` = ν_v, ``Dicoww`` = κ_v; D-Flow FM adds the
    molecular diffusivities of salt 1.4e-9 and heat 1.5e-7 m²/s), k-ε → 3 (own constants and bed treatment: note);
  * bed: the kernel's log law at the bottom-layer centre, c_f = (κ / ln(1 + h_b / 2z₀))²; D-Flow FM (``jaustarint`` 1,
    not an MDU keyword) uses κ / (ln((h_b + 9z₀')/z₀') − 1) on the bottom-layer velocity: White–Colebrook
    (``UnifFrictType`` 2) with k_s = 30 z₀' and z₀' = 2z₀/e gives the same drag up to O(z₀/h_b); one value (area mean
    of z₀, note when it varies). ``bottom_drag: False`` (tests) → no friction;
  * open boundaries: ``salinitybnd`` / ``temperaturebnd`` with the inflowing water's T / S (uniform over the vertical);
  * outfalls: ``[SourceSink]`` with ``zSource`` = far below / above → bottom / top layer of the cell, no zSource =
    the whole column (D-Flow FM spreads it ∝ layer thickness, as the kernel), ``salinityDelta`` / ``temperatureDelta``
    = the effluent's S / T (no sink side: the value is the concentration);
  * horizontal diffusivity: one ``Dicouv`` for every constituent → T / S (D_h) and the species must share it.
"""
from __future__ import annotations

import math

import numpy as np

from . import case as dc
from .case import ModelError, _f

RELEASES = ('bottom', 'surface', 'column')
Z_FAR = 1.0e4             # m: a zSource below every bed / above every surface


def _scalar(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def profile_pli(name: str, prof, eta0: float) -> str:
    """Kernel profile [[depth below the surface, value]…] → D-Flow FM vertical profile (x = z, y = value), z
    ascending, ends held (``lineinterp`` / ``np.interp``)."""
    pts = np.asarray(prof, float)
    z = eta0 - pts[:, 0]
    o = np.argsort(z)
    z, v = z[o], pts[o, 1]
    z = np.r_[eta0 - Z_FAR, z, eta0 + Z_FAR]
    v = np.r_[v[0], v, v[-1]]
    return f'{name}\n    {len(z)}    2\n' + ''.join(f'{_f(a)}  {_f(b)}\n' for a, b in zip(z, v))


def build3d(nodes, tris, depth, boundary: dict, bnd: dict, params: dict, *, t_end: float, n_out: int, eta0: float,
            layers: int, active: dict, tracers=None, wind=None, outfalls=None, settings: dict | None = None,
            initial: dict | None = None) -> dict:
    """``bnd`` {id: {kind, signal, label, c_in [T?, S?, passive…]}} (``sw3d_run.inflow_rows``); ``params`` {manning
    (per triangle), z0 (per triangle | None), coriolis_f, nu_t, h_dry, rho, g, closure, nu_v, kappa_v, D_h, eos {model},
    bottom_drag}; ``active`` {'T': initial, 'S': initial} (scalar | [[depth, value]…]); ``tracers`` passive [{name,
    unit, D, decay, c0}]; ``outfalls`` [{xy, Q, c [T?, S?, passive…], release, label}]; ``initial`` (tests / hito)
    {eta (ncell,) | scalar, c (n_act + ns, L, ncell)} per study triangle and layer → written into the map file of a
    zero-length first run and restarted from it (``service3d.run3d``)."""
    st = dict(settings or {})
    L = int(layers)
    if not 2 <= L <= 100:
        raise ModelError('D-Flow FM: entre 2 y 100 capas σ.')
    tracers = list(tracers or [])
    names_act = [k for k in ('T', 'S') if k in active]
    n_act = len(names_act)
    eos = params.get('eos') or {'model': 'unesco'}
    eos = {'model': eos} if isinstance(eos, str) else dict(eos)
    if n_act and eos.get('model', 'unesco') != 'unesco':
        raise ModelError('D-Flow FM no tiene ecuación de estado lineal (Idensform: Eckart, UNESCO, UNESCO83): el '
                         'contraste necesita la ecuación UNESCO en el estudio.')
    closure = params.get('closure') or 'k_epsilon'
    if closure not in ('constant', 'k_epsilon'):
        raise ModelError(f'D-Flow FM: cierre vertical «{closure}» no soportado (constant | k_epsilon).')
    D_h = float(params.get('D_h') or 0.0)
    if n_act and tracers and any(abs(float(sp.get('D') or 0.0) - D_h) > 1e-12 * max(1.0, D_h) for sp in tracers):
        raise ModelError('D-Flow FM usa una sola difusividad horizontal (Dicouv) para temperatura, salinidad y '
                         'especies: D_h del estudio y la D de las especies deben coincidir.')
    for b, row in bnd.items():
        if row.get('kind') in ('tide', 'level', 'river') and row.get('c_in') is not None and \
                any(v is None for v in list(row['c_in'])[:n_act]):
            raise ModelError(f'D-Flow FM: el contorno «{row.get("label")}» deja entrar agua sin temperatura / '
                             'salinidad dada (gradiente nulo en el kernel): indique T_in / S_in.')
    # passive part through the 2-D builder (c_in / outfall values without T, S)
    bnd2 = {k: ({**v, 'c_in': list(v['c_in'])[n_act:]} if v.get('c_in') is not None else dict(v))
            for k, v in bnd.items()}
    outf2 = []
    for o in outfalls or []:
        rel = o.get('release') or 'bottom'
        if rel not in RELEASES:
            raise ModelError(f'D-Flow FM: liberación del vertido «{o.get("label")}» desconocida ({rel}).')
        cc = list(o.get('c') or [])
        extra = []
        if rel == 'bottom':
            extra.append(f'zSource = {_f(-Z_FAR)}')
        elif rel == 'surface':
            extra.append(f'zSource = {_f(Z_FAR)}')
        for j, k in enumerate(names_act):
            extra.append(f'{"temperature" if k == "T" else "salinity"}Delta = {_f(cc[j] if j < len(cc) else 0.0)}')
        outf2.append({**o, 'c': cc[n_act:], 'ext': extra})
    p2 = {k: v for k, v in params.items() if k in ('manning', 'coriolis_f', 'nu_t', 'h_dry', 'rho', 'g')}
    m = dc.build(nodes, tris, depth, boundary, bnd2, p2, t_end=t_end, n_out=n_out, eta0=eta0, wind=wind,
                 tracers=tracers, outfalls=outf2, settings={**st, 'defer_render': True})
    notes = [n for n in m['notes'] if not n.startswith('Vertidos')]
    if outfalls:
        notes.append('Vertidos en la celda que contiene el punto y en la capa del fondo / de la superficie / toda la '
                     'columna (∝ espesor de capa), como el kernel.')
    tris = m['tris']
    P = np.asarray(nodes, float)[:, :2]
    nelem = len(tris)
    A = 0.5 * np.abs((P[tris[:, 1], 0] - P[tris[:, 0], 0]) * (P[tris[:, 2], 1] - P[tris[:, 0], 1])
                     - (P[tris[:, 1], 1] - P[tris[:, 0], 1]) * (P[tris[:, 2], 0] - P[tris[:, 0], 0]))
    mdu, ext, bc, files = m['mdu'], m['ext'], m['bc'], m['files']
    rho = float(params.get('rho') or 1025.0)
    # ── vertical grid, active tracers, density ───────────────────────────────
    mdu['geometry'].update({'Kmx': L, 'Layertype': 1, 'StretchType': 0})
    mdu['output']['NcMapDataPrecision'] = 'double'       # default single: layer fields / restart values to 1e-7
    ph = mdu['physics']
    T_const = 10.0                                    # sw3d: T_const 10 °C, S_const 0 psu when not modelled
    ph.update({'Salinity': int('S' in active), 'Temperature': int('T' in active), 'Idensform': 2 if n_act else 0,
               'Backgroundwatertemperature': _f(T_const), 'Backgroundsalinity': _f(0.0), 'Rhomean': _f(rho)})
    if n_act:
        ph['Dicouv'] = _f(D_h)
    for k in names_act:
        v = active[k]
        key, nm = ('InitialTemperature', 'temperature') if k == 'T' else ('InitialSalinity', 'salinity')
        if _scalar(v):
            ph[key] = _f(v)
        elif v is not None and initial is None:
            files[f'prof_{nm}.pli'] = profile_pli(f'prof_{nm}', v, eta0)
            ext += ['[Spatial]', f'quantity = initialvertical{nm}profile', f'dataFile = prof_{nm}.pli',
                    'dataFileType = polygon', 'interpolationMethod = constant', 'operand = override', '']
            notes.append(f'Perfil inicial de {nm}: perfil vertical de D-Flow FM en z = η₀ − profundidad (superficie '
                         'inicial plana: el mismo perfil que el kernel).')
    for k, (q, unit) in (('T', ('temperaturebnd', 'degC')), ('S', ('salinitybnd', 'ppt'))):
        if k not in active:
            continue
        j = names_act.index(k)
        free_no = False
        for lb in m['liquid']:
            row = bnd[lb['side']]
            cin = row.get('c_in')
            cin = None if cin is None else list(cin) + [None] * (n_act - len(cin))
            if lb['kind'] == 'free' and (cin is None or cin[j] is None):
                free_no = True
                continue
            val = cin[j] if cin is not None and cin[j] is not None else (active[k] if _scalar(active[k]) else None)
            if val is None:
                raise ModelError(f'D-Flow FM: el contorno «{lb["label"]}» necesita {"T" if k == "T" else "S"} de '
                                 'entrada.')
            bc.append(dc.bc_block(f'{lb["name"]}_0001', q, unit, constant=float(val)))
            ext += ['[Boundary]', f'quantity = {q}', f'locationFile = {lb["name"]}.pli', 'forcingFile = bnd.bc',
                    '']
        if free_no:
            notes.append('Contorno libre sin T / S de entrada: el kernel usa gradiente nulo; D-Flow FM usa el valor '
                         'del contorno interior (sin condición prescrita).')
    if n_act:
        notes.append('Ecuación de estado UNESCO 1981 a p = 0 en ambos (D-Flow FM Idensform 2 = la función del kernel).')
    # ── vertical mixing, bed ─────────────────────────────────────────────────
    nu_v = params.get('nu_v')
    ka_v = params.get('kappa_v')
    num = mdu['numerics']
    if closure == 'constant':
        nu = float(nu_v if nu_v is not None else 1e-3)
        ka = float(ka_v if ka_v is not None else nu)
        num['Turbulencemodel'] = 1
    else:
        nu = float(nu_v if nu_v is not None else 1e-6)
        ka = float(ka_v if ka_v is not None else 1e-7)
        num['Turbulencemodel'] = 3
        num['Turbulenceadvection'] = 3
        notes.append('k-ε de D-Flow FM (constantes y tratamiento del fondo propios; el kernel usa Patankar, c₃⁻ por Ri '
                     'y el límite de Galperin): contraste informativo de la mezcla vertical.')
    ph.update({'Vicoww': _f(nu), 'Dicoww': _f(ka)})
    if params.get('bottom_drag') is False:
        ph.update({'UnifFrictType': 2, 'UnifFrictCoef': 0})
        z0m = None
    else:
        z0 = params.get('z0')
        if z0 is None:
            man = np.broadcast_to(np.asarray(params.get('manning', 0.025), float), (nelem,))
            z0 = (21.1 * man) ** 6 / 30.0                       # sw3d.roughness_from_manning (Strickler)
        z0 = np.maximum(np.broadcast_to(np.asarray(z0, float), (nelem,)), 1e-6)
        z0m = float(np.sum(A * z0) / A.sum())
        if np.ptp(z0) > 1e-9 * z0m:
            notes.append(f'Rugosidad del fondo por zonas (z₀ {z0.min():.3g}…{z0.max():.3g} m): D-Flow FM con un valor '
                         f'(media por área {z0m:.3g} m).')
        ph.update({'UnifFrictType': 2, 'UnifFrictCoef': _f(30.0 * z0m * 2.0 / math.e)})
        notes.append('Fricción de fondo: ley logarítmica de D-Flow FM sobre la capa del fondo (k_s = 30 · 2z₀/e: la '
                     'misma resistencia que la ley del kernel en el centro de esa capa, salvo O(z₀/h)).')
    # ── initial state (tests / hito): restart from an edited map file ────────
    nt_all = n_act + len(tracers)
    restart = None
    if initial is not None:
        c = initial.get('c')
        if c is not None:
            c = np.asarray(c, float)
            if c.shape != (nt_all, L, nelem):
                raise ModelError(f'D-Flow FM: estado inicial c de forma {c.shape}, se espera {(nt_all, L, nelem)}.')
        eta = initial.get('eta')
        restart = {'c': c, 'eta': None if eta is None else np.broadcast_to(np.asarray(eta, float), (nelem,)).copy(),
                   'names': [('tem1' if k == 'T' else 'sa1') for k in names_act] + m['tracer_names']}
    dc.render(m)
    out = {k: v for k, v in m.items() if k not in ('mdu', 'ext', 'bc')}
    out.update({'notes': notes, 'layers': L, 'three_d': True, 'names_act': names_act, 'n_active': n_act,
                'names': names_act + [sp.get('name') or f'c{s + 1}' for s, sp in enumerate(tracers)],
                'closure': closure, 'nu_v': nu, 'kappa_v': ka, 'z0_mean': z0m, 'restart': restart,
                'mdu': m['mdu'], 'eos': eos, 'rho': rho})
    return out
