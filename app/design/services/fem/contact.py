"""Contact with separation and Coulomb friction between mesh bodies (small sliding, linear elastic bodies).

Discretisation: the dual-mortar operator of the ties (``connectors.mortar_operator``) on the reference configuration,
worked in dual variables: v̂ = A u with A = G⁻¹ − D⁻¹M on the slave rows (G = Popp's modified T6 basis, identity on
T3), nodal normal n_j (area average of the slave faces' outward normals), gap ĝ_j = ĝ0_j − n_j·v̂_j, ĝ0 = −n·(A X).
Dual contact force p̂_j = −n_j·(Gᵀ R)_j with R = K u − F the constraint residual (compression positive; positive at
T6 corners too, where the physical nodal force of a uniform pressure is ~0 and would open them), pressure p̂_j / D_j.

States per slave node: open (no constraint), slip (n·v̂ = ĝ0: one DOF of the node eliminated; friction force μp̂
applied as the load Aᵀf̂), stick (v̂ = ĝ0 n + P v̂_prev on the node's free components: the tangential relative motion
frozen at the end of the previous load step). Frictionless pairs only slip.

Iteration: primal-dual active set for the normal part (open → closed when ĝ < 0, closed → open when p̂ ≤ 0); the
friction states are updated only once the normal set has settled (stick → slip when |t| > μp̂, slip → stick when the
node slips back along its force, at most ``MAX_RETURNS`` times per step; the slip-force direction follows −slip with a
per-node relaxation halved on each zig-zag). Closed nodes start slipping without force (a stuck start forces the
imposed motion through the bond and can tip a part onto an edge); a body held only through friction starts stuck
(``join_frictional``). Each iteration is one linear constrained solve with the states frozen (``ConstrainedSystem.
assemble``; iterative solves capped at 10× the first: a mechanism → ConnectorError). ``load_steps`` proportional
increments (friction is path dependent); with preloaded bolts a step 0 applies the preload alone and then locks the
bolt lengths (Abaqus semantics). Support check: a frictionless pair counts only if its normals block all six rigid
motions.

Spec: ``contacts`` [{label, master, slave (face sets) | auto: True, friction μ (0 = frictionless), search m (default
1 × median master edge; auto: 0.05 × median edge, also the pairing distance)}], ``contact_settings`` {load_steps 1,
max_iter 100}.
"""
from __future__ import annotations

import numpy as np

from app.design.services.fem import tet_batch as tb
from app.design.services.fem.assembler import _face_tris

SEARCH = 1.0            # default search distance × median master edge (open gaps further away are never closed)
AUTO_SEARCH = 0.05      # auto pairing: touching bodies only (× median boundary edge)
MAX_ITER = 100
MAX_RETURNS = 3         # a node that went back from slip to stick this often in a step keeps slipping with |t| = μp
                        # (chatter at the stick-zone edge, where the slip is tiny; Coulomb's bound always holds)
FRICTION_TOL = 1e-5     # relative change of the slip forces for convergence
OPEN, SLIP, STICK = 0, 1, 2


class ContactPair:
    """One slave/master pair in dual-mortar variables: v̂ = A u with A = G⁻¹ − D⁻¹M on the slave rows (û = G⁻¹u is
    the slave displacement in the modified dual basis, D⁻¹M u the mortar-projected master displacement); gap
    ĝ_j = ĝ0_j − n_j·v̂_j; the dual contact force p̂_j = −n_j·(Gᵀ R)_j is positive at the corners of quadratic faces
    too (the physical nodal force of a T6 corner under uniform pressure is zero), pressure = p̂_j / D_j."""

    def __init__(self, label, mesh, st, mt, mu, search, bodies, cn):
        W, sl, inf = cn.mortar_operator(mesh.nodes, st, mt, search)
        if W is None:
            raise cn.ConnectorError(f'«{label}»: ninguna cara esclava está a menos de {search * 1e3:.3g} mm de las '
                                    'caras maestras; aumenta la distancia de búsqueda o revisa la selección.')
        master = set(np.unique(mt).tolist())
        sl = np.array([j for j in sl if int(j) not in master], np.int64)     # shared nodes are already continuous
        self.label, self.mu, self.bodies, self.search = label, float(mu), bodies, search
        self.nodes = sl
        self.A = (inf['Ginv'][sl] - inf['Uhat'][sl]).tocsr()                # (ns, n_nodes)
        self.A.eliminate_zeros()
        self.master_nodes = np.unique(inf['Uhat'][sl].indices)
        self.Gt = inf['G'].T.tocsr()[sl]                                    # rows of Gᵀ at the slave nodes
        X = mesh.nodes
        P = X[st[:, :3]]
        nrm = np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0]) * tb.outward_sign(X, mesh.elements, st)[:, None]
        acc = np.zeros((mesh.n_nodes, 3))
        for k in range(st.shape[1]):
            np.add.at(acc, st[:, k], nrm)
        n = acc[sl]
        self.n = n / np.linalg.norm(n, axis=1, keepdims=True)                # slave outward normal (to the master)
        self.g0 = -np.einsum('ij,ij->i', self.n, self.A @ X)
        self.D = inf['D'][sl]
        self.info = inf
        self.state = np.zeros(len(sl), np.int8)
        self.v_prev = np.zeros((len(sl), 3))                                # tangential v̂ at the last step's end
        self.f_slip = np.zeros((len(sl), 3))
        self.returns = np.zeros(len(sl), np.int16)                          # slip → stick returns in this step
        self.omega = np.ones(len(sl))                                       # slip-direction relaxation per node
        self.dlast = np.zeros((len(sl), 3))                                 # last change of the slip direction
        self.p = np.zeros(len(sl))
        self.v = np.zeros((len(sl), 3))
        self.g = self.g0.copy()
        self.r = np.zeros((len(sl), 3))
        self.refused = 0

    def update_kinematics(self, u3):
        self.v = self.A @ u3
        self.g = self.g0 - np.einsum('ij,ij->i', self.n, self.v)

    def _tangential(self, k, x):
        return x - self.n[k] * float(np.dot(self.n[k], x))

    def rows(self, one: int, constrained) -> dict:
        """Elimination rows of the closed nodes for the current states (pivot = a DOF of the slave node itself)."""
        rows = {}
        for k, j in enumerate(self.nodes):
            st = self.state[k]
            if st == OPEN:
                continue
            ar = self.A[k]
            cols, a = ar.indices, ar.data
            own = cols == j
            ajj = float(a[own].sum())
            oc, oa = cols[~own], a[~own]
            nk = self.n[k]
            free = [c for c in range(3) if (3 * j + c) not in constrained]
            if st == STICK and free:              # (supported components keep their condition)
                c0 = self.g0[k] * nk + self._tangential(k, self.v_prev[k])   # v̂ = c0
                for c in free:
                    rows[3 * j + c] = (np.concatenate([3 * oc + c, [one]]).astype(np.int64),
                                       np.concatenate([-oa / ajj, [c0[c] / ajj]]))
                continue
            piv = max(free, key=lambda c: abs(nk[c])) if free else None
            if piv is None or abs(nk[piv]) < 1e-3:
                self.refused += 1
                continue
            den = nk[piv] * ajj                                               # n·(A_j u) = ĝ0
            cols_ = [3 * oc + c for c in range(3)] + [np.array([3 * j + c]) for c in range(3) if c != piv] + [[one]]
            vals_ = [-oa * nk[c] / den for c in range(3)] + [[-nk[c] * ajj / den] for c in range(3) if c != piv] \
                + [[self.g0[k] / den]]
            rows[3 * j + piv] = (np.concatenate(cols_).astype(np.int64), np.concatenate(vals_).astype(float))
        return rows

    def slip_forces(self, n3: int) -> np.ndarray:
        """Friction forces f̂ of the slip nodes as loads Aᵀ f̂ (slave through G⁻ᵀ, master through −(D⁻¹M)ᵀ)."""
        F = np.zeros(n3)
        on = self.state == SLIP
        if not on.any() or not np.abs(self.f_slip[on]).any():
            return F
        f = self.f_slip * on[:, None]
        for c in range(3):
            F[c::3] += self.A.T @ f[:, c]
        return F

    def update_normal(self, R3: np.ndarray, constrained, gtol: float) -> int:
        """Open / closed states from the solution (primal-dual active set); → number of changes. Reaction
        components of supported DOFs are not contact forces and are left out."""
        R = R3.copy()
        if constrained:
            c = np.array(sorted(d for d in constrained if d < R.size), np.int64)
            R.ravel()[c] = 0.0
        self.r = np.column_stack([self.Gt @ R[:, c] for c in range(3)])     # dual constraint forces
        p = -np.einsum('ij,ij->i', self.n, self.r)
        old = self.state.copy()
        for k in range(len(self.nodes)):
            if self.state[k] == OPEN:
                if self.g[k] < -gtol:          # closes sliding without force, like the start: closing stuck pins
                    self.state[k] = SLIP           # it to its old tangential position and a contact-edge node
                    self.f_slip[k] = 0.0           # 2-cycled open ↔ stick (bolted joint under preload)
            elif p[k] <= 0.0:
                self.state[k] = OPEN
                self.f_slip[k] = 0.0
        self.p = np.where(self.state != OPEN, np.maximum(p, 0.0), 0.0)
        return int((self.state != old).sum())

    def update_friction(self, c_t: float = 0.0) -> tuple[int, float]:
        """Stick / slip states and slip forces with the pressures of a settled normal set: stick → slip when the
        stick force exceeds μp (direction of that force to start), slip → stick when the node slips along its
        friction force (the force is too large to need sliding) or does not slip; else the force follows −slip.
        → (changes, max change of the slip forces)."""
        old_state, old_f = self.state.copy(), self.f_slip.copy()
        mu, r, p = self.mu, self.r, self.p
        if mu <= 0:
            return 0, 0.0
        for k in range(len(self.nodes)):
            st = self.state[k]
            if st == OPEN:
                continue
            if st == STICK:
                t = self._tangential(k, r[k])
                tn = float(np.linalg.norm(t))
                if tn > mu * p[k] * (1 + 1e-9):
                    self.state[k] = SLIP
                    self.f_slip[k] = mu * p[k] * t / tn
            else:
                s = self._tangential(k, self.v[k] - self.v_prev[k])
                sn = float(np.linalg.norm(s))
                fd = self.f_slip[k]
                fo = float(np.linalg.norm(fd))
                if self.returns[k] < MAX_RETURNS and (sn <= 1e-14 * max(1e-12, float(np.abs(self.v[k]).max()))
                                                      or np.dot(s, fd) > 0.5 * sn * fo):
                    self.state[k] = STICK
                    self.f_slip[k] = 0.0
                    self.returns[k] += 1
                else:
                    d = -s / sn
                    if fo > 0:                        # relaxed direction, halved on every zig-zag of the node
                        d0 = fd / fo
                        step = d - d0
                        if np.dot(step, self.dlast[k]) < 0:
                            self.omega[k] *= 0.5
                        else:                         # monotone: recover
                            self.omega[k] = min(1.0, 2.0 * self.omega[k])
                        d = d0 + self.omega[k] * step
                        d = d / max(float(np.linalg.norm(d)), 1e-300)
                        self.dlast[k] = d - d0
                    self.f_slip[k] = mu * p[k] * d
        changed = int((self.state != old_state).sum())
        df = float(np.abs(self.f_slip - old_f).max()) if len(self.nodes) else 0.0
        return changed, df

    def end_step(self):
        self.returns[:] = 0
        self.omega[:] = 1.0
        self.dlast[:] = 0.0
        for k in range(len(self.nodes)):
            self.v_prev[k] = self._tangential(k, self.v[k])

    def pressure(self) -> np.ndarray:
        return np.where(self.D > 0, self.p / np.maximum(self.D, 1e-300), 0.0)

    def report(self) -> dict:
        closed = self.state != OPEN
        r = self.r
        t_stick = r - self.n * np.einsum('ij,ij->i', self.n, r)[:, None]
        F = -(self.p[:, None] * self.n) + np.where((self.state == SLIP)[:, None], self.f_slip, 0.0)             + np.where((self.state == STICK)[:, None], t_stick, 0.0)
        stick = (self.state == STICK) & (self.p > 0)
        util = np.linalg.norm(t_stick[stick], axis=1) / (self.mu * self.p[stick]) if self.mu > 0 and stick.any()             else np.zeros(0)
        pres = self.pressure()
        slip = np.linalg.norm(self.v - self.n * np.einsum('ij,ij->i', self.n, self.v)[:, None], axis=1)
        return {
            'label': self.label, 'friction': self.mu, 'n_slave_nodes': int(len(self.nodes)),
            'n_closed': int(closed.sum()), 'n_stick': int((self.state == STICK).sum()) if self.mu > 0 else 0,
            'n_slip': int((self.state == SLIP).sum()) if self.mu > 0 else 0,
            'normal_force_N': float(self.p.sum()),
            'force_on_slave_N': F.sum(0).tolist(),
            'max_pressure_Pa': float(pres.max()) if len(pres) else 0.0,
            'contact_area_m2': float(self.D[closed].sum()),
            'max_penetration_m': float(max(0.0, -self.g.min())) if len(self.g) else 0.0,
            'max_open_gap_m': float(self.g[~closed].max()) if (~closed).any() else 0.0,
            'max_slip_m': float(slip[closed].max()) if closed.any() else 0.0,
            'max_stick_utilisation': float(util.max()) if len(util) else 0.0,     # |t|/μp of stuck nodes (≤ 1)
            'initial_gap_min_m': float(self.g0.min()) if len(self.g0) else 0.0,
            'n_slave_faces': self.info['n_faces'], 'n_slave_faces_outside': self.info['n_partial'],
            'search_m': self.search, 'refused_nodes': int(self.refused),
            **({'bodies': [int(b) + 1 for b in self.bodies]} if self.bodies else {}),
        }


def setup(csys, contacts: list) -> list:
    """Contact pairs of the spec. Support check: a frictional pair joins its bodies (sticking can hold any rigid
    motion); a frictionless pair only when its normals block all six rigid motions (rank of [n, x × n] = 6, e.g. a
    V groove with an end wall) — a block on a flat face can slide, so it needs another support."""
    if not contacts:
        return []
    from app.design.services.fem import connectors as cn
    mesh = csys.mesh
    pairs = []
    for i, c in enumerate(contacts):
        label = c.get('label') or f'contacto {i + 1}'
        mu = float(c.get('friction') or 0.0)
        if mu < 0:
            raise cn.ConnectorError(f'«{label}»: el coeficiente de rozamiento debe ser ≥ 0.')
        if c.get('auto'):
            bf = tb.boundary_faces(mesh.elements)
            tol = float(c['search']) if c.get('search') else AUTO_SEARCH * cn.median_edge(mesh.nodes, bf)
            found = csys.touching_pairs(tol, 'poner en contacto')
            if not found:
                raise cn.ConnectorError(f'«{label}»: no se encontraron cuerpos en contacto '
                                        f'(distancia {tol * 1e3:.3g} mm).')
            found = csys.select_pairs(c, found, label, tol)
            for slave, master, st, mt in found:
                pairs.append(ContactPair(f'{label} ({slave + 1}↔{master + 1})', mesh, st, mt, mu, tol,
                                         (slave, master), cn))
        else:
            if not c.get('master') or not c.get('slave'):
                raise cn.ConnectorError(f'«{label}»: el contacto necesita caras maestras y esclavas.')
            mt, st = _face_tris(mesh, c['master']), _face_tris(mesh, c['slave'])
            tol = float(c['search']) if c.get('search') else SEARCH * cn.median_edge(mesh.nodes, mt)
            pairs.append(ContactPair(label, mesh, st, mt, mu, tol, None, cn))
    X = mesh.nodes
    for pr in pairs:
        if pr.mu > 0:                       # joined in join_frictional, after the supports
            continue
        x = X[pr.nodes] - X[pr.nodes].mean(0)
        sv = np.linalg.svd(np.c_[pr.n, np.cross(x, pr.n) / max(float(np.abs(x).max()), 1e-300)], compute_uv=False)
        if len(sv) < 6 or sv[5] <= 1e-6 * sv[0]:
            continue
        sb = np.unique(csys.labels[pr.nodes])
        mb = np.unique(csys.labels[pr.master_nodes])
        for a in sb:
            for b in mb:
                csys._join(int(a), int(b))
    return pairs


def join_frictional(csys, pairs: list) -> None:
    """Called once every support is in the union-find: a body grounded only through friction would make the
    frictionless start singular (a PCG solve then crawls to its iteration cap instead of failing) → such runs start
    with the closed nodes stuck. Then the frictional pairs join their bodies."""
    g = csys._find(csys.GROUND)
    csys.contact_stuck_start = any(csys._find(b) != g for b in range(csys.n_bodies))
    for pr in pairs:
        if pr.mu > 0:
            for a in np.unique(csys.labels[pr.nodes]):
                for b in np.unique(csys.labels[pr.master_nodes]):
                    csys._join(int(a), int(b))


def solve(csys, solve_reduced, settings: dict | None = None, emit=None) -> tuple[np.ndarray, dict, dict]:
    """Load steps × active-set iterations. ``solve_reduced(csys)`` solves the current reduced system(s) and returns
    (solutions, solver info). → (u, connections report incl. contact, last solver info)."""
    from app.design.services.fem import connectors as cn
    settings = settings or {}
    n_steps = max(1, int(settings.get('load_steps') or 1))
    max_iter = int(settings.get('max_iter') or MAX_ITER)
    pairs = csys.contacts
    n3, one = csys.N3, csys.ONE
    L = float(np.linalg.norm(np.ptp(csys.mesh.nodes, axis=0)))
    gtol = 1e-9 * L
    # initially closed: touching (within the gap tolerance), sliding without friction force — a stuck start forces
    # the whole imposed motion through the bond and can tip a part onto an edge, a state friction cannot leave;
    # the frictional states follow from the slip. If that start is singular (only friction holds a body), the
    # closed nodes start stuck instead.
    for pr in pairs:
        pr.state[pr.g0 <= 1e-6 * L] = SLIP
        pr.g = pr.g0.copy()
    stuck_start = bool(getattr(csys, 'contact_stuck_start', False))
    cap = None
    if stuck_start:
        for pr in pairs:
            if pr.mu > 0:
                pr.state[pr.state == SLIP] = STICK
    mat = csys.material
    E = float(mat.get('E') or mat.get('E1') or 2e11)
    c_t = E                                              # × √(nodal area): nodal tangential stiffness scale
    history, total_it, converged_all, info = [], 0, True, {}
    base_constrained = set(csys._base[0]) | set(csys._base[1])
    u = conn = None
    steps = ([0] if csys.preload else []) + list(range(1, n_steps + 1))
    for step in steps:                       # step 0: bolt preload alone, then the bolt lengths are locked
        lam = step / n_steps
        conv, it = False, 0
        for it in range(1, max_iter + 1):
            rows = {}
            for pr in pairs:
                pr.refused = 0
                rows.update(pr.rows(one, base_constrained | set(rows)))
            extra_F = np.zeros(csys.n)
            for pr in pairs:
                extra_F[:n3] += pr.slip_forces(n3)
            csys.assemble(rows, extra_F, lam)
            try:                              # iterative solves capped at 10× the first one: a mechanism (a body
                # the current contact state does not hold) makes PCG crawl to its cap instead of failing
                sols, info = solve_reduced(csys, cap) if cap else solve_reduced(csys)
                bad = any(not np.all(np.isfinite(q)) for q in sols) or (info or {}).get('converged') is False
            except cn.ConnectorError:
                bad, sols = True, []
            if not bad and cap is None and (info or {}).get('n_iterations'):
                cap = max(300, 10 * int(info['n_iterations']))
            if bad and step == steps[0] and not stuck_start and any(pr.mu > 0 for pr in pairs):
                stuck_start = True
                for pr in pairs:
                    if pr.mu > 0:
                        pr.state[pr.state == SLIP] = STICK
                        pr.f_slip[:] = 0.0
                continue
            if bad:
                n_closed = int(sum((pr.state != OPEN).sum() for pr in pairs))
                raise cn.ConnectorError(
                    f'El sistema con contacto es singular (paso {step}, iteración {it}, {n_closed} nodos en contacto): '
                    'algún cuerpo queda libre — el contacto se abrió (la carga lo separa: p. ej. un momento con la '
                    'resultante fuera de la cara de apoyo) o desliza sin nada que lo sujete. Agrega apoyos, '
                    'rozamiento, carga por desplazamiento o más pasos de carga.')
            u, conn = csys.finish(sols)
            R3 = csys.R[:n3].reshape(-1, 3)
            changed, dfmax, fscale = 0, 0.0, 1e-300
            for pr in pairs:                  # normal set first; friction only once it has settled
                pr.update_kinematics(csys.u_ext[:n3].reshape(-1, 3))
                changed += pr.update_normal(R3, base_constrained, gtol)
            if changed == 0:
                for pr in pairs:
                    c, df = pr.update_friction(c_t)
                    changed += c
                    dfmax = max(dfmax, df)
                    fscale = max(fscale, float(np.abs(pr.p).max()) * max(pr.mu, 1e-30) if len(pr.p) else 0.0)
            if emit:
                emit(step, it, changed, dfmax / fscale)
            if changed == 0 and dfmax <= FRICTION_TOL * fscale:
                conv = True
                break
        total_it += it
        converged_all &= conv
        for pr in pairs:
            pr.end_step()
        if step == 0:
            csys.locked = [csys.info['connectors'][j]['shortening_m'] for j in csys.preload]
        history.append({'step': step, 'load_factor': lam, 'iterations': it, 'converged': conv,
                        'n_closed': int(sum((pr.state != OPEN).sum() for pr in pairs))})
    conn['connections']['contacts'] = [pr.report() for pr in pairs]
    conn['connections']['contact_solution'] = {'load_steps': n_steps, 'iterations': total_it,
                                               'converged': bool(converged_all), 'history': history,
                                               'stuck_start': stuck_start}
    return u, conn, info


def nodal_fields(pairs, n_nodes: int) -> dict:
    """Contact pressure [MPa] and status (0 open / not in contact, 1 slip, 2 stick) on the slave nodes."""
    cp, cs = np.zeros(n_nodes), np.zeros(n_nodes)
    for pr in pairs:
        cp[pr.nodes] = pr.pressure() / 1e6
        cs[pr.nodes] = pr.state
    return {'cpress': cp, 'cstatus': cs}
