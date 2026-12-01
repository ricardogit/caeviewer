"""Near-field dilution of an outfall: round buoyant jet integral model (FASE 10.4, DB-free).

Top-hat profiles along the jet axis (arc length s), Boussinesq, ambient = depth profiles of velocity (horizontal), T
and S given as a function of the height above the bed. Fluxes: volume Q = π b² V, momentum M = Q u (total velocity,
ambient included), scalars Q·T, Q·S; dilution = Q / Q₀ (flux-averaged). Entrainment velocity (Lee & Cheung 1990: the
larger of the two mechanisms):

* shear  E_s = α |V − u_a·e|, α = α_j + α₂ sinφ / F_l² clipped to [α_j, α_p] (CorJet form, Jirka 2004), F_l² =
  ΔU² / (g′ b): top-hat α_j = 0.055·√2 (jet), α_p = 0.083·√2 (plume; Gaussian values × √2), α₂ chosen so that the
  pure plume, whose F_l² = 5 / (8 α) in the top-hat MTT solution, gets exactly α_p;
* forced E_f = β |u_a − (u_a·e) e| with β 0.6: in the bent-over limit b = β z and z = (3 / (2β²))^⅓ F^⅓ x^⅔ / u_a
  (Briggs' 2/3 law, coefficient 1.6 for F = buoyancy flux / π).

dQ/ds = 2π b E, dM/ds = (dQ/ds) u_a + π b² g′ ẑ, d(QT)/ds = (dQ/ds) T_a(z), dx/ds = u / |u|. The jet ends when its top
reaches the surface, when it reaches its maximum rise in a stratified ambient (trapped: the neutral level is where g′
changed sign), when a dense jet reaches the bed, or after ``s_max``. Decay in the near field (minutes) is ignored.
"""
from __future__ import annotations

import math

import numpy as np
from scipy.integrate import solve_ivp

G = 9.81
ALPHA_J = 0.055 * math.sqrt(2.0)
ALPHA_P = 0.083 * math.sqrt(2.0)
ALPHA_2 = (ALPHA_P - ALPHA_J) * 5.0 / (8.0 * ALPHA_P)
BETA_F = 0.6
MAX_TRAJ = 200
TOP_FRAC = 1e-4


class NearFieldError(ValueError):
    pass


def unit(angle_deg: float, azimuth_deg: float) -> np.ndarray:
    """Port direction: ``angle`` above the horizontal, ``azimuth`` = direction of the horizontal part, degrees
    clockwise from north (y)."""
    a, z = math.radians(angle_deg), math.radians(azimuth_deg)
    return np.array([math.cos(a) * math.sin(z), math.cos(a) * math.cos(z), math.sin(a)])


def uniform_ambient(u=0.0, v=0.0, T=15.0, S=35.0):
    return lambda z: (float(u), float(v), float(T), float(S))


def profile_ambient(zc, u, v, T, S):
    """Linear interpolation of layer-centre values (heights above the bed ``zc`` increasing), held beyond the ends."""
    zc = np.asarray(zc, float)
    cols = [np.asarray(a, float) for a in (u, v, T, S)]

    def amb(z):
        return tuple(float(np.interp(z, zc, c)) for c in cols)
    return amb


def jet(Q0: float, d0: float, *, depth: float, eos, ambient, T0: float, S0: float, angle_deg: float = 90.0,
        azimuth_deg: float = 0.0, height: float = 0.0, s_max: float | None = None, rtol: float = 1e-8,
        alpha_const: float | None = None) -> dict:
    """Integrate one round buoyant jet. ``depth`` = water depth [m] (surface at z = depth above the bed), ``eos(T, S)``
    → ρ, ``ambient(z)`` → (u, v, T, S). Returns the end state (dilution, offset, height, radius, reason) and a
    trajectory (≤ 200 points). ``alpha_const`` = fixed shear entrainment (MTT checks)."""
    if not (Q0 > 0 and d0 > 0 and depth > 0):
        raise NearFieldError('Campo cercano: caudal, diámetro de la boquilla y calado deben ser positivos.')
    if not 0 <= height < depth:
        raise NearFieldError(f'Campo cercano: la boquilla ({height:g} m sobre el fondo) debe estar bajo la superficie '
                             f'(calado {depth:.3g} m).')
    e0 = unit(angle_deg, azimuth_deg)
    V0 = Q0 / (math.pi * d0 * d0 / 4)
    ua0 = np.array(ambient(height)[:2] + (0.0,))
    u0 = V0 * e0 + ua0
    y0 = np.r_[0.0, 0.0, height, Q0, Q0 * u0, Q0 * T0, Q0 * S0]
    rho_e0 = float(eos(T0, S0))
    rho_a0 = float(eos(*ambient(height)[2:]))
    up = rho_e0 < rho_a0
    s_max = float(s_max if s_max is not None else 50.0 * depth + 100.0)

    def state(y):
        Q = y[3]
        u = y[4:7] / Q
        V = float(np.linalg.norm(u))
        b = math.sqrt(Q / (math.pi * max(V, 1e-12)))
        ua_, va_, Ta, Sa = ambient(y[2])
        ra = float(eos(Ta, Sa))
        r = float(eos(y[7] / Q, y[8] / Q))
        return Q, u, V, b, np.array([ua_, va_, 0.0]), Ta, Sa, G * (ra - r) / ra

    peak = [abs(y0[6])]

    def rhs(s, y):
        peak[0] = max(peak[0], abs(y[6]))
        Q, u, V, b, ua, Ta, Sa, gp = state(y)
        e = u / max(V, 1e-12)
        dus = V - float(ua @ e)
        fl2 = dus * dus / max(abs(gp) * b, 1e-300)
        al = ALPHA_J + ALPHA_2 * e[2] * math.copysign(1.0, gp) / fl2 if gp != 0 else ALPHA_J
        al = min(max(al, ALPHA_J), ALPHA_P) if alpha_const is None else alpha_const
        Es = al * abs(dus)
        Ef = BETA_F * float(np.linalg.norm(ua - (ua @ e) * e))
        dQ = 2 * math.pi * b * max(Es, Ef)
        dM = dQ * ua + math.pi * b * b * gp * np.array([0.0, 0.0, 1.0])
        return np.r_[e, dQ, dM, dQ * Ta, dQ * Sa]

    def bev(s, y):                        # radius for the contact events: V → 0 at the top of a trapped plume makes b
        return min(state(y)[3], 0.5 * s + d0)     # grow without bound; a jet spreads at most ~½ of its length

    def ev_surface(s, y):                 # past its neutral level a trapped plume decelerates and widens (b → ∞
        st = state(y)                     # at the top): only its axis counts there
        return y[2] + (bev(s, y) if st[7] > 0 else 0.0) - depth
    ev_surface.terminal, ev_surface.direction = True, 1

    def ev_bed(s, y):
        return y[2] - bev(s, y)
    ev_bed.terminal, ev_bed.direction = True, -1

    def ev_top(s, y):                     # vertical momentum flux ~ 0: max rise / lowest point (the top-hat solution
        return y[6] - math.copysign(TOP_FRAC * peak[0], y[6] if y[6] else 1.0) if (y[6] > 0) == up else y[6]
    # is singular there — b → ∞ as V → 0 — so stop at TOP_FRAC of the peak vertical momentum flux)
    ev_top.terminal = True
    ev_top.direction = -1 if up else 1

    def ev_neutral(s, y):
        return state(y)[7]
    ev_neutral.terminal = False

    # a rising jet's radius grows without bound at its maximum rise (V → 0): no bed event for it (nor a surface
    # event for a sinking one)
    events = [ev_surface if up else (lambda s, y: 1.0), (lambda s, y: 1.0) if up else ev_bed, ev_top, ev_neutral]
    sol = solve_ivp(rhs, (0.0, s_max), y0, method='RK45', rtol=rtol, atol=1e-12 * max(Q0, 1e-12), events=events,
                    dense_output=True, max_step=max(depth, d0) / 4)
    if sol.status < 0:
        raise NearFieldError(f'Campo cercano: la integración del chorro falló ({sol.message}).')
    yE = sol.y[:, -1]
    sE = float(sol.t[-1])
    reason = 'length'
    for k, nm in ((0, 'surface'), (1, 'bed'), (2, 'trapped')):
        if len(sol.t_events[k]):
            reason = nm
    if reason == 'trapped' and abs(yE[2] - height) < 1e-9 and sE < d0:
        reason = 'length'
    Q, u, V, b, ua, Ta, Sa, gp = state(yE)
    zn = float(sol.y_events[3][0][2]) if len(sol.t_events[3]) else None
    if reason == 'trapped' and zn is not None:            # the radius at the top is singular: the spreading layer
        yn = sol.y_events[3][0]                           # keeps the plume's radius at its neutral level
        b = math.sqrt(yn[3] / (math.pi * max(float(np.linalg.norm(yn[4:7] / yn[3])), 1e-12)))
    ss = np.linspace(0.0, sE, min(MAX_TRAJ, max(int(sE / max(d0, 1e-3)) + 2, 20)))
    Y = sol.sol(ss)
    traj = []
    tt = 0.0
    for i, s_ in enumerate(ss):
        Qi = Y[3, i]
        Vi = float(np.linalg.norm(Y[4:7, i] / Qi))
        if i:
            tt += (s_ - ss[i - 1]) / max(0.5 * (Vi + Vprev), 1e-12)
        Vprev = Vi
        traj.append({'s': float(s_), 'x': float(Y[0, i]), 'y': float(Y[1, i]), 'z': float(Y[2, i]),
                     'b': math.sqrt(Qi / (math.pi * max(Vi, 1e-12))), 'dilution': float(Qi / Q0), 't': tt})
    z_end = float(yE[2])
    return {'dilution': float(Q / Q0), 'x': float(yE[0]), 'y': float(yE[1]), 'z': z_end, 'b': float(b),
            'offset_m': float(math.hypot(yE[0], yE[1])), 's': sE, 'reason': reason, 'travel_time_s': tt,
            'z_neutral': zn, 'z_layer': (zn if (reason == 'trapped' and zn is not None) else z_end),
            'T': float(yE[7] / Q), 'S': float(yE[8] / Q), 'rho': float(eos(yE[7] / Q, yE[8] / Q)),
            'rho_ambient': float(eos(Ta, Sa)), 'V0': V0, 'froude0': V0 / math.sqrt(max(
                G * abs(rho_a0 - rho_e0) / rho_a0 * d0, 1e-300)), 'trajectory': traj}


# ── coupling with the shallow-water / σ-layer models ─────────────────────────

def cell_weights(grid, cell: int, xy, b: float, wet) -> tuple[np.ndarray, np.ndarray]:
    """Cells whose centroid lies within ``b`` of ``xy`` (wet only), area-weighted; at least the wet cell nearest to
    ``xy`` (the port cell when everything else is dry)."""
    d = np.hypot(grid.cen[:, 0] - xy[0], grid.cen[:, 1] - xy[1])
    sel = np.flatnonzero((d <= b) & wet)
    if not len(sel):
        cand = np.flatnonzero(wet)
        sel = np.array([cand[np.argmin(d[cand])]] if len(cand) else [cell])
    w = grid.area[sel] / grid.area[sel].sum()
    return sel.astype(int), w


def layer_weights(s_interfaces, H: float, zc: float, b: float) -> np.ndarray:
    """Share of the slab [zc − b, zc + b] (clipped to the column) falling in each σ layer."""
    zi = np.asarray(s_interfaces, float) * H
    lo, hi = max(zc - b, 0.0), min(zc + b, H)
    if hi <= lo:                                             # thinner than nothing: the layer holding zc
        w = np.zeros(len(zi) - 1)
        w[min(max(int(np.searchsorted(zi, zc, side='right')) - 1, 0), len(w) - 1)] = 1.0
        return w
    w = np.clip(np.minimum(zi[1:], hi) - np.maximum(zi[:-1], lo), 0.0, None)
    return w / w.sum()


class NearFieldSource:
    """Keeps an outfall's far-field placement up to date: every ``update_s`` the jet is integrated in the current
    ambient of the port cell and the source is spread over the cells (and layers) of the plume's end."""

    def __init__(self, cfg: dict, cell: int, xy, Q: float, eos, label=None):
        self.cfg, self.cell, self.xy, self.Q, self.eos, self.label = cfg, int(cell), np.asarray(xy, float), Q, eos, label
        self.update_s = float(cfg.get('update_s') or 600.0)
        self.next_t = -np.inf
        self.history = []
        self.last = None

    def update(self, grid, t, depth, ambient, wet, s_interfaces=None):
        c = self.cfg
        r = jet(self.Q, float(c['diameter']), depth=depth, eos=self.eos, ambient=ambient, T0=float(c['T0']),
                S0=float(c['S0']), angle_deg=float(c.get('angle_deg', 90.0)),
                azimuth_deg=float(c.get('azimuth_deg', 0.0)), height=min(float(c.get('height') or 0.0), 0.9 * depth))
        xy = self.xy + np.array([r['x'], r['y']])
        cells, wc = cell_weights(grid, self.cell, xy, r['b'], wet)
        lw = None
        if s_interfaces is not None:
            Hc = float(depth)
            lw = layer_weights(s_interfaces, Hc, r['z_layer'], r['b'])
        self.last = r
        if len(self.history) < 2000:
            self.history.append({'t': float(t), 'dilution': r['dilution'], 'z': r['z_layer'], 'b': r['b'],
                                 'offset_m': r['offset_m'], 'reason': r['reason'], 'depth': float(depth),
                                 'travel_time_s': r['travel_time_s'], 'n_cells': int(len(cells))})
        self.next_t = t + self.update_s
        return cells, wc, lw

    def summary(self) -> dict:
        h = self.history
        if not h:
            return {}
        d = np.array([x['dilution'] for x in h])
        t = np.array([x['t'] for x in h])
        reasons = {}
        for x in h:
            reasons[x['reason']] = reasons.get(x['reason'], 0) + 1
        ix = int(np.argmin(d))
        return {'updates': len(h), 'dilution_min': float(d.min()), 'dilution_mean': float(d.mean()),
                'dilution_max': float(d.max()), 't_min_dilution_s': float(t[ix]), 'reasons': reasons,
                'offset_max_m': float(max(x['offset_m'] for x in h)), 'b_max_m': float(max(x['b'] for x in h)),
                'rise_time_max_s': float(max(x['travel_time_s'] for x in h)),
                'history': h[:: max(1, len(h) // 200)], 'last': {k: v for k, v in (self.last or {}).items()
                                                                 if k != 'trajectory'},
                'trajectory': (self.last or {}).get('trajectory', [])}
