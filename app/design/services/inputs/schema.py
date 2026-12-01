"""Declarative input schema of the DesignGraph nodes (FASE 11.15).

One source of truth for what a node property may contain. The same data is served to the frontend
(``GET /api/design/graph/input-schema``) and evaluated there by ``utils/inputRules.js`` with identical semantics
(parity fixture ``tests/fixtures/input_rules_cases.json``, checked by both test suites).

Node = {'fields': {...}, 'cross': [...], 'discriminator': key, 'default': value, 'variants': {value: {...}}}.
The common fields apply to every variant; a variant adds its own fields / cross rules. Field rule:

    type      number | integer | enum | bool | string | vec3 | list
    label     shown in messages;  unit: shown next to the label
    gt ge lt le   bounds (numbers / integers)
    values    allowed values (enum)
    required  only checked in mode 'complete' (preflight, run): a node can be saved half filled

Cross rule {'a', 'op' (gt ge lt le ne), 'b' (another key) | 'value' (a number), 'message'}: checked when both
sides are present. Absent = missing key, None or ''. Numbers may come as numeric strings (the forms send text).
The rules never reject what ``graph_to_solver_spec`` accepts and solves correctly: they reject what it would turn
into an error later, a NaN, or a silently wrong model.
"""
from __future__ import annotations

import math
import re

# ── field constructors ───────────────────────────────────────────────────────


def num(label, unit=None, **kw):
    return {'type': 'number', 'label': label, **({'unit': unit} if unit else {}), **kw}


def pos(label, unit=None, **kw):
    return num(label, unit, gt=0, **kw)


def nonneg(label, unit=None, **kw):
    return num(label, unit, ge=0, **kw)


def integer(label, **kw):
    return {'type': 'integer', 'label': label, **kw}


def enum(label, values, **kw):
    return {'type': 'enum', 'label': label, 'values': list(values), **kw}


def boolean(label, **kw):
    return {'type': 'bool', 'label': label, **kw}


def vec3(label, unit=None, **kw):
    return {'type': 'vec3', 'label': label, **({'unit': unit} if unit else {}), **kw}


def cross(a, op, b=None, message='', value=None):
    r = {'a': a, 'op': op, 'message': message}
    if value is not None:
        r['value'] = value
    else:
        r['b'] = b
    return r


FORCE_UNITS = ['N', 'kN', 'MN', 'lbf']
PRESSURE_UNITS = ['Pa', 'kPa', 'MPa', 'GPa', 'psi', 'bar']
TIME_UNITS = ['s', 'min', 'h', 'd']

# ── MATERIAL ─────────────────────────────────────────────────────────────────

ELASTIC = {'E': pos('E', 'Pa'), 'nu': num('ν', gt=-1, lt=0.5)}
THERMAL = {'k': pos('Conductividad k', 'W/m·K'), 'alpha': num('Dilatación α', '1/K'), 'T_ref': num('T de referencia', '°C'),
           'k1': pos('k1', 'W/m·K'), 'k2': pos('k2', 'W/m·K'), 'k3': pos('k3', 'W/m·K'),
           'alpha1': num('α1', '1/K'), 'alpha2': num('α2', '1/K'), 'alpha3': num('α3', '1/K')}

PIEZO = {k: pos(k, 'Pa', required=True) for k in ('c11', 'c33', 'c44', 'c66')}
PIEZO.update({k: num(k, 'Pa', required=True) for k in ('c12', 'c13')})
PIEZO.update({k: num(k, 'C/m²', required=True) for k in ('e31', 'e33', 'e15')})
PIEZO.update({k: pos(k + ' (relativa)', required=True) for k in ('eps11', 'eps33')})
PIEZO.update({'axis_1': vec3('Eje material 1'), 'axis_2': vec3('Eje material 2')})

FLUID_MODELS = ['stokes', 'navier_stokes', 'rans_k_epsilon', 'rans_k_omega_sst']

MATERIAL = {
    'discriminator': 'model_type', 'default': 'linear_elastic_isotropic',
    'fields': {'rho': nonneg('Densidad ρ', 'kg/m³'), **ELASTIC, **THERMAL,
               'cp': pos('Calor específico cp', 'J/kg·K'),
               'E_std': nonneg('σ de E', 'Pa'), 'nu_std': nonneg('σ de ν'), 'rho_std': nonneg('σ de ρ', 'kg/m³'),
               'yield_strength': pos('Límite elástico σy', 'Pa')},
    'variants': {
        'linear_elastic_isotropic': {},
        'thermoelastic': {},
        'fourier_isotropic': {},
        'linear_elastic_orthotropic': {
            'fields': {**{k: pos(k, 'Pa', required=True) for k in ('E1', 'E2', 'E3', 'G12', 'G13', 'G23')},
                       **{k: num(k, gt=-1, lt=1, required=True) for k in ('nu12', 'nu13', 'nu23')},
                       'axis_1': vec3('Eje material 1'), 'axis_2': vec3('Eje material 2')}},
        'elastoplastic_vonmises': {
            'fields': {'yield_strength': pos('Límite elástico σy', 'Pa', required=True),
                       'hardening_type': enum('Endurecimiento', ['perfect', 'linear', 'voce', 'fit']),
                       'H': nonneg('Módulo de endurecimiento H', 'Pa'), 'hardening_Q': nonneg('Q de Voce', 'Pa'),
                       'hardening_b': nonneg('b de Voce'), 'load_steps': integer('Pasos de carga', ge=1, le=1000),
                       'unload': boolean('Descarga')}},
        'hyperelastic_neohookean': {'fields': {'load_steps': integer('Pasos de carga', ge=1, le=1000)}},
        'viscoelastic_maxwell': {
            'fields': {'t_end': pos('Tiempo final', 's'), 'time_steps': integer('Pasos de tiempo', ge=1, le=100000),
                       'load_history': enum('Historia de carga', ['creep', 'ramp', 'recovery']),
                       't_ramp': pos('Rampa', 's'), 't_unload': pos('Descarga', 's'),
                       'prony_terms': {'type': 'list', 'label': 'Términos de Prony'}},
            'cross': [cross('t_unload', 'lt', 't_end', 'La descarga debe ocurrir antes del tiempo final.'),
                      cross('t_ramp', 'le', 't_end', 'La rampa no puede durar más que el tiempo final.')]},
        'piezoelectric': {'fields': PIEZO},
        'thermopiezoelectric': {'fields': {**PIEZO, 'p3': num('Coeficiente piroeléctrico p3', 'C/m²·K', required=True)}},
        'newtonian_fluid': {
            'fields': {'mu': pos('Viscosidad μ', 'Pa·s', required=True), 'flow_model': enum('Modelo de flujo', FLUID_MODELS),
                       'stabilization': enum('Estabilización', ['none', 'supg']), 'transient': boolean('Transitorio'),
                       't_end': pos('Tiempo final'), 'time_unit': enum('Unidad de tiempo', TIME_UNITS),
                       'time_steps': integer('Pasos de tiempo', ge=1, le=100000), 'scheme': enum('Esquema', ['bdf2', 'be']),
                       'n_output': integer('Salidas', ge=1, le=500),
                       'wall_distance_mm': pos('Distancia de pared δ', 'mm'),
                       'inlet_intensity': num('Intensidad turbulenta', '%', gt=0, lt=100),
                       'inlet_length_mm': pos('Escala de longitud', 'mm'),
                       'inner_iterations': integer('Subiteraciones', ge=1, le=100), 'steady_tol': pos('Tolerancia estacionaria'),
                       'average_from': nonneg('Promediar desde')},
            'cross': [cross('average_from', 'lt', 't_end', 'El promedio debe empezar antes del tiempo final.')]},
        'linear_magnetic': {
            'fields': {'mu_r': pos('Permeabilidad relativa μr', required=True), 'Br_x': num('Br x', 'T'),
                       'Br_y': num('Br y', 'T'), 'Br_z': num('Br z', 'T'),
                       'saturation': enum('Saturación', ['none', 'tanh', 'table']),
                       'Js': pos('Polarización de saturación Js', 'T')}},
        'scalar_transport': {
            'fields': {'velocity_source': enum('Origen de la velocidad', ['uniform', 'run']),
                       'reaction_model': enum('Reacción', ['none', 'streeter_phelps']),
                       'stabilization': enum('Estabilización', ['supg', 'none']), 'transient': boolean('Transitorio'),
                       't_end': pos('Tiempo final'), 'time_unit': enum('Unidad de tiempo', TIME_UNITS),
                       'time_steps': integer('Pasos de tiempo', ge=1, le=100000),
                       'scheme': enum('Esquema', ['bdf2', 'cn', 'be', 'theta']), 'n_output': integer('Salidas', ge=1, le=500),
                       'kd': pos('kd'), 'ka': pos('ka'), 'do_sat': pos('OD de saturación'),
                       'rate_unit': enum('Unidad de tasa', ['1/s', '1/h', '1/d']),
                       'porous': boolean('Medio poroso'), 'porosity': num('Porosidad', gt=0, le=1),
                       'alpha_L': nonneg('Dispersividad longitudinal', 'm'), 'alpha_T': nonneg('Dispersividad transversal', 'm'),
                       'species': {'type': 'list', 'label': 'Especies'}},
            'cross': [cross('alpha_T', 'le', 'alpha_L', 'La dispersividad transversal no debe superar a la longitudinal.')]},
        'porous_medium': {
            'fields': {'K': pos('Conductividad hidráulica K', required=True), 'K_unit': enum('Unidad de K', ['m/s', 'cm/s', 'm/d']),
                       'Kz_ratio': pos('Anisotropía Kz/Kh'), 'Ss': nonneg('Almacenamiento específico Ss', '1/m'),
                       'porosity': num('Porosidad', gt=0, le=1), 'initial_head': num('Carga inicial', 'm'),
                       'transient': boolean('Transitorio'), 't_end': pos('Tiempo final'),
                       'time_unit': enum('Unidad de tiempo', TIME_UNITS),
                       'time_steps': integer('Pasos de tiempo', ge=1, le=100000), 'dt_growth': num('Crecimiento de Δt', ge=1, le=2),
                       'scheme': enum('Esquema', ['bdf2', 'cn', 'be']), 'n_output': integer('Salidas', ge=1, le=500)}},
        'shallow_water': {
            'fields': {'manning_n': nonneg('Manning n', 's/m^(1/3)', le=0.5), 'nu_t': nonneg('Viscosidad turbulenta', 'm²/s'),
                       'h_dry': pos('Calado seco', 'm'), 'order': enum('Orden', [1, 2, '1', '2']),
                       'cfl': num('CFL', gt=0, le=1), 'coriolis': boolean('Coriolis'), 'eta0': num('Nivel inicial', 'm'),
                       't_end': pos('Duración', required=True), 'time_unit': enum('Unidad de tiempo', TIME_UNITS),
                       'n_output': integer('Salidas', ge=1, le=500),
                       'vertical_layers': integer('Capas σ', ge=1, le=100),
                       'closure': enum('Cierre vertical', ['k_epsilon', 'constant']), 'eos': enum('Ecuación de estado', ['unesco', 'linear']),
                       'nu_v': pos('Viscosidad vertical', 'm²/s'), 'kappa_v': pos('Difusividad vertical', 'm²/s'),
                       'D_h': nonneg('Difusividad horizontal', 'm²/s'), 'bottom_z0_mm': pos('Rugosidad del fondo z₀', 'mm'),
                       'dispersion_model': enum('Dispersión', ['constant', 'elder']),
                       'elder_kL': nonneg('Coeficiente longitudinal de Elder', le=1e4),
                       'elder_kT': nonneg('Coeficiente transversal de Elder', le=1e4),
                       'species': {'type': 'list', 'label': 'Especies'}},
            'cross': [cross('elder_kT', 'le', 'elder_kL', 'El coeficiente transversal no debe superar al longitudinal.')]},
    },
}

# ── GEOMETRY ─────────────────────────────────────────────────────────────────

GEOMETRY = {
    'fields': {'shape': enum('Forma', ['beam', 'domain_2d', 'shell_plate', 'shell_cylinder', 'frame']),
               # FASE 11.9: frames of beams (+ superelements)
               'frame_nodes': {'type': 'list', 'label': 'Nudos del pórtico'},
               'frame_members': {'type': 'list', 'label': 'Barras del pórtico'},
               'frame_sections': {'type': 'list', 'label': 'Secciones'},
               'frame_superelements': {'type': 'list', 'label': 'Superelementos'},
               # FASE 11.7: shells (gauge = thickness_mm)
               'thickness_mm': pos('Espesor de la lámina', 'mm'), 'radius_mm': pos('Radio', 'mm'),
               'angle_deg': num('Ángulo abierto', '°', gt=0, le=360), 'n_div_y': integer('Divisiones (ancho)', ge=1, le=2000),
               'shell_face_ids': {'type': 'list', 'label': 'Caras de referencia de la lámina'},
               'shell_element': enum('Elemento de lámina', ['MITC3', 'MITC6']),
               'length_mm': pos('Longitud', 'mm'), 'width_mm': pos('Ancho', 'mm'), 'height_mm': pos('Alto', 'mm'),
               'n_div': integer('Divisiones', ge=1, le=2000), 'element_order': enum('Orden de elemento', [1, 2, '1', '2']),
               'mesh_size_mm': pos('Tamaño de elemento', 'mm'), 'tier': integer('Tier', ge=0, le=3),
               'morphs': {'type': 'list', 'label': 'Parámetros geométricos'},
               'morph_constraints': {'type': 'list', 'label': 'Restricciones del morphing'},
               'morph_keep_clearances': boolean('Conservar holguras del ensamblaje'),
               'morph_clearance_tol_mm': pos('Distancia de contacto para las holguras', 'mm'),
               # FASE 11.6: geometry as built (scan of the real part)
               'as_built_factor': enum('Uso del escaneo', [1, -1, '1', '-1']),
               'as_built_trim': num('Fracción de puntos en la alineación', ge=0.5, le=1),
               'as_built_tolerance_mm': pos('Tolerancia de forma', 'mm'),
               'as_built_max_distance_mm': pos('Distancia máxima (puntos atípicos)', 'mm'),
               'as_built_radius_mm': pos('Radio de suavizado', 'mm'),
               'as_built_landmarks': {'type': 'list', 'label': 'Puntos de referencia del escaneo'},
               'as_built_constraints': {'type': 'list', 'label': 'Restricciones de la geometría fabricada'},
               # FASE 11.7: feature size templates, per-solid sizes of an assembly
               'mesh_templates': boolean('Plantillas de tamaño por rasgo'),
               'mesh_fillet_per_90': integer('Elementos por 90° de redondeo', ge=0, le=16),
               'mesh_hole_per_360': integer('Elementos por vuelta de agujero', ge=0, le=96),
               'mesh_chamfer_across': integer('Elementos a lo ancho de un chaflán', ge=0, le=8),
               'solid_mesh_sizes': {'type': 'list', 'label': 'Tamaño de elemento por sólido'}},
}

# ── BC ───────────────────────────────────────────────────────────────────────

BC_TYPES = ['fixed', 'pinned', 'roller_x', 'roller_y', 'roller_z', 'symmetry', 'remote_displacement', 'temperature',
            'voltage', 'velocity', 'magnetic_potential', 'coil', 'concentration', 'hydraulic_head',
            'tide', 'river_inflow', 'open_boundary', 'coast']

BC = {
    'discriminator': 'bc_type', 'default': 'fixed',
    'fields': {'value': num('Valor', 'm'), 'keep_solid': boolean('Mantener sólido (topología)'),
               'shell_support': enum('Apoyo de lámina', ['clamped', 'hinged', 'symmetry_x', 'symmetry_y', 'symmetry_z',
                                                         'diaphragm_x', 'diaphragm_y', 'diaphragm_z']),
               'dofs': {'type': 'list', 'label': 'Grados de libertad'},
               'frame_nodes': {'type': 'list', 'label': 'Nudos del pórtico'}},
    'variants': {
        **{t: {} for t in ('fixed', 'pinned', 'roller_x', 'roller_y', 'roller_z', 'symmetry', 'coast')},
        'remote_displacement': {'fields': {'coupling': enum('Acoplamiento', ['rigid', 'distributing']),
                                           **{k: num(k, 'mm') for k in ('ux_mm', 'uy_mm', 'uz_mm')},
                                           **{k: num(k, '°') for k in ('rx_deg', 'ry_deg', 'rz_deg')}}},
        'temperature': {'fields': {'temperature': num('Temperatura', '°C', gt=-273.15, required=True)}},
        'voltage': {'fields': {'voltage': num('Potencial', 'V', required=True)}},
        'velocity': {'fields': {'vx': num('vx'), 'vy': num('vy'), 'vz': num('vz'), 'unit': enum('Unidad', ['m/s', 'mm/s']),
                                'turbulence_intensity': num('Intensidad turbulenta', '%', gt=0, lt=100),
                                'turbulence_length_mm': pos('Escala de longitud', 'mm'), 't_ramp': pos('Rampa')}},
        'magnetic_potential': {'fields': {'magnetic_potential': num('Potencial magnético ψ', 'A', required=True)}},
        'coil': {'fields': {'turns': pos('Vueltas N', required=True), 'current': num('Corriente I', 'A', required=True),
                            'current_steps': integer('Pasos de corriente', ge=1, le=50)}},
        'concentration': {'fields': {'concentration': nonneg('Concentración', required=True),
                                     'species': integer('Especie', ge=0)}},
        'hydraulic_head': {'fields': {'head': num('Carga hidráulica', 'm', required=True)}},
        'tide': {'fields': {'z0': num('Nivel medio', 'm'), 'ramp_h': nonneg('Rampa', 'h')}},
        'river_inflow': {'fields': {'discharge': nonneg('Caudal'), 'unit': enum('Unidad', ['m3/s', 'L/s', 'm3/h']),
                                    'ramp_h': nonneg('Rampa', 'h')}},
        'open_boundary': {'fields': {'mode': enum('Modo', ['free', 'level']), 'level': num('Nivel', 'm')}},
    },
}

# ── LOAD ─────────────────────────────────────────────────────────────────────

DIR = {'dir_x': num('Dirección x'), 'dir_y': num('Dirección y'), 'dir_z': num('Dirección z')}
LOAD = {
    'discriminator': 'load_type', 'default': 'force',
    'fields': {'magnitude': num('Magnitud'), 'frame_nodes': {'type': 'list', 'label': 'Nudos del pórtico'}},
    'variants': {
        'line_load': {'fields': {**DIR, 'unit': enum('Unidad', ['N/m', 'kN/m', 'N/mm']),
                                 'members': {'type': 'list', 'label': 'Barras'}, 'local': boolean('Ejes locales')}},
        'force': {'fields': {**DIR, 'unit': enum('Unidad', FORCE_UNITS), 'at_point': boolean('En un punto'),
                             'x': num('x', 'mm'), 'y': num('y', 'mm'), 'z': num('z', 'mm')}},
        'remote_force': {'fields': {**DIR, 'unit': enum('Unidad', FORCE_UNITS),
                                    'coupling': enum('Acoplamiento', ['rigid', 'distributing']),
                                    **{k: num(k, 'N·m') for k in ('moment_x', 'moment_y', 'moment_z')}}},
        'pressure': {'fields': {'unit': enum('Unidad', PRESSURE_UNITS)}},
        'gravity': {'fields': {**DIR, 'magnitude': nonneg('Aceleración'), 'unit': enum('Unidad', ['m/s²', 'm/s2', 'g'])}},
        'heat_flux': {'fields': {'unit': enum('Unidad', ['W/m²', 'W/m2', 'kW/m²', 'kW/m2'])}},
        'convection': {'fields': {'h': pos('Coeficiente de película h', 'W/m²·K', required=True),
                                  'T_inf': num('Temperatura exterior', '°C', gt=-273.15)}},
        'heat_source': {'fields': {'unit': enum('Unidad', ['W/m³', 'W/m3', 'kW/m³', 'kW/m3', 'MW/m³', 'MW/m3'])}},
        'surface_charge': {'fields': {'unit': enum('Unidad', ['C/m²', 'mC/m²', 'µC/m²'])}},
        'magnetic_flux': {'fields': {'unit': enum('Unidad', ['T', 'mT'])}},
        'point_source': {'fields': {'x': num('x', 'mm', required=True), 'y': num('y', 'mm', required=True),
                                    'z': num('z', 'mm', required=True), 'species': integer('Especie', ge=0)}},
        'species_flux': {'fields': {'species': integer('Especie', ge=0)}},
        'species_source': {'fields': {'species': integer('Especie', ge=0)}},
        'exchange': {'fields': {'k': nonneg('Coeficiente de intercambio k', 'm/s', required=True), 'c_ext': num('Concentración exterior'),
                                'species': integer('Especie', ge=0)}},
        'well': {'fields': {'unit': enum('Unidad', ['m³/s', 'L/s', 'm³/h', 'm³/d']), 'at_point': boolean('En un punto'),
                            'x': num('x', 'mm'), 'y': num('y', 'mm'), 'z': num('z', 'mm')}},
        'recharge': {'fields': {'unit': enum('Unidad', ['m/s', 'mm/d', 'mm/año'])}},
        'leakage': {'fields': {'conductance': nonneg('Conductancia', required=True), 'conductance_unit': enum('Unidad', ['1/s', '1/d']),
                               'head': num('Carga exterior', 'm', required=True)}},
        'wind': {'fields': {'speed': nonneg('Velocidad del viento', 'm/s'), 'direction': num('Dirección', '°', ge=0, le=360)}},
        'outfall': {'fields': {'discharge': nonneg('Caudal'), 'unit': enum('Unidad', ['m3/s', 'L/s', 'm3/h']),
                               't_off': pos('Fin del vertido', 'h'), 'release': enum('Liberación', ['bottom', 'surface', 'column']),
                               'near_field': boolean('Campo cercano'), 'port_diameter_mm': pos('Diámetro de la boquilla', 'mm'),
                               'port_angle_deg': num('Ángulo de la boquilla', '°', ge=-90, le=90),
                               'port_azimuth_deg': num('Rumbo de la boquilla', '°', ge=0, le=360),
                               'port_height_m': nonneg('Altura de la boquilla', 'm'),
                               'nf_update_min': pos('Actualización del campo cercano', 'min'),
                               'ambient_T': num('Temperatura ambiente', '°C'), 'ambient_S': nonneg('Salinidad ambiente', 'psu')}},
    },
}

# ── CONNECTOR ────────────────────────────────────────────────────────────────

POINT = {k: num(k, 'mm') for k in ('point_x', 'point_y', 'point_z', 'b_point_x', 'b_point_y', 'b_point_z')}
CONNECTOR = {
    'discriminator': 'connector_type', 'default': 'tie',
    'fields': {'coupling': enum('Acoplamiento', ['rigid', 'distributing']), **POINT},
    'variants': {
        'tie': {'fields': {'tie_mode': enum('Caras', ['auto', 'faces']), 'tolerance_mm': pos('Tolerancia', 'mm'),
                           'pairs': {'type': 'list', 'label': 'Parejas de cuerpos'}}},
        'contact': {'fields': {'tie_mode': enum('Caras', ['auto', 'faces']), 'friction': nonneg('Rozamiento μ', le=10),
                               'search_mm': pos('Búsqueda', 'mm'), 'load_steps': integer('Pasos de carga', ge=1, le=1000),
                               'pairs': {'type': 'list', 'label': 'Parejas de cuerpos'}}},
        'spring': {'fields': {'k_unit': enum('Unidad', ['N/mm', 'N/m', 'kN/mm']), 'to_ground': boolean('A tierra'),
                              **{k: nonneg(k) for k in ('kx', 'ky', 'kz')},
                              **{k: nonneg(k, 'N·m/rad') for k in ('krx', 'kry', 'krz')}}},
        'bolt': {'fields': {'diameter_mm': pos('Diámetro', 'mm', required=True), 'E_GPa': pos('E del tornillo', 'GPa'),
                            'preload': nonneg('Pretensado'), 'preload_unit': enum('Unidad', FORCE_UNITS),
                            'washer_d_mm': pos('Diámetro de arandela', 'mm'),
                            'washer_side': enum('Arandela en', ['both', 'a', 'b'])}},
        'solid_bolt': {'fields': {'preload': nonneg('Pretensado'), 'preload_unit': enum('Unidad', FORCE_UNITS)}},
        'spot_weld': {'fields': {'diameter_mm': pos('Diámetro de pepita', 'mm', required=True),
                                 'tolerance_mm': pos('Tolerancia', 'mm'),
                                 'weld_points': {'type': 'list', 'label': 'Puntos de soldadura'}}},
        'seam_weld': {'fields': {'width_mm': pos('Ancho del cordón', 'mm', required=True),
                                 'tolerance_mm': pos('Tolerancia', 'mm'),
                                 'path_points': {'type': 'list', 'label': 'Recorrido del cordón'}}},
        'adhesive': {'fields': {'thickness_mm': pos('Espesor', 'mm', required=True),
                                'E_GPa': pos('E del adhesivo', 'GPa', required=True),
                                'nu': num('ν del adhesivo', gt=-1, lt=0.5), 'tolerance_mm': pos('Tolerancia', 'mm')}},
        'mass': {'fields': {'mass_kg': pos('Masa', 'kg', required=True),
                            **{k: nonneg(k, 'kg·m²') for k in ('Ixx', 'Iyy', 'Izz')}}},
    },
}

# ── ANALYSIS ─────────────────────────────────────────────────────────────────

DAMPING = {'damping_kind': enum('Amortiguamiento', ['modal', 'rayleigh']), 'zeta': num('ζ', '%', ge=0, lt=100),
           'alpha': nonneg('α de Rayleigh', '1/s'), 'beta': nonneg('β de Rayleigh', 's'),
           'n_output': integer('Resultados guardados', ge=1, le=60), 'probes': {'type': 'list', 'label': 'Puntos de medida'}}
BASE = {'base_dir': enum('Dirección de la base', ['x', 'y', 'z', 'custom']), 'base_dx': num('dx'),
        'base_dy': num('dy'), 'base_dz': num('dz')}
BASE_ACCEL = {'base_excitation': boolean('Excitación de base'), **BASE,
              'base_accel': num('Aceleración de la base'), 'base_accel_unit': enum('Unidad', ['g', 'm/s2'])}
ANALYSIS = {
    'discriminator': 'analysis_type', 'default': 'static',
    'fields': {},
    'variants': {
        'static': {},
        'modal': {'fields': {'n_modes': integer('Número de modos', ge=1, le=200), 'shift_hz': pos('Cerca de', 'Hz'),
                             'prestress': boolean('Pretensado por las cargas'),
                             'prestress_factor': num('Factor de pretensado')}},
        'buckling': {'fields': {'n_modes': integer('Número de modos de pandeo', ge=1, le=50)}},
        'harmonic': {'fields': {'f_start': nonneg('f inicial', 'Hz'), 'f_end': pos('f final', 'Hz', required=True),
                                'n_freq': integer('Frecuencias', ge=2, le=400), 'spacing': enum('Espaciado', ['linear', 'log']),
                                'method': enum('Método', ['modal', 'direct']), 'n_modes': integer('Modos', ge=1, le=200),
                                **DAMPING, **BASE_ACCEL},
                     'cross': [cross('f_end', 'gt', 'f_start', 'La frecuencia final debe ser mayor que la inicial.')]},
        'spectrum': {'fields': {'n_modes': integer('Modos', ge=1, le=200),
                                'spectrum_table': {'type': 'list', 'label': 'Espectro de respuesta', 'required': True},
                                'spectrum_abscissa': enum('Abscisa del espectro', ['period', 'frequency']),
                                'spectrum_unit': enum('Unidad de Sa', ['g', 'm/s2']),
                                'combination': enum('Combinación modal', ['cqc', 'srss']),
                                'missing_mass': boolean('Corrección de masa omitida'), **BASE, **DAMPING}},
        'random': {'fields': {'n_modes': integer('Modos', ge=1, le=200),
                              'psd_table': {'type': 'list', 'label': 'PSD de aceleración', 'required': True},
                              'psd_unit': enum('Unidad de la PSD', ['g2/Hz', '(m/s2)2/Hz']), **BASE, **DAMPING}},
        'transient': {'fields': {'t_end': pos('Tiempo final', required=True), 'time_unit': enum('Unidad', ['s', 'ms']),
                                 'n_steps': integer('Pasos', ge=1, le=20000), 'scheme': enum('Integrador', ['newmark', 'hht']),
                                 'hht_alpha': num('α de HHT', ge=-1 / 3, le=0),
                                 'load_time': enum('Carga en el tiempo', ['step', 'ramp', 'half_sine', 'sine', 'table']),
                                 't1': pos('Subida / duración'), 'f_load': pos('Frecuencia de la carga', 'Hz'),
                                 'load_table': {'type': 'list', 'label': 'Tabla de carga'}, **DAMPING, **BASE_ACCEL},
                      'cross': [cross('t1', 'le', 't_end', 'La rampa / el pulso no puede durar más que el tiempo final.')]},
    },
}

# ── others ───────────────────────────────────────────────────────────────────

SPECIES = {'fields': {'D': nonneg('Difusividad D', 'm²/s'), 'decay': nonneg('Decaimiento'),
                      'decay_unit': enum('Unidad de decaimiento', ['1/s', '1/h', '1/d', 'T90_h']),
                      'threshold': nonneg('Umbral'), 'c0': nonneg('Concentración inicial'),
                      'retardation': num('Retardo R', ge=1)}}
OPTIMIZATION = {'fields': {'method': enum('Método', ['simp', 'levelset', 'doe', 'sizing', 'shape', 'pareto', 'ego']),
                           'volume_fraction': num('Fracción de volumen', gt=0, lt=1),
                           'max_iterations': integer('Iteraciones máx.', ge=1, le=1000),
                           'filter_radius_mm': pos('Radio de filtro', 'mm'),
                           'max_overhang_angle': num('Ángulo de voladizo', '°', gt=0, lt=90)}}

# objectives of the study (FASE 11.2 dashboard): RESULT node properties
RESULT = {'fields': {'target_max_u_mm': pos('Desplazamiento máximo admisible', 'mm'),
                     'target_max_vm_mpa': pos('σvM admisible', 'MPa'),
                     'target_min_sf': num('Factor de seguridad mínimo', ge=1),
                     'target_max_mass_kg': pos('Masa máxima', 'kg'),
                     'target_min_f1_hz': pos('1.ª frecuencia mínima', 'Hz'),
                     'target_min_buckling_factor': num('Factor de pandeo mínimo', gt=0),
                     'target_max_wall_s': pos('Tiempo de cálculo máximo', 's')}}
TARGET_KEYS = tuple(RESULT['fields'])
# failure criterion of the study (post/failure.py): strengths in MPa, fatigue cycle / Marin / random exposure
RESULT['fields'].update({
    'failure_criterion': enum('Criterio de fallo', ['von_mises', 'tresca', 'max_principal', 'coulomb_mohr', 'fatigue']),
    'failure_sut_mpa': pos('Resistencia a tracción σut', 'MPa'),
    'failure_suc_mpa': pos('Resistencia a compresión σuc', 'MPa'),
    'fatigue_R': num('Relación de carga R = mín/máx', le=1),
    'fatigue_method': enum('Línea de tensión media', ['goodman', 'gerber', 'soderberg', 'asme']),
    'fatigue_se_prime_mpa': pos("Límite de fatiga de probeta Se'", 'MPa'),
    'fatigue_surface': enum('Acabado superficial', ['polished', 'ground', 'machined', 'cold_drawn', 'hot_rolled',
                                                    'forged']),
    'fatigue_load': enum('Tipo de carga (kc)', ['bending', 'axial', 'torsion']),
    'fatigue_reliability': num('Fiabilidad', '%', ge=50, lt=100),
    'fatigue_kb': num('Factor de tamaño kb', gt=0, le=1.2),
    'fatigue_kd': num('Factor de temperatura kd', gt=0, le=1.2),
    'fatigue_f': num('Fracción f de σu a 10³ ciclos', gt=0.5, le=1),
    'fatigue_duration_h': pos('Duración de la exposición aleatoria', 'h'),
})

# verifiable requirement (post/requirements.py METRICS): metric + limit, priority, verification method
REQUIREMENT = {'fields': {
    'metric': enum('Magnitud', ['max_u_mm', 'max_vm_mpa', 'max_eq_mpa', 'safety_factor', 'mass_kg', 'f1_hz',
                                'buckling_factor', 'fatigue_life_cycles', 'fatigue_life_h', 'wall_time_s'],
                   required=True),
    'limit': pos('Límite', required=True),
    'priority': enum('Prioridad', ['must', 'should']),
    'verification': enum('Método de verificación', ['analysis', 'test', 'inspection', 'demonstration'])}}

SCHEMA = {'MATERIAL': MATERIAL, 'GEOMETRY': GEOMETRY, 'BC': BC, 'LOAD': LOAD, 'CONNECTOR': CONNECTOR,
          'ANALYSIS': ANALYSIS, 'SPECIES': SPECIES, 'OPTIMIZATION': OPTIMIZATION,
          'CONCEPT': {'fields': {}}, 'RESULT': RESULT, 'REQUIREMENT': REQUIREMENT}
VERSION = 1


def schema_json() -> dict:
    """What the frontend downloads (plain data, no functions)."""
    return {'version': VERSION, 'nodes': SCHEMA}


# ── evaluator (mirrored by frontend/src/utils/inputRules.js) ─────────────────

def absent(v) -> bool:
    return v is None or v == ''


_NUM_RE = re.compile(r'^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$')


def _as_number(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        x = float(v)
    elif isinstance(v, str):
        if not _NUM_RE.match(v.strip()):          # strict (no '1_000', 'inf', '1,5'): same regex as inputRules.js
            return None
        x = float(v.strip())
    else:
        return None
    return x if math.isfinite(x) else None


def _fmt(x) -> str:
    """6 significant digits, no trailing zeros (same as inputRules.js: Number(x.toPrecision(6)).toString())."""
    if not isinstance(x, (int, float)):
        return str(x)
    s = f'{float(x):.6g}'
    return s if 'e' not in s else repr(float(s))


def check_field(rule: dict, v) -> str | None:
    """Message, or None when ``v`` (present) satisfies the rule."""
    t = rule['type']
    if t in ('number', 'integer'):
        x = _as_number(v)
        if x is None:
            return 'debe ser un número'
        if t == 'integer' and x != int(x):
            return 'debe ser un número entero'
        for op, txt in (('gt', '>'), ('ge', '≥'), ('lt', '<'), ('le', '≤')):
            if op in rule:
                b = rule[op]
                bad = (op == 'gt' and not x > b) or (op == 'ge' and not x >= b) or \
                      (op == 'lt' and not x < b) or (op == 'le' and not x <= b)
                if bad:
                    return f'debe ser {txt} {_fmt(b)}'
        return None
    if t == 'enum':
        if not isinstance(v, bool) and v in rule['values']:
            return None
        shown = list(dict.fromkeys(str(x) for x in rule['values']))
        return 'valor no permitido (' + ', '.join(shown) + ')'
    if t == 'bool':
        return None if isinstance(v, bool) else 'debe ser sí / no'
    if t == 'string':
        return None if isinstance(v, str) else 'debe ser texto'
    if t == 'vec3':
        if not isinstance(v, (list, tuple)) or len(v) != 3 or any(_as_number(c) is None for c in v):
            return 'debe tener 3 componentes numéricas'
        if all(_as_number(c) == 0 for c in v):
            return 'no puede ser el vector nulo'
        return None
    if t == 'list':
        return None if isinstance(v, list) else 'debe ser una lista'
    return None


def _cross_ok(op, a, b) -> bool:
    return {'gt': a > b, 'ge': a >= b, 'lt': a < b, 'le': a <= b, 'ne': a != b}[op]


def rules_for(node_type: str, props: dict) -> tuple[dict, list, str | None]:
    """(fields, cross rules, discriminator error) of a node with these properties."""
    node = SCHEMA.get(node_type)
    if node is None:
        return {}, [], None
    fields = dict(node.get('fields') or {})
    crosses = list(node.get('cross') or [])
    disc = node.get('discriminator')
    err = None
    if disc:
        val = props.get(disc)
        val = node['default'] if absent(val) else val
        var = node['variants'].get(val)
        if var is None:
            err = f'«{val}» no es un tipo válido (' + ', '.join(sorted(map(str, node['variants']))) + ')'
        else:
            fields.update(var.get('fields') or {})
            crosses += var.get('cross') or []
    return fields, crosses, err


def validate(node_type: str, props: dict | None, mode: str = 'save') -> list[dict]:
    """Errors of a node's properties: [{key, label, message}]. ``mode`` 'save' (types, ranges, cross rules) or
    'complete' (+ required fields)."""
    props = props or {}
    fields, crosses, derr = rules_for(node_type, props)
    out = []
    node = SCHEMA.get(node_type) or {}
    if derr:
        out.append({'key': node['discriminator'], 'label': 'Tipo', 'message': derr})
    for key, rule in fields.items():
        v = props.get(key)
        if absent(v):
            if mode == 'complete' and rule.get('required'):
                out.append({'key': key, 'label': rule['label'], 'message': 'es obligatorio'})
            continue
        msg = check_field(rule, v)
        if msg:
            out.append({'key': key, 'label': rule['label'], 'message': msg})
    bad = {e['key'] for e in out}
    for c in crosses:
        a = props.get(c['a'])
        b = c['value'] if 'value' in c else props.get(c.get('b'))
        if absent(a) or absent(b) or c['a'] in bad or c.get('b') in bad:
            continue
        xa, xb = _as_number(a), _as_number(b)
        if xa is None or xb is None:
            continue
        if not _cross_ok(c['op'], xa, xb):
            out.append({'key': c['a'], 'label': fields.get(c['a'], {}).get('label', c['a']), 'message': c['message']})
    return out


def message(errors: list[dict], label: str = '') -> str:
    """One line for a 422 / issue: «Nodo»: E debe ser > 0; ν debe ser < 0.5."""
    body = '; '.join(f"{e['label']} {e['message']}" if not e['message'].startswith(('La ', 'El ', 'Los '))
                     else e['message'] for e in errors)
    return f'"{label}": {body}' if label else body
