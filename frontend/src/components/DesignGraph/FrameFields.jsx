/** FASE 11.9: conceptual frames without CAD — Timoshenko beams (section library, rigid / hinged / semi-rigid ends),
 *  superelements of solid components (Guyan / Craig–Bampton) and «paso a sólido». */
import React, { useMemo, useState } from 'react';
import axios from 'axios';
import {
  Box, Button, Chip, FormControl, FormControlLabel, IconButton, InputLabel, MenuItem, Select, Switch, TextField,
  Typography,
} from '@mui/material';
import DeleteOutlineIcon from '@mui/icons-material/DeleteOutline';
import useDesignStore from '../../stores/designStore';

const range = (a, b, s) => Array.from({ length: Math.floor((b - a) / s) + 1 }, (_, i) => a + i * s);
export const CATALOG = [
  ...[100, 120, 140, 160, 180, 200, 220, 240, 270, 300, 330, 360, 400, 450, 500, 600].map((n) => `IPE${n}`),
  ...range(100, 300, 20).map((n) => `HEA${n}`),
  ...range(100, 300, 20).map((n) => `HEB${n}`),
];

export const SECTION_TYPES = [
  ['catalog', 'Perfil laminado (IPE / HEA / HEB)'], ['rect', 'Rectangular macizo'], ['rhs', 'Tubo rectangular'],
  ['circle', 'Redondo macizo'], ['chs', 'Tubo circular'], ['i', 'Perfil I armado'], ['generic', 'Propiedades directas'],
];
export const SECTION_DIMS = {
  rect: [['b', 'b'], ['h', 'h']], rhs: [['b', 'b'], ['h', 'h'], ['t', 't']], circle: [['d', 'Ø']],
  chs: [['d', 'Ø'], ['t', 't']], i: [['h', 'h'], ['b', 'b'], ['tw', 'tw'], ['tf', 'tf'], ['r', 'r']],
  generic: [['A', 'A [cm²]'], ['Iy', 'Iy [cm⁴]'], ['Iz', 'Iz [cm⁴]'], ['J', 'J [cm⁴]']],
};
export const ENDS = [['rigid', 'Rígido'], ['hinge', 'Articulado'], ['semi_rigid', 'Semirrígido']];

const tf = {
  size: 'small', inputProps: { style: { color: '#fff', fontSize: 12 } }, InputLabelProps: { style: { color: '#888' } },
};
const sel = { color: '#fff', fontSize: 12 };

/** GEOMETRY props of the study when it is a frame, else null. */
export function useFrame() {
  const nodes = useDesignStore((s) => s.graphData.nodes);
  return useMemo(() => {
    const g = nodes.find((n) => n.data?.node_type === 'GEOMETRY');
    const p = g?.data?.properties || {};
    return p.shape === 'frame' ? p : null;
  }, [nodes]);
}

function NumCell({ label, value, onChange, width = 70 }) {
  return (
    <TextField {...tf} type="number" label={label} value={value ?? ''} sx={{ width }}
      inputProps={{ ...tf.inputProps, 'aria-label': label }}
      onChange={(e) => onChange(e.target.value === '' ? undefined : Number(e.target.value))} />
  );
}

function SmallSelect({ label, value, options, onChange, width = 110 }) {
  return (
    <FormControl size="small" sx={{ width }}>
      <InputLabel sx={{ color: '#888', fontSize: 12 }}>{label}</InputLabel>
      <Select value={value ?? ''} label={label} sx={sel} inputProps={{ 'aria-label': label }}
        onChange={(e) => onChange(e.target.value)}>
        {options.map(([v, l]) => <MenuItem key={v} value={v}>{l}</MenuItem>)}
      </Select>
    </FormControl>
  );
}

const nextId = (rows, prefix) => {
  const used = new Set(rows.map((r) => String(r.id)));
  let i = rows.length + 1;
  while (used.has(`${prefix}${i}`)) i += 1;
  return `${prefix}${i}`;
};

/** Plan / elevation sketch of the frame (projection on XZ, XY or YZ). */
export function FrameSketch({ nodes, members, plane = 'xz' }) {
  const [a, b] = plane.split('');
  const pts = Object.fromEntries(nodes.map((n) => [String(n.id), [Number(n[a]) || 0, Number(n[b]) || 0]]));
  const xs = Object.values(pts).map((p) => p[0]);
  const ys = Object.values(pts).map((p) => p[1]);
  if (!xs.length) return null;
  const x0 = Math.min(...xs); const x1 = Math.max(...xs); const y0 = Math.min(...ys); const y1 = Math.max(...ys);
  const span = Math.max(x1 - x0, y1 - y0, 1);
  const W = 260; const H = 150; const pad = 18;
  const s = Math.min((W - 2 * pad) / Math.max(x1 - x0, span * 1e-3), (H - 2 * pad) / Math.max(y1 - y0, span * 1e-3));
  const X = (p) => pad + (p[0] - x0) * s + (W - 2 * pad - (x1 - x0) * s) / 2;
  const Y = (p) => H - pad - (p[1] - y0) * s - (H - 2 * pad - (y1 - y0) * s) / 2;
  return (
    <svg data-testid="frame-sketch" width={W} height={H} style={{ background: '#111', borderRadius: 4 }}>
      {members.map((m) => {
        const pa = pts[String(m.a)]; const pb = pts[String(m.b)];
        if (!pa || !pb) return null;
        return (
          <g key={m.id}>
            <line x1={X(pa)} y1={Y(pa)} x2={X(pb)} y2={Y(pb)} stroke="#4fc3f7" strokeWidth={2} />
            {m.end_a && m.end_a !== 'rigid' && <circle cx={X(pa) + (X(pb) - X(pa)) * 0.08} cy={Y(pa) + (Y(pb) - Y(pa)) * 0.08} r={3} fill="#111" stroke="#ffb74d" />}
            {m.end_b && m.end_b !== 'rigid' && <circle cx={X(pb) + (X(pa) - X(pb)) * 0.08} cy={Y(pb) + (Y(pa) - Y(pb)) * 0.08} r={3} fill="#111" stroke="#ffb74d" />}
          </g>
        );
      })}
      {nodes.map((n) => (
        <g key={n.id}>
          <circle cx={X(pts[String(n.id)])} cy={Y(pts[String(n.id)])} r={3} fill="#fff" />
          <text x={X(pts[String(n.id)]) + 4} y={Y(pts[String(n.id)]) - 4} fill="#aaa" fontSize={9}>{n.id}</text>
        </g>
      ))}
    </svg>
  );
}

function SectionRow({ s, onChange, onDelete }) {
  const type = s.type || (s.name ? 'catalog' : 'rect');
  return (
    <Box sx={{ display: 'flex', gap: 0.5, flexWrap: 'wrap', alignItems: 'center' }}>
      <TextField {...tf} label="Id" value={s.id ?? ''} sx={{ width: 60 }} onChange={(e) => onChange({ ...s, id: e.target.value })} />
      <SmallSelect label="Tipo" value={type} width={150} options={SECTION_TYPES}
        onChange={(v) => onChange({ id: s.id, type: v, ...(v === 'catalog' ? { name: 'IPE200' } : {}) })} />
      {type === 'catalog' ? (
        <SmallSelect label="Perfil" value={s.name || 'IPE200'} options={CATALOG.map((n) => [n, n])} width={100}
          onChange={(v) => onChange({ ...s, name: v })} />
      ) : (SECTION_DIMS[type] || []).map(([k, l]) => (
        <NumCell key={k} label={type === 'generic' ? l : `${l} [mm]`} value={s[k]} width={type === 'generic' ? 80 : 62}
          onChange={(v) => onChange({ ...s, [k]: v })} />
      ))}
      <IconButton size="small" aria-label="Quitar sección" onClick={onDelete}><DeleteOutlineIcon fontSize="small" sx={{ color: '#888' }} /></IconButton>
    </Box>
  );
}

function MemberRow({ m, nodeIds, sectionIds, onChange, onDelete }) {
  const ids = nodeIds.map((n) => [n, n]);
  return (
    <Box sx={{ display: 'flex', gap: 0.5, flexWrap: 'wrap', alignItems: 'center', borderTop: '1px solid #2a2a2a', pt: 0.5 }}>
      <TextField {...tf} label="Id" value={m.id ?? ''} sx={{ width: 56 }} onChange={(e) => onChange({ ...m, id: e.target.value })} />
      <SmallSelect label="Nudo A" value={m.a} options={ids} width={76} onChange={(v) => onChange({ ...m, a: v })} />
      <SmallSelect label="Nudo B" value={m.b} options={ids} width={76} onChange={(v) => onChange({ ...m, b: v })} />
      <SmallSelect label="Sección" value={m.section} options={sectionIds.map((s) => [s, s])} width={84}
        onChange={(v) => onChange({ ...m, section: v })} />
      {['a', 'b'].map((e) => (
        <React.Fragment key={e}>
          <SmallSelect label={`Extremo ${e.toUpperCase()}`} value={m[`end_${e}`] || 'rigid'} options={ENDS} width={106}
            onChange={(v) => onChange({ ...m, [`end_${e}`]: v })} />
          {m[`end_${e}`] === 'semi_rigid' && (
            <NumCell label={`k${e.toUpperCase()} [kN·m/rad]`} value={m[`k_${e}`]} width={96}
              onChange={(v) => onChange({ ...m, [`k_${e}`]: v })} />
          )}
        </React.Fragment>
      ))}
      <IconButton size="small" aria-label="Quitar barra" onClick={onDelete}><DeleteOutlineIcon fontSize="small" sx={{ color: '#888' }} /></IconButton>
    </Box>
  );
}

function SuperelementRow({ s, nodeIds, onChange, onDelete }) {
  const its = s.interfaces || [];
  const setIt = (i, v) => onChange({ ...s, interfaces: its.map((x, j) => (j === i ? v : x)) });
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 0.5, borderTop: '1px solid #2a2a2a', pt: 0.5 }}>
      <Box sx={{ display: 'flex', gap: 0.5, alignItems: 'center' }}>
        <TextField {...tf} label="Nombre" value={s.label ?? ''} sx={{ width: 110 }} onChange={(e) => onChange({ ...s, label: e.target.value })} />
        <TextField {...tf} label="Estudio del componente (id)" value={s.graph_id ?? ''} sx={{ flex: 1 }}
          onChange={(e) => onChange({ ...s, graph_id: e.target.value.trim() })} />
        <NumCell label="Modos CB" value={s.n_modes} width={70} onChange={(v) => onChange({ ...s, n_modes: v })} />
        <IconButton size="small" aria-label="Quitar superelemento" onClick={onDelete}><DeleteOutlineIcon fontSize="small" sx={{ color: '#888' }} /></IconButton>
      </Box>
      {its.map((it, i) => (
        <Box key={i} sx={{ display: 'flex', gap: 0.5, pl: 1 }}>
          <SmallSelect label="Nudo" value={it.frame_node} options={nodeIds.map((n) => [n, n])} width={80}
            onChange={(v) => setIt(i, { ...it, frame_node: v })} />
          <TextField {...tf} label="Caras del componente (conjunto)" value={it.face_set ?? ''} sx={{ flex: 1 }}
            onChange={(e) => setIt(i, { ...it, face_set: e.target.value })} />
          <IconButton size="small" aria-label="Quitar interfaz" onClick={() => onChange({ ...s, interfaces: its.filter((_, j) => j !== i) })}>
            <DeleteOutlineIcon fontSize="small" sx={{ color: '#888' }} />
          </IconButton>
        </Box>
      ))}
      <Button size="small" sx={{ alignSelf: 'flex-start', fontSize: 11 }}
        onClick={() => onChange({ ...s, interfaces: [...its, { frame_node: nodeIds[0], face_set: '' }] })}>+ Interfaz</Button>
    </Box>
  );
}

/** «Paso a sólido»: the frame becomes a CAD part (STEP) in a new version of the study. */
function ToSolid({ graphId }) {
  const [size, setSize] = useState(20);
  const [state, setState] = useState(null);
  const go = async () => {
    setState({ busy: true });
    try {
      const { data } = await axios.post(`/api/design/frame/${graphId}/to-solid`, { mesh_size_mm: size });
      setState({ job: data.job_id });
    } catch (e) {
      setState({ error: e.response?.data?.error || e.message });
    }
  };
  return (
    <Box data-testid="frame-to-solid" sx={{ display: 'flex', gap: 1, alignItems: 'center', flexWrap: 'wrap' }}>
      <NumCell label="Tamaño de elemento [mm]" value={size} width={150} onChange={setSize} />
      <Button size="small" variant="outlined" disabled={!graphId || state?.busy} onClick={go}>Paso a sólido</Button>
      {state?.job && <Typography sx={{ color: '#8bc34a', fontSize: 11 }}>Generando el sólido (trabajo {state.job.slice(0, 8)}): aparecerá como nueva versión.</Typography>}
      {state?.error && <Typography sx={{ color: '#ef5350', fontSize: 11 }}>{state.error}</Typography>}
    </Box>
  );
}

/** GEOMETRY ``shape: 'frame'``: nodes [mm], sections, members, superelements. */
export function FrameGeometryFields({ props, setProp, graphId }) {
  const [plane, setPlane] = useState('xz');
  if (props.shape !== 'frame') return null;
  const nodes = props.frame_nodes || [];
  const sections = props.frame_sections || [];
  const members = props.frame_members || [];
  const supers = props.frame_superelements || [];
  const nodeIds = nodes.map((n) => String(n.id));
  const sectionIds = sections.map((s) => String(s.id));
  const upd = (key, list, i, v) => setProp(key, list.map((x, j) => (j === i ? v : x)));
  const del = (key, list, i) => setProp(key, list.filter((_, j) => j !== i));
  const h = (t) => <Typography sx={{ color: '#aaa', fontSize: 12, mt: 1 }}>{t}</Typography>;
  return (
    <Box data-testid="frame-geometry" sx={{ display: 'flex', flexDirection: 'column', gap: 0.75 }}>
      <Box sx={{ display: 'flex', gap: 1, alignItems: 'flex-start' }}>
        <FrameSketch nodes={nodes} members={members} plane={plane} />
        <SmallSelect label="Vista" value={plane} width={70} options={[['xz', 'XZ'], ['xy', 'XY'], ['yz', 'YZ']]} onChange={setPlane} />
      </Box>
      {h(`Nudos [mm] (${nodes.length})`)}
      {nodes.map((n, i) => (
        <Box key={i} sx={{ display: 'flex', gap: 0.5, alignItems: 'center' }}>
          <TextField {...tf} label="Id" value={n.id ?? ''} sx={{ width: 56 }} onChange={(e) => upd('frame_nodes', nodes, i, { ...n, id: e.target.value })} />
          {['x', 'y', 'z'].map((c) => <NumCell key={c} label={c} value={n[c]} onChange={(v) => upd('frame_nodes', nodes, i, { ...n, [c]: v ?? 0 })} />)}
          <IconButton size="small" aria-label="Quitar nudo" onClick={() => del('frame_nodes', nodes, i)}><DeleteOutlineIcon fontSize="small" sx={{ color: '#888' }} /></IconButton>
        </Box>
      ))}
      <Button size="small" sx={{ alignSelf: 'flex-start', fontSize: 11 }}
        onClick={() => setProp('frame_nodes', [...nodes, { id: nextId(nodes, 'N'), x: 0, y: 0, z: 0 }])}>+ Nudo</Button>
      {h('Secciones')}
      {sections.map((s, i) => (
        <SectionRow key={i} s={s} onChange={(v) => upd('frame_sections', sections, i, v)} onDelete={() => del('frame_sections', sections, i)} />
      ))}
      <Button size="small" sx={{ alignSelf: 'flex-start', fontSize: 11 }}
        onClick={() => setProp('frame_sections', [...sections, { id: nextId(sections, 'S'), type: 'catalog', name: 'IPE200' }])}>+ Sección</Button>
      {h(`Barras (${members.length})`)}
      {members.map((m, i) => (
        <MemberRow key={i} m={m} nodeIds={nodeIds} sectionIds={sectionIds}
          onChange={(v) => upd('frame_members', members, i, v)} onDelete={() => del('frame_members', members, i)} />
      ))}
      <Button size="small" sx={{ alignSelf: 'flex-start', fontSize: 11 }} disabled={nodeIds.length < 2}
        onClick={() => setProp('frame_members', [...members, { id: nextId(members, 'B'), a: nodeIds[0], b: nodeIds[1], section: sectionIds[0] }])}>+ Barra</Button>
      <Box sx={{ display: 'flex', gap: 1, alignItems: 'center' }}>
        <NumCell label="Elementos por barra" value={props.n_div ?? 4} width={130} onChange={(v) => setProp('n_div', v)} />
        <Typography sx={{ color: '#777', fontSize: 11 }}>
          Estática exacta con 1; el modal necesita más. Ejes locales: z = canto «h» de la sección, por defecto Z global
          (X en pilares verticales).
        </Typography>
      </Box>
      {h('Superelementos (componentes sólidos condensados)')}
      {supers.map((s, i) => (
        <SuperelementRow key={i} s={s} nodeIds={nodeIds} onChange={(v) => upd('frame_superelements', supers, i, v)}
          onDelete={() => del('frame_superelements', supers, i)} />
      ))}
      <Button size="small" sx={{ alignSelf: 'flex-start', fontSize: 11 }}
        onClick={() => setProp('frame_superelements', [...supers, { label: `componente ${supers.length + 1}`, interfaces: [], n_modes: 0 }])}>+ Superelemento</Button>
      <Typography sx={{ color: '#777', fontSize: 11 }}>
        Cada interfaz une un nudo con caras del componente (acoplamiento rígido, 6 GDL). Guyan exacto en estática;
        con modos de interfaz fija (Craig–Bampton) también en el modal. La reducción se guarda y se reutiliza.
      </Typography>
      {h('Paso a sólido')}
      <ToSolid graphId={graphId} />
    </Box>
  );
}

function IdChips({ label, options, value, onChange, testid }) {
  const cur = (value || []).map(String);
  return (
    <Box data-testid={testid}>
      <Typography sx={{ color: '#888', fontSize: 11, mb: 0.5 }}>{label}</Typography>
      <Box sx={{ display: 'flex', gap: 0.5, flexWrap: 'wrap' }}>
        {options.map((id) => {
          const on = cur.includes(id);
          return (
            <Chip key={id} size="small" label={id} color={on ? 'primary' : 'default'} variant={on ? 'filled' : 'outlined'}
              onClick={() => onChange(on ? cur.filter((x) => x !== id) : [...cur, id])} />
          );
        })}
      </Box>
    </Box>
  );
}

/** BC of a frame: the supported nodes (bc_type fixed = 6 DOF, pinned = translations, roller_x/y/z). */
export function FrameSupportFields({ frame, props, setProp }) {
  return (
    <IdChips testid="frame-support" label="Nudos apoyados (empotrado = 6 GDL, articulado = desplazamientos)"
      options={(frame.frame_nodes || []).map((n) => String(n.id))} value={props.frame_nodes}
      onChange={(v) => setProp('frame_nodes', v)} />
  );
}

/** LOAD of a frame: force / moment at nodes or a line load on members. */
export function FrameLoadFields({ frame, props, setProp }) {
  const lt = props.load_type || 'force';
  if (lt === 'line_load') {
    return (
      <Box data-testid="frame-load" sx={{ display: 'flex', flexDirection: 'column', gap: 0.5 }}>
        <IdChips label="Barras cargadas (ninguna = todas)" options={(frame.frame_members || []).map((m) => String(m.id))}
          value={props.members} onChange={(v) => setProp('members', v)} />
        <FormControlLabel sx={{ color: '#ccc', '& .MuiTypography-root': { fontSize: 12 } }}
          control={<Switch size="small" checked={!!props.local} onChange={(e) => setProp('local', e.target.checked || undefined)} />}
          label="Dirección en ejes locales de la barra" />
      </Box>
    );
  }
  if (!['force', 'remote_force'].includes(lt)) return null;
  return (
    <Box data-testid="frame-load" sx={{ display: 'flex', flexDirection: 'column', gap: 0.5 }}>
      <IdChips label="Nudos cargados (la fuerza total se reparte)" options={(frame.frame_nodes || []).map((n) => String(n.id))}
        value={props.frame_nodes} onChange={(v) => setProp('frame_nodes', v)} />
      <Box sx={{ display: 'flex', gap: 0.5 }}>
        {['x', 'y', 'z'].map((c) => (
          <NumCell key={c} label={`M${c} [N·m]`} value={props[`moment_${c}`]} width={84} onChange={(v) => setProp(`moment_${c}`, v)} />
        ))}
      </Box>
    </Box>
  );
}

/** Results rows of a frame run. */
export function frameRows(fr) {
  if (!fr) return [];
  const f = (x, d = 3) => Number(x).toPrecision(d);
  const rows = [];
  if (fr.members) {
    rows.push(['Pórtico', `${fr.n_nodes} nudos · ${fr.n_members} barras (${fr.n_elements} elementos Timoshenko)`
      + (fr.mass_kg ? ` · masa ${f(fr.mass_kg)} kg` : '')]);
    rows.push(['Esfuerzos máximos', `N ${f(fr.max_axial_N / 1e3)} kN · M ${f(fr.max_moment_Nm / 1e3)} kN·m · giro `
      + `${f(fr.max_rotation_rad * 1e3)} mrad`]);
    if (fr.max_utilisation != null) {
      const worst = [...fr.members].sort((a, b) => (b.utilisation || 0) - (a.utilisation || 0))[0];
      rows.push(['Aprovechamiento σvM/σy', `${f(fr.max_utilisation * 100)} %${worst ? ` (barra ${worst.id})` : ''}`]);
    }
  }
  (fr.superelements || []).forEach((s) => rows.push([`Superelemento «${s.label}»`,
    `${s.interface_dofs ? `${s.interface_dofs} GDL de interfaz · ` : ''}${s.n_modal ? `${s.n_modal} modos CB · ` : 'Guyan · '}`
    + `${s.n_elements ? `${s.n_elements} elementos · ` : ''}${s.cache_hit ? 'reducción reutilizada' : 'reducción nueva'}`]));
  return rows;
}
