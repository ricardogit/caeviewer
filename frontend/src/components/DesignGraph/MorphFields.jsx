/**
 * Geometric parameters of the study (RBF mesh morphing, fem/morph.py): each one moves a group of faces — offset along
 * the normal (positive adds material: a face moves out, a hole shrinks) or a translation — without re-meshing.
 * Stored on the GEOMETRY node as `morphs` [{label, kind, entity_ids | face_set, dx, dy, dz, amount_mm}] and
 * `morph_anchor_ids` / `morph_anchors` (faces kept fixed; default: the faces that do not touch the moved ones).
 * Parameters with value 0 do not change the study (nor its hash); the ROM can vary them.
 */
import React from 'react';
import {
  Box, Button, FormControl, IconButton, InputLabel, MenuItem, Select, TextField, Typography,
} from '@mui/material';
import { Add, Delete } from '@mui/icons-material';
import FaceSelector from './FaceSelector';

const tf = {
  size: 'small', inputProps: { style: { color: '#fff', fontSize: 12 } }, InputLabelProps: { style: { color: '#888' } },
};
const num = (v) => (v === '' || v == null ? null : Number(v));

function FaceSetInput({ value, onChange, label }) {
  const v = Array.isArray(value) ? value.join(', ') : value || '';
  return (
    <TextField {...tf} fullWidth label={label} value={v} placeholder="tip, z1 (fixed, tip, y0, y1, z0, z1)"
      onChange={(e) => {
        const names = e.target.value.split(',').map((s) => s.trim()).filter(Boolean);
        onChange(names.length ? names : null);
      }} />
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
          <MenuItem value="normal">Desplazar caras según su normal (espesor, radio)</MenuItem>
          <MenuItem value="translate">Trasladar caras (longitud, posición)</MenuItem>
        </Select>
      </FormControl>
      {m.kind === 'translate' && (
        <Box sx={{ display: 'flex', gap: 1 }}>
          {['dx', 'dy', 'dz'].map((k) => (
            <TextField key={k} {...tf} type="number" label={k} value={m[k] ?? ''}
              onChange={(e) => set(k, num(e.target.value))} />
          ))}
        </Box>
      )}
      {cad
        ? <FaceSelector entityIds={m.entity_ids} onChange={(ids) => set('entity_ids', ids)} required />
        : <FaceSetInput label="Caras que se mueven" value={m.face_set} onChange={(v) => set('face_set', v)} />}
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
    </Box>
  );
}
