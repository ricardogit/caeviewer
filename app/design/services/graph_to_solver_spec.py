"""Graph-to-solver-spec translation layer.

Extrae propiedades de nodos y ARISTAS del grafo. Phase 2-3: edge-aware solver.

FASE 2 (caras CAD): un GEOMETRY con ``geometry_id`` se malla desde el CAD
(``mesh_source='geometry'``) y los BC/LOAD con ``entity_ids`` (UUID persistentes
de caras) se traducen a ``face_set`` = ['F_<índice>', ...] en esa versión.
Unidades: el solver trabaja en SI (m, N, Pa); fuerzas y presiones se convierten
desde la unidad declarada en el nodo.
"""
import math
from app.design.models.graph import DesignGraph, DesignNode, DesignEdge
from app.design.services.graph_service import DesignGraphService


class GraphSpecError(ValueError):
    """The graph cannot be turned into a solver spec (message is user-facing, Spanish)."""


FORCE_UNITS = {'N': 1.0, 'kN': 1e3, 'MN': 1e6, 'lbf': 4.4482216152605}
PRESSURE_UNITS = {'Pa': 1.0, 'kPa': 1e3, 'MPa': 1e6, 'GPa': 1e9, 'psi': 6894.757293168, 'bar': 1e5}
ACCEL_UNITS = {'m/s²': 1.0, 'm/s2': 1.0, 'g': 9.80665}
FLUX_UNITS = {'W/m²': 1.0, 'W/m2': 1.0, 'kW/m²': 1e3, 'kW/m2': 1e3}
SOURCE_UNITS = {'W/m³': 1.0, 'W/m3': 1.0, 'kW/m³': 1e3, 'kW/m3': 1e3, 'MW/m³': 1e6, 'MW/m3': 1e6}
THERMAL_LOAD_TYPES = ('heat_flux', 'convection', 'heat_source')
BC_TYPE_DOFS = {'fixed': [0, 1, 2], 'pinned': [0, 1, 2],
                'roller_x': [0], 'roller_y': [1], 'roller_z': [2]}
# shells (FASE 11.7): DOF 0..5 = u v w θx θy θz; symmetry about the plane normal to k = u_k + the two rotations in it
SHELL_SUPPORTS = {'clamped': [0, 1, 2, 3, 4, 5], 'hinged': [0, 1, 2],
                  'symmetry_x': [0, 4, 5], 'symmetry_y': [1, 3, 5], 'symmetry_z': [2, 3, 4],
                  'diaphragm_x': [1, 2], 'diaphragm_y': [0, 2], 'diaphragm_z': [0, 1]}
SHELL_BC_DEFAULT = {'fixed': 'clamped', 'pinned': 'hinged'}


class _Overridden:
    """A node with some properties replaced in memory (FASE 11.3 design exploration): reads like the ORM node,
    never written back."""

    def __init__(self, node, props: dict):
        self._node = node
        self.properties = props

    def __getattr__(self, k):
        return getattr(self._node, k)


def graph_to_solver_spec(graph_id: str, overrides: dict | None = None) -> dict:
    """Extrae material, BC, LOAD de nodos y aristas con edge-aware scoping.

    ``overrides`` = {node_id: {property: value}} applied in memory (design exploration points, FASE 11.3).

    Phase 2-3: Si hay aristas CONSTRAINS_MATERIAL/CONSTRAINS_BC/APPLIED_TO,
    usa esas para scope. Si no, fallback a lógica global (Phase 1).

    Args:
        graph_id: UUID del DesignGraph

    Returns:
        dict: spec compatible con FEMKernel con:
            - material: { type, E, nu, rho }
            - bcs: [{ node_set, dofs, values, geometry_id? }]
            - loads: [{ node_set, force, geometry_id? }]
            - mesh_source, mesh_id, tier
    """

    graph = DesignGraph.query.filter_by(id=graph_id).first()
    if not graph:
        raise ValueError(f"Graph {graph_id} not found")

    spec = {
        'physics': ['structural'],
        'mesh_source': 'cantilever',
        'material': {
            'type': 'linear_elastic_isotropic',
            'E': 210e9,
            'nu': 0.3,
            'rho': 7800.0,
        },
        'bcs': [],
        'loads': [],
    }

    service = DesignGraphService()
    nodes = DesignNode.query.filter_by(graph_id=graph_id).order_by(DesignNode.created_at, DesignNode.id).all()
    if overrides:
        ov = {str(k): v for k, v in overrides.items()}
        nodes = [_Overridden(n, {**(n.properties or {}), **ov[str(n.id)]}) if str(n.id) in ov else n for n in nodes]
    node_map = {str(n.id): n for n in nodes}

    # Phase 1 fallback: collect all nodes by type
    material_nodes = [n for n in nodes if n.node_type == 'MATERIAL']
    geometry_nodes = [n for n in nodes if n.node_type == 'GEOMETRY']
    bc_nodes = [n for n in nodes if n.node_type == 'BC']
    load_nodes = [n for n in nodes if n.node_type == 'LOAD']

    # ── Material ───────────────────────────────────────────────────────────

    if material_nodes:
        mat_node = _env_inputs(graph_id, material_nodes[0], nodes, node_map)  # first material = the study's
        props = mat_node.properties or {}
        spec['material'] = {
            'type': props.get('model_type', 'linear_elastic_isotropic'),
            'E': float(props.get('E') if props.get('E') is not None else 210e9),
            'nu': float(props.get('nu') if props.get('nu') is not None else 0.3),
            'rho': float(props.get('rho') if props.get('rho') is not None else 7800.0),
        }
        if spec['material']['type'] == 'elastoplastic_vonmises':
            _plastic_material(spec, mat_node)
        elif spec['material']['type'] == 'linear_elastic_orthotropic':
            _orthotropic_material(spec, mat_node)
        elif spec['material']['type'] == 'hyperelastic_neohookean':
            # large deformations: Newton with load steps (dead loads), E and ν are the small-strain values
            spec['n_load_steps'] = int(props.get('load_steps') or 10)
        elif spec['material']['type'] == 'viscoelastic_maxwell':
            _viscoelastic_material(spec, mat_node)
        elif spec['material']['type'] in ('piezoelectric', 'thermopiezoelectric'):
            _piezo_material(spec, mat_node)
        elif spec['material']['type'] == 'newtonian_fluid':
            mu = props.get('mu')
            if mu in (None, '') or float(mu) <= 0:
                raise GraphSpecError(f'"{mat_node.label}": el fluido necesita la viscosidad dinámica μ > 0 (Pa·s).')
            spec['material'] = {'type': 'newtonian_fluid', 'mu': float(mu),
                                'rho': float(props.get('rho') if props.get('rho') is not None else 1000.0)}
            flow_model = props.get('flow_model') or 'stokes'
            if flow_model not in ('stokes', 'navier_stokes', *RANS_MODELS):
                raise GraphSpecError(f'"{mat_node.label}": modelo de flujo desconocido «{flow_model}» '
                                     '(stokes | navier_stokes | rans_k_epsilon | rans_k_omega_sst).')
            if flow_model != 'stokes':                       # only when on: Stokes studies keep their hash
                if not spec['material']['rho'] > 0:
                    raise GraphSpecError(f'"{mat_node.label}": Navier-Stokes necesita la densidad ρ > 0.')
                spec['material']['inertia'] = True
                if flow_model in RANS_MODELS:
                    spec['material']['turbulence'] = _turbulence_settings(props, mat_node.label, flow_model)
                elif props.get('stabilization') == 'supg':   # opt-in: unstabilised studies keep their hash
                    spec['material']['stabilization'] = 'supg'
                if props.get('transient'):                   # transient NS / URANS (FASE 10.4)
                    _fluid_transient(spec, props, mat_node.label, flow_model)
        elif spec['material']['type'] == 'scalar_transport':
            _transport_material(spec, mat_node)
        elif spec['material']['type'] == 'porous_medium':
            _porous_material(spec, mat_node)
        elif spec['material']['type'] == 'shallow_water':
            _sw_material(spec, mat_node)
        elif spec['material']['type'] == 'linear_magnetic':
            mu_r = props.get('mu_r')
            if mu_r in (None, '') or float(mu_r) <= 0:
                raise GraphSpecError(f'"{mat_node.label}": el material magnético necesita la permeabilidad '
                                     'relativa μr > 0.')
            spec['material'] = {'type': 'linear_magnetic', 'mu_r': float(mu_r),
                                'Br': [float(props.get(k) or 0) for k in ('Br_x', 'Br_y', 'Br_z')],
                                'rho': spec['material']['rho']}
            _magnetic_saturation(spec, mat_node)

    # ── GEOMETRY ───────────────────────────────────────────────────────────

    if geometry_nodes:
        geom_node = geometry_nodes[0]
        props = geom_node.properties or {}
        # Fase 1b: versioned CAD geometry with persistent face IDs (app.geometry).
        # Consumed by the Gmsh/CalculiX path in Fase 2; BC/LOAD entity_ids refer to its faces.
        if props.get('geometry_id'):
            spec['geometry_id'] = props['geometry_id']
        mesh_id = props.get('mesh_id')
        if props.get('geometry_id'):
            spec['mesh_source'] = 'geometry'
            spec['mesh_params'] = {'order': int(props.get('element_order', 2))}
            if props.get('mesh_size_mm'):
                spec['mesh_params']['mesh_size'] = float(props['mesh_size_mm'])
            _mesh_options(spec['mesh_params'], props)
            if props.get('shell_face_ids'):             # FASE 11.7: mid-surface shell of a thin-walled solid
                spec['mesh_source'] = 'shell'
                spec['shell'] = _cad_shell(spec['geometry_id'], geom_node)
        elif mesh_id:
            spec['mesh_source'] = 'cae_mesh'
            spec['mesh_id'] = mesh_id
        elif props.get('shape') == 'domain_2d':
            # FASE 10.5: 2D water domain drawn in the Mapa mode (lon/lat polygon, boundary kinds per edge,
            # geographic datasets by id, mesh parameters). Solved by the shallow-water module (FASE 10.3).
            dom = {k: props[k] for k in ('domain', 'segments', 'segment_labels', 'epsg', 'mesh', 'points',
                                          'land_datasets', 'bathymetry_datasets', 'zone_dataset', 'points_datasets')
                   if props.get(k) not in (None, '', [])}
            if not dom.get('domain'):
                raise GraphSpecError('GEOMETRY dominio 2D: dibuje el polígono del dominio en el modo Mapa.')
            spec['mesh_source'] = 'domain_2d'
            spec['domain_2d'] = dom
        elif props.get('shape') == 'frame':      # FASE 11.9: frame of beams (+ superelements), no CAD
            from app.design.services.frame_spec import frame_geometry
            spec['mesh_source'] = 'frame'
            spec['frame'], supers = frame_geometry(geom_node)
            if supers:
                spec['superelements'] = supers
        elif props.get('shape') in ('shell_plate', 'shell_cylinder'):
            spec['mesh_source'] = 'shell'
            spec['shell'] = _shell_geometry(geom_node)
        elif props.get('shape') == 'beam':
            # FASE 9: parametric beam defined in the graph (no CAD). Dimensions in mm; faces
            # 'fixed' (x = 0) and 'tip' (x = L) are the default BC / LOAD sets. T10 by default.
            spec['mesh_params'] = {
                'length': float(props.get('length_mm') or 50) / 1000.0,
                'width': float(props.get('width_mm') or 10) / 1000.0,
                'height': float(props.get('height_mm') or 10) / 1000.0,
                'n_along_length': int(props.get('n_div') or 12),
                'order': int(props.get('element_order') or 2),
            }

        tier = geom_node.tier if geom_node.tier is not None else props.get('tier', 1)
        spec['tier'] = int(tier)

    # ── BC & LOAD with Phase 2-3 edge scoping ──────────────────────────────

    ctx = {'geometry_id': spec.get('geometry_id'), 'normals': None, 'n_refs': 0, 'couplings': [],
           'shell': spec.get('mesh_source') == 'shell', 'frame': spec.get('mesh_source') == 'frame'}
    use_edge_scoping = False
    edges = DesignEdge.query.filter_by(graph_id=graph_id).order_by(DesignEdge.created_at, DesignEdge.id).all()

    # Check if any CONSTRAINS_BC or APPLIED_TO edges exist (Phase 2+ indicator)
    if any(e.edge_type in ('CONSTRAINS_BC', 'APPLIED_TO') for e in edges):
        use_edge_scoping = True

    if use_edge_scoping and geometry_nodes:
        # Phase 2-3: Edge-aware scoping
        for geom in geometry_nodes:
            geom_id = str(geom.id)

            # Get BCs for this geometry via CONSTRAINS_BC edge
            bc_edges = DesignEdge.query.filter_by(
                graph_id=graph_id,
                target_id=geom.id,
                edge_type='CONSTRAINS_BC'
            ).order_by(DesignEdge.created_at, DesignEdge.id).all()
            for bc_edge in bc_edges:
                bc_node = node_map.get(str(bc_edge.source_id))
                if bc_node and bc_node.node_type == 'BC':
                    bc_entry = _bc_node_to_entry(ctx, bc_node, geom_id)
                    spec['bcs'].append(bc_entry)

            # Get LOADs for this geometry via APPLIED_TO edge
            load_edges = DesignEdge.query.filter_by(
                graph_id=graph_id,
                target_id=geom.id,
                edge_type='APPLIED_TO'
            ).order_by(DesignEdge.created_at, DesignEdge.id).all()
            for load_edge in load_edges:
                load_node = node_map.get(str(load_edge.source_id))
                if load_node and load_node.node_type == 'LOAD':
                    load_entry = _load_node_to_entry(ctx, load_node, geom_id)
                    spec['loads'].append(load_entry)
    else:
        # Phase 1 fallback: all BCs/LOADs to all GEOMETRIEs
        for bc_node in bc_nodes:
            bc_entry = _bc_node_to_entry(ctx, bc_node)
            spec['bcs'].append(bc_entry)

        for load_node in load_nodes:
            load_entry = _load_node_to_entry(ctx, load_node)
            spec['loads'].append(load_entry)

    for cnode in (n for n in nodes if n.node_type == 'CONNECTOR'):   # assemblies: ties, springs, bolts
        _connector_node(ctx, cnode, spec)
    if ctx['couplings']:
        spec['couplings'] = ctx['couplings']
    _analysis(spec, [n for n in nodes if n.node_type == 'ANALYSIS'])    # FASE 11.1: modal / harmonic / transient

    _set_physics(spec, material_nodes[0] if material_nodes else None)
    _finalize_physics(spec)
    if spec.get('mesh_source') == 'frame' and material_nodes:       # utilisation of the members (σvM / σy)
        sy = (material_nodes[0].properties or {}).get('yield_strength')
        if sy not in (None, '') and float(sy) > 0:
            spec['frame']['sigma_y'] = float(sy)          # Pa, like E
    if geometry_nodes:
        _morph(spec, ctx, geometry_nodes[0])
        _as_built(spec, ctx, geometry_nodes[0].properties or {})
    return spec


PIEZO_TYPES = ('piezoelectric', 'thermopiezoelectric')


class _NodeView:
    """A MATERIAL node with merged properties (SPECIES nodes, USES_FLOW run): same interface for the readers."""

    def __init__(self, node, props: dict):
        self.id, self.label, self.node_type, self.properties = node.id, node.label, node.node_type, props


SPECIES_MATERIALS = ('scalar_transport', 'shallow_water')


def _env_inputs(graph_id: str, mat_node, nodes: list, node_map: dict):
    """FASE 10.7 graph inputs of transport studies: SPECIES nodes (one species each, after the MATERIAL's inline
    list, in creation order) and a USES_FLOW edge between the MATERIAL and a RESULT node linked to another study's
    finished run (``linked_run_id``) → velocity_source run. Without them the node is returned unchanged (hashes too)."""
    sp_nodes = [n for n in nodes if n.node_type == 'SPECIES']
    flows = DesignEdge.query.filter_by(graph_id=graph_id, edge_type='USES_FLOW').all()
    if not sp_nodes and not flows:
        return mat_node
    p = dict(mat_node.properties or {})
    mt = p.get('model_type')
    if sp_nodes:
        if mt not in SPECIES_MATERIALS:
            raise GraphSpecError(f'Los nodos ESPECIE ({", ".join(n.label for n in sp_nodes)}) solo se usan con un '
                                 'material de transporte o de aguas someras.')
        extra = []
        for n in sp_nodes:
            sp_ = dict(n.properties or {})
            sp_['name'] = str(sp_.get('name') or n.label or '').strip() or f'Especie {len(extra) + 1}'
            extra.append(sp_)
        p['species'] = list(p.get('species') or []) + extra
    mid = str(mat_node.id)
    mine = [e for e in flows if mid in (str(e.source_id), str(e.target_id))]
    if len(flows) > len(mine):
        raise GraphSpecError('Una arista USA FLUJO debe unir un nodo RESULTADO con el material de transporte.')
    if mine:
        if mt != 'scalar_transport':
            raise GraphSpecError(f'"{mat_node.label}": USA FLUJO solo se aplica a un material de transporte.')
        if len(mine) > 1:
            raise GraphSpecError(f'"{mat_node.label}": más de una arista USA FLUJO (una sola fuente de velocidad).')
        e = mine[0]
        other = node_map.get(str(e.target_id) if str(e.source_id) == mid else str(e.source_id))
        if other is None or other.node_type != 'RESULT':
            raise GraphSpecError('Una arista USA FLUJO debe unir un nodo RESULTADO con el material de transporte.')
        rid = (other.properties or {}).get('linked_run_id')
        if not rid:
            raise GraphSpecError(f'"{other.label}": elija el run de flujo (de otro estudio) que da la velocidad.')
        p['velocity_source'] = 'run'
        p['velocity_run_id'] = str(rid)
    return _NodeView(mat_node, p)


def _magnetic_saturation(spec: dict, node) -> None:
    """MATERIAL ``saturation``: none (linear μr) | tanh (μr = initial, ``Js`` saturation polarisation [T]) |
    table (``bh_points`` [[H A/m, B T], …]). Absent / none → linear (hashes unchanged)."""
    from app.design.services.fem.magnetic import BHCurve
    p = node.properties or {}
    mode = p.get('saturation') or 'none'
    if mode == 'none':
        return
    if mode == 'tanh':
        curve = {'model': 'tanh', 'mu_r': spec['material']['mu_r'], 'Js': p.get('Js')}
    elif mode == 'table':
        curve = {'model': 'table', 'points': p.get('bh_points') or []}
    else:
        raise GraphSpecError(f'"{node.label}": saturación desconocida {mode!r} (none | tanh | table).')
    try:
        c = BHCurve(curve)
    except (TypeError, ValueError) as e:
        raise GraphSpecError(f'"{node.label}": {e}')
    if any(spec['material']['Br']):
        raise GraphSpecError(f'"{node.label}": saturación e imán permanente (Br) a la vez no están soportados.')
    spec['material']['bh_curve'] = c.spec
    spec['material']['mu_r'] = c.mu_r_initial


RATE_UNITS = {'1/s': 1.0, '1/h': 1 / 3600.0, '1/d': 1 / 86400.0}
TIME_UNITS = {'s': 1.0, 'min': 60.0, 'h': 3600.0, 'd': 86400.0}
TRANSPORT_LOAD_TYPES = ('species_flux', 'exchange', 'species_source', 'point_source')
DARCY_LOAD_TYPES = ('recharge', 'well', 'leakage')
K_UNITS = {'m/s': 1.0, 'cm/s': 1e-2, 'm/d': 1 / 86400.0}
RECHARGE_UNITS = {'m/s': 1.0, 'mm/d': 1e-3 / 86400.0, 'mm/año': 1e-3 / (365.25 * 86400.0)}
WELL_UNITS = {'m³/s': 1.0, 'L/s': 1e-3, 'm³/h': 1 / 3600.0, 'm³/d': 1 / 86400.0}


def _num(props: dict, key: str, label: str, what: str, default=None, positive=False, nonneg=False) -> float:
    v = props.get(key)
    if v in (None, ''):
        if default is None:
            raise GraphSpecError(f'"{label}": falta {what}.')
        return float(default)
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise GraphSpecError(f'"{label}": {what} debe ser numérico.')
    if (positive and not x > 0) or (nonneg and x < 0):
        raise GraphSpecError(f'"{label}": {what} debe ser {"> 0" if positive else "≥ 0"}.')
    return x


def _decay_rate(sp_props: dict, label: str) -> float:
    """Species decay λ [1/s] from ``decay`` + ``decay_unit`` (1/s | 1/h | 1/d | T90_h: λ = ln 10 / T90)."""
    v = sp_props.get('decay')
    if v in (None, '', 0, '0'):
        return 0.0
    unit = sp_props.get('decay_unit') or '1/s'
    x = _num(sp_props, 'decay', label, 'el decaimiento', positive=True)
    if unit == 'T90_h':
        return math.log(10.0) / (x * 3600.0)
    if unit not in RATE_UNITS:
        raise GraphSpecError(f'"{label}": unidad de decaimiento «{unit}» no reconocida (1/s, 1/h, 1/d, T90_h).')
    return x * RATE_UNITS[unit]


def _history(props: dict, label: str):
    """Time series [[t, factor], …] (t in the study time unit, scaled to s in ``_finalize_physics``) or ``t_off``:
    on until t_off, then off."""
    if props.get('history'):
        try:
            h = [[float(t), float(f)] for t, f in props['history']]
        except (TypeError, ValueError):
            raise GraphSpecError(f'"{label}": serie temporal inválida ([[t, factor], …]).')
        if any(b[0] < a[0] for a, b in zip(h, h[1:])):
            raise GraphSpecError(f'"{label}": la serie temporal necesita tiempos crecientes.')
        return h
    if props.get('t_off') not in (None, ''):
        t = _num(props, 't_off', label, 'el tiempo de corte', positive=True)
        return [[0.0, 1.0], [t, 1.0], [t * (1 + 1e-9), 0.0]]
    return None


def _transport_material(spec: dict, node) -> None:
    """MATERIAL ``scalar_transport`` (FASE 10.1): ``species`` [{name, D [m²/s], decay + decay_unit, unit, threshold,
    c0, pulse_center_mm, pulse_sigma_mm, pulse_peak}], ``reaction_model`` none | streeter_phelps (kd, ka in
    ``rate_unit``, do_sat), ``velocity_source`` uniform (vx, vy, vz m/s) | run (``velocity_run_id``, a finished fluid
    run on the same mesh), ``stabilization`` supg | none, ``transient`` + t_end / time_steps / scheme / n_output in
    ``time_unit``, ``probes`` [{label, x, y, z mm}]."""
    p = node.properties or {}
    label = node.label
    species_p = p.get('species') or [{'name': 'Contaminante', 'D': 1e-6}]
    if not isinstance(species_p, list) or not species_p:
        raise GraphSpecError(f'"{label}": defina al menos una especie.')
    rx_model = p.get('reaction_model') or 'none'
    if rx_model == 'streeter_phelps' and len(species_p) != 2:
        raise GraphSpecError(f'"{label}": Streeter–Phelps usa dos especies (DBO y déficit de oxígeno).')
    species, initial = [], []
    for i, sp_ in enumerate(species_p):
        name = str(sp_.get('name') or f'Especie {i + 1}')
        lab = f'{label} · {name}'
        d = {'name': name, 'D': _num(sp_, 'D', lab, 'la difusividad D (m²/s)', default=0.0, nonneg=True),
             'decay': _decay_rate(sp_, lab), 'unit': sp_.get('unit') or 'mg/L'}
        if sp_.get('threshold') not in (None, ''):
            d['threshold'] = _num(sp_, 'threshold', lab, 'el umbral')
        if p.get('porous') and sp_.get('retardation') not in (None, '', 1, '1'):
            d['retardation'] = _num(sp_, 'retardation', lab, 'el factor de retardo R', positive=True)
            if d['retardation'] < 1:
                raise GraphSpecError(f'"{lab}": el factor de retardo R debe ser ≥ 1.')
        species.append(d)
        if sp_.get('pulse_sigma_mm') not in (None, ''):
            c = sp_.get('pulse_center_mm') or [0, 0, 0]
            try:
                center = [float(v) / 1000.0 for v in c]
            except (TypeError, ValueError):
                raise GraphSpecError(f'"{lab}": centro del pulso inválido (x, y, z en mm).')
            initial.append({'gaussian': {'center': center,
                                         'sigma': _num(sp_, 'pulse_sigma_mm', lab, 'σ del pulso', positive=True) / 1000.0,
                                         'peak': _num(sp_, 'pulse_peak', lab, 'el pico del pulso', default=1.0)}})
        else:
            initial.append({'value': _num(sp_, 'c0', lab, 'la concentración inicial', default=0.0)})
    m = {'type': 'scalar_transport', 'species': species}
    if rx_model == 'streeter_phelps':
        f = RATE_UNITS.get(p.get('rate_unit') or '1/d')
        if f is None:
            raise GraphSpecError(f'"{label}": unidad de tasa «{p.get("rate_unit")}» no reconocida (1/s, 1/h, 1/d).')
        m['reaction'] = {'model': 'streeter_phelps',
                         'kd': _num(p, 'kd', label, 'la tasa de desoxigenación kd', positive=True) * f,
                         'ka': _num(p, 'ka', label, 'la tasa de reaireación ka', positive=True) * f,
                         'do_sat': _num(p, 'do_sat', label, 'el oxígeno de saturación', default=0.0, nonneg=True)}
    elif rx_model != 'none':
        raise GraphSpecError(f'"{label}": modelo de reacción desconocido «{rx_model}» (none | streeter_phelps).')
    src = p.get('velocity_source') or 'uniform'
    if src == 'run':
        if not p.get('velocity_run_id'):
            raise GraphSpecError(f'"{label}": elija el run de fluido que da la velocidad.')
        m['velocity'] = {'run_id': str(p['velocity_run_id'])}
    elif src == 'uniform':
        m['velocity'] = [_num(p, k, label, k, default=0.0) for k in ('vx', 'vy', 'vz')]
    else:
        raise GraphSpecError(f'"{label}": origen de velocidad desconocido «{src}» (uniform | run).')
    if p.get('stabilization') == 'none':
        m['stabilization'] = 'none'
    if p.get('porous'):                               # aquifer: dispersion α_L, α_T [m], porosity (or the Darcy run's)
        por = {'alpha_L': _num(p, 'alpha_L', label, 'la dispersividad longitudinal α_L (m)', default=0.0, nonneg=True),
               'alpha_T': _num(p, 'alpha_T', label, 'la dispersividad transversal α_T (m)', default=0.0, nonneg=True)}
        if p.get('porosity') not in (None, ''):
            por['porosity'] = _num(p, 'porosity', label, 'la porosidad eficaz', positive=True)
        elif src != 'run':
            raise GraphSpecError(f'"{label}": indique la porosidad eficaz (o tome la velocidad de un run de Darcy).')
        m['porous'] = por
    if any(ic.get('value') or 'gaussian' in ic for ic in initial):
        m['initial'] = initial
    spec['material'] = m
    # popped in _finalize_physics (BC/LOAD series → s)
    spec['transport_time_scale'] = _transient_settings(spec, p, label)
    _probes(spec, p, label)


def _transient_settings(spec: dict, p: dict, label: str, growth: bool = False) -> float:
    """``time_unit`` scale; with ``transient`` writes spec['time'] (t_end, n_steps, scheme, n_output, dt_growth)."""
    t_scale = TIME_UNITS.get(p.get('time_unit') or 's')
    if t_scale is None:
        raise GraphSpecError(f'"{label}": unidad de tiempo «{p.get("time_unit")}» no reconocida (s, min, h, d).')
    if p.get('transient'):
        spec['time'] = {'t_end': _num(p, 't_end', label, 'el tiempo final', positive=True) * t_scale,
                        'n_steps': int(_num(p, 'time_steps', label, 'el número de pasos', default=50, positive=True)),
                        'scheme': p.get('scheme') or 'bdf2'}
        if p.get('n_output') not in (None, ''):
            spec['time']['n_output'] = int(_num(p, 'n_output', label, 'las salidas', positive=True))
        if growth and p.get('dt_growth') not in (None, '', 1, '1'):
            spec['time']['dt_growth'] = _num(p, 'dt_growth', label, 'la razón de crecimiento del paso', positive=True)
    return t_scale


def _fluid_transient(spec: dict, p: dict, label: str, flow_model: str) -> None:
    """MATERIAL fluid with ``transient``: spec['time'] (t_end + ``time_unit``, ``time_steps``, scheme bdf2 | be,
    n_output; URANS also ``inner_iterations``, ``steady_tol``, ``urans_initial`` rest | steady, ``average_from``),
    probes [{label, x, y, z mm}]. Velocity BC histories
    (``t_ramp``, ``history``) are in the study time unit (scaled in ``_finalize_physics``)."""
    if spec['material'].get('stabilization'):
        raise GraphSpecError(f'"{label}": la estabilización SUPG no está disponible en Navier-Stokes transitorio '
                             'laminar; desactívela o use RANS k-ε.')
    if (p.get('scheme') or 'bdf2') not in ('bdf2', 'be'):
        raise GraphSpecError(f'"{label}": esquema temporal «{p.get("scheme")}» no disponible para fluidos (bdf2, be).')
    spec['fluid_time_scale'] = _transient_settings(spec, p, label)
    if flow_model in RANS_MODELS:
        if p.get('inner_iterations') not in (None, ''):
            spec['time']['inner_iterations'] = int(_num(p, 'inner_iterations', label, 'las sub-iteraciones',
                                                        positive=True))
        if p.get('steady_tol') not in (None, ''):
            spec['time']['steady_tol'] = _num(p, 'steady_tol', label, 'la tolerancia de estacionario',
                                              positive=True)
        if p.get('urans_initial') == 'steady':      # pseudo-time iteration first, then the march
            spec['time']['initial'] = 'steady'
        if p.get('average_from') not in (None, ''):  # time-mean fields after this time (study time unit)
            spec['time']['average_from'] = _num(p, 'average_from', label, 'el inicio del promedio') \
                * spec['fluid_time_scale']
    _probes(spec, p, label)


def _probes(spec: dict, p: dict, label: str) -> None:
    probes = []
    for i, pr in enumerate(p.get('probes') or []):
        try:
            probes.append({'label': pr.get('label') or f'P{i + 1}',
                           'point': [float(pr.get(k)) / 1000.0 for k in ('x', 'y', 'z')]})
        except (TypeError, ValueError):
            raise GraphSpecError(f'"{label}": punto de control {i + 1} con coordenadas inválidas (mm).')
    if probes:
        spec['probes'] = probes


def _porous_material(spec: dict, node) -> None:
    """MATERIAL ``porous_medium`` (FASE 10.6, Darcy): ``K`` + ``K_unit`` (m/s | cm/s | m/d), optional vertical
    anisotropy ``Kz_ratio`` (Kz / Kh), ``K_zones`` [{label, x0, y0, z0, x1, y1, z1 (mm), K}] (same unit), ``Ss``
    [1/m], ``porosity`` (effective), ``initial_head`` [m], ``transient`` + t_end / time_steps / scheme / dt_growth /
    n_output in ``time_unit``, ``probes`` [{label, x, y, z mm}]."""
    p = node.properties or {}
    label = node.label
    f = K_UNITS.get(p.get('K_unit') or 'm/s')
    if f is None:
        raise GraphSpecError(f'"{label}": unidad de K «{p.get("K_unit")}» no reconocida (m/s, cm/s, m/d).')
    K = _num(p, 'K', label, 'la conductividad hidráulica K', positive=True) * f
    ratio = _num(p, 'Kz_ratio', label, 'la anisotropía Kz/Kh', default=1.0, positive=True)
    m = {'type': 'porous_medium', 'K': K if ratio == 1.0 else [K, K, K * ratio],
         'Ss': _num(p, 'Ss', label, 'el almacenamiento específico S_s', default=0.0, nonneg=True),
         'porosity': _num(p, 'porosity', label, 'la porosidad eficaz', default=0.3, positive=True),
         'initial_head': _num(p, 'initial_head', label, 'la carga inicial', default=0.0)}
    if m['porosity'] > 1:
        raise GraphSpecError(f'"{label}": la porosidad eficaz debe estar en (0, 1].')
    zones = []
    for i, z in enumerate(p.get('K_zones') or []):
        lab = f'{label} · zona {i + 1}'
        lo = [_num(z, k, lab, k + ' (mm)') / 1000.0 for k in ('x0', 'y0', 'z0')]
        hi = [_num(z, k, lab, k + ' (mm)') / 1000.0 for k in ('x1', 'y1', 'z1')]
        if any(b < a for a, b in zip(lo, hi)):
            raise GraphSpecError(f'"{lab}": la caja necesita x0 ≤ x1, y0 ≤ y1, z0 ≤ z1.')
        Kz = _num(z, 'K', lab, 'K de la zona', positive=True) * f
        zones.append({'label': z.get('label') or f'zona {i + 1}', 'box': [lo, hi],
                      'K': Kz if ratio == 1.0 else [Kz, Kz, Kz * ratio]})
    if zones:
        m['K_zones'] = zones
    if p.get('transient') and not m['Ss'] > 0:
        raise GraphSpecError(f'"{label}": el transitorio necesita el almacenamiento específico S_s > 0 (1/m).')
    spec['material'] = m
    spec['transport_time_scale'] = _transient_settings(spec, p, label, growth=True)
    _probes(spec, p, label)


# ── Shallow water (FASE 10.3) ────────────────────────────────────────────────

SW_BC_TYPES = ('tide', 'river_inflow', 'open_boundary', 'coast')
DISCHARGE_UNITS = {'m3/s': 1.0, 'L/s': 1e-3, 'm3/h': 1 / 3600.0}


def _sw_material(spec: dict, node) -> None:
    """MATERIAL ``shallow_water``: ρ, Manning n (+ zone attribute), Coriolis, ν_t, h_dry, initial level,
    order, CFL, duration (``t_end`` + ``time_unit``, default h), ``n_output``, probes [{label, lon, lat}]."""
    p = node.properties or {}
    lab = node.label
    m = {'type': 'shallow_water', 'rho': _num(p, 'rho', lab, 'ρ', default=1025.0, positive=True),
         'manning': _num(p, 'manning_n', lab, 'el coeficiente de Manning n', default=0.025, nonneg=True),
         'coriolis': bool(p.get('coriolis', True)),
         'nu_t': _num(p, 'nu_t', lab, 'ν_t', default=0.0, nonneg=True),
         'h_dry': _num(p, 'h_dry', lab, 'el calado de secado', default=0.01, positive=True),
         'order': int(p.get('order') or 2)}
    if m['order'] not in (1, 2):
        raise GraphSpecError(f'"{lab}": orden 1 o 2.')
    if p.get('manning_zone_key'):
        m['manning_zone_key'] = str(p['manning_zone_key'])
    if p.get('eta0') not in (None, ''):
        m['eta0'] = _num(p, 'eta0', lab, 'el nivel inicial')
    if p.get('cfl') not in (None, ''):
        c = _num(p, 'cfl', lab, 'el CFL', positive=True)
        if c > 1:
            raise GraphSpecError(f'"{lab}": CFL ≤ 1.')
        m['cfl'] = c
    scale = TIME_UNITS.get(p.get('time_unit') or 'h')
    if scale is None:
        raise GraphSpecError(f'"{lab}": unidad de tiempo «{p.get("time_unit")}» no reconocida (s, min, h, d).')
    spec['material'] = m
    spec['time'] = {'t_end': _num(p, 't_end', lab, 'la duración de la simulación', positive=True) * scale,
                    'n_output': int(p.get('n_output') or 48)}
    probes = []
    for i, pr in enumerate(p.get('probes') or []):
        try:
            probes.append({'label': pr.get('label') or f'P{i + 1}', 'lon': float(pr['lon']), 'lat': float(pr['lat'])})
        except (KeyError, TypeError, ValueError):
            raise GraphSpecError(f'"{lab}": punto de control {i + 1} sin lon/lat válidos.')
    if probes:
        spec['probes'] = probes
    tracers, names = [], set()
    for i, s in enumerate(p.get('species') or []):            # depth-averaged tracers (FASE 10.4)
        nm = str(s.get('name') or '').strip() or f'Especie {i + 1}'
        if nm in names:
            raise GraphSpecError(f'"{lab}": especie «{nm}» repetida.')
        names.add(nm)
        sl = f'{lab} · {nm}'
        t = {'name': nm, 'unit': s.get('unit') or 'mg/L',
             'D': _num(s, 'D', sl, 'la difusividad horizontal (m²/s)', default=1.0, nonneg=True),
             'decay': _decay_rate(s, sl)}
        if s.get('threshold') not in (None, ''):
            t['threshold'] = _num(s, 'threshold', sl, 'el umbral', nonneg=True)
        if s.get('c0') not in (None, ''):
            t['c0'] = _num(s, 'c0', sl, 'la concentración inicial', nonneg=True)
        tracers.append(t)
    if tracers:
        m['tracers'] = tracers
    dm = p.get('dispersion_model') or 'constant'
    if dm not in ('constant', 'elder'):
        raise GraphSpecError(f'"{lab}": modelo de dispersión «{dm}» desconocido (constant | elder).')
    if dm == 'elder':                                      # Elder shear dispersion (2-D tracers)
        kL = _num(p, 'elder_kL', lab, 'el coeficiente longitudinal de Elder', default=5.93, nonneg=True)
        kT = _num(p, 'elder_kT', lab, 'el coeficiente transversal', default=0.6, nonneg=True)
        if kT > kL:
            raise GraphSpecError(f'"{lab}": el coeficiente transversal no debe superar al longitudinal.')
        m['dispersion'] = {'model': 'elder', 'kL': kL, 'kT': kT}
    _sw_3d(m, p, lab)
    if m.get('layers') and m.get('dispersion'):
        raise GraphSpecError(f'"{lab}": la dispersión de Elder es para el modelo promediado en la vertical (2D); con '
                             'capas σ la cizalla vertical ya se resuelve (use la difusividad horizontal).')


SW_CLOSURES = ('k_epsilon', 'constant')
SW_EOS = ('unesco', 'linear')


def _sw_3d(m: dict, p: dict, lab: str) -> None:
    """3-D stratified σ-layer model (FASE 10.4) when ``vertical_layers`` ≥ 2: closure, ν_v / κ_v, bed roughness
    z₀ [mm] (empty → from Manning), equation of state, initial T / S (surface value, optional bottom value at
    ``profile_depth`` m → linear profile; both empty → not modelled), horizontal diffusivity of T, S."""
    nl = p.get('vertical_layers')
    if nl in (None, '') or int(float(nl)) <= 1:
        return
    nl = int(float(nl))
    if nl > 100:
        raise GraphSpecError(f'"{lab}": como máximo 100 capas σ.')
    m['layers'] = nl
    m['closure'] = p.get('closure') or 'k_epsilon'
    if m['closure'] not in SW_CLOSURES:
        raise GraphSpecError(f'"{lab}": cierre vertical «{m["closure"]}» desconocido (k_epsilon | constant).')
    m['eos'] = p.get('eos') or 'unesco'
    if m['eos'] not in SW_EOS:
        raise GraphSpecError(f'"{lab}": ecuación de estado «{m["eos"]}» desconocida (unesco | linear).')
    for key, what in (('nu_v', 'la viscosidad vertical (m²/s)'), ('kappa_v', 'la difusividad vertical (m²/s)'),
                      ('D_h', 'la difusividad horizontal de T y S (m²/s)')):
        if p.get(key) not in (None, ''):
            m[key] = _num(p, key, lab, what, nonneg=True)
    if m['closure'] == 'constant' and 'nu_v' not in m:
        raise GraphSpecError(f'"{lab}": con mezcla vertical constante indique ν_v.')
    if p.get('bottom_z0_mm') not in (None, ''):
        m['bottom_roughness'] = _num(p, 'bottom_z0_mm', lab, 'la rugosidad del fondo z₀ (mm)', positive=True) / 1000
    depth = _num(p, 'profile_depth', lab, 'la profundidad del perfil inicial (m)', default=20.0, positive=True)
    for q, name in (('T', 'la temperatura'), ('S', 'la salinidad')):
        top, bot = p.get(f'{q}_surface'), p.get(f'{q}_bottom')
        if top in (None, ''):
            if bot not in (None, ''):
                raise GraphSpecError(f'"{lab}": indique {name} en superficie.')
            continue
        vt = _num(p, f'{q}_surface', lab, f'{name} en superficie', nonneg=(q == 'S'))
        if bot in (None, ''):
            val = vt
        else:
            vb = _num(p, f'{q}_bottom', lab, f'{name} en el fondo', nonneg=(q == 'S'))
            val = vt if vb == vt else [[0.0, vt], [depth, vb]]
        m['temperature' if q == 'T' else 'salinity'] = val


def _sw_ts(e: dict, p: dict, lab: str, keys=('temperature', 'salinity')) -> None:
    """Temperature / salinity of inflowing (BC: spec keys T_in / S_in — a BC ``temperature`` key is a thermal
    condition) or discharged (outfall) water, 3-D model."""
    for prop, key, what in (('temperature', keys[0], 'la temperatura (°C)'),
                            ('salinity', keys[1], 'la salinidad (psu)')):
        if p.get(prop) not in (None, ''):
            e[key] = _num(p, prop, lab, what, nonneg=(prop == 'salinity'))


def _concentrations(p: dict, lab: str):
    """{species name: c} from a BC / outfall node (``concentrations``), validated ≥ 0; None if absent."""
    c = p.get('concentrations')
    if not c:
        return None
    if not isinstance(c, dict):
        raise GraphSpecError(f'"{lab}": concentraciones como {{especie: valor}}.')
    out = {}
    for k, v in c.items():
        if v in (None, ''):
            continue
        try:
            x = float(v)
        except (TypeError, ValueError):
            raise GraphSpecError(f'"{lab}": concentración de «{k}» no numérica.')
        if x < 0 or not math.isfinite(x):
            raise GraphSpecError(f'"{lab}": concentración de «{k}» debe ser ≥ 0.')
        out[str(k)] = x
    return out


def _ids(props) -> list:
    b = props.get('boundaries')
    if isinstance(b, str):
        b = [b]
    return [str(x) for x in (b or [])]


def _sw_bc(node) -> dict:
    p = node.properties or {}
    lab = node.label
    t = p.get('bc_type')
    e = {'label': lab, 'boundaries': _ids(p)}
    conc = _concentrations(p, lab)
    if conc is not None and t != 'coast':
        e['c_named'] = conc
    if t != 'coast':
        _sw_ts(e, p, lab, ('T_in', 'S_in'))
    if p.get('ramp_h') not in (None, ''):
        e['ramp_s'] = _num(p, 'ramp_h', lab, 'la rampa', nonneg=True) * 3600.0
    if t == 'tide':
        e['sw_bc'] = 'tide'
        if p.get('forcing_dataset'):
            e['forcing_dataset'] = str(p['forcing_dataset'])
            if p.get('column'):
                e['column'] = str(p['column'])
        else:
            from app.geodata.forcing import CONSTITUENTS
            cons = []
            for c in p.get('constituents') or []:
                name = next((k for k in CONSTITUENTS if k.upper() == str(c.get('name', '')).upper()), None)
                if name is None:
                    raise GraphSpecError(f'"{lab}": constituyente «{c.get("name")}» desconocido.')
                cons.append({'name': name, 'amplitude': float(c.get('amplitude') or 0),
                             'phase': float(c.get('phase') or 0)})
            if not cons:
                raise GraphSpecError(f'"{lab}": la marea necesita al menos un constituyente (M2, S2…) o un '
                                     'forzamiento.')
            e['tide'] = {'constituents': cons, 'z0': float(p.get('z0') or 0)}
    elif t == 'river_inflow':
        e['sw_bc'] = 'river'
        if p.get('forcing_dataset'):
            e['forcing_dataset'] = str(p['forcing_dataset'])
            if p.get('column'):
                e['column'] = str(p['column'])
        else:
            q = _num(p, 'discharge', lab, 'el caudal (m³/s)', nonneg=True)
            e['discharge'] = q * _unit(DISCHARGE_UNITS, p.get('unit'), node, 'm3/s')
    elif t == 'open_boundary':
        mode = p.get('mode') or 'free'
        if mode == 'level':
            e['sw_bc'] = 'level'
            e['level'] = _num(p, 'level', lab, 'el nivel impuesto (m)')
        elif mode == 'free':
            e['sw_bc'] = 'free'
        else:
            raise GraphSpecError(f'"{lab}": mar abierto «{mode}» desconocido (free | level).')
    else:
        e['sw_bc'] = 'wall'
    return e


def _sw_wind(node) -> dict:
    p = node.properties or {}
    if p.get('forcing_dataset'):
        w = {'forcing_dataset': str(p['forcing_dataset']), 'u_column': p.get('u_column') or 'u',
             'v_column': p.get('v_column') or 'v'}
    else:
        w = {'speed': _num(p, 'speed', node.label, 'la velocidad del viento (m/s)', nonneg=True),
             'direction': _num(p, 'direction', node.label, 'la dirección de procedencia (°)', default=0.0)}
    return {'wind': w, 'label': node.label}


def _sw_outfall(node) -> dict:
    """LOAD ``outfall``: point discharge (outfall / sewer / spill) at lon, lat — water Q + species concentrations;
    optional ``t_off`` [h] (spill duration)."""
    p = node.properties or {}
    lab = node.label
    try:
        lon, lat = float(p['lon']), float(p['lat'])
    except (KeyError, TypeError, ValueError):
        raise GraphSpecError(f'"{lab}": el vertido necesita lon y lat.')
    o = {'lon': lon, 'lat': lat,
         'Q': _num(p, 'discharge', lab, 'el caudal del vertido', default=0.0, nonneg=True)
         * _unit(DISCHARGE_UNITS, p.get('unit'), node, 'm3/s'),
         'c_named': _concentrations(p, lab) or {}}
    if p.get('t_off') not in (None, ''):
        o['t_off_s'] = _num(p, 't_off', lab, 'la duración del vertido (h)', positive=True) * 3600.0
    _sw_ts(o, p, lab)
    if p.get('release') not in (None, ''):
        if p['release'] not in ('bottom', 'surface', 'column'):
            raise GraphSpecError(f'"{lab}": liberación «{p["release"]}» desconocida (bottom | surface | column).')
        o['release'] = p['release']
    if p.get('near_field'):                                 # near-field buoyant jet (FASE 10.4)
        nf = {'diameter': _num(p, 'port_diameter_mm', lab, 'el diámetro de la boquilla (mm)', positive=True) / 1000,
              'angle_deg': _num(p, 'port_angle_deg', lab, 'el ángulo de la boquilla (°)', default=90.0),
              'azimuth_deg': _num(p, 'port_azimuth_deg', lab, 'el rumbo de la boquilla (°)', default=0.0),
              'height': _num(p, 'port_height_m', lab, 'la altura de la boquilla sobre el fondo (m)', default=0.0,
                             nonneg=True),
              'update_s': _num(p, 'nf_update_min', lab, 'el intervalo de actualización (min)', default=10.0,
                               positive=True) * 60.0}
        if not -90 <= nf['angle_deg'] <= 90:
            raise GraphSpecError(f'"{lab}": el ángulo de la boquilla debe estar entre −90° y 90°.')
        for prop, key, what in (('ambient_T', 'ambient_T', 'la temperatura ambiente (°C)'),
                                ('ambient_S', 'ambient_S', 'la salinidad ambiente (psu)')):
            if p.get(prop) not in (None, ''):
                nf[key] = _num(p, prop, lab, what, nonneg=(key == 'ambient_S'))
        if o['Q'] <= 0:
            raise GraphSpecError(f'"{lab}": el campo cercano necesita un caudal de vertido.')
        o['near_field'] = nf
    return {'outfall': o, 'label': lab}


SW_DEFAULT_SIDE = {'tide': 'open', 'level': 'open', 'free': 'open', 'river': 'river', 'wall': 'coast'}


def _finalize_shallow_water(spec: dict) -> bool:
    """True when the study is a 2D shallow-water one (physics set, default boundaries resolved)."""
    is_sw = spec['material'].get('type') == 'shallow_water'
    dom = spec.get('mesh_source') == 'domain_2d'
    sw_cond = [e for e in spec['bcs'] if 'sw_bc' in e] + [e for e in spec['loads'] if 'wind' in e or 'outfall' in e]
    if not (is_sw or dom or sw_cond):
        return False
    if not dom:
        raise GraphSpecError('Aguas someras: la GEOMETRY debe ser un dominio 2D dibujado en el modo Mapa.')
    if not is_sw:
        raise GraphSpecError('Dominio 2D: el material debe ser «Agua (aguas someras)».')
    other = len(spec['bcs']) + len(spec['loads']) - len(sw_cond)
    if other:
        raise GraphSpecError(f'Aguas someras: solo admite marea, caudal de río, mar abierto, costa, viento y vertidos; hay '
                             f'{other} condiciones de otro tipo.')
    segs = spec['domain_2d'].get('segments') or []
    taken = {i for e in spec['bcs'] for i in e.get('boundaries') or []}
    for e in spec['bcs']:                         # default sides by kind
        if e['boundaries']:
            continue
        want = SW_DEFAULT_SIDE[e['sw_bc']]
        e['boundaries'] = [f'edge{i}' for i, k in enumerate(segs) if k == want and f'edge{i}' not in taken]
        if e['sw_bc'] == 'wall' and 'coast' not in taken:
            e['boundaries'].append('coast')
        if not e['boundaries']:
            raise GraphSpecError(f'"{e["label"]}": no hay lados de tipo «{want}» libres en el dominio; elija los '
                                 'contornos en el nodo.')
        taken.update(e['boundaries'])
    # species concentrations by name → lists in the material's species order
    names = [t['name'] for t in spec['material'].get('tracers') or []]

    def as_list(named, lab):
        unknown = [k for k in named if k not in names]
        if unknown:
            raise GraphSpecError(f'"{lab}": especie «{unknown[0]}» no definida en el material '
                                 f'({", ".join(names) or "sin especies"}).')
        return [float(named.get(n, 0.0)) for n in names]
    m3 = spec['material'].get('layers')                    # T, S of inflows / outfalls: 3-D model only
    for e in spec['bcs'] + [ld['outfall'] for ld in spec['loads'] if 'outfall' in ld]:
        for keys, mk in ((('T_in', 'temperature'), 'temperature'), (('S_in', 'salinity'), 'salinity')):
            for key in keys:
                if key in e and not (m3 and spec['material'].get(mk) is not None) and not e.get('near_field'):
                    del e[key]                   # (an outfall's near field uses the effluent T, S in any model)
        if not m3 or e.get('near_field'):
            e.pop('release', None)
    for e in spec['bcs']:
        named = e.pop('c_named', None)
        if named is not None and names:
            e['c_in'] = as_list(named, e['label'])
    for e in spec['loads']:
        if 'outfall' in e:
            o = e['outfall']
            o['c'] = as_list(o.pop('c_named', {}), e['label'])
            if not names and o['Q'] <= 0:
                raise GraphSpecError(f'"{e["label"]}": vertido sin caudal ni especies.')
    spec['physics'] = ['shallow_water']
    return True


def _finalize_physics(spec: dict) -> None:
    """Physics of the special material models (piezo, thermo-piezo, magnetic, fluid) and the checks that the
    conditions match the material."""
    if _finalize_shallow_water(spec):
        return
    if spec['material'].get('type') == 'piezoelectric':
        if 'thermal' in spec['physics']:
            raise GraphSpecError('Hay condiciones térmicas con un material piezoeléctrico: elija el modelo '
                                 '«Termo-piezoeléctrico» (α y coeficiente piroeléctrico p3).')
        spec['physics'] = ['piezoelectric']
    elif spec['material'].get('type') == 'thermopiezoelectric':
        if 'thermal' in spec['physics']:
            spec['physics'] = ['thermal', 'piezoelectric']
        else:                                     # no temperature field: ΔT = 0 → plain piezoelectric
            spec['material'] = {k: v for k, v in spec['material'].items()
                                if k not in ('p3', 'alpha', 'k', 'T_ref')}
            spec['material']['type'] = 'piezoelectric'
            spec['physics'] = ['piezoelectric']
    t_scale = spec.pop('transport_time_scale', 1.0)
    is_tr_bc = lambda b: 'concentration' in b                                         # noqa: E731
    is_tr_ld = lambda ld: any(k in ld for k in TRANSPORT_LOAD_TYPES)                  # noqa: E731
    if spec['material'].get('type') == 'scalar_transport':
        n_other = sum(not is_tr_bc(b) for b in spec['bcs']) + sum(not is_tr_ld(ld) for ld in spec['loads'])
        if n_other:
            raise GraphSpecError('El estudio de transporte solo admite BC «Concentración» y cargas de especie (flujo, '
                                 f'intercambio, fuente, vertido puntual): hay {n_other} condiciones de otro tipo.')
        n_sp = len(spec['material']['species'])
        for e in spec['bcs'] + spec['loads']:
            sp_ = e.get('species', 0)
            if not (isinstance(sp_, int) and 0 <= sp_ < n_sp):
                raise GraphSpecError(f'"{e.get("label")}": especie {sp_!r} inexistente (hay {n_sp}).')
            if t_scale != 1.0 and e.get('history'):
                e['history'] = [[t * t_scale, f] for t, f in e['history']]
        spec['physics'] = ['transport']
        return
    is_dc_bc = lambda b: 'hydraulic_head' in b                                       # noqa: E731
    is_dc_ld = lambda ld: any(k in ld for k in DARCY_LOAD_TYPES)                      # noqa: E731
    if spec['material'].get('type') == 'porous_medium':
        n_other = sum(not is_dc_bc(b) for b in spec['bcs']) + sum(not is_dc_ld(ld) for ld in spec['loads'])
        if n_other:
            raise GraphSpecError('El estudio de flujo subterráneo solo admite BC «Carga hidráulica» y cargas de recarga, '
                                 f'pozo o goteo: hay {n_other} condiciones de otro tipo.')
        for e in spec['bcs'] + spec['loads']:
            if t_scale != 1.0 and e.get('history'):
                e['history'] = [[t * t_scale, f] for t, f in e['history']]
        spec['physics'] = ['darcy']
        return
    if any(is_dc_bc(b) for b in spec['bcs']) or any(is_dc_ld(ld) for ld in spec['loads']):
        raise GraphSpecError('Hay condiciones de flujo subterráneo (carga hidráulica, pozos, recarga) pero el material '
                             'no es «Medio poroso (Darcy)».')
    if any(is_tr_bc(b) for b in spec['bcs']) or any(is_tr_ld(ld) for ld in spec['loads']):
        raise GraphSpecError('Hay condiciones de transporte (concentración, vertidos) pero el material no es '
                             '«Transporte de contaminantes».')
    if spec['material'].get('type') != 'linear_magnetic' and (
            any('magnetic_potential' in b for b in spec['bcs']) or any('magnetic_flux' in ld for ld in spec['loads'])):
        raise GraphSpecError('Hay condiciones magnéticas pero el material no es magnético (μr, Br).')
    if spec['material'].get('type') == 'linear_magnetic':
        n_mech = (sum('magnetic_potential' not in b for b in spec['bcs'])
                  + sum('magnetic_flux' not in ld for ld in spec['loads']))
        if n_mech:
            raise GraphSpecError('El material magnético solo admite BC de potencial magnético y cargas de flujo '
                                 f'magnético ({n_mech} condiciones mecánicas o térmicas en el estudio).')
        if any('coil' in b for b in spec['bcs']) and all('coil' in b for b in spec['bcs']):
            raise GraphSpecError('La bobina necesita una cara de referencia: añada una BC «Potencial magnético» '
                                 '(ψ = 0) en la otra cara del corte del núcleo.')
        spec['physics'] = ['magnetic']
    elif spec['material'].get('type') == 'newtonian_fluid':
        if 'thermal' in spec['physics']:
            raise GraphSpecError('El fluido newtoniano no admite condiciones térmicas todavía.')
        ft = spec.pop('fluid_time_scale', None)
        for b in spec['bcs']:
            if not b.get('history'):
                continue
            if ft is None:                       # steady study: time histories do not apply (hash unchanged)
                b.pop('history')
            elif spec['material'].get('turbulence'):
                raise GraphSpecError(f'"{b.get("label")}": RANS transitorio con velocidad variable en el tiempo no '
                                     'está disponible todavía (condiciones constantes).')
            else:
                b['history'] = [[t * ft, f] for t, f in b['history']]
        if any('voltage' in b for b in spec['bcs']) or any('surface_charge' in ld for ld in spec['loads']):
            raise GraphSpecError('Hay electrodos o cargas eléctricas pero el material es un fluido.')
        spec['physics'] = ['fluid']               # T10 required: the kernel raises a clear error for T4
    elif spec['material'].get('type') not in PIEZO_TYPES and (
            any('voltage' in b for b in spec['bcs']) or any('surface_charge' in ld for ld in spec['loads'])):
        raise GraphSpecError('Hay electrodos o cargas eléctricas pero el material no es piezoeléctrico.')


ORTHO_KEYS = ('E1', 'E2', 'E3', 'G12', 'G13', 'G23', 'nu12', 'nu13', 'nu23')


def _axis(props: dict, key: str):
    v = props.get(key)
    if v in (None, '', []):
        return None
    try:
        out = [float(x) for x in v]
    except (TypeError, ValueError):
        out = []
    if len(out) != 3:
        raise GraphSpecError(f'{key} debe ser un vector de 3 componentes')
    return out


def _orthotropic_material(spec: dict, node) -> None:
    """Orthotropic elasticity: E1..E3, G12/G13/G23 [Pa], ν12/ν13/ν23 along the material axes
    ``axis_1``/``axis_2`` (global/CAD frame; omitted = global axes). Replaces the isotropic E/ν."""
    from app.design.services.fem.constitutive import LinearElasticOrthotropic
    p = node.properties or {}
    missing = [k for k in ORTHO_KEYS if p.get(k) in (None, '')]
    if missing:
        raise GraphSpecError(f'"{node.label}": material ortótropo sin {", ".join(missing)}.')
    m = {'type': 'linear_elastic_orthotropic', **{k: float(p[k]) for k in ORTHO_KEYS},
         'rho': spec['material']['rho']}
    for key in ('axis_1', 'axis_2'):
        a = _axis(p, key)
        if a is not None:
            m[key] = a
    try:
        LinearElasticOrthotropic.from_dict(m)
    except ValueError as e:
        raise GraphSpecError(f'"{node.label}": {e}')
    spec['material'] = m


def _piezo_material(spec: dict, node) -> None:
    """Piezoelectric (6mm, poling = material axis 3): c11 c12 c13 c33 c44 c66 [Pa], e31 e33 e15 [C/m²],
    eps11 eps33 (relative, constant strain), optional axis_1/axis_2. Replaces the isotropic E/ν."""
    from app.design.services.fem.piezo import KEYS, PiezoMaterial
    p = node.properties or {}
    missing = [k for k in KEYS if p.get(k) in (None, '')]
    if missing:
        raise GraphSpecError(f'"{node.label}": material piezoeléctrico sin {", ".join(missing)}.')
    m = {'type': spec['material']['type'], **{k: float(p[k]) for k in KEYS}, 'rho': spec['material']['rho']}
    for key in ('axis_1', 'axis_2'):
        a = _axis(p, key)
        if a is not None:
            m[key] = a
    if m['type'] == 'thermopiezoelectric':        # pyroelectric p3 [C/(m²·K)]; α, k, T_ref in _set_physics
        if p.get('p3') in (None, ''):
            raise GraphSpecError(f'"{node.label}": el material termo-piezoeléctrico necesita el coeficiente '
                                 'piroeléctrico p3 (C/m²·K).')
        m['p3'] = float(p['p3'])
    try:
        PiezoMaterial(m)
    except ValueError as e:
        raise GraphSpecError(f'"{node.label}": {e}')
    spec['material'] = m


def _viscoelastic_material(spec: dict, node) -> None:
    """Generalized Maxwell: E = instantaneous modulus E₀, ``prony_terms`` [{g, tau [s]}], time settings
    ``t_end`` [s], ``time_steps`` and ``load_history``: creep (load applied at t = 0 and held; with prescribed
    displacements: relaxation), ramp (linear to full load at ``t_ramp`` then held), recovery (load removed at
    ``t_unload``)."""
    from app.design.services.fem.viscoelastic import PronySeries
    p = node.properties or {}
    terms = []
    for t in p.get('prony_terms') or []:
        try:
            g, tau = float(t.get('g')), float(t.get('tau'))
        except (TypeError, ValueError, AttributeError):
            continue
        terms.append({'g': g, 'tau': tau})
    try:
        pr = PronySeries(spec['material']['E'], spec['material']['nu'], terms)
    except ValueError as e:
        raise GraphSpecError(f'"{node.label}": {e}')
    spec['material']['prony'] = terms
    t_end = float(p.get('t_end') or 10 * float(pr.tau.max()))
    kind = p.get('load_history') or 'creep'
    if kind == 'ramp':
        tr = float(p.get('t_ramp') or 0.1 * t_end)
        history = [[0.0, 0.0], [min(tr, t_end), 1.0], [t_end, 1.0]]
    elif kind == 'recovery':
        tu = float(p.get('t_unload') or 0.5 * t_end)
        if not 0 < tu < t_end:
            raise GraphSpecError(f'"{node.label}": t_unload debe estar entre 0 y t_end.')
        history = [[0.0, 1.0], [tu, 1.0], [tu, 0.0], [t_end, 0.0]]
    else:
        history = [[0.0, 1.0], [t_end, 1.0]]
    spec['time'] = {'t_end': t_end, 'n_steps': int(p.get('time_steps') or 40), 'history': history,
                    'load_history': kind}


def _anisotropic_thermal(props: dict, base: str, label: str):
    """[v1, v2, v3] when the node gives ``<base>1..3`` (orthotropic materials), else None."""
    vals = [props.get(f'{base}{i}') for i in (1, 2, 3)]
    if all(v in (None, '') for v in vals):
        return None
    if any(v in (None, '') for v in vals):
        raise GraphSpecError(f'"{label}": da {base}1, {base}2 y {base}3 (o ninguno).')
    return [float(v) for v in vals]


def _plastic_material(spec: dict, node) -> None:
    """J2 plasticity (FASE 2.5): σy and the hardening law from the MATERIAL node. ``hardening_type``
    perfect | linear (H) | voce (hardening_Q, hardening_b, H) | fit (``hardening_table`` written by the
    tensile-test fit of the material library); default: fit if a table exists, else linear/perfect."""
    p = node.properties or {}
    sy = p.get('yield_strength')
    if sy in (None, '') or float(sy) <= 0:
        raise GraphSpecError(f'"{node.label}": el modelo elastoplástico necesita el límite elástico σy.')
    kind = p.get('hardening_type') or ('fit' if p.get('hardening_table') else 'linear' if p.get('H') else 'perfect')
    if kind == 'fit':
        t = p.get('hardening_table')
        if not t:
            raise GraphSpecError(f'"{node.label}": no hay curva de endurecimiento ajustada; ajusta un ensayo '
                                 'de tracción en la biblioteca o elige endurecimiento lineal/Voce.')
        hard = {'type': 'table', 'ep': t['ep'], 'sy': t['sy']}
    elif kind == 'linear':
        hard = {'type': 'linear', 'H': float(p.get('H') or 0.0)}
    elif kind == 'voce':
        hard = {'type': 'voce', 'Q': float(p.get('hardening_Q') or 0.0), 'b': float(p.get('hardening_b') or 0.0),
                'H': float(p.get('H') or 0.0)}
    elif kind == 'perfect':
        hard = {'type': 'perfect'}
    else:
        raise GraphSpecError(f'"{node.label}": endurecimiento "{kind}" no reconocido.')
    spec['material']['sigma_y'] = float(sy) if kind != 'fit' else float(hard['sy'][0])
    spec['material']['hardening'] = hard
    spec['n_load_steps'] = int(p.get('load_steps') or 10)
    if p.get('unload'):
        spec['load_path'] = [1.0, 0.0]


def _set_physics(spec: dict, mat_node) -> None:
    """Physics inferred from the conditions (FASE 2 multiphysics): temperature BCs / heat loads →
    thermal; supports / mechanical loads → structural; both → one-way thermo-mechanical.
    Thermal material keys are only added when thermal is active (structural hashes unchanged)."""
    from app.design.services.fem.thermal import is_thermal_bc, is_thermal_load
    thermal = any(is_thermal_bc(b) for b in spec['bcs']) or any(is_thermal_load(ld) for ld in spec['loads'])
    structural = (any(not is_thermal_bc(b) for b in spec['bcs'])
                  or any(not is_thermal_load(ld) for ld in spec['loads']))
    if not thermal:
        return
    spec['physics'] = ['structural', 'thermal'] if structural else ['thermal']
    props = (mat_node.properties or {}) if mat_node is not None else {}
    label = mat_node.label if mat_node is not None else 'MATERIAL'
    ortho = spec['material'].get('type') in ('linear_elastic_orthotropic', 'thermopiezoelectric')
    if ortho and not structural:                 # thermal only: elastic constants are not needed
        for key in ('axis_1', 'axis_2'):
            a = _axis(props, key)
            if a is not None:
                spec['material'][key] = a
    k3 = _anisotropic_thermal(props, 'k', label) if ortho else None
    if k3 is not None:
        if min(k3) <= 0:
            raise GraphSpecError(f'"{label}": las conductividades k1, k2, k3 deben ser positivas.')
        spec['material']['k'] = k3
    else:
        k = props.get('k')
        if k in (None, '') or float(k) <= 0:
            raise GraphSpecError(f'"{label}": el análisis térmico necesita la conductividad k (W/m·K).')
        spec['material']['k'] = float(k)
    if structural:
        a3 = _anisotropic_thermal(props, 'alpha', label) if ortho else None
        a = props.get('alpha')
        if a3 is None and a in (None, ''):
            raise GraphSpecError(f'"{label}": el análisis termo-mecánico necesita el coeficiente de '
                                 'dilatación α (1/K).')
        spec['material']['alpha'] = a3 if a3 is not None else float(a)
        spec['material']['T_ref'] = float(props.get('T_ref') if props.get('T_ref') not in (None, '') else 20.0)


def _face_names(ctx: dict, ids: list, what: str) -> list:
    """face_set names for persistent CAD face ids on the study geometry."""
    if not ctx.get('geometry_id'):
        raise GraphSpecError(f'{what} tiene caras seleccionadas pero el nodo GEOMETRY no tiene una geometría CAD.')
    from app.geometry.resolve import resolve_faces
    res = resolve_faces(ctx['geometry_id'], ids)
    bad = [i for i, r in res.items() if r['index'] is None]
    if bad:
        raise GraphSpecError(f'{what}: {len(bad)} de {len(ids)} caras no existen en la versión actual de la '
                             'geometría. Vuelve a seleccionarlas.')
    return [f"F_{r['index']}" for r in res.values()]


MORPH_KINDS = ('translate', 'normal', 'ffd', 'curve')
MORPH_CONSTRAINTS = ('hole', 'flat', 'straight', 'rigid')


def _xyz_mm(q) -> list | None:
    v = [q.get('x'), q.get('y'), q.get('z')] if isinstance(q, dict) else list(q or [])[:3]
    if len(v) < 3 or any(c in (None, '') for c in v):
        return None
    return [float(c) / 1000.0 for c in v]


def _ffd_handle(m: dict, what: str) -> dict:
    """FFD parameter: box ``box_x0..box_z1`` mm (all six or none = the mesh box), ``ffd_degree``, control point moves
    ``ffd_points`` [{i, j, k, dx, dy, dz}] (displacement per mm of the parameter)."""
    keys = [f'box_{c}{e}' for e in '01' for c in 'xyz']
    given = [m.get(k) not in (None, '') for k in keys]
    h = {'degree': int(m.get('ffd_degree') or 2), 'moves': []}
    if all(given):
        lo = [float(m[k]) / 1000.0 for k in keys[:3]]
        hi = [float(m[k]) / 1000.0 for k in keys[3:]]
        if not all(b > a for a, b in zip(lo, hi)):
            raise GraphSpecError(f'{what}: la caja de control necesita x0 < x1, y0 < y1, z0 < z1.')
        h['box'] = [lo, hi]
    elif any(given):
        raise GraphSpecError(f'{what}: indica las seis coordenadas de la caja de control o ninguna (caja = pieza).')
    for q in m.get('ffd_points') or []:
        idx = [q.get(c) for c in 'ijk']
        d = [float(q.get(c) or 0) for c in ('dx', 'dy', 'dz')]
        if any(v in (None, '') for v in idx) or not any(d):
            continue
        h['moves'].append({'index': [int(v) for v in idx], 'direction': d})
    if not h['moves']:
        raise GraphSpecError(f'{what}: mueve al menos un punto de control de la caja (i, j, k y su dirección).')
    return h


def _morph_extras(spec: dict, ctx: dict, props: dict) -> None:
    """Feature constraints ``morph_constraints`` [{label, kind hole|flat|straight|rigid, entity_ids | face_set}] and
    ``morph_keep_clearances`` (+ ``morph_clearance_tol_mm``) → spec['morph'] (FASE 11.5)."""
    cons = []
    for k, c in enumerate(props.get('morph_constraints') or []):
        what = f'Restricción del morphing "{c.get("label") or k + 1}"'
        kind = c.get('kind')
        if kind not in MORPH_CONSTRAINTS:
            raise GraphSpecError(f'{what}: tipo "{kind}" desconocido ({" | ".join(MORPH_CONSTRAINTS)}).')
        if c.get('entity_ids'):
            faces = _face_names(ctx, c['entity_ids'], what)
        elif c.get('face_set'):
            faces = c['face_set'] if isinstance(c['face_set'], list) else [c['face_set']]
        else:
            raise GraphSpecError(f'{what}: selecciona sus caras.')
        cons.append({'label': c.get('label') or f'r{k + 1}', 'kind': kind, 'face_set': sorted(faces)})
    if cons:
        spec['morph']['constraints'] = cons
    if props.get('morph_keep_clearances'):
        spec['morph']['keep_clearances'] = True
        if props.get('morph_clearance_tol_mm') not in (None, ''):
            spec['morph']['clearance_tol'] = float(props['morph_clearance_tol_mm']) * 1e-3


def _mesh_options(mp: dict, props: dict):
    """FASE 11.7 CAD mesh options of the GEOMETRY node: feature size templates (`mesh_templates` + optional counts
    `mesh_fillet_per_90` / `mesh_hole_per_360` / `mesh_chamfer_across`, 0 = that feature off) → mesh_params
    `templates` (normalised: the hash sees the counts actually used), and `solid_mesh_sizes` [{solid, mesh_size_mm}]
    → `solid_sizes` {solid index: size mm} (assemblies, meshed solid by solid)."""
    from app.design.services.fem.mesh_templates import TemplateError, normalise
    if props.get('mesh_templates'):
        over = {k: props[f'mesh_{k}'] for k in ('fillet_per_90', 'hole_per_360', 'chamfer_across')
                if props.get(f'mesh_{k}') not in (None, '')}
        try:
            mp['templates'] = normalise(over or True, mp.get('order', 2))
        except (TemplateError, TypeError, ValueError) as e:
            raise GraphSpecError(f'GEOMETRY: {e}') from e
    sizes = {}
    for row in props.get('solid_mesh_sizes') or []:
        try:
            idx, size = int(row['solid']), float(row['mesh_size_mm'])
        except (KeyError, TypeError, ValueError) as e:
            raise GraphSpecError('GEOMETRY: cada tamaño por sólido necesita «solid» y «mesh_size_mm».') from e
        if size <= 0:
            raise GraphSpecError(f'GEOMETRY: el tamaño de elemento del sólido {idx} debe ser positivo.')
        sizes[str(idx)] = size
    if sizes:
        mp['solid_sizes'] = sizes


def _as_built_faces(ctx: dict, props: dict, key: str, what: str) -> list:
    if props.get(f'{key}_entity_ids'):
        return sorted(_face_names(ctx, props[f'{key}_entity_ids'], what))
    v = props.get(f'{key}_faces')
    return sorted(v if isinstance(v, list) else [v]) if v else []


def _as_built(spec: dict, ctx: dict, props: dict) -> None:
    """GEOMETRY ``as_built_scan_id`` (FASE 11.6) → spec['as_built']: the study mesh is aligned with the scan of the
    real part and moved onto it (``as_built_factor`` 1) or mirrored (−1 = shape compensated from the measured
    deviation). Datum faces (alignment only on them), faces kept nominal, landmarks [{sx, sy, sz, nx, ny, nz}] mm,
    trim, tolerance / outlier distance / smoothing radius in mm, ``as_built_constraints`` like ``morph_constraints``."""
    sid = props.get('as_built_scan_id')
    if not sid:
        return
    if spec.get('mesh_source') == 'domain_2d':
        raise GraphSpecError('La geometría tal como se fabricó (escaneo) es para mallas 3-D, no para el dominio 2-D.')
    import uuid
    from app.extensions import db
    from app.design.models.twin import TwinScan
    try:
        scan = db.session.get(TwinScan, uuid.UUID(str(sid)))
    except (ValueError, TypeError):
        scan = None
    if scan is None:
        raise GraphSpecError('El escaneo de la geometría tal como se fabricó no existe (¿borrado?).')
    ab = {'label': scan.name, 'scan': {'id': str(scan.id), 'path': scan.points_uri, 'sha256': scan.sha256,
                                       'units': scan.units}}
    factor = float(props.get('as_built_factor', 1) or 1)
    if factor not in (1.0, -1.0):
        raise GraphSpecError('as_built_factor: 1 (tal como se fabricó) o −1 (forma compensada).')
    ab['factor'] = factor
    datum = _as_built_faces(ctx, props, 'as_built_datum', 'Caras de referencia (datum) del escaneo')
    if datum:
        ab['datum_faces'] = datum
    nominal = _as_built_faces(ctx, props, 'as_built_nominal', 'Caras que se dejan nominales')
    if nominal:
        ab['nominal_faces'] = nominal
    lms = []
    for k, l in enumerate(props.get('as_built_landmarks') or []):
        s = _xyz_mm({'x': l.get('sx'), 'y': l.get('sy'), 'z': l.get('sz')})
        n = _xyz_mm({'x': l.get('nx'), 'y': l.get('ny'), 'z': l.get('nz')})
        if s is None or n is None:
            raise GraphSpecError(f'Punto de referencia {k + 1} del escaneo: faltan coordenadas.')
        lms.append({'scan': s, 'nominal': n})
    if lms:
        if len(lms) < 3:
            raise GraphSpecError('La alineación por puntos de referencia necesita al menos 3 parejas.')
        ab['landmarks'] = lms
    for key, out in (('as_built_tolerance_mm', 'tolerance'), ('as_built_max_distance_mm', 'max_distance'),
                     ('as_built_radius_mm', 'radius')):
        if props.get(key) not in (None, ''):
            ab[out] = float(props[key]) * 1e-3
    if props.get('as_built_trim') not in (None, ''):
        ab['trim'] = float(props['as_built_trim'])
    if props.get('as_built_constraints'):
        tmp = {'morph': {}}
        _morph_extras(tmp, ctx, {'morph_constraints': props['as_built_constraints']})
        ab['constraints'] = tmp['morph'].get('constraints') or []
    spec['as_built'] = ab


def _morph(spec: dict, ctx: dict, geom_node: DesignNode) -> None:
    """GEOMETRY ``morphs`` = geometric parameters [{label, kind translate|normal, entity_ids | face_set, dx dy dz,
    amount_mm}] + ``morph_anchor_ids`` / ``morph_anchors`` → spec['morph'] (RBF morphing of the study mesh,
    fem/morph.py). Parameters at 0 stay in the spec (the ROM can vary them); the kernel skips them and the hasher
    drops them, so a study without non-zero parameters hashes as before. A 0 parameter without faces is ignored."""
    props = geom_node.properties or {}
    handles = []
    for k, m in enumerate(props.get('morphs') or []):
        what = f'Parámetro geométrico "{m.get("label") or k + 1}"'
        if m.get('enabled') is False:
            continue
        amount = float(m['amount_mm']) * 1e-3 if m.get('amount_mm') not in (None, '') else 0.0
        kind = m.get('kind', 'normal')
        if kind not in MORPH_KINDS:
            raise GraphSpecError(f'{what}: tipo "{kind}" desconocido ({" | ".join(MORPH_KINDS)}).')
        if kind == 'ffd':
            if amount == 0 and not m.get('ffd_points'):
                continue
            handles.append({'label': m.get('label') or f'p{k + 1}', 'kind': 'ffd', 'amount': amount,
                            **_ffd_handle(m, what)})
            continue
        if amount == 0 and not (m.get('entity_ids') or m.get('face_set')):
            continue
        if m.get('entity_ids'):
            faces = _face_names(ctx, m['entity_ids'], what)
        elif m.get('face_set'):
            faces = m['face_set'] if isinstance(m['face_set'], list) else [m['face_set']]
        else:
            raise GraphSpecError(f'{what}: selecciona las caras que se mueven.')
        h = {'label': m.get('label') or f'p{k + 1}', 'kind': kind, 'face_set': sorted(faces),
             'amount': amount}
        if kind == 'curve':
            pts = [p for p in (_xyz_mm(q) for q in m.get('curve_points') or []) if p is not None]
            if len(pts) < 2 or not m.get('radius_mm'):
                raise GraphSpecError(f'{what}: la curva necesita al menos dos puntos y un radio de influencia.')
            h.update(points=pts, radius=float(m['radius_mm']) * 1e-3)
            d = [float(m.get(c) or 0) for c in ('dx', 'dy', 'dz')]
            if any(d):
                h['direction'] = d
        if kind == 'translate':
            d = [float(m.get(c) or 0) for c in ('dx', 'dy', 'dz')]
            if not any(d):
                raise GraphSpecError(f'{what}: la traslación necesita una dirección (dx, dy, dz).')
            h['direction'] = d
        handles.append(h)
    if not handles:
        return
    if spec.get('mesh_source') == 'domain_2d':
        raise GraphSpecError('Los parámetros geométricos (morphing) son para mallas 3-D, no para el dominio 2-D.')
    spec['morph'] = {'handles': handles}
    if props.get('morph_anchor_ids'):
        spec['morph']['anchors'] = sorted(_face_names(ctx, props['morph_anchor_ids'], 'Caras fijas del morphing'))
    elif props.get('morph_anchors'):
        spec['morph']['anchors'] = sorted(props['morph_anchors'])
    _morph_extras(spec, ctx, props)


def _faces(ctx: dict, node: DesignNode) -> list | None:
    """face_set names for a node's ``entity_ids`` on the study geometry, or None."""
    ids = (node.properties or {}).get('entity_ids') or []
    if not ids:
        return None
    if not ctx.get('geometry_id'):
        raise GraphSpecError(f'"{node.label}" tiene caras seleccionadas pero el nodo GEOMETRY no '
                             'tiene una geometría CAD asignada.')
    from app.geometry.resolve import resolve_faces
    res = resolve_faces(ctx['geometry_id'], ids)
    bad = [i for i, r in res.items() if r['index'] is None]
    if bad:
        raise GraphSpecError(f'"{node.label}": {len(bad)} de {len(ids)} caras no existen en la versión '
                             'actual de la geometría. Vuelve a seleccionarlas.')
    return [f"F_{r['index']}" for r in res.values()]


def _symmetry_dofs(ctx: dict, node: DesignNode) -> list:
    """Normal DOF of planar, axis-aligned faces (symmetry BC without MPCs)."""
    from app.extensions import db
    from app.geometry.models import GeometryEntity
    from app.geometry.resolve import resolve_faces
    ids = (node.properties or {}).get('entity_ids') or []
    if not ids or not ctx.get('geometry_id'):
        raise GraphSpecError(f'"{node.label}": la simetría necesita caras planas seleccionadas.')
    axes = set()
    for r in resolve_faces(ctx['geometry_id'], ids).values():
        e = db.session.get(GeometryEntity, r['entity_id']) if r['entity_id'] else None
        n = (e.normal if e is not None else None) or []
        if e is None or e.surface_type != 'plane' or len(n) != 3:
            raise GraphSpecError(f'"{node.label}": la simetría solo admite caras planas.')
        k = max(range(3), key=lambda i: abs(n[i]))
        if abs(abs(n[k]) - 1.0) > 1e-6:
            raise GraphSpecError(f'"{node.label}": la cara de simetría debe ser normal a X, Y o Z '
                                 '(planos inclinados requieren restricciones MPC, aún no soportadas).')
        axes.add(k)
    return sorted(axes)


def _shell_geometry(node) -> dict:
    """GEOMETRY ``shape: 'shell_plate' | 'shell_cylinder'`` (FASE 11.7) → spec['shell'] (m). Plate: length × width
    in x, y (edges x0 x1 y0 y1); cylinder panel: radius, length along y, opening angle from the top (edges phi0 =
    the crown line, phi1, y0, y1). ``thickness_mm`` is the shell gauge (an exploration parameter like any dimension)."""
    p = node.properties or {}
    t = p.get('thickness_mm')
    if t in (None, '') or float(t) <= 0:
        raise GraphSpecError(f'"{node.label}": la lámina necesita el espesor (mm).')
    out = {'thickness': float(t) / 1000.0}
    if p.get('shell_element') == 'MITC6':                 # absent / MITC3 → key left out: hashes unchanged
        out['element'] = 'MITC6'
    if p['shape'] == 'shell_plate':
        out.update(shape='plate', length=float(p.get('length_mm') or 1000) / 1000.0,
                   width=float(p.get('width_mm') or 1000) / 1000.0, nx=int(p.get('n_div') or 16),
                   ny=int(p.get('n_div_y') or p.get('n_div') or 16))
    else:
        out.update(shape='cylinder', radius=float(p.get('radius_mm') or 1000) / 1000.0,
                   length=float(p.get('length_mm') or 1000) / 1000.0, angle_deg=float(p.get('angle_deg') or 90),
                   n_phi=int(p.get('n_div_y') or p.get('n_div') or 16), n_l=int(p.get('n_div') or 16))
    return out


def _cad_shell(geometry_id: str, node) -> dict:
    """GEOMETRY CAD + ``shell_face_ids`` (FASE 11.7): the faces of one side of the wall → spec['shell'] midsurface;
    ``thickness_mm`` given or None (measured), ``mesh_size_mm`` the shell size; the other solids are tetrahedra."""
    p = node.properties or {}
    names = _face_names({'geometry_id': geometry_id}, p['shell_face_ids'], f'"{node.label}" (caras de la lámina)')
    out = {'shape': 'midsurface', 'faces': sorted(int(n[2:]) for n in names), 'thickness': None}
    if p.get('shell_element') == 'MITC6':
        out['element'] = 'MITC6'
    if p.get('thickness_mm') not in (None, ''):
        if float(p['thickness_mm']) <= 0:
            raise GraphSpecError(f'"{node.label}": el espesor de la lámina debe ser > 0.')
        out['thickness'] = float(p['thickness_mm']) / 1000.0
    if p.get('mesh_size_mm'):
        out['mesh_size'] = float(p['mesh_size_mm'])
    return out


def _shell_bc(ctx: dict, node, bc_type: str) -> dict:
    """Support of a shell edge: ``shell_support`` (clamped, hinged, symmetry_x/y/z, diaphragm_x/y/z) or explicit
    ``dofs`` 0..5; 'fixed' = clamped, 'pinned' = hinged. Target = ``face_set`` / ``node_set`` = an edge name."""
    props = node.properties or {}
    if not ctx.get('shell'):
        raise GraphSpecError(f'"{node.label}": el apoyo de lámina solo aplica a geometrías de lámina.')
    kind = props.get('shell_support') or SHELL_BC_DEFAULT.get(bc_type)
    if props.get('dofs') and not props.get('shell_support'):
        dofs = sorted({int(d) for d in props['dofs'] if 0 <= int(d) <= 5})
    elif kind in SHELL_SUPPORTS:
        dofs = SHELL_SUPPORTS[kind]
    else:
        raise GraphSpecError(f'"{node.label}": apoyo de lámina desconocido ({", ".join(SHELL_SUPPORTS)}).')
    edge = _faces(ctx, node) or props.get('face_set') or props.get('node_set') or 'x0'
    return {'shell_dofs': dofs, 'dofs': [d for d in dofs if d < 3], 'values': [0.0] * len([d for d in dofs if d < 3]),
            'node_set': edge, 'label': node.label}


def _bc_node_to_entry(ctx: dict, node: DesignNode, geometry_id: str = None) -> dict:
    """Convert BC node to solver BC entry."""
    props = node.properties or {}
    faces = _faces(ctx, node)
    bc_type = props.get('bc_type', 'fixed')
    if bc_type == 'voltage':                      # electrode (piezoelectric)
        v = props.get('voltage', props.get('value'))
        if v in (None, ''):
            raise GraphSpecError(f'"{node.label}": falta el potencial del electrodo (V).')
        entry = {'voltage': float(v), 'label': node.label}
        _target(entry, faces, props, 'z0', face=True)
        if geometry_id:
            entry['geometry_id'] = geometry_id
        return entry
    if bc_type == 'temperature':
        t = props.get('temperature', props.get('value'))
        if t in (None, ''):
            raise GraphSpecError(f'"{node.label}": falta la temperatura impuesta (°C).')
        entry = {'temperature': float(t), 'label': node.label}
        _target(entry, faces, props, 'fixed')
        if geometry_id:
            entry['geometry_id'] = geometry_id
        return entry
    if bc_type == 'coil':                         # coil MMF: ψ = N·I on its pole faces (vs the reference poles)
        try:
            turns, current = float(props.get('turns')), float(props.get('current'))
        except (TypeError, ValueError):
            raise GraphSpecError(f'"{node.label}": la bobina necesita número de vueltas N y corriente I (A).')
        if turns <= 0:
            raise GraphSpecError(f'"{node.label}": el número de vueltas debe ser > 0.')
        coil = {'turns': turns, 'current': current}
        if props.get('current_steps') not in (None, ''):
            coil['steps'] = max(1, min(int(props['current_steps']), 50))
        entry = {'magnetic_potential': turns * current, 'coil': coil, 'label': node.label}
        _target(entry, faces, props, 'tip', face=True)
        if geometry_id:
            entry['geometry_id'] = geometry_id
        return entry
    if bc_type == 'magnetic_potential':           # equipotential pole face (ideal iron), ψ in A·turn
        v = props.get('magnetic_potential', props.get('value'))
        if v in (None, ''):
            raise GraphSpecError(f'"{node.label}": falta el potencial magnético (A).')
        entry = {'magnetic_potential': float(v), 'label': node.label}
        _target(entry, faces, props, 'fixed', face=True)
        if geometry_id:
            entry['geometry_id'] = geometry_id
        return entry
    if bc_type in SW_BC_TYPES:                    # shallow water (FASE 10.3): boundaries of the 2D domain
        return _sw_bc(node)
    if bc_type == 'hydraulic_head':               # groundwater: fixed head [m] (lake, river, sea, far field)
        entry = {'hydraulic_head': _num(props, 'head', node.label, 'la carga hidráulica (m)'), 'label': node.label}
        hist = _history(props, node.label)
        if hist:
            entry['history'] = hist
        _target(entry, faces, props, 'fixed', face=True)
        if geometry_id:
            entry['geometry_id'] = geometry_id
        return entry
    if bc_type == 'concentration':                # species transport: fixed concentration (inlet, source face)
        entry = {'concentration': _num(props, 'concentration', node.label, 'la concentración impuesta'),
                 'species': int(props.get('species') or 0), 'label': node.label}
        hist = _history(props, node.label)
        if hist:
            entry['history'] = hist
        _target(entry, faces, props, 'fixed', face=True)
        if geometry_id:
            entry['geometry_id'] = geometry_id
        return entry
    if bc_type == 'velocity':                     # fluid inlet / moving wall [m/s or mm/s]
        f = {'m/s': 1.0, 'mm/s': 1e-3}.get(props.get('unit') or 'm/s', 1.0)
        values = [float(props.get(k) or 0) * f for k in ('vx', 'vy', 'vz')]
        entry = {'dofs': [0, 1, 2], 'values': values, 'label': node.label}
        turb = {}                                 # inlet turbulence of a RANS study (overrides the material's)
        if props.get('turbulence_intensity') not in (None, ''):
            turb['intensity'] = _num(props, 'turbulence_intensity', node.label, 'la intensidad turbulenta') / 100.0
        if props.get('turbulence_length_mm') not in (None, ''):
            turb['length_scale'] = _num(props, 'turbulence_length_mm', node.label, 'la escala de longitud') * 1e-3
        if turb:
            entry['turbulence'] = turb
        if props.get('t_ramp') not in (None, ''):    # transient studies: linear ramp 0 → 1 (study time unit)
            entry['history'] = [[0.0, 0.0], [_num(props, 't_ramp', node.label, 'la rampa', positive=True), 1.0]]
        else:
            hist = _history(props, node.label)
            if hist:
                entry['history'] = hist
        _target(entry, faces, props, 'fixed')
        if geometry_id:
            entry['geometry_id'] = geometry_id
        return entry
    if ctx.get('frame') and bc_type != 'temperature':     # FASE 11.9: supports at frame nodes (6 DOF)
        from app.design.services.frame_spec import frame_bc
        return frame_bc(node, bc_type)
    if bc_type == 'remote_displacement':          # reference point on faces: prescribed u / rotation
        return _remote_bc(ctx, node)
    if ctx.get('shell') and (bc_type in ('fixed', 'pinned', 'symmetry') or props.get('shell_support')):
        return _shell_bc(ctx, node, bc_type)
    if props.get('dofs'):
        dofs = sorted({int(d) for d in props['dofs'] if int(d) in (0, 1, 2)})
        if not dofs:
            raise GraphSpecError(f'"{node.label}": los sólidos solo tienen grados de libertad de '
                                 'traslación (UX, UY, UZ); RX/RY/RZ no aplican.')
    elif bc_type == 'symmetry':
        dofs = _symmetry_dofs(ctx, node)
    else:
        dofs = BC_TYPE_DOFS.get(bc_type, [0, 1, 2])
    values = [float(props.get('value', 0) or 0)] * len(dofs)

    entry = {'dofs': dofs, 'values': values, 'label': node.label}
    # topology optimization keeps support regions solid, but not symmetry/plane constraints
    if bc_type == 'symmetry':
        entry['symmetry'] = True
    elif props.get('keep_solid') is False:
        entry['keep_solid'] = False
    _target(entry, faces, props, 'fixed')       # CAD faces > face_set > node_set (default 'fixed')
    if geometry_id:
        entry['geometry_id'] = geometry_id
    return entry


# ── Ties and connectors (assemblies): fem/connectors.py ─────────────────────

CONNECTOR_TYPES = ('tie', 'contact', 'spring', 'bolt', 'mass', 'solid_bolt', 'spot_weld', 'seam_weld', 'adhesive')
COUPLING_KINDS = ('rigid', 'distributing')
STIFFNESS_UNITS = {'N/mm': 1e3, 'N/m': 1.0, 'kN/mm': 1e6}


def _side_faces(ctx: dict, node, ids_key: str, set_key: str, what: str, default=None):
    """Faces of one side of a connection: CAD faces (``ids_key``) or named face sets (``set_key``, parametric beam)."""
    props = node.properties or {}
    if props.get(ids_key):
        return sorted(_face_names(ctx, props[ids_key], f'"{node.label}" ({what})'))
    v = props.get(set_key) or default
    if not v:
        return None
    return v if isinstance(v, list) else [s.strip() for s in str(v).split(',') if s.strip()]


def _points_mm(node, key: str, what: str) -> list:
    """[[x, y, z] m] from a list of {x, y, z} / [x, y, z] in mm (weld points, seam path)."""
    out = []
    for q in (node.properties or {}).get(key) or []:
        v = [q.get('x'), q.get('y'), q.get('z')] if isinstance(q, dict) else list(q or [])[:3]
        if len(v) < 3 or any(c in (None, '') for c in v):
            continue
        try:
            out.append([float(c) / 1000.0 for c in v])
        except (TypeError, ValueError):
            raise GraphSpecError(f'"{node.label}": {what} necesita x, y, z numéricos (mm).')
    return out


def _pairs(ctx: dict, node) -> list | None:
    """Reviewed body pairs of an automatic tie / contact: [[faces of body a, faces of body b]] — each side a list
    of CAD face ids (one face of that body is enough) or face set names."""
    out = []
    for i, pr in enumerate((node.properties or {}).get('pairs') or []):
        if not isinstance(pr, (list, tuple)) or len(pr) != 2:
            raise GraphSpecError(f'"{node.label}": la pareja {i + 1} necesita dos cuerpos.')
        sides = []
        for side in pr:
            ids = side if isinstance(side, list) else [side]
            ids = [str(x) for x in ids if x not in (None, '')]
            if not ids:
                raise GraphSpecError(f'"{node.label}": la pareja {i + 1} tiene un cuerpo sin caras.')
            names = [x for x in ids if not _is_uuid(x)]
            uu = [x for x in ids if _is_uuid(x)]
            if uu:
                names += sorted(_face_names(ctx, uu, f'"{node.label}" (pareja {i + 1})'))
            sides.append(names)
        out.append(sides)
    return out or None


def _is_uuid(x) -> bool:
    import uuid as _uuid
    try:
        _uuid.UUID(str(x))
        return True
    except ValueError:
        return False


def _add_coupling(ctx: dict, node, faces, kind: str, suffix: str = '', prefix: str = '') -> str:
    """Reference point (6 DOF) on ``faces``: name rp<k> in graph order (labels are not hashed). Point in mm (CAD
    frame) when given, else the area-weighted centroid of the faces."""
    props = node.properties or {}
    if kind not in COUPLING_KINDS:
        raise GraphSpecError(f'"{node.label}": acoplamiento «{kind}» desconocido (rigid | distributing).')
    if not faces:
        raise GraphSpecError(f'"{node.label}"{suffix}: selecciona las caras del acoplamiento.')
    ctx['n_refs'] = ctx.get('n_refs', 0) + 1
    c = {'ref': f"rp{ctx['n_refs']}", 'label': node.label + suffix, 'face_set': faces, 'kind': kind}
    pt = [props.get(prefix + k) for k in ('point_x', 'point_y', 'point_z')]
    if any(v not in (None, '') for v in pt):
        try:
            c['point'] = [float(v) / 1000.0 for v in pt]
        except (TypeError, ValueError):
            raise GraphSpecError(f'"{node.label}"{suffix}: el punto de referencia necesita x, y, z (mm).')
    side = 'b' if prefix == 'b_' else 'a'
    if props.get('washer_d_mm') not in (None, '', 0) and (props.get('washer_side') or 'both') in ('both', side):
        # washer / head: only the faces within its radius of the point
        if 'point' not in c:
            raise GraphSpecError(f'"{node.label}"{suffix}: la arandela necesita el punto del eje del tornillo '
                                 '(x, y, z en mm).')
        c['radius'] = _num(props, 'washer_d_mm', node.label, 'el diámetro de arandela', positive=True) / 2000.0
    ctx.setdefault('couplings', []).append(c)
    return c['ref']


def _remote_bc(ctx: dict, node) -> dict:
    """BC «desplazamiento remoto»: a reference point on the faces with prescribed u (mm) / rotation (°)."""
    props = node.properties or {}
    faces = _side_faces(ctx, node, 'entity_ids', 'face_set', 'caras', default='tip')
    ref = _add_coupling(ctx, node, faces, props.get('coupling') or 'rigid')
    dofs = sorted({int(d) for d in (props.get('remote_dofs') if props.get('remote_dofs') is not None
                                    else range(6)) if 0 <= int(d) < 6})
    if not dofs:
        raise GraphSpecError(f'"{node.label}": marca al menos un grado de libertad (UX…RZ) del punto remoto.')
    keys = ('ux_mm', 'uy_mm', 'uz_mm', 'rx_deg', 'ry_deg', 'rz_deg')
    scale = (1e-3,) * 3 + (math.pi / 180,) * 3
    values = [float(props.get(keys[d]) or 0) * scale[d] for d in dofs]
    return {'reference': ref, 'dofs': dofs, 'values': values, 'label': node.label}


def _remote_load(ctx: dict, node, f_dir) -> dict:
    """LOAD «carga remota»: force (magnitude · direction) + moment (N·m) at a reference point on the faces."""
    props = node.properties or {}
    faces = _side_faces(ctx, node, 'entity_ids', 'face_set', 'caras', default='tip')
    ref = _add_coupling(ctx, node, faces, props.get('coupling') or 'distributing')
    f = float(props.get('magnitude', 0) or 0) * _unit(FORCE_UNITS, props.get('unit'), node, 'N')
    m = [float(props.get(k) or 0) for k in ('moment_x', 'moment_y', 'moment_z')]
    return {'reference': ref, 'force': [f * c for c in f_dir], 'moment': m, 'label': node.label}


def _connector_node(ctx: dict, node, spec: dict) -> None:
    props = node.properties or {}
    kind = props.get('connector_type') or 'tie'
    if kind not in CONNECTOR_TYPES:
        raise GraphSpecError(f'"{node.label}": tipo de unión «{kind}» desconocido '
                             '(tie | contact | spring | bolt | mass | solid_bolt | spot_weld | seam_weld | adhesive).')
    if kind == 'contact':
        _contact_node(ctx, node, spec)
        return
    if kind in ('spot_weld', 'seam_weld', 'adhesive', 'solid_bolt'):   # FASE 11.4
        _joint_node(ctx, node, spec, kind)
        return
    if kind == 'tie':
        t = {'label': node.label}
        if props.get('tolerance_mm') not in (None, ''):
            t['tolerance'] = _num(props, 'tolerance_mm', node.label, 'la tolerancia', positive=True) * 1e-3
        if (props.get('tie_mode') or 'auto') == 'auto':
            t['auto'] = True
            pairs = _pairs(ctx, node)
            if pairs:
                t['pairs'] = pairs
        else:
            t['master'] = _side_faces(ctx, node, 'entity_ids', 'face_set', 'caras maestras')
            t['slave'] = _side_faces(ctx, node, 'slave_entity_ids', 'slave_face_set', 'caras esclavas')
            if not t['master'] or not t['slave']:
                raise GraphSpecError(f'"{node.label}": el tie necesita caras maestras y esclavas (o el modo automático).')
        spec.setdefault('ties', []).append(t)
        return
    coupling = props.get('coupling') or 'rigid'
    a = _add_coupling(ctx, node, _side_faces(ctx, node, 'entity_ids', 'face_set', 'lado A'), coupling, ' (A)')
    if kind == 'mass':                                  # point mass + rotary inertia on the faces (dynamics, gravity)
        c = {'label': node.label, 'kind': 'mass', 'a': a,
             'mass': _num(props, 'mass_kg', node.label, 'la masa', positive=True),
             'inertia': [_num(props, k, node.label, 'las inercias', default=0.0, nonneg=True)
                         for k in ('Ixx', 'Iyy', 'Izz')]}
        spec.setdefault('connectors', []).append(c)
        return
    b = None
    if not (kind == 'spring' and props.get('to_ground')):
        b = _add_coupling(ctx, node, _side_faces(ctx, node, 'entity_ids_b', 'face_set_b', 'lado B'), coupling,
                          ' (B)', prefix='b_')
    if kind == 'spring':
        ku = _unit(STIFFNESS_UNITS, props.get('k_unit'), node, 'N/mm')
        k = [float(props.get(c) or 0) * ku for c in ('kx', 'ky', 'kz')]
        k += [float(props.get(c) or 0) for c in ('krx', 'kry', 'krz')]          # N·m/rad
        if min(k) < 0 or not any(k):
            raise GraphSpecError(f'"{node.label}": el muelle necesita rigideces ≥ 0 y al menos una > 0.')
        c = {'label': node.label, 'kind': 'spring', 'a': a, 'b': b, 'stiffness': k}
    else:
        c = {'label': node.label, 'kind': 'bolt', 'a': a, 'b': b,
             'diameter': _num(props, 'diameter_mm', node.label, 'el diámetro del tornillo', positive=True) * 1e-3}
        if props.get('E_GPa') not in (None, ''):
            c['E'] = _num(props, 'E_GPa', node.label, 'el módulo E del tornillo', positive=True) * 1e9
        if props.get('preload') not in (None, '', 0):
            c['preload'] = _num(props, 'preload', node.label, 'el pretensado') * _unit(
                FORCE_UNITS, props.get('preload_unit'), node, 'kN')
    spec.setdefault('connectors', []).append(c)


def _contact_node(ctx: dict, node, spec: dict) -> None:
    """CONNECTOR «contacto» → spec ``contacts`` (fem/contact.py): separation + Coulomb friction between two bodies.
    ``tie_mode`` auto | faces (master ``entity_ids`` / ``face_set``, slave ``slave_entity_ids`` / ``slave_face_set``),
    ``friction`` μ (0 = frictionless), ``search_mm`` (gap still searched; empty = default), ``load_steps`` (the largest
    of all contact nodes → ``contact_settings``)."""
    props = node.properties or {}
    c = {'label': node.label, 'friction': _num(props, 'friction', node.label, 'el coeficiente de rozamiento')
         if props.get('friction') not in (None, '') else 0.0}
    if c['friction'] < 0:
        raise GraphSpecError(f'"{node.label}": el coeficiente de rozamiento debe ser ≥ 0.')
    if props.get('search_mm') not in (None, ''):
        c['search'] = _num(props, 'search_mm', node.label, 'la distancia de búsqueda', positive=True) * 1e-3
    if (props.get('tie_mode') or 'auto') == 'auto':
        c['auto'] = True
        pairs = _pairs(ctx, node)
        if pairs:
            c['pairs'] = pairs
    else:
        c['master'] = _side_faces(ctx, node, 'entity_ids', 'face_set', 'caras maestras')
        c['slave'] = _side_faces(ctx, node, 'slave_entity_ids', 'slave_face_set', 'caras esclavas')
        if not c['master'] or not c['slave']:
            raise GraphSpecError(f'"{node.label}": el contacto necesita caras maestras y esclavas (o el modo '
                                 'automático).')
    spec.setdefault('contacts', []).append(c)
    if props.get('load_steps') not in (None, ''):
        n = int(_num(props, 'load_steps', node.label, 'los pasos de carga', positive=True))
        st = spec.setdefault('contact_settings', {})
        st['load_steps'] = max(n, st.get('load_steps', 1))


def _joint_node(ctx: dict, node, spec: dict, kind: str) -> None:
    """FASE 11.4 joints. Welds / adhesive: side A ``entity_ids`` / ``face_set`` (the slave: its faces follow B),
    side B ``entity_ids_b`` / ``face_set_b``. Spot weld: ``weld_points`` [{x, y, z} mm] (one weld each) +
    ``diameter_mm`` (nugget); seam: ``path_points`` (≥ 2) + ``width_mm``; adhesive: ``thickness_mm``, ``E_GPa``, ``nu``
    → kn = E/t, kt = G/t. Solid bolt: the shank face (``entity_ids`` / ``face_set``) gives the axis and the body; the
    pretension section is at mid-shank or at ``point_x..`` (mm)."""
    props = node.properties or {}
    lbl = node.label
    if kind == 'solid_bolt':
        c = {'label': lbl, 'kind': 'solid_bolt',
             'shank': _side_faces(ctx, node, 'entity_ids', 'face_set', 'vástago')}
        if not c['shank']:
            raise GraphSpecError(f'"{lbl}": selecciona la cara cilíndrica del vástago del tornillo.')
        pt = [props.get(k) for k in ('point_x', 'point_y', 'point_z')]
        if all(v not in (None, '') for v in pt):
            c['point'] = [float(v) / 1000.0 for v in pt]
        if props.get('preload') not in (None, '', 0):
            c['preload'] = _num(props, 'preload', lbl, 'el pretensado') * _unit(
                FORCE_UNITS, props.get('preload_unit'), node, 'kN')
        spec.setdefault('connectors', []).append(c)
        return
    a = _side_faces(ctx, node, 'entity_ids', 'face_set', 'lado A')
    b = _side_faces(ctx, node, 'entity_ids_b', 'face_set_b', 'lado B')
    if not a or not b:
        raise GraphSpecError(f'"{lbl}": selecciona las caras de las dos piezas (lado A y lado B).')
    e = {'label': lbl, 'a': a, 'b': b}
    if props.get('tolerance_mm') not in (None, ''):
        e['tolerance'] = _num(props, 'tolerance_mm', lbl, 'la tolerancia', positive=True) * 1e-3
    if kind == 'adhesive':
        e.update(thickness=_num(props, 'thickness_mm', lbl, 'el espesor del adhesivo', positive=True) * 1e-3,
                 E=_num(props, 'E_GPa', lbl, 'el módulo E del adhesivo', positive=True) * 1e9)
        if props.get('nu') not in (None, ''):
            e['nu'] = _num(props, 'nu', lbl, 'el coeficiente de Poisson del adhesivo')
        spec.setdefault('adhesives', []).append(e)
        return
    if kind == 'spot_weld':
        pts = _points_mm(node, 'weld_points', 'cada punto de soldadura')
        if not pts:
            raise GraphSpecError(f'"{lbl}": añade al menos un punto de soldadura (x, y, z en mm).')
        e.update(kind='spot', points=pts,
                 diameter=_num(props, 'diameter_mm', lbl, 'el diámetro de la pepita', positive=True) * 1e-3)
    else:
        pts = _points_mm(node, 'path_points', 'el recorrido del cordón')
        if len(pts) < 2:
            raise GraphSpecError(f'"{lbl}": el cordón necesita al menos dos puntos de su recorrido (mm).')
        e.update(kind='seam', points=pts,
                 width=_num(props, 'width_mm', lbl, 'el ancho del cordón', positive=True) * 1e-3)
    spec.setdefault('welds', []).append(e)


ANALYSIS_TYPES = ('static', 'modal', 'harmonic', 'transient', 'buckling', 'spectrum', 'random')
BASE_DIRS = {'x': [1.0, 0.0, 0.0], 'y': [0.0, 1.0, 0.0], 'z': [0.0, 0.0, 1.0]}
PSD_UNITS = {'g2/Hz': 9.80665 ** 2, '(m/s2)2/Hz': 1.0}
TIME_UNITS_S = {'s': 1.0, 'ms': 1e-3}


def _analysis(spec: dict, nodes: list) -> None:
    """ANALYSIS node (FASE 11.1) → spec ``analysis`` (fem/dynamics.py). Static (or no node) adds nothing: the hash of
    static studies is unchanged. Damping: ``damping_kind`` modal (``zeta`` %) | rayleigh (``alpha`` 1/s, ``beta`` s);
    probes [[x, y, z] mm]; transient times in ``time_unit`` s | ms."""
    active = [n for n in nodes if ((n.properties or {}).get('analysis_type') or 'static') != 'static']
    if not active:
        return
    if len(active) > 1:
        raise GraphSpecError('El estudio tiene más de un nodo de análisis dinámico: deja solo uno.')
    node = active[0]
    p = node.properties or {}
    lbl = node.label
    kind = p.get('analysis_type')
    if kind not in ANALYSIS_TYPES:
        raise GraphSpecError(f'"{lbl}": tipo de análisis «{kind}» desconocido (static | modal | harmonic | transient '
                             '| buckling | spectrum | random).')
    if kind == 'buckling':
        spec['analysis'] = {'type': 'buckling',
                            'n_modes': int(_num(p, 'n_modes', lbl, 'el número de modos', default=4, positive=True))}
        return
    if kind == 'modal':
        a = {'type': 'modal', 'n_modes': int(_num(p, 'n_modes', lbl, 'el número de modos', default=10, positive=True))}
        if p.get('shift_hz') not in (None, '', 0):
            a['shift_hz'] = _num(p, 'shift_hz', lbl, 'la frecuencia de desplazamiento', positive=True)
        if p.get('prestress'):                       # pre-stressed modal: K + f·K_G(σ of the study's loads)
            a['prestress'] = True
            a['prestress_factor'] = _num(p, 'prestress_factor', lbl, 'el factor de pretensado', default=1.0)
        spec['analysis'] = a
        return
    a = {'type': kind}
    if (p.get('damping_kind') or 'modal') == 'rayleigh':
        a['damping'] = {'alpha': _num(p, 'alpha', lbl, 'α de Rayleigh', default=0.0, nonneg=True),
                        'beta': _num(p, 'beta', lbl, 'β de Rayleigh', default=0.0, nonneg=True)}
    else:
        a['damping'] = {'zeta': _num(p, 'zeta', lbl, 'el amortiguamiento ζ', default=5.0 if kind == 'spectrum' else 2.0,
                                     nonneg=True) / 100.0}
    if kind in ('spectrum', 'random') or p.get('base_excitation'):
        a['base'] = _base_excitation(p, lbl, accel=kind in ('harmonic', 'transient'))
    probes = [[q.get('x'), q.get('y'), q.get('z')] if isinstance(q, dict) else q for q in (p.get('probes') or [])]
    probes = [q for q in probes if q and len(q) >= 3 and all(v not in (None, '') for v in q[:3])]
    if probes:
        try:
            a['probes'] = [[float(v) / 1000.0 for v in q[:3]] for q in probes]
        except (TypeError, ValueError):
            raise GraphSpecError(f'"{lbl}": los puntos de medida necesitan x, y, z en mm.')
    if p.get('n_output') not in (None, ''):
        a['n_output'] = int(_num(p, 'n_output', lbl, 'el número de resultados guardados', positive=True))
    if kind == 'spectrum':
        acc = _unit(ACCEL_UNITS, p.get('spectrum_unit') or 'g', node, 'g')
        absc = p.get('spectrum_abscissa') or 'period'
        if absc not in ('period', 'frequency'):
            raise GraphSpecError(f'"{lbl}": la abscisa del espectro es «period» (s) o «frequency» (Hz).')
        a.update({'n_modes': int(_num(p, 'n_modes', lbl, 'el número de modos', default=20, positive=True)),
                  'spectrum': {'points': [[x, y * acc] for x, y in _xy_table(p.get('spectrum_table'), lbl,
                                                                           'la tabla del espectro (abscisa, Sa)')],
                               'abscissa': absc},
                  'combination': 'srss' if p.get('combination') == 'srss' else 'cqc',
                  'missing_mass': bool(p.get('missing_mass'))})
        spec['analysis'] = a
        return
    if kind == 'random':
        un = p.get('psd_unit') or 'g2/Hz'
        if un not in PSD_UNITS:
            raise GraphSpecError(f'"{lbl}": unidad de PSD «{un}» no reconocida (g2/Hz | (m/s2)2/Hz).')
        a.update({'n_modes': int(_num(p, 'n_modes', lbl, 'el número de modos', default=30, positive=True)),
                  'psd': {'points': [[x, y * PSD_UNITS[un]] for x, y in _xy_table(p.get('psd_table'), lbl,
                                                                                 'la tabla de la PSD (f, G)')]}})
        spec['analysis'] = a
        return
    if kind == 'harmonic':
        a.update({'f_start': _num(p, 'f_start', lbl, 'la frecuencia inicial', default=0.0, nonneg=True),
                  'f_end': _num(p, 'f_end', lbl, 'la frecuencia final', positive=True),
                  'n_freq': int(_num(p, 'n_freq', lbl, 'el número de frecuencias', default=100, positive=True)),
                  'spacing': 'log' if p.get('spacing') == 'log' else 'linear',
                  'method': 'direct' if p.get('method') == 'direct' else 'modal'})
        if a['method'] == 'modal':
            a['n_modes'] = int(_num(p, 'n_modes', lbl, 'el número de modos', default=30, positive=True))
        spec['analysis'] = a
        return
    ts = TIME_UNITS_S.get(p.get('time_unit') or 's')
    if ts is None:
        raise GraphSpecError(f'"{lbl}": unidad de tiempo «{p.get("time_unit")}» no reconocida (s | ms).')
    a.update({'t_end': _num(p, 't_end', lbl, 'el tiempo final', positive=True) * ts,
              'n_steps': int(_num(p, 'n_steps', lbl, 'el número de pasos', default=200, positive=True)),
              'scheme': 'hht' if p.get('scheme') == 'hht' else 'newmark'})
    if a['scheme'] == 'hht' and p.get('hht_alpha') not in (None, ''):
        a['hht_alpha'] = _num(p, 'hht_alpha', lbl, 'α de HHT')
    lt = p.get('load_time') or 'step'
    load_time = {'type': lt}
    if lt in ('ramp', 'half_sine'):
        load_time['t1'] = _num(p, 't1', lbl, 'la duración de la rampa / pulso', positive=True) * ts
    elif lt == 'sine':
        load_time['f'] = _num(p, 'f_load', lbl, 'la frecuencia de la carga', positive=True)
    elif lt == 'table':
        try:
            load_time['points'] = [[float(t) * ts, float(v)] for t, v in (p.get('load_table') or [])]
        except (TypeError, ValueError):
            raise GraphSpecError(f'"{lbl}": la tabla de carga necesita pares (t, factor).')
    elif lt != 'step':
        raise GraphSpecError(f'"{lbl}": función temporal «{lt}» desconocida (step | ramp | half_sine | sine | table).')
    a['load_time'] = load_time
    spec['analysis'] = a


def _xy_table(rows, lbl: str, what: str) -> list:
    """[[x, y], …] or [{x, y}, …] → floats (≥ 2 rows)."""
    out = []
    for r in rows or []:
        try:
            x, y = (r.get('x'), r.get('y')) if isinstance(r, dict) else (r[0], r[1])
            out.append([float(x), float(y)])
        except (TypeError, ValueError, IndexError, KeyError):
            raise GraphSpecError(f'"{lbl}": {what} necesita pares de números.')
    if len(out) < 2:
        raise GraphSpecError(f'"{lbl}": {what} necesita al menos 2 puntos.')
    return out


def _base_excitation(p: dict, lbl: str, accel: bool) -> dict:
    """ANALYSIS base excitation: ``base_dir`` x | y | z | custom (``base_dx..dz``), ``base_accel`` + ``base_accel_unit``
    m/s² | g (harmonic amplitude / transient scale of λ(t); the spectrum / PSD carry their own amplitude)."""
    k = p.get('base_dir') or 'x'
    if k == 'custom':
        try:
            d = [float(p.get(c) or 0) for c in ('base_dx', 'base_dy', 'base_dz')]
        except (TypeError, ValueError):
            raise GraphSpecError(f'"{lbl}": la dirección de la base necesita dx, dy, dz numéricos.')
        if not any(d):
            raise GraphSpecError(f'"{lbl}": la dirección de la base no puede ser nula.')
    elif k in BASE_DIRS:
        d = BASE_DIRS[k]
    else:
        raise GraphSpecError(f'"{lbl}": dirección de la base «{k}» desconocida (x | y | z | custom).')
    b = {'direction': d}
    if accel:
        u = ACCEL_UNITS.get(p.get('base_accel_unit') or 'g')
        if u is None:
            raise GraphSpecError(f'"{lbl}": unidad de aceleración «{p.get("base_accel_unit")}» no reconocida (m/s2 | g).')
        b['accel'] = _num(p, 'base_accel', lbl, 'la aceleración de la base', default=1.0) * u
        if b['accel'] == 0:
            raise GraphSpecError(f'"{lbl}": la aceleración de la base debe ser ≠ 0.')
    return b


RANS_MODELS = {'rans_k_epsilon': 'k_epsilon', 'rans_k_omega_sst': 'k_omega_sst'}   # graph flow_model → spec model


def _turbulence_settings(props: dict, label: str, flow_model: str = 'rans_k_epsilon') -> dict:
    """MATERIAL fluid with ``flow_model: 'rans_k_epsilon' | 'rans_k_omega_sst'`` → spec ``turbulence`` (SI).
    ``wall_distance_mm`` empty = automatic (½ wall-element height); inlet intensity in %, length scale in mm (empty =
    0.07 × smallest extent)."""
    t = {'model': RANS_MODELS[flow_model]}
    if props.get('wall_distance_mm') not in (None, ''):
        t['wall_distance'] = _num(props, 'wall_distance_mm', label, 'la distancia de pared δ') * 1e-3
        if not t['wall_distance'] > 0:
            raise GraphSpecError(f'"{label}": la distancia de pared δ debe ser > 0 mm.')
    if props.get('inlet_intensity') not in (None, ''):
        t['inlet_intensity'] = _num(props, 'inlet_intensity', label, 'la intensidad turbulenta') / 100.0
        if not 0 < t['inlet_intensity'] < 1:
            raise GraphSpecError(f'"{label}": la intensidad turbulenta de entrada va entre 0 y 100 %.')
    if props.get('inlet_length_mm') not in (None, ''):
        t['inlet_length_scale'] = _num(props, 'inlet_length_mm', label, 'la escala de longitud') * 1e-3
    return t


def _target(entry: dict, faces, props: dict, default: str, face: bool = False) -> None:
    """Selected CAD faces, else the node's ``face_set`` / ``node_set`` (parametric beam:
    'fixed', 'tip', '@free' = rest of the surface)."""
    if faces:
        entry['face_set'] = faces
    elif face or props.get('face_set'):
        entry['face_set'] = props.get('face_set') or default
    else:
        entry['node_set'] = props.get('node_set', default)


def _unit(table: dict, unit: str, node: DesignNode, default: str) -> float:
    u = (unit or default).strip()
    if u not in table:
        raise GraphSpecError(f'"{node.label}": unidad "{u}" no reconocida '
                             f'(usa {", ".join(table)}).')
    return table[u]


def _load_node_to_entry(ctx: dict, node: DesignNode, geometry_id: str = None) -> dict:
    """Convert LOAD node to solver LOAD entry (SI units)."""
    props = node.properties or {}
    load_type = props.get('load_type', 'force')
    mag = float(props.get('magnitude', 0) or 0)
    # defaults match NodePanel (Dz = -1)
    dx = float(props.get('dir_x', 0) or 0)
    dy = float(props.get('dir_y', 0) or 0)
    dz = float(props.get('dir_z', -1) if props.get('dir_z') is not None else -1)
    norm = math.sqrt(dx * dx + dy * dy + dz * dz)
    if norm > 1e-12:
        dx, dy, dz = dx / norm, dy / norm, dz / norm

    if load_type == 'wind':                       # shallow water: wind stress over the 2D domain
        return _sw_wind(node)
    if load_type == 'outfall':                    # shallow water: point discharge (water + species)
        return _sw_outfall(node)
    entry = {'label': node.label}
    if load_type in THERMAL_LOAD_TYPES:
        faces = _faces(ctx, node)
        if load_type == 'heat_source':
            entry['heat_source'] = mag * _unit(SOURCE_UNITS, props.get('unit'), node, 'W/m³')
            return entry
        if load_type == 'heat_flux':
            entry['heat_flux'] = mag * _unit(FLUX_UNITS, props.get('unit'), node, 'W/m²')
            _target(entry, faces, props, 'tip', face=True)
        else:   # convection
            h = props.get('h')
            if h in (None, '') or float(h) <= 0:
                raise GraphSpecError(f'"{node.label}": la convección necesita h > 0 (W/m²·K).')
            entry['convection'] = {'h': float(h), 'T_inf': float(props.get('T_inf') or 0.0)}
            _target(entry, faces, props, '@free', face=True)
        if geometry_id:
            entry['geometry_id'] = geometry_id
        return entry
    if load_type == 'surface_charge':             # free charge density on a face (piezoelectric)
        entry['surface_charge'] = mag * {'C/m²': 1.0, 'mC/m²': 1e-3, 'µC/m²': 1e-6}.get(props.get('unit') or 'C/m²', 1.0)
        _target(entry, _faces(ctx, node), props, 'z1', face=True)
        if geometry_id:
            entry['geometry_id'] = geometry_id
        return entry
    if load_type in TRANSPORT_LOAD_TYPES:         # species transport (units: concentration c, m, s)
        entry['species'] = int(props.get('species') or 0)
        hist = _history(props, node.label)
        if hist:
            entry['history'] = hist
        if load_type == 'species_source':         # uniform volumetric source [c/s]
            entry['species_source'] = mag
            return entry
        if load_type == 'point_source':           # discharge [c·m³/s] (mg/L → g/s) at a point given in mm
            try:
                pt = [float(props.get(k)) / 1000.0 for k in ('x', 'y', 'z')]
            except (TypeError, ValueError):
                raise GraphSpecError(f'"{node.label}": el vertido puntual necesita el punto x, y, z (mm).')
            entry['point_source'] = {'point': pt, 'rate': mag}
            return entry
        faces = _faces(ctx, node)
        if load_type == 'species_flux':           # [c·m/s] into the body
            entry['species_flux'] = mag
            _target(entry, faces, props, 'tip', face=True)
        else:                                      # exchange k (c_ext − c) with the atmosphere / bed
            entry['exchange'] = {'k': _num(props, 'k', node.label, 'el coeficiente de intercambio k (m/s)',
                                           nonneg=True),
                                 'c_ext': _num(props, 'c_ext', node.label, 'la concentración exterior', default=0.0)}
            _target(entry, faces, props, '@free', face=True)
        if geometry_id:
            entry['geometry_id'] = geometry_id
        return entry
    if load_type in DARCY_LOAD_TYPES:             # groundwater (head m, rates SI after the unit tables)
        hist = _history(props, node.label)
        if hist:
            entry['history'] = hist
        if load_type == 'well':                   # positive = extraction; screen faces or a point (mm)
            rate = mag * _unit(WELL_UNITS, props.get('unit'), node, 'm³/s')
            if props.get('at_point'):
                try:
                    pt = [float(props.get(k)) / 1000.0 for k in ('x', 'y', 'z')]
                except (TypeError, ValueError):
                    raise GraphSpecError(f'"{node.label}": el pozo puntual necesita el punto x, y, z (mm).')
                entry['well'] = {'rate': rate, 'point': pt}
                return entry
            entry['well'] = {'rate': rate}
            _target(entry, _faces(ctx, node), props, 'tip', face=True)
        elif load_type == 'recharge':             # infiltration into the body [m/s]
            entry['recharge'] = mag * _unit(RECHARGE_UNITS, props.get('unit'), node, 'mm/d')
            _target(entry, _faces(ctx, node), props, 'z1', face=True)
        else:                                     # leakage C (h_ext − h): river bed / leaky aquitard
            cu = {'1/s': 1.0, '1/d': 1 / 86400.0}.get(props.get('conductance_unit') or '1/d')
            if cu is None:
                raise GraphSpecError(f'"{node.label}": unidad de conductancia no reconocida (1/s, 1/d).')
            entry['leakage'] = {'conductance': _num(props, 'conductance', node.label, 'la conductancia de goteo',
                                                    nonneg=True) * cu,
                                'head': _num(props, 'head', node.label, 'la carga exterior (m)')}
            _target(entry, _faces(ctx, node), props, 'z1', face=True)
        if geometry_id:
            entry['geometry_id'] = geometry_id
        return entry
    if load_type == 'magnetic_flux':              # normal flux density entering the face [T]
        entry['magnetic_flux'] = mag * {'T': 1.0, 'mT': 1e-3}.get(props.get('unit') or 'T', 1.0)
        _target(entry, _faces(ctx, node), props, 'tip', face=True)
        if geometry_id:
            entry['geometry_id'] = geometry_id
        return entry
    if load_type == 'gravity':
        g = mag * _unit(ACCEL_UNITS, props.get('unit'), node, 'm/s²') if mag else 9.80665
        entry['gravity'] = [g * dx, g * dy, g * dz]
        return entry
    if ctx.get('frame'):                          # FASE 11.9: node forces / moments, line loads
        from app.design.services.frame_spec import frame_load
        return frame_load(node, load_type, mag, (dx, dy, dz))
    if load_type == 'remote_force':               # force + moment at a reference point on faces
        return _remote_load(ctx, node, (dx, dy, dz))
    if load_type not in ('force', 'pressure'):
        raise GraphSpecError(f'"{node.label}": el tipo de carga "{load_type}" aún no está soportado '
                             '(disponibles: force, pressure, gravity, heat_flux, convection, heat_source, '
                             'species_flux, exchange, species_source, point_source, recharge, well, leakage).')

    if ctx.get('shell'):                          # shells: whole surface / an edge / a point (mm)
        if load_type == 'pressure':
            entry['pressure'] = mag * _unit(PRESSURE_UNITS, props.get('unit'), node, 'Pa')
            fs = _faces(ctx, node) or props.get('face_set')
            if fs:
                entry['face_set'] = fs
            return entry
        f = mag * _unit(FORCE_UNITS, props.get('unit'), node, 'N')
        entry['force'] = [f * dx, f * dy, f * dz]
        if props.get('at_point'):
            try:
                entry['point'] = [float(props.get(k)) / 1000.0 for k in ('x', 'y', 'z')]
            except (TypeError, ValueError):
                raise GraphSpecError(f'"{node.label}": la fuerza puntual necesita el punto x, y, z (mm).')
        else:
            entry['node_set'] = _faces(ctx, node) or props.get('face_set') or props.get('node_set') or 'x1'
        return entry
    faces = _faces(ctx, node)
    if load_type == 'pressure':
        if not faces and not props.get('face_set'):
            raise GraphSpecError(f'"{node.label}": la presión necesita caras seleccionadas.')
        entry['face_set'] = faces or props['face_set']      # parametric beam: named face set
        entry['pressure'] = mag * _unit(PRESSURE_UNITS, props.get('unit'), node, 'Pa')
    else:
        f = mag * _unit(FORCE_UNITS, props.get('unit'), node, 'N')
        entry['force'] = [f * dx, f * dy, f * dz]
        if faces:
            entry['face_set'] = faces
        else:
            entry['node_set'] = props.get('node_set', 'tip')
    if geometry_id:
        entry['geometry_id'] = geometry_id
    return entry
