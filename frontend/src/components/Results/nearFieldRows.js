/** Results rows of the outfall near field (buoyant jet) and the Elder dispersion of a shallow-water run. */
const f3 = (v) => (v == null || !Number.isFinite(v) ? '—' : Number(v).toPrecision(3));

const REASON = {
  surface: 'superficie', trapped: 'atrapado', bed: 'fondo', length: 'longitud máx.',
};

export function nearFieldRows(w) {
  const rows = [];
  if (w?.dispersion?.model === 'elder') {
    rows.push(['Dispersión', `Elder: D_L = ${f3(w.dispersion.kL)}·H·u*, D_T = ${f3(w.dispersion.kT)}·H·u* según la corriente`]);
  }
  for (const o of w?.outfalls || []) {
    const n = o.near_field;
    if (!n || !n.updates) continue;
    const reasons = Object.entries(n.reasons || {}).map(([k, v]) => `${REASON[k] || k} ${v}`).join(', ');
    rows.push([`Campo cercano ${o.label ?? ''}`.trim(), `dilución ${f3(n.dilution_min)} … ${f3(n.dilution_max)} `
      + `(media ${f3(n.dilution_mean)}) · ${n.updates} cálculos (${reasons}) · avance máx. ${f3(n.offset_max_m)} m · `
      + `ascenso ≤ ${f3(n.rise_time_max_s)} s`]);
    for (const c of n.c_end_min_dilution || []) {
      rows.push([`Fin del campo cercano: ${c.name}`, `${f3(c.c_end)} (efluente ${f3(c.c0)}, dilución mínima)`]);
    }
    const l = n.last || {};
    if (l.z_layer != null) {
      rows.push([`Último chorro ${o.label ?? ''}`.trim(), `${REASON[l.reason] || l.reason} a ${f3(l.z_layer)} m sobre el `
        + `fondo · b ${f3(l.b)} m · Fr₀ ${f3(l.froude0)}`]);
    }
  }
  return rows;
}
