/**
 * Geometric parameters of the study (RBF mesh morphing, fem/morph.py): each one moves a group of faces — offset along
 * the normal (positive adds material: a face moves out, a hole shrinks) or a translation — without re-meshing.
 * Stored on the GEOMETRY node as `morphs` [{label, kind, entity_ids | face_set, dx, dy, dz, amount_mm}] and
 * `morph_anchor_ids` / `morph_anchors` (faces kept fixed; default: the faces that do not touch the moved ones).
 * Parameters with value 0 do not change the study (nor its hash); the ROM can vary them.
 * FASE 11.5: kinds `ffd` (control box `box_x0..box_z1` mm, `ffd_degree`, `ffd_points` [{i, j, k, dx, dy, dz}]) and
 * `curve` (`curve_points` [{x, y, z} mm], `radius_mm`, optional direction, faces); `morph_constraints`
 * [{label, kind hole|flat|straight|rigid, entity_ids | face_set}], `morph_keep_clearances`, `morph_clearance_tol_mm`.
 */
import React from 'react';
import {
  Box, Button, Checkbox, FormControl, FormControlLabel, IconButton, InputLabel, MenuItem, Select, TextField,
  Typography,
} from '@mui/material';
import { Add, Delete } from '@mui/icons-material';
import FaceSelector from './FaceSelector';
import { PointList } from './ConnectorFields';

const tf = {
  size: 'small', inputProps: { style: { color: '#fff', fontSize: 12 } }, InputLabelProps: { style: { color: '#888' } },
};
const num = (v) => (v === '' || v == null ? null : Number(v));

const KINDS = [
  ['normal', 'Desplazar caras según su normal (espesor, radio)'],
  ['translate', 'Trasladar caras (longitud, posición)'],
  ['ffd', 'Caja de control FFD (forma libre)'],
  ['curve', 'Curva de rasgo (nervio, pliegue)'],
];
const CONSTRAINTS = [
  ['hole', 'Conservar diámetro de agujero'],
  ['flat', 'Conservar planitud'],
  ['straight', 'Conservar rectitud (aristas rectas)'],
  ['rigid', 'Forma rígida (sólo se mueve)'],
];

export function FaceSetInput({ value, onChange, label }) {
  const v = Array.isArray(value) ? value.join(', ') : value || '';
  return (
    <TextField {...tf} fullWidth label={label} value={v} placeholder="tip, z1 (fixed, tip, y0, y1, z0, z1)"
      onChange={(e) => {
        const names = e.target.value.split(',').map((s) => s.trim()).filter(Boolean);
        onChange(names.length ? names : null);
      }} />
  );
}

/** FFD control box (empty = the part's box), degree and the control points that move (per mm of the parameter). */
export function FFDFields({ m, set }) {
  const pts = m.ffd_points || [];
  const deg = Number(m.ffd_degree) || 2;
  const setPt = (i, c, v) => set('ffd_points', pts.map((p, j) => (j === i ? { ...p, [c]: num(v) } : p)));
  return (
    <Box data-testid="ffd-fields" sx={{ display: 'flex', flexDirection: 'column', gap: 0.75 }}>
      <Typography sx={{ color: '#888', fontSize: 11 }}>
        Caja de control [mm] (vacía = caja de la pieza). Si no contiene toda la pieza, sólo se mueven puntos interiores.
      </Typography>
      {['0', '1'].map((e) => (
        <Box key={e} sx={{ display: 'flex', gap: 0.5 }}>
          {['x', 'y', 'z'].map((c) => (
            <TextField key={c} {...tf} type="number" label={`${c}${e}`} value={m[`box_${c}${e}`] ?? ''}
              inputProps={{ ...tf.inputProps, 'aria-label': `caja ${c}${e}` }}
              onChange={(ev) => set(`box_${c}${e}`, num(ev.target.value))} />
          ))}
        </Box>
      ))}
      <FormControl size="small" sx={{ width: 160 }}>
        <InputLabel sx={{ color: '#888' }}>Grado</InputLabel>
        <Select value={deg} label="Grado" sx={{ color: '#fff', fontSize: 12 }}
          onChange={(e) => set('ffd_degree', e.target.value)}>
          {[1, 2, 3, 4].map((d) => <MenuItem key={d} value={d}>{d} ({(d + 1) ** 3} puntos)</MenuItem>)}
        </Select>
      </FormControl>
      <Typography sx={{ color: '#888', fontSize: 11 }}>
        Puntos de control que se mueven: índices 0…{deg} y desplazamiento por mm del parámetro
      </Typography>
      {pts.map((p, i) => (
        <Box key={i} sx={{ display: 'flex', gap: 0.5, alignItems: 'center' }} data-testid="ffd-point">
          {['i', 'j', 'k', 'dx', 'dy', 'dz'].map((c) => (
            <TextField key={c} {...tf} type="number" label={c} value={p[c] ?? ''}
              inputProps={{ ...tf.inputProps, 'aria-label': `punto ${i + 1} ${c}` }}
              onChange={(e) => setPt(i, c, e.target.value)} />
          ))}
          <IconButton size="small" aria-label={`quitar punto de control ${i + 1}`}
            onClick={() => set('ffd_points', pts.filter((_, j) => j !== i))}>
            <Delete fontSize="small" sx={{ color: '#888' }} />
          </IconButton>
        </Box>
      ))}
      <Button size="small" startIcon={<Add />} sx={{ alignSelf: 'flex-start' }}
        onClick={() => set('ffd_points', [...pts, { i: 1, j: 1, k: 1, dx: 0, dy: 0, dz: 1 }])}>
        Punto de control
      </Button>
    </Box>
  );
}

function MorphRow({ m, i, cad, onChange, onDelete }) {
  const set = (k, v) => onChange({ ...m, [k]: v });
  return (
    <Box sx={{ border: '1px solid #333', borderRadius: 1, p: 1, display: 'flex', flexDirection: 'column', gap: 1 }}>
      <Box sx={{ display: 'flex', gap: 1, alignItems: 'center' }}>
        <TextField {...tf} label="Nombre" value={m.label ?? ''} sx={{ flex: 1 }}
          onChange={(e) => set('label', e.target.value)} inputProps={{ ...tf.inputProps, 'aria-label': `Nombre ${i + 1}` }} />
        <TextField {...tf} type="number" label="Valor [mm]" value={m.amount_mm ?? ''} sx={{ width: 110 }}
          onChange={(e) => set('amount_mm', num(e.target.value))}
          inputProps={{ ...tf.inputProps, 'aria-label': `Valor ${i + 1}` }} />
        <IconButton size="small" onClick={onDelete} aria-label={`Eliminar parámetro ${i + 1}`}>
          <Delete fontSize="small" sx={{ color: '#888' }} />
        </IconButton>
      </Box>
      <FormControl size="small" fullWidth>
        <InputLabel sx={{ color: '#888' }}>Movimiento</InputLabel>
        <Select value={m.kind || 'normal'} label="Movimiento" sx={{ color: '#fff', fontSize: 12 }}
          onChange={(e) => set('kind', e.target.value)}>
          {KINDS.map(([v, l]) => <MenuItem key={v} value={v}>{l}</MenuItem>)}
        </Select>
      </FormControl>
      {m.kind === 'ffd' && <FFDFields m={m} set={set} />}
      {m.kind === 'curve' && (
        <>
          <PointList props={m} setProp={set} k="curve_points" title="Puntos de la curva [mm]" min={2} />
          <TextField {...tf} type="number" label="Radio de influencia [mm]" value={m.radius_mm ?? ''}
            inputProps={{ ...tf.inputProps, 'aria-label': `Radio ${i + 1}` }}
            onChange={(e) => set('radius_mm', num(e.target.value))} />
          <Typography sx={{ color: '#888', fontSize: 11 }}>Dirección (vacía = normal de la cara)</Typography>
        </>
      )}
      {(m.kind === 'translate' || m.kind === 'curve') && (
        <Box sx={{ display: 'flex', gap: 1 }}>
          {['dx', 'dy', 'dz'].map((k) => (
            <TextField key={k} {...tf} type="number" label={k} value={m[k] ?? ''}
              onChange={(e) => set(k, num(e.target.value))} />
          ))}
        </Box>
      )}
      {m.kind !== 'ffd' && (cad
        ? <FaceSelector entityIds={m.entity_ids} onChange={(ids) => set('entity_ids', ids)} required />
        : <FaceSetInput label="Caras que se mueven" value={m.face_set} onChange={(v) => set('face_set', v)} />)}
    </Box>
  );
}

/** Feature constraints kept while morphing + the assembly clearance switch. */
export function MorphConstraints({ props, setProp, cad }) {
  const list = props.morph_constraints || [];
  const update = (l) => setProp('morph_constraints', l.length ? l : null);
  const setRow = (i, k, v) => update(list.map((c, j) => (j === i ? { ...c, [k]: v } : c)));
  return (
    <Box data-testid="morph-constraints" sx={{ display: 'flex', flexDirection: 'column', gap: 0.75 }}>
      <Typography sx={{ color: '#888', fontSize: 11 }}>
        Restricciones de rasgo (se cumplen a primer orden; el run informa de la desviación medida)
      </Typography>
      {list.map((c, i) => (
        <Box key={i} sx={{ border: '1px solid #333', borderRadius: 1, p: 0.75, display: 'flex', flexDirection: 'column', gap: 0.5 }}>
          <Box sx={{ display: 'flex', gap: 0.5, alignItems: 'center' }}>
            <Select size="small" value={c.kind || 'hole'} sx={{ color: '#fff', fontSize: 12, flex: 1 }}
              inputProps={{ 'aria-label': `restricción ${i + 1}` }}
              onChange={(e) => setRow(i, 'kind', e.target.value)}>
              {CONSTRAINTS.map(([v, l]) => <MenuItem key={v} value={v}>{l}</MenuItem>)}
            </Select>
            <IconButton size="small" aria-label={`quitar restricción ${i + 1}`}
              onClick={() => update(list.filter((_, j) => j !== i))}>
              <Delete fontSize="small" sx={{ color: '#888' }} />
            </IconButton>
          </Box>
          {cad
            ? <FaceSelector entityIds={c.entity_ids} onChange={(ids) => setRow(i, 'entity_ids', ids)} required />
            : <FaceSetInput label="Caras" value={c.face_set} onChange={(v) => setRow(i, 'face_set', v)} />}
        </Box>
      ))}
      <Button size="small" startIcon={<Add />} sx={{ alignSelf: 'flex-start' }}
        onClick={() => update([...list, { label: `r${list.length + 1}`, kind: 'hole' }])}>
        Añadir restricción
      </Button>
      <FormControlLabel
        control={<Checkbox size="small" checked={!!props.morph_keep_clearances}
          inputProps={{ 'aria-label': 'conservar holguras' }}
          onChange={(e) => setProp('morph_keep_clearances', e.target.checked || null)} />}
        label={<Typography sx={{ color: '#ccc', fontSize: 12 }}>
          Conservar holguras del ensamblaje (las piezas apoyadas siguen a la que se mueve)</Typography>} />
      {props.morph_keep_clearances && (
        <TextField {...tf} type="number" label="Distancia de contacto [mm] (vacía = automática)"
          value={props.morph_clearance_tol_mm ?? ''}
          onChange={(e) => setProp('morph_clearance_tol_mm', num(e.target.value))} />
      )}
    </Box>
  );
}

export default function MorphFields({ props, setProp, cad }) {
  const morphs = props.morphs || [];
  const update = (list) => setProp('morphs', list.length ? list : null);
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1 }}>
      <Typography sx={{ color: '#ccc', fontSize: 12, fontWeight: 600 }}>Parámetros geométricos (morphing)</Typography>
      <Typography sx={{ color: '#777', fontSize: 11 }}>
        Cambian la geometría moviendo la malla, sin volver a mallar. Normal: positivo añade material (la cara sale,
        un agujero se cierra). Valor 0 = geometría original; el ROM puede variarlos.
      </Typography>
      {morphs.map((m, i) => (
        <MorphRow key={i} m={m} i={i} cad={cad}
          onChange={(v) => update(morphs.map((x, j) => (j === i ? v : x)))}
          onDelete={() => update(morphs.filter((_, j) => j !== i))} />
      ))}
      <Button size="small" startIcon={<Add />} sx={{ alignSelf: 'flex-start' }}
        onClick={() => update([...morphs, { label: `p${morphs.length + 1}`, kind: 'normal', amount_mm: 0 }])}>
        Añadir parámetro
      </Button>
      {morphs.length > 0 && (
        <Box>
          <Typography sx={{ color: '#888', fontSize: 11, mb: 0.5 }}>
            Caras fijas (opcional; por defecto, las que no tocan las caras movidas)
          </Typography>
          {cad
            ? <FaceSelector entityIds={props.morph_anchor_ids} onChange={(ids) => setProp('morph_anchor_ids', ids)} />
            : <FaceSetInput label="Caras fijas" value={props.morph_anchors}
                onChange={(v) => setProp('morph_anchors', v)} />}
        </Box>
      )}
      {morphs.length > 0 && <MorphConstraints props={props} setProp={setProp} cad={cad} />}
    </Box>
  );
}
