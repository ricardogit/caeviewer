/**
 * LearnPanel — FASE 11.8: surrogate models learned from the study's run history.
 *
 * Train: pick a parameter set that the study's explorations solved with full runs (DOE, optimizations, verification
 * points), the metrics (one Kriging each) and, optionally, result fields (POD + Kriging; same mesh numbering
 * needed). The model shows its declared leave-one-out error, a parity chart with the 95 % intervals, the relevance
 * of each parameter and the training box. Predict: sliders → mean ± interval per metric, out-of-domain flag, the
 * predicted field in the Results viewer (with its uncertainty as extra fields) and «Verificar» = a full run at the
 * point, predicted vs actual. A prediction never replaces the run without that verification.
 */
import React, { useEffect, useMemo } from 'react';
import axios from 'axios';
import {
  Box, Typography, Checkbox, Button, Alert, Chip, Select, MenuItem, FormControl, InputLabel, Slider, LinearProgress,
  Table, TableBody, TableRow, TableCell,
} from '@mui/material';
import { PlayArrow, ViewInAr, FactCheck } from '@mui/icons-material';
import {
  ScatterChart, Scatter, XAxis, YAxis, Tooltip, ResponsiveContainer, CartesianGrid, ErrorBar, ReferenceLine,
} from 'recharts';
import useLearnStore from '../../stores/learnStore';
import useResultsStore from '../../stores/resultsStore';
import useDesignStore from '../../stores/designStore';
import { parsePack } from '../../utils/romPack';

const label = { color: '#bbb', fontSize: 12 };
const sel = { color: '#fff', fontSize: 12 };
const cell = { color: '#ddd', fontSize: 11, py: 0.25, px: 0.5, borderColor: '#333' };
const fmt = (v, d = 4) => (v == null || !Number.isFinite(Number(v)) ? '—' : Number(Number(v).toPrecision(d)));
const pct = (v, d = 2) => (v == null ? '—' : `${fmt(v * 100, d)} %`);
const STATUS = { queued: 'En cola', running: 'Entrenando', done: 'Entrenado', failed: 'Error', cancelled: 'Cancelado' };

/** Parity chart of the leave-one-out predictions with their 95 % intervals. */
export function ParityChart({ loo, unit }) {
  const data = (loo?.actual || []).map((a, i) => ({
    x: a, y: loo.predicted[i], err: [loo.predicted[i] - loo.lo95[i], loo.hi95[i] - loo.predicted[i]],
  }));
  if (!data.length) return null;
  const lo = Math.min(...data.map((d) => Math.min(d.x, d.y)));
  const hi = Math.max(...data.map((d) => Math.max(d.x, d.y)));
  return (
    <Box sx={{ height: 170 }} data-testid="learn-parity">
      <ResponsiveContainer>
        <ScatterChart margin={{ top: 5, right: 10, bottom: 18, left: 0 }}>
          <CartesianGrid stroke="#333" />
          <XAxis type="number" dataKey="x" domain={[lo, hi]} tick={{ fill: '#999', fontSize: 10 }} tickFormatter={(v) => fmt(v, 3)}
            label={{ value: `run ${unit || ''}`, position: 'insideBottom', offset: -8, fill: '#888', fontSize: 10 }} />
          <YAxis type="number" dataKey="y" domain={[lo, hi]} tick={{ fill: '#999', fontSize: 10 }} tickFormatter={(v) => fmt(v, 3)} />
          <Tooltip formatter={(v) => fmt(v)} contentStyle={{ background: '#222', border: '1px solid #444', fontSize: 11 }} />
          <ReferenceLine segment={[{ x: lo, y: lo }, { x: hi, y: hi }]} stroke="#666" strokeDasharray="4 4" />
          <Scatter data={data} fill="#4fc3f7">
            <ErrorBar dataKey="err" direction="y" stroke="#4fc3f7" strokeOpacity={0.5} />
          </Scatter>
        </ScatterChart>
      </ResponsiveContainer>
    </Box>
  );
}

function TrainForm({ graphId }) {
  const { setup, params, metrics, fields, busy, kernel } = useLearnStore();
  const { toggle, set, train, paramSets } = useLearnStore.getState();
  const sets = paramSets();
  const key = [...params].sort().join('|');
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 0.75 }}>
      <Typography sx={label}>Datos de entrenamiento (runs completos de las exploraciones)</Typography>
      {sets.length === 0 && (
        <Typography variant="caption" sx={{ color: '#ffb74d' }} data-testid="learn-no-sources">
          Aún no hay runs completos: lanza un DOE en «Exploración» con «Simulaciones completas».
        </Typography>
      )}
      {sets.map((s) => (
        <Chip key={s.key} size="small" variant={s.key === key ? 'filled' : 'outlined'} color="primary"
          label={`${s.parameters.map((p) => p.label || p.id.split(':').pop()).join(', ')} · ${s.n_full} runs`}
          onClick={() => set({ params: s.parameters.map((p) => p.id) })} sx={{ fontSize: 11, alignSelf: 'flex-start' }} />
      ))}
      <Typography sx={label}>Métricas</Typography>
      <Box sx={{ display: 'flex', flexWrap: 'wrap' }}>
        {(setup?.metrics || []).map((m) => (
          <label key={m.key} style={{ ...label, display: 'flex', alignItems: 'center', marginRight: 8 }}>
            <Checkbox size="small" sx={{ p: 0.25 }} checked={metrics.includes(m.key)}
              onChange={(e) => toggle('metrics', m.key, e.target.checked)} />{m.label}
          </label>
        ))}
      </Box>
      <Typography sx={label}>Campos (misma malla en todos los runs)</Typography>
      <Box sx={{ display: 'flex', flexWrap: 'wrap' }}>
        {(setup?.fields || []).map((f) => (
          <label key={f.key} style={{ ...label, display: 'flex', alignItems: 'center', marginRight: 8 }}>
            <Checkbox size="small" sx={{ p: 0.25 }} checked={fields.includes(f.key)}
              inputProps={{ 'aria-label': `campo ${f.label}` }}
              onChange={(e) => toggle('fields', f.key, e.target.checked)} />{f.label}
          </label>
        ))}
      </Box>
      <FormControl size="small">
        <InputLabel sx={{ color: '#888', fontSize: 12 }}>Núcleo</InputLabel>
        <Select value={kernel} label="Núcleo" onChange={(e) => set({ kernel: e.target.value })} sx={sel}>
          <MenuItem value="matern52" sx={{ fontSize: 12 }}>Matérn 5/2 (recomendado)</MenuItem>
          <MenuItem value="sqexp" sx={{ fontSize: 12 }}>Gaussiano</MenuItem>
        </Select>
      </FormControl>
      <Button variant="contained" size="small" startIcon={<PlayArrow />} data-testid="learn-train"
        disabled={busy || !params.length || (!metrics.length && !fields.length)} onClick={() => train(graphId)}>
        {busy ? 'Enviando…' : 'Entrenar sustituto'}
      </Button>
    </Box>
  );
}

function ModelView() {
  const { model, point, prediction, verification, busy } = useLearnStore();
  const { setValue, verify, fieldUrl } = useLearnStore.getState();
  const openPack = useResultsStore((s) => s.openPack);
  const setAppMode = useDesignStore((s) => s.setAppMode);
  const s = model?.summary || {};
  const ms = Object.entries(s.metrics || {});
  const [shown, setShown] = React.useState(null);
  const cur = shown && s.metrics?.[shown] ? shown : ms[0]?.[0];
  const ver = verification?.summary?.verification?.points?.[0];
  const actual = verification?.summary?.points?.[0]?.metrics;

  const openField = async () => {
    try {
      const r = await axios.get(fieldUrl(), { responseType: 'arraybuffer' });
      openPack(`learn:${model.model_id}`, parsePack(r.data), 'vm');
      setAppMode('results');
    } catch (e) { useLearnStore.setState({ error: e.message }); }
  };
  if (!model) return null;
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 0.75 }} data-testid="learn-model">
      <Typography sx={label}>
        Sustituto {model.model_id.slice(0, 8)} · {STATUS[model.status] || model.status} · {model.n_train} runs
        {s.wall_time_s != null ? ` · ${fmt(s.wall_time_s, 2)} s` : ''}
      </Typography>
      {['queued', 'running'].includes(model.status) && <LinearProgress variant={model.job?.progress ? 'determinate' : 'indeterminate'}
        value={model.job?.progress || 0} />}
      {model.status === 'failed' && <Alert severity="error" sx={{ fontSize: 12 }}>{model.error || model.job?.message}</Alert>}
      {(s.warnings || []).map((w) => <Alert key={w} severity="warning" sx={{ fontSize: 11, py: 0 }}>{w}</Alert>)}
      {model.status === 'done' && (
        <>
          <Table size="small" data-testid="learn-loo">
            <TableBody>
              <TableRow>
                <TableCell sx={{ ...cell, color: '#888' }}>Métrica</TableCell>
                <TableCell sx={{ ...cell, color: '#888' }}>Error LOO (rms / máx)</TableCell>
                <TableCell sx={{ ...cell, color: '#888' }}>Cobertura 95 %</TableCell>
              </TableRow>
              {ms.map(([k, i]) => (
                <TableRow key={k} hover onClick={() => setShown(k)} sx={{ cursor: 'pointer' }} selected={k === cur}>
                  <TableCell sx={cell}>{i.label}</TableCell>
                  <TableCell sx={cell}>{pct(i.loo.rms_rel)} / {pct(i.loo.max_rel)}</TableCell>
                  <TableCell sx={cell}>{pct(i.loo.coverage95, 3)}</TableCell>
                </TableRow>
              ))}
              {Object.entries(s.fields || {}).filter(([k]) => k !== 'coords').map(([k, f]) => (
                <TableRow key={k}>
                  <TableCell sx={cell}>Campo {f.label}</TableCell>
                  <TableCell sx={cell}>L2 {pct(f.loo.rel_l2_pooled ?? f.loo.rel_l2_mean)} · {f.modes} modos</TableCell>
                  <TableCell sx={cell}>máx {pct(f.loo.max_rel_max)}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
          {cur && <ParityChart loo={s.metrics[cur].loo_points} unit={s.metrics[cur].unit} />}
          {cur && (
            <Typography variant="caption" sx={{ color: '#888' }} data-testid="learn-relevance">
              Influencia en {s.metrics[cur].label}: {Object.entries(s.metrics[cur].relevance || {})
                .map(([id, v]) => `${model.parameters.find((p) => p.id === id)?.label || id.split(':').pop()} ${fmt(v * 100, 2)} %`)
                .join(' · ')}
            </Typography>
          )}
          <Typography sx={label}>Predicción</Typography>
          {model.parameters.map((p, k) => {
            const sc = p.display_scale || 1;
            const [lo, hi] = [s.domain?.lo?.[k] ?? p.range[0], s.domain?.hi?.[k] ?? p.range[1]];
            const span = hi - lo;
            return (
              <Box key={p.id} sx={{ px: 1 }}>
                <Typography sx={{ ...label, fontSize: 11 }}>
                  {p.label || p.id.split(':').pop()}: {fmt((point[p.id] ?? lo) * sc)} {p.unit || ''}
                </Typography>
                <Slider size="small" min={lo - 0.25 * span} max={hi + 0.25 * span} step={span / 200 || 1}
                  value={point[p.id] ?? lo} onChange={(_, v) => useLearnStore.setState((st) => ({ point: { ...st.point, [p.id]: v } }))}
                  onChangeCommitted={(_, v) => setValue(p.id, v)} aria-label={p.label || p.id}
                  marks={[{ value: lo }, { value: hi }]} />
              </Box>
            );
          })}
          {prediction && !prediction.in_domain && (
            <Alert severity="warning" sx={{ fontSize: 11, py: 0 }} data-testid="learn-extrapolation">
              Fuera del dominio de entrenamiento (por {pct(prediction.outside_by, 2)} del rango): extrapolación, verifica
              con un run completo.
            </Alert>
          )}
          {prediction && (
            <Table size="small" data-testid="learn-prediction">
              <TableBody>
                {Object.entries(prediction.metrics).map(([k, v]) => (
                  <TableRow key={k}>
                    <TableCell sx={cell}>{s.metrics[k]?.label}</TableCell>
                    <TableCell sx={cell}>{fmt(v.mean)} ± {fmt(1.96 * v.std, 2)} {s.metrics[k]?.unit}</TableCell>
                    <TableCell sx={{ ...cell, color: '#888' }}>[{fmt(v.lo95)}, {fmt(v.hi95)}]</TableCell>
                    {actual && <TableCell sx={cell}>run {fmt(actual[k])}{ver?.within95?.[k] === false ? ' ⚠' : ''}</TableCell>}
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
          <Box sx={{ display: 'flex', gap: 1 }}>
            <Button size="small" variant="outlined" startIcon={<FactCheck />} disabled={busy || !prediction}
              onClick={verify} data-testid="learn-verify">Verificar con run completo</Button>
            {Object.keys(s.fields || {}).some((k) => k !== 'coords') && (
              <Button size="small" variant="outlined" startIcon={<ViewInAr />} onClick={openField}>Campo predicho</Button>
            )}
          </Box>
          {verification && !ver && (
            <Typography variant="caption" sx={{ color: '#888' }}>Run de verificación: {verification.status}…</Typography>
          )}
          {ver && (
            <Typography variant="caption" sx={{ color: '#aaa' }} data-testid="learn-verified">
              Verificado: {Object.entries(ver.rel_error || {}).map(([k, e]) => `${s.metrics[k]?.label} ${e == null ? '—'
                : `${e >= 0 ? '+' : ''}${fmt(e * 100, 2)} %`}${ver.within95?.[k] ? '' : ' (fuera del 95 %)'}`).join(' · ')}
            </Typography>
          )}
        </>
      )}
    </Box>
  );
}

export default function LearnPanel({ graphId }) {
  const { setup, error, model } = useLearnStore();
  const { loadSetup, reset, openModel } = useLearnStore.getState();
  useEffect(() => { reset(); loadSetup(graphId); }, [graphId]);   // eslint-disable-line react-hooks/exhaustive-deps
  const models = useMemo(() => setup?.models || [], [setup]);
  if (!graphId) return <Typography sx={label}>Abre un estudio.</Typography>;
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1.25 }} data-testid="learn-panel">
      <Typography variant="caption" sx={{ color: '#888' }}>
        Sustitutos aprendidos del historial de runs: kriging por métrica (con intervalo de confianza y error
        declarado por validación cruzada) y POD + kriging por campo — sirve también para física no lineal. Fuera del
        dominio de entrenamiento avisa; una predicción no sustituye al run sin verificarla.
      </Typography>
      {error && <Alert severity="error" sx={{ fontSize: 12 }} onClose={() => useLearnStore.setState({ error: null })}>{error}</Alert>}
      <TrainForm graphId={graphId} />
      {models.length > 0 && (
        <Box sx={{ display: 'flex', gap: 0.5, flexWrap: 'wrap' }}>
          {models.slice(0, 12).map((m) => (
            <Chip key={m.model_id} size="small" variant={model?.model_id === m.model_id ? 'filled' : 'outlined'}
              color={m.status === 'done' ? 'success' : m.status === 'failed' ? 'error' : 'default'}
              label={`${m.model_id.slice(0, 6)} · ${m.n_train} runs`} onClick={() => openModel(m.model_id)} sx={{ fontSize: 10 }} />
          ))}
        </Box>
      )}
      <ModelView />
    </Box>
  );
}
