/**
 * WritebackTools — «Devolver al CAD» (CAD write-back of a run's deformed shape: morph FASE 11.5, as built / compensated
 * FASE 11.6). POST /solver/<run>/cad-writeback → job writeback.prepare (mesh fields, worker solve) → geometry.writeback
 * (B-rep deformed in the OCC worker) → new geometry version + study version that uses it with the morph at 0. Polls
 * GET /solver/cad-writeback/<job> and then offers the STEP download and opening the new study version.
 */
import React, { useState } from 'react';
import axios from 'axios';
import { Button, CircularProgress, Tooltip } from '@mui/material';
import { Download, OpenInNew, Architecture } from '@mui/icons-material';
import useDesignStore from '../../stores/designStore';

const API = '/api/design/solver';
const LABELS = { morph: 'la forma del morphing', as_built: 'la geometría tal como se fabricó',
  compensation: 'la forma compensada' };
const f = (x, d = 2) => (x == null || !Number.isFinite(Number(x)) ? '—' : Number(x).toPrecision(d));

export function writebackSummary(res) {
  if (!res) return '';
  const kinds = Object.entries(res.face_kinds || {}).map(([k, n]) => `${n} ${k}`).join(', ');
  return `Geometría v${res.geometry_version}${res.reused ? ' (ya existía)' : ''} · caras ${kinds} · desviación máx `
    + `${f(res.deviation_max_mm)} mm · volumen ${f(res.volume_source_mm3, 6)} → ${f(res.volume_mm3, 6)} mm³`;
}

export default function WritebackButton({ run, poll = 1000 }) {
  const loadGraph = useDesignStore((s) => s.loadGraph);
  const [state, setState] = useState({ busy: false, error: null, result: null, message: null });
  if (!run || run.status !== 'done' || !run.cad_writeback) return null;
  const start = async () => {
    setState({ busy: true, error: null, result: null, message: 'En cola' });
    try {
      const job = (await axios.post(`${API}/${run.run_id}/cad-writeback`)).data.job_id;
      for (let i = 0; i < 3600; i += 1) {
        const st = (await axios.get(`${API}/cad-writeback/${job}`)).data;
        if (st.status === 'done' && st.stage === 'cad') {
          setState({ busy: false, error: null, result: st.result, message: null });
          return;
        }
        if (['failed', 'cancelled'].includes(st.status)) {
          setState({ busy: false, error: st.error || st.status, result: null, message: null });
          return;
        }
        setState((s) => ({ ...s, message: st.stage === 'cad' ? 'Deformando el CAD' : 'Preparando la malla' }));
        await new Promise((ok) => { setTimeout(ok, poll); });
      }
      setState({ busy: false, error: 'Tiempo de espera agotado', result: null, message: null });
    } catch (e) {
      setState({ busy: false, error: e.response?.data?.error || e.message, result: null, message: null });
    }
  };
  const { busy, error, result, message } = state;
  if (result) {
    return (
      <>
        <Tooltip title={writebackSummary(result)}>
          <Button size="small" variant="outlined" startIcon={<Download />} sx={{ fontSize: 10, py: 0.25 }}
            href={`/api/geometry/${result.geometry_id}/step`} data-testid="wb-step">STEP v{result.geometry_version}</Button>
        </Tooltip>
        {result.study?.id && (
          <Button size="small" variant="outlined" startIcon={<OpenInNew />} sx={{ fontSize: 10, py: 0.25 }}
            onClick={() => loadGraph(result.study.id)} data-testid="wb-study">
            Abrir versión {result.study.version}
          </Button>
        )}
      </>
    );
  }
  const tip = error || `Escribe ${LABELS[run.cad_writeback] || 'la forma'} del run como nueva versión del CAD (STEP) `
    + 'y crea una versión del estudio que la usa';
  return (
    <Tooltip title={tip}>
      <span>
        <Button size="small" variant="outlined" color={error ? 'error' : 'primary'} disabled={busy}
          startIcon={busy ? <CircularProgress size={12} /> : <Architecture />} sx={{ fontSize: 10, py: 0.25 }}
          onClick={start} data-testid="wb-btn">
          {error ? 'Devolver al CAD: error' : busy ? (message || 'Devolviendo…') : 'Devolver al CAD'}
        </Button>
      </span>
    </Tooltip>
  );
}
