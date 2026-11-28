"""Self-contained HTML report of a run (FASE 11.2): one file, no network — summary, hot spots, hashes and
provenance, and the 3-D surface embedded as base64 typed arrays drawn by a ~200-line WebGL viewer (orbit, zoom,
deformed shape, σvM / |u| colour map with legend, hot spot labels). Completes the Markdown / JSON-LD reports."""
from __future__ import annotations

import base64
import html
import json

import numpy as np

from app.design.services.post.data import RunData

MAX_TRIANGLES = 400_000


def _b64(a: np.ndarray) -> str:
    return base64.b64encode(np.ascontiguousarray(a).tobytes()).decode('ascii')


def _e(v) -> str:
    return html.escape('' if v is None else str(v))


def _fmt(v, nd=4):
    if v is None:
        return '—'
    if isinstance(v, float):
        return f'{v:.{nd}g}'
    return str(v)


def surface_payload(rd: RunData) -> dict:
    tris = rd.tris[:, :3]
    if len(tris) > MAX_TRIANGLES:                 # keep the file reasonable: every k-th triangle
        tris = tris[:: int(np.ceil(len(tris) / MAX_TRIANGLES))]
    used, inv = np.unique(tris.ravel(), return_inverse=True)
    return {'xyz': _b64((rd.nodes[used] * 1000.0).astype(np.float32)),
            'tris': _b64(inv.astype(np.uint32)),
            'u': _b64((rd.u[used] * 1000.0).astype(np.float32)),
            'vm': _b64((rd.vm[used] / 1e6).astype(np.float32)),
            'n': int(len(used)), 'm': int(len(tris)), 'used': used}


REQ_STATUS = {'ok': 'cumple', 'warn': 'cumple (margen < 10 %)', 'fail': 'NO CUMPLE', 'unverified': 'sin verificar',
              'other_method': 'otro método', 'incomplete': 'incompleto'}


def _req_rows(reqs) -> str:
    rows = []
    for r in reqs or []:
        op = '≤' if r.get('sense') == 'max' else '≥'
        mg = r.get('margin')
        rows.append(f"<tr><td>{_e(r['req_id'])}</td><td>{_e(r.get('statement') or '')}</td>"
                    f"<td>{_e(r.get('metric_label') or r.get('metric') or '')} {op} {_fmt(r.get('limit'))} "
                    f"{_e(r.get('unit') or '')}</td><td>{_e(r.get('priority'))}</td><td>{_e(r.get('verification'))}</td>"
                    f"<td>{_fmt(r.get('value'))}</td><td>{'—' if mg is None else f'{100 * mg:+.1f} %'}</td>"
                    f"<td class='{_e(r.get('status'))}'>{_e(REQ_STATUS.get(r.get('status'), r.get('status')))}</td></tr>")
    return ''.join(rows)


def build(run, rd: RunData, graph, metrics: dict, hot: dict, targets: dict, requirements=None) -> str:
    s = run.summary or {}
    env = run.environment or {}
    prov = run.provenance or {}
    surf = surface_payload(rd)
    used_pos = {int(n): i for i, n in enumerate(surf.pop('used'))}
    marks = []
    for h in hot.get('hotspots') or []:
        if h['node'] in used_pos:
            marks.append({'i': used_pos[h['node']], 'rank': h['rank'], 'v': h['value_mpa']})
    title = f"{graph.name if graph else 'Estudio'} · v{run.graph_version} · run {run.hash[:12]}"
    rows = [('Física', ', '.join(s.get('physics') or ['structural'])),
            ('Análisis', metrics.get('analysis') or 'estático'),
            ('Material', ((run.solver_config or {}).get('material') or {}).get('type')),
            ('Elementos', f"{_fmt(s.get('n_elements'))} {s.get('element_type', '')} · {_fmt(s.get('n_nodes'))} nodos · "
                          f"{_fmt(s.get('n_dof'))} GDL"),
            ('Desplazamiento máx.', f"{_fmt(metrics.get('max_u_mm'))} mm"),
            ('σvM máx.', f"{_fmt(metrics.get('max_vm_mpa'))} MPa"),
            ('Factor de seguridad', (f"{_fmt(metrics.get('safety_factor'), 3)} ({_e(metrics.get('limit_source'))} "
                                     f"{_fmt(metrics.get('limit_mpa'))} MPa)") if metrics.get('safety_factor') else '—'),
            ('Masa', f"{_fmt(metrics.get('mass_kg'))} kg" if metrics.get('mass_kg') else '—'),
            ('1.ª frecuencia', f"{_fmt(metrics.get('f1_hz'))} Hz" if metrics.get('f1_hz') else '—'),
            ('Equilibrio', _fmt(s.get('equilibrium_error'), 2)),
            ('Tiempo de cálculo', f"{_fmt(metrics.get('wall_time_s'), 3)} s")]
    trace = [('Hash de entradas', run.hash), ('Hash de malla', run.mesh_hash), ('Hash de resultado', run.result_hash),
             ('Fecha', run.created_at.isoformat() if run.created_at else None), ('Propósito', run.purpose),
             ('Kernel FEM', env.get('fem_kernel')), ('Mallador CAD', env.get('cad_mesher')),
             ('numpy / scipy / pyamg / gmsh', ' / '.join(str(env.get(k) or '—') for k in ('numpy', 'scipy', 'pyamg', 'gmsh'))),
             ('Python', env.get('python')), ('Commit', prov.get('git_commit')), ('Equipo', prov.get('host')),
             ('Run padre', str(run.parent_run_id) if run.parent_run_id else None)]
    delta = run.parameter_delta or {}
    hs_rows = ''.join(
        f"<tr><td>{h['rank']}</td><td>{h['value_mpa']:.4g}</td><td>{_e(h.get('face_label') or '—')}</td>"
        f"<td>{', '.join(f'{c:.2f}' for c in h['point_mm'])}</td><td>{h['region_area_mm2']:.3g}</td>"
        f"<td class='{h.get('status', '')}'>{_fmt(h.get('safety_factor'), 3)}</td>"
        f"<td>{_conv(h.get('convergence'))}</td></tr>" for h in hot.get('hotspots') or [])
    tg_rows = ''.join(f'<tr><td>{_e(k)}</td><td>{_fmt(v)}</td></tr>' for k, v in targets.items())
    data = {'surf': surf, 'marks': marks, 'relative': bool(hot.get('relative'))}
    return TEMPLATE.replace('%%TITLE%%', _e(title)).replace('%%ROWS%%', _table(rows)).replace(
        '%%TRACE%%', _table(trace)).replace('%%HOT%%', hs_rows or '<tr><td colspan="7">—</td></tr>').replace(
        '%%DELTA%%', _table([(k, f'{v[0]} → {v[1]}') for k, v in delta.items()]) if delta else '<p>—</p>').replace(
        '%%TARGETS%%', f'<table>{tg_rows}</table>' if tg_rows else '<p>Sin objetivos declarados.</p>').replace(
        '%%LIMIT%%', _e(f"{hot.get('limit_source')}: {hot['limit_mpa']:.4g} MPa" if hot.get('limit_mpa') else
                        ('formas modales normalizadas: tensiones relativas' if hot.get('relative') else
                         'sin límite σy / σadm declarado'))).replace(
        '%%REQ%%', ('<table class="hot"><tr><th>Id</th><th>Requisito</th><th>Criterio</th><th>Prioridad</th>'
                    '<th>Verificación</th><th>Valor</th><th>Margen</th><th>Estado</th></tr>'
                    + _req_rows(requirements) + '</table>') if requirements else '<p>Sin requisitos declarados.</p>'
    ).replace('%%DATA%%', json.dumps(data, separators=(',', ':')))


def _conv(c):
    if not c:
        return '—'
    return f"{c['change'] * 100:+.1f} % {'✓' if c['converged'] else '✗'}"


def _table(rows) -> str:
    return '<table>' + ''.join(f'<tr><th>{_e(k)}</th><td>{_e(v) if v is not None else "—"}</td></tr>'
                               for k, v in rows) + '</table>'


TEMPLATE = r"""<!doctype html>
<html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>%%TITLE%%</title>
<style>
:root{--bg:#fff;--fg:#1d1d1f;--mut:#666;--line:#ddd;--ok:#2e7d32;--warn:#ed6c02;--fail:#c62828}
@media (prefers-color-scheme:dark){:root{--bg:#141414;--fg:#eee;--mut:#9a9a9a;--line:#333}}
body{margin:0;font:14px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:var(--bg);color:var(--fg)}
main{max-width:1100px;margin:0 auto;padding:16px}
h1{font-size:20px;margin:8px 0 2px}h2{font-size:15px;margin:22px 0 6px;border-bottom:1px solid var(--line)}
.sub{color:var(--mut);font-size:12px}
table{border-collapse:collapse;width:100%;font-size:13px}th,td{text-align:left;padding:3px 8px;border-bottom:1px solid var(--line)}
th{color:var(--mut);font-weight:500;width:34%}.ok{color:var(--ok)}.warn{color:var(--warn)}.fail{color:var(--fail);font-weight:600}
#view{position:relative;height:460px;border:1px solid var(--line);border-radius:6px;overflow:hidden;background:#20242a}
canvas{width:100%;height:100%;display:block;cursor:grab}
.bar{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin:6px 0;font-size:13px}
.legend{position:absolute;right:10px;top:10px;color:#eee;font-size:11px;text-align:right}
.legend .g{width:14px;height:180px;margin-left:auto;background:linear-gradient(to top,#30123b,#4686fb,#1ae4b6,#a2fc3c,#faba39,#e4460a,#7a0403)}
.mk{position:absolute;transform:translate(-50%,-120%);background:#fff;color:#000;border-radius:9px;padding:0 5px;font:600 11px system-ui;pointer-events:none;box-shadow:0 0 0 2px #c62828}
.cols{display:grid;grid-template-columns:1fr 1fr;gap:16px}@media (max-width:760px){.cols{grid-template-columns:1fr}}
.hot th,.hot td{width:auto}
</style></head><body><main>
<h1>%%TITLE%%</h1><div class="sub">Informe autónomo · CAE New Generation · se abre sin conexión</div>
<h2>Resultado 3D</h2>
<div class="bar"><label><input type="radio" name="f" value="vm" checked> σvM [MPa]</label>
<label><input type="radio" name="f" value="u"> |u| [mm]</label>
<label><input type="checkbox" id="def" checked> deformada</label><span class="sub">arrastrar = girar · rueda = zoom · doble clic = encuadrar</span></div>
<div id="view"><canvas id="c"></canvas><div class="legend"><div id="lmax"></div><div class="g"></div><div id="lmin"></div></div></div>
<div class="cols"><div><h2>Resumen</h2>%%ROWS%%</div><div><h2>Objetivos del estudio</h2>%%TARGETS%%
<h2>Cambios respecto al run padre</h2>%%DELTA%%</div></div>
<h2>Requisitos</h2>%%REQ%%
<h2>Puntos calientes</h2><div class="sub">Límite: %%LIMIT%%</div>
<table class="hot"><tr><th>#</th><th>σvM [MPa]</th><th>Cara</th><th>Punto [mm]</th><th>Zona ≥ 90 % [mm²]</th><th>FS</th><th>Convergencia de malla</th></tr>%%HOT%%</table>
<h2>Trazabilidad</h2>%%TRACE%%
</main>
<script>
const D=%%DATA%%;
const b64=(s,T)=>{const b=atob(s),a=new Uint8Array(b.length);for(let i=0;i<b.length;i++)a[i]=b.charCodeAt(i);return new T(a.buffer)};
const X=b64(D.surf.xyz,Float32Array),TR=b64(D.surf.tris,Uint32Array),U=b64(D.surf.u,Float32Array),VM=b64(D.surf.vm,Float32Array);
const n=D.surf.n,UM=new Float32Array(n);let umax=0;for(let i=0;i<n;i++){UM[i]=Math.hypot(U[3*i],U[3*i+1],U[3*i+2]);umax=Math.max(umax,UM[i])}
let lo=[1e30,1e30,1e30],hi=[-1e30,-1e30,-1e30];for(let i=0;i<n;i++)for(let k=0;k<3;k++){lo[k]=Math.min(lo[k],X[3*i+k]);hi[k]=Math.max(hi[k],X[3*i+k])}
const C=[0,1,2].map(k=>(lo[k]+hi[k])/2),R=Math.hypot(hi[0]-lo[0],hi[1]-lo[1],hi[2]-lo[2])/2||1;
const SC=umax>0?Math.max(1,0.08*2*R/umax):1;
const TURBO=[[48,18,59],[70,134,251],[26,228,182],[162,252,60],[250,186,57],[228,70,10],[122,4,3]];
function cmap(t){t=Math.min(1,Math.max(0,t))*(TURBO.length-1);const i=Math.min(TURBO.length-2,Math.floor(t)),f=t-i,a=TURBO[i],b=TURBO[i+1];return [0,1,2].map(k=>(a[k]+(b[k]-a[k])*f)/255)}
const cv=document.getElementById('c'),gl=cv.getContext('webgl',{antialias:true});
const ext=gl.getExtension('OES_element_index_uint');
const vs=`attribute vec3 p;attribute vec3 nn;attribute vec3 c;uniform mat4 M;uniform mat3 Nm;varying vec3 vc;varying float l;
void main(){gl_Position=M*vec4(p,1.);vec3 q=normalize(Nm*nn);l=.35+.65*abs(q.z);vc=c;}`;
const fs=`precision mediump float;varying vec3 vc;varying float l;void main(){gl_FragColor=vec4(vc*l,1.);}`;
function sh(t,s){const o=gl.createShader(t);gl.shaderSource(o,s);gl.compileShader(o);return o}
const pr=gl.createProgram();gl.attachShader(pr,sh(gl.VERTEX_SHADER,vs));gl.attachShader(pr,sh(gl.FRAGMENT_SHADER,fs));gl.linkProgram(pr);gl.useProgram(pr);
const bP=gl.createBuffer(),bN=gl.createBuffer(),bC=gl.createBuffer(),bI=gl.createBuffer();
gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER,bI);gl.bufferData(gl.ELEMENT_ARRAY_BUFFER,ext?TR:new Uint16Array(TR),gl.STATIC_DRAW);
const P=new Float32Array(3*n);
function geom(){const d=document.getElementById('def').checked?SC:0;for(let i=0;i<3*n;i++)P[i]=X[i]+d*U[i];
const N=new Float32Array(3*n);for(let t=0;t<TR.length;t+=3){const a=TR[t],b=TR[t+1],c=TR[t+2];
const ux=P[3*b]-P[3*a],uy=P[3*b+1]-P[3*a+1],uz=P[3*b+2]-P[3*a+2],vx=P[3*c]-P[3*a],vy=P[3*c+1]-P[3*a+1],vz=P[3*c+2]-P[3*a+2];
const nx=uy*vz-uz*vy,ny=uz*vx-ux*vz,nz=ux*vy-uy*vx;for(const v of [a,b,c]){N[3*v]+=nx;N[3*v+1]+=ny;N[3*v+2]+=nz}}
gl.bindBuffer(gl.ARRAY_BUFFER,bP);gl.bufferData(gl.ARRAY_BUFFER,P,gl.STATIC_DRAW);gl.bindBuffer(gl.ARRAY_BUFFER,bN);gl.bufferData(gl.ARRAY_BUFFER,N,gl.STATIC_DRAW)}
function colors(){const f=document.querySelector('input[name=f]:checked').value,v=f==='vm'?VM:UM;let a=1e30,b=-1e30;for(const x of v){a=Math.min(a,x);b=Math.max(b,x)}
const col=new Float32Array(3*n);for(let i=0;i<n;i++){const c=cmap((v[i]-a)/((b-a)||1));col.set(c,3*i)}
gl.bindBuffer(gl.ARRAY_BUFFER,bC);gl.bufferData(gl.ARRAY_BUFFER,col,gl.STATIC_DRAW);
const unit=f==='vm'?' MPa':' mm',rel=f==='vm'&&D.relative?' (rel.)':'';document.getElementById('lmax').textContent=b.toPrecision(4)+unit+rel;document.getElementById('lmin').textContent=a.toPrecision(4)+unit}
function attr(name,buf){const l=gl.getAttribLocation(pr,name);gl.bindBuffer(gl.ARRAY_BUFFER,buf);gl.enableVertexAttribArray(l);gl.vertexAttribPointer(l,3,gl.FLOAT,false,0,0)}
let yaw=-0.6,pitch=0.45,dist=2.3;
function mul(a,b){const o=new Float32Array(16);for(let i=0;i<4;i++)for(let j=0;j<4;j++){let s=0;for(let k=0;k<4;k++)s+=a[k*4+j]*b[i*4+k];o[i*4+j]=s}return o}
function mats(){const w=cv.clientWidth,h=cv.clientHeight,asp=w/h,f=1/Math.tan(0.4),near=R*0.05,far=R*20;
const Pm=new Float32Array([f/asp,0,0,0,0,f,0,0,0,0,(far+near)/(near-far),-1,0,0,2*far*near/(near-far),0]);
const cy=Math.cos(yaw),sy=Math.sin(yaw),cp=Math.cos(pitch),sp=Math.sin(pitch);
const Rm=[cy,sy,0, -sy*sp,cy*sp,cp, sy*cp,-cy*cp,sp];// rows of the view rotation: screen x, up (≈ model z), towards the eye
const V=new Float32Array([Rm[0],Rm[3],Rm[6],0, Rm[1],Rm[4],Rm[7],0, Rm[2],Rm[5],Rm[8],0, 0,0,0,1]);
const T=new Float32Array([1,0,0,0,0,1,0,0,0,0,1,0,-C[0],-C[1],-C[2],1]);const Z=new Float32Array([1,0,0,0,0,1,0,0,0,0,1,0,0,0,-dist*R,1]);
return {M:mul(Pm,mul(Z,mul(V,T))),N:new Float32Array([Rm[0],Rm[3],Rm[6],Rm[1],Rm[4],Rm[7],Rm[2],Rm[5],Rm[8]])}}
const view=document.getElementById('view');const mk=D.marks.map(m=>{const e=document.createElement('div');e.className='mk';e.textContent=m.rank;e.title=m.v.toPrecision(4)+' MPa';view.appendChild(e);return e});
function draw(){const w=cv.clientWidth*devicePixelRatio,h=cv.clientHeight*devicePixelRatio;if(cv.width!==w||cv.height!==h){cv.width=w;cv.height=h}
gl.viewport(0,0,w,h);gl.clearColor(.125,.14,.165,1);gl.clear(gl.COLOR_BUFFER_BIT|gl.DEPTH_BUFFER_BIT);gl.enable(gl.DEPTH_TEST);
const m=mats();gl.uniformMatrix4fv(gl.getUniformLocation(pr,'M'),false,m.M);gl.uniformMatrix3fv(gl.getUniformLocation(pr,'Nm'),false,m.N);
attr('p',bP);attr('nn',bN);attr('c',bC);gl.drawElements(gl.TRIANGLES,TR.length,ext?gl.UNSIGNED_INT:gl.UNSIGNED_SHORT,0);
D.marks.forEach((q,j)=>{const i=q.i,x=P[3*i],y=P[3*i+1],z=P[3*i+2],M=m.M;const cx=M[0]*x+M[4]*y+M[8]*z+M[12],cy=M[1]*x+M[5]*y+M[9]*z+M[13],cw=M[3]*x+M[7]*y+M[11]*z+M[15];
mk[j].style.left=((cx/cw+1)/2*cv.clientWidth)+'px';mk[j].style.top=((1-cy/cw)/2*cv.clientHeight)+'px';mk[j].style.display=cw>0?'':'none'})}
let drag=null;cv.onmousedown=e=>{drag=[e.clientX,e.clientY];cv.style.cursor='grabbing'};window.onmouseup=()=>{drag=null;cv.style.cursor='grab'};
window.onmousemove=e=>{if(!drag)return;yaw+=(e.clientX-drag[0])*0.01;pitch=Math.max(-1.5,Math.min(1.5,pitch+(e.clientY-drag[1])*0.01));drag=[e.clientX,e.clientY];draw()};
cv.onwheel=e=>{e.preventDefault();dist=Math.max(0.3,Math.min(20,dist*Math.exp(e.deltaY*0.001)));draw()};cv.ondblclick=()=>{yaw=-0.6;pitch=0.45;dist=2.3;draw()};
let touch=null;cv.ontouchstart=e=>{touch=[e.touches[0].clientX,e.touches[0].clientY]};cv.ontouchmove=e=>{e.preventDefault();const t=e.touches[0];yaw+=(t.clientX-touch[0])*0.01;pitch=Math.max(-1.5,Math.min(1.5,pitch+(t.clientY-touch[1])*0.01));touch=[t.clientX,t.clientY];draw()};
document.querySelectorAll('input[name=f]').forEach(r=>r.onchange=()=>{colors();draw()});document.getElementById('def').onchange=()=>{geom();draw()};
window.onresize=draw;geom();colors();draw();
</script></body></html>
"""
