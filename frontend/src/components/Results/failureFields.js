/**
 * Failure criterion of the study (post/failure.py, GET /api/design/post/runs/<run>/failure): the equivalent stress,
 * safety factor and fatigue life arrive in /surface pack order and are added to the pack as extra fields
 * (x_feq, x_fsf, x_flife | x_flife_h) + header.failure (summary rows).
 */
import { fmt } from './resultsField';

export const CRITERION_SHORT = {
  von_mises: 'von Mises', tresca: 'Tresca', max_principal: 'σ principal', coulomb_mohr: 'Coulomb–Mohr',
  fatigue: 'fatiga',
};
const FAILURE_KEYS = ['feq', 'fsf', 'flife', 'flife_h'];
const SF_CAP = 10;
const LIFE_INF = 10;            // log10: infinite life drawn as 10¹⁰

function f32(values, fill, cap = Infinity) {
  const out = new Float32Array(values.length);
  values.forEach((v, i) => { out[i] = v == null ? fill : Math.min(v, cap); });
  return out;
}

/** New pack with the failure fields merged (same nodes as the pack, else unchanged + error). */
export function withFailure(pack, data) {
  if (!pack || !data) return pack;
  const header = { ...pack.header };
  if (data.error) return { ...pack, header: { ...header, failure: { error: data.error } } };
  const s = data.surface;
  if (!s || s.eq_mpa.length !== pack.nNodes) return pack;
  const name = CRITERION_SHORT[data.criterion] || data.criterion;
  const extra = (header.extra_fields || []).filter((m) => !FAILURE_KEYS.includes(m.key));
  const add = [
    ['feq', `σ equivalente (${name})`, 'MPa', f32(s.eq_mpa, 0)],
    ['fsf', `Factor de seguridad (${name}, ≤ ${SF_CAP})`, '', f32(s.sf, SF_CAP, SF_CAP)],
  ];
  if (s.log10_life) add.push(['flife', 'log₁₀ vida a fatiga [ciclos] (10 = infinita)', '', f32(s.log10_life, LIFE_INF)]);
  if (s.log10_life_h) add.push(['flife_h', 'log₁₀ vida a fatiga [h]', '', f32(s.log10_life_h, LIFE_INF)]);
  const arrays = {};
  add.forEach(([key, label, unit, arr]) => {
    extra.push({ key, label, unit });
    arrays[`x_${key}`] = { data: arr, shape: [arr.length] };
  });
  const { surface, ...summary } = data;
  return { ...pack, ...arrays, header: { ...header, extra_fields: extra, failure: summary } };
}

function life(c) {
  if (c == null || !Number.isFinite(c)) return 'infinita';
  return c >= 1e4 ? `${c.toExponential(2)} ciclos` : `${fmt(c)} ciclos`;
}

export function failureRows(f) {
  if (!f) return [];
  if (f.error) return [['Criterio de fallo', f.error]];
  const rows = [
    ['Criterio de fallo', `${f.label} · límite ${f.limit_label} ${fmt(f.limit_mpa)} MPa`],
    ['σ equivalente máx.', `${fmt(f.max_eq_mpa)} MPa en (${(f.point_mm || []).map((v) => fmt(v)).join(', ')}) mm`],
    ['Factor de seguridad mín.', fmt(f.safety_factor)],
  ];
  const fat = f.fatigue;
  if (fat) {
    const en = fat.endurance || {};
    const m = en.marin || {};
    rows.push(['Límite de fatiga', `Se ${fmt(en.se / 1e6)} MPa = Se' ${fmt(en.se_prime / 1e6)} MPa`
      + `${en.estimated ? ' (0.5·σu)' : ''} × ka ${fmt(m.ka)} · kb ${fmt(m.kb)} · kc ${fmt(m.kc)} · kd ${fmt(m.kd)}`
      + ` · ke ${fmt(m.ke)}`]);
    if (fat.mode === 'cycle') {
      rows.push(['Ciclo de carga', `R = ${fmt(fat.R)} · ${fat.method}`]);
      rows.push(['Vida mínima', life(fat.min_life_cycles)]);
      if (fat.yield_factor != null) rows.push(['Fluencia en el 1.er ciclo', `n = ${fmt(fat.yield_factor)}`]);
    } else {
      rows.push(['Fatiga aleatoria (Dirlik)', `daño ${fmt(fat.max_damage)} en ${fmt(fat.duration_h)} h`
        + ` (Rayleigh ${fmt(fat.rayleigh_damage)}) · k = ${fmt(fat.sn_exponent_k)}`]);
      rows.push(['Vida mínima', Number.isFinite(fat.min_life_h) ? `${fmt(fat.min_life_h)} h` : 'infinita']);
    }
  }
  return rows;
}
