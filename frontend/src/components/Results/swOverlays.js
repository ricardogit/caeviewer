/**
 * Map overlays of shallow-water results (FASE 10.7): velocity arrows, iso-lines (marching triangles), log scale.
 * Pure helpers over the surface pack (xyz in mm, local UTM frame; tris; nodal values).
 */

/** Species threshold of a concentration field key (c<k>, c<k>_s, c<k>_b, cmax<k>), else null. */
export function fieldThreshold(summary, field) {
  const m = /^x_c(?:max)?(\d+)(?:_[sb])?$/.exec(field || '');
  if (!m) return null;
  const t = summary?.shallow_water?.tracers?.[Number(m[1])];
  return t?.threshold ?? null;
}

/** Concentration-like fields: log scale makes sense (positive, spans decades). */
export function isConcentration(field) {
  return /^x_c(?:max)?\d+(?:_[sb])?$/.test(field || '');
}

/** Velocity component keys for the arrows: depth mean (u, v); 3-D surface / bottom when the field says so. */
export function velocityKeys(pack, field) {
  const has = (k) => Boolean(pack?.[`x_${k}`]);
  if (/_s$/.test(field || '') && has('us')) return ['x_us', 'x_vs'];
  if (/_b$/.test(field || '') && has('ub')) return ['x_ub', 'x_vb'];
  return has('u') && has('v') ? ['x_u', 'x_v'] : null;
}

/** One node per cell of an n×n grid over the bounding box (the first one met): evenly spread arrows. */
export function sampleNodes(xyz, nNodes, n = 28) {
  let x0 = Infinity; let y0 = Infinity; let x1 = -Infinity; let y1 = -Infinity;
  for (let i = 0; i < nNodes; i += 1) {
    const x = xyz[3 * i]; const y = xyz[3 * i + 1];
    if (x < x0) x0 = x; if (x > x1) x1 = x; if (y < y0) y0 = y; if (y > y1) y1 = y;
  }
  const h = Math.max(x1 - x0, y1 - y0) / n || 1;
  const seen = new Set();
  const out = [];
  for (let i = 0; i < nNodes; i += 1) {
    const key = `${Math.floor((xyz[3 * i] - x0) / h)},${Math.floor((xyz[3 * i + 1] - y0) / h)}`;
    if (!seen.has(key)) { seen.add(key); out.push(i); }
  }
  return { nodes: out, spacing: h };
}

/**
 * Arrow line segments (Float32Array of xyz pairs) at the sampled nodes: shaft + two head strokes; the largest
 * speed is drawn `0.9·spacing` long. Returns {positions, vmax}.
 */
export function arrowSegments(xyz, u, v, sample, z = 0, vmaxFixed = null) {
  const { nodes, spacing } = sample;
  let vmax = vmaxFixed || 0;
  if (!vmaxFixed) nodes.forEach((i) => { vmax = Math.max(vmax, Math.hypot(u[i], v[i])); });
  const pos = [];
  if (!(vmax > 0)) return { positions: new Float32Array(0), vmax: 0 };
  const k = (0.9 * spacing) / vmax;
  nodes.forEach((i) => {
    const s = Math.hypot(u[i], v[i]);
    if (!(s > 1e-3 * vmax)) return;
    const x = xyz[3 * i]; const y = xyz[3 * i + 1];
    const dx = u[i] * k; const dy = v[i] * k;
    const tx = x + dx; const ty = y + dy;
    const hl = 0.3 * Math.hypot(dx, dy);
    const ang = Math.atan2(dy, dx);
    pos.push(x, y, z, tx, ty, z);
    [-2.6, 2.6].forEach((da) => {
      pos.push(tx, ty, z, tx + hl * Math.cos(ang + da), ty + hl * Math.sin(ang + da), z);
    });
  });
  return { positions: new Float32Array(pos), vmax };
}

/** Marching triangles: segments of the P1 contour values = level (Float32Array of xyz pairs). */
export function isolineSegments(xyz, tris, values, level, z = 0) {
  const pos = [];
  const nt = tris.length / 3;
  for (let t = 0; t < nt; t += 1) {
    const a = [tris[3 * t], tris[3 * t + 1], tris[3 * t + 2]];
    const d = a.map((i) => values[i] - level);
    const pts = [];
    for (let e = 0; e < 3; e += 1) {
      const p = e; const q = (e + 1) % 3;
      if ((d[p] >= 0) !== (d[q] >= 0)) {
        const s = d[p] / (d[p] - d[q]);
        const i = a[p]; const j = a[q];
        pts.push(xyz[3 * i] + s * (xyz[3 * j] - xyz[3 * i]), xyz[3 * i + 1] + s * (xyz[3 * j + 1] - xyz[3 * i + 1]));
      }
    }
    if (pts.length === 4) pos.push(pts[0], pts[1], z, pts[2], pts[3], z);
  }
  return new Float32Array(pos);
}

/** Log10 colour coordinate over [lo, hi], lo floored at hi·1e-4 (concentrations reach 0 far from the source). */
export function logNormalizer([lo, hi]) {
  const top = hi > 0 ? hi : 1;
  const bot = Math.max(lo > 0 ? lo : 0, top * 1e-4);
  const l0 = Math.log10(bot); const span = Math.log10(top) - l0 || 1;
  return { min: bot, max: top, log: true, t: (x) => (Math.log10(Math.max(x, bot)) - l0) / span };
}

/** GIS export URL of a run (GET /api/design/solver/<run>/export). */
export function exportUrl(runId, format, { field, step, log, level, res, crs } = {}) {
  const p = new URLSearchParams({ format });
  if (field) p.set('field', field.replace(/^x_/, ''));
  if (step != null && format === 'geotiff') p.set('step', String(step));
  if (log) p.set('log', '1');
  if (level != null && Number.isFinite(level) && format === 'kmz') p.set('level', String(level));
  if (res) p.set('res_m', String(res));
  if (crs && format !== 'kmz') p.set('crs', crs);
  return `/api/design/solver/${runId}/export?${p.toString()}`;
}
