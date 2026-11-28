/**
 * ANALYSIS node (FASE 11.1, fem/dynamics.py + fem/buckling.py): static (default) | modal | harmonic | transient |
 * buckling. Properties: analysis_type; modal n_modes, shift_hz, prestress + prestress_factor (K + f·K_G of the study's
 * loads); buckling n_modes (load factors λ: critical load = λ × loads); harmonic f_start, f_end, n_freq, spacing, method, n_modes;
 * transient t_end, time_unit (s|ms), n_steps, scheme (newmark|hht), hht_alpha, load_time (step|ramp|half_sine|sine|
 * table) + t1 / f_load / load_table; damping_kind (modal zeta % | rayleigh alpha, beta); probes [{label, x, y, z} mm];
 * n_output. The study's loads are the excitation amplitudes (harmonic) or the load multiplied by λ(t) (transient).
 * Base excitation (fem/base_excitation.py): harmonic / transient base_excitation + base_dir (x|y|z|custom, base_dx..dz)
 * + base_accel / base_accel_unit (g|m/s2); spectrum = response spectrum (spectrum_table [[T s | f Hz, Sa]],
 * spectrum_abscissa, spectrum_unit, combination cqc|srss, missing_mass); random = base-acceleration PSD (psd_table
 * [[f Hz, G]], psd_unit g2/Hz | (m/s2)2/Hz).
 */
import React, { useEffect, useState } from 'react';
import { Box, Button, FormControl, FormControlLabel, InputLabel, MenuItem, Select, Switch, TextField, Typography }
  from '@mui/material';
import { ProbeList } from './TransportFields';

const tf = {
  size: 'small', inputProps: { style: { color: '#fff', fontSize: 12 } }, InputLabelProps: { style: { color: '#888' } },
};
const num = (v) => (v === '' || v == null ? null : Number(v));

export const ANALYSIS_TYPES = [
  ['static', 'Estático (por defecto)'],
  ['modal', 'Modal: frecuencias y modos propios'],
  ['harmonic', 'Armónico: respuesta en frecuencia (FRF)'],
  ['transient', 'Transitorio: respuesta en el tiempo'],
  ['buckling', 'Pandeo lineal: cargas críticas y modos'],
  ['spectrum', 'Espectro de respuesta (sísmico): picos combinados'],
  ['random', 'Vibración aleatoria: PSD de aceleración de la base'],
];

export const ANALYSIS_SHORT = {
  modal: 'modal', harmonic: 'armónico', transient: 'transitorio', buckling: 'pandeo', spectrum: 'espectro',
  random: 'aleatorio',
};

/** EC8 elastic response spectrum, type 1 (Ms > 5.5), Sa(T) / g for ground type A–E, a_g in g, damping ξ %. */
const EC8 = { A: [1.0, 0.15, 0.4, 2.0], B: [1.2, 0.15, 0.5, 2.0], C: [1.15, 0.2, 0.6, 2.0], D: [1.35, 0.2, 0.8, 2.0],
  E: [1.4, 0.15, 0.5, 2.0] };
export function ec8Spectrum(ag, ground = 'B', xi = 5) {
  const [S, TB, TC, TD] = EC8[ground];
  const eta = Math.max(Math.sqrt(10 / (5 + xi)), 0.55);
  const sa = (T) => {
    if (T <= TB) return ag * S * (1 + (T / TB) * (2.5 * eta - 1));
    if (T <= TC) return ag * S * eta * 2.5;
    if (T <= TD) return ag * S * eta * 2.5 * (TC / T);
    return ag * S * eta * 2.5 * ((TC * TD) / (T * T));
  };
  const Ts = [0, TB, TC, ...Array.from({ length: 6 }, (_, i) => TC + ((TD - TC) * (i + 1)) / 6),
    2.5, 3, 3.5, 4];
  return Ts.map((T) => [Number(T.toFixed(4)), Number(sa(T).toPrecision(5))]);
}
/** NAVMAT P-9492 random vibration screening profile (6.06 g RMS). */
export const NAVMAT = [[20, 0.01], [80, 0.04], [350, 0.04], [2000, 0.007]];

/** Editable table of (x, y) pairs, one per line ("x, y"); stored as [[x, y], …] once every line parses. */
export function XYTable({ value, onChange, label, help }) {
  const fmtRows = (rows) => (rows || []).map((r) => (Array.isArray(r) ? r : [r.x, r.y]).join(', ')).join('\n');
  const [text, setText] = useState(fmtRows(value));
  const [bad, setBad] = useState(false);
  useEffect(() => { setText(fmtRows(value)); }, [JSON.stringify(value)]); // eslint-disable-line react-hooks/exhaustive-deps
  const commit = (t) => {
    setText(t);
    const rows = t.split(/\n/).map((l) => l.trim()).filter(Boolean)
      .map((l) => l.split(/[\s;,]+/).map(Number));
    const ok = rows.length >= 2 && rows.every((r) => r.length === 2 && r.every(Number.isFinite));
    setBad(!ok);
    if (ok) onChange(rows);
  };
  return (
    <TextField {...tf} multiline minRows={3} maxRows={10} label={label} value={text} error={bad}
      helperText={bad ? 'Una línea por punto: x, y (al menos 2)' : help}
      FormHelperTextProps={{ sx: { color: bad ? undefined : '#777', fontSize: 10 } }}
      inputProps={{ ...tf.inputProps, 'aria-label': label, style: { color: '#fff', fontSize: 12, fontFamily: 'monospace' } }}
      onChange={(e) => commit(e.target.value)} />
  );
}

function BaseDirection({ props, setProp }) {
  return (
    <Box sx={{ display: 'flex', gap: 0.5 }}>
      <Pick props={props} setProp={setProp} k="base_dir" label="Dirección de la base" def="x"
        options={[['x', 'X'], ['y', 'Y'], ['z', 'Z'], ['custom', 'Otra (dx, dy, dz)']]} />
      {props.base_dir === 'custom' && ['base_dx', 'base_dy', 'base_dz'].map((k) => (
        <Num key={k} props={props} setProp={setProp} k={k} label={k.slice(5)} />
      ))}
    </Box>
  );
}

function BaseExcitation({ props, setProp, harmonic }) {
  return (
    <>
      <FormControlLabel
        control={<Switch size="small" checked={!!props.base_excitation}
          onChange={(e) => setProp('base_excitation', e.target.checked)}
          inputProps={{ 'aria-label': 'Excitación de base' }} />}
        label={<Typography sx={{ color: '#ccc', fontSize: 12 }}>Excitación de base (los apoyos se mueven)</Typography>} />
      {props.base_excitation && (
        <>
          <BaseDirection props={props} setProp={setProp} />
          <Box sx={{ display: 'flex', gap: 0.5 }}>
            <Num props={props} setProp={setProp} k="base_accel"
              label={harmonic ? 'Amplitud de la aceleración' : 'Aceleración (× función temporal)'} def={1} />
            <Pick props={props} setProp={setProp} k="base_accel_unit" label="Unidad" def="g"
              options={[['g', 'g'], ['m/s2', 'm/s²']]} />
          </Box>
          <Typography sx={{ color: '#777', fontSize: 11 }}>
            Todos los apoyos se mueven juntos con la base (formulación relativa): desplazamientos y tensiones son
            relativos a la base; en los puntos de medida se da también la aceleración absoluta
            {harmonic ? ' y la transmisibilidad' : ''}. Las cargas del estudio, si hay, se suman.
          </Typography>
        </>
      )}
    </>
  );
}

function Num({ props, setProp, k, label, def }) {
  return (
    <TextField {...tf} type="number" sx={{ flex: 1 }} label={label} value={props[k] ?? def ?? ''}
      inputProps={{ ...tf.inputProps, 'aria-label': label }} onChange={(e) => setProp(k, num(e.target.value))} />
  );
}

function Pick({ props, setProp, k, label, def, options }) {
  return (
    <FormControl size="small" sx={{ flex: 1 }}>
      <InputLabel sx={{ color: '#888' }}>{label}</InputLabel>
      <Select value={props[k] || def} label={label} sx={{ color: '#fff', fontSize: 12 }}
        onChange={(e) => setProp(k, e.target.value)} inputProps={{ 'aria-label': label }}>
        {options.map(([v, l]) => <MenuItem key={v} value={v}>{l}</MenuItem>)}
      </Select>
    </FormControl>
  );
}

function Damping({ props, setProp, zeta = 2 }) {
  const kind = props.damping_kind || 'modal';
  return (
    <>
      <Box sx={{ display: 'flex', gap: 0.5 }}>
        <Pick props={props} setProp={setProp} k="damping_kind" label="Amortiguamiento" def="modal"
          options={[['modal', 'Modal ζ'], ['rayleigh', 'Rayleigh α M + β K']]} />
        {kind === 'modal'
          ? <Num props={props} setProp={setProp} k="zeta" label="ζ [%]" def={zeta} />
          : (
            <>
              <Num props={props} setProp={setProp} k="alpha" label="α [1/s]" />
              <Num props={props} setProp={setProp} k="beta" label="β [s]" />
            </>
          )}
      </Box>
    </>
  );
}

export default function AnalysisFields({ props, setProp }) {
  const type = props.analysis_type || 'static';
  const lt = props.load_time || 'step';
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1 }}>
      <FormControl size="small" fullWidth>
        <InputLabel sx={{ color: '#888' }}>Tipo de análisis</InputLabel>
        <Select value={type} label="Tipo de análisis" sx={{ color: '#fff' }}
          onChange={(e) => setProp('analysis_type', e.target.value)} inputProps={{ 'aria-label': 'Tipo de análisis' }}>
          {ANALYSIS_TYPES.map(([k, l]) => <MenuItem key={k} value={k}>{l}</MenuItem>)}
        </Select>
      </FormControl>

      {type === 'static' && (
        <Typography sx={{ color: '#777', fontSize: 11 }}>
          Equilibrio estático con las cargas del estudio (lo mismo que sin nodo de análisis).
        </Typography>
      )}

      {type === 'modal' && (
        <>
          <Box sx={{ display: 'flex', gap: 0.5 }}>
            <Num props={props} setProp={setProp} k="n_modes" label="Número de modos" def={10} />
            <Num props={props} setProp={setProp} k="shift_hz" label="Cerca de [Hz] (vacío = los más bajos)" />
          </Box>
          <Box sx={{ display: 'flex', gap: 0.5, alignItems: 'center' }}>
            <FormControlLabel
              control={<Switch size="small" checked={!!props.prestress}
                onChange={(e) => setProp('prestress', e.target.checked)}
                inputProps={{ 'aria-label': 'Pretensado por las cargas' }} />}
              label={<Typography sx={{ color: '#ccc', fontSize: 12 }}>Pretensado por las cargas</Typography>} />
            {props.prestress && <Num props={props} setProp={setProp} k="prestress_factor" label="Factor" def={1} />}
          </Box>
          <Typography sx={{ color: '#777', fontSize: 11 }}>
            Masa consistente; no necesita cargas. Sin apoyos aparecen 6 modos de sólido rígido (0 Hz) por cuerpo.
            Resultados: frecuencias, masas efectivas por dirección y la forma de cada modo (amplitud arbitraria).
            {props.prestress && ' Con pretensado, las cargas del estudio (× factor) tensan la pieza antes de vibrar: '
              + 'la tracción sube las frecuencias, la compresión las baja (0 Hz en la carga de pandeo).'}
          </Typography>
        </>
      )}

      {type === 'buckling' && (
        <>
          <Num props={props} setProp={setProp} k="n_modes" label="Número de modos de pandeo" def={4} />
          <Typography sx={{ color: '#777', fontSize: 11 }}>
            Pandeo lineal (autovalores): parte del estado estático de las cargas del estudio y da los factores λ
            de cada modo — carga crítica = λ × cargas. No incluye imperfecciones ni plasticidad: úsalo como límite
            superior y aplica el factor de reducción de tu norma. No necesita densidad.
          </Typography>
        </>
      )}

      {type === 'harmonic' && (
        <>
          <Box sx={{ display: 'flex', gap: 0.5 }}>
            <Num props={props} setProp={setProp} k="f_start" label="f inicial [Hz]" def={0} />
            <Num props={props} setProp={setProp} k="f_end" label="f final [Hz]" />
            <Num props={props} setProp={setProp} k="n_freq" label="Frecuencias" def={100} />
          </Box>
          <Box sx={{ display: 'flex', gap: 0.5 }}>
            <Pick props={props} setProp={setProp} k="spacing" label="Espaciado" def="linear"
              options={[['linear', 'Lineal'], ['log', 'Logarítmico']]} />
            <Pick props={props} setProp={setProp} k="method" label="Método" def="modal"
              options={[['modal', 'Superposición modal'], ['direct', 'Directo']]} />
            {(props.method || 'modal') === 'modal' && (
              <Num props={props} setProp={setProp} k="n_modes" label="Modos" def={30} />
            )}
          </Box>
          <Damping props={props} setProp={setProp} />
          <BaseExcitation props={props} setProp={setProp} harmonic />
          <Typography sx={{ color: '#777', fontSize: 11 }}>
            Las cargas del estudio son amplitudes senoidales en fase. La superposición modal es rápida (los modos
            deben superar 1.5 × la frecuencia final; el resto entra como corrección estática); el directo resuelve
            el sistema completo en cada frecuencia. Con ζ en el directo el amortiguamiento es histerético.
          </Typography>
          <ProbeList props={props} setProp={setProp} title="Puntos de medida (FRF) [mm]" />
        </>
      )}

      {type === 'transient' && (
        <>
          <Box sx={{ display: 'flex', gap: 0.5 }}>
            <Num props={props} setProp={setProp} k="t_end" label="Tiempo final" />
            <Pick props={props} setProp={setProp} k="time_unit" label="Unidad" def="s" options={[['s', 's'], ['ms', 'ms']]} />
            <Num props={props} setProp={setProp} k="n_steps" label="Pasos" def={200} />
          </Box>
          <Box sx={{ display: 'flex', gap: 0.5 }}>
            <Pick props={props} setProp={setProp} k="load_time" label="Carga en el tiempo" def="step"
              options={[['step', 'Escalón'], ['ramp', 'Rampa'], ['half_sine', 'Pulso semiseno'], ['sine', 'Senoidal'],
                ['table', 'Tabla (acelerograma)']]} />
            {(lt === 'ramp' || lt === 'half_sine') && (
              <Num props={props} setProp={setProp} k="t1" label={lt === 'ramp' ? 'Subida' : 'Duración'} />
            )}
            {lt === 'sine' && <Num props={props} setProp={setProp} k="f_load" label="f [Hz]" />}
          </Box>
          {lt === 'table' && (
            <XYTable value={props.load_table} onChange={(v) => setProp('load_table', v)}
              label="Tabla t, factor" help="t en la unidad de tiempo; factor que multiplica cargas / aceleración" />
          )}
          <Box sx={{ display: 'flex', gap: 0.5 }}>
            <Pick props={props} setProp={setProp} k="scheme" label="Integrador" def="newmark"
              options={[['newmark', 'Newmark (aceleración media)'], ['hht', 'HHT-α (disipa altas frecuencias)']]} />
            {props.scheme === 'hht' && <Num props={props} setProp={setProp} k="hht_alpha" label="α [−⅓, 0]" def={-0.05} />}
            <Num props={props} setProp={setProp} k="n_output" label="Instantes guardados" def={20} />
          </Box>
          <Damping props={props} setProp={setProp} />
          <BaseExcitation props={props} setProp={setProp} />
          <Typography sx={{ color: '#777', fontSize: 11 }}>
            Parte del reposo; las cargas del estudio se multiplican por la función temporal. Δt = tiempo / pasos:
            usa al menos 20 pasos por periodo del modo más alto que interese. ζ modal se convierte en Rayleigh con
            la 1.ª frecuencia y 4 veces ésta.
          </Typography>
          <ProbeList props={props} setProp={setProp} title="Puntos de medida (historias) [mm]" />
        </>
      )}

      {type === 'spectrum' && (
        <>
          <BaseDirection props={props} setProp={setProp} />
          <Box sx={{ display: 'flex', gap: 0.5 }}>
            <Pick props={props} setProp={setProp} k="spectrum_abscissa" label="Abscisa" def="period"
              options={[['period', 'Periodo T [s]'], ['frequency', 'Frecuencia f [Hz]']]} />
            <Pick props={props} setProp={setProp} k="spectrum_unit" label="Sa en" def="g"
              options={[['g', 'g'], ['m/s2', 'm/s²']]} />
            <Num props={props} setProp={setProp} k="n_modes" label="Modos" def={20} />
          </Box>
          <XYTable value={props.spectrum_table} onChange={(v) => setProp('spectrum_table', v)}
            label="Espectro: abscisa, Sa" help="Lineal entre puntos; fuera de la tabla, el valor del extremo" />
          <Box sx={{ display: 'flex', gap: 0.5, alignItems: 'center' }}>
            <Num props={props} setProp={setProp} k="ec8_ag" label="a_g EC8 [g]" def={0.2} />
            <Pick props={props} setProp={setProp} k="ec8_ground" label="Terreno" def="B"
              options={['A', 'B', 'C', 'D', 'E'].map((g) => [g, g])} />
            <Button size="small" sx={{ fontSize: 11, textTransform: 'none' }}
              onClick={() => {
                setProp('spectrum_abscissa', 'period');
                setProp('spectrum_unit', 'g');
                setProp('spectrum_table', ec8Spectrum(props.ec8_ag ?? 0.2, props.ec8_ground || 'B',
                  props.zeta ?? 5));
              }}>
              Rellenar EC8 tipo 1
            </Button>
          </Box>
          <Box sx={{ display: 'flex', gap: 0.5 }}>
            <Pick props={props} setProp={setProp} k="combination" label="Combinación" def="cqc"
              options={[['cqc', 'CQC (modos próximos)'], ['srss', 'SRSS']]} />
          </Box>
          <FormControlLabel
            control={<Switch size="small" checked={!!props.missing_mass}
              onChange={(e) => setProp('missing_mass', e.target.checked)}
              inputProps={{ 'aria-label': 'Corrección de masa omitida' }} />}
            label={<Typography sx={{ color: '#ccc', fontSize: 12 }}>Corrección de masa omitida (ZPA)</Typography>} />
          <Damping props={props} setProp={setProp} zeta={5} />
          <Typography sx={{ color: '#777', fontSize: 11 }}>
            Pico de cada modo = Γ·Sa(f)/ω², combinados por CQC o SRSS (sin signo ni simultaneidad). La masa omitida
            de los modos no calculados responde rígida a la aceleración de periodo cero. El espectro debe
            corresponder al amortiguamiento ζ (el de EC8 se ajusta con η).
          </Typography>
          <ProbeList props={props} setProp={setProp} title="Puntos de medida [mm]" />
        </>
      )}

      {type === 'random' && (
        <>
          <BaseDirection props={props} setProp={setProp} />
          <Box sx={{ display: 'flex', gap: 0.5 }}>
            <Pick props={props} setProp={setProp} k="psd_unit" label="Unidad de G" def="g2/Hz"
              options={[['g2/Hz', 'g²/Hz'], ['(m/s2)2/Hz', '(m/s²)²/Hz']]} />
            <Num props={props} setProp={setProp} k="n_modes" label="Modos" def={30} />
            <Button size="small" sx={{ fontSize: 11, textTransform: 'none' }}
              onClick={() => { setProp('psd_unit', 'g2/Hz'); setProp('psd_table', NAVMAT); }}>
              NAVMAT P-9492
            </Button>
          </Box>
          <XYTable value={props.psd_table} onChange={(v) => setProp('psd_table', v)}
            label="PSD: f [Hz], G" help="Log-log entre puntos (dB/octava); 0 fuera de la tabla" />
          <Damping props={props} setProp={setProp} />
          <Typography sx={{ color: '#777', fontSize: 11 }}>
            Excitación gaussiana estacionaria de la base. Resultados RMS (1σ) y 3σ: desplazamiento relativo, σvM RMS
            exacta y, en los puntos de medida, la PSD del desplazamiento y de la aceleración absoluta.
          </Typography>
          <ProbeList props={props} setProp={setProp} title="Puntos de medida [mm]" />
        </>
      )}
    </Box>
  );
}
