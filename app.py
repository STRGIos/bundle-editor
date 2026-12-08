"""Editor web de bundles de Unity (juegos offline).
Uso:  pip install -r requirements.txt  &&  python app.py  ->  http://localhost:5000

Replica el flujo manual de UABE:
  - "Desactivar objeto": GameObject con ese nombre, m_IsActive true -> false   (Export Dump / Import Dump)
  - "Quitar asset":      borra el asset (ej. MonoScript 'IceWall')              (Remove)
"""
import hmac, json, os, re, shutil, time, uuid
from urllib.parse import quote
from flask import Flask, request, jsonify, send_file, Response
import UnityPy

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = int(os.environ.get("MAX_MB", "300")) * 1024 ** 2
UP = os.environ.get("WORK_DIR", "/tmp/bundle-work")
os.makedirs(UP, exist_ok=True)

COLLIDERS = {"BoxCollider", "SphereCollider", "CapsuleCollider", "MeshCollider",
             "BoxCollider2D", "CircleCollider2D", "PolygonCollider2D", "CapsuleCollider2D"}


# Claves de acceso: variable ACCESS_KEYS en Render, separadas por coma (una por persona).
# Para quitarle el acceso a alguien, borra su clave de la lista. Sin variable = sin protección.
KEYS = [k.strip() for k in os.environ.get("ACCESS_KEYS", "").split(",") if k.strip()]


@app.before_request
def guard():
    if not KEYS or not request.path.startswith("/api/"):
        return None
    k = request.headers.get("X-Key", "").encode()
    if any(hmac.compare_digest(k, v.encode()) for v in KEYS):
        return None
    time.sleep(0.7)  # frena adivinar claves
    return jsonify(error="Clave incorrecta o falta la clave de acceso"), 401


@app.errorhandler(413)
def too_big(_):
    return jsonify(error="El archivo es demasiado grande (sube MAX_MB)"), 413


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
    """path_id -> nombre de cada GameObject. Devuelve (nombres, cuántos no se pudieron leer)."""
    names, fails = {}, 0
    for o in env.objects:
        if o.type.name == "GameObject":
            t = tree(o)
            if t is None:
                fails += 1
            names[o.path_id] = (t or {}).get("m_Name", "")
    return names, fails


def owner_name(o, names):
    if o.type.name == "GameObject":
        return names.get(o.path_id, "")
    t = tree(o) or {}
    pid = (t.get("m_GameObject") or {}).get("m_PathID")
    return names.get(pid, "") if pid else t.get("m_Name", "")


def own_name(o):
    t = tree(o)
    return (t or {}).get("m_Name", "") or ""


def hit(name, q, exact):
    n = (name or "").strip().lower()
    return n == q if exact else q in n


def folder(job_id):
    if not re.fullmatch(r"[0-9a-f]{32}", job_id or ""):
        raise ValueError("id inválido")
    d = os.path.join(UP, job_id)
    if not os.path.isdir(d):
        raise ValueError("Sesión no encontrada, sube el archivo otra vez")
    return d


def apply_rules(env, rules):
    log = []
    names, _ = go_names(env)
    for r in rules:
        q = (r.get("match") or "").strip().lower()
        act = r.get("action")
        exact = bool(r.get("exact", True))
        typ = (r.get("type") or "").strip()
        if not q:
            continue

        if act == "deactivate":
            # GameObject llamado 'Collider': m_IsActive true -> false
            found = changed = 0
            for o in env.objects:
                if o.type.name != "GameObject":
                    continue
                t = tree(o)
                if not t or not hit(t.get("m_Name"), q, exact):
                    continue
                found += 1
                if t.get("m_IsActive") not in (False, 0):
                    t["m_IsActive"] = False
                    o.save_typetree(t)
                    changed += 1
            log.append(f"Objetos desactivados ('{q}'): {changed} de {found} encontrados")

        elif act == "disable_colliders":
            # componente Collider: m_Enabled true -> false
            found = changed = 0
            for o in env.objects:
                if o.type.name in COLLIDERS and hit(owner_name(o, names), q, exact):
                    found += 1
                    t = tree(o)
                    if t and t.get("m_Enabled") not in (False, 0):
                        t["m_Enabled"] = False
                        o.save_typetree(t)
                        changed += 1
            log.append(f"Colliders desactivados ('{q}'): {changed} de {found} encontrados")

        elif act == "remove":
            # Remove de UABE: borra el asset (por defecto un MonoScript con ese nombre exacto)
            typ = typ or "MonoScript"
            targets = [o for o in env.objects
                       if o.type.name == typ and hit(own_name(o), q, exact)]
            for o in targets:
                pids = [o.path_id]
                if typ == "GameObject":
                    comps = []
                    for c in (tree(o) or {}).get("m_Component", []):
                        p = (c.get("component") or c.get("second") or {}).get("m_PathID")
                        if p:
                            comps.append(p)
                    pids = comps + pids
                for p in pids:
                    o.assets_file.objects.pop(p, None)
            log.append(f"Quitados {typ} ('{q}'): {len(targets)}")
    return log


def save_as(env, packer):
    try:
        return env.file.save(packer=packer)
    except Exception:
        return None


def patch_header(buf, new_size):
    """UnityFS: actualiza el tamaño total del header si coincidía con el largo real del archivo."""
    try:
        if not buf.startswith(b"UnityFS\0"):
            return buf
        i = 8 + 4                      # firma + versión
        for _ in range(2):             # versión de Unity y revisión (strings con \0)
            i = buf.index(b"\0", i) + 1
        if int.from_bytes(buf[i:i + 8], "big") != len(buf):
            return buf
        return buf[:i] + new_size.to_bytes(8, "big") + buf[i + 8:]
    except Exception:
        return buf


def fit_size(env, target):
    """Deja el bundle con el mismo peso exacto del original (compresión + relleno de ceros)."""
    cands = []
    for p in ("original", "lz4", "lzma"):
        b = save_as(env, p)
        if b is None:
            continue
        cands.append((p, b))
        if len(b) <= target:
            break
    if not cands:
        raise ValueError("No pude guardar el bundle")
    fit = [c for c in cands if len(c[1]) <= target]
    p, b = fit[0] if fit else min(cands, key=lambda c: len(c[1]))
    n = len(b)
    if n > target:
        return b, f"NO cabe: sobran {n - target} bytes aun con compresión {p} ({n} vs {target} del original)"
    b = patch_header(b, target) + b"\0" * (target - n)
    return b, f"Peso igualado: {n} → {target} bytes (compresión {p}, +{target - n} ceros al final)"


@app.post("/api/scan")
def scan():
    f = request.files.get("file")
    if not f:
        return jsonify(error="Falta el archivo")
    cleanup()
    job = uuid.uuid4().hex
    d = os.path.join(UP, job)
    os.makedirs(d)
    # Se guarda con nombre fijo; el nombre original (con ~ y demás) se conserva intacto
    name = os.path.basename((f.filename or "").replace("\\", "/")) or "archivo.bundle"
    f.save(os.path.join(d, "src.bin"))
    with open(os.path.join(d, "name.txt"), "w", encoding="utf-8") as fh:
        fh.write(name)
    try:
        env = UnityPy.load(os.path.join(d, "src.bin"))
        names, fails = go_names(env)
        rows = [{"id": str(o.path_id), "type": o.type.name, "name": owner_name(o, names)}
                for o in env.objects]
    except Exception as e:
        return jsonify(error=f"No pude leer el bundle: {e}")
    warn = f"{fails} GameObjects no se pudieron leer (sin TypeTree); las reglas no los verán." if fails else ""
    return jsonify(id=job, name=name, rows=rows, warn=warn)


@app.post("/api/build")
def build():
    data = request.get_json(force=True, silent=True) or {}
    try:
        d = folder(data.get("id"))
        with open(os.path.join(d, "name.txt"), encoding="utf-8") as fh:
            name = fh.read()
        env = UnityPy.load(os.path.join(d, "src.bin"))  # siempre el original, nunca el ya modificado
        log = apply_rules(env, data.get("rules", []))
        if data.get("match_size"):
            out, note = fit_size(env, os.path.getsize(os.path.join(d, "src.bin")))
            log.append(note)
        else:
            try:
                out = env.file.save(packer="original")
            except Exception:
                out = env.file.save()
        dst = os.path.join(d, "out.bin")
        with open(dst, "wb") as fh:
            fh.write(out)
    except Exception as e:
        return jsonify(error=str(e)), 400
    resp = send_file(dst, as_attachment=True, download_name=name)  # mismo nombre que el original
    resp.headers["X-Filename"] = quote(name, safe="")
    resp.headers["X-Log"] = json.dumps(log, ensure_ascii=True)
    resp.headers["Access-Control-Expose-Headers"] = "X-Filename, X-Log"
    return resp


@app.get("/")
def home():
    return Response(PAGE, mimetype="text/html")


PAGE = r"""<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Bundle Editor</title>
<style>
:root{--bg:#14161a;--panel:#1d2026;--line:#2d323b;--tx:#e8eaee;--mut:#8b93a1;--ac:#5cc8ff;--warn:#ffb454}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--tx);font:15px/1.5 system-ui,sans-serif;padding:16px;max-width:760px;margin:auto}
h1{font-size:22px;margin:8px 0 2px}p.s{color:var(--mut);margin:0 0 16px}
section{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:14px;margin-bottom:14px}
h2{font-size:16px;margin:0 0 10px}
input,select,button{font:inherit;color:var(--tx);background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:9px 10px}
button{background:var(--ac);color:#06202e;border:0;font-weight:600;cursor:pointer}
button.g{background:transparent;color:var(--mut);border:1px solid var(--line);padding:4px 9px}
.row{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:8px}.row>*{flex:1;min-width:120px}
.ck{display:flex;align-items:center;gap:6px;flex:0 0 auto;color:var(--mut)}.ck input{padding:0;width:auto}
.tb{max-height:260px;overflow:auto;border:1px solid var(--line);border-radius:8px}
table{width:100%;border-collapse:collapse;font-size:13px}td,th{padding:5px 8px;border-bottom:1px solid var(--line);text-align:left}
tbody tr[data-n]{cursor:pointer}tbody tr[data-n]:hover{background:#262b33}
.r{display:flex;justify-content:space-between;align-items:center;gap:8px;padding:6px 0;border-bottom:1px solid var(--line)}
.r small{color:var(--mut)}.r small.z{color:var(--warn)}
#log{color:var(--mut);white-space:pre-wrap}.w{color:var(--warn)}
</style></head><body>
<h1>Bundle Editor</h1><p class="s">Para juegos offline hechos con Unity. Sube el bundle, elige qué cambiar y descarga el modificado.</p>

<section><h2>0. Clave de acceso</h2>
<div class="row"><input id="key" type="password" placeholder="Tu clave" autocomplete="off"><button onclick="sk()">Guardar</button></div>
<div id="kst" class="s"></div></section>

<section><h2>1. Abrir bundle</h2>
<div class="row"><input type="file" id="file"><button onclick="up()">Leer</button></div>
<div id="st" class="s"></div><div id="wn" class="w"></div></section>

<section><h2>2. Info del bundle <small style="color:var(--mut);font-weight:400">(toca una fila para llenar el cambio)</small></h2>
<div class="row"><input id="fn" placeholder="Filtrar por name" oninput="draw()"><input id="ft" placeholder="Filtrar por type" oninput="draw()"></div>
<div class="tb"><table><thead><tr><th>Path ID</th><th>Type</th><th>Name</th></tr></thead><tbody id="tb"></tbody></table></div></section>

<section><h2>3. Cambios</h2>
<div class="row"><select id="ac" onchange="acch()">
<option value="deactivate">Desactivar objeto (m_IsActive true → false)</option>
<option value="remove">Quitar asset (Remove)</option>
<option value="disable_colliders">Desactivar componente Collider (m_Enabled)</option></select>
<input id="ty" placeholder="Type" list="tys" value="GameObject">
<datalist id="tys"><option value="GameObject"><option value="MonoScript"><option value="MonoBehaviour"><option value="Transform"></datalist></div>
<div class="row"><input id="mt" placeholder="Nombre, ej: Collider"><label class="ck"><input type="checkbox" id="ex" checked> Nombre exacto</label><button onclick="add()">Añadir</button></div>
<div id="rl"></div></section>

<section><label class="ck" style="margin-bottom:10px"><input type="checkbox" id="ms" checked> Igualar el peso exacto al del archivo original</label>
<button style="width:100%" onclick="go()">Generar y descargar</button><p id="log"></p></section>

<script>
const $=id=>document.getElementById(id);
const esc=s=>String(s).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
let jid=null,rows=[],rules=[
 {action:"deactivate",type:"GameObject",match:"Collider",exact:true},
 {action:"remove",type:"MonoScript",match:"IceWall",exact:true}];
const K=()=>{try{return localStorage.getItem("k")||""}catch(_){return ""}};
const H=(h={})=>Object.assign({},h,{"X-Key":K()});
function sk(){try{localStorage.setItem("k",$("key").value.trim())}catch(_){}$("kst").textContent="Clave guardada"}
const LB={disable_colliders:"Desactivar collider",deactivate:"Desactivar objeto",remove:"Quitar asset"};
const DT={deactivate:"GameObject",remove:"MonoScript",disable_colliders:""};
function acch(){const a=$("ac").value;$("ty").disabled=a==="disable_colliders";$("ty").value=DT[a]}
async function up(){const f=$("file").files[0];if(!f)return;$("st").textContent="Leyendo…";$("wn").textContent="";
 const fd=new FormData();fd.append("file",f);
 try{const r=await fetch("/api/scan",{method:"POST",headers:H(),body:fd});const d=await r.json();
 if(d.error){$("st").textContent=d.error;return}
 jid=d.id;rows=d.rows;$("st").textContent=d.name+": "+rows.length+" objetos";$("wn").textContent=d.warn||"";draw();rl()}
 catch(e){$("st").textContent="Error al subir el archivo"}}
function draw(){const n=$("fn").value.toLowerCase(),t=$("ft").value.toLowerCase();
 const v=rows.filter(x=>x.name.toLowerCase().includes(n)&&x.type.toLowerCase().includes(t));
 $("tb").innerHTML=v.slice(0,300).map(x=>`<tr data-t="${esc(x.type)}" data-n="${esc(x.name)}"><td>${esc(x.id)}</td><td>${esc(x.type)}</td><td>${esc(x.name)}</td></tr>`).join("")
 +(v.length>300?`<tr><td colspan=3>Mostrando 300 de ${v.length}. Filtra más.</td></tr>`:"")}
$("tb").onclick=e=>{const tr=e.target.closest("tr");if(!tr||tr.dataset.n===undefined)return;
 const t=tr.dataset.t,a=$("ac");$("mt").value=tr.dataset.n;
 if(/Collider/.test(t))a.value="disable_colliders";else if(t!=="GameObject")a.value="remove";else if(a.value==="disable_colliders")a.value="deactivate";
 acch();if(a.value!=="disable_colliders")$("ty").value=t}
function add(){const m=$("mt").value.trim(),a=$("ac").value;if(!m)return;
 rules.push({action:a,type:a==="disable_colliders"?"":($("ty").value.trim()||DT[a]),match:m,exact:$("ex").checked});$("mt").value="";rl()}
function cnt(r){const q=r.match.trim().toLowerCase(),ok=n=>{n=n.trim().toLowerCase();return r.exact?n===q:n.includes(q)};
 return rows.filter(x=>(r.action==="disable_colliders"?/Collider/.test(x.type):x.type===r.type)&&ok(x.name)).length}
function rl(){$("rl").innerHTML=rules.map((r,i)=>{const c=rows.length?cnt(r):null;
 const info=c===null?"":` <small class="${c?"":"z"}">· ${c} en el bundle</small>`;
 return `<div class="r"><span>${LB[r.action]}${r.type?" ["+esc(r.type)+"]":""}: <b>${esc(r.match)}</b> <small>${r.exact?"(exacto)":"(contiene)"}</small>${info}</span><button class="g" onclick="rules.splice(${i},1);rl()">Quitar</button></div>`}).join("")||'<p class="s">Sin cambios todavía.</p>'}
async function go(){if(!jid){$("log").textContent="Primero abre un bundle.";return}
 $("log").textContent="Generando…";
 try{const r=await fetch("/api/build",{method:"POST",headers:H({"Content-Type":"application/json"}),body:JSON.stringify({id:jid,rules,match_size:$("ms").checked})});
 if(!r.ok){let m="Error "+r.status;try{m=(await r.json()).error||m}catch(_){}$("log").textContent=m;return}
 const name=decodeURIComponent(r.headers.get("X-Filename")||"bundle"),log=JSON.parse(r.headers.get("X-Log")||"[]");
 const b=await r.blob(),a=document.createElement("a");a.href=URL.createObjectURL(b);a.download=name;a.click();
 $("log").textContent=log.join("\n")||"Sin cambios aplicados."}
 catch(e){$("log").textContent="Error al generar el archivo"}}
$("key").value=K();acch();$("ac").value="deactivate";$("ty").value="GameObject";$("ty").disabled=false;
rl();
</script></body></html>"""

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
