/**
 * REQUIREMENT node (FASE 11.2, post/requirements.py): one verifiable requirement = metric + limit, priority
 * (must | should), verification method. Requirements verified by analysis also act as dashboard targets (the strictest
 * of RESULT targets and requirements wins), hot-spot allowable and exploration constraints.
 * `RequirementMatrix` = the verification matrix of the study against its latest run (GET /post/<graph>/requirements).
 */
import React, { useEffect, useState } from 'react';
import axios from 'axios';
import {
  Alert, Box, CircularProgress, FormControl, InputLabel, MenuItem, Select, Table, TableBody, TableCell, TableHead,
  TableRow, TextField, Typography,
} from '@mui/material';

export const REQ_METRICS = [
  ['max_u_mm', 'Desplazamiento máximo', 'max', 'mm'],
  ['max_vm_mpa', 'σvM máxima', 'max', 'MPa'],
  ['max_eq_mpa', 'σ equivalente del criterio de fallo', 'max', 'MPa'],
  ['safety_factor', 'Factor de seguridad', 'min', ''],
  ['mass_kg', 'Masa', 'max', 'kg'],
  ['f1_hz', '1.ª frecuencia propia', 'min', 'Hz'],
  ['buckling_factor', 'Factor de pandeo λ₁', 'min', ''],
  ['fatigue_life_cycles', 'Vida a fatiga', 'min', 'ciclos'],
  ['fatigue_life_h', 'Vida a fatiga (vibración aleatoria)', 'min', 'h'],
  ['wall_time_s', 'Tiempo de cálculo', 'max', 's'],
];
const PRIORITY = [['must', 'Obligatorio (debe)'], ['should', 'Deseable (debería)']];
const VERIFY = [['analysis', 'Análisis (este estudio)'], ['test', 'Ensayo'], ['inspection', 'Inspección'],
  ['demonstration', 'Demostración']];
export const REQ_STATUS = {
  ok: ['#66bb6a', 'cumple'], warn: ['#ffa726', 'cumple con margen < 10 %'], fail: ['#ef5350', 'no cumple'],
  unverified: ['#90a4ae', 'sin verificar'], other_method: ['#7986cb', 'otro método'],
  incomplete: ['#555', 'incompleto'], none: ['#555', '—'],
};

const inp = { style: { color: '#fff', fontSize: 12 } };
const lab = { style: { color: '#888', fontSize: 11 } };
const metricOf = (k) => REQ_METRICS.find((m) => m[0] === k);

/** Short text for the graph node: «u ≤ 2 mm». */
export function requirementText(p) {
  const m = metricOf(p?.metric);
  if (!m || p.limit == null || p.limit === '') return 'sin definir';
  return `${m[1]} ${m[2] === 'max' ? '≤' : '≥'} ${p.limit}${m[3] ? ` ${m[3]}` : ''}`;
}

function Sel({ value, label, onChange, options }) {
  return (
    <FormControl size="small" fullWidth>
      <InputLabel sx={{ color: '#888', fontSize: 11 }}>{label}</InputLabel>
      <Select value={value} label={label} sx={{ color: '#fff', fontSize: 12 }}
        onChange={(e) => onChange(e.target.value)} inputProps={{ 'aria-label': label }}>
        {options.map(([v, l]) => <MenuItem key={v} value={v} sx={{ fontSize: 12 }}>{l}</MenuItem>)}
      </Select>
    </FormControl>
  );
}

export default function RequirementFields({ props, setProp, errors = {} }) {
  const m = metricOf(props.metric);
  const text = (k, label, extra = {}) => (
    <TextField size="small" label={label} value={props[k] ?? ''} onChange={(e) => setProp(k, e.target.value || null)}
      inputProps={{ ...inp, 'aria-label': label }} InputLabelProps={lab} fullWidth {...extra} />
  );
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1 }}>
      <Typography variant="caption" sx={{ color: '#ffb74d' }}>
        Requisito verificable del estudio. Si se verifica por análisis, actúa además como objetivo del tablero, límite
        de los puntos calientes y restricción sugerida de la exploración (gana el más estricto).
      </Typography>
      {text('req_id', 'Identificador (ej. R-01)')}
      {text('statement', 'Enunciado', { multiline: true, minRows: 2 })}
      <Sel value={props.metric ?? ''} label="Magnitud" onChange={(v) => setProp('metric', v)}
        options={REQ_METRICS.map(([k, l]) => [k, l])} />
      <TextField size="small" type="number" value={props.limit ?? ''} error={Boolean(errors.limit)}
        helperText={errors.limit || ''}
        label={m ? `Límite ${m[2] === 'max' ? '≤' : '≥'}${m[3] ? ` [${m[3]}]` : ''}` : 'Límite'}
        onChange={(e) => setProp('limit', e.target.value === '' ? null : Number(e.target.value))}
        inputProps={{ ...inp, 'aria-label': 'Límite' }} InputLabelProps={lab} />
      <Box sx={{ display: 'flex', gap: 1 }}>
        <Sel value={props.priority ?? 'must'} label="Prioridad" onChange={(v) => setProp('priority', v)} options={PRIORITY} />
        <Sel value={props.verification ?? 'analysis'} label="Verificación" onChange={(v) => setProp('verification', v)}
          options={VERIFY} />
      </Box>
      {text('source', 'Origen (norma, cliente, especificación)')}
      {text('rationale', 'Justificación', { multiline: true, minRows: 1 })}
      {['f1_hz', 'buckling_factor', 'fatigue_life_cycles', 'fatigue_life_h', 'max_eq_mpa'].includes(props.metric) && (
        <Typography variant="caption" sx={{ color: '#999' }}>
          {{ f1_hz: 'Necesita un nodo ANALYSIS modal.', buckling_factor: 'Necesita un nodo ANALYSIS de pandeo.',
            fatigue_life_cycles: 'Necesita el criterio de fatiga en el nodo RESULT (cálculo estático).',
            fatigue_life_h: 'Necesita el criterio de fatiga y un ANALYSIS de vibración aleatoria.',
            max_eq_mpa: 'Usa el criterio de fallo declarado en el nodo RESULT.' }[props.metric]}
        </Typography>
      )}
    </Box>
  );
}

const fmt = (v) => (v == null ? '—' : !Number.isFinite(v) ? '∞'
  : Math.abs(v) >= 1e5 || (Math.abs(v) < 1e-3 && v !== 0) ? v.toExponential(3) : Number(v.toPrecision(4)).toString());

/** Verification matrix: requirements × (value of the latest run, margin, status). */
export function RequirementMatrix({ graphId, runId }) {
  const [data, setData] = useState(null);
  const [err, setErr] = useState(null);
  useEffect(() => {
    if (!graphId) return;
    setErr(null);
    axios.get(`/api/design/post/${graphId}/requirements`, { params: runId ? { run_id: runId } : {} })
      .then((r) => setData(r.data)).catch((e) => setErr(e.response?.data?.error || e.message));
  }, [graphId, runId]);
  if (err) return <Alert severity="error">{err}</Alert>;
  if (!data) return <CircularProgress size={18} />;
  if (!data.requirements?.length) {
    return <Typography sx={{ fontSize: 12, color: '#888' }}>Sin requisitos (añada nodos REQUIREMENT al grafo).</Typography>;
  }
  const [oc, ol] = REQ_STATUS[data.overall] || REQ_STATUS.none;
  return (
    <Box data-testid="requirement-matrix">
      <Typography sx={{ fontSize: 12, color: '#bbb', mb: 0.5 }}>
        Matriz de verificación frente al run {data.run_id ? data.run_id.slice(0, 8) : '(sin simular)'} ·{' '}
        <Box component="span" sx={{ color: oc, fontWeight: 600 }} data-testid="requirement-overall">{ol}</Box>
      </Typography>
      <Table size="small" sx={{ '& td, & th': { color: '#ddd', fontSize: 12, borderColor: '#333', px: 1 } }}>
        <TableHead><TableRow>
          <TableCell>Id</TableCell><TableCell>Requisito</TableCell><TableCell>Criterio</TableCell>
          <TableCell>Prioridad</TableCell><TableCell>Verificación</TableCell><TableCell>Valor</TableCell>
          <TableCell>Margen</TableCell><TableCell>Estado</TableCell>
        </TableRow></TableHead>
        <TableBody>
          {data.requirements.map((r) => {
            const [c, l] = REQ_STATUS[r.status] || REQ_STATUS.none;
            return (
              <TableRow key={r.node_id} data-testid="requirement-row" data-status={r.status}>
                <TableCell>{r.req_id}</TableCell>
                <TableCell>{r.statement || '—'}</TableCell>
                <TableCell>{requirementText(r)}</TableCell>
                <TableCell>{r.priority === 'must' ? 'debe' : 'debería'}</TableCell>
                <TableCell>{(VERIFY.find((v) => v[0] === r.verification) || [null, r.verification])[1]}</TableCell>
                <TableCell>{fmt(r.value)}</TableCell>
                <TableCell>{r.margin == null ? '—' : `${(100 * r.margin).toFixed(1)} %`}</TableCell>
                <TableCell title={r.why || ''}><Box component="span" sx={{ color: c }}>{l}</Box></TableCell>
              </TableRow>
            );
          })}
        </TableBody>
      </Table>
    </Box>
  );
}
