/**
 * EnvScenarioPanel — FASE 10.7 for shallow-water studies: outfall scenario ROM (build, validation, explorer with
 * sliders → Results viewer) and the Monte Carlo probability of exceeding the threshold (map + points).
 * API /api/design/env (env_routes.py).
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import axios from 'axios';
import {
  Box, Typography, TextField, Button, Select, MenuItem, Switch, FormControlLabel, Slider, Alert, Chip,
  CircularProgress, IconButton, Divider, Tooltip,
} from '@mui/material';
import { Add, Delete, Map as MapIcon, PlayArrow } from '@mui/icons-material';
import useResultsStore from '../../stores/resultsStore';
import useDesignStore from '../../stores/designStore';
import { parsePack } from '../../utils/romPack';
import { fmt } from '../Results/resultsField';

const API = '/api/design/env';
const txt = { style: { color: '#fff', fontSize: 12 } };
const lbl = { style: { color: '#888', fontSize: 12 } };
const pct = (v) => (v == null ? '—' : `${fmt(100 * v)} %`);

function Num({ label, value, onChange, width = 90, ...rest }) {
  return (
    <TextField size="small" type="number" label={label} value={value ?? ''} sx={{ width }}
      onChange={(e) => onChange(e.target.value === '' ? null : Number(e.target.value))}
      inputProps={txt} InputLabelProps={lbl} {...rest} />
  );
}

/** Build settings: species, T90 / D ranges, candidate positions, wind scenarios. */
function BuildForm({ setup, onBuilt }) {
  const d = setup.defaults || {};
  const [species, setSpecies] = useState(d.species || '');
  const [t90, setT90] = useState(d.t90_h || null);
  const [nT90, setNT90] = useState(d.n_t90 || 3);
  const [dRange, setDRange] = useState(null);
  const [cand, setCand] = useState({});
  const [winds, setWinds] = useState([]);
  const [validate, setValidate] = useState(true);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(null);
  const sp = setup.species.find((s) => s.name === species);
  const nPos = setup.outfalls.reduce((a, o) => a + 1 + (cand[o.label] || []).length, 0);
  const nTr = nPos * (t90 ? nT90 : 1) * (dRange ? 2 : 1);
  const submit = async () => {
    setBusy(true);
    setErr(null);
    try {
      const body = { species, validate, candidates: cand };
      if (t90 && sp?.t90_h) { body.t90_h = t90; body.n_t90 = nT90; }
      if (dRange) { body.D = dRange; body.n_D = 2; }
      if (winds.length) body.winds = winds;
      const r = await axios.post(`${API}/${setup.graphId}/rom`, body);
      onBuilt(r.data);
    } catch (e) {
      setErr(e.response?.data?.error || e.message);
    } finally {
      setBusy(false);
    }
  };
  const setC = (lab, list) => setCand((m) => ({ ...m, [lab]: list }));
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1 }}>
      <Select size="small" value={species} onChange={(e) => setSpecies(e.target.value)} sx={{ color: '#fff', fontSize: 12 }}
        inputProps={{ 'aria-label': 'Especie' }}>
        {setup.species.map((s) => (
          <MenuItem key={s.name} value={s.name}>
            {s.name}{s.threshold != null ? ` · umbral ${fmt(s.threshold)} ${s.unit}` : ''}{s.t90_h ? ` · T90 ${fmt(s.t90_h)} h` : ''}
          </MenuItem>
        ))}
      </Select>
      {sp?.t90_h ? (
        <Box sx={{ display: 'flex', gap: 0.5, alignItems: 'center' }}>
          <FormControlLabel sx={{ m: 0, '& .MuiTypography-root': { fontSize: 11, color: '#bbb' } }}
            control={<Switch size="small" checked={Boolean(t90)}
              onChange={(e) => setT90(e.target.checked ? [sp.t90_h / 2, sp.t90_h * 2] : null)} />} label="T90 variable" />
          {t90 && <>
            <Num label="T90 mín. [h]" value={t90[0]} onChange={(v) => setT90([v, t90[1]])} width={84} />
            <Num label="máx. [h]" value={t90[1]} onChange={(v) => setT90([t90[0], v])} width={70} />
            <Num label="nodos" value={nT90} onChange={setNT90} width={58} />
          </>}
        </Box>
      ) : <Typography variant="caption" sx={{ color: '#777' }}>La especie no decae: T90 fijo.</Typography>}
      <Box sx={{ display: 'flex', gap: 0.5, alignItems: 'center' }}>
        <FormControlLabel sx={{ m: 0, '& .MuiTypography-root': { fontSize: 11, color: '#bbb' } }}
          control={<Switch size="small" checked={Boolean(dRange)}
            onChange={(e) => setDRange(e.target.checked ? [(sp?.D ?? 1) / 2, (sp?.D ?? 1) * 2] : null)} />}
          label="D variable" />
        {dRange && <>
          <Num label="D mín. [m²/s]" value={dRange[0]} onChange={(v) => setDRange([v, dRange[1]])} width={92} />
          <Num label="máx." value={dRange[1]} onChange={(v) => setDRange([dRange[0], v])} width={70} />
        </>}
      </Box>
      <Typography variant="caption" sx={{ color: '#90caf9' }}>Posiciones candidatas del vertido (además de la actual)</Typography>
      {setup.outfalls.map((o) => (
        <Box key={o.label} sx={{ border: '1px solid #2a3340', borderRadius: 1, p: 0.75 }}>
          <Typography variant="caption" sx={{ color: '#bbb' }}>
            {o.label}: {fmt(o.lon)}, {fmt(o.lat)} · Q {fmt(o.Q)} m³/s
          </Typography>
          {(cand[o.label] || []).map((c, i) => (
            <Box key={i} sx={{ display: 'flex', gap: 0.5, mt: 0.5 }}>
              <Num label="lon" value={c[0]} width={110}
                onChange={(v) => setC(o.label, cand[o.label].map((x, j) => (j === i ? [v, x[1]] : x)))} />
              <Num label="lat" value={c[1]} width={110}
                onChange={(v) => setC(o.label, cand[o.label].map((x, j) => (j === i ? [x[0], v] : x)))} />
              <IconButton size="small" onClick={() => setC(o.label, cand[o.label].filter((_, j) => j !== i))}>
                <Delete fontSize="small" />
              </IconButton>
            </Box>
          ))}
          <Button size="small" startIcon={<Add />} sx={{ fontSize: 11 }}
            onClick={() => setC(o.label, [...(cand[o.label] || []), [o.lon, o.lat]])}>Posición</Button>
        </Box>
      ))}
      <Typography variant="caption" sx={{ color: '#90caf9' }}>
        Escenarios de viento {winds.length ? '' : `(ninguno: se usa ${setup.wind ? 'el viento del estudio' : 'sin viento'})`}
      </Typography>
      {winds.map((w, i) => (
        <Box key={i} sx={{ display: 'flex', gap: 0.5 }}>
          <Num label="m/s" value={w.speed} width={64} onChange={(v) => setWinds(winds.map((x, j) => (j === i ? { ...x, speed: v } : x)))} />
          <Num label="desde [°]" value={w.direction} width={76}
            onChange={(v) => setWinds(winds.map((x, j) => (j === i ? { ...x, direction: v } : x)))} />
          <Num label="peso" value={w.weight} width={64} onChange={(v) => setWinds(winds.map((x, j) => (j === i ? { ...x, weight: v } : x)))} />
          <IconButton size="small" onClick={() => setWinds(winds.filter((_, j) => j !== i))}><Delete fontSize="small" /></IconButton>
        </Box>
      ))}
      <Button size="small" startIcon={<Add />} sx={{ fontSize: 11, alignSelf: 'flex-start' }}
        onClick={() => setWinds([...winds, { speed: 5, direction: 0, weight: 1 }])}>Viento</Button>
      <FormControlLabel sx={{ m: 0, '& .MuiTypography-root': { fontSize: 11, color: '#bbb' } }}
        control={<Switch size="small" checked={validate} onChange={(e) => setValidate(e.target.checked)} />}
        label="Validar con un run completo fuera de los nodos" />
      <Typography variant="caption" sx={{ color: '#777' }}>
        {nTr} trazadores × {Math.max(winds.length, 1)} run(s) de aguas someras{validate ? ' + 1 de validación' : ''}.
      </Typography>
      {err && <Alert severity="error" sx={{ fontSize: 11 }}>{err}</Alert>}
      <Button variant="contained" size="small" disabled={busy || !species} onClick={submit}>
        {busy ? <CircularProgress size={14} /> : 'Construir ROM de escenarios'}
      </Button>
    </Box>
  );
}

/** Explorer: sliders → POST evaluate → the Results viewer shows the scenario. */
function Explorer({ rom, setup }) {
  const openPack = useResultsStore((s) => s.openPack);
  const setAppMode = useDesignStore((s) => s.setAppMode);
  const sp = setup.species.find((s) => s.name === rom.species) || setup.species[0];
  const k = sp?.index ?? 0;
  const t90r = rom.summary?.t90_range;
  const [sc, setSc] = useState(() => ({
    outfalls: setup.outfalls.map((o) => ({ candidate: 0, Q: o.Q, c: (o.c || [])[k] ?? 0 })),
    t90_h: sp?.t90_h || null, D: sp?.D ?? null, wind: 0,
  }));
  const [info, setInfo] = useState(null);
  const [err, setErr] = useState(null);
  const timer = useRef(null);
  const run = useCallback(async (s) => {
    try {
      const r = await axios.post(`${API}/rom/${rom.run_id}/evaluate`, s, { responseType: 'arraybuffer' });
      const pack = parsePack(r.data);
      setInfo({ peak: pack.header.scenario_peak, area: pack.header.scenario_area_above_m2 });
      openPack(rom.run_id, pack, 'x_cmax0');
      setErr(null);
    } catch (e) {
      let msg = e.message;
      try { msg = JSON.parse(new TextDecoder().decode(e.response?.data)).error || msg; } catch { /* binary */ }
      setErr(msg);
    }
  }, [rom.run_id, openPack]);
  useEffect(() => {
    clearTimeout(timer.current);
    timer.current = setTimeout(() => run(sc), 250);
    return () => clearTimeout(timer.current);
  }, [sc, run]);
  const setO = (i, kk, v) => setSc((s) => ({ ...s, outfalls: s.outfalls.map((o, j) => (j === i ? { ...o, [kk]: v } : o)) }));
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 0.75, border: '1px solid #2a3340', borderRadius: 1, p: 1 }}>
      <Typography variant="caption" sx={{ color: '#90caf9' }}>Explorar escenarios (se muestran en Resultados)</Typography>
      {setup.outfalls.map((o, i) => (
        <Box key={o.label}>
          <Typography variant="caption" sx={{ color: '#bbb' }}>{o.label}</Typography>
          <Box sx={{ display: 'flex', gap: 0.5, alignItems: 'center' }}>
            <Num label="Q [m³/s]" value={sc.outfalls[i].Q} onChange={(v) => setO(i, 'Q', v)} width={84} />
            <Num label={`c [${sp?.unit || ''}]`} value={sc.outfalls[i].c} onChange={(v) => setO(i, 'c', v)} width={100} />
            {(rom.outfalls?.[i]?.positions?.length || 1) > 1 && (
              <Select size="small" value={sc.outfalls[i].candidate} onChange={(e) => setO(i, 'candidate', e.target.value)}
                sx={{ color: '#fff', fontSize: 11 }} inputProps={{ 'aria-label': `posición ${o.label}` }}>
                {rom.outfalls[i].positions.map((p, q) => (
                  <MenuItem key={q} value={q}>{q === 0 ? 'actual' : `cand. ${q}`} ({fmt(p[0])}, {fmt(p[1])})</MenuItem>
                ))}
              </Select>
            )}
          </Box>
        </Box>
      ))}
      {t90r && t90r[0] !== t90r[1] && (
        <Box>
          <Typography variant="caption" sx={{ color: '#bbb' }}>T90 = {fmt(sc.t90_h)} h</Typography>
          <Slider size="small" min={t90r[0]} max={t90r[1]} step={(t90r[1] - t90r[0]) / 100} value={sc.t90_h ?? t90r[0]}
            onChange={(_, v) => setSc((s) => ({ ...s, t90_h: v }))} aria-label="T90" />
        </Box>
      )}
      {rom.summary?.D?.length > 1 && (
        <Box>
          <Typography variant="caption" sx={{ color: '#bbb' }}>D = {fmt(sc.D)} m²/s</Typography>
          <Slider size="small" min={rom.summary.D[0]} max={rom.summary.D[rom.summary.D.length - 1]}
            step={(rom.summary.D[rom.summary.D.length - 1] - rom.summary.D[0]) / 100} value={sc.D ?? rom.summary.D[0]}
            onChange={(_, v) => setSc((s) => ({ ...s, D: v }))} aria-label="D" />
        </Box>
      )}
      {rom.winds?.length > 1 && (
        <Select size="small" value={sc.wind} onChange={(e) => setSc((s) => ({ ...s, wind: e.target.value }))}
          sx={{ color: '#fff', fontSize: 11 }} inputProps={{ 'aria-label': 'Viento' }}>
          {rom.winds.map((w, i) => <MenuItem key={w} value={i}>{w}</MenuItem>)}
        </Select>
      )}
      {info && (
        <Typography variant="caption" sx={{ color: '#ddd', fontFamily: 'monospace' }} data-testid="scenario-info">
          pico {fmt(info.peak)} {sp?.unit}{info.area != null ? ` · área > umbral ${fmt(info.area / 1e6)} km²` : ''}
        </Typography>
      )}
      {err && <Alert severity="error" sx={{ fontSize: 11 }}>{err}</Alert>}
      <Button size="small" startIcon={<MapIcon />} onClick={() => setAppMode('results')} sx={{ alignSelf: 'flex-start' }}>
        Ver en Resultados
      </Button>
    </Box>
  );
}

/** Monte Carlo settings: c lognormal CV and Q CV per outfall, T90 uniform in the ROM range, wind weights. */
function MCForm({ rom, setup, onLaunched }) {
  const [n, setN] = useState(1000);
  const [cvC, setCvC] = useState(1.0);
  const [cvQ, setCvQ] = useState(0.2);
  const [t90u, setT90u] = useState(true);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(null);
  const sp = setup.species.find((s) => s.name === rom.species) || setup.species[0];
  const t90r = rom.summary?.t90_range;
  const submit = async () => {
    setBusy(true);
    setErr(null);
    try {
      const body = {
        n_samples: n,
        outfalls: setup.outfalls.map((o) => ({
          ...(cvQ ? { Q: { dist: 'normal', mean: o.Q, cv: cvQ } } : {}),
          ...(cvC ? { c: { dist: 'lognormal', median: (o.c || [])[sp?.index ?? 0], cv: cvC } } : {}),
        })),
      };
      if (t90u && t90r && t90r[0] !== t90r[1]) body.t90_h = { dist: 'uniform', min: t90r[0], max: t90r[1] };
      const r = await axios.post(`${API}/rom/${rom.run_id}/mc`, body);
      onLaunched(r.data);
    } catch (e) {
      setErr(e.response?.data?.error || e.message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 0.75, border: '1px solid #2a3340', borderRadius: 1, p: 1 }}>
      <Typography variant="caption" sx={{ color: '#90caf9' }}>Probabilidad de superar el umbral (Monte Carlo)</Typography>
      <Box sx={{ display: 'flex', gap: 0.5 }}>
        <Num label="Muestras" value={n} onChange={setN} width={84} />
        <Num label="CV de c" value={cvC} onChange={setCvC} width={70} />
        <Num label="CV de Q" value={cvQ} onChange={setCvQ} width={70} />
      </Box>
      {t90r && t90r[0] !== t90r[1] && (
        <FormControlLabel sx={{ m: 0, '& .MuiTypography-root': { fontSize: 11, color: '#bbb' } }}
          control={<Switch size="small" checked={t90u} onChange={(e) => setT90u(e.target.checked)} />}
          label={`T90 uniforme ${fmt(t90r[0])}–${fmt(t90r[1])} h`} />
      )}
      {rom.winds?.length > 1 && <Typography variant="caption" sx={{ color: '#777' }}>
        Viento: escenarios con los pesos del ROM ({rom.winds.join(', ')}).</Typography>}
      {err && <Alert severity="error" sx={{ fontSize: 11 }}>{err}</Alert>}
      <Button variant="contained" size="small" startIcon={<PlayArrow />} disabled={busy} onClick={submit}>
        Calcular probabilidad
      </Button>
    </Box>
  );
}

function RunRow({ r, selected, onSelect }) {
  const openRun = useResultsStore((s) => s.open);
  const setAppMode = useDesignStore((s) => s.setAppMode);
  const v = r.validation;
  return (
    <Box onClick={() => onSelect?.(r)} sx={{ border: `1px solid ${selected ? '#90caf9' : '#2a3340'}`, borderRadius: 1, p: 0.75,
      cursor: onSelect ? 'pointer' : 'default' }} data-testid={`env-run-${r.purpose}`}>
      <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.5 }}>
        <Chip size="small" label={r.purpose === 'env_rom' ? 'ROM' : 'Prob.'} sx={{ height: 18, fontSize: 10 }} />
        <Typography variant="caption" sx={{ color: '#bbb' }}>
          {(r.created_at || '').slice(5, 16).replace('T', ' ')} · {r.status}
        </Typography>
        {r.status === 'done' && (
          <Tooltip title="Ver en Resultados">
            <IconButton size="small" sx={{ ml: 'auto' }}
              onClick={(e) => { e.stopPropagation(); openRun(r.run_id); setAppMode('results'); }}>
              <MapIcon fontSize="small" />
            </IconButton>
          </Tooltip>
        )}
      </Box>
      {r.error && <Typography variant="caption" sx={{ color: '#ef9a9a' }}>{r.error}</Typography>}
      {v && (
        <Typography variant="caption" sx={{ color: v.max_error_rel < 0.05 ? '#a5d6a7' : '#ffcc80', display: 'block' }}>
          validación: máx. {pct(v.max_error_rel)} · pico {pct(v.peak_error_rel)}
          {v.t90_h ? ` (T90 ${fmt(v.t90_h)} h)` : ''}
        </Typography>
      )}
      {r.purpose === 'env_mc' && r.status === 'done' && (
        <Typography variant="caption" sx={{ color: '#ddd', display: 'block' }}>
          {r.n_samples} muestras · P máx. {pct(r.max_prob)}
        </Typography>
      )}
    </Box>
  );
}

function MCPoints({ runId }) {
  const [info, setInfo] = useState(null);
  useEffect(() => {
    axios.get(`${API}/run/${runId}`).then((r) => setInfo(r.data.summary)).catch(() => setInfo(null));
  }, [runId]);
  if (!info?.points?.length) return null;
  return (
    <Box sx={{ display: 'grid', gridTemplateColumns: 'auto auto auto', columnGap: 1, rowGap: 0.25 }} data-testid="mc-points">
      {info.points.map((p) => (
        <React.Fragment key={p.label}>
          <Typography variant="caption" sx={{ color: '#bbb' }}>{p.label}{p.inside ? '' : ' ⚠'}</Typography>
          <Typography variant="caption" sx={{ color: '#fff', fontFamily: 'monospace' }}>
            P = {pct(p.prob)} [{pct(p.prob_ci95[0])}, {pct(p.prob_ci95[1])}]
          </Typography>
          <Typography variant="caption" sx={{ color: '#aaa', fontFamily: 'monospace' }}>
            p95 {fmt(p.cmax_p95)}
          </Typography>
        </React.Fragment>
      ))}
    </Box>
  );
}

/** Field data (FASE 8): upload a CSV of samples, compare with the latest run, recalibrate T90 / D (on a ROM) or
 *  Manning n (reruns, a job). */
function FieldData({ graphId, romId }) {
  const [list, setList] = useState([]);
  const [file, setFile] = useState(null);
  const [start, setStart] = useState('');
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState(null);
  const [cmp, setCmp] = useState(null);
  const [cal, setCal] = useState(null);
  const [apply, setApply] = useState(false);
  const [calRun, setCalRun] = useState(null);
  const load = useCallback(() => axios.get(`${API}/${graphId}/field`).then((r) => setList(r.data.experiments || []))
    .catch(() => {}), [graphId]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    if (!calRun || calRun.status === 'done' || calRun.status === 'failed') return undefined;
    const id = setInterval(() => axios.get(`${API}/cal/${calRun.run_id}`).then((r) => setCalRun(r.data)).catch(() => {}), 3000);
    return () => clearInterval(id);
  }, [calRun]);
  const err = (e) => setMsg({ severity: 'error', text: e.response?.data?.error || e.message });
  const upload = async () => {
    setBusy(true);
    setMsg(null);
    const fd = new FormData();
    fd.append('file', file);
    if (start) fd.append('start', start);
    try {
      const r = await axios.post(`${API}/${graphId}/field`, fd);
      setMsg({ severity: r.data.warnings?.length ? 'warning' : 'success',
        text: `${r.data.n} observaciones (${Object.entries(r.data.quantities).map(([k, v]) => `${k} ${v}`).join(', ')})`
          + (r.data.warnings?.length ? ` · ${r.data.warnings.length} aviso(s): ${r.data.warnings[0]}` : '') });
      setFile(null);
      load();
    } catch (e) { err(e); } finally { setBusy(false); }
  };
  const correlate = async (id) => {
    setCmp(null);
    try { setCmp((await axios.post(`${API}/field/${id}/correlate`, {})).data); } catch (e) { err(e); }
  };
  const calibrate = async (id, param) => {
    setCal(null);
    try {
      const r = await axios.post(`${API}/field/${id}/calibrate`, { param, rom_id: romId, apply });
      if (param === 'manning') setCalRun({ run_id: r.data.run_id, status: 'queued' });
      else setCal(r.data);
    } catch (e) { err(e); }
  };
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 0.75, border: '1px solid #2a3340', borderRadius: 1, p: 1 }}
      data-testid="field-data">
      <Typography variant="caption" sx={{ color: '#90caf9' }}>Datos de campo (mareógrafos, correntímetros, muestreos)</Typography>
      <Typography variant="caption" sx={{ color: '#777' }}>
        CSV: punto; lon; lat; fecha (o tiempo en h); magnitud (eta, speed, u, v o una especie); valor
      </Typography>
      <Box sx={{ display: 'flex', gap: 0.5, alignItems: 'center' }}>
        <Button size="small" component="label" sx={{ fontSize: 11 }}>
          {file ? file.name : 'Elegir CSV'}
          <input hidden type="file" accept=".csv,.txt" onChange={(e) => setFile(e.target.files?.[0] || null)} />
        </Button>
        <TextField size="small" label="Inicio (ISO)" value={start} onChange={(e) => setStart(e.target.value)}
          placeholder="2026-07-01T00:00" sx={{ width: 150 }} inputProps={txt} InputLabelProps={lbl} />
        <Button size="small" variant="outlined" disabled={!file || busy} onClick={upload}>Subir</Button>
      </Box>
      {msg && <Alert severity={msg.severity} sx={{ fontSize: 11 }} onClose={() => setMsg(null)}>{msg.text}</Alert>}
      <FormControlLabel sx={{ m: 0, '& .MuiTypography-root': { fontSize: 11, color: '#bbb' } }}
        control={<Switch size="small" checked={apply} onChange={(e) => setApply(e.target.checked)} />}
        label="Aplicar la calibración al estudio" />
      {list.map((x) => (
        <Box key={x.experiment_id} sx={{ borderTop: '1px solid #2a3340', pt: 0.5 }}>
          <Typography variant="caption" sx={{ color: '#bbb', display: 'block' }}>
            {x.description} · {x.n} obs. · {Object.keys(x.quantities || {}).join(', ')}
          </Typography>
          <Box sx={{ display: 'flex', gap: 0.5, flexWrap: 'wrap' }}>
            <Button size="small" sx={{ fontSize: 10 }} onClick={() => correlate(x.experiment_id)}>Comparar con el último run</Button>
            <Tooltip title={romId ? '' : 'Seleccione un ROM de escenarios con T90 variable'}>
              <span>
                <Button size="small" sx={{ fontSize: 10 }} disabled={!romId} onClick={() => calibrate(x.experiment_id, 't90')}>
                  Calibrar T90
                </Button>
              </span>
            </Tooltip>
            <Button size="small" sx={{ fontSize: 10 }} onClick={() => calibrate(x.experiment_id, 'manning')}>Calibrar Manning</Button>
          </Box>
        </Box>
      ))}
      {cmp && (
        <Box sx={{ display: 'grid', gridTemplateColumns: 'auto auto', columnGap: 1 }} data-testid="field-metrics">
          {Object.entries(cmp.metrics).map(([k, m]) => (
            <React.Fragment key={k}>
              <Typography variant="caption" sx={{ color: '#bbb' }}>{k} ({m.n})</Typography>
              <Typography variant="caption" sx={{ color: '#fff', fontFamily: 'monospace' }}>
                R² {fmt(m.r2)} · RMSE {fmt(m.rmse)}{m.log10_rmse != null ? ` · log10 ${fmt(m.log10_rmse)} · ×2 ${pct(m.factor2_fraction)}` : ''}
              </Typography>
            </React.Fragment>
          ))}
          {cmp.n_excluded > 0 && <Typography variant="caption" sx={{ color: '#ffcc80', gridColumn: 'span 2' }}>
            {cmp.n_excluded} observación(es) fuera del agua o del periodo simulado</Typography>}
        </Box>
      )}
      {cal && (
        <Typography variant="caption" sx={{ color: '#a5d6a7' }} data-testid="field-cal">
          T90 {fmt(cal.t90_h_study)} → {fmt(cal.t90_h)} h · log10 RMSE {fmt(cal.log10_rmse_before)} → {fmt(cal.log10_rmse_after)}
          {cal.at_range_edge?.length ? ' ⚠ en el borde del rango del ROM' : ''}{cal.applied_to_node ? ' · aplicado' : ''}
        </Typography>
      )}
      {calRun && (
        <Typography variant="caption" sx={{ color: calRun.status === 'failed' ? '#ef9a9a' : '#a5d6a7' }}>
          Manning: {calRun.status === 'done' && calRun.result
            ? `${fmt(calRun.result.manning_study)} → ${fmt(calRun.result.manning)} (${calRun.result.evaluations?.length} runs)`
              + `${calRun.result.at_range_edge ? ' ⚠ en el borde del rango' : ''}${calRun.result.applied_to_node ? ' · aplicado' : ''}`
            : calRun.error || `${calRun.status}…`}
        </Typography>
      )}
    </Box>
  );
}

export default function EnvScenarioPanel({ graphId }) {
  const [setup, setSetup] = useState(null);
  const [err, setErr] = useState(null);
  const [runs, setRuns] = useState([]);
  const [romId, setRomId] = useState(null);
  const [romInfo, setRomInfo] = useState(null);
  const [mcId, setMcId] = useState(null);
  const load = useCallback(() => axios.get(`${API}/${graphId}/list`).then((r) => setRuns(r.data.runs || [])).catch(() => {}),
    [graphId]);
  useEffect(() => {
    setSetup(null);
    setErr(null);
    axios.get(`${API}/${graphId}/setup`).then((r) => setSetup({ ...r.data, graphId }))
      .catch((e) => setErr(e.response?.data?.error || e.message));
    load();
  }, [graphId, load]);
  const pending = runs.some((r) => r.status === 'queued' || r.status === 'running');
  useEffect(() => {
    if (!pending) return undefined;
    const id = setInterval(load, 3000);
    return () => clearInterval(id);
  }, [pending, load]);
  useEffect(() => {
    if (!romId) { setRomInfo(null); return; }
    axios.get(`${API}/run/${romId}`).then((r) => {
      const s = r.data.summary || {};
      const lam = s.lam || [];
      const t90 = lam.length && lam[0] > 0 ? lam.map((l) => Math.log(10) / l / 3600) : null;
      setRomInfo({ ...r.data, summary: { ...s, t90_range: t90 ? [Math.min(...t90), Math.max(...t90)] : null } });
    }).catch(() => setRomInfo(null));
  }, [romId, runs]);
  const roms = useMemo(() => runs.filter((r) => r.purpose === 'env_rom'), [runs]);
  const mcs = useMemo(() => runs.filter((r) => r.purpose === 'env_mc' && (!romId || r.rom_id === romId)), [runs, romId]);
  if (err) return <Alert severity="info" sx={{ fontSize: 12 }}>{err}</Alert>;
  if (!setup) return <CircularProgress size={18} />;
  if (!setup.outfalls.length || !setup.species.length) {
    return <Alert severity="info" sx={{ fontSize: 12 }}>
      Añada al estudio una especie (con su umbral) y un vertido para crear escenarios.</Alert>;
  }
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1 }} data-testid="env-panel">
      <Typography variant="caption" sx={{ color: '#888' }}>
        Modelo reducido de escenarios: respuestas unitarias de cada vertido (superposición, exacta en caudal y
        concentración) interpoladas en T90 y D; escenarios de viento discretos.
      </Typography>
      <BuildForm setup={setup} onBuilt={(d) => { setRomId(d.rom_id); load(); }} />
      <Divider sx={{ borderColor: '#333' }} />
      {roms.map((r) => <RunRow key={r.run_id} r={r} selected={r.run_id === romId}
        onSelect={(x) => x.status === 'done' && setRomId(x.run_id)} />)}
      {romInfo && romInfo.status === 'done' && (
        <>
          <Explorer key={romInfo.run_id} rom={{ ...romInfo, species: romInfo.summary?.species?.name }} setup={setup} />
          <MCForm rom={{ ...romInfo, species: romInfo.summary?.species?.name }} setup={setup}
            onLaunched={(d) => { setMcId(d.run_id); load(); }} />
        </>
      )}
      {mcs.map((r) => (
        <Box key={r.run_id}>
          <RunRow r={r} selected={r.run_id === mcId} onSelect={(x) => setMcId(x.run_id)} />
          {r.run_id === mcId && r.status === 'done' && <MCPoints runId={r.run_id} />}
        </Box>
      ))}
      <Divider sx={{ borderColor: '#333' }} />
      <FieldData graphId={graphId} romId={romInfo?.status === 'done' ? romInfo.run_id : null} />
    </Box>
  );
}
