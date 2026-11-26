/**
 * Assembly review (FASE 11.4): bolt proposals from coaxial holes of the CAD assembly and the body pairs in contact.
 * Bolts → one CONNECTOR «bolt» per accepted proposal (POST /api/design/assembly/<g>/bolts). Pairs → the user picks
 * tie / contact / nothing per pair; the dialog writes one CONNECTOR tie (auto + `pairs`) and one contact node per
 * friction value (auto + `pairs`, `friction`), reusing the nodes it created before (`review: true`).
 */
import React, { useEffect, useState } from 'react';
import axios from 'axios';
import {
  Alert, Box, Button, Checkbox, Dialog, DialogActions, DialogContent, DialogTitle, LinearProgress, MenuItem, Select,
  Tab, Table, TableBody, TableCell, TableHead, TableRow, Tabs, TextField, Typography,
} from '@mui/material';
import useDesignStore from '../../stores/designStore';

const cell = { color: '#ccc', borderColor: '#333', fontSize: 11, py: 0.3, px: 0.75 };
const f1 = (v, d = 3) => (v == null ? '—' : Number(Number(v).toPrecision(d)));
const err = (e) => e.response?.data?.error || e.message;

/** Pair rows + choices → CONNECTOR node property sets (exported for the test). */
export function pairNodes(pairs, choice) {
  const side = (p, i) => (p.entity_ids?.[i]?.length ? p.entity_ids[i] : p.face_sets[i].slice(0, 1));
  const tie = [];
  const contact = {};
  pairs.forEach((p, k) => {
    const c = choice[k] || { kind: 'tie', mu: 0 };
    const pr = [side(p, 0), side(p, 1)];
    if (c.kind === 'tie') tie.push(pr);
    else if (c.kind === 'contact') (contact[String(Number(c.mu) || 0)] ||= []).push(pr);
  });
  const out = [];
  if (tie.length) out.push({ label: 'Tie (revisión de ensamblaje)', properties: { connector_type: 'tie', tie_mode: 'auto', pairs: tie, review: true } });
  Object.entries(contact).forEach(([mu, prs]) => out.push({
    label: `Contacto μ ${mu} (revisión de ensamblaje)`,
    properties: { connector_type: 'contact', tie_mode: 'auto', pairs: prs, friction: Number(mu), review: true },
  }));
  return out;
}

function Bolts({ graphId, onDone }) {
  const [data, setData] = useState(null);
  const [sel, setSel] = useState({});
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    axios.get(`/api/design/assembly/${graphId}/bolts`).then((r) => {
      setData(r.data);
      setSel(Object.fromEntries(r.data.proposals.map((p, i) => [i, { on: !p.exists, preload: p.preload_kN }])));
    }).catch((e) => setError(err(e)));
  }, [graphId]);
  if (error) return <Alert severity="warning" sx={{ fontSize: 12 }}>{error}</Alert>;
  if (!data) return <LinearProgress />;
  const props = data.proposals;
  const chosen = props.map((p, i) => ({ ...p, preload_kN: Number(sel[i]?.preload) || 0 })).filter((_, i) => sel[i]?.on);
  const create = async () => {
    setBusy(true);
    try {
      await axios.post(`/api/design/assembly/${graphId}/bolts`, { proposals: chosen });
      onDone(`${chosen.length} tornillo${chosen.length > 1 ? 's' : ''} añadido${chosen.length > 1 ? 's' : ''} al estudio.`);
    } catch (e) { setError(err(e)); }
    setBusy(false);
  };
  return (
    <Box data-testid="assembly-bolts">
      {props.length === 0 && <Typography sx={{ color: '#aaa', fontSize: 12 }}>
        No hay agujeros coaxiales entre sólidos distintos en la geometría.</Typography>}
      {props.length > 0 && (
        <Table size="small">
          <TableHead><TableRow>
            {['', 'Tornillo', 'Tipo', 'Agujero Ø', 'Agarre', 'Sólidos', 'Pretensado [kN]'].map((h) => <TableCell key={h} sx={cell}>{h}</TableCell>)}
          </TableRow></TableHead>
          <TableBody>
            {props.map((p, i) => (
              <TableRow key={i} data-testid="bolt-row">
                <TableCell sx={cell}><Checkbox size="small" checked={!!sel[i]?.on} inputProps={{ 'aria-label': `usar ${p.label}` }}
                  onChange={(e) => setSel({ ...sel, [i]: { ...sel[i], on: e.target.checked } })} /></TableCell>
                <TableCell sx={cell}>{p.label}{p.exists ? ' (ya existe)' : ''}</TableCell>
                <TableCell sx={cell}>{p.kind === 'tapped' ? 'roscado' : 'pasante'}</TableCell>
                <TableCell sx={cell}>{f1(p.hole_diameter_mm)} mm</TableCell>
                <TableCell sx={cell}>{f1(p.grip_mm)} mm</TableCell>
                <TableCell sx={cell}>{p.solids.join(', ')}</TableCell>
                <TableCell sx={cell}>
                  <TextField size="small" type="number" value={sel[i]?.preload ?? ''} sx={{ width: 80 }}
                    inputProps={{ style: { color: '#fff', fontSize: 11 }, 'aria-label': `pretensado ${p.label}` }}
                    onChange={(e) => setSel({ ...sel, [i]: { ...sel[i], preload: e.target.value } })} />
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      )}
      <Typography variant="caption" sx={{ color: '#777', display: 'block', mt: 1 }}>
        Métrica ISO por el agujero de paso (ISO 273) o el de roscar; arandela ≈ 2 d; pretensado sugerido 0.7·Rp0.2·As
        de la clase 8.8. Se crean tornillos viga con acoplamiento rígido en el asiento de cabeza y tuerca.
      </Typography>
      <Button sx={{ mt: 1 }} variant="contained" size="small" disabled={!chosen.length || busy} onClick={create}>
        Crear {chosen.length} tornillo{chosen.length === 1 ? '' : 's'}
      </Button>
    </Box>
  );
}

function Pairs({ graphId, onDone }) {
  const [data, setData] = useState(null);
  const [choice, setChoice] = useState({});
  const [error, setError] = useState(null);
  const nodes = useDesignStore((s) => s.graphData?.nodes);
  const addNode = useDesignStore((s) => s.addNode);
  const updateNode = useDesignStore((s) => s.updateNode);
  useEffect(() => {
    axios.get(`/api/design/assembly/${graphId}/pairs`).then((r) => {
      setData(r.data);
      setChoice(Object.fromEntries(r.data.pairs.map((_, i) => [i, { kind: 'tie', mu: 0.2 }])));
    }).catch((e) => setError(err(e)));
  }, [graphId]);
  if (error) return <Alert severity="warning" sx={{ fontSize: 12 }}>{error}</Alert>;
  if (!data) return <LinearProgress />;
  const apply = async () => {
    const want = pairNodes(data.pairs, choice);
    const old = (nodes || []).filter((n) => n.data?.node_type === 'CONNECTOR' && n.data?.properties?.review);
    for (let i = 0; i < want.length; i += 1) {
      const w = want[i];
      const prev = old.find((n) => n.data.properties.connector_type === w.properties.connector_type
        && (w.properties.connector_type === 'tie' || n.data.properties.friction === w.properties.friction));
      if (prev) {
        await updateNode(prev.id, { label: w.label, properties: { ...prev.data.properties, ...w.properties } });
      } else {
        await addNode('CONNECTOR', w.label, { x: 620, y: 60 + 70 * i }, w.properties);
      }
    }
    onDone(`${want.length} nodo${want.length === 1 ? '' : 's'} de unión escrito${want.length === 1 ? '' : 's'}.`);
  };
  return (
    <Box data-testid="assembly-pairs">
      <Typography sx={{ color: '#aaa', fontSize: 12, mb: 1 }}>
        {data.n_bodies} cuerpos, {data.pairs.length} parejas en contacto en la malla del estudio.
      </Typography>
      <Table size="small">
        <TableHead><TableRow>
          {['Cuerpos', 'Sólidos CAD', 'Área', 'Holgura máx.', 'Unión', 'μ'].map((h) => <TableCell key={h} sx={cell}>{h}</TableCell>)}
        </TableRow></TableHead>
        <TableBody>
          {data.pairs.map((p, i) => (
            <TableRow key={i} data-testid="pair-row">
              <TableCell sx={cell}>{p.bodies.join(' ↔ ')}</TableCell>
              <TableCell sx={cell}>{(p.solids || []).map((s) => s ?? '—').join(' ↔ ') || '—'}</TableCell>
              <TableCell sx={cell}>{f1(p.area_mm2, 4)} mm²</TableCell>
              <TableCell sx={cell}>{f1(p.max_gap_mm)} mm</TableCell>
              <TableCell sx={cell}>
                <Select size="small" value={choice[i]?.kind || 'tie'} sx={{ color: '#fff', fontSize: 11 }}
                  inputProps={{ 'aria-label': `unión ${i + 1}` }}
                  onChange={(e) => setChoice({ ...choice, [i]: { ...choice[i], kind: e.target.value } })}>
                  <MenuItem value="tie">Tie (pegado)</MenuItem>
                  <MenuItem value="contact">Contacto</MenuItem>
                  <MenuItem value="none">Nada</MenuItem>
                </Select>
              </TableCell>
              <TableCell sx={cell}>
                {choice[i]?.kind === 'contact' && (
                  <TextField size="small" type="number" value={choice[i]?.mu ?? 0} sx={{ width: 64 }}
                    inputProps={{ style: { color: '#fff', fontSize: 11 }, 'aria-label': `μ ${i + 1}` }}
                    onChange={(e) => setChoice({ ...choice, [i]: { ...choice[i], mu: e.target.value } })} />
                )}
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
      <Button sx={{ mt: 1 }} variant="contained" size="small" disabled={!data.pairs.length} onClick={apply}>
        Escribir uniones
      </Button>
    </Box>
  );
}

export default function AssemblyReviewDialog({ open, onClose, graphId }) {
  const [tab, setTab] = useState(0);
  const [msg, setMsg] = useState(null);
  const loadGraph = useDesignStore((s) => s.loadGraph);
  const done = (m) => { setMsg(m); if (tab === 0) loadGraph(graphId); };
  return (
    <Dialog open={open} onClose={onClose} maxWidth="md" fullWidth
      PaperProps={{ sx: { bgcolor: '#1e1e1e', color: '#eee' } }}>
      <DialogTitle sx={{ fontSize: 15 }}>Revisión del ensamblaje</DialogTitle>
      <DialogContent>
        <Tabs value={tab} onChange={(_, v) => { setTab(v); setMsg(null); }} sx={{ mb: 1 }}>
          <Tab label="Tornillos" sx={{ fontSize: 12 }} />
          <Tab label="Contactos entre cuerpos" sx={{ fontSize: 12 }} />
        </Tabs>
        {msg && <Alert severity="success" sx={{ fontSize: 12, mb: 1 }}>{msg}</Alert>}
        {open && tab === 0 && <Bolts graphId={graphId} onDone={done} />}
        {open && tab === 1 && <Pairs graphId={graphId} onDone={done} />}
      </DialogContent>
      <DialogActions><Button onClick={onClose}>Cerrar</Button></DialogActions>
    </Dialog>
  );
}
