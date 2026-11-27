/**
 * TemplatesPanel — FASE 11.10: study templates and batches.
 *
 * «Guardar como plantilla»: the active study (nodes, edges) with the chosen parameters (exploration candidates) and,
 * for CAD studies, the faces its conditions use (slots, with their geometric signatures). A template is applied to
 * other parts: «Comprobar caras» maps every slot onto each geometry of the batch (confidence, ambiguous slots flagged:
 * those variants are not built until the faces are chosen by hand in the API / SDK). «Lanzar lote» = one study + one
 * run per variant; the table follows the runs and shows their metrics; each study opens in the editor.
 */
import React, { useEffect, useState } from 'react';
import {
  Box, Typography, Button, Alert, Chip, Select, MenuItem, TextField, Checkbox, IconButton, LinearProgress,
  Table, TableBody, TableHead, TableRow, TableCell, Tooltip,
} from '@mui/material';
import { Add, Delete, PlayArrow, FactCheck, Save, OpenInNew } from '@mui/icons-material';
import useTemplateStore from '../../stores/templateStore';
import useDesignStore from '../../stores/designStore';

const label = { color: '#bbb', fontSize: 12 };
const cell = { color: '#ddd', fontSize: 11, py: 0.25, px: 0.5, borderColor: '#333' };
const input = { '& .MuiInputBase-input': { color: '#fff', fontSize: 12, py: 0.5 } };
const fmt = (v, d = 4) => (v == null || !Number.isFinite(Number(v)) ? '—' : Number(Number(v).toPrecision(d)));
export const STATUS = {
  created: 'Creado', queued: 'En cola', running: 'Calculando', done: 'Hecho', failed: 'Error',
  rejected: 'Rechazado', mapping_failed: 'Caras sin asignar', invalid: 'No válido',
};
const COLOR = { done: 'success', failed: 'error', rejected: 'error', mapping_failed: 'warning', invalid: 'error' };

function SaveTemplate({ graphId }) {
  const { candidates, busy, createTemplate } = useTemplateStore();
  const [name, setName] = useState('');
  const [chosen, setChosen] = useState([]);
  return (
    <Box sx={{ mb: 1.5, p: 1, border: '1px solid #333', borderRadius: 1 }}>
      <Typography sx={{ ...label, mb: 0.5 }}>Guardar el estudio activo como plantilla</Typography>
      <TextField size="small" fullWidth placeholder="Nombre de la plantilla" value={name}
        onChange={(e) => setName(e.target.value)} sx={{ ...input, mb: 0.5 }} inputProps={{ 'aria-label': 'nombre' }} />
      <Typography sx={{ ...label, fontSize: 11 }}>Parámetros de la plantilla (se pueden variar en cada variante)</Typography>
      <Box sx={{ maxHeight: 130, overflow: 'auto' }}>
        {candidates.map((p) => (
          <Box key={p.id} sx={{ display: 'flex', alignItems: 'center' }}>
            <Checkbox size="small" sx={{ p: 0.25 }} checked={chosen.includes(p.id)}
              onChange={(e) => setChosen(e.target.checked ? [...chosen, p.id] : chosen.filter((x) => x !== p.id))} />
            <Typography sx={{ color: '#ccc', fontSize: 11 }}>
              {p.node_label} · {p.label} = {fmt(p.nominal * (p.display_scale || 1))} {p.display_unit}
            </Typography>
          </Box>
        ))}
        {!candidates.length && <Typography sx={{ color: '#777', fontSize: 11 }}>Sin parámetros numéricos.</Typography>}
      </Box>
      <Button size="small" variant="outlined" startIcon={<Save />} disabled={!name.trim() || !graphId || busy}
        onClick={async () => { if (await createTemplate(graphId, name.trim(), '', chosen)) { setName(''); setChosen([]); } }}
        sx={{ mt: 0.5, fontSize: 11 }}>
        Guardar plantilla
      </Button>
    </Box>
  );
}

function MatchSummary({ m }) {
  if (!m) return null;
  if (m.error) return <Chip size="small" color="error" label={m.error} sx={{ fontSize: 10 }} />;
  const bad = (m.slots || []).filter((s) => !s.ok);
  const minConf = Math.min(...(m.slots || []).map((s) => s.confidence ?? 1));
  return (
    <Tooltip title={(m.slots || []).map((s) => `${s.label}: ${s.ok ? 'ok' : s.ambiguous ? 'ambigua' : 'dudosa'} `
      + `(${fmt(s.confidence * 100, 3)} %) → caras ${s.faces.join(', ')}`).join('\n')}>
      <Chip size="small" color={bad.length ? 'warning' : 'success'} sx={{ fontSize: 10 }}
        label={bad.length ? `${bad.length} grupo(s) de caras sin asignar` : `caras ok · ${fmt(minConf * 100, 3)} %`} />
    </Tooltip>
  );
}

function Variants() {
  const { template, rows, geometries, matches, addRow, removeRow, setRow, setValue } = useTemplateStore();
  const params = template.parameters || [];
  const cad = template.kind === 'cad';
  return (
    <Table size="small" sx={{ mb: 1 }}>
      <TableHead>
        <TableRow>
          <TableCell sx={cell}>Variante</TableCell>
          {cad && <TableCell sx={cell}>Pieza</TableCell>}
          {params.map((p) => <TableCell key={p.id} sx={cell}>{p.label} [{p.display_unit}]</TableCell>)}
          <TableCell sx={cell} />
        </TableRow>
      </TableHead>
      <TableBody>
        {rows.map((r, i) => (
          <TableRow key={i}>
            <TableCell sx={cell}>
              <TextField size="small" value={r.label} onChange={(e) => setRow(i, { label: e.target.value })} sx={input} />
            </TableCell>
            {cad && (
              <TableCell sx={cell}>
                <Select size="small" value={r.geometry_id || ''} onChange={(e) => setRow(i, { geometry_id: e.target.value })}
                  sx={{ color: '#fff', fontSize: 11, minWidth: 110 }} inputProps={{ 'aria-label': `pieza ${i + 1}` }}>
                  {geometries.map((g) => <MenuItem key={g.id} value={g.id} sx={{ fontSize: 12 }}>{g.name} v{g.version}</MenuItem>)}
                </Select>
                <Box sx={{ mt: 0.25 }}><MatchSummary m={matches[r.geometry_id]} /></Box>
              </TableCell>
            )}
            {params.map((p) => (
              <TableCell key={p.id} sx={cell}>
                <TextField size="small" type="number" value={r.values[p.id] ?? ''}
                  placeholder={String(fmt(p.default * (p.display_scale || 1)))}
                  onChange={(e) => setValue(i, p.id, e.target.value)} sx={{ ...input, width: 80 }} />
              </TableCell>
            ))}
            <TableCell sx={cell}>
              <IconButton size="small" onClick={() => removeRow(i)} disabled={rows.length < 2} aria-label="quitar variante">
                <Delete sx={{ fontSize: 15 }} />
              </IconButton>
            </TableCell>
          </TableRow>
        ))}
        <TableRow>
          <TableCell sx={cell} colSpan={3 + params.length}>
            <Button size="small" startIcon={<Add />} onClick={addRow} sx={{ fontSize: 11 }}>Añadir variante</Button>
          </TableCell>
        </TableRow>
      </TableBody>
    </Table>
  );
}

export function BatchTable({ batch }) {
  const loadGraph = useDesignStore((s) => s.loadGraph);
  if (!batch) return null;
  const items = batch.items || [];
  const done = items.filter((i) => ['done', 'failed', 'rejected', 'mapping_failed', 'invalid'].includes(i.status)).length;
  return (
    <Box data-testid="batch-table">
      <Typography sx={{ ...label, mb: 0.5 }}>{batch.name} · {done}/{items.length}</Typography>
      {batch.status !== 'done' && <LinearProgress variant="determinate" value={(100 * done) / Math.max(items.length, 1)} sx={{ mb: 0.5 }} />}
      <Table size="small">
        <TableHead>
          <TableRow>
            {['Variante', 'Estado', '|u| máx [mm]', 'σvM máx [MPa]', 'Masa [kg]', 'FS', ''].map((h) => (
              <TableCell key={h} sx={cell}>{h}</TableCell>
            ))}
          </TableRow>
        </TableHead>
        <TableBody>
          {items.map((it, k) => (
            <TableRow key={k}>
              <TableCell sx={cell}>{it.label}</TableCell>
              <TableCell sx={cell}>
                <Tooltip title={it.error || ''}>
                  <Chip size="small" label={STATUS[it.status] || it.status} color={COLOR[it.status] || 'default'} sx={{ fontSize: 10 }} />
                </Tooltip>
              </TableCell>
              <TableCell sx={cell}>{fmt(it.metrics?.max_u_mm)}</TableCell>
              <TableCell sx={cell}>{fmt(it.metrics?.max_vm_mpa)}</TableCell>
              <TableCell sx={cell}>{fmt(it.metrics?.mass_kg)}</TableCell>
              <TableCell sx={cell}>{fmt(it.metrics?.safety_factor, 3)}</TableCell>
              <TableCell sx={cell}>
                {it.graph_id && (
                  <IconButton size="small" aria-label={`abrir ${it.label}`} onClick={() => loadGraph(it.graph_id)}>
                    <OpenInNew sx={{ fontSize: 14 }} />
                  </IconButton>
                )}
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </Box>
  );
}

export default function TemplatesPanel({ graphId }) {
  const { templates, template, batch, error, busy, load, select, deleteTemplate, checkFaces, launch, stop, set } =
    useTemplateStore();
  useEffect(() => { load(graphId); return stop; }, [graphId, load, stop]);
  return (
    <Box sx={{ p: 1 }}>
      {error && <Alert severity="error" onClose={() => set({ error: null })} sx={{ mb: 1, fontSize: 12 }}>{error}</Alert>}
      <SaveTemplate graphId={graphId} />
      <Typography sx={{ ...label, mb: 0.5 }}>Plantillas</Typography>
      <Box sx={{ display: 'flex', gap: 0.5, flexWrap: 'wrap', mb: 1 }}>
        {templates.map((t) => (
          <Chip key={t.id} size="small" label={`${t.name}${t.kind === 'cad' ? ' · CAD' : ''}`}
            color={template?.id === t.id ? 'primary' : 'default'} onClick={() => select(t.id)}
            onDelete={() => deleteTemplate(t.id)} sx={{ fontSize: 11 }} />
        ))}
        {!templates.length && <Typography sx={{ color: '#777', fontSize: 11 }}>Todavía no hay plantillas.</Typography>}
      </Box>
      {template && (
        <Box>
          <Typography sx={{ color: '#888', fontSize: 11, mb: 0.5 }}>
            {template.n_nodes} nodos ({template.node_types.join(', ')})
            {template.kind === 'cad' && ` · ${template.slots.length} grupo(s) de caras: ${template.slots.map((s) => s.label).join('; ')}`}
          </Typography>
          <Variants />
          <Box sx={{ display: 'flex', gap: 1 }}>
            {template.kind === 'cad' && (
              <Button size="small" variant="outlined" startIcon={<FactCheck />} onClick={checkFaces} sx={{ fontSize: 11 }}>
                Comprobar caras
              </Button>
            )}
            <Button size="small" variant="contained" startIcon={<PlayArrow />} disabled={busy}
              onClick={() => launch(`Lote · ${template.name}`)} sx={{ fontSize: 11 }}>
              Lanzar lote
            </Button>
          </Box>
          <Box sx={{ mt: 1 }}><BatchTable batch={batch} /></Box>
        </Box>
      )}
    </Box>
  );
}
