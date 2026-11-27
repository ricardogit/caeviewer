/**
 * ExplorePanel — FASE 11.3: design exploration over the study's own parameters (any numeric node property and the
 * GEOMETRY morphs). DOE (factorial / LHS / Sobol) with sensitivities, sizing / shape optimization (SLSQP / COBYLA)
 * and Pareto fronts (NSGA-II), evaluated with full runs, a ROM of the study or a DOE surrogate (then verified with
 * full runs). The optimum — or any evaluated point — becomes a new version of the study.
 */
import React, { useEffect, useMemo, useState } from 'react';
import {
  Box, Typography, Checkbox, TextField, Button, LinearProgress, Alert, Chip, Select, MenuItem, FormControl,
  InputLabel, ToggleButtonGroup, ToggleButton, IconButton, Table, TableBody, TableRow, TableCell, TableHead,
  Tooltip as MuiTooltip,
} from '@mui/material';
import { Add, Close, PlayArrow, CallSplit, ViewInAr } from '@mui/icons-material';
import {
  ScatterChart, Scatter, XAxis, YAxis, Tooltip, ResponsiveContainer, CartesianGrid, ZAxis,
} from 'recharts';
import useExploreStore from '../../stores/exploreStore';
import useDesignStore from '../../stores/designStore';
import useResultsStore from '../../stores/resultsStore';
import { useWorkflow } from '../Workspace/WorkflowGate';

const label = { color: '#bbb', fontSize: 12 };
const tf = { inputProps: { style: { color: '#fff', fontSize: 12 } }, InputLabelProps: { style: { color: '#888' } } };
const sel = { color: '#fff', fontSize: 12 };
const fmt = (v, d = 4) => (v == null || !Number.isFinite(Number(v)) ? '—' : Number(Number(v).toPrecision(d)));
const OPS = { le: '≤', ge: '≥' };
const STATUS = { queued: 'En cola', running: 'Calculando', done: 'Terminada', failed: 'Error', cancelled: 'Cancelada' };
const ROLE = { doe: 'DOE', search: 'búsqueda', verify: 'run completo', initial: 'inicial' };

function MetricSelect({ metrics, value, onChange, labelText = 'Resultado' }) {
  return (
    <FormControl size="small" sx={{ minWidth: 150, flex: 1 }}>
      <InputLabel sx={{ color: '#888', fontSize: 12 }}>{labelText}</InputLabel>
      <Select value={metrics.some((m) => m.key === value) ? value : ''} label={labelText} onChange={(e) => onChange(e.target.value)} sx={sel}>
        {metrics.map((m) => <MenuItem key={m.key} value={m.key} sx={{ fontSize: 12 }}>{m.label}{m.unit ? ` [${m.unit}]` : ''}</MenuItem>)}
      </Select>
    </FormControl>
  );
}

function ParamPicker({ params, chosen, toggleParam, setRange, factorial, disabled }) {
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 0.5, maxHeight: 260, overflowY: 'auto' }}
      data-testid="explore-params">
      {params.map((p) => {
        const on = p.id in chosen;
        const sc = p.display_scale || 1;
        return (
          <Box key={p.id}>
            <Box sx={{ display: 'flex', alignItems: 'center' }}>
              <Checkbox size="small" checked={on} disabled={disabled} sx={{ p: 0.5 }}
                inputProps={{ 'aria-label': `${p.node_label} ${p.label}` }}
                onChange={(e) => toggleParam(p, e.target.checked)} />
              <span style={label}>
                <span style={{ color: '#80cbc4' }}>{p.node_label}</span> · {p.label}
                <span style={{ color: '#777' }}> ({fmt(p.nominal * sc)} {p.display_unit})</span>
              </span>
            </Box>
            {on && (
              <Box sx={{ display: 'flex', gap: 1, pl: 4, pb: 0.5 }}>
                {[0, 1].map((i) => (
                  <TextField key={i} size="small" type="number" label={`${i ? 'Máx' : 'Mín'}${p.display_unit ? ` [${p.display_unit}]` : ''}`}
                    value={Number((chosen[p.id].range[i] * sc).toPrecision(6))} disabled={disabled}
                    onChange={(e) => setRange(p.id, i, Number(e.target.value) / sc)} {...tf} />
                ))}
                {factorial && <Typography sx={{ ...label, alignSelf: 'center' }}>niveles del factorial</Typography>}
              </Box>
            )}
          </Box>
        );
      })}
    </Box>
  );
}

function Sensitivity({ sens, params, metrics }) {
  const keys = Object.keys(sens || {});
  const [metric, setMetric] = useState(keys[0]);
  const m = sens?.[metric] || sens?.[keys[0]];
  if (!m) return null;
  const lab = Object.fromEntries(params.map((p) => [p.id, p.label]));
  const sob = m.sobol;
  return (
    <Box data-testid="explore-sensitivity">
      <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, mb: 0.5 }}>
        <Typography sx={label}>Sensibilidad de</Typography>
        <MetricSelect metrics={metrics.filter((x) => keys.includes(x.key))} value={metric || keys[0]} onChange={setMetric} labelText="" />
      </Box>
      {Object.keys(m.spearman).map((id) => {
        const st = sob ? Math.max(0, Math.min(1, sob.ST[id])) : m.share[id];
        return (
          <Box key={id} sx={{ display: 'flex', alignItems: 'center', gap: 1, fontSize: 11 }}>
            <Box sx={{ width: 110, color: '#bbb', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{lab[id] || id}</Box>
            <Box sx={{ flex: 1, bgcolor: '#222', height: 8, borderRadius: 1 }}>
              <Box sx={{ width: `${100 * st}%`, bgcolor: m.spearman[id] >= 0 ? '#ef9a9a' : '#90caf9', height: 8, borderRadius: 1 }} />
            </Box>
            <Box sx={{ width: 150, color: '#999' }}>
              {sob ? `S1 ${fmt(sob.S1[id], 2)} · ST ${fmt(sob.ST[id], 2)}` : `ρ ${fmt(m.spearman[id], 2)}`}
            </Box>
          </Box>
        );
      })}
      <Typography variant="caption" sx={{ color: '#777' }}>
        {sob ? `Índices de Sobol sobre el sustituto (error LOO ${fmt(sob.surrogate_loo.rms_rel * 100, 2)} %); ` : ''}
        rojo = crece con el parámetro, azul = decrece{m.r2_linear != null ? `; R² lineal ${fmt(m.r2_linear, 3)}` : ''}.
      </Typography>
    </Box>
  );
}

function Chart({ s, params, metrics }) {
  const pareto = s.method === 'pareto' || (s.pareto && s.objectives.length >= 2);
  const objs = s.objectives || [];
  const [xKey, setX] = useState(pareto && objs[0] ? `m:${objs[0].metric}` : `p:${params[0]?.id}`);
  const [yKey, setY] = useState(pareto && objs[1] ? `m:${objs[1].metric}` : `m:${objs[0]?.metric || 'max_u_mm'}`);
  const val = (p, k) => (k.startsWith('p:') ? p.values[k.slice(2)] : p.metrics?.[k.slice(2)]);
  const front = new Set(s.pareto || []);
  const ok = (s.points || []).filter((p) => p.status === 'ok');
  const groups = [
    ['Factibles', ok.filter((p) => p.feasible && p.role !== 'verify' && !front.has(p.i) && p.i !== s.optimum), '#90a4ae'],
    ['No factibles', ok.filter((p) => !p.feasible && p.role !== 'verify'), '#5d4037'],
    ['Frente de Pareto', ok.filter((p) => front.has(p.i)), '#ffb74d'],
    ['Óptimo', ok.filter((p) => p.i === s.optimum), '#ef5350'],
    ['Run completo (verificación)', ok.filter((p) => p.role === 'verify'), '#81c784'],
  ].filter((g) => g[1].length);
  const opts = [...params.map((p) => ({ k: `p:${p.id}`, l: p.label })), ...metrics.map((m) => ({ k: `m:${m.key}`, l: m.label }))];
  const axis = (k, v, set) => (
    <FormControl size="small" sx={{ flex: 1 }}>
      <Select value={v} onChange={(e) => set(e.target.value)} sx={sel}>
        {opts.map((o) => <MenuItem key={o.k} value={o.k} sx={{ fontSize: 12 }}>{o.l}</MenuItem>)}
      </Select>
    </FormControl>
  );
  return (
    <Box>
      <Box sx={{ display: 'flex', gap: 1, mb: 0.5 }}>{axis('x', xKey, setX)}{axis('y', yKey, setY)}</Box>
      <ResponsiveContainer width="100%" height={200}>
        <ScatterChart margin={{ top: 6, right: 8, bottom: 6, left: 0 }}>
          <CartesianGrid stroke="#333" />
          <XAxis type="number" dataKey="x" domain={['auto', 'auto']} tick={{ fill: '#999', fontSize: 10 }} tickFormatter={(v) => fmt(v, 3)} />
          <YAxis type="number" dataKey="y" domain={['auto', 'auto']} tick={{ fill: '#999', fontSize: 10 }} width={44} tickFormatter={(v) => fmt(v, 3)} />
          <ZAxis range={[18, 18]} />
          <Tooltip contentStyle={{ background: '#222', border: '1px solid #444', fontSize: 11 }} formatter={(v) => fmt(v, 5)} />
          {groups.map(([name, pts, color]) => (
            <Scatter key={name} name={name} fill={color} isAnimationActive={false}
              data={pts.map((p) => ({ x: val(p, xKey), y: val(p, yKey), i: p.i })).filter((d) => d.x != null && d.y != null)} />
          ))}
        </ScatterChart>
      </ResponsiveContainer>
      <Box sx={{ display: 'flex', gap: 1, flexWrap: 'wrap' }}>
        {groups.map(([name, pts, color]) => (
          <Typography key={name} sx={{ fontSize: 10, color }}>● {name} ({pts.length})</Typography>
        ))}
      </Box>
    </Box>
  );
}

function PointCard({ title, p, params, metrics, onPromote, onOpen, promoted }) {
  if (!p) return null;
  return (
    <Box sx={{ border: '1px solid #444', borderRadius: 1, p: 1 }} data-testid="explore-optimum">
      <Typography sx={{ ...label, color: '#ef9a9a', fontWeight: 600 }}>{title}</Typography>
      <Table size="small" sx={{ '& td': { color: '#ccc', borderColor: '#333', fontSize: 11, py: 0.2, px: 0.5 } }}>
        <TableBody>
          {params.map((q) => (
            <TableRow key={q.id}><TableCell>{q.label}</TableCell>
              <TableCell><b>{fmt(p.values[q.id] * (q.display_scale || 1), 6)}</b> {q.display_unit}</TableCell></TableRow>
          ))}
          {metrics.filter((m) => p.metrics?.[m.key] != null && m.key !== 'wall_time_s').map((m) => (
            <TableRow key={m.key}><TableCell>{m.label}</TableCell>
              <TableCell>{fmt(p.metrics[m.key], 5)} {m.unit}
                {p.predicted?.[m.key] != null && <span style={{ color: '#888' }}> (modelo {fmt(p.predicted[m.key], 5)})</span>}
              </TableCell></TableRow>
          ))}
        </TableBody>
      </Table>
      <Box sx={{ display: 'flex', gap: 1, mt: 0.5, flexWrap: 'wrap' }}>
        <Button size="small" variant="contained" startIcon={<CallSplit />} onClick={() => onPromote(p.i)}>
          Guardar como nueva versión
        </Button>
        {p.run_id && <Button size="small" variant="outlined" startIcon={<ViewInAr />} onClick={() => onOpen(p.run_id)}>Ver en Resultados</Button>}
      </Box>
      {promoted && <Typography variant="caption" sx={{ color: '#81c784' }}>Guardado como versión {promoted.version}.</Typography>}
    </Box>
  );
}

export function ExploreResults({ active, onPromote, onOpenRun }) {
  const s = active?.summary || {};
  const params = s.parameters || active?.config?.parameters || [];
  const metrics = Object.entries(s.metrics || {}).map(([key, v]) => ({ key, ...v }));
  const running = ['queued', 'running'].includes(active?.status);
  const pts = s.points || [];
  const best = s.optimum_verified ?? s.optimum;
  const promotedOf = (i) => (s.promoted || []).filter((x) => x.point === i).slice(-1)[0];
  const ver = s.verification?.points || [];
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1 }} data-testid="explore-results">
      <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, flexWrap: 'wrap' }}>
        <Chip size="small" label={STATUS[active.status] || active.status}
          color={active.status === 'done' ? 'success' : active.status === 'failed' ? 'error' : 'warning'} />
        <Typography sx={label}>
          {active.kind === 'doe' ? `DOE ${active.method}` : active.method === 'pareto' ? 'Pareto (NSGA-II)' : `Optimización (${active.method})`}
          {' · '}{s.n_points ?? 0} puntos · {s.n_solved ?? 0} runs nuevos{s.n_cached ? ` · ${s.n_cached} reutilizados` : ''}
          {s.n_model_evals ? ` · ${s.n_model_evals} evaluaciones del ${s.evaluator === 'rom' ? 'ROM' : 'sustituto'}` : ''}
        </Typography>
      </Box>
      {running && <LinearProgress variant={active.job?.progress ? 'determinate' : 'indeterminate'} value={active.job?.progress || 0} />}
      {running && active.job?.message && <Typography variant="caption" sx={{ color: '#888' }}>{active.job.message}</Typography>}
      {active.error && <Alert severity="error" sx={{ fontSize: 12 }}>{active.error}</Alert>}
      {(s.warnings || []).map((w) => <Alert key={w} severity="warning" sx={{ fontSize: 11, py: 0 }}>{w}</Alert>)}
      {(s.n_failed > 0 || s.n_invalid > 0) && (
        <Typography variant="caption" sx={{ color: '#ffb74d' }}>
          {s.n_failed} puntos fallaron en el solver, {s.n_invalid} no eran válidos para el estudio (esquema / compatibilidad).
        </Typography>
      )}
      {pts.length > 0 && <Chart s={s} params={params} metrics={metrics} />}
      {s.sensitivity && <Sensitivity sens={s.sensitivity} params={params} metrics={metrics} />}
      {best != null && pts[best] && (
        <PointCard title={s.optimum_verified != null ? 'Óptimo (verificado con run completo)' : 'Óptimo'} p={pts[best]}
          params={params} metrics={metrics} onPromote={onPromote} onOpen={onOpenRun} promoted={promotedOf(best)} />
      )}
      {ver.length > 1 && (
        <Box>
          <Typography sx={label}>Verificación del frente con runs completos (error del modelo)</Typography>
          <Table size="small" sx={{ '& td, & th': { color: '#ccc', borderColor: '#333', fontSize: 11, py: 0.2, px: 0.5 } }}>
            <TableHead><TableRow><TableCell>Punto</TableCell>
              {s.objectives.map((o) => <TableCell key={o.metric}>{s.metrics[o.metric]?.label}</TableCell>)}<TableCell /></TableRow></TableHead>
            <TableBody>
              {ver.map((v) => (
                <TableRow key={v.point} data-testid="explore-verify-row">
                  <TableCell>{v.point}</TableCell>
                  {s.objectives.map((o) => (
                    <TableCell key={o.metric}>{fmt(pts[v.point]?.metrics?.[o.metric], 4)}
                      <span style={{ color: '#888' }}> ({fmt((v.rel_error[o.metric] || 0) * 100, 2)} %)</span></TableCell>
                  ))}
                  <TableCell>
                    <MuiTooltip title="Guardar como nueva versión"><IconButton size="small" onClick={() => onPromote(v.point)}><CallSplit sx={{ fontSize: 14, color: '#90caf9' }} /></IconButton></MuiTooltip>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </Box>
      )}
      {s.surrogate && (
        <Typography variant="caption" sx={{ color: '#777' }}>
          {s.surrogate.model_id ? `Sustituto aprendido ${s.surrogate.model_id.slice(0, 8)}`
            : `Sustituto del DOE ${(s.surrogate.doe_id || '').slice(0, 8)}`}: error LOO {Object.entries(s.surrogate.loo || {})
            .filter(([k]) => s.objectives.some((o) => o.metric === k) || s.constraints.some((c) => c.metric === k))
            .map(([k, v]) => `${s.metrics[k]?.label} ${fmt(v.rms_rel * 100, 2)} %`).join(' · ')}
        </Typography>
      )}
      {s.ego && (
        <Typography variant="caption" sx={{ color: '#777' }} data-testid="explore-ego">
          EGO: {s.ego.n_initial} runs iniciales + {Math.max(0, (s.ego.n_evals || 0) - (s.ego.n_initial || 0))} elegidos por
          la mejora esperada · parada: {s.ego.stopped}
        </Typography>
      )}
      {active.status === 'done' && pts.length > 0 && (
        <Typography variant="caption" sx={{ color: '#777' }}>
          {pts.filter((p) => p.feasible).length} puntos factibles de {pts.filter((p) => p.status === 'ok').length} ·
          {' '}{fmt(s.wall_time_s, 3)} s · roles: {Object.entries(pts.reduce((a, p) => ({ ...a, [p.role]: (a[p.role] || 0) + 1 }), {}))
            .map(([r, n]) => `${ROLE[r] || r} ${n}`).join(', ')}
        </Typography>
      )}
    </Box>
  );
}

export default function ExplorePanel({ graphId }) {
  const wf = useWorkflow('run');
  const {
    setup, chosen, objectives, constraints, form, explorations, active, error, launching,
    loadSetup, toggleParam, setRange, setForm, setObjective, addObjective, removeObjective, setConstraint,
    addConstraint, removeConstraint, list, launch, open, close, promote,
  } = useExploreStore();
  const setAppMode = useDesignStore((st) => st.setAppMode);
  const loadGraph = useDesignStore((st) => st.loadGraph);
  const openRun = useResultsStore((st) => st.open);

  useEffect(() => {
    if (!graphId) return;
    loadSetup(graphId).catch((e) => useExploreStore.setState({ error: e.response?.data?.error || e.message }));
    list(graphId).catch(() => {});
    return () => close();
  }, [graphId, loadSetup, list, close]);

  const metrics = setup?.metrics || [];
  const nChosen = Object.keys(chosen).length;
  const isOpt = form.kind === 'optimize';
  const pareto = isOpt && form.optMethod === 'pareto';
  const shownObjectives = isOpt ? (pareto ? objectives : objectives.slice(0, 1)) : objectives;
  const doesOk = useMemo(() => (setup?.does || []).filter((d) => d.parameters.length === nChosen
    && d.parameters.every((id) => id in chosen)), [setup, chosen, nChosen]);
  const ego = isOpt && form.optMethod === 'ego';
  const modelsOk = useMemo(() => (setup?.models || []).filter((m) => m.parameters.length === nChosen
    && m.parameters.every((id) => id in chosen)), [setup, chosen, nChosen]);
  const canLaunch = nChosen > 0 && wf.ok && !launching && (!isOpt || shownObjectives.length > 0)
    && (form.evaluator !== 'rom' || form.romId) && (form.evaluator !== 'surrogate' || form.doeId)
    && (form.evaluator !== 'kriging' || form.modelId) && (!ego || form.evaluator === 'full')
    && (!pareto || objectives.length >= 2);

  const onPromote = async (i) => {
    const r = await promote(active.run_id, i);
    if (r && window.confirm?.(`Versión ${r.version} creada. ¿Abrirla ahora?`)) loadGraph(r.graph_id);
  };
  const onOpenRun = (rid) => { openRun(rid); setAppMode('results'); };

  if (!graphId) return <Typography sx={label}>Abre un estudio.</Typography>;
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1.25 }} data-testid="explore-panel">
      <Typography variant="caption" sx={{ color: '#888' }}>
        Exploración de diseño: elige parámetros del grafo (material, dimensiones, cargas, morphs, uniones…) y sus
        rangos. DOE para ver qué influye; optimización con restricciones o frente de Pareto. Cada punto con run
        completo queda trazado; el óptimo se guarda como nueva versión del estudio.
      </Typography>
      {error && <Alert severity="error" sx={{ fontSize: 12 }} onClose={() => useExploreStore.setState({ error: null })}>{error}</Alert>}

      <ToggleButtonGroup value={form.kind} exclusive size="small" fullWidth onChange={(_, v) => v && setForm('kind', v)}
        sx={{ '& .MuiToggleButton-root': { fontSize: 11, textTransform: 'none', py: 0.25 } }}>
        <ToggleButton value="doe">DOE / sensibilidad</ToggleButton>
        <ToggleButton value="optimize">Optimización</ToggleButton>
      </ToggleButtonGroup>

      <Typography sx={label}>Parámetros ({nChosen})</Typography>
      {setup && setup.parameters.length === 0 && (
        <Typography variant="caption" sx={{ color: '#ffb74d' }}>El estudio no tiene propiedades numéricas con valor.</Typography>
      )}
      {setup && <ParamPicker params={setup.parameters} chosen={chosen} toggleParam={toggleParam} setRange={setRange}
        factorial={form.kind === 'doe' && form.doeMethod === 'factorial'} disabled={launching} />}

      {form.kind === 'doe' ? (
        <Box sx={{ display: 'flex', gap: 1 }}>
          <FormControl size="small" sx={{ flex: 1 }}>
            <InputLabel sx={{ color: '#888', fontSize: 12 }}>Diseño</InputLabel>
            <Select value={form.doeMethod} label="Diseño" onChange={(e) => setForm('doeMethod', e.target.value)} sx={sel}>
              <MenuItem value="lhs" sx={{ fontSize: 12 }}>Hipercubo latino (LHS)</MenuItem>
              <MenuItem value="sobol" sx={{ fontSize: 12 }}>Secuencia de Sobol</MenuItem>
              <MenuItem value="factorial" sx={{ fontSize: 12 }}>Factorial completo</MenuItem>
            </Select>
          </FormControl>
          {form.doeMethod === 'factorial'
            ? <TextField size="small" type="number" label="Niveles" value={form.levels} sx={{ width: 90 }}
              onChange={(e) => setForm('levels', Number(e.target.value))} {...tf} />
            : <TextField size="small" type="number" label="Puntos" value={form.nSamples} sx={{ width: 90 }}
              onChange={(e) => setForm('nSamples', Number(e.target.value))} {...tf} />}
        </Box>
      ) : (
        <Box sx={{ display: 'flex', gap: 1, flexWrap: 'wrap' }}>
          <FormControl size="small" sx={{ flex: 1, minWidth: 140 }}>
            <InputLabel sx={{ color: '#888', fontSize: 12 }}>Tipo</InputLabel>
            <Select value={form.optMethod} label="Tipo" onChange={(e) => setForm('optMethod', e.target.value)} sx={sel}>
              <MenuItem value="sizing" sx={{ fontSize: 12 }}>Dimensionado</MenuItem>
              <MenuItem value="shape" sx={{ fontSize: 12 }}>Forma (morph / dimensiones)</MenuItem>
              <MenuItem value="pareto" sx={{ fontSize: 12 }}>Frente de Pareto (NSGA-II)</MenuItem>
              <MenuItem value="ego" sx={{ fontSize: 12 }}>Global con kriging (EGO)</MenuItem>
            </Select>
          </FormControl>
          {ego ? (
            <>
              <TextField size="small" type="number" label="Iniciales" value={form.nInitial} sx={{ width: 90 }}
                onChange={(e) => setForm('nInitial', Number(e.target.value))} {...tf} />
              <TextField size="small" type="number" label="Runs máx." value={form.maxEvals} sx={{ width: 90 }}
                onChange={(e) => setForm('maxEvals', Number(e.target.value))} {...tf} />
            </>
          ) : pareto ? (
            <>
              <TextField size="small" type="number" label="Población" value={form.population} sx={{ width: 90 }}
                onChange={(e) => setForm('population', Number(e.target.value))} {...tf} />
              <TextField size="small" type="number" label="Generaciones" value={form.generations} sx={{ width: 100 }}
                onChange={(e) => setForm('generations', Number(e.target.value))} {...tf} />
            </>
          ) : (
            <FormControl size="small" sx={{ width: 120 }}>
              <InputLabel sx={{ color: '#888', fontSize: 12 }}>Algoritmo</InputLabel>
              <Select value={form.algorithm} label="Algoritmo" onChange={(e) => setForm('algorithm', e.target.value)} sx={sel}>
                <MenuItem value="slsqp" sx={{ fontSize: 12 }}>SLSQP</MenuItem>
                <MenuItem value="cobyla" sx={{ fontSize: 12 }}>COBYLA</MenuItem>
              </Select>
            </FormControl>
          )}
        </Box>
      )}

      {(isOpt || objectives.length > 0) && (
        <>
          <Typography sx={label}>{isOpt ? 'Objetivo' + (pareto ? 's' : '') : 'Objetivos (opcional: mejor punto del DOE)'}</Typography>
          {shownObjectives.map((o, i) => (
            <Box key={i} sx={{ display: 'flex', gap: 1, alignItems: 'center' }} data-testid="explore-objective">
              <FormControl size="small" sx={{ width: 110 }}>
                <Select value={o.sense} onChange={(e) => setObjective(i, { sense: e.target.value })} sx={sel}>
                  <MenuItem value="min" sx={{ fontSize: 12 }}>Minimizar</MenuItem>
                  <MenuItem value="max" sx={{ fontSize: 12 }}>Maximizar</MenuItem>
                </Select>
              </FormControl>
              <MetricSelect metrics={metrics} value={o.metric} onChange={(v) => setObjective(i, { metric: v })} />
              {(pareto || !isOpt) && <IconButton size="small" onClick={() => removeObjective(i)}><Close sx={{ fontSize: 14, color: '#888' }} /></IconButton>}
            </Box>
          ))}
          {(pareto || !isOpt) && <Button size="small" startIcon={<Add />} onClick={addObjective} sx={{ alignSelf: 'flex-start' }}>Objetivo</Button>}
        </>
      )}

      <Typography sx={label}>Restricciones {setup?.suggested_constraints?.length ? '(de los objetivos del nodo RESULT)' : ''}</Typography>
      {constraints.map((c, i) => (
        <Box key={i} sx={{ display: 'flex', gap: 1, alignItems: 'center' }} data-testid="explore-constraint">
          <MetricSelect metrics={metrics} value={c.metric} onChange={(v) => setConstraint(i, { metric: v })} />
          <FormControl size="small" sx={{ width: 60 }}>
            <Select value={c.op} onChange={(e) => setConstraint(i, { op: e.target.value })} sx={sel}>
              {Object.entries(OPS).map(([k, v]) => <MenuItem key={k} value={k} sx={{ fontSize: 12 }}>{v}</MenuItem>)}
            </Select>
          </FormControl>
          <TextField size="small" type="number" value={c.value} sx={{ width: 90 }}
            onChange={(e) => setConstraint(i, { value: e.target.value })} {...tf}
            inputProps={{ ...tf.inputProps, 'aria-label': `límite ${c.metric}` }} />
          <IconButton size="small" onClick={() => removeConstraint(i)}><Close sx={{ fontSize: 14, color: '#888' }} /></IconButton>
        </Box>
      ))}
      <Button size="small" startIcon={<Add />} onClick={addConstraint} sx={{ alignSelf: 'flex-start' }}>Restricción</Button>

      <Box sx={{ display: 'flex', gap: 1 }}>
        <FormControl size="small" sx={{ flex: 1 }}>
          <InputLabel sx={{ color: '#888', fontSize: 12 }}>Evaluar con</InputLabel>
          <Select value={form.evaluator} label="Evaluar con" onChange={(e) => setForm('evaluator', e.target.value)} sx={sel}>
            <MenuItem value="full" sx={{ fontSize: 12 }}>Simulaciones completas</MenuItem>
            <MenuItem value="rom" sx={{ fontSize: 12 }} disabled={!setup?.roms?.length}>ROM del estudio</MenuItem>
            {isOpt && <MenuItem value="surrogate" sx={{ fontSize: 12 }} disabled={!doesOk.length}>Sustituto de un DOE</MenuItem>}
            <MenuItem value="kriging" sx={{ fontSize: 12 }} disabled={!modelsOk.length}>Sustituto aprendido (kriging)</MenuItem>
          </Select>
        </FormControl>
        {form.evaluator === 'kriging' && (
          <FormControl size="small" sx={{ flex: 1 }}>
            <InputLabel sx={{ color: '#888', fontSize: 12 }}>Modelo</InputLabel>
            <Select value={form.modelId} label="Modelo" onChange={(e) => setForm('modelId', e.target.value)} sx={sel}>
              {modelsOk.map((m) => <MenuItem key={m.model_id} value={m.model_id} sx={{ fontSize: 12 }}>
                {m.model_id.slice(0, 8)} · {m.n_train} runs</MenuItem>)}
            </Select>
          </FormControl>
        )}
        {form.evaluator === 'rom' && (
          <FormControl size="small" sx={{ flex: 1 }}>
            <InputLabel sx={{ color: '#888', fontSize: 12 }}>ROM</InputLabel>
            <Select value={form.romId} label="ROM" onChange={(e) => setForm('romId', e.target.value)} sx={sel}>
              {(setup?.roms || []).map((r) => <MenuItem key={r.rom_id} value={r.rom_id} sx={{ fontSize: 12 }}>
                {r.rom_id.slice(0, 8)} · {Object.keys(r.parameter_space || {}).join(', ')}</MenuItem>)}
            </Select>
          </FormControl>
        )}
        {form.evaluator === 'surrogate' && (
          <FormControl size="small" sx={{ flex: 1 }}>
            <InputLabel sx={{ color: '#888', fontSize: 12 }}>DOE</InputLabel>
            <Select value={form.doeId} label="DOE" onChange={(e) => setForm('doeId', e.target.value)} sx={sel}>
              {doesOk.map((d) => <MenuItem key={d.run_id} value={d.run_id} sx={{ fontSize: 12 }}>
                {d.run_id.slice(0, 8)} · {d.n_points} puntos</MenuItem>)}
            </Select>
          </FormControl>
        )}
      </Box>
      {ego && form.evaluator !== 'full' && (
        <Typography variant="caption" sx={{ color: '#ffb74d' }}>EGO calcula con runs completos (su kriging decide dónde).</Typography>
      )}
      {form.evaluator !== 'full' && isOpt && (
        <Typography variant="caption" sx={{ color: '#777' }}>
          El óptimo{pareto ? ` y hasta ${form.verifyPoints} puntos del frente` : ''} se verifican después con runs completos.
        </Typography>
      )}

      <Button variant="contained" size="small" startIcon={<PlayArrow />} disabled={!canLaunch} onClick={() => launch(graphId)}
        data-testid="explore-launch">
        {launching ? 'Enviando…' : form.kind === 'doe' ? 'Lanzar DOE' : 'Optimizar'}
      </Button>

      {explorations.length > 0 && (
        <Box sx={{ display: 'flex', gap: 0.5, flexWrap: 'wrap' }}>
          {explorations.slice(0, 12).map((x) => (
            <Chip key={x.run_id} size="small" variant={active?.run_id === x.run_id ? 'filled' : 'outlined'}
              color={x.status === 'done' ? 'success' : x.status === 'failed' ? 'error' : 'default'}
              label={`${x.kind === 'doe' ? 'DOE' : x.method} · ${x.n_points ?? 0} pt`}
              onClick={() => open(x.run_id, graphId)} sx={{ fontSize: 10 }} />
          ))}
        </Box>
      )}
      {active && <ExploreResults active={active} onPromote={onPromote} onOpenRun={onOpenRun} />}
    </Box>
  );
}
