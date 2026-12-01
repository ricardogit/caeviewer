/**
 * ResultsViewer — FASE 9 "Results" mode: the 3D field of a finished run of the active study.
 * Surface of the run (GET /api/design/solver/<run>/surface), coloured by von Mises, |u| or a
 * component, drawn on the deformed shape (scale slider, true scale 1×), with colour bar and the
 * run summary. Opened from the run list, the solver panel ("Ver resultados 3D") or the TopBar.
 */
import React, { useEffect, useMemo, useRef, useState } from 'react';
import * as THREE from 'three';
import { Canvas, useThree } from '@react-three/fiber';
import { OrbitControls, GizmoHelper, GizmoViewport } from '@react-three/drei';
import {
  Box, Typography, ToggleButtonGroup, ToggleButton, Slider, CircularProgress, Alert, Button, Tooltip,
} from '@mui/material';
import { AccountTree, PlayArrow, Pause } from '@mui/icons-material';
import useResultsStore from '../../stores/resultsStore';
import { colormap, COLORBAR_CSS } from '../../utils/colormap';
import {
  autoScale, fieldMeta, availableFields, fieldValues, fmt, normalizer, range, hasCompare,
} from './resultsField';
import {
  CompareBar, CompareMesh, HotspotMarkers, HotspotPanel, PostButtons, StudyDashboard, compareValues,
} from './PostTools';
import { fieldThreshold, isConcentration, logNormalizer } from './swOverlays';
import { ProbeCharts, SWOverlay, SWToolbar } from './SWTools';
import { ANIMATED_KINDS, DynamicBar, DynamicCharts, ModeAnimator, PICKED_KINDS, dynamicRows } from './DynamicTools';
import useDesignStore from '../../stores/designStore';
import CalculixButton, { calculixRows, modflowRows, foamRows, telemacRows, dflowfmRows } from './CalculixTools';
import WritebackButton from './WritebackTools';
import { frameRows } from '../DesignGraph/FrameFields';
import { failureRows } from './failureFields';
import { nearFieldRows } from './nearFieldRows';

const MORPH_CONSTRAINT = { hole: 'Agujero', flat: 'Planitud', straight: 'Rectitud', rigid: 'Forma rígida',
  clearance: 'Holguras' };

/** One summary row per morph constraint with the deviation measured on the morphed mesh (FASE 11.5). */
/** FASE 11.6: rows of a run on the as-built geometry (scan) or of a shape compensation. */
// FASE 11.7: sliver removal, feature size templates, narrow CAD faces, assemblies meshed solid by solid
/** FASE 11.7: summary rows of a shell (MITC3 / MITC6) run. */
export function shellRows(sh, mesh) {
  if (!sh) return [];
  const f = (x, d = 3) => Number(x).toPrecision(d);
  const varies = sh.thickness_min_m != null && sh.thickness_max_m - sh.thickness_min_m > 1e-3 * sh.thickness_m;
  const rows = [[`Lámina ${sh.element || 'MITC3'}`, `espesor ${varies ? `${f(sh.thickness_min_m * 1e3)}…${f(sh.thickness_max_m * 1e3)}`
    + ` (mediana ${f(sh.thickness_m * 1e3)})` : f(sh.thickness_m * 1e3)} mm · área ${f(sh.area_m2)} m²`
    + (sh.mass_kg ? ` · masa ${f(sh.mass_kg)} kg` : '')],
  ['Esfuerzos de lámina', `|N| máx. ${f(sh.max_membrane_N_m / 1e3)} N/mm · |M| máx. ${f(sh.max_moment_N)} N·mm/mm · `
    + `giro máx. ${f(sh.max_rotation_rad * 1e3)} mrad`]];
  (sh.points || []).forEach((p) => rows.push([`Fuerza puntual${p.label ? ` «${p.label}»` : ''}`,
    `nodo ${p.node} (a ${f(p.distance_m * 1e3)} mm del punto)`]));
  const ms = mesh?.midsurface;
  if (ms) {
    rows.push(['Superficie media', `${ms.faces.length} cara(s) de referencia · espesor `
      + `${ms.measured ? `medido (${Math.round(ms.ray_hits * 100)} % de rayos)` : 'dado'} · ${ms.edges.length} bordes`
      + `${ms.cache_hit ? ' · caché' : ''}`]);
    const j = ms.junction;
    if (j?.walls > 1) {
      rows.push(['Uniones entre paredes', `${j.walls} paredes · ${j.merged} nodos fusionados · ${j.tied} atados a la `
        + `superficie media vecina · prolongación máx. ${f(j.max_extension_m * 1e3)} mm`
        + `${ms.thickness_outliers ? ` · ${ms.thickness_outliers} rayos de espesor descartados` : ''}`]);
    }
  }
  const c = sh.coupling;
  if (c) {
    rows.push(['Acoplamiento lámina–sólido', `${c.solid_nodes} nodos del sólido unidos a bordes de la lámina · `
      + `${c.solid_n_elements} elementos sólidos`]);
  }
  return rows;
}

export function meshNgRows(m) {
  if (!m) return [];
  const rows = [];
  const sl = m.slivers;
  if (sl?.before && sl.before.lt_5 !== sl.after?.lt_5) {
    rows.push(['Eliminación de slivers', `${sl.before.lt_5} → ${sl.after.lt_5} el. < 5° (< 10°: `
      + `${sl.before.lt_10} → ${sl.after.lt_10}) · ${sl.edge_removals || 0} aristas retiradas, `
      + `${sl.flips_23 || 0} intercambios 2-3, ${sl.relocated || 0} nodos recolocados`]);
  }
  const t = m.templates;
  if (t) {
    rows.push(['Plantillas por rasgo', `${t.hole} agujeros · ${t.fillet} redondeos · ${t.chamfer} chaflanes → `
      + `${t.refined} caras afinadas${t.min_size ? `, tamaño mín. ${fmt(t.min_size)} ${m.units || 'mm'}` : ''}`]);
  }
  if (m.narrow_faces?.length) {
    const scale = m.units === 'm' ? 1 : 1e3;
    rows.push(['Caras estrechas', m.narrow_faces.slice(0, 4).map((f) => `#${f.face} (${fmt(f.width_m * scale)} `
      + `${m.units || 'mm'}, ${f.needles} triángulos aguja)`).join(' · ')
      + (m.narrow_faces.length > 4 ? ` · +${m.narrow_faces.length - 4}` : '')]);
  }
  if (m.solids?.length > 1) {
    rows.push(['Mallado por sólido', m.solids.map((x) => `${x.solid}: ${fmt(x.mesh_size)} → `
      + `${(x.n_elements || 0).toLocaleString()} el.${x.cache_hit ? ' (caché)' : ''}`).join(' · ')]);
  }
  return rows;
}

export function twinRows(s) {
  const out = [];
  const ab = s.mesh?.as_built;
  if (ab) {
    const a = ab.alignment || {};
    out.push(['Geometría tal como se fabricó', `${ab.factor === -1 ? 'forma compensada (espejo) · ' : ''}`
      + `${(ab.n_points || 0).toLocaleString()} puntos, p95 |d| ${fmt((ab.p95_abs_m || 0) * 1e3)} mm, `
      + `nodos con escaneo ${Math.round(100 * (ab.node_coverage || 0))} %`]);
    out.push(['Alineación del escaneo', `${a.method || ''}, RMS ${fmt((a.rms_m || 0) * 1e3)} mm, `
      + `giro ${fmt(a.rotation_deg || 0)}°${(a.datum || []).length ? `, referencia ${a.datum.join(', ')}` : ''}`]);
    if ((ab.out_of_tolerance || []).length) out.push(['Fuera de tolerancia', ab.out_of_tolerance.join(', ')]);
  }
  const c = s.compensation;
  if (c) {
    out.push(['Compensación de forma', `${c.iterations} iteraciones, residuo / |u| ${Number(c.residual_ratio).toExponential(1)}`
      + `${c.converged ? '' : ' (sin converger)'}, corrección máx. ${fmt(c.max_offset_m * 1e3)} mm`]);
  }
  return out;
}

export function morphConstraintRow(c) {
  const um = (v) => `${fmt(v * 1e6)} µm`;
  const name = `${MORPH_CONSTRAINT[c.kind] || c.kind} ${c.kind === 'clearance' ? '' : c.label}`.trim();
  if (c.kind === 'hole') {
    return [name, `Ø ${fmt(2e3 * c.radius_m)} → ${fmt(2e3 * c.radius_after_m)} mm, cambio de radio máx. ${um(c.max_radius_change_m)}`];
  }
  if (c.kind === 'flat') return [name, `desviación del plano ${um(c.flatness_m)} (antes ${um(c.flatness_before_m)})`];
  if (c.kind === 'straight') return [name, `residuo afín ${um(c.affine_residual_m)}`];
  if (c.kind === 'rigid') return [name, `residuo rígido ${um(c.rigid_residual_m)}`];
  return [name, `cambio de holgura máx. ${um(c.max_gap_change_m)}`];
}

/** Summary rows of an assembly (fem/connectors.py, fem/contact.py): ties, contacts, reference points, springs and
 * bolts. */
function connectionRows(c) {
  const f = (v, d = 3) => (v == null ? '—' : Number(v).toPrecision(d));
  const vec = (a, k = 1, d = 3) => (a || []).map(x => f(x * k, d)).join(' / ');
  const rows = [['Uniones', `${c.n_bodies} cuerpo${c.n_bodies === 1 ? '' : 's'} · ${(c.n_constraints || 0).toLocaleString()} GDL `
    + `eliminados${c.dropped_by_bc ? ` · ${c.dropped_by_bc} anulados por apoyos` : ''}`]];
  (c.ties || []).forEach((t, i) => rows.push([`Tie ${i + 1}: ${t.label}`, `${t.n_tied} nodos · F [${vec(t.force_N)}] N`
    + ` · hueco máx. ${f(t.max_gap_m * 1e3, 2)} mm${t.n_slave_faces_outside ? ` · ${t.n_slave_faces_outside} caras fuera` : ''}`]));
  (c.contacts || []).forEach((k, i) => rows.push([`Contacto ${i + 1}: ${k.label}`,
    `${k.n_closed}/${k.n_slave_nodes} nodos cerrados${k.friction ? ` (${k.n_stick} adheridos · ${k.n_slip} deslizan, μ ${k.friction})` : ''}`
    + ` · N ${f(k.normal_force_N, 4)} N · p máx. ${f(k.max_pressure_Pa / 1e6)} MPa · área ${f(k.contact_area_m2 * 1e6)} mm²`
    + ` · hueco máx. ${f(k.max_open_gap_m * 1e3, 2)} mm · deslizamiento máx. ${f(k.max_slip_m * 1e3, 2)} mm`]));
  if (c.contact_solution) {
    const s = c.contact_solution;
    rows.push(['Contacto: solución', `${s.iterations} iteraciones en ${s.load_steps} paso${s.load_steps === 1 ? '' : 's'}`
      + `${s.converged ? '' : ' · ⚠ no convergió'}${s.stuck_start ? ' · arranque adherido' : ''}`]);
  }
  (c.couplings || []).forEach(p => rows.push([`Punto ${p.label}`, `u [${vec(p.displacement_m, 1e3)}] mm · `
    + `θ [${vec(p.rotation_rad, 180 / Math.PI)}]°${p.reaction ? ` · reacción [${vec(p.reaction.values)}]` : ''}`]));
  (c.welds || []).forEach(w => rows.push(w.kind === 'spot'
    ? [`Punto de soldadura ${w.label}`, `N ${f(w.normal_force_N, 4)} N · V ${f(w.shear_force_N, 4)} N · `
      + `τ ${f(w.shear_stress_Pa / 1e6)} MPa · σ ${f(w.normal_stress_Pa / 1e6)} MPa (pepita Ø ${f(w.diameter_m * 1e3)} mm)`]
    : [`Cordón ${w.label}`, `F [${vec(w.force_N)}] N · ${f(w.line_load_N_m / 1e3)} N/mm medio · `
      + `${f(w.max_line_load_N_m / 1e3)} N/mm máx. · L ${f(w.length_m * 1e3)} mm`]));
  (c.adhesives || []).forEach(a => rows.push([`Adhesivo ${a.label}`, `área ${f(a.area_m2 * 1e6)} mm² · `
    + `F [${vec(a.force_N)}] N · σn ${f(a.min_normal_stress_Pa / 1e6)}…${f(a.max_normal_stress_Pa / 1e6)} MPa · `
    + `τ máx. ${f(a.max_shear_stress_Pa / 1e6)} MPa (media ${f(a.mean_shear_stress_Pa / 1e6)})`]));
  (c.connectors || []).forEach(k => rows.push(k.kind === 'bolt' || k.kind === 'solid_bolt'
    ? [`Tornillo${k.kind === 'solid_bolt' ? ' sólido' : ''} ${k.label}`, `N ${f(k.axial_force_N, 5)} N${k.preload_N ? ` (pretensado ${f(k.preload_N, 5)})` : ''} · `
      + `V ${f(k.shear_force_N)} N · M ${f(k.bending_moment_Nm)} N·m · σ máx. ${f(k.max_stress_Pa / 1e6)} MPa`]
    : [`Muelle ${k.label}`, `F [${vec(k.force_N)}] N${(k.moment_Nm || []).some(Boolean) ? ` · M [${vec(k.moment_Nm)}] N·m` : ''}`]));
  return rows;
}

function FitOnce({ box, keyId }) {
  const { camera, controls } = useThree();
  const done = useRef(null);
  useEffect(() => {
    if (!box || done.current === keyId) return;
    done.current = keyId;
    const c = box.getCenter(new THREE.Vector3());
    const ext = box.getSize(new THREE.Vector3());
    const size = ext.length() || 1;
    const dist = (size / (2 * Math.tan((camera.fov * Math.PI) / 360))) * 1.1;
    // flat 2-D models (shallow water domains): plan view, north up
    const flat = ext.z < 1e-6 * size;
    camera.position.copy(c).add((flat ? new THREE.Vector3(0, 0, 1) : new THREE.Vector3(0.6, 0.45, 1).normalize())
      .multiplyScalar(dist));
    camera.near = size / 1000;
    camera.far = size * 100;
    camera.updateProjectionMatrix();
    if (controls) { controls.target.copy(c); controls.update(); }
  }, [box, keyId, camera, controls]);
  return null;
}

export function SummaryRows({ header }) {
  const s = header?.summary || {};
  const hasU = (header?.fields || ['u']).includes('u');
  const modal = header?.dynamic?.kind === 'modes' || header?.dynamic?.kind === 'buckling';
  const rows = [
    ...dynamicRows(s),
    ...(hasU ? [
      ['Despl. máx.', header?.max_u_mm != null
        ? `${fmt(header.max_u_mm)} mm${modal ? ' (forma normalizada)' : ''}` : '—'],
      ['σvM máx. (nodal)', header?.max_vm_mpa != null ? `${fmt(header.max_vm_mpa)} MPa` : '—'],
    ] : []),
    ...failureRows(header?.failure),
    ...(s.plasticity ? [
      ['εp máx.', fmt(s.plasticity.max_equivalent_plastic_strain)],
      ['Zona plástica', `${fmt(100 * s.plasticity.plastic_volume_fraction)} % vol.`],
      ['Carga alcanzada', s.plasticity.limit_load_reached
        ? `${fmt(100 * s.plasticity.load_factor)} % (carga límite)` : 'completa'],
    ] : []),
    ...(s.hyperelastic ? [
      ['Modelo', 'Neo-Hookean (grandes def.)'],
      ['ε Green máx.', fmt(s.hyperelastic.max_green_strain)],
      ['J mín.', fmt(s.hyperelastic.min_J)],
      ['Carga alcanzada', s.hyperelastic.stopped_early
        ? `${fmt(100 * s.hyperelastic.load_factor)} % (sin convergencia)` : 'completa'],
    ] : []),
    ...(s.viscoelastic ? [
      ['Modelo', `Maxwell (${s.viscoelastic.prony?.length || 0} términos)`],
      ['Tiempo final', `${fmt(s.viscoelastic.t_end_s)} s`],
      ['E₀ / E∞', `${fmt(s.viscoelastic.E0 / 1e9)} / ${fmt(s.viscoelastic.E_inf / 1e9)} GPa`],
      ['Despl. final / inicial', s.viscoelastic.creep_ratio != null ? `×${fmt(s.viscoelastic.creep_ratio)}` : '—'],
    ] : []),
    ...(s.piezo ? [
      ['Modelo', 'Piezoeléctrico (u + φ)'],
      ['Potencial', `${fmt(s.piezo.min_potential_V)} … ${fmt(s.piezo.max_potential_V)} V`],
      ['|E| máx.', `${fmt(s.piezo.max_field_V_m / 1e6)} kV/mm`],
      ...(s.piezo.d_pC_N ? [['d31 / d33 / d15', `${fmt(s.piezo.d_pC_N.d31)} / ${fmt(s.piezo.d_pC_N.d33)} / `
        + `${fmt(s.piezo.d_pC_N.d15)} pC/N`]] : []),
      ...(s.piezo.electrodes || []).map((el, i) => [`Electrodo ${el.label || i + 1}`,
        `${fmt(el.voltage_V)} V · Q = ${fmt(el.charge_C * 1e9)} nC`]),
    ] : []),
    ...(s.fluid ? [
      ['Modelo', `${{ navier_stokes: 'Navier-Stokes laminar', rans_k_epsilon: 'RANS k-ε (funciones de pared)',
        rans_k_omega_sst: 'RANS k-ω SST (funciones de pared)' }[s.fluid.model] || 'Stokes'} · μ = ${fmt(s.fluid.mu)} Pa·s`],
      ...(s.fluid.turbulence ? [
        ['Iteraciones RANS', `${s.fluid.turbulence.iterations}${s.fluid.turbulence.converged ? '' : ' ⚠ sin converger'}`],
        ['y⁺ en paredes', `${fmt(s.fluid.turbulence.y_plus_min)} … ${fmt(s.fluid.turbulence.y_plus_max)} (medio `
          + `${fmt(s.fluid.turbulence.y_plus_mean)})${s.fluid.turbulence.y_plus_mean < 15
          || s.fluid.turbulence.y_plus_mean > 300 ? ' ⚠' : ''} · δ = ${fmt(s.fluid.turbulence.wall_distance_m * 1e3)} mm`],
        ['u_τ máx.', `${fmt(s.fluid.turbulence.u_tau_max_m_s)} m/s`],
        ['ν_t/ν máx.', fmt(s.fluid.turbulence.nut_ratio_max)],
      ] : []),
      ...(s.fluid.transient ? [
        ['Transitorio', `${s.fluid.transient.scheme === 'be' ? 'Euler implícito' : 'BDF2'} · Δt = ${fmt(s.fluid.transient.dt)} s`
          + ` · t = ${fmt(s.fluid.transient.t_final ?? s.fluid.transient.t_end)} s`
          + (s.fluid.transient.steps_done != null ? ` (${s.fluid.transient.steps_done} pasos)` : '')],
        ...(s.fluid.transient.courant_max != null ? [['Courant máx.', fmt(s.fluid.transient.courant_max)]] : []),
        ...(s.fluid.transient.mean ? [['Promedio temporal', `${fmt(s.fluid.transient.mean.t0)} … `
          + `${fmt(s.fluid.transient.mean.t1)} s (${s.fluid.transient.mean.n_steps} pasos): campos «media»`]] : []),
        ...(s.fluid.transient.steady_reached != null ? [['URANS', (s.fluid.transient.steady_reached
          ? 'estado estacionario alcanzado' : 'sin estado estacionario') + (s.fluid.transient.inner_converged
          ? '' : ' ⚠ sub-iteraciones sin converger')]] : []),
        ...(s.fluid.transient.forces || []).map(f => [`Fuerza ${f.label || f.face_set} (final)`,
          `(${f.final_N.map(x => fmt(x)).join(', ')}) N`]),
      ] : []),
      ...(s.fluid.navier_stokes ? [
        ['Iteraciones', `${s.fluid.navier_stokes.picard_iterations} Picard + ${s.fluid.navier_stokes.newton_iterations} Newton`
          + (s.fluid.navier_stokes.continuation_steps > 1 ? ` · ${s.fluid.navier_stokes.continuation_steps} pasos de Re` : '')],
        ['Re de elemento máx.', `${fmt(s.fluid.navier_stokes.element_reynolds_max)}${s.fluid.navier_stokes.stabilization
          ? ' · SUPG' : (s.fluid.navier_stokes.element_reynolds_max > 100 ? ' ⚠ > 100' : '')}`],
      ] : []),
      ['|v| máx.', `${fmt(s.fluid.max_velocity_m_s * 1e3)} mm/s`],
      ['Presión', `${fmt(s.fluid.min_pressure_pa)} … ${fmt(s.fluid.max_pressure_pa)} Pa`],
      ...(s.fluid.flow_rates || []).filter(f => Math.abs(f.flow_m3_s) > 1e-6 * Math.max(
        ...(s.fluid.flow_rates || []).map(g => Math.abs(g.flow_m3_s)))).map(f => [
        `Caudal ${f.label || f.face_set}`, `${fmt(f.flow_m3_s * 6e7)} mL/min (${f.flow_m3_s > 0 ? 'sale' : 'entra'})`]),
      ['Balance de masa', `${fmt(100 * s.fluid.mass_balance_error)} %`],
      ['Reynolds', `${fmt(s.fluid.reynolds)}${s.fluid.model?.startsWith('rans_') ? '' : s.fluid.model === 'navier_stokes'
        ? (s.fluid.reynolds > 2000 ? ' ⚠ > 2000' : '') : (s.fluid.reynolds > 1 ? ' ⚠ > 1' : '')}`],
    ] : []),
    ...(s.magnetic ? [
      ['Modelo', `Magnético · μr${s.magnetic.saturation ? ' inicial' : ''} = ${fmt(s.magnetic.mu_r)}${(s.magnetic.Br_T || []).some(b => b)
        ? ` · Br = [${s.magnetic.Br_T.map(fmt).join(', ')}] T` : ''}`],
      ...(s.magnetic.saturation ? [['Saturación', `${s.magnetic.saturation.model === 'tanh'
        ? `Js = ${fmt(s.magnetic.saturation.Js)} T` : `tabla B-H (${(s.magnetic.saturation.points || []).length} puntos)`}`
        + ` · μr mín. ${fmt(s.magnetic.saturation.min_mu_r)} · Newton ${s.magnetic.saturation.newton_iterations} it`]] : []),
      ['|B| máx.', `${fmt(s.magnetic.max_B_T)} T`],
      ['|H| máx.', `${fmt(s.magnetic.max_H_A_m / 1e3)} kA/m`],
      ['Potencial ψ', `${fmt(s.magnetic.min_potential_A)} … ${fmt(s.magnetic.max_potential_A)} A`],
      ...(s.magnetic.poles || []).map((p, i) => [`Polo ${p.label || i + 1}`,
        `ψ = ${fmt(p.potential_A)} A · Φ = ${fmt(p.flux_in_Wb * 1e6)} µWb (${p.flux_in_Wb >= 0 ? 'entra' : 'sale'})`]),
      ...(s.magnetic.permeance_H != null ? [['Permeancia (L para 1 vuelta)', `${fmt(s.magnetic.permeance_H * 1e6)} µH`]] : []),
      ['Energía del campo', `${fmt(s.magnetic.field_energy_J * 1e3)} mJ`
        + (s.magnetic.coenergy_J != null ? ` · coenergía ${fmt(s.magnetic.coenergy_J * 1e3)} mJ` : '')],
      ...(s.magnetic.coils || []).flatMap((c, i) => [
        [`Bobina ${c.label || i + 1}`, `${fmt(c.turns)} vueltas × ${fmt(c.current_A)} A · λ = ${fmt(c.flux_linkage_Wb * 1e3)} mWb`],
        ['Inductancia', `secante ${fmt(c.L_secant_H * 1e3)} mH · incremental ${fmt(c.L_incremental_H * 1e3)} mH`],
      ]),
    ] : []),
    ...(s.transport ? [
      ['Modelo', `Transporte · ${s.transport.n_species} especie(s) · ${s.transport.steady ? 'estacionario'
        : `${s.transport.time?.scheme?.toUpperCase()} Δt = ${fmt(s.transport.time?.dt)} s`}`],
      ['Velocidad', s.transport.velocity?.source === 'run'
        ? `run ${String(s.transport.velocity.run_id).slice(0, 8)} · |v| máx. ${fmt(s.transport.velocity.max_velocity_m_s)} m/s`
        : s.transport.velocity?.source === 'uniform'
          ? `uniforme [${(s.transport.velocity.velocity_m_s || []).map(fmt).join(', ')}] m/s` : 'campo dado'],
      ['Péclet de elemento máx.', `${fmt(s.transport.peclet_max)}${s.transport.stabilization === 'supg' ? ' · SUPG' : ''}`],
      ...(s.transport.courant_max != null ? [['Courant máx.', fmt(s.transport.courant_max)]] : []),
      ...(s.transport.species || []).flatMap((sp) => [
        [sp.name, `máx. ${fmt(sp.max_c)}${sp.max_c_any_time > sp.max_c ? ` (pico ${fmt(sp.max_c_any_time)})` : ''} ${sp.unit}`],
        ...(sp.mass_final != null ? [[`Masa ${sp.name}`, `${fmt(sp.mass_initial)} → ${fmt(sp.mass_final)} ${sp.mass_unit}`]]
          : sp.mass != null ? [[`Masa ${sp.name}`, `${fmt(sp.mass)} ${sp.mass_unit}`]] : []),
        ...(sp.volume_above_m3 != null ? [[`Vol. > ${fmt(sp.threshold)}`, `${fmt(sp.volume_above_m3)} m³`
          + (sp.volume_above_max_m3 != null ? ` (máx. ${fmt(sp.volume_above_max_m3)})` : '')]] : []),
      ]),
      ...(s.transport.streeter_phelps ? [['OD mínimo', `${fmt(s.transport.streeter_phelps.min_DO)} mg/L en `
        + `[${s.transport.streeter_phelps.min_DO_point_m.map((v) => fmt(v * 1e3)).join(', ')}] mm`]] : []),
      ...(s.transport.probes || []).map((p) => [`Punto ${p.label}`, `máx. ${p.max.map(fmt).join(' / ')} `
        + `(t = ${p.t_max.map(fmt).join(' / ')} s)${p.inside ? '' : ' ⚠ fuera'}`]),
      ...(s.transport.porous ? [['Medio poroso', `n_e ${fmt(s.transport.porous.porosity)} · α_L ${fmt(s.transport.porous.alpha_L)} m`
        + ` · α_T ${fmt(s.transport.porous.alpha_T)} m`]] : []),
      ['Balance de masa', fmt(s.transport.mass_balance_error)],
    ] : []),
    ...(s.env_rom ? (() => {
      const e = s.env_rom;
      const v = e.validation;
      const t90 = (e.lam || []).filter((l) => l > 0).map((l) => Math.log(10) / l / 3600);
      return [
        ['Modelo', `ROM de escenarios · ${e.species?.name} · ${e.n_tracers} respuestas × ${e.winds?.length} viento(s)`],
        ['Vertidos', (e.outfalls || []).map((o) => `${o.label} (${o.positions.length} pos.)`).join(', ')],
        ...(t90.length > 1 ? [['T90 nodos', `${t90.map(fmt).join(' / ')} h`]] : []),
        ...((e.D || []).length > 1 ? [['D nodos', `${e.D.map(fmt).join(' / ')} m²/s`]] : []),
        ...(v ? [['Validación (run completo)', `máx. ${fmt(100 * v.max_error_rel)} % · pico ${fmt(100 * v.peak_error_rel)} %`
          + (v.t90_h ? ` · T90 ${fmt(v.t90_h)} h` : '')]] : []),
        ['Construcción', `${e.n_runs} run(s) · ${fmt(e.build_s)} s · ${fmt(e.file_mb)} MB`],
      ];
    })() : []),
    ...(s.env_uncertainty ? (() => {
      const e = s.env_uncertainty;
      const km2 = (a) => `${fmt(a / 1e6)} km²`;
      return [
        ['Modelo', `Monte Carlo · ${e.n_samples} muestras · ${e.species} > ${fmt(e.threshold)} ${e.unit}`],
        ['P máx.', `${fmt(100 * e.max_prob)} %`],
        ['Área P > 5 % / 50 %', `${km2(e.area_prob_m2?.['0.05'] || 0)} / ${km2(e.area_prob_m2?.['0.5'] || 0)}`],
        ...Object.entries(e.variables || {}).map(([k, x]) => [k, `${fmt(x.mean)} ± ${fmt(x.std)}`]),
        ...(e.points || []).map((p) => [`P en ${p.label}`, `${fmt(100 * p.prob)} % [${fmt(100 * p.prob_ci95[0])}, `
          + `${fmt(100 * p.prob_ci95[1])}] · máx. p95 ${fmt(p.cmax_p95)}`]),
      ];
    })() : []),
    ...(s.shallow_water && s.shallow_water.n_steps != null ? (() => {
      const w = s.shallow_water;
      const st = w.stratified;
      const km2 = (a) => `${fmt(a / 1e6)} km²`;
      return [
        ['Modelo', `${st ? `3D estratificado · ${st.layers} capas σ` : 'Aguas someras 2D'} · orden ${w.order} · `
          + `${w.n_cells?.toLocaleString()} celdas · ${w.n_steps?.toLocaleString()}`
          + ` pasos (Δt ${fmt(w.dt_min_s)} … ${fmt(w.dt_max_s)} s)`],
        ...(st ? [
          ['Mezcla vertical', `${st.closure === 'k_epsilon' ? 'k-ε' : 'ν, κ constantes'} · ν_t máx. ${fmt(st.nut_max_m2_s)} m²/s`
            + ` · z₀ fondo ${fmt(st.bottom_roughness_m?.[0] * 1000)}…${fmt(st.bottom_roughness_m?.[1] * 1000)} mm`],
          ...(st.active?.length ? [['Densidad', `${st.eos === 'unesco' ? 'UNESCO' : 'lineal'} (${st.active.join(', ')})`
            + (st.density_range_kg_m3 ? ` · ρ ${fmt(st.density_range_kg_m3[0])} … ${fmt(st.density_range_kg_m3[1])} kg/m³` : '')
            + ` · Δρ fondo − sup. máx. ${fmt(st.stratification_max_kg_m3)} kg/m³`
            + ` · estratificada (Δρ > 0,5) ${km2(st.stratified_area_m2 || 0)}`]] : []),
          ...(w.max_surface_speed_m_s != null ? [['Velocidad sup. máx.', `${fmt(w.max_surface_speed_m_s)} m/s`]] : []),
          ...(st.budgets || []).map((b) => [`Balance ${b.name === 'T' ? 'de calor' : 'de sal'}`, fmt(b.balance_error)]),
        ] : []),
        ['Fricción / Coriolis', `Manning n ${fmt(w.manning_default)}${w.manning_zones?.length ? ` + ${w.manning_zones.length} zona(s)` : ''}`
          + ` · ${w.coriolis ? `f a lat ${fmt(w.latitude_mean)}°` : 'sin Coriolis'}${w.wind ? ' · viento' : ''}`],
        ...(w.boundaries || []).filter((b) => b.kind !== 'wall').map((b) => [`Contorno ${b.label}`,
          `${b.kind} · entra ${fmt(b.volume_in_m3)} m³ · neto sale ${fmt(b.net_outflow_m3)} m³`]),
        st ? ['Velocidad media máx.', `${fmt(w.max_speed_m_s)} m/s`]
          : ['Velocidad máx. / Froude', `${fmt(w.max_speed_m_s)} m/s · Fr ${fmt(w.froude_max)}`],
        ...(w.max_eta_m != null ? [['Nivel máx.', `${fmt(w.max_eta_m)} m`]] : []),
        ['Área mojada final / total', `${km2(w.wet_area_final_m2)} / ${km2(w.area_m2)}`
          + (w.flooded_area_m2 > 0 ? ` · inundada ${km2(w.flooded_area_m2)}` : '')],
        ...(w.probes || []).map((p) => [`Punto ${p.label}`, `η ${fmt(p.min_eta_m)} … ${fmt(p.max_eta_m)} m · |u| máx. `
          + `${fmt(p.max_speed_m_s)} m/s · prof. ${fmt(p.depth_m)} m`
          + (p.c_max ? ` · c máx. ${p.c_max.map((c, k) => `${w.tracers?.[k]?.name ?? k} ${fmt(c)}`).join(', ')}` : '')]),
        ...(w.outfalls || []).map((o) => [`Vertido ${o.label}`, `Q ${fmt(o.Q_m3_s)} m³/s · prof. ${fmt(o.depth_m)} m`
          + (o.t_off_s != null ? ` · ${fmt(o.t_off_s / 3600)} h` : '')
          + (o.release ? ` · descarga ${{ bottom: 'en el fondo', surface: 'en superficie', column: 'en la columna',
            near_field: 'donde termina el chorro' }[o.release]}` : '')]),
        ...nearFieldRows(w),
        ...(w.tracers || []).map((t) => [`Especie ${t.name}`, `máx. ${fmt(t.max)} ${t.unit} · masa ${fmt(t.mass_initial)} → `
          + `${fmt(t.mass_final)} · aportada ${fmt(t.source)} · decaída ${fmt(t.decayed)}`
          + (t.boundary_out?.length ? ` · sale ${t.boundary_out.map((b) => `${b.label} ${fmt(b.net_out)}`).join(', ')}` : '')
          + (t.threshold != null ? ` · > ${fmt(t.threshold)}: ${km2(t.area_above_max_m2)} (máx. ${fmt(t.hours_above_max)} h)` : '')]),
        ['Balance de agua', fmt(w.balance_error)],
        ...(w.tracers?.length ? [['Balance de masa (especies)', fmt(w.tracer_balance_error)]] : []),
      ];
    })() : []),
    ...(s.darcy ? [
      ['Modelo', `Darcy · ${s.darcy.steady ? 'estacionario'
        : `${s.darcy.time?.scheme?.toUpperCase()} · ${s.darcy.time?.n_steps} pasos (Δt ${fmt(s.darcy.time?.dt_first)} → `
          + `${fmt(s.darcy.time?.dt_last)} s)`}`],
      ['K', Array.isArray(s.darcy.K) ? 'tensor (anisótropo)' : `${fmt(s.darcy.K)} m/s`
        + (s.darcy.zones?.length ? ` + ${s.darcy.zones.length} zona(s)` : '')],
      ['Carga h', `${fmt(s.darcy.min_head_m)} … ${fmt(s.darcy.max_head_m)} m`],
      ...(s.darcy.max_drawdown_m != null ? [['Descenso máx.', `${fmt(s.darcy.max_drawdown_m)} m`]] : []),
      ['|q| máx. / |v| poro máx.', `${fmt(s.darcy.max_darcy_flux_m_d)} / ${fmt(s.darcy.max_pore_velocity_m_d)} m/d`],
      ...(s.darcy.wells || []).map((w, i) => [`Pozo ${w.label || i + 1}`, `${fmt(w.rate_m3_s)} m³/s · h ${fmt(w.head_m)} m`
        + (w.drawdown_m != null ? ` · descenso ${fmt(w.drawdown_m)} m` : '')]),
      ...(s.darcy.probes || []).map((p) => [`Piezómetro ${p.label}`, `h ${fmt(p.head_m)} m (mín. ${fmt(p.min_head_m)})`
        + (p.inside ? '' : ' ⚠ fuera')]),
      ['Balance de agua', fmt(s.darcy.balance_error)],
    ] : []),
    ...(header?.max_T != null ? [
      ['Temperatura', `${fmt(header.min_T)} … ${fmt(header.max_T)} °C`],
      ['Flujo de calor máx.', `${fmt(header.max_q)} W/m²`],
      ['Balance de calor', s.thermal?.heat_balance_error != null ? `${fmt(100 * s.thermal.heat_balance_error)} %` : '—'],
    ] : []),
    ['Elemento', s.element_type || '—'],
    ['Nodos / elementos', s.n_nodes ? `${s.n_nodes.toLocaleString()} / ${(s.n_elements || 0).toLocaleString()}` : '—'],
    ...(s.mesh?.quality ? (() => {
      const q = s.mesh.quality;
      const r = s.mesh.repair || {};
      const fixes = [
        r.local_size_curves ? `${r.local_size_curves} curvas refinadas` : null,
        r.compounds?.length ? `${r.compounds.length} caras fusionadas` : null,
        r.meshadapt_faces?.length ? `${r.meshadapt_faces.length} caras con MeshAdapt` : null,
        s.mesh.straightened_t10 ? `${s.mesh.straightened_t10} T10 enderezados` : null,
      ].filter(Boolean);
      return [
        ['Calidad de malla', `diedro mín. ${fmt(q.dihedral_min_deg)}° · ${q.n_dihedral_lt_5} el. < 5° · `
          + `η mín. ${fmt(q.mean_ratio_min)} (media ${fmt(q.mean_ratio_mean)})`],
        ...(fixes.length ? [['Reparación de malla', `${fixes.join(' · ')} (${r.rounds} rondas)`]] : []),
        ...meshNgRows(s.mesh),
      ];
    })() : []),
    ...shellRows(s.shell, s.mesh),
    ...frameRows(s.frame),
    ...calculixRows(s),
    ...modflowRows(s),
    ...foamRows(s),
    ...telemacRows(s),
    ...dflowfmRows(s),
    ...(s.mesh?.morph ? [
      ['Morphing', `${s.mesh.morph.amounts_m.map(a => `${fmt(a * 1e3)} mm`).join(' · ')} → volumen `
        + `${s.mesh.morph.volume_change >= 0 ? '+' : ''}${fmt(100 * s.mesh.morph.volume_change)} %, `
        + `elemento más deformado ×${fmt(s.mesh.morph.min_volume_ratio)}`],
      ...(s.mesh.morph.constraints || []).map(morphConstraintRow),
      ...(s.mesh.morph.followed_points ? [['Uniones que siguen al morph',
        `${s.mesh.morph.followed_points} punto${s.mesh.morph.followed_points > 1 ? 's' : ''}`]] : []),
    ] : []),
    ...twinRows(s),
    ...(s.connections ? connectionRows(s.connections) : []),
    ...(hasU ? [
      header?.material?.E1
        ? ['E1 / E2 / E3', [header.material.E1, header.material.E2, header.material.E3].map(v => fmt(v / 1e9)).join(' / ') + ' GPa']
        : header?.material?.c33
          ? ['c11ᴱ / c33ᴱ', `${fmt(header.material.c11 / 1e9)} / ${fmt(header.material.c33 / 1e9)} GPa`]
          : ['E', header?.material?.E ? `${fmt(header.material.E / 1e9)} GPa` : '—'],
      ...(s.analysis && s.analysis !== 'static' ? [] : [
        ['Equilibrio', s.equilibrium_error != null ? `${fmt(100 * s.equilibrium_error)} %` : '—']]),
    ] : (s.fluid || s.magnetic || s.transport || s.darcy || s.shallow_water) ? [] : [['k', header?.material?.k
      ? `${Array.isArray(header.material.k) ? header.material.k.map(fmt).join(' / ') : fmt(header.material.k)} W/m·K`
      : '—']]),
  ];
  return (
    <Box sx={{ display: 'grid', gridTemplateColumns: 'auto auto', columnGap: 1.5, rowGap: 0.25 }}>
      {rows.map(([k, v]) => (
        <React.Fragment key={k}>
          <Typography sx={{ color: '#888', fontSize: 11 }}>{k}</Typography>
          <Typography sx={{ color: '#ddd', fontSize: 11, fontFamily: 'monospace', textAlign: 'right' }}>{v}</Typography>
        </React.Fragment>
      ))}
    </Box>
  );
}

/** Output-step slider of a transient run (header.times): reloads the surface at that step; play loops. */
function TimeBar({ header }) {
  const setStep = useResultsStore((s) => s.setStep);
  const stepLoading = useResultsStore((s) => s.stepLoading);
  const times = header.times;
  const [pos, setPos] = useState(header.step ?? times.length - 1);
  const [playing, setPlaying] = useState(false);
  useEffect(() => { setPos(header.step ?? times.length - 1); }, [header.step, times.length]);
  useEffect(() => {
    if (!playing || stepLoading) return undefined;
    const id = setTimeout(() => setStep((pos + 1) % times.length), 450);
    return () => clearTimeout(id);
  }, [playing, stepLoading, pos, times.length, setStep]);
  return (
    <Box data-testid="timebar" sx={{ display: 'flex', alignItems: 'center', gap: 1, width: 320, bgcolor: '#1a1a1acc',
      px: 1, borderRadius: 1 }}>
      <Button size="small" sx={{ minWidth: 0, p: 0.25 }} onClick={() => setPlaying((v) => !v)}
        aria-label={playing ? 'Pausa' : 'Reproducir'}>
        {playing ? <Pause fontSize="small" /> : <PlayArrow fontSize="small" />}
      </Button>
      <Slider size="small" min={0} max={times.length - 1} step={1} value={pos}
        onChange={(_, v) => setPos(v)} onChangeCommitted={(_, v) => setStep(v)} aria-label="Instante" />
      <Typography variant="caption" sx={{ color: '#ccc', whiteSpace: 'nowrap', minWidth: 72 }}>
        t = {fmt(times[pos])} s
      </Typography>
    </Box>
  );
}

export default function ResultsViewer() {
  const { pack, runId, loading, error, field: chosen, setField, scale, setScale } = useResultsStore();
  const { runs, against, setAgainst, hotspots, hotspotsLoading, loadHotspots, clearHotspots } = useResultsStore();
  const [showHot, setShowHot] = useState(false);
  const [sideBySide, setSideBySide] = useState(false);
  const [dashOpen, setDashOpen] = useState(false);
  const fields = useMemo(() => availableFields(pack), [pack]);
  const field = fields.includes(chosen) ? chosen : (fields[0] || 'vm');
  const hasU = fields.includes('umag');
  const setAppMode = useDesignStore((s) => s.setAppMode);
  const isSW = Boolean(pack?.header?.summary?.shallow_water);
  const [arrows, setArrows] = useState(true);
  const [logScale, setLogScale] = useState(true);
  const [showProbes, setShowProbes] = useState(false);
  const [levels, setLevels] = useState({});      // iso-line level per field (default: the species threshold)
  const dyn = pack?.header?.dynamic || null;     // FASE 11.1: modes / frequencies / output times
  const [animate, setAnimate] = useState(false);
  const [showDynCharts, setShowDynCharts] = useState(false);
  const canLog = isSW && isConcentration(field);
  const useLog = canLog && logScale;
  const level = field in levels ? levels[field] : (isSW ? fieldThreshold(pack?.header?.summary, field) : null);
  // FASE 11.2: side by side = the compared run beside this one, same camera and colour range (σvM or |u|)
  const sbs = sideBySide && hasCompare(pack) && (field === 'vm' || field === 'umag');
  const sbsOffset = pack ? 1.25 * Math.max(1e-9, pack.header.bbox_mm[1][0] - pack.header.bbox_mm[0][0]) : 0;
  const dynStep = pack?.header?.dynamic ? pack.header.step : null;
  useEffect(() => {
    if (showHot && runId && pack && (pack.header?.fields || []).includes('vm')) loadHotspots();
  }, [showHot, runId, dynStep, Boolean(pack), loadHotspots]);   // eslint-disable-line react-hooks/exhaustive-deps

  const geometry = useMemo(() => {
    if (!pack) return null;
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.BufferAttribute(new Float32Array(pack.xyz.data), 3));
    g.setAttribute('color', new THREE.BufferAttribute(new Float32Array(pack.nNodes * 3), 3));
    g.setIndex(new THREE.BufferAttribute(new Uint32Array(pack.tris.data), 1));
    g.computeBoundingBox();
    return g;
  }, [pack]);
  const box = geometry?.boundingBox || null;
  const auto = useMemo(() => (pack ? autoScale(pack) : 1), [pack]);
  const k = scale ?? auto;
  const values = useMemo(() => (pack ? fieldValues(pack, field) : null), [pack, field]);
  // transient fields keep one colour range over all output steps (min_all / max_all), so steps compare
  const series = (pack?.header?.extra_fields || []).find((m) => `x_${m.key}` === field && m.series);
  const norm = useMemo(() => {
    if (!values) return null;
    // frequency / time steps share one colour range for σvM (modes: each its own, amplitudes are arbitrary)
    const dynAll = dyn && !PICKED_KINDS.includes(dyn.kind) && field === 'vm'
      ? [0, dyn.max_vm_all_mpa] : null;
    let r = series ? [series.min_all, series.max_all] : dynAll || range(values);
    if (sbs) {
      const [lo, hi] = range(compareValues(pack, field));
      r = [Math.min(r[0], lo), Math.max(r[1], hi)];
    }
    return useLog ? logNormalizer(r) : normalizer(field, r);
  }, [values, field, series, useLog, dyn, sbs, pack]);

  useEffect(() => {
    if (!geometry || !values) return;
    const pos = geometry.attributes.position.array;
    const col = geometry.attributes.color.array;
    const xyz = pack.xyz.data;
    const u = pack.u.data;
    for (let i = 0; i < pack.nNodes; i += 1) {
      for (let c = 0; c < 3; c += 1) pos[3 * i + c] = xyz[3 * i + c] + k * u[3 * i + c];
      col.set(colormap(norm.t(values[i])), 3 * i);
    }
    geometry.attributes.position.needsUpdate = true;
    geometry.attributes.color.needsUpdate = true;
    geometry.computeVertexNormals();
  }, [geometry, values, norm, k, pack, animate]);   // animate: back to the static deformed shape when it stops

  if (!runId) {
    return (
      <Box sx={{ display: 'flex', alignItems: 'center', justifyContent: 'center', height: '100%', color: '#888',
        flexDirection: 'column', gap: 1 }}>
        <Typography>Selecciona una simulación terminada en el panel izquierdo.</Typography>
        <Button size="small" startIcon={<AccountTree />} onClick={() => setAppMode('design')}>Ir al grafo del estudio</Button>
      </Box>
    );
  }
  const f = fieldMeta(pack, field);
  return (
    <Box sx={{ width: '100%', height: '100%', position: 'relative' }}>
      <Canvas camera={{ fov: 40, position: [300, 200, 400] }} onCreated={({ gl }) => gl.setClearColor('#20242a')}>
        <ambientLight intensity={0.5} />
        <hemisphereLight args={['#e8eef7', '#30343a', 0.6]} />
        <directionalLight position={[1, 2, 1.5]} intensity={0.9} />
        <directionalLight position={[-1.5, -1, -1]} intensity={0.35} />
        <OrbitControls makeDefault enableDamping dampingFactor={0.08} />
        {geometry && (
          <mesh geometry={geometry}>
            <meshStandardMaterial vertexColors side={THREE.DoubleSide} roughness={0.6} metalness={0.05} />
          </mesh>
        )}
        {isSW && pack && <SWOverlay pack={pack} field={field} values={values} arrows={arrows} level={level} />}
        <ModeAnimator geometry={geometry} pack={pack} k={k} active={animate && ANIMATED_KINDS.includes(dyn?.kind)} />
        {sbs && <CompareMesh pack={pack} field={field} k={k} norm={norm} offset={sbsOffset} />}
        {showHot && <HotspotMarkers pack={pack} hotspots={hotspots?.hotspots} k={k} />}
        <FitOnce box={box} keyId={runId} />
        <GizmoHelper alignment="bottom-left" margin={[56, 56]}>
          <GizmoViewport axisColors={['#ff4060', '#80ff40', '#4080ff']} labelColor="white" />
        </GizmoHelper>
      </Canvas>

      {loading && (
        <Box sx={{ position: 'absolute', inset: 0, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
          <CircularProgress />
        </Box>
      )}
      {error && (
        <Alert severity="error" sx={{ position: 'absolute', top: 60, left: 16, right: 16, fontSize: 12 }}>{error}</Alert>
      )}

      {pack && (
        <>
          <Box sx={{ position: 'absolute', top: 12, left: 12, right: 12, display: 'flex', alignItems: 'center',
            gap: 2, flexWrap: 'wrap' }}>
            <ToggleButtonGroup size="small" exclusive value={field} onChange={(_, v) => v && setField(v)}
              sx={{ bgcolor: '#1a1a1a' }}>
              {fields.map((key) => (
                <ToggleButton key={key} value={key} sx={{ fontSize: 11, py: 0.25, textTransform: 'none' }}>{fieldMeta(pack, key).label}</ToggleButton>
              ))}
            </ToggleButtonGroup>
            <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, bgcolor: '#1a1a1acc', px: 1, borderRadius: 1 }}
              data-testid="colorbar">
              <Typography variant="caption" sx={{ color: '#ccc' }}>{fmt(norm.min)}</Typography>
              <Box sx={{ width: 160, height: 10, borderRadius: 1, background: COLORBAR_CSS }} />
              <Typography variant="caption" sx={{ color: '#ccc' }}>{fmt(norm.max)} {f.unit}{norm.log ? ' (log)' : ''}</Typography>
            </Box>
            {hasU && <Tooltip title="Factor de deformación (auto = desplazamiento máximo dibujado como 8 % del modelo)">
              <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, width: 260, bgcolor: '#1a1a1acc', px: 1,
                borderRadius: 1 }}>
                <Typography variant="caption" sx={{ color: '#ccc', whiteSpace: 'nowrap' }} data-testid="scale">
                  Deformada ×{fmt(k)}
                </Typography>
                <Slider size="small" min={0} max={2} step={0.05} value={auto > 0 ? k / auto : 0}
                  onChange={(_, v) => setScale(v * auto)} />
                <Button size="small" sx={{ fontSize: 10, minWidth: 0 }} onClick={() => setScale(1)}>1:1</Button>
              </Box>
            </Tooltip>}
            {pack.header?.times?.length > 1 && <TimeBar header={pack.header} />}
            {!isSW && <CalculixButton run={runs.find((r) => r.run_id === runId)} />}
            {!isSW && <WritebackButton run={runs.find((r) => r.run_id === runId)} />}
            {hasU && !isSW && (
              <>
                <PostButtons showHot={showHot} toggleHot={() => { if (showHot) clearHotspots(); setShowHot(!showHot); }}
                  openDashboard={() => setDashOpen(true)} />
                <CompareBar runs={runs} runId={runId} against={against} setAgainst={setAgainst}
                  compare={pack.header?.compare} sideBySide={sideBySide} setSideBySide={setSideBySide} />
              </>
            )}
            {dyn && <DynamicBar dyn={dyn} animate={animate} setAnimate={setAnimate} showCharts={showDynCharts}
              setShowCharts={setShowDynCharts} />}
            {isSW && <SWToolbar runId={runId} pack={pack} field={field} step={pack.header?.step} arrows={arrows}
              setArrows={setArrows} log={logScale} setLog={setLogScale} canLog={canLog} level={level}
              setLevel={(v) => setLevels((m) => ({ ...m, [field]: v }))} showProbes={showProbes}
              setShowProbes={setShowProbes} />}
          </Box>
          {isSW && showProbes && <ProbeCharts summary={pack.header.summary} />}
          {dyn && showDynCharts && <DynamicCharts summary={pack.header.summary} />}
          {showHot && <HotspotPanel data={hotspots} loading={hotspotsLoading}
            onClose={() => { setShowHot(false); clearHotspots(); }} />}
          {sbs && (
            <Typography sx={{ position: 'absolute', top: 52, left: 12, color: '#90caf9', fontSize: 11,
              bgcolor: '#1a1a1acc', px: 1, borderRadius: 1 }}>
              Izquierda: run {runId.slice(0, 8)} · derecha: run {pack.header.compare.against.slice(0, 8)} (misma escala)
            </Typography>
          )}
          <StudyDashboard open={dashOpen} onClose={() => setDashOpen(false)} graphId={pack.header?.graph_id} />
          <Box sx={{ position: 'absolute', bottom: 12, right: 12, bgcolor: '#1a1a1add', p: 1, borderRadius: 1,
            border: '1px solid #333', minWidth: 220 }}>
            <Typography sx={{ color: '#90caf9', fontSize: 11, mb: 0.5 }}>
              Run {runId.slice(0, 8)} · {pack.header?.purpose} · {pack.header?.created_at?.slice(0, 16).replace('T', ' ')}
            </Typography>
            <SummaryRows header={pack.header} />
          </Box>
        </>
      )}
    </Box>
  );
}
