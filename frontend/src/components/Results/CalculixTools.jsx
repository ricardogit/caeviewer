/**
 * CalculixTools — contrast of a kernel run with an external solver on the worker: CalculiX (FASE 11.11, structural
 * static / modal: job ccx.solve), MODFLOW 6 (FASE 10.8, groundwater / Darcy: job mf6.solve) or OpenFOAM
 * scalarTransportFoam (FASE 10.8, species transport with uniform velocity: job foam.solve). Aquifer transport (velocity
 * of a Darcy run, porous medium: `porous_transport` in the run list) goes to MODFLOW 6 GWT (same job mf6.solve).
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

export function calculixRows(s) {
  if (!s?.calculix) return [];
  const c = s.calculix;
  const rows = [['Solver externo', `CalculiX ${c.version || ''} · ${f(c.wall_s)} s · mazo ${c.deck_lines} líneas`
    + (c.warnings?.length ? ` · ${c.warnings.length} aviso(s)` : '')]];
  const k = s.contrast;
  if (k?.kind === 'static') {
    rows.push(['Contraste con el kernel', `|Δu| máx ${f(k.rel_du * 100)} % de |u| máx · σvM pico `
      + `${k.rel_peak_vm >= 0 ? '+' : ''}${f(k.rel_peak_vm * 100)} % · Δσ en el 1 % más cargado ${f(k.rel_vm_top1pct * 100)} %`]);
  } else if (k?.kind === 'modal') {
    rows.push(['Contraste con el kernel', `${k.modes.length} modos · Δf máx ${f(k.max_rel_f * 100)} % · MAC mín. `
      + `${Number(k.min_mac).toFixed(6)}`]);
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
  const rows = [['Solver externo', `MODFLOW 6 ${m.version || ''}${gwt ? ' GWT' : ''} · ${f(m.wall_s)} s · ${m.cells} celdas `
    + `(${m.grid.join(' × ')}) · ${m.scheme}${gwt && m.dt ? ` Δt ${f(m.dt)} s · advección ${m.advection}` : ''}`
    + (m.budget_discrepancy_pct != null ? ` · balance ${f(m.budget_discrepancy_pct, 2)} %` : '')]];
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
  return rows;
}

const SOLVERS = {
  calculix: { path: 'calculix', label: 'CalculiX', tip: 'Resuelve el mismo modelo con CalculiX (mismo mazo que «Exportar») y lo compara nodo a nodo' },
  modflow: { path: 'modflow', label: 'MODFLOW 6', tip: 'Resuelve el mismo acuífero con MODFLOW 6 (rejilla estructurada sobre la caja del estudio) y compara las cargas' },
  gwt: { path: 'modflow', label: 'MODFLOW 6 GWT', tip: 'Resuelve el mismo acuífero (flujo del run de Darcy) y el transporte con MODFLOW 6 GWT y compara las concentraciones' },
  openfoam: { path: 'openfoam', label: 'OpenFOAM', tip: 'Resuelve el mismo transporte con OpenFOAM scalarTransportFoam (volúmenes finitos sobre los tetraedros del estudio) y compara las concentraciones' },
};

export function solverFor(run) {
  const ph = run?.physics || [];
  if (ph.includes('darcy')) return 'modflow';
  if (ph.includes('transport')) return run.porous_transport ? 'gwt' : 'openfoam';
  if (!ph.length || ph.every((p) => p === 'structural')) return 'calculix';
  return null;
}

export default function CalculixButton({ run }) {
  const { open, setAgainst, listRuns } = useResultsStore();
  const { activeGraphId } = useStudy('activeGraphId');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  if (!run || run.status !== 'done') return null;
  if (run.purpose === 'mf6' || run.purpose === 'foam') return null;   // their «… − kernel» field is the comparison
  if (run.purpose === 'ccx') {
    return run.parent_run_id ? (
      <Button size="small" variant="outlined" startIcon={<Science />} sx={{ fontSize: 10, py: 0.25 }}
        onClick={() => setAgainst(run.parent_run_id)} data-testid="ccx-compare">Comparar con el kernel</Button>
    ) : null;
  }
  if (!['run', 'reproduce'].includes(run.purpose)) return null;
  const which = solverFor(run);
  if (!which) return null;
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
          if (which === 'calculix') await setAgainst(run.run_id);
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
          onClick={start} data-testid="ccx-btn">
          {error ? `${sv.label}: error` : `Contrastar con ${sv.label}`}
        </Button>
      </span>
    </Tooltip>
  );
}
