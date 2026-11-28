/**
 * Structural dynamics in the Results viewer (FASE 11.1, header.dynamic of /surface):
 * - DynamicBar: mode list (modal) or frequency / time slider (harmonic / transient) → /surface?step=k; modes can be
 *   animated (the deformed shape oscillates: ModeAnimator, inside the Canvas); frequencies / times play in a loop.
 * - DynamicCharts: modal participation table, FRF (max |u| and probe magnitudes vs f, log scale) or the transient
 *   histories (max |u|, probes, energies vs t).
 * - dynamicRows: summary rows.
 * Response spectrum (kind spectrum: combined peak + per-mode peaks) and random vibration (kind random: 1σ / 3σ) are
 * picked like modes; base excitation adds transmissibility / base force charts.
 */
import React, { useEffect, useMemo, useState } from 'react';
import { useFrame } from '@react-three/fiber';
import { Box, Button, MenuItem, Select, Slider, ToggleButton, Typography } from '@mui/material';
import { Pause, PlayArrow, ShowChart } from '@mui/icons-material';
import { CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip as RTooltip, XAxis, YAxis } from 'recharts';
import useResultsStore from '../../stores/resultsStore';
import { fmt } from './resultsField';

const COLORS = ['#90caf9', '#ffb74d', '#81c784', '#e57373', '#ba68c8', '#4dd0e1'];
/** Dynamic kinds whose steps are picked from a list (not a slider) and keep their own colour range. */
export const PICKED_KINDS = ['modes', 'buckling', 'spectrum', 'random'];
export const ANIMATED_KINDS = ['modes', 'buckling'];
const G0 = 9.80665;
const btn = { fontSize: 11, textTransform: 'none', py: 0.25 };

/** Oscillates the deformed shape of a mode: x = X + k·sin(2π t / 1.6 s)·u (positions only, colours unchanged). */
export function ModeAnimator({ geometry, pack, k, active }) {
  useFrame(({ clock }) => {
    if (!active || !geometry || !pack) return;
    const s = Math.sin((2 * Math.PI * clock.getElapsedTime()) / 1.6);
    const pos = geometry.attributes.position.array;
    const xyz = pack.xyz.data;
    const u = pack.u.data;
    for (let i = 0; i < pos.length; i += 1) pos[i] = xyz[i] + k * s * u[i];
    geometry.attributes.position.needsUpdate = true;
    geometry.computeVertexNormals();
  });
  return null;
}

export function DynamicBar({ dyn, animate, setAnimate, showCharts, setShowCharts }) {
  const setStep = useResultsStore((s) => s.setStep);
  const stepLoading = useResultsStore((s) => s.stepLoading);
  const n = dyn.values.length;
  const [pos, setPos] = useState(dyn.step);
  const [playing, setPlaying] = useState(false);
  useEffect(() => { setPos(dyn.step); }, [dyn.step]);
  useEffect(() => {
    if (!playing || stepLoading) return undefined;
    const id = setTimeout(() => setStep((pos + 1) % n), 450);
    return () => clearTimeout(id);
  }, [playing, stepLoading, pos, n, setStep]);
  const modes = PICKED_KINDS.includes(dyn.kind);
  const animated = ANIMATED_KINDS.includes(dyn.kind);
  return (
    <Box data-testid="dynamic-bar" sx={{ display: 'flex', alignItems: 'center', gap: 1, bgcolor: '#1a1a1acc', px: 1,
      borderRadius: 1 }}>
      {modes ? (
        <>
          <Select size="small" value={dyn.step} onChange={(e) => setStep(e.target.value)}
            sx={{ color: '#fff', fontSize: 12, minWidth: 200 }} inputProps={{ 'aria-label': 'Modo' }}>
            {dyn.labels.map((l, i) => <MenuItem key={l} value={i}>{l}</MenuItem>)}
          </Select>
          {animated && (
            <Button size="small" sx={{ minWidth: 0, p: 0.25 }} onClick={() => setAnimate(!animate)}
              aria-label={animate ? 'Detener animación' : 'Animar modo'}>
              {animate ? <Pause fontSize="small" /> : <PlayArrow fontSize="small" />}
            </Button>
          )}
        </>
      ) : (
        <>
          <Button size="small" sx={{ minWidth: 0, p: 0.25 }} onClick={() => setPlaying((v) => !v)}
            aria-label={playing ? 'Pausa' : 'Reproducir'}>
            {playing ? <Pause fontSize="small" /> : <PlayArrow fontSize="small" />}
          </Button>
          <Slider size="small" sx={{ width: 200 }} min={0} max={n - 1} step={1} value={pos}
            onChange={(_, v) => setPos(v)} onChangeCommitted={(_, v) => setStep(v)}
            aria-label={dyn.kind === 'frequency' ? 'Frecuencia' : 'Instante'} />
          <Typography variant="caption" sx={{ color: '#ccc', whiteSpace: 'nowrap', minWidth: 80 }}>
            {dyn.labels[pos]}
          </Typography>
        </>
      )}
      <ToggleButton value="charts" size="small" selected={showCharts} onChange={() => setShowCharts(!showCharts)}
        sx={btn} aria-label="Gráficos dinámicos">
        <ShowChart fontSize="small" />
      </ToggleButton>
    </Box>
  );
}

function Chart({ title, data, keys, x, xUnit, log, unit }) {
  return (
    <Box sx={{ height: 150, mb: 0.5 }}>
      <Typography sx={{ color: '#aaa', fontSize: 10, ml: 1 }}>{title}{unit ? ` [${unit}]` : ''}</Typography>
      <ResponsiveContainer width="100%" height="88%">
        <LineChart data={data} margin={{ top: 2, right: 8, left: 0, bottom: 0 }}>
          <CartesianGrid stroke="#333" strokeDasharray="3 3" />
          <XAxis dataKey={x} type="number" domain={['dataMin', 'dataMax']} tick={{ fontSize: 9, fill: '#999' }}
            tickFormatter={(v) => fmt(v)} unit={` ${xUnit}`} />
          <YAxis tick={{ fontSize: 9, fill: '#999' }} width={50} tickFormatter={(v) => fmt(v)}
            scale={log ? 'log' : 'auto'} domain={log ? ['auto', 'auto'] : undefined} allowDataOverflow={false} />
          <RTooltip contentStyle={{ background: '#222', border: '1px solid #444', fontSize: 11 }}
            formatter={(v) => fmt(v)} labelFormatter={(v) => `${x} = ${fmt(v)} ${xUnit}`} />
          {keys.length > 1 && <Legend wrapperStyle={{ fontSize: 10 }} />}
          {keys.map((k, i) => <Line key={k} dataKey={k} dot={false} stroke={COLORS[i % COLORS.length]}
            isAnimationActive={false} strokeWidth={1.4} />)}
        </LineChart>
      </ResponsiveContainer>
    </Box>
  );
}

const DIRS = ['X', 'Y', 'Z', 'θx', 'θy', 'θz'];

function ModalTable({ modal }) {
  return (
    <Box sx={{ maxHeight: 320, overflow: 'auto' }}>
      <Typography sx={{ color: '#aaa', fontSize: 10, mb: 0.5 }}>
        Masa efectiva por dirección [% de la masa / inercia total] · acumulada al final
      </Typography>
      <Box component="table" sx={{ borderCollapse: 'collapse', width: '100%', fontSize: 10.5, color: '#ddd',
        fontFamily: 'monospace', '& td, & th': { px: 0.5, textAlign: 'right' }, '& th': { color: '#90caf9' } }}>
        <thead>
          <tr><th>Modo</th><th>f [Hz]</th>{DIRS.map((d) => <th key={d}>{d}</th>)}</tr>
        </thead>
        <tbody>
          {modal.modes.map((m) => (
            <tr key={m.n} style={m.rigid ? { color: '#888' } : undefined}>
              <td>{m.n}</td><td>{fmt(m.f_hz)}</td>
              {m.mass_fraction.map((v, i) => <td key={DIRS[i]}>{v >= 0.0005 ? (100 * v).toFixed(1) : '·'}</td>)}
            </tr>
          ))}
          <tr style={{ borderTop: '1px solid #444' }}>
            <td colSpan={2}>Σ</td>
            {modal.cumulative_fraction.map((v, i) => <td key={DIRS[i]}>{(100 * v).toFixed(1)}</td>)}
          </tr>
        </tbody>
      </Box>
    </Box>
  );
}

function BucklingTable({ b }) {
  return (
    <Box sx={{ maxHeight: 320, overflow: 'auto' }}>
      <Typography sx={{ color: '#aaa', fontSize: 10, mb: 0.5 }}>
        Factores de pandeo λ (carga crítica = λ × cargas del estudio)
      </Typography>
      <Box component="table" sx={{ borderCollapse: 'collapse', width: '100%', fontSize: 10.5, color: '#ddd',
        fontFamily: 'monospace', '& td, & th': { px: 0.5, textAlign: 'right' }, '& th': { color: '#90caf9' } }}>
        <thead><tr><th>Modo</th><th>λ</th><th>Fuerza crítica [kN]</th></tr></thead>
        <tbody>
          {b.modes.map((m) => (
            <tr key={m.n}><td>{m.n}</td><td>{fmt(m.load_factor)}</td>
              <td>{m.critical_force_N != null ? fmt(m.critical_force_N / 1000) : '—'}</td></tr>
          ))}
        </tbody>
      </Box>
    </Box>
  );
}

const tableSx = { borderCollapse: 'collapse', width: '100%', fontSize: 10.5, color: '#ddd', fontFamily: 'monospace',
  '& td, & th': { px: 0.5, textAlign: 'right' }, '& th': { color: '#90caf9' } };

function SpectrumTable({ s }) {
  return (
    <Box sx={{ maxHeight: 260, overflow: 'auto', mb: 0.5 }}>
      <Typography sx={{ color: '#aaa', fontSize: 10, mb: 0.5 }}>
        Contribución de cada modo (pico) · combinación {s.combination.toUpperCase()}
      </Typography>
      <Box component="table" sx={tableSx}>
        <thead><tr><th>Modo</th><th>f [Hz]</th><th>T [s]</th><th>Sa [g]</th><th>Masa ef. %</th><th>V [kN]</th>
          <th>|u| [mm]</th></tr></thead>
        <tbody>
          {s.modes.map((m) => (
            <tr key={m.n}><td>{m.n}</td><td>{fmt(m.f_hz)}</td><td>{fmt(m.period_s)}</td><td>{fmt(m.sa_g)}</td>
              <td>{(100 * m.mass_fraction).toFixed(1)}</td><td>{fmt(m.base_shear_N / 1000)}</td>
              <td>{fmt(m.max_u_mm)}</td></tr>
          ))}
          <tr style={{ borderTop: '1px solid #444' }}><td colSpan={4}>Σ / combinado</td>
            <td>{(100 * s.mass_fraction_sum).toFixed(1)}</td><td>{fmt(s.base_shear_N / 1000)}</td>
            <td>{fmt(s.max_u_mm)}</td></tr>
        </tbody>
      </Box>
    </Box>
  );
}

function RandomTable({ r }) {
  return (
    <Box sx={{ maxHeight: 200, overflow: 'auto', mb: 0.5 }}>
      <Typography sx={{ color: '#aaa', fontSize: 10, mb: 0.5 }}>
        Modos (RMS de la coordenada modal) · entrada {fmt(r.input_rms_g)} g RMS
      </Typography>
      <Box component="table" sx={tableSx}>
        <thead><tr><th>Modo</th><th>f [Hz]</th><th>ζ %</th><th>Masa ef. %</th><th>q RMS</th></tr></thead>
        <tbody>
          {r.modes.map((m) => (
            <tr key={m.n}><td>{m.n}</td><td>{fmt(m.f_hz)}</td><td>{fmt(100 * m.zeta)}</td>
              <td>{(100 * m.mass_fraction).toFixed(1)}</td><td>{fmt(m.q_rms)}</td></tr>
          ))}
        </tbody>
      </Box>
    </Box>
  );
}

export function DynamicCharts({ summary }) {
  const h = summary?.harmonic;
  const tr = summary?.transient;
  const rnd = summary?.random;
  const asd = useMemo(() => {
    if (!rnd || !(rnd.probes || []).length || !(rnd.freqs_hz || []).length) return null;
    const names = rnd.probes.map((p, i) => `P${i + 1}`);
    return {
      names,
      data: rnd.freqs_hz.map((f, j) => Object.fromEntries([['f', f],
        ...names.map((nm, i) => [nm, rnd.probes[i].asd_accel_g2_hz[j]])])),
    };
  }, [rnd]);
  const trans = useMemo(() => {
    if (!h || !(h.probes || []).some((p) => p.transmissibility)) return null;
    const names = h.probes.map((p, i) => `P${i + 1}`);
    return h.freqs_hz.map((f, j) => Object.fromEntries([['f', f],
      ...names.map((nm, i) => [nm, h.probes[i].transmissibility?.[j]])]));
  }, [h]);
  const fbase = useMemo(() => {
    if (!tr?.base) return null;
    return tr.curve.t.map((t, j) => ({ t, 'fuerza en la base': tr.base.base_force_N[j] / 1000 }));
  }, [tr]);
  const frf = useMemo(() => {
    if (!h) return null;
    const names = (h.probes || []).map((p, i) => `P${i + 1}`);
    return {
      keys: ['máx. |u|', ...names],
      data: h.freqs_hz.map((f, j) => Object.fromEntries([['f', f], ['máx. |u|', h.max_u_mm[j]],
        ...names.map((nm, i) => [nm, h.probes[i].magnitude_mm[j]])])),
      phase: names.length ? h.freqs_hz.map((f, j) => Object.fromEntries([['f', f],
        ...names.map((nm, i) => [nm, h.probes[i].phase_deg[j][
          h.probes[i].amplitude_mm[j].indexOf(Math.max(...h.probes[i].amplitude_mm[j]))]])])) : null,
      names,
    };
  }, [h]);
  const hist = useMemo(() => {
    if (!tr) return null;
    const c = tr.curve;
    const names = (tr.probes || []).map((p, i) => `P${i + 1}`);
    return {
      u: c.t.map((t, j) => Object.fromEntries([['t', t], ['máx. |u|', c.max_u_mm[j]],
        ...names.map((nm, i) => [nm, Math.hypot(...tr.probes[i].u_mm[j])])])),
      e: c.t.map((t, j) => ({ t, cinética: c.kinetic_J[j], deformación: c.strain_J[j] })),
      keys: ['máx. |u|', ...names],
    };
  }, [tr]);
  return (
    <Box data-testid="dynamic-charts" sx={{ position: 'absolute', top: 56, right: 12, width: 420, bgcolor: '#1a1a1aee',
      border: '1px solid #333', borderRadius: 1, p: 1 }}>
      {summary?.modal && <ModalTable modal={summary.modal} />}
      {summary?.buckling && <BucklingTable b={summary.buckling} />}
      {summary?.spectrum && <SpectrumTable s={summary.spectrum} />}
      {rnd && <RandomTable r={rnd} />}
      {asd && <Chart title="PSD de la aceleración absoluta" data={asd.data} keys={asd.names} x="f" xUnit="Hz"
        unit="g²/Hz" log />}
      {trans && <Chart title="Transmisibilidad (aceleración absoluta / base)" data={trans} keys={Object.keys(trans[0])
        .filter((k) => k !== 'f')} x="f" xUnit="Hz" log />}
      {fbase && <Chart title="Fuerza en la base" data={fbase} keys={['fuerza en la base']} x="t" xUnit="s" unit="kN" />}
      {frf && (
        <>
          <Chart title="Respuesta en frecuencia (amplitud)" data={frf.data} keys={frf.keys} x="f" xUnit="Hz" unit="mm" log />
          {frf.phase && <Chart title="Fase (componente dominante)" data={frf.phase} keys={frf.names} x="f" xUnit="Hz"
            unit="°" />}
        </>
      )}
      {hist && (
        <>
          <Chart title="Desplazamiento" data={hist.u} keys={hist.keys} x="t" xUnit="s" unit="mm" />
          <Chart title="Energía" data={hist.e} keys={['cinética', 'deformación']} x="t" xUnit="s" unit="J" />
        </>
      )}
    </Box>
  );
}

function baseRow(b) {
  if (!b) return [];
  const d = b.direction.map((v) => fmt(v)).join(', ');
  return [['Excitación de base', `${fmt(b.accel_g)} g a lo largo de (${d}) · masa ${fmt(b.moving_mass_kg)} kg`]];
}

export function dynamicRows(s) {
  if (s.spectrum) {
    const p = s.spectrum;
    const mm = p.missing_mass || {};
    return [
      ['Análisis', `espectro de respuesta · ${p.modes.length} modos · ${p.combination.toUpperCase()}`
        + ` · ζ ${fmt(100 * (p.damping?.zeta ?? 0))} %`],
      ['Dirección de la base', p.direction.map((v) => fmt(v)).join(', ')],
      ['Masa efectiva Σ', `${(100 * p.mass_fraction_sum).toFixed(0)} %`
        + (mm.applied ? ` + masa omitida ${(100 * mm.mass_fraction).toFixed(0)} % a ZPA ${fmt(p.zpa_m_s2 / G0)} g`
          : '')],
      ['Cortante en la base', `${fmt(p.base_shear_N / 1000)} kN`],
      ['Pico combinado', `|u| ${fmt(p.max_u_mm)} mm · σvM ${fmt(p.max_von_mises_mpa)} MPa (relativos a la base)`],
    ];
  }
  if (s.random) {
    const r = s.random;
    return [
      ['Análisis', `vibración aleatoria · ${r.modes.length} modos · ${fmt(r.psd_hz[0])}–${fmt(r.psd_hz[1])} Hz`],
      ['Entrada', `${fmt(r.input_rms_g)} g RMS a lo largo de (${r.direction.map((v) => fmt(v)).join(', ')})`],
      ['Despl. RMS máx.', `${fmt(r.max_u_rms_mm)} mm (3σ ${fmt(3 * r.max_u_rms_mm)} mm)`],
      ['σvM RMS máx.', `${fmt(r.max_von_mises_rms_mpa)} MPa (3σ ${fmt(3 * r.max_von_mises_rms_mpa)} MPa)`],
      ['Fuerza en la base RMS', `${fmt(r.base_force_rms_N / 1000)} kN`],
      ...(r.probes || []).map((p, i) => [`P${i + 1}`, `${fmt(p.accel_rms_g)} g RMS · |u| ${fmt(p.u_rms_total_mm)} mm RMS`
        + (p.u_nu0_hz ? ` · ν₀⁺ ${fmt(p.u_nu0_hz)} Hz` : '')]),
    ];
  }
  if (s.buckling) {
    const b = s.buckling;
    const m1 = b.modes[0];
    return [
      ['Análisis', `pandeo lineal · ${b.modes.length} modos`],
      ['Factor de pandeo λ₁', `${fmt(m1.load_factor)}${m1.load_factor < 1 ? ' (< 1: la carga supera la crítica)' : ''}`],
      ...(m1.critical_force_N != null ? [['Fuerza crítica (modo 1)', `${fmt(m1.critical_force_N / 1000)} kN`]] : []),
      ['Factores', b.load_factors.slice(0, 4).map((x) => fmt(x)).join(' · ') + (b.load_factors.length > 4 ? ' …' : '')],
      ['Estado previo', `|u| ${fmt(b.prestate.max_u_mm)} mm · σvM ${fmt(b.prestate.max_vm_mpa)} MPa`],
    ];
  }
  if (s.modal) {
    const el = s.modal.modes.filter((m) => !m.rigid);
    const ps = s.modal.prestress;
    return [
      ['Análisis', `modal · ${s.modal.modes.length} modos${s.modal.n_rigid ? ` (${s.modal.n_rigid} rígidos)` : ''}`
        + (ps ? ` · pretensado × ${fmt(ps.factor)}` : '')],
      ['Frecuencias', el.slice(0, 4).map((m) => fmt(m.f_hz)).join(' · ') + (el.length > 4 ? ' … Hz' : ' Hz')],
      ['Masa total', `${fmt(s.modal.total_mass_kg)} kg`],
      ['Masa efectiva Σ', s.modal.cumulative_fraction.slice(0, 3).map((v) => `${(100 * v).toFixed(0)} %`).join(' / ')
        + ' (X / Y / Z)'],
    ];
  }
  if (s.harmonic) {
    const h = s.harmonic;
    const d = h.damping || {};
    return [
      ['Análisis', `armónico · ${h.method === 'direct' ? 'directo' : 'superposición modal'} · `
        + `${fmt(h.freqs_hz[0])}–${fmt(h.freqs_hz[h.freqs_hz.length - 1])} Hz`],
      ['Amortiguamiento', d.kind === 'rayleigh' ? `Rayleigh α ${fmt(d.alpha)} · β ${fmt(d.beta)}`
        : `ζ ${fmt(100 * d.zeta)} %`],
      ...baseRow(h.base),
      ...(h.peaks || []).slice(0, 3).map((p, i) => [`Pico ${i + 1}`, `${fmt(p.f_hz)} Hz · ${fmt(p.max_u_mm)} mm`]),
    ];
  }
  if (s.transient) {
    const t = s.transient;
    return [
      ['Análisis', `transitorio · ${t.scheme === 'hht' ? `HHT α ${fmt(t.hht_alpha)}` : 'Newmark'} · Δt ${fmt(t.dt)} s`
        + ` · ${t.n_steps} pasos`],
      ['Despl. máx. (t)', `${fmt(t.max_u_mm)} mm (t = ${fmt(t.t_max_u_s)} s)`],
      ['Estático / amplificación', `${fmt(t.static_u_mm)} mm · ×${fmt(t.dynamic_amplification)}`],
      ['σvM máx. guardada', `${fmt(t.max_von_mises_mpa)} MPa`],
      ...baseRow(t.base),
      ...(t.base ? [['Fuerza en la base máx.', `${fmt(t.base.max_base_force_N / 1000)} kN`]] : []),
    ];
  }
  return [];
}
