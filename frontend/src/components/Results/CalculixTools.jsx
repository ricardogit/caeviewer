/**
 * CalculixTools — contrast of a kernel run with an external solver on the worker: CalculiX (FASE 11.11, structural
 * static / modal: job ccx.solve), MODFLOW 6 (FASE 10.8, groundwater / Darcy: job mf6.solve) or OpenFOAM
 * scalarTransportFoam (FASE 10.8, species transport with uniform velocity: job foam.solve). Aquifer transport (velocity
 * of a Darcy run, porous medium: `porous_transport` in the run list) goes to MODFLOW 6 GWT (same job mf6.solve).
 * Shallow water (2-D domain of the Mapa mode) goes to TELEMAC-2D (job telemac.solve; decay through WAQTEL); the
 * stratified σ-layer model (sw_layers > 1) to TELEMAC-3D through the same route and job. Shallow water (2-D and σ layers) also
 * offers D-Flow FM (Delft3D FM, job dflowfm.solve): one button per solver (`solversFor`). Structural runs also offer
 * Code_Aster (job aster.solve: one-body static / modal / buckling, .mail + .comm, MED back; same rows as CalculiX).
 * Thermal / thermo-mechanical runs and J2 / Neo-Hookean / orthotropic materials: CalculiX only (`ccx/nonlinear.py`
 * decks; rows «Procedimiento / Contraste térmico / Deformación plástica»; a thermal-only contrast has no u: its ΔT
 * field is the comparison).
 *
 * On a normal run: «Contrastar con CalculiX | MODFLOW 6» → POST /solver/<run>/calculix | modflow, waits for the
 * external run and opens it compared with the kernel run (same mesh → node by node). On an external run: «Comparar con
 * el kernel». `calculixRows` / `modflowRows` / `foamRows` (summary) = the Results summary rows.
 */
import React, { useState } from 'react';
import axios from 'axios';
import { Button, Tooltip, CircularProgress } from '@mui/material';
import { Science } from '@mui/icons-material';
import useResultsStore from '../../stores/resultsStore';
import { useStudy } from '../../stores/designStore';

const API = '/api/design/solver';
const f = (x, d = 3) => (x == null || !Number.isFinite(Number(x)) ? '—' : Number(x).toPrecision(d));

// J2, Neo-Hookean and orthotropic runs: CalculiX only (the Code_Aster adapter is linear isotropic)
const CCX_ONLY_MATERIALS = ['elastoplastic_vonmises', 'hyperelastic_neohookean', 'linear_elastic_orthotropic'];
const NL_KINDS = ['thermal', 'thermo_mechanical', 'plastic', 'hyperelastic', 'orthotropic'];

export function calculixRows(s) {
  const c = s?.calculix || s?.code_aster;
  if (!c) return [];
  const deck = s.calculix ? `CalculiX ${c.version || ''} · ${f(c.wall_s)} s · mazo ${c.deck_lines} líneas`
    : `Code_Aster ${c.version || ''} · ${f(c.wall_s)} s · fichero de comandos ${c.deck_lines} líneas`;
  const rows = [['Solver externo', deck + (c.warnings?.length ? ` · ${c.warnings.length} aviso(s)` : '')]];
  if (c.procedure) rows.push(['Procedimiento', c.procedure]);
  (c.notes || []).filter(() => c.procedure).forEach((n) => rows.push(['Nota', n]));
  const k = s.contrast;
  const pct = (v) => `${v >= 0 ? '+' : ''}${f(v * 100)} %`;
  if (k && NL_KINDS.includes(k.kind)) {
    if (k.rel_dT != null) {
      rows.push(['Contraste térmico', `|ΔT| máx ${f(k.max_abs_dT)} °C (${f(k.rel_dT * 100)} % del rango `
        + `${f(k.T_range_kernel)} °C)` + (k.rel_peak_q != null ? ` · flujo de calor pico ${pct(k.rel_peak_q)}` : '')]);
    }
    if (k.rel_du != null) {
      rows.push(['Contraste con el kernel', `|Δu| máx ${f(k.rel_du * 100)} % de |u| máx · σvM pico `
        + `${pct(k.rel_peak_vm)} · Δσ en el 1 % más cargado ${f(k.rel_vm_top1pct * 100)} %`]);
    }
    if (k.max_ep_kernel != null) {
      rows.push(['Deformación plástica', `εp máx ${f(k.max_ep_kernel, 5)} (kernel) / ${f(k.max_ep_ccx, 5)} `
        + `(CalculiX) · |Δεp| máx ${f(k.rel_dep * 100)} % de εp máx`]);
    }
  } else if (k?.kind === 'static') {
    rows.push(['Contraste con el kernel', `|Δu| máx ${f(k.rel_du * 100)} % de |u| máx · σvM pico `
      + `${k.rel_peak_vm >= 0 ? '+' : ''}${f(k.rel_peak_vm * 100)} % · Δσ en el 1 % más cargado ${f(k.rel_vm_top1pct * 100)} %`]);
  } else if (k?.kind === 'modal') {
    rows.push(['Contraste con el kernel', `${k.modes.length} modos · Δf máx ${f(k.max_rel_f * 100)} % · MAC mín. `
      + `${Number(k.min_mac).toFixed(6)}`]);
  } else if (k?.kind === 'buckling') {
    rows.push(['Contraste con el kernel', `${k.modes.length} modos de pandeo · Δλ máx ${f(k.max_rel_f * 100)} % · `
      + `MAC mín. ${Number(k.min_mac).toFixed(6)}`]);
  }
  return rows;
}

function transportContrastRows(k, cKey, name) {
  const rows = [];
  (k?.species || []).forEach((sp) => {
    const excl = sp.excluded_near_sources ?? sp.excluded_near_points;
    rows.push([`Contraste ${sp.species}`, `|Δc| máx ${f(sp.max_abs_dc)} ${sp.unit} (${f(sp.rel_max * 100)} % del `
      + `rango) · RMS ${f(sp.rel_rms * 100)} %`
      + (sp.rel_mass != null ? ` · masa ${f(sp.rel_mass * 100)} %` : '')
      + (excl ? ` · ${excl} celdas junto a fuentes excluidas` : '')]);
    (sp.probes || []).forEach((p) => rows.push([`Sonda ${p.label || ''}`, `c ${f(p.c_kernel, 5)} (kernel) / `
      + `${f(p[cKey], 5)} (${name})`
      + (p.max_abs_dc_curve != null ? ` · máx |Δc| en la curva ${f(p.max_abs_dc_curve)}` : '')]));
  });
  return rows;
}

export function modflowRows(s) {
  if (!s?.modflow) return [];
  const m = s.modflow;
  const gwt = m.model === 'gwt';
  const disv = m.discretization === 'DISV';
  const grid = disv ? `DISV: ${m.grid[0]} en planta × ${m.grid[1]} capas` : m.grid.join(' × ');
  const rows = [['Solver externo', `MODFLOW 6 ${m.version || ''}${gwt ? ' GWT' : ''} · ${f(m.wall_s)} s · ${m.cells} celdas `
    + `(${grid}) · ${m.scheme}${gwt && m.dt ? ` Δt ${f(m.dt)} s · advección ${m.advection}` : ''}`
    + (m.budget_discrepancy_pct != null ? ` · balance ${f(m.budget_discrepancy_pct, 2)} %` : '')]];
  if (disv) {
    rows.push(['Rejilla', 'Celdas de Voronoi de una retícula recortadas a la planta del acuífero, capas entre techo y '
      + 'base de cada celda (el dominio no es una caja)']);
  }
  if (gwt) {
    rows.push(['Entrada de concentración', m.inlet === 'fixed'
      ? 'Concentración fija en las celdas de la cara (CNC, ½ celda dentro)'
      : 'Agua que entra con la concentración dada (condición de flujo; el kernel la fija en la cara)']);
  }
  const k = s.contrast;
  if (k?.kind === 'transport') rows.push(...transportContrastRows(k, 'c_mf6', 'MODFLOW'));
  if (k?.kind === 'darcy') {
    rows.push(['Contraste con el kernel', `|Δh| máx ${f(k.max_abs_dh_m)} m (${f(k.rel_max * 100)} % del rango `
      + `${f(k.head_range_m)} m) · RMS ${f(k.rel_rms * 100)} %`
      + (k.excluded_near_wells ? ` · ${k.excluded_near_wells} celdas junto a pozos excluidas` : '')]);
    (k.probes || []).forEach((p) => rows.push([`Piezómetro ${p.label || ''}`, `h ${f(p.head_kernel_m, 5)} (kernel) / `
      + `${f(p.head_mf6_m, 5)} m (MODFLOW)`
      + (p.max_abs_dh_curve_m != null ? ` · máx. en la curva ${f(p.max_abs_dh_curve_m)} m` : '')]));
  }
  return rows;
}

export function foamRows(s) {
  if (!s?.openfoam) return [];
  const o = s.openfoam;
  const cases = Array.isArray(o.cases) ? o.cases : [];
  const its = cases.map((c) => c.steady_iterations).filter((x) => x != null);
  const rows = [['Solver externo', `OpenFOAM ${o.version || ''} ${o.solver} · ${f(o.wall_s)} s · ${o.cells} celdas · `
    + `${o.scheme}${o.dt ? ` Δt ${f(o.dt)} s` : ''}${its.length ? ` · ${its.join(' / ')} iteraciones` : ''}`]];
  if (s.contrast?.kind === 'transport') rows.push(...transportContrastRows(s.contrast, 'c_foam', 'OpenFOAM'));
  if (s.contrast?.kind === 'flow') rows.push(...flowContrastRows(s.contrast, o));
  return rows;
}

function flowContrastRows(k, o) {
  const pct = (x) => `${f(x * 100)} %`;
  const rows = [];
  if (o.steady_iterations != null) {
    rows.push(['Convergencia SIMPLE', `${o.steady_iterations} iteraciones${o.steady_converged ? '' : ' (sin alcanzar el residuo)'}`]);
  }
  rows.push(['Contraste de velocidad', `|Δv| máx ${f(k.max_abs_dv_m_s)} m/s = ${pct(k.rel_dv)} de |v| máx `
    + `${f(k.max_v_kernel_m_s)} (kernel) / ${f(k.max_v_foam_m_s)} m/s (OpenFOAM) · RMS ${pct(k.rel_rms_dv)}`
    + (k.max_rel_dv_series != null ? ` · peor instante ${pct(k.max_rel_dv_series)}` : '')]);
  rows.push(['Contraste de presión', `|Δp| máx ${f(k.max_abs_dp_pa)} Pa = ${pct(k.rel_dp)} del rango `
    + `${f(k.p_range_kernel_pa)} Pa · RMS ${pct(k.rel_rms_dp)}${k.enclosed ? ' · dominio cerrado: p salvo una constante' : ''}`]);
  (k.flows || []).forEach((r) => rows.push([`Caudal ${r.label || r.face_set}`, `${f(r.q_kernel_m3_s * 1e3, 5)} (kernel) / `
    + `${f(r.q_foam_m3_s * 1e3, 5)} L/s (OpenFOAM) · ${pct(r.rel_dq)} del caudal mayor`]));
  (k.forces || []).forEach((r) => rows.push([`Fuerza ${r.label || r.face_set}`, `(${r.force_kernel_N.map((x) => f(x, 4)).join(', ')}) `
    + `(kernel) / (${r.force_foam_N.map((x) => f(x, 4)).join(', ')}) N (OpenFOAM) · |ΔF| ${pct(r.rel_df)}`]));
  if (k.forces_note) rows.push(['Fuerzas', k.forces_note]);
  return rows;
}

function swContrastRows(k, key, name) {
  const rows = [['Contraste η', `|Δη| máx ${f(k.eta.max_abs_m)} m (${f(k.eta.rel_max * 100)} % del `
    + `${k.eta.scale_kind === 'range' ? 'rango' : 'calado'} ${f(k.eta.scale_m)} m) · RMS ${f(k.eta.rel_rms * 100)} % · `
    + `${k.n_times} instantes, nodos mojados en ambos`]];
  if (k.speed?.rel_max != null) {
    rows.push(['Contraste |u|', `|Δu| máx ${f(k.speed.max_abs_m_s)} m/s (${f(k.speed.rel_max * 100)} % de la `
      + `velocidad máxima ${f(k.speed.scale_m_s)} m/s) · RMS ${f(k.speed.rel_rms * 100)} %`]);
  }
  rows.push(['Volumen final', `${f(k.volume_kernel_final_m3, 6)} (kernel) / ${f(k[`volume_${key}_final_m3`], 6)} m³ `
    + `(${name})${k.wet_mismatch_nodes_final ? ` · ${k.wet_mismatch_nodes_final} nodos mojados en uno solo` : ''}`]);
  rows.push(...transportContrastRows(k, `c_${key}`, name));
  (k.probes || []).forEach((p) => rows.push([`Sonda ${p.label || ''}`, `rango de η ${f(p.eta_range_kernel_m)} (kernel) / `
    + `${f(p[`eta_range_${key}_m`])} m (${name}) · máx |Δη| ${f(p.max_abs_deta_m)} m · |u| máx `
    + `${f(p.max_speed_kernel_m_s)} / ${f(p[`max_speed_${key}_m_s`])} m/s`]));
  return rows;
}

/** σ-layer contrast rows (TELEMAC-3D, D-Flow FM): one per layer quantity + the probe profiles. */
function layerRows(k) {
  const rows = (k.layers || []).map((x) => [`Capa: ${x.label}`, `|Δ| máx ${f(x.max_abs)} ${x.unit} `
    + `(${f(x.rel_max * 100)} % de ${f(x.scale)} ${x.unit}) · RMS ${f(x.rel_rms * 100)} %`]);
  (k.profiles || []).forEach((p) => rows.push([`Perfil ${p.label || ''}`, ['u', 'v', 'T', 'S']
    .filter((q) => p[q]).map((q) => `${q} máx |Δ| ${f(p[q].max_abs)}`).join(' · ')]));
  return rows;
}

const BUDGET_LABELS = { T: 'calor (Σ V T)', S: 'sal (Σ V S)' };

export function dflowfmRows(s) {
  if (!s?.dflowfm) return [];
  const d = s.dflowfm;
  const rows = [['Solver externo', `D-Flow FM ${d.version || ''} · ${f(d.wall_s)} s · ${d.elements} celdas`
    + (d.three_d ? ` × ${d.layers} capas σ (${d.closure === 'k_epsilon' ? 'k-ε' : 'mezcla constante'})` : '')
    + (d.n_steps ? ` · ${d.n_steps} pasos (Δt medio ${f(d.dt_mean_s)} s, máx. ${f(d.dt_max_s)} s)` : '')
    + (d.warnings ? ` · ${d.warnings} aviso(s)` : '')]];
  const wb = d.water_balance;
  if (wb?.volume_error_m3 != null) {
    rows.push(['Balance de agua (D-Flow FM)', `entra ${f(wb.boundary_in_m3, 4)} · sale ${f(wb.boundary_out_m3, 4)} m³ por `
      + `los contornos · almacenado ${f(wb.storage_m3, 4)} m³ · error ${f(wb.volume_error_m3, 2)} m³`]);
  }
  (d.notes || []).forEach((n) => rows.push(['Nota D-Flow FM', n]));
  Object.entries(d.budget || {}).filter(([q]) => q !== 'volume_m3').forEach(([q, [m0, m1]]) => rows.push([
    `Contenido de ${BUDGET_LABELS[q] || q} (D-Flow FM)`, `${f(m0, 6)} → ${f(m1, 6)} m³·unidad`]));
  const k = s.contrast;
  if (k?.kind === 'shallow_water') {
    rows.push(...swContrastRows(k, 'dflowfm', 'D-Flow FM'));
    rows.push(...layerRows(k));
    (k.contents || []).forEach((x) => rows.push([`Contenido: ${x.name}`, `${x.kind === 'change' ? 'cambio de Σ V c'
      : 'masa final'} ${f(x.kernel, 4)} (kernel) / ${f(x.dflowfm, 4)} (D-Flow FM)`
      + (x.rel != null ? ` · ${f(x.rel * 100)} %` : '')]));
    (k.species || []).filter((sp) => sp.rel_mass_cells != null).forEach((sp) => rows.push([
      `Masa de ${sp.species} (celdas)`, `${f(sp.mass_kernel_cells, 6)} (kernel) / ${f(sp.mass_dflowfm_cells, 6)} `
      + `(D-Flow FM) · ${f(sp.rel_mass_cells * 100)} %`]));
  }
  return rows;
}

export function telemacRows(s) {
  if (!s?.telemac) return [];
  const t = s.telemac;
  const code = t.three_d ? 'TELEMAC-3D' : 'TELEMAC-2D';
  const rows = [['Solver externo', `${code} ${t.version || ''} · ${f(t.wall_s)} s · ${t.nodes} nodos`
    + `${t.three_d ? ` × ${t.planes} planos σ (${t.layers} capas)` : ''} · `
    + `${t.n_steps} pasos de ${f(t.dt_s)} s${t.waqtel ? ' · WAQTEL (decaimiento)' : ''}`
    + (t.volume_error != null ? ` · balance de volumen ${f(t.volume_error, 2)}` : '')]];
  (t.notes || []).forEach((n) => rows.push(['Nota TELEMAC', n]));
  if (t.three_d && (t.tracer_lost_rel || []).some((x) => x != null)) {
    rows.push(['Balance de trazadores (TELEMAC)', (t.tracers || []).map((n, i) => `${n} perdido `
      + `${f((t.tracer_lost_rel[i] ?? 0) * 100, 2)} %`).join(' · ')]);
  }
  const k = s.contrast;
  if (k?.kind === 'shallow_water') {
    rows.push(...swContrastRows(k, 'telemac', 'TELEMAC'));
    rows.push(...layerRows(k));
  }
  return rows;
}

const SOLVERS = {
  calculix: { path: 'calculix', label: 'CalculiX', tip: 'Resuelve el mismo modelo con CalculiX (mismo mazo que «Exportar») y lo compara nodo a nodo' },
  code_aster: { path: 'code_aster', label: 'Code_Aster', tip: 'Resuelve el mismo modelo con Code_Aster (malla .mail y fichero de comandos .comm; modelos de un sólido) y lo compara nodo a nodo' },
  modflow: { path: 'modflow', label: 'MODFLOW 6', tip: 'Resuelve el mismo acuífero con MODFLOW 6 (rejilla estructurada sobre la caja del estudio) y compara las cargas' },
  gwt: { path: 'modflow', label: 'MODFLOW 6 GWT', tip: 'Resuelve el mismo acuífero (flujo del run de Darcy) y el transporte con MODFLOW 6 GWT y compara las concentraciones' },
  telemac: { path: 'telemac', label: 'TELEMAC-2D', tip: 'Resuelve el mismo dominio 2D con TELEMAC-2D (elementos finitos sobre los mismos nodos; decaimiento con WAQTEL) y compara niveles, velocidades y concentraciones' },
  telemac3d: { path: 'telemac', label: 'TELEMAC-3D', tip: 'Resuelve el mismo dominio con TELEMAC-3D (prismas sobre los mismos nodos, un plano σ por interfaz de capa) y compara niveles, velocidades por capa, temperatura, salinidad y estratificación' },
  openfoam_flow: { path: 'openfoam', label: 'OpenFOAM', tip: 'Resuelve el mismo flujo laminar con OpenFOAM (simpleFoam / pimpleFoam, volúmenes finitos en la malla dual: una celda poliédrica por nodo) y compara velocidad, presión, caudales y fuerzas' },
  openfoam: { path: 'openfoam', label: 'OpenFOAM', tip: 'Resuelve el mismo transporte con OpenFOAM scalarTransportFoam (volúmenes finitos sobre los tetraedros del estudio) y compara las concentraciones' },
  dflowfm: { path: 'dflowfm', label: 'D-Flow FM', tip: 'Resuelve los mismos triángulos con D-Flow FM (Delft3D FM: volúmenes finitos escalonados, θ semi-implícito) y compara niveles, velocidades y concentraciones' },
};

const EXTERNAL_PURPOSES = ['mf6', 'foam', 'telemac', 'dflowfm'];

export function solversFor(run) {
  const ph = run?.physics || [];
  if (ph.includes('darcy')) return ['modflow'];
  if (ph.includes('shallow_water')) return run.sw_layers > 1 ? ['telemac3d', 'dflowfm'] : ['telemac', 'dflowfm'];
  if (ph.includes('transport')) return [run.porous_transport ? 'gwt' : 'openfoam'];
  if (ph.includes('fluid')) return run.flow_model === 'navier_stokes' ? ['openfoam_flow'] : [];
  if (ph.includes('thermal')) return ph.every((p) => ['structural', 'thermal'].includes(p)) ? ['calculix'] : [];
  if (CCX_ONLY_MATERIALS.includes(run.material_type)) return ['calculix'];
  if (!ph.length || ph.every((p) => p === 'structural')) return ['calculix', 'code_aster'];
  return [];
}

export function solverFor(run) {
  return solversFor(run)[0] || null;
}

function SolverButton({ run, which, testid }) {
  const { open, setAgainst, listRuns } = useResultsStore();
  const { activeGraphId } = useStudy('activeGraphId');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const sv = SOLVERS[which];
  const start = async () => {
    setBusy(true);
    setError(null);
    try {
      const r = await axios.post(`${API}/${run.run_id}/${sv.path}`);
      const id = r.data.run_id;
      for (let i = 0; i < 1800; i += 1) {
        const st = (await axios.get(`${API}/${id}/status`)).data.status;
        if (st === 'done') {
          await listRuns(activeGraphId);
          await open(id);
          const thermalOnly = (run.physics || []).length === 1 && run.physics[0] === 'thermal';   // no u: ΔT field
          if ((which === 'calculix' || which === 'code_aster') && !thermalOnly) await setAgainst(run.run_id);
          break;
        }
        if (st === 'failed' || st === 'cancelled') {
          const res = (await axios.get(`${API}/${id}/results`)).data;
          setError(res.error_message || st);
          await listRuns(activeGraphId);
          break;
        }
        await new Promise((ok) => { setTimeout(ok, 1000); });
      }
    } catch (e) {
      setError(e.response?.data?.error || e.message);
    }
    setBusy(false);
  };
  return (
    <Tooltip title={error || sv.tip}>
      <span>
        <Button size="small" variant="outlined" color={error ? 'error' : 'primary'} disabled={busy}
          startIcon={busy ? <CircularProgress size={12} /> : <Science />} sx={{ fontSize: 10, py: 0.25 }}
          onClick={start} data-testid={testid}>
          {error ? `${sv.label}: error` : `Contrastar con ${sv.label}`}
        </Button>
      </span>
    </Tooltip>
  );
}

export default function CalculixButton({ run }) {
  const { setAgainst } = useResultsStore();
  if (!run || run.status !== 'done') return null;
  if (EXTERNAL_PURPOSES.includes(run.purpose)) return null;   // their «… − kernel» field is the comparison
  if (run.purpose === 'ccx' || run.purpose === 'aster') {
    const thermalOnly = (run.physics || []).length === 1 && run.physics[0] === 'thermal';
    return run.parent_run_id && !thermalOnly ? (
      <Button size="small" variant="outlined" startIcon={<Science />} sx={{ fontSize: 10, py: 0.25 }}
        onClick={() => setAgainst(run.parent_run_id)} data-testid="ccx-compare">Comparar con el kernel</Button>
    ) : null;
  }
  if (!['run', 'reproduce'].includes(run.purpose)) return null;
  const list = solversFor(run);
  if (!list.length) return null;
  return (
    <>
      {list.map((w, i) => (
        <SolverButton key={w} run={run} which={w} testid={i === 0 ? 'ccx-btn' : `ccx-btn-${w}`} />
      ))}
    </>
  );
}
