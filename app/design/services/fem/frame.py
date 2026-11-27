"""Frames of Timoshenko beams (FASE 11.9), DB-free.

**Sections** (`section`): rect {b, h} | rhs {b, h, t} | circle {d} | chs {d, t} | i {h, b, tw, tf, r} | generic {A,
Iy, Iz, J, Asy, Asz, cy, cz} | catalog name (IPE 100…600, HEA / HEB 100…300: nominal dimensions h, b, tw, tf, r;
properties computed with the four root fillets, (4 − π) r² each at the web–flange corner). Local axes: x along the
member, z = the section's «h» direction (strong axis bending = about y), y = z × x. Properties: A, Iy, Iz, J (Roark
for the rectangle, Bredt for closed thin walls, Σ b t³/3 for I, + the fillet term of rolled profiles —
ArcelorMittal / ECCS formula, IPE 200 6.92 vs 6.98 cm⁴ tabulated), shear areas Asy / Asz (Cowper κ for rect / circle /
tube, web h·tw and 5/6 of the flanges for I, 2·t·side for boxes), the outline (drawing + fibre stresses) and the
torsion shear factor τ = T·c_t.

**Element**: 12×12 Timoshenko (the bolt beam of FASE 11.4 with Iy ≠ Iz and its own shear areas; φ = 12EI/(G As L²)),
exact nodal values for end loads and uniform distributed loads (fixed-end forces qL/2, qL²/12). Consistent
Euler–Bernoulli mass (translations ρA, torsion ρ(Iy + Iz)): members are split into ``n_div`` elements for modal
accuracy. **Member end releases** (`release_a` / `release_b` {mx, my, mz: k}): k = 0 → hinge, k > 0 → rotational
spring [N·m/rad] (semi-rigid joint): extra element DOFs condensed statically (K_nn − K_ni K_ii⁻¹ K_in, the same for
the fixed-end loads and Guyan for the mass); a member with torsion released at both ends is refused.

**Superelements** (`superelements` [{nodes, K, M?, F?, n_modal}]): a reduced matrix on 6 DOF per frame node (+ modal
coordinates, Craig–Bampton) assembled as is (``superelement.py`` builds and places them).

Loads: node force / moment, member line load [N/m] global (or local with ``local``), gravity (ρ A g on every member).
Supports: frame node + dofs 0..5 (+ values). Output: nodal u (6 DOF), end forces per element (local N, Vy, Vz, T, My,
Mz), internal force diagrams per member, fibre stresses on the section outline (σ = N/A + My z/Iy − Mz y/Iz, τ from
torsion; σvM = √(σ² + 3τ²); transverse shear stress at the neutral axis is reported apart), reactions, a 3-D
surface of the members (outline extruded, deformed with Hermite interpolation) carrying u and σvM for the viewer.
"""
from __future__ import annotations

import math

import numpy as np
import scipy.sparse as sp

FRAME_VERSION = 1


class FrameError(ValueError):
    pass


# ── sections ────────────────────────────────────────────────────────────────

# h, b, tw, tf, r [mm] — nominal (EN 10365)
CATALOG = {
    'IPE100': (100, 55, 4.1, 5.7, 7), 'IPE120': (120, 64, 4.4, 6.3, 7), 'IPE140': (140, 73, 4.7, 6.9, 7),
    'IPE160': (160, 82, 5.0, 7.4, 9), 'IPE180': (180, 91, 5.3, 8.0, 9), 'IPE200': (200, 100, 5.6, 8.5, 12),
    'IPE220': (220, 110, 5.9, 9.2, 12), 'IPE240': (240, 120, 6.2, 9.8, 15), 'IPE270': (270, 135, 6.6, 10.2, 15),
    'IPE300': (300, 150, 7.1, 10.7, 15), 'IPE330': (330, 160, 7.5, 11.5, 18), 'IPE360': (360, 170, 8.0, 12.7, 18),
    'IPE400': (400, 180, 8.6, 13.5, 21), 'IPE450': (450, 190, 9.4, 14.6, 21), 'IPE500': (500, 200, 10.2, 16.0, 21),
    'IPE600': (600, 220, 12.0, 19.0, 24),
    'HEA100': (96, 100, 5.0, 8.0, 12), 'HEA120': (114, 120, 5.0, 8.0, 12), 'HEA140': (133, 140, 5.5, 8.5, 12),
    'HEA160': (152, 160, 6.0, 9.0, 15), 'HEA180': (171, 180, 6.0, 9.5, 15), 'HEA200': (190, 200, 6.5, 10.0, 18),
    'HEA220': (210, 220, 7.0, 11.0, 18), 'HEA240': (230, 240, 7.5, 12.0, 21), 'HEA260': (250, 260, 7.5, 12.5, 24),
    'HEA280': (270, 280, 8.0, 13.0, 24), 'HEA300': (290, 300, 8.5, 14.0, 27),
    'HEB100': (100, 100, 6.0, 10.0, 12), 'HEB120': (120, 120, 6.5, 11.0, 12), 'HEB140': (140, 140, 7.0, 12.0, 12),
    'HEB160': (160, 160, 8.0, 13.0, 15), 'HEB180': (180, 180, 8.5, 14.0, 15), 'HEB200': (200, 200, 9.0, 15.0, 18),
    'HEB220': (220, 220, 9.5, 16.0, 18), 'HEB240': (240, 240, 10.0, 17.0, 21), 'HEB260': (260, 260, 10.0, 17.5, 24),
    'HEB280': (280, 280, 10.5, 18.0, 24), 'HEB300': (300, 300, 11.0, 19.0, 27),
}
SECTION_TYPES = ('rect', 'rhs', 'circle', 'chs', 'i', 'generic', 'catalog')


def _circle(r, n=24):
    t = np.linspace(0, 2 * np.pi, n, endpoint=False)
    return np.column_stack([r * np.cos(t), r * np.sin(t)])


def _rect_outline(b, h):
    return np.array([[-b / 2, -h / 2], [b / 2, -h / 2], [b / 2, h / 2], [-b / 2, h / 2]])


def _fillet(cx, cy, r, a0, a1, n=8):
    return [[cx + r * math.cos(t), cy + r * math.sin(t)] for t in np.linspace(a0, a1, n + 1)]


def _i_outline(h, b, tw, tf, r):
    """I section outline (counter-clockwise) with the four root fillets as arcs of 8 segments (area +0.1 %)."""
    yb, yt = -h / 2 + tf, h / 2 - tf
    w = tw / 2
    pts = [[-b / 2, -h / 2], [b / 2, -h / 2], [b / 2, yb]]
    pts += _fillet(w + r, yb + r, r, -np.pi / 2, -np.pi) if r > 0 else [[w, yb]]
    pts += _fillet(w + r, yt - r, r, np.pi, np.pi / 2) if r > 0 else [[w, yt]]
    pts += [[b / 2, yt], [b / 2, h / 2], [-b / 2, h / 2], [-b / 2, yt]]
    pts += _fillet(-w - r, yt - r, r, np.pi / 2, 0) if r > 0 else [[-w, yt]]
    pts += _fillet(-w - r, yb + r, r, 0, -np.pi / 2) if r > 0 else [[-w, yb]]
    pts.append([-b / 2, yb])
    return pts


def section(sec: dict, nu: float = 0.3) -> dict:
    """Section properties [m, m², m⁴] from a section spec (dimensions in m; catalog names in mm tables)."""
    if not isinstance(sec, dict):
        raise FrameError('Sección no válida.')
    kind = sec.get('type') or ('catalog' if sec.get('name') else None)
    if kind == 'catalog':
        name = str(sec.get('name', '')).upper().replace(' ', '')
        if name not in CATALOG:
            raise FrameError(f'Perfil «{sec.get("name")}» desconocido (IPE 100…600, HEA / HEB 100…300).')
        h, b, tw, tf, r = (v / 1000.0 for v in CATALOG[name])
        p = section({'type': 'i', 'h': h, 'b': b, 'tw': tw, 'tf': tf, 'r': r}, nu)
        return {**p, 'name': name}

    def need(*keys):
        try:
            vals = [float(sec[k]) for k in keys]
        except (KeyError, TypeError, ValueError) as e:
            raise FrameError(f'La sección {kind} necesita {", ".join(keys)}.') from e
        if any(v <= 0 for v in vals):
            raise FrameError(f'Las dimensiones de la sección {kind} deben ser positivas.')
        return vals
    if kind == 'rect':
        b, h = need('b', 'h')
        a_, b_ = max(b, h) / 2, min(b, h) / 2                         # Roark: 2a × 2b, a ≥ b
        q = b_ / a_
        J = a_ * b_ ** 3 * (16 / 3 - 3.36 * q * (1 - q ** 4 / 12))
        tau = 3 / (8 * a_ * b_ ** 2) * (1 + 0.6095 * q + 0.8865 * q ** 2 - 1.8023 * q ** 3 + 0.9100 * q ** 4)
        k = 10 * (1 + nu) / (12 + 11 * nu)
        A = b * h
        return {'type': 'rect', 'A': A, 'Iy': b * h ** 3 / 12, 'Iz': h * b ** 3 / 12, 'J': J, 'Asy': k * A,
                'Asz': k * A, 'tau_T': tau, 'outline': [_rect_outline(b, h)], 'cy': b / 2, 'cz': h / 2}
    if kind == 'rhs':
        b, h, t = need('b', 'h', 't')
        if 2 * t >= min(b, h):
            raise FrameError('Tubo rectangular: el espesor debe ser menor que la mitad del lado.')
        bi, hi = b - 2 * t, h - 2 * t
        A = b * h - bi * hi
        Am = (b - t) * (h - t)
        J = 4 * Am ** 2 * t / (2 * ((b - t) + (h - t)))
        return {'type': 'rhs', 'A': A, 'Iy': (b * h ** 3 - bi * hi ** 3) / 12, 'Iz': (h * b ** 3 - hi * bi ** 3) / 12,
                'J': J, 'Asy': 2 * t * b, 'Asz': 2 * t * h, 'tau_T': 1 / (2 * Am * t),
                'outline': [_rect_outline(b, h), _rect_outline(bi, hi)[::-1]], 'cy': b / 2, 'cz': h / 2}
    if kind == 'circle':
        (d,) = need('d')
        r = d / 2
        I = np.pi * d ** 4 / 64
        k = 6 * (1 + nu) / (7 + 6 * nu)
        A = np.pi * r ** 2
        return {'type': 'circle', 'A': A, 'Iy': I, 'Iz': I, 'J': 2 * I, 'Asy': k * A, 'Asz': k * A,
                'tau_T': r / (2 * I), 'outline': [_circle(r)], 'cy': r, 'cz': r, 'round': True}
    if kind == 'chs':
        d, t = need('d', 't')
        if 2 * t >= d:
            raise FrameError('Tubo circular: el espesor debe ser menor que el radio.')
        ro, ri = d / 2, d / 2 - t
        I = np.pi * (ro ** 4 - ri ** 4) / 4
        m = ri / ro
        k = 6 * (1 + nu) * (1 + m ** 2) ** 2 / ((7 + 6 * nu) * (1 + m ** 2) ** 2 + (20 + 12 * nu) * m ** 2)
        A = np.pi * (ro ** 2 - ri ** 2)
        return {'type': 'chs', 'A': A, 'Iy': I, 'Iz': I, 'J': 2 * I, 'Asy': k * A, 'Asz': k * A,
                'tau_T': ro / (2 * I), 'outline': [_circle(ro), _circle(ri)[::-1]], 'cy': ro, 'cz': ro, 'round': True}
    if kind == 'i':
        h, b, tw, tf = need('h', 'b', 'tw', 'tf')
        r = float(sec.get('r') or 0.0)
        if 2 * tf >= h or tw >= b:
            raise FrameError('Perfil I: alas o alma demasiado gruesas para el canto / el ancho.')
        hw = h - 2 * tf
        af = (4 - np.pi) * r ** 2                                      # 4 fillets of (1 − π/4) r² each
        A = 2 * b * tf + hw * tw + af
        zf = h / 2 - tf - (10 - 3 * np.pi) / (12 - 3 * np.pi) * r     # fillet centroids
        yf = tw / 2 + (10 - 3 * np.pi) / (12 - 3 * np.pi) * r
        Iy = 2 * (b * tf ** 3 / 12 + b * tf * (h / 2 - tf / 2) ** 2) + tw * hw ** 3 / 12 + af * zf ** 2
        Iz = 2 * tf * b ** 3 / 12 + hw * tw ** 3 / 12 + af * yf ** 2
        J = (2 * b * tf ** 3 + hw * tw ** 3) / 3
        if r > 0:                                                      # rolled section with root fillets
            a1 = (-0.042 + 0.2204 * tw / tf + 0.1355 * r / tf - 0.0865 * r * tw / tf ** 2
                  - 0.0725 * tw ** 2 / tf ** 2)
            D1 = ((tf + r) ** 2 + tw * (r + tw / 4)) / (2 * r + tf)
            J = 2 / 3 * b * tf ** 3 + (h - 2 * tf) * tw ** 3 / 3 + 2 * a1 * D1 ** 4 - 0.420 * tf ** 4
        Asz = max(A - 2 * b * tf + (tw + 2 * r) * tf, h * tw)          # EN 1993-1-1 6.2.6 (3) a)
        out = np.array(_i_outline(h, b, tw, tf, r))
        return {'type': 'i', 'A': A, 'Iy': Iy, 'Iz': Iz, 'J': J, 'Asy': 2 * b * tf * 5 / 6, 'Asz': Asz,
                'tau_T': max(tf, tw) / J, 'outline': [out], 'cy': b / 2, 'cz': h / 2}
    if kind == 'generic':
        A, Iy, Iz, J = need('A', 'Iy', 'Iz', 'J')
        cy = float(sec.get('cy') or math.sqrt(Iz / A) * math.sqrt(3))
        cz = float(sec.get('cz') or math.sqrt(Iy / A) * math.sqrt(3))
        return {'type': 'generic', 'A': A, 'Iy': Iy, 'Iz': Iz, 'J': J, 'Asy': float(sec.get('Asy') or 5 / 6 * A),
                'Asz': float(sec.get('Asz') or 5 / 6 * A), 'tau_T': max(cy, cz) / J,
                'outline': [_rect_outline(2 * cy, 2 * cz)], 'cy': cy, 'cz': cz}
    raise FrameError(f'Tipo de sección «{kind}» desconocido ({" | ".join(SECTION_TYPES)}).')


def section_summary(p: dict) -> dict:
    return {k: (float(p[k]) if isinstance(p.get(k), (int, float, np.floating)) else p.get(k))
            for k in ('type', 'name', 'A', 'Iy', 'Iz', 'J', 'Asy', 'Asz', 'cy', 'cz') if k in p}


# ── element ─────────────────────────────────────────────────────────────────

def local_axes(xa, xb, orient=None, roll_deg: float = 0.0) -> np.ndarray:
    """Rows e1 (member), e2 (local y), e3 (local z ≈ ``orient``; default global Z, global X for vertical
    members), rotated by ``roll`` about e1."""
    d = np.asarray(xb, float) - np.asarray(xa, float)
    L = float(np.linalg.norm(d))
    e1 = d / L
    o = np.asarray(orient if orient is not None else [0, 0, 1.0], float)
    if np.linalg.norm(np.cross(o, e1)) < 1e-6 * max(np.linalg.norm(o), 1e-300):
        if orient is not None:
            raise FrameError('La orientación de la sección es paralela a la barra.')
        o = np.array([1.0, 0, 0])
    e2 = np.cross(o, e1)
    e2 /= np.linalg.norm(e2)
    e3 = np.cross(e1, e2)
    if roll_deg:
        c, s = math.cos(math.radians(roll_deg)), math.sin(math.radians(roll_deg))
        e2, e3 = c * e2 + s * e3, -s * e2 + c * e3
    return np.vstack([e1, e2, e3])


def k_local(L, E, G, p) -> np.ndarray:
    k = np.zeros((12, 12))
    ka, kt = E * p['A'] / L, G * p['J'] / L
    for i, j, v in ((0, 0, ka), (0, 6, -ka), (6, 6, ka), (3, 3, kt), (3, 9, -kt), (9, 9, kt)):
        k[i, j] = k[j, i] = v
    for idx, sgn, I, As in (([1, 5, 7, 11], 1.0, p['Iz'], p['Asy']), ([2, 4, 8, 10], -1.0, p['Iy'], p['Asz'])):
        phi = 12 * E * I / (G * As * L ** 2)
        c = E * I / ((1 + phi) * L ** 3)
        b = c * np.array([[12, 6 * L, -12, 6 * L], [6 * L, (4 + phi) * L ** 2, -6 * L, (2 - phi) * L ** 2],
                          [-12, -6 * L, 12, -6 * L], [6 * L, (2 - phi) * L ** 2, -6 * L, (4 + phi) * L ** 2]])
        S = np.diag([1.0, sgn, 1.0, sgn])
        k[np.ix_(idx, idx)] += S @ b @ S
    return k


def m_local(L, rho, p) -> np.ndarray:
    m = np.zeros((12, 12))
    ma, mt = rho * p['A'] * L / 6, rho * (p['Iy'] + p['Iz']) * L / 6
    for (i, j), v in (((0, 6), ma), ((3, 9), mt)):
        m[i, i] += 2 * v
        m[j, j] += 2 * v
        m[i, j] += v
        m[j, i] += v
    c = rho * p['A'] * L / 420
    b = c * np.array([[156, 22 * L, 54, -13 * L], [22 * L, 4 * L ** 2, 13 * L, -3 * L ** 2],
                      [54, 13 * L, 156, -22 * L], [-13 * L, -3 * L ** 2, -22 * L, 4 * L ** 2]])
    for idx, sgn in (([1, 5, 7, 11], 1.0), ([2, 4, 8, 10], -1.0)):
        S = np.diag([1.0, sgn, 1.0, sgn])
        m[np.ix_(idx, idx)] += S @ b @ S
    return m


def f_local(L, q) -> np.ndarray:
    """Equivalent nodal loads of a uniform local load q = (qx, qy, qz) [N/m] (exact for Timoshenko too)."""
    qx, qy, qz = q
    f = np.zeros(12)
    f[[0, 6]] = qx * L / 2
    f[[1, 7]] = qy * L / 2
    f[[2, 8]] = qz * L / 2
    f[5], f[11] = qy * L ** 2 / 12, -qy * L ** 2 / 12                 # v–θz plane
    f[4], f[10] = -qz * L ** 2 / 12, qz * L ** 2 / 12                # w–θy plane (θy = −w')
    return f


_REL = {'mx': 3, 'my': 4, 'mz': 5}


def _condense(k, f, m, releases):
    """Releases {(end 0|1, comp): stiffness} → condensed (k, f, m) + recovery (map, Kii⁻¹, …)."""
    if not releases:
        return k, f, m, None
    rel = sorted(releases.items())
    n = 12 + len(rel)
    K = np.zeros((n, n))
    Fa = np.zeros(n)
    Mm = np.zeros((n, n))
    idx = list(range(12))
    for j, ((end, comp), _) in enumerate(rel):
        idx[6 * end + _REL[comp]] = 12 + j                           # element uses the internal DOF
    idx = np.array(idx)
    K[np.ix_(idx, idx)] += k
    Mm[np.ix_(idx, idx)] += m
    Fa[idx] += f
    for j, ((end, comp), ks) in enumerate(rel):
        a, b = 6 * end + _REL[comp], 12 + j
        ks = float(ks)
        K[a, a] += ks
        K[b, b] += ks
        K[a, b] -= ks
        K[b, a] -= ks
    ni = np.arange(12, n)
    nn = np.arange(12)
    Kii = K[np.ix_(ni, ni)]
    if np.linalg.cond(Kii) > 1e12:
        raise FrameError('Liberaciones que dejan la barra como mecanismo (p. ej. torsión liberada en los dos '
                         'extremos): revisa las articulaciones.')
    Kii_inv = np.linalg.inv(Kii)
    Kin = K[np.ix_(ni, nn)]
    Tm = np.vstack([np.eye(12), -Kii_inv @ Kin])
    kc = K[np.ix_(nn, nn)] - K[np.ix_(nn, ni)] @ Kii_inv @ Kin
    fc = Fa[nn] - K[np.ix_(nn, ni)] @ Kii_inv @ Fa[ni]
    mc = Tm.T @ Mm @ Tm
    return kc, fc, mc, {'idx': idx, 'Kii_inv': Kii_inv, 'Kin': Kin, 'fi': Fa[ni]}


def _sym(a):
    return 0.5 * (a + a.T)


# ── model ──────────────────────────────────────────────────────────────────

class Frame:
    """Assembled frame: ``nodes`` (n, 3) incl. member subdivision nodes, ``elems`` (one per sub-element)."""

    def __init__(self, fr: dict, material: dict):
        E = float(material.get('E') or 0)
        nu = float(material.get('nu') if material.get('nu') is not None else 0.3)
        if E <= 0:
            raise FrameError('El pórtico necesita el módulo de Young del material.')
        self.E, self.nu, self.G = E, nu, E / (2 * (1 + nu))
        self.rho = float(material.get('rho') or 0.0)
        pts = fr.get('nodes') or []
        if len(pts) < 2:
            raise FrameError('El pórtico necesita al menos dos nudos.')
        self.node_ids = [str(p['id']) for p in pts]
        if len(set(self.node_ids)) != len(self.node_ids):
            raise FrameError('Hay nudos del pórtico con el mismo identificador.')
        self.index = {k: i for i, k in enumerate(self.node_ids)}
        X = [np.array([float(p['x']), float(p['y']), float(p['z'])]) for p in pts]
        self.members, self.elems = [], []
        nd_default = int(fr.get('n_div') or 1)
        for mi, mb in enumerate(fr.get('members') or []):
            mid = str(mb.get('id') or f'm{mi + 1}')
            try:
                a, b = self.index[str(mb['a'])], self.index[str(mb['b'])]
            except KeyError as e:
                raise FrameError(f'La barra «{mid}» une un nudo que no existe ({e.args[0]}).') from e
            if a == b:
                raise FrameError(f'La barra «{mid}» empieza y acaba en el mismo nudo.')
            L = float(np.linalg.norm(X[b] - X[a]))
            if L <= 0:
                raise FrameError(f'La barra «{mid}» tiene longitud nula.')
            p = section(mb.get('section') or {}, nu)
            R = local_axes(X[a], X[b], mb.get('orient'), float(mb.get('roll') or 0.0))
            nd = max(1, int(mb.get('n_div') or nd_default))
            chain = [a]
            for k in range(1, nd):
                X.append(X[a] + (X[b] - X[a]) * k / nd)
                chain.append(len(X) - 1)
            chain.append(b)
            rels = {}
            for end, key in ((0, 'release_a'), (1, 'release_b')):
                for comp, kv in (mb.get(key) or {}).items():
                    if comp not in _REL:
                        raise FrameError(f'Liberación «{comp}» no válida en «{mid}» (mx | my | mz).')
                    if kv is None or kv is False:
                        continue
                    kv = 0.0 if kv is True else float(kv)
                    if kv < 0:
                        raise FrameError(f'Rigidez de giro negativa en «{mid}».')
                    rels[(end, comp)] = kv
            if (0, 'mx') in rels and (1, 'mx') in rels and rels[(0, 'mx')] == 0 and rels[(1, 'mx')] == 0:
                raise FrameError(f'La barra «{mid}» tiene la torsión liberada en los dos extremos (mecanismo).')
            first = len(self.elems)
            for k in range(nd):
                er = {(0, c): v for (e, c), v in rels.items() if e == 0 and k == 0}
                er.update({(1, c): v for (e, c), v in rels.items() if e == 1 and k == nd - 1})
                self.elems.append({'i': chain[k], 'j': chain[k + 1], 'L': L / nd, 'p': p, 'R': R, 'member': mi,
                                   's0': k / nd, 's1': (k + 1) / nd, 'rel': er})
            self.members.append({'id': mid, 'a': a, 'b': b, 'L': L, 'p': p, 'R': R, 'elems': range(first, len(self.elems)),
                                 'section': section_summary(p), 'releases': {f'{"ab"[e]}.{c}': v for (e, c), v in rels.items()}})
        if not self.members and not fr.get('superelements'):
            raise FrameError('El pórtico no tiene barras ni superelementos.')
        self.X = np.array(X)
        self.N = len(self.X)
        self.member_index = {m['id']: i for i, m in enumerate(self.members)}
        self.supers = []
        self.n_extra = 0
        for s in fr.get('superelements') or []:
            nodes = [self.index[str(n)] if not isinstance(n, (int, np.integer)) else int(n) for n in s['nodes']]
            nm = int(s.get('n_modal') or 0)
            self.supers.append({**s, 'idx': nodes, 'q0': 6 * self.N + self.n_extra, 'n_modal': nm})
            self.n_extra += nm
        self.ndof = 6 * self.N + self.n_extra

    # ── element matrices in global axes (condensed) ──
    def _elem(self, e, q_local=None, need_m=False):
        L, p = e['L'], e['p']
        k = k_local(L, self.E, self.G, p)
        f = f_local(L, q_local) if q_local is not None else np.zeros(12)
        m = m_local(L, self.rho, p) if need_m else np.zeros((12, 12))
        kc, fc, mc, rec = _condense(k, f, m, e['rel'])
        Tm = np.kron(np.eye(4), e['R'])
        return Tm.T @ kc @ Tm, Tm.T @ fc, Tm.T @ mc @ Tm, rec, Tm

    def _dofs(self, e):
        return np.r_[6 * e['i']: 6 * e['i'] + 6, 6 * e['j']: 6 * e['j'] + 6]

    def line_loads(self, loads: list) -> np.ndarray:
        """Per element uniform local load (n_el, 3) from line loads and gravity."""
        q = np.zeros((len(self.elems), 3))
        for ld in loads:
            if 'line_load' in ld:
                mem = ld.get('members')
                sel = range(len(self.members)) if not mem else [self._member(m) for m in mem]
                w = np.asarray(ld['line_load'], float)
                for mi in sel:
                    for ei in self.members[mi]['elems']:
                        q[ei] += w if ld.get('local') else self.elems[ei]['R'] @ w
            elif 'gravity' in ld:
                g = np.asarray(ld['gravity'], float)
                for ei, e in enumerate(self.elems):
                    q[ei] += e['R'] @ (self.rho * e['p']['A'] * g)
        return q

    def _member(self, m):
        if str(m) not in self.member_index:
            raise FrameError(f'La barra «{m}» no existe.')
        return self.member_index[str(m)]

    def _node(self, n):
        if str(n) not in self.index:
            raise FrameError(f'El nudo «{n}» no existe en el pórtico.')
        return self.index[str(n)]

    def assemble(self, loads: list, need_m: bool = False):
        q = self.line_loads(loads)
        rows, cols, kv, mv = [], [], [], []
        F = np.zeros(self.ndof)
        self.rec = []
        for ei, e in enumerate(self.elems):
            kg, fg, mg, rec, Tm = self._elem(e, q[ei], need_m)
            d = self._dofs(e)
            rows.append(np.repeat(d, 12))
            cols.append(np.tile(d, 12))
            kv.append(_sym(kg).ravel())
            mv.append(_sym(mg).ravel())
            F[d] += fg
            self.rec.append((rec, Tm, q[ei]))
        for s in self.supers:
            d = np.concatenate([np.r_[6 * i: 6 * i + 6] for i in s['idx']] + [np.arange(s['q0'], s['q0'] + s['n_modal'])])
            Ks = np.asarray(s['K'], float)
            if Ks.shape != (len(d), len(d)):
                raise FrameError(f"Superelemento «{s.get('label', '')}»: matriz de tamaño {Ks.shape}, se esperaba "
                                 f'{len(d)}.')
            rows.append(np.repeat(d, len(d)))
            cols.append(np.tile(d, len(d)))
            kv.append(_sym(Ks).ravel())
            Ms = np.asarray(s['M'], float) if (need_m and s.get('M') is not None) else np.zeros_like(Ks)
            mv.append(_sym(Ms).ravel())
            if s.get('F') is not None:
                F[d] += np.asarray(s['F'], float)
        r, c = np.concatenate(rows), np.concatenate(cols)
        K = sp.csr_matrix((np.concatenate(kv), (r, c)), shape=(self.ndof, self.ndof))
        M = sp.csr_matrix((np.concatenate(mv), (r, c)), shape=(self.ndof, self.ndof)) if need_m else None
        for ld in loads:                                         # node forces / moments
            if 'frame_nodes' in ld and ('force' in ld or 'moment' in ld):
                f = np.asarray(ld.get('force') or [0, 0, 0], float)
                mo = np.asarray(ld.get('moment') or [0, 0, 0], float)
                nn = [self._node(n) for n in ld['frame_nodes']]
                share = 1.0 / len(nn) if ld.get('split', True) else 1.0
                for n in nn:
                    F[6 * n: 6 * n + 3] += f * share
                    F[6 * n + 3: 6 * n + 6] += mo * share
        return K, F, M, q

    def dirichlet(self, bcs: list):
        presc = {}
        for bc in bcs:
            nn = [self._node(n) for n in bc.get('frame_nodes') or []]
            offs = [int(d) for d in bc.get('dofs', range(6))]
            vals = list(bc.get('values') or [0.0] * len(offs))
            vals += [0.0] * (len(offs) - len(vals))
            for n in nn:
                for d, v in zip(offs, vals):
                    if not 0 <= d < 6:
                        raise FrameError(f'Grado de libertad {d} fuera de 0..5.')
                    presc[6 * n + d] = float(v)
        if not presc:
            raise FrameError('El pórtico no tiene apoyos.')
        dofs = np.array(sorted(presc), np.int64)
        return dofs, np.array([presc[d] for d in dofs], float)

    # ── recovery ──
    def end_forces(self, U) -> np.ndarray:
        """Local end forces (n_el, 12) = forces the nodes exert on each element (k u − f_eq, releases recovered)."""
        out = np.zeros((len(self.elems), 12))
        for ei, e in enumerate(self.elems):
            rec, Tm, q = self.rec[ei]
            ul = Tm @ U[self._dofs(e)]
            k = k_local(e['L'], self.E, self.G, e['p'])
            f = f_local(e['L'], q)
            if rec is not None:
                xi = rec['Kii_inv'] @ (rec['fi'] - rec['Kin'] @ ul)
                ue = np.concatenate([ul, xi])[rec['idx']]
            else:
                ue = ul
            out[ei] = k @ ue - f
        return out

    def internal(self, fe, n_pts=5) -> list:
        """Per element: stations x ∈ [0, L] and N, Vy, Vz, T, My, Mz (left part, cut face normal +x)."""
        res = []
        for ei, e in enumerate(self.elems):
            q = self.rec[ei][2]
            x = np.linspace(0, e['L'], n_pts)
            Fa, ma = fe[ei, :3], fe[ei, 3:6]
            S = -Fa[None, :] - np.outer(x, q)
            My = -ma[1] - x * Fa[2] - q[2] * x ** 2 / 2
            Mz = -ma[2] + x * Fa[1] + q[1] * x ** 2 / 2
            T = -ma[0] * np.ones_like(x)
            res.append({'x': x, 'N': S[:, 0], 'Vy': S[:, 1], 'Vz': S[:, 2], 'T': T, 'My': My, 'Mz': Mz})
        return res

    def fibre_stress(self, p, N, My, Mz, T, y, z):
        """σ, τ (torsion), σvM at outline points (y, z) for internal forces at one station."""
        s = N / p['A'] + My * z / p['Iy'] - Mz * y / p['Iz']
        t = np.abs(T) * p['tau_T'] * (np.hypot(y, z) / max(p['cy'], 1e-300) if p.get('round') else 1.0)
        return s, t, np.sqrt(s ** 2 + 3 * t ** 2)


def solve(fr: dict, material: dict, bcs: list, loads: list) -> dict:
    """Static linear solve → u (N, 6), reactions, end forces, diagrams, stresses, summary pieces."""
    import scipy.sparse.linalg as spla
    m = Frame(fr, material)
    K, F, _, q = m.assemble(loads)
    dofs, vals = m.dirichlet(bcs)
    free = np.setdiff1d(np.arange(m.ndof), dofs)
    U = np.zeros(m.ndof)
    U[dofs] = vals
    rhs = F[free] - K[free][:, dofs] @ vals
    Kff = K[free][:, free].tocsc()
    try:
        U[free] = spla.splu(Kff).solve(rhs)
    except RuntimeError as e:
        raise FrameError('El pórtico es un mecanismo (matriz singular): faltan apoyos o hay demasiadas '
                         'articulaciones.') from e
    if not np.all(np.isfinite(U)):
        raise FrameError('Solución no finita: el pórtico es un mecanismo.')
    R = K @ U - F
    Rn = np.zeros(m.ndof)
    Rn[dofs] = R[dofs]
    resid = float(np.linalg.norm(R[free]) / max(np.linalg.norm(F), np.abs(Rn).max(), 1e-300))
    mech = np.abs(Kff @ U[free] - rhs).max() > 1e-6 * max(np.abs(rhs).max(), 1e-300)
    if mech or resid > 1e-6:
        raise FrameError('El pórtico es un mecanismo o está mal condicionado (residuo '
                         f'{resid:.1e}): revisa apoyos y articulaciones.')
    fe = m.end_forces(U)
    return {'model': m, 'U': U, 'F': F, 'R': Rn, 'end_forces': fe, 'q': q, 'residual': resid,
            'diagrams': m.internal(fe)}


def modal(fr: dict, material: dict, bcs: list, n_modes: int = 6):
    import scipy.linalg as sl
    m = Frame(fr, material)
    if m.rho <= 0:
        raise FrameError('El análisis modal necesita la densidad del material.')
    K, _, M, _ = m.assemble([], need_m=True)
    dofs, _ = m.dirichlet(bcs) if bcs else (np.zeros(0, np.int64), None)
    free = np.setdiff1d(np.arange(m.ndof), dofs)
    Kf, Mf = K[free][:, free], M[free][:, free]
    if len(free) <= 2000:
        lam, V = sl.eigh(Kf.toarray(), Mf.toarray())
    else:
        import scipy.sparse.linalg as spla
        lam, V = spla.eigsh(Kf.tocsc(), k=min(n_modes, len(free) - 2), M=Mf.tocsc(), sigma=-1e-6, which='LM',
                            v0=np.ones(len(free)))
    order = np.argsort(lam)[:n_modes]
    lam, V = np.maximum(lam[order], 0.0), V[:, order]
    Phi = np.zeros((m.ndof, len(lam)))
    Phi[free] = V
    return m, lam, Phi, M


# ── drawing surface ────────────────────────────────────────────────────────

def _hermite(xi, L):
    """Cubic Hermite shape functions (w-type) at xi ∈ [0, 1]."""
    return (1 - 3 * xi ** 2 + 2 * xi ** 3, L * (xi - 2 * xi ** 2 + xi ** 3), 3 * xi ** 2 - 2 * xi ** 3,
            L * (-xi ** 2 + xi ** 3))


def surface(m: Frame, U: np.ndarray, diagrams: list | None, n_st: int = 5):
    """Members drawn as the section outline extruded along each element (n_st stations), deformed with Hermite
    interpolation + the section rotation; → nodes (k, 3), triangles, u (k, 3), σvM (k,), element of each vertex."""
    XS, TS, US, VS, EL = [], [], [], [], []
    off = 0
    for ei, e in enumerate(m.elems):
        R, L, p = e['R'], e['L'], e['p']
        xa = m.X[e['i']]
        ul = np.kron(np.eye(4), R) @ U[np.r_[6 * e['i']: 6 * e['i'] + 6, 6 * e['j']: 6 * e['j'] + 6]]
        xi = np.linspace(0, 1, n_st)
        h1, h2, h3, h4 = _hermite(xi, L)
        dh1, dh2, dh3, dh4 = ((-6 * xi + 6 * xi ** 2) / L, 1 - 4 * xi + 3 * xi ** 2, (6 * xi - 6 * xi ** 2) / L,
                              -2 * xi + 3 * xi ** 2)
        u_ax = (1 - xi) * ul[0] + xi * ul[6]
        v = h1 * ul[1] + h2 * ul[5] + h3 * ul[7] + h4 * ul[11]
        w = h1 * ul[2] - h2 * ul[4] + h3 * ul[8] - h4 * ul[10]
        tx = (1 - xi) * ul[3] + xi * ul[9]
        tz = dh1 * ul[1] + dh2 * ul[5] + dh3 * ul[7] + dh4 * ul[11]      # rotation from the deflection slope
        ty = -(dh1 * ul[2] - dh2 * ul[4] + dh3 * ul[8] - dh4 * ul[10])
        for loop in p['outline']:
            nl = len(loop)
            y, z = loop[:, 0], loop[:, 1]
            for k in range(n_st):
                pos = xa + R[0] * (xi[k] * L) + R[1][None, :] * y[:, None] + R[2][None, :] * z[:, None]
                # displacement of the section point: centroid motion + θ × r (local)
                dl = np.column_stack([u_ax[k] + ty[k] * z - tz[k] * y, v[k] - tx[k] * z + 0 * y, w[k] + tx[k] * y])
                XS.append(pos)
                US.append(dl @ R)
                if diagrams is not None:
                    d = diagrams[ei]
                    xk = xi[k] * L
                    f = {c: np.interp(xk, d['x'], d[c]) for c in ('N', 'My', 'Mz', 'T')}
                    VS.append(m.fibre_stress(p, f['N'], f['My'], f['Mz'], f['T'], y, z)[2])
                else:
                    VS.append(np.zeros(nl))
                EL.append(np.full(nl, ei))
            for k in range(n_st - 1):
                for a in range(nl):
                    b = (a + 1) % nl
                    p0, p1 = off + k * nl + a, off + k * nl + b
                    q0, q1 = p0 + nl, p1 + nl
                    TS.append([p0, p1, q1])
                    TS.append([p0, q1, q0])
            off += n_st * nl
    return (np.vstack(XS), np.array(TS, np.int64), np.vstack(US), np.concatenate(VS), np.concatenate(EL))
