// FASE 11.15: unified input validation — evaluator of the node input schema served by
// GET /api/design/graph/input-schema. Same semantics as app/design/services/inputs/schema.py
// (parity fixture tests/fixtures/input_rules_cases.json, checked by inputRules.test.js and tests/test_inputs.py).
import axios from 'axios';

const NUM_RE = /^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$/;

export const absent = (v) => v === null || v === undefined || v === '';

export function asNumber(v) {
  let x;
  if (typeof v === 'boolean') return null;
  if (typeof v === 'number') x = v;
  else if (typeof v === 'string') {
    if (!NUM_RE.test(v.trim())) return null;
    x = Number(v.trim());
  } else return null;
  return Number.isFinite(x) ? x : null;
}

const fmt = (x) => (typeof x === 'number' ? Number(x.toPrecision(6)).toString() : String(x));
const OPS = [['gt', '>'], ['ge', '≥'], ['lt', '<'], ['le', '≤']];

export function checkField(rule, v) {
  const t = rule.type;
  if (t === 'number' || t === 'integer') {
    const x = asNumber(v);
    if (x === null) return 'debe ser un número';
    if (t === 'integer' && !Number.isInteger(x)) return 'debe ser un número entero';
    for (const [op, txt] of OPS) {
      if (!(op in rule)) continue;
      const b = rule[op];
      const ok = op === 'gt' ? x > b : op === 'ge' ? x >= b : op === 'lt' ? x < b : x <= b;
      if (!ok) return `debe ser ${txt} ${fmt(b)}`;
    }
    return null;
  }
  if (t === 'enum') {
    // Python: 1 == 1.0 and '1' != 1; JS strict equality gives the same for JSON values
    if (typeof v !== 'boolean' && rule.values.some((x) => x === v)) return null;
    const shown = [...new Set(rule.values.map(String))];
    return `valor no permitido (${shown.join(', ')})`;
  }
  if (t === 'bool') return typeof v === 'boolean' ? null : 'debe ser sí / no';
  if (t === 'string') return typeof v === 'string' ? null : 'debe ser texto';
  if (t === 'vec3') {
    if (!Array.isArray(v) || v.length !== 3 || v.some((c) => asNumber(c) === null)) {
      return 'debe tener 3 componentes numéricas';
    }
    if (v.every((c) => asNumber(c) === 0)) return 'no puede ser el vector nulo';
    return null;
  }
  if (t === 'list') return Array.isArray(v) ? null : 'debe ser una lista';
  return null;
}

export function rulesFor(schema, nodeType, props) {
  const node = schema?.nodes?.[nodeType];
  if (!node) return { fields: {}, cross: [], discError: null, node: null };
  const fields = { ...(node.fields || {}) };
  let cross = [...(node.cross || [])];
  let discError = null;
  const disc = node.discriminator;
  if (disc) {
    const val = absent(props[disc]) ? node.default : props[disc];
    const variant = node.variants[val];
    if (!variant) {
      discError = `«${val}» no es un tipo válido (${Object.keys(node.variants).map(String).sort().join(', ')})`;
    } else {
      Object.assign(fields, variant.fields || {});
      cross = cross.concat(variant.cross || []);
    }
  }
  return { fields, cross, discError, node };
}

const crossOk = (op, a, b) => ({ gt: a > b, ge: a >= b, lt: a < b, le: a <= b, ne: a !== b }[op]);

/** Errors [{key, label, message}] of a node's properties; mode 'save' | 'complete' (+ required). */
export function validateNode(schema, nodeType, props = {}, mode = 'save') {
  const p = props || {};
  const { fields, cross, discError, node } = rulesFor(schema, nodeType, p);
  const out = [];
  if (discError) out.push({ key: node.discriminator, label: 'Tipo', message: discError });
  for (const [key, rule] of Object.entries(fields)) {
    const v = p[key];
    if (absent(v)) {
      if (mode === 'complete' && rule.required) out.push({ key, label: rule.label, message: 'es obligatorio' });
      continue;
    }
    const msg = checkField(rule, v);
    if (msg) out.push({ key, label: rule.label, message: msg });
  }
  const bad = new Set(out.map((e) => e.key));
  for (const c of cross) {
    const a = p[c.a];
    const b = 'value' in c ? c.value : p[c.b];
    if (absent(a) || absent(b) || bad.has(c.a) || bad.has(c.b)) continue;
    const xa = asNumber(a);
    const xb = asNumber(b);
    if (xa === null || xb === null) continue;
    if (!crossOk(c.op, xa, xb)) out.push({ key: c.a, label: fields[c.a]?.label ?? c.a, message: c.message });
  }
  return out;
}

const STARTS = ['La ', 'El ', 'Los '];
export const errorText = (e) => (STARTS.some((s) => e.message.startsWith(s)) ? e.message : `${e.label} ${e.message}`);

/** {key: message} for helper texts. */
export const errorMap = (errors) => Object.fromEntries((errors || []).map((e) => [e.key, errorText(e)]));

let cached = null;
let pending = null;
/** The schema, fetched once per session (null until loaded or when the server is unreachable). */
export function loadInputSchema() {
  if (cached) return Promise.resolve(cached);
  if (!pending) {
    pending = axios.get('/api/design/graph/input-schema')
      .then((r) => { cached = r.data; return cached; })
      .catch(() => { pending = null; return null; });
  }
  return pending;
}
export const getInputSchema = () => cached;
export const _setInputSchemaForTests = (s) => { cached = s; };
