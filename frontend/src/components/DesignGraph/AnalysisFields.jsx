/**
 * ANALYSIS node (FASE 11.1, fem/dynamics.py + fem/buckling.py): static (default) | modal | harmonic | transient |
 * buckling. Properties: analysis_type; modal n_modes, shift_hz, prestress + prestress_factor (K + f·K_G of the study's
 * loads); buckling n_modes (load factors λ: critical load = λ × loads); harmonic f_start, f_end, n_freq, spacing, method, n_modes;
 * transient t_end, time_unit (s|ms), n_steps, scheme (newmark|hht), hht_alpha, load_time (step|ramp|half_sine|sine)
 * + t1 / f_load; damping_kind (modal zeta % | rayleigh alpha, beta); probes [{label, x, y, z} mm]; n_output.
 * The study's loads are the excitation amplitudes (harmonic) or the load multiplied by λ(t) (transient).
 */
import React from 'react';
import { Box, FormControl, FormControlLabel, InputLabel, MenuItem, Select, Switch, TextField, Typography }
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
];

export const ANALYSIS_SHORT = { modal: 'modal', harmonic: 'armónico', transient: 'transitorio', buckling: 'pandeo' };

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

function Damping({ props, setProp }) {
  const kind = props.damping_kind || 'modal';
  return (
    <>
      <Box sx={{ display: 'flex', gap: 0.5 }}>
        <Pick props={props} setProp={setProp} k="damping_kind" label="Amortiguamiento" def="modal"
          options={[['modal', 'Modal ζ'], ['rayleigh', 'Rayleigh α M + β K']]} />
        {kind === 'modal'
          ? <Num props={props} setProp={setProp} k="zeta" label="ζ [%]" def={2} />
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
              options={[['step', 'Escalón'], ['ramp', 'Rampa'], ['half_sine', 'Pulso semiseno'], ['sine', 'Senoidal']]} />
            {(lt === 'ramp' || lt === 'half_sine') && (
              <Num props={props} setProp={setProp} k="t1" label={lt === 'ramp' ? 'Subida' : 'Duración'} />
            )}
            {lt === 'sine' && <Num props={props} setProp={setProp} k="f_load" label="f [Hz]" />}
          </Box>
          <Box sx={{ display: 'flex', gap: 0.5 }}>
            <Pick props={props} setProp={setProp} k="scheme" label="Integrador" def="newmark"
              options={[['newmark', 'Newmark (aceleración media)'], ['hht', 'HHT-α (disipa altas frecuencias)']]} />
            {props.scheme === 'hht' && <Num props={props} setProp={setProp} k="hht_alpha" label="α [−⅓, 0]" def={-0.05} />}
            <Num props={props} setProp={setProp} k="n_output" label="Instantes guardados" def={20} />
          </Box>
          <Damping props={props} setProp={setProp} />
          <Typography sx={{ color: '#777', fontSize: 11 }}>
            Parte del reposo; las cargas del estudio se multiplican por la función temporal. Δt = tiempo / pasos:
            usa al menos 20 pasos por periodo del modo más alto que interese. ζ modal se convierte en Rayleigh con
            la 1.ª frecuencia y 4 veces ésta.
          </Typography>
          <ProbeList props={props} setProp={setProp} title="Puntos de medida (historias) [mm]" />
        </>
      )}
    </Box>
  );
}
