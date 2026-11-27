/**
 * CalculixTools — FASE 11.11: contrast of a kernel run with CalculiX (job ccx.solve on the worker).
 *
 * On a normal run: «Contrastar con CalculiX» → POST /solver/<run>/calculix, waits for the ccx run and opens it compared
 * with the kernel run (same mesh → node by node: Δσ, |Δu| fields). On a CalculiX run: «Comparar con el kernel».
 * `calculixRows(summary)` = the Results summary rows (version, time, contrast numbers).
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

export default function CalculixButton({ run }) {
  const { open, setAgainst, listRuns } = useResultsStore();
  const { activeGraphId } = useStudy('activeGraphId');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  if (!run || run.status !== 'done') return null;
  if (run.purpose === 'ccx') {
    return run.parent_run_id ? (
      <Button size="small" variant="outlined" startIcon={<Science />} sx={{ fontSize: 10, py: 0.25 }}
        onClick={() => setAgainst(run.parent_run_id)} data-testid="ccx-compare">Comparar con el kernel</Button>
    ) : null;
  }
  if (!['run', 'reproduce'].includes(run.purpose)) return null;
  const start = async () => {
    setBusy(true);
    setError(null);
    try {
      const r = await axios.post(`${API}/${run.run_id}/calculix`);
      const id = r.data.run_id;
      for (let i = 0; i < 1800; i += 1) {
        const st = (await axios.get(`${API}/${id}/status`)).data.status;
        if (st === 'done') {
          await listRuns(activeGraphId);
          await open(id);
          await setAgainst(run.run_id);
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
    <Tooltip title={error || 'Resuelve el mismo modelo con CalculiX (mismo mazo que «Exportar») y lo compara nodo a nodo'}>
      <span>
        <Button size="small" variant="outlined" color={error ? 'error' : 'primary'} disabled={busy}
          startIcon={busy ? <CircularProgress size={12} /> : <Science />} sx={{ fontSize: 10, py: 0.25 }}
          onClick={start} data-testid="ccx-btn">
          {error ? 'CalculiX: error' : 'Contrastar con CalculiX'}
        </Button>
      </span>
    </Tooltip>
  );
}
