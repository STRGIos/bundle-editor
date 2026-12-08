"""Editor web de bundles de Unity (juegos offline).
Uso:  pip install -r requirements.txt  &&  python app.py  ->  http://localhost:5000
"""
import json, os, re, shutil, time, uuid
from flask import Flask, request, jsonify, send_file, render_template_string
from werkzeug.utils import secure_filename
import UnityPy

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = int(os.environ.get("MAX_MB", "300")) * 1024 ** 2
UP = os.environ.get("WORK_DIR", "/tmp/bundle-work")
os.makedirs(UP, exist_ok=True)

COLLIDERS = {"BoxCollider", "SphereCollider", "CapsuleCollider", "MeshCollider",
             "BoxCollider2D", "CircleCollider2D", "PolygonCollider2D", "CapsuleCollider2D"}


def cleanup(max_age=3600):
    """Borra las sesiones con más de una hora para no llenar el disco."""
    now = time.time()
    for n in os.listdir(UP):
        d = os.path.join(UP, n)
        if os.path.isdir(d) and now - os.path.getmtime(d) > max_age:
            shutil.rmtree(d, ignore_errors=True)


def tree(o):
    try:
        return o.read_typetree()
    except Exception:
        return None


def go_names(env):
    names = {}
    for o in env.objects:
        if o.type.name == "GameObject":
            t = tree(o)
            names[o.path_id] = (t or {}).get("m_Name", "")
    return names


def owner_name(o, names):
    if o.type.name == "GameObject":
        return names.get(o.path_id, "")
    t = tree(o) or {}
    pid = (t.get("m_GameObject") or {}).get("m_PathID")
    return names.get(pid, "") if pid else t.get("m_Name", "")


def folder(job_id):
    if not re.fullmatch(r"[0-9a-f]{32}", job_id or ""):
        raise ValueError("id inválido")
    d = os.path.join(UP, job_id)
    if not os.path.isdir(d):
        raise ValueError("Sesión no encontrada, sube el archivo otra vez")
    return d


def apply_rules(env, rules):
    log = []
    names = go_names(env)
    for r in rules:
        q = r.get("match", "").strip().lower()
        act = r.get("action")
        if not q:
            continue
        if act == "disable_colliders":
            n = 0
            for o in env.objects:
                if o.type.name in COLLIDERS and q in owner_name(o, names).lower():
                    t = tree(o)
                    if t and t.get("m_Enabled"):
                        t["m_Enabled"] = type(t["m_Enabled"])(0)
                        o.save_typetree(t)
                        n += 1
            log.append(f"Colliders desactivados ('{q}'): {n}")
        elif act in ("deactivate", "remove"):
            targets = [p for p, nm in names.items() if q in nm.lower()]
            by_id = {o.path_id: o for o in env.objects}
            n = 0
            for pid in targets:
                go = by_id.get(pid)
                if not go:
                    continue
                t = tree(go)
                if not t:
                    continue
                if act == "deactivate":
                    t["m_IsActive"] = type(t["m_IsActive"])(0)
                    go.save_typetree(t)
                else:
                    comps = []
                    for c in t.get("m_Component", []):
                        p = (c.get("component") or c.get("second") or {}).get("m_PathID")
                        if p:
                            comps.append(p)
                    for p in comps + [pid]:
                        o = by_id.get(p)
                        if o:
                            o.assets_file.objects.pop(p, None)
                n += 1
            log.append(f"{'Quitados' if act == 'remove' else 'Desactivados'} ('{q}'): {n}")
    return log


@app.post("/api/scan")
def scan():
    f = request.files.get("file")
    if not f:
        return jsonify(error="Falta el archivo")
    cleanup()
    job = uuid.uuid4().hex
    d = os.path.join(UP, job)
    os.makedirs(d)
    name = secure_filename(f.filename) or "archivo.bundle"
    path = os.path.join(d, name)
    f.save(path)
    try:
        env = UnityPy.load(path)
        names = go_names(env)
        rows = [{"id": o.path_id, "type": o.type.name, "name": owner_name(o, names)}
                for o in env.objects]
    except Exception as e:
        return jsonify(error=f"No pude leer el bundle: {e}")
    return jsonify(id=job, name=name, rows=rows)


@app.post("/api/build")
def build():
    data = request.get_json(force=True)
    try:
        d = folder(data.get("id"))
        name = os.listdir(d)[0] if not data.get("name") else secure_filename(data["name"])
        src = os.path.join(d, name)
        env = UnityPy.load(src)
        log = apply_rules(env, data.get("rules", []))
        try:
            out = env.file.save(packer="original")
        except Exception:
            out = env.file.save()
        dst = os.path.join(d, "out_" + name)
        with open(dst, "wb") as fh:
            fh.write(out)
    except Exception as e:
        return jsonify(error=str(e)), 400
    resp = send_file(dst, as_attachment=True, download_name=name)  # mismo nombre que el original
    resp.headers["X-Filename"] = name
    resp.headers["X-Log"] = json.dumps(log, ensure_ascii=True)
    resp.headers["Access-Control-Expose-Headers"] = "X-Filename, X-Log"
    return resp


@app.get("/")
def home():
    return render_template_string(PAGE)


PAGE = r"""<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Bundle Editor</title>
<style>
:root{--bg:#14161a;--panel:#1d2026;--line:#2d323b;--tx:#e8eaee;--mut:#8b93a1;--ac:#5cc8ff}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--tx);font:15px/1.5 system-ui,sans-serif;padding:16px;max-width:760px;margin:auto}
h1{font-size:22px;margin:8px 0 2px}p.s{color:var(--mut);margin:0 0 16px}
section{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:14px;margin-bottom:14px}
h2{font-size:16px;margin:0 0 10px}
input,select,button{font:inherit;color:var(--tx);background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:9px 10px}
button{background:var(--ac);color:#06202e;border:0;font-weight:600;cursor:pointer}
button.g{background:transparent;color:var(--mut);border:1px solid var(--line);padding:4px 9px}
.row{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:8px}.row>*{flex:1;min-width:120px}
.tb{max-height:260px;overflow:auto;border:1px solid var(--line);border-radius:8px}
table{width:100%;border-collapse:collapse;font-size:13px}td,th{padding:5px 8px;border-bottom:1px solid var(--line);text-align:left}
.r{display:flex;justify-content:space-between;align-items:center;gap:8px;padding:6px 0;border-bottom:1px solid var(--line)}
#log{color:var(--mut);white-space:pre-wrap}
</style></head><body>
<h1>Bundle Editor</h1><p class="s">Para juegos offline hechos con Unity. Sube el bundle, elige qué cambiar y descarga el modificado.</p>

<section><h2>1. Abrir bundle</h2>
<div class="row"><input type="file" id="file"><button onclick="up()">Leer</button></div>
<div id="st" class="s"></div></section>

<section><h2>2. Info del bundle</h2>
<div class="row"><input id="fn" placeholder="Filtrar por name" oninput="draw()"><input id="ft" placeholder="Filtrar por type" oninput="draw()"></div>
<div class="tb"><table><thead><tr><th>Path ID</th><th>Type</th><th>Name</th></tr></thead><tbody id="tb"></tbody></table></div></section>

<section><h2>3. Cambios</h2>
<div class="row"><select id="ac">
<option value="disable_colliders">Desactivar colliders (true → false)</option>
<option value="deactivate">Desactivar objeto (seguro)</option>
<option value="remove">Quitar objeto (remove)</option></select>
<input id="mt" placeholder="Nombre del objeto, ej: wall"><button onclick="add()">Añadir</button></div>
<div id="rl"></div></section>

<section><button style="width:100%" onclick="go()">Generar y descargar</button><p id="log"></p></section>

<script>
const $=id=>document.getElementById(id);
const esc=s=>String(s).replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
let jid=null,rows=[],rules=[{action:"disable_colliders",match:"wall"},{action:"remove",match:"icewall"}];
const LB={disable_colliders:"Desactivar colliders",deactivate:"Desactivar objeto",remove:"Quitar objeto"};
async function up(){const f=$("file").files[0];if(!f)return;$("st").textContent="Leyendo…";
 const fd=new FormData();fd.append("file",f);
 try{const r=await fetch("/api/scan",{method:"POST",body:fd});const d=await r.json();
 if(d.error){$("st").textContent=d.error;return}
 jid=d.id;rows=d.rows;$("st").textContent=d.name+": "+rows.length+" objetos";draw()}
 catch(e){$("st").textContent="Error al subir el archivo"}}
function draw(){const n=$("fn").value.toLowerCase(),t=$("ft").value.toLowerCase();
 const v=rows.filter(x=>x.name.toLowerCase().includes(n)&&x.type.toLowerCase().includes(t));
 $("tb").innerHTML=v.slice(0,300).map(x=>`<tr><td>${x.id}</td><td>${esc(x.type)}</td><td>${esc(x.name)}</td></tr>`).join("")
 +(v.length>300?`<tr><td colspan=3>Mostrando 300 de ${v.length}. Filtra más.</td></tr>`:"")}
function add(){const m=$("mt").value.trim();if(!m)return;rules.push({action:$("ac").value,match:m});$("mt").value="";rl()}
function rl(){$("rl").innerHTML=rules.map((r,i)=>`<div class="r"><span>${LB[r.action]}: <b>${esc(r.match)}</b></span><button class="g" onclick="rules.splice(${i},1);rl()">Quitar</button></div>`).join("")||'<p class="s">Sin cambios todavía.</p>'}
async function go(){if(!jid){$("log").textContent="Primero abre un bundle.";return}
 $("log").textContent="Generando…";
 const r=await fetch("/api/build",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({id:jid,rules})});
 if(!r.ok){const e=await r.json();$("log").textContent=e.error;return}
 const name=r.headers.get("X-Filename"),log=JSON.parse(r.headers.get("X-Log")||"[]");
 const b=await r.blob(),a=document.createElement("a");a.href=URL.createObjectURL(b);a.download=name;a.click();
 $("log").textContent=log.join("\n")||"Sin cambios aplicados."}
rl();
</script></body></html>"""

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
