#!/usr/bin/env python3
"""
Bundle Studio — editor web de bundles UnityFS.

Qué hace:
  · Abre bundles UnityFS (assetindexer, .bundle, cualquiera con firma UnityFS).
  · Detecta y limpia la bandera de cifrado UnityCN mal puesta (causa nº1 de
    "el mod no hace nada").
  · Vuelca todo el contenido a JSON (dumps).
  · Compara original contra modificado campo por campo y escribe el informe
    (.txt y .json) con Path ID + campo + valor antes/después.
  · Convierte un mod de una plataforma/versión a otra usando el bundle original
    de destino como molde (nombre, versión de Unity, bandera, índice).
  · Edita valores a mano y huesos (hitbox) con lista de huesos.

Variables de entorno:
  PORT         puerto (por defecto 5000)
  WORK_DIR     carpeta de trabajo (por defecto /tmp/bundle-work)
  ACCESS_KEYS  claves separadas por coma. Vacío = sin contraseña.
  UNITYCN_KEY  clave de 16 caracteres para bundles cifrados de verdad.
  MAX_MB       tamaño máximo de subida (por defecto 300)
"""
import hashlib
import hmac
import io
import json
import os
import re
import shutil
import time
import uuid

from flask import Flask, Response, jsonify, redirect, request, send_file
from flask.json.provider import DefaultJSONProvider

import bundlecore as bc
import dump_shader
import exagear
import facil
import portar
import antena as an
import colores as co
import chequeo as ch
import codigos
import holo
import paredes

app = Flask(__name__)


class _JSONSeguro(DefaultJSONProvider):
    """Las paredes grandes traen campos binarios (bytes) dentro del typetree.

    jsonify no los sabe serializar y la petición entera se caía con
    «Object of type bytes is not JSON serializable»: la web mostraba un error de
    sintaxis y no había ni informe. Aquí se pasan a hex y la comparación sigue.
    """

    @staticmethod
    def default(o):
        if isinstance(o, (bytes, bytearray)):
            return o.hex()
        return DefaultJSONProvider.default(o)


app.json = _JSONSeguro(app)


def _utf(txt) -> str:
    """Texto seguro para escribir a disco (UnityPy deja surrogates sueltos)."""
    if not isinstance(txt, str):
        txt = str(txt)
    return txt.encode("utf-8", "replace").decode("utf-8")

app.config["MAX_CONTENT_LENGTH"] = int(os.environ.get("MAX_MB", "300")) * 1024 ** 2
UP = os.environ.get("WORK_DIR", "/tmp/bundle-work")
os.makedirs(UP, exist_ok=True)

KEYS = [k.strip() for k in os.environ.get("ACCESS_KEYS", "").split(",") if k.strip()]
KEY = os.environ.get("UNITYCN_KEY", "").strip()

# Firma de la cookie de sesión. Si no defines SECRET_KEY, se deriva de las claves
# de acceso (así la sesión sigue valiendo después de cada reinicio del servicio).
SECRET = os.environ.get("SECRET_KEY", "").strip() or "|".join(sorted(KEYS)) or "abierto"
COOKIE = "bs_auth"
COOKIE_MAX = 60 * 60 * 24 * 30  # 30 días
PUBLIC = {"/login", "/logout", "/favicon.ico", "/robots.txt"}

FALLOS = {}  # ip -> [nº de intentos, hora del primero]


def firma():
    return hmac.new(SECRET.encode(), b"bundle-studio-v1", hashlib.sha256).hexdigest()


def clave_valida(k):
    k = (k or "").strip()
    if not k:
        return False
    for real in KEYS:
        if hmac.compare_digest(k, real):
            return True
    return False


def autenticado():
    ck = request.cookies.get(COOKIE) or ""
    if ck and hmac.compare_digest(ck, firma()):
        return True
    # para cli.py / curl: cabecera X-Key, o ?key= / form key
    got = request.headers.get("X-Key") or request.args.get("key") or ""
    if clave_valida(got):
        return True
    if request.method == "POST" and request.form:
        if clave_valida(request.form.get("key") or ""):
            return True
    return False


def _ip():
    return (request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
            or request.remote_addr or "?")


# ---------------------------------------------------------------- helpers
@app.before_request
def guard():
    if not KEYS:
        return None
    if request.path in PUBLIC:
        return None
    if autenticado():
        return None
    if request.path.startswith("/api/"):
        return jsonify(error="Clave incorrecta o falta la clave de acceso."), 401
    return Response(pagina_login(), 401, mimetype="text/html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if not KEYS:
        return redirect("/")
    err = ""
    if request.method == "POST":
        ip = _ip()
        n, t0 = FALLOS.get(ip, [0, time.time()])
        if time.time() - t0 > 900:
            n, t0 = 0, time.time()
        if n >= 12:
            err = "Demasiados intentos. Espera 15 minutos."
        elif clave_valida(request.form.get("k")):
            FALLOS.pop(ip, None)
            r = redirect("/")
            r.set_cookie(COOKIE, firma(), max_age=COOKIE_MAX, httponly=True,
                         samesite="Lax", secure=request.is_secure)
            return r
        else:
            FALLOS[ip] = [n + 1, t0]
            time.sleep(0.7)
            err = "Clave incorrecta."
    return Response(pagina_login(err), 401 if err else 200, mimetype="text/html")


@app.get("/logout")
def logout():
    r = redirect("/login" if KEYS else "/")
    r.delete_cookie(COOKIE)
    return r


@app.errorhandler(413)
def too_big(_):
    return jsonify(error="El archivo es demasiado grande. Sube MAX_MB."), 413


@app.errorhandler(500)
def error_500(e):
    """Si algo revienta, que el navegador reciba JSON y no una página HTML.

    Antes, cualquier fallo del servidor devolvía HTML y el navegador se quedaba
    con 'Unexpected token <': parecía que la web estaba rota sin decir por qué.
    """
    orig = getattr(e, "original_exception", None) or e
    try:
        import traceback
        traceback.print_exc()
    except Exception:
        pass
    txt = f"{type(orig).__name__}: {orig}"[:300]
    if request.path.startswith("/api/"):
        return jsonify(error="Se cortó el proceso en el servidor: " + txt +
                             ". Prueba otra vez; si vuelve a pasar, con un archivo más "
                             "pequeño o separando la comparación."), 500
    return Response("Error: " + txt, 500, mimetype="text/plain")


@app.errorhandler(Exception)
def error_suelto(e):
    from werkzeug.exceptions import HTTPException
    if isinstance(e, HTTPException):
        if request.path.startswith("/api/"):
            return jsonify(error=e.description or e.name), e.code
        return e
    return error_500(e)


def cleanup(max_age=7200):
    now = time.time()
    try:
        for d in os.listdir(UP):
            p = os.path.join(UP, d)
            if os.path.isdir(p) and now - os.path.getmtime(p) > max_age:
                shutil.rmtree(p, ignore_errors=True)
    except Exception:
        pass


def safe_name(raw):
    n = os.path.basename((raw or "").replace("\\", "/")) or "archivo.bin"
    return re.sub(r"[\x00-\x1f]", "", n)


def job_dir(job):
    if not re.fullmatch(r"[a-z0-9\-]{6,40}", job or ""):
        raise ValueError("id inválido")
    d = os.path.join(UP, job)
    if not os.path.isdir(d):
        raise ValueError("sesión no encontrada (vuelve a subir el archivo)")
    return d


def new_job(prefix="job"):
    cleanup()
    j = f"{prefix}-{uuid.uuid4().hex[:16]}"
    d = os.path.join(UP, j)
    os.makedirs(d, exist_ok=True)
    return j, d


def read_name(d):
    try:
        return open(os.path.join(d, "name.txt"), encoding="utf-8").read().strip()
    except Exception:
        return "bundle.bin"


def download(data: bytes, name: str, log=None, extra=None):
    resp = send_file(io.BytesIO(data), as_attachment=True, download_name=name,
                     mimetype="application/octet-stream")
    resp.headers["X-Filename"] = name
    if log:
        resp.headers["X-Log"] = json.dumps(log, ensure_ascii=True)
    for k, v in (extra or {}).items():
        resp.headers[k] = v
    resp.headers["Access-Control-Expose-Headers"] = "X-Filename, X-Log, " + ", ".join((extra or {}).keys())
    return resp


# ---------------------------------------------------------------- informe
def _ficha(tag, f):
    L = [f"[{tag}]",
         f"   Unity       : {f['unity_revision']}",
         f"   Formato     : v{f['format']}",
         f"   Flags       : 0x{f['flags']:X}"]
    if f.get("declarado") and f.get("declarado") != f.get("size"):
        L.append(f"   Tamaño      : {f['size']} bytes reales · cabecera dice {f['declarado']}")
    else:
        L.append(f"   Tamaño      : {f['size']} bytes")
    L.append(f"   Cifrado     : {'sí (UnityCN real)' if f['encrypted'] else 'no'}")
    if f.get("fake_flag"):
        L.append("   Aviso       : traía la bandera de cifrado puesta sin estarlo (se limpió)")
    if f.get("reparado"):
        L.append(f"   Reparación  : {f.get('reparacion')}")
    L.append(f"   Objetos     : {f['objetos']}")
    return L


def build_report(res, a_name, b_name):
    L = []
    L.append("=" * 78)
    L.append("INFORME DE COMPARACIÓN")
    L.append("=" * 78)
    L.append(f"Original   : {a_name}  ({res['a']['size']} bytes)")
    L.append(f"Modificado : {b_name}  ({res['b']['size']} bytes)")
    L.append("")
    L += _ficha("ORIGINAL", res["a"])
    L.append("")
    L += _ficha("MODIFICADO", res["b"])
    L.append("")

    cambios = res["cambios"]
    L.append("-" * 78)
    L.append(f"CAMBIOS REALES: {len(cambios)} campo(s) en {len(res['objetos_cambiados'])} objeto(s)")
    L.append("-" * 78)
    if not cambios:
        L.append("No hay campos distintos entre los dos archivos.")
    por_obj = {}
    for c in cambios:
        por_obj.setdefault(c["pid"], {"name": c["name"], "type": c["type"], "campos": []})
        por_obj[c["pid"]]["campos"].append(c)
    for pid, info in por_obj.items():
        L.append("")
        L.append(f"### Path ID {pid}   [{info['type']}]   {info['name'] or '(sin nombre)'}")
        for c in info["campos"]:
            L.append(f"     {c['path']}")
            L.append(f"         antes  : {c['a']}")
            L.append(f"         después: {c['b']}")

    borrados = res.get("borrados") or []
    L.append("")
    L.append("-" * 78)
    L.append(f"OBJETOS QUE DESAPARECIERON EN EL MOD: {len(borrados)}")
    L.append("-" * 78)
    if not borrados:
        L.append("Ninguno: el mod no borra objetos, solo cambia valores.")
    for b in borrados:
        L.append("")
        L.append(f"### Path ID {b['pid']}   [{b['type']}]   {b['name'] or '(sin nombre)'}"
                 + ("   ← ERA UN SCRIPT" if b.get("es_script") else ""))
        L.append("     el original lo tiene y el mod NO → si lo copias, el juego pierde "
                 "ese script/objeto")
        for c in b["campos"]:
            L.append(f"     {c['path']} = {c['value']}")

    agre = res.get("agregados") or []
    L.append("")
    L.append("-" * 78)
    L.append(f"OBJETOS NUEVOS QUE AÑADE EL MOD: {len(agre)}")
    L.append("-" * 78)
    if not agre:
        L.append("Ninguno.")
    for a in agre:
        L.append(f"   + Path ID {a['pid']}   [{a['type']}]   {a['name'] or '(sin nombre)'}")

    ind = res.get("indice") or []
    if ind:
        L.append("")
        L.append("-" * 78)
        L.append(f"CAMBIOS EN EL ÍNDICE DE ASSETS (m_Container / m_PreloadTable): {len(ind)}")
        L.append("-" * 78)
        for c in ind[:80]:
            L.append(f"   Path ID {c['pid']} · {c['path']}")
            L.append(f"      antes  : {c['a']}")
            L.append(f"      después: {c['b']}")

    L.append("")
    L.append("-" * 78)
    L.append("LISTA CORTA (para copiar/pegar)")
    L.append("-" * 78)
    for c in cambios:
        L.append(f"{c['pid']} | {c['path']} | {c['a']} -> {c['b']}")

    L.append("")
    L.append("-" * 78)
    L.append("CÓMO REPLICARLO")
    L.append("-" * 78)
    L.append("AUTOMÁTICO (recomendado):")
    L.append("  1) Pestaña Comparar → abajo pon el archivo LIMPIO del OTRO build.")
    L.append("  2) Pulsa 'Aplicar estos cambios a otro bundle'.")
    L.append("     · Modo 'Path ID' → para el mismo build (mismo formato/plataforma).")
    L.append("     · Modo 'Nombre' → para otro build donde los Path ID cambian.")
    L.append("  3) Si el informe dice que desaparecieron objetos, marca 'copiar también "
             "los borrados'.")
    L.append("")
    L.append("A MANO:")
    L.append("  1) Abre el archivo LIMPIO (el original de tu build).")
    L.append("  2) Para cada línea de la lista de arriba: busca ese Path ID y cambia")
    L.append("     ese campo por el valor 'después'.")
    L.append("  3) Guarda el bundle y comprueba que NO quede la bandera de cifrado")
    L.append("     puesta (esta app ya la quita sola).")
    L.append("  4) Deja el archivo con el NOMBRE exacto del original de tu build.")
    L.append("")
    return "\n".join(L)


# ---------------------------------------------------------------- API
@app.post("/api/scan")
def api_scan():
    f = request.files.get("file")
    if not f:
        return jsonify(error="Falta el archivo"), 400
    name = safe_name(f.filename)
    job, d = new_job("scan")
    p = os.path.join(d, "src.bin")
    f.save(p)
    open(os.path.join(d, "name.txt"), "w", encoding="utf-8").write(name)
    diag = bc.diagnostico(open(p, "rb").read())
    try:
        op = bc.open_bundle(p, KEY, name)
    except Exception as e:
        shutil.rmtree(d, ignore_errors=True)
        return jsonify(error=str(e), diag=diag), 400
    objs = bc.list_objects(op.env)
    info = dict(op.info)
    info.pop("diag", None)
    info["objetos"] = len(objs)
    info["nombre"] = name
    info["cifrado"] = info["encrypted"]
    info["bandera_falsa"] = info["fake_flag"]
    info["sigs"] = bool(read_sigs(p))
    return jsonify(id=job, info=info, objects=objs, note=info["note"], diag=diag,
                   reparado=info["reparado"], reparacion=info["reparacion"],
                   reparaciones=info["reparaciones"])


@app.post("/api/fix")
def api_fix():
    """Arregla tamaño/bandera falsa y devuelve el archivo listo (sin reempaquetar)."""
    f = request.files.get("file")
    job = request.form.get("id")
    try:
        if f:
            j, d = new_job("fix")
            p = os.path.join(d, "src.bin")
            f.save(p)
            name = safe_name(f.filename)
            open(os.path.join(d, "name.txt"), "w", encoding="utf-8").write(name)
        else:
            d = job_dir(job)
            p = os.path.join(d, "src.bin")
            name = read_name(d)
        data, log, n = bc.reparar_bytes(open(p, "rb").read())
    except Exception as e:
        return jsonify(error=f"No pude arreglarlo: {e}"), 400
    log.append(f"el archivo resultante abre y tiene {n} objetos")
    return download(data, name, log, {"X-Size": str(len(data))})


def read_sigs(path):
    try:
        return bc.crypto_sigs(open(path, "rb").read())
    except Exception:
        return None


@app.get("/api/raw/<job>")
def api_raw(job):
    d = job_dir(job)
    return download(open(os.path.join(d, "src.bin"), "rb").read(), read_name(d))


@app.post("/api/dump")
def api_dump():
    f = request.files.get("file")
    job = request.form.get("id")
    try:
        if f:
            j, d = new_job("dump")
            p = os.path.join(d, "src.bin")
            f.save(p)
            name = safe_name(f.filename)
            open(os.path.join(d, "name.txt"), "w", encoding="utf-8").write(name)
        else:
            d = job_dir(job)
            p = os.path.join(d, "src.bin")
            name = read_name(d)
        op = bc.open_bundle(p, KEY, name)
    except Exception as e:
        return jsonify(error=str(e)), 400
    data = {}
    for o, tt in bc.iter_objects(op.env):
        data[str(o.path_id)] = {"type": o.type.name, "name": bc.obj_name(o, tt),
                                "typetree": tt}
    out = {"archivo": name, "info": op.info, "objetos": data}
    blob = json.dumps(out, ensure_ascii=False, indent=1, default=str).encode("utf-8", "replace")
    return download(blob, re.sub(r"\.[^.]+$", "", name) + ".dump.json")


_RE_BONE = re.compile(r"^meshData\.umaBones\[(\d+)\]\.(.+)$")


def _zona_por_pos(mesh, bi):
    """Zona aproximada según DÓNDE está colocado el hueso, no según su nombre.

    Los aimbots renombran un hueso cualquiera a «bone_Head» y lo cuelgan de la
    columna: por el nombre diría «cabeza», pero por la posición está en el cuello.
    Aquí se mide la distancia respecto al hueso del cuello y se clasifica.
    """
    bones = mesh.get("bones") or []
    if bi < 0 or bi >= len(bones):
        return ""
    pos = bones[bi].get("pos") or [0, 0, 0]
    t = abs(float(pos[0] or 0))
    cuello = next((x for x in bones
                   if (x.get("name") or "").lower() == "bone_neck"), None)
    if not cuello:
        return ""
    n = abs(float((cuello.get("pos") or [0])[0] or 0)) or 0.14
    r = t / n
    if r < 0.5:
        return "pecho"
    if r < 1.2:
        return "cuello"
    if r < 2.2:
        return "cabeza"
    return "encima de la cabeza"


def _anotar_cambios(cambios, env):
    """Añade a cada cambio el hueso y la zona a la que pertenece."""
    try:
        meshes = {str(m["pid"]): m for m in bc.bone_list(env)}
    except Exception:  # noqa: BLE001
        return
    for c in cambios:
        m = _RE_BONE.match(str(c.get("path") or ""))
        if not m:
            continue
        bi = int(m.group(1))
        mesh = meshes.get(str(c.get("pid")))
        if not mesh:
            continue
        bones = mesh.get("bones") or []
        if bi >= len(bones):
            continue
        b = bones[bi]
        c["hueso"] = b.get("name") or ""
        c["campo"] = m.group(2)
        c["zona"] = _zona_por_pos(mesh, bi) or b.get("zona") or ""
        c["malla"] = mesh.get("mesh") or mesh.get("name") or ""


def _resumen_mod(cambios, res, env):
    """Frase corta: qué es este mod y qué zona toca. Para no perderse."""
    out = []
    try:
        meshes = {str(m["pid"]): m for m in bc.bone_list(env)}
    except Exception:  # noqa: BLE001
        meshes = {}

    # 1) antena (matrices e33)
    ant = {}
    for c in cambios:
        mm = re.match(r"^meshData\.bindPoses\[(\d+)\]\.e33$", str(c.get("path") or ""))
        if not mm:
            continue
        idx = int(mm.group(1))
        ant.setdefault(idx, []).append(c)
    for idx, cs in sorted(ant.items()):
        vals = sorted({str(c.get("b")) for c in cs})
        horm = [c for c in cs if "Male" in str(c.get("name") or "")]
        muj = [c for c in cs if "Female" in str(c.get("name") or "")]
        if idx == 0:
            out.append("Antena: la matriz 0 (hueso de la antena, bone_Spine1) pasa a %s. "
                       "Es la receta buena: el cuerpo NO se deforma."
                       % ", ".join(vals))
        else:
            out.append("Antena rara: toca la matriz %d (no la 0) con valor %s. "
                       "Esto suele deformar el avatar." % (idx, ", ".join(vals)))
        if len(cs) > 6:
            out.append("Ojo: toca %d matrices de golpe (%d hombre / %d mujer). Si son todas, "
                       "el cuerpo se estira entero." % (len(cs), len(horm), len(muj)))

    # 2) huesos renombrados / recolocados (aimbot)
    grupos = {}
    for c in cambios:
        if c.get("campo") != "name":
            continue
        if str(c.get("b") or "").lower() not in ("bone_head", "bone_neck"):
            continue
        mm = re.search(r"\[(\d+)\]", c["path"] or "")
        if not mm:
            continue
        pid, bi = str(c.get("pid")), int(mm.group(1))
        mesh = meshes.get(pid) or {}
        zona = _zona_por_pos(mesh, bi) or "?"
        malla = str(mesh.get("mesh") or mesh.get("name") or "")
        gen = "hombre" if "Male" in malla else ("mujer" if "Female" in malla else "")
        esc_ = ""
        for x in cambios:
            if str(x.get("pid")) == pid and str(x.get("path", "")).endswith(
                    "umaBones[%d].scale.x" % bi):
                try:
                    esc_ = "%.3g" % float(x.get("b"))
                except Exception:  # noqa: BLE001
                    esc_ = str(x.get("b"))
        g = grupos.setdefault(zona, {"esc": {}, "padre": set()})
        if esc_ and gen:
            g["esc"][gen] = esc_
        elif esc_:
            g["esc"]["única"] = esc_

    for zona, g in grupos.items():
        escs = " / ".join("%s %s" % (k, v) if k != "única" else v
                          for k, v in g["esc"].items())
        out.append("Aimbot de %s: lleva un hueso falso llamado bone_Head dentro de esa zona%s. "
                   "El juego lo cuenta como cabeza al disparar ahí."
                   % (zona.upper(), (", escala " + escs) if escs else ""))
    if res.get("borrados"):
        out.append("Se borraron %d objeto(s) respecto al original." % len(res["borrados"]))
    if res.get("agregados"):
        out.append("Se añadieron %d objeto(s)." % len(res["agregados"]))
    if not out:
        out.append("Sin cambios de huesos ni de antena: el mod toca otros campos "
                   "(materiales, partículas, etc.).")
    return out


def _corto(e, es_mod=False):
    """Mensaje corto para la web: sin la lista de intentos internos."""
    completo = str(e)
    t = completo.split(" Probé:")[0].strip()
    if "descomprimen" in completo or "dañado" in completo or "corrupt" in completo.lower():
        extra = ("Ese archivo viene corrupto de origen: los bloques de datos no se "
                 "descomprimen, así que no hay nada que comparar. Pide otra copia del ")
        return t + " " + extra + ("mod (la que tienes está mal escrita)." if es_mod
                                  else "original.")
    return t


@app.post("/api/compare")
def api_compare():
    fa, fb = request.files.get("a"), request.files.get("b")
    if not fa or not fb:
        return jsonify(error="Faltan los dos archivos (original y modificado)"), 400
    job, d = new_job("cmp")
    pa, pb = os.path.join(d, "a.bin"), os.path.join(d, "b.bin")
    fa.save(pa)
    fb.save(pb)
    na, nb = safe_name(fa.filename), safe_name(fb.filename)
    open(os.path.join(d, "na.txt"), "w", encoding="utf-8").write(na)
    open(os.path.join(d, "nb.txt"), "w", encoding="utf-8").write(nb)
    try:
        oa = bc.open_bundle(pa, KEY, na)
    except Exception as e:
        shutil.rmtree(d, ignore_errors=True)
        return jsonify(error=f"No pude abrir el ORIGINAL: {_corto(e)}"), 400
    try:
        ob = bc.open_bundle(pb, KEY, nb)
    except Exception as e:
        shutil.rmtree(d, ignore_errors=True)
        return jsonify(error=f"No pude abrir el MODIFICADO: {_corto(e, es_mod=True)}"), 400

    # Dos bundles `shaders.*`: compararlos campo por campo no tiene sentido (cada
    # shader lleva su programa compilado dentro y entre dos builds cambia todo).
    # Lo útil es la tabla: qué shaders hay en cada uno y con qué Path ID.
    if bc.es_tabla_shaders(oa.env) or bc.es_tabla_shaders(ob.env):
        ma, mb = bc.mapa_shaders(oa.env), bc.mapa_shaders(ob.env)
        filas = []
        for nombre in sorted(set(ma) | set(mb)):
            pa_ = (ma.get(nombre) or [""])[0]
            pb_ = (mb.get(nombre) or [""])[0]
            if nombre in ma and nombre in mb:
                estado = "igual" if set(ma[nombre]) == set(mb[nombre]) else "cambia el Path ID"
            elif nombre in ma:
                estado = "solo en el ORIGINAL (se pierde)"
            else:
                estado = "solo en el MODIFICADO (nuevo)"
            filas.append({"shader": nombre, "original": pa_, "modificado": pb_,
                          "estado": estado})
        cambian = [f for f in filas if f["estado"] != "igual"]
        payload = {
            "id": job, "tipo": "tabla_shaders",
            "a": {"nombre": na, "shaders": len(ma), "objetos": len(list(oa.env.objects))},
            "b": {"nombre": nb, "shaders": len(mb), "objetos": len(list(ob.env.objects))},
            "tabla": filas[:900], "total": len(filas), "cambian": len(cambian),
            "resumen_mod": [
                f"Son dos tablas de shaders ({len(ma)} vs {len(mb)}): aquí no se comparan "
                f"campos, se compara la lista de shaders.",
                f"Shaders distintos: {len(cambian)} de {len(filas)}.",
                "Si lo que quieres es que un mod siga funcionando después de una "
                "actualización, usa la pestaña «Códigos / tras update».",
            ],
            "cambios": [], "objetos_cambiados": [], "borrados": [], "agregados": [],
            "indice": [], "solo_original": [], "solo_mod": [], "reglas": [],
        }
        open(os.path.join(d, "shaders.txt"), "w", encoding="utf-8").write(_utf(
            "SHADER\tORIGINAL\tMODIFICADO\tESTADO\n" + "\n".join(
                f"{f['shader']}\t{f['original']}\t{f['modificado']}\t{f['estado']}"
                for f in filas)))
        open(os.path.join(d, "shaders.json"), "w", encoding="utf-8").write(_utf(
            json.dumps({"original": na, "modificado": nb, "shaders": filas},
                       ensure_ascii=False, indent=1)))
        payload["informe"] = ("RESUMEN\n" + "=" * 50 + "\n" +
                              "\n".join("  · " + x for x in payload["resumen_mod"]))
        payload["descargas"] = {"txt": f"/api/file/{job}/shaders.txt",
                                "json": f"/api/file/{job}/shaders.json"}
        return jsonify(payload)

    res = bc.compare_envs(oa.env, ob.env)
    if res["objetos_a"] == 0:
        shutil.rmtree(d, ignore_errors=True)
        return jsonify(error="El archivo ORIGINAL está vacío por dentro (0 objetos): "
                            "no sirve como base para comparar. Usa el original real "
                            "de tu build."), 400
    if res["objetos_b"] == 0:
        shutil.rmtree(d, ignore_errors=True)
        return jsonify(error="El archivo MODIFICADO está vacío por dentro (0 objetos): "
                            "no es un mod, es un bundle en blanco."), 400

    def finfo(op, name):
        i = dict(op.info)
        i.pop("diag", None)
        i["nombre"] = name
        i["objetos"] = len({str(o.path_id) for o, tt in bc.iter_objects(op.env)
                            if tt is not None})
        return i

    cambios = res["cambios"]
    _anotar_cambios(cambios, ob.env)
    payload = {"id": job, "tipo": "bundle", "truncado": res.get("truncado", False),
               "a": finfo(oa, na), "b": finfo(ob, nb),
               "resumen_mod": _resumen_mod(cambios, res, ob.env),
               "cambios": cambios, "objetos_cambiados": res["objetos_cambiados"],
               "borrados": res["borrados"], "agregados": res["agregados"],
               "indice": res["indice"], "solo_original": res["solo_original"],
               "solo_mod": res["solo_mod"]}
    if res.get("truncado"):
        payload["resumen_mod"].append(
            "Hay más de 4000 cambios: enseño los primeros 4000 para que la página no "
            "se caiga. El .txt/.json de abajo trae lo mismo.")
    informe = "RESUMEN DEL MOD\n" + "=" * 60 + "\n"
    informe += "\n".join("  · " + x for x in payload["resumen_mod"]) + "\n\n"
    informe += build_report(payload, na, nb)
    payload["informe"] = informe
    reglas = [{"pid": c["pid"], "name": c["name"], "type": c["type"],
               "path": c["path"], "value": c["b"]} for c in cambios]
    payload["reglas"] = reglas
    open(os.path.join(d, "informe.txt"), "w", encoding="utf-8").write(_utf(informe))
    open(os.path.join(d, "cambios.json"), "w", encoding="utf-8").write(_utf(
        json.dumps({"archivo_original": na, "archivo_modificado": nb,
                    "cambios": cambios, "borrados": res["borrados"],
                    "agregados": res["agregados"], "reglas": reglas},
                   ensure_ascii=False, indent=1)))
    payload["descargas"] = {"txt": f"/api/file/{job}/informe.txt",
                            "json": f"/api/file/{job}/cambios.json",
                            "reglas": f"/api/file/{job}/reglas.json"}
    return jsonify(payload)


@app.post("/api/check")
def api_check():
    """Ficha del archivo: qué build es, qué mod lleva y si se puede trasladar."""
    f = request.files.get("file")
    if not f:
        return jsonify(error="Falta el archivo a revisar"), 400
    job, d = new_job("chk")
    pa = os.path.join(d, "a.bin")
    f.save(pa)
    na = safe_name(f.filename)
    open(os.path.join(d, "name.txt"), "w", encoding="utf-8").write(na)

    pb = nb = ""
    ref = request.files.get("ref") or request.files.get("target")
    if ref and ref.filename:
        pb = os.path.join(d, "b.bin")
        ref.save(pb)
        nb = safe_name(ref.filename)
        open(os.path.join(d, "nb.txt"), "w", encoding="utf-8").write(nb)
    try:
        res = ch.chequear(pa, na, pb, nb, KEY)
    except Exception as e:  # noqa: BLE001
        shutil.rmtree(d, ignore_errors=True)
        return jsonify(error="No pude abrir el archivo: " + str(e)[:300]), 400
    res["id"] = job
    res["nombre"] = na
    res["referencia_nombre"] = nb
    res["builds_conocidos"] = [{"nombre": b[0], "etiqueta": b[1]} for b in ch.BUILDS]
    return jsonify(res)


@app.post("/api/check/apply")
def api_check_apply():
    """Aplica a una pared gloo las reglas de siempre (colliders + parche IceWall)."""
    job = request.form.get("id", "")
    accion = request.form.get("accion", "pared")
    try:
        d = job_dir(job)
    except ValueError as e:
        return jsonify(error=str(e)), 400
    pa = os.path.join(d, "a.bin")
    if not os.path.exists(pa):
        return jsonify(error="Vuelve a subir el archivo: la sesión ya no está."), 400
    if accion not in ("pared", "pared_colliders"):
        return jsonify(error="Acción desconocida"), 400
    extra = str(request.form.get("extra", "0")).lower() in ("1", "true", "si", "sí", "on")
    try:
        ob = bc.open_bundle(pa, KEY, read_name(d))
        r = ch.reglas_pared(ob.env, colliders=True, icewall=(accion == "pared"),
                            extra=(extra and accion == "pared"))
        out = bc.save_bundle(ob.env)
        out = bc.pad_to(out, os.path.getsize(pa))
    except Exception as e:  # noqa: BLE001
        return jsonify(error="No pude escribir el archivo: " + str(e)[:300]), 400

    # verificación: se vuelve a abrir lo que se va a entregar
    ver = {"objetos": 0, "colisionadores": 0, "encendidos": 0, "parche": 0,
           "parche_extra": 0, "pids": []}
    try:
        vt = os.path.join(d, "ver.bin")
        open(vt, "wb").write(out)
        ov = bc.open_bundle(vt, KEY, read_name(d))
        pv = ch.analizar_pared(ov.env)
        ver = {"objetos": len({str(o.path_id) for o, tt in bc.iter_objects(ov.env)}),
               "colisionadores": pv["colisionadores"], "encendidos": pv["encendidos"],
               "parche": len(pv["parche"]), "parche_extra": len(pv["parche_extra"]),
               "pids": [x["pid"] for x in pv["parche"]]}
        os.remove(vt)
    except Exception as e:  # noqa: BLE001
        ver["error"] = str(e)[:200]

    open(os.path.join(d, "out.bin"), "wb").write(out)
    return jsonify(ok=True, log=r["log"], verificacion=ver,
                   descarga=f"/api/out/{job}", bytes=len(out))


@app.get("/api/file/<job>/<what>")
def api_file(job, what):
    d = job_dir(job)
    permitidos = ("informe.txt", "cambios.json", "reglas.json",
                  "informe-conversion.txt", "name.txt")
    if what not in permitidos:
        return jsonify(error="no existe"), 404
    p = os.path.join(d, what)
    if not os.path.exists(p):
        if what == "reglas.json":
            try:
                cj = json.load(open(os.path.join(d, "cambios.json"), encoding="utf-8"))
                open(p, "w", encoding="utf-8").write(
                    json.dumps(cj.get("reglas", []), ensure_ascii=False, indent=1))
            except Exception:
                return jsonify(error="no existe"), 404
        else:
            return jsonify(error="no existe"), 404
    return download(open(p, "rb").read(), what)


@app.get("/api/out/<job>")
def api_out(job):
    d = job_dir(job)
    p = os.path.join(d, "out.bin")
    if not os.path.exists(p):
        return jsonify(error="no existe"), 404
    name = read_name(d)
    log = []
    lp = os.path.join(d, "log.txt")
    if os.path.exists(lp):
        log = open(lp, encoding="utf-8").read().splitlines()
    return download(open(p, "rb").read(), name, log)


@app.post("/api/convert")
def api_convert():
    """Convierte un mod a otra plataforma/versión usando el original de destino."""
    fm = request.files.get("mod")
    ft = request.files.get("target")
    if not fm or not ft:
        return jsonify(error="Faltan el mod y el original del destino"), 400
    job, d = new_job("cvt")
    pm, pt = os.path.join(d, "mod.bin"), os.path.join(d, "target.bin")
    fm.save(pm)
    ft.save(pt)
    nmod = safe_name(fm.filename)
    ntgt = safe_name(ft.filename)
    log = []
    try:
        om = bc.open_bundle(pm, KEY, nmod)
    except Exception as e:
        shutil.rmtree(d, ignore_errors=True)
        return jsonify(error=f"El mod no se pudo abrir: {e}"), 400
    log.append(f"Mod: {nmod} · {len(list(om.env.objects))} objetos")
    if om.info["note"]:
        log.append(om.info["note"])

    tgt_buf = open(pt, "rb").read()
    th = bc.read_header(tgt_buf)
    if not th:
        shutil.rmtree(d, ignore_errors=True)
        return jsonify(error="El original de destino no es un UnityFS"), 400
    log.append(f"Destino: {ntgt} · Unity {th['unity_revision']} · {len(tgt_buf)} bytes")

    if request.form.get("index") == "1":
        try:
            with bc.silencio():
                ot = bc.open_bundle(pt, KEY, ntgt)
            n, l2 = bc.copy_index_from(om.env, ot.env)
            log += l2
            log.append(f"Índice igualado al destino: {n} objeto(s)")
        except Exception as e:
            log.append(f"aviso: no pude copiar el índice del destino ({e})")

    out = bc.save_bundle(om.env, request.form.get("packer") or "original")
    out, note = bc.force_header_from(out, tgt_buf)
    if note:
        log.append(note)
    if request.form.get("size") == "1":
        before = len(out)
        out = bc.pad_to(out, len(tgt_buf))
        if before < len(tgt_buf):
            log.append(f"tamaño igualado al original de destino: {len(out)} bytes")
        elif before > len(tgt_buf):
            log.append(f"el resultado pesa {before} bytes y el destino {len(tgt_buf)}: "
                       "no se recorta (rompería el archivo), se deja así")
        else:
            log.append(f"tamaño idéntico al destino: {len(out)} bytes")

    name = ntgt
    if request.form.get("rename") == "0":
        name = nmod
    out_name = os.path.join(d, "out.bin")
    open(out_name, "wb").write(out)
    open(os.path.join(d, "name.txt"), "w", encoding="utf-8").write(name)

    # comprobación: el resultado tiene que abrir y conservar los objetos
    resumen = {}
    chk = None
    try:
        chk = bc.open_bundle(out_name, KEY, name)
        n_obj = len({str(o.path_id) for o, tt in bc.iter_objects(chk.env)
                     if tt is not None})
        log.append(f"comprobación: el archivo final abre correctamente · {n_obj} objetos")
        if n_obj == 0:
            log.append("✗ AVISO: el archivo final quedó vacío, no lo uses")
    except Exception as e:
        log.append(f"✗ AVISO: el archivo final no abre: {e}")

    # qué se ha cambiado respecto al original de destino, en claro
    cambios = []
    borrados = []
    if chk is not None:
        try:
            with bc.silencio():
                ot2 = bc.open_bundle(pt, KEY, ntgt)
            cmp = bc.compare_envs(ot2.env, chk.env)
            cambios = cmp["cambios"]
            borrados = cmp["borrados"]
            log.append(f"comparado con el original de destino: {len(cambios)} campo(s) "
                       f"cambiados, {len(borrados)} objeto(s) desaparecidos")
            if borrados:
                log.append("ojo: el resultado no tiene objetos que sí están en el "
                           "original de destino (mira el informe)")
            resumen = {"objetos": len({str(o.path_id) for o, tt in bc.iter_objects(chk.env)
                                       if tt is not None}),
                       "cambios": len(cambios),
                       "objetos_cambiados": len(cmp["objetos_cambiados"]),
                       "borrados": [{"pid": b["pid"], "type": b["type"],
                                     "name": b["name"]} for b in borrados[:60]],
                       "tam_destino": len(tgt_buf), "tam_resultado": len(out)}
        except Exception as e:
            log.append(f"aviso: no pude comparar con el destino ({e})")

    inf_lines = [f"INFORME DE CONVERSIÓN",
                 f"mod        : {nmod}",
                 f"destino    : {ntgt}",
                 f"resultado  : {name}  ({len(out)} bytes)",
                 f"unity      : {th['unity_revision']}",
                 f"objetos    : {resumen.get('objetos', '?')}",
                 f"cambios    : {resumen.get('cambios', '?')} campos",
                 "", "--- DIARIO ---"]
    inf_lines += log
    if cambios:
        inf_lines += ["", "--- CAMBIOS RESPECTO AL ORIGINAL DE DESTINO ---"]
        for c in cambios:
            inf_lines.append(f"{c['pid']} | {c['path']} | {c['a']} -> {c['b']}")
    if borrados:
        inf_lines += ["", "--- OBJETOS QUE NO ESTÁN EN EL RESULTADO ---"]
        for b in borrados:
            inf_lines.append(f"{b['pid']} | {b['type']} | {b['name']}")
    open(os.path.join(d, "informe-conversion.txt"), "w", encoding="utf-8").write(
        "\n".join(inf_lines))
    open(os.path.join(d, "log.txt"), "w", encoding="utf-8").write("\n".join(log))
    return jsonify(id=job, nombre=name, size=len(out), log=log, resumen=resumen,
                   cambios=cambios[:400], borrados=[{"pid": b["pid"], "type": b["type"],
                                                     "name": b["name"]} for b in borrados],
                   descarga=f"/api/out/{job}",
                   informe_url=f"/api/file/{job}/informe-conversion.txt")


@app.post("/api/reverse")
def api_reverse():
    """Traslado al revés (Android → iOS) usando el original de iOS como molde.

    Es el mismo trabajo que «Convertir», pero con lo que tiene de especial el
    camino hacia iOS:

      · si el original de iOS trae la bandera de cifrado (0x200) puesta, la salida
        sale SIN ella (con la bandera puesta el juego intenta descifrar un archivo
        que está en claro y lo descarta);
      · si el original de iOS venía con el contenedor desplazado, no se copia su
        cabecera tal cual, porque arrastraría el mismo fallo;
      · si el original de iOS está cifrado de verdad, se avisa y no se entrega nada
        (aquí no se puede volver a cifrar la salida).

    Además se guarda la «firma» del mod antes del traslado (antena e33 y huesos
    escalados) y se vuelve a medir en el resultado: si se perdió algo, se dice.
    """
    fm = request.files.get("mod")
    ft = request.files.get("target")
    if not fm or not ft:
        return jsonify(error="Faltan el mod y el original de destino (el archivo de tu build)"), 400
    job, d = new_job("rev")
    pm, pt = os.path.join(d, "mod.bin"), os.path.join(d, "target.bin")
    fm.save(pm)
    ft.save(pt)
    nmod, ntgt = safe_name(fm.filename), safe_name(ft.filename)
    log = []

    # quién es quién: el nombre del assetindexer es la huella del build.
    # Ojo: NO se cambian de sitio aunque vengan al revés. Cambiarlos daría la vuelta
    # al resultado (saldría un archivo de la plataforma contraria a la que quiere).
    bm0 = ch.detectar_build(nmod)
    bt0 = ch.detectar_build(ntgt)
    if bm0["plataforma"] == "ios" and bt0["plataforma"] == "android":
        log.append("los archivos vienen al revés de como se pide en esta pestaña: el de arriba "
                   "es de iOS y el de abajo de Android. Lo dejo así porque el resultado que sale "
                   "es el correcto para ese caso (iOS → Android). Si querías el camino hacia "
                   "iPhone, pon arriba el mod de Android y abajo el original de iOS.")

    try:
        om = bc.open_bundle(pm, KEY, nmod)
    except Exception as e:
        shutil.rmtree(d, ignore_errors=True)
        return jsonify(error=f"El mod no se pudo abrir: {e}"), 400
    firma_src = ch.firma_mod(om.env)
    nobj_mod = firma_src["objetos"]

    # Un bundle `shaders.*` no se puede trasladar: los shaders van compilados para
    # cada plataforma. Lo que sí se traslada es el arma/ropa/pared, y sus Path ID
    # de shader se re-apuntan por nombre (pestaña «Códigos / tras update»).
    if bc.es_tabla_shaders(om.env):
        shutil.rmtree(d, ignore_errors=True)
        return jsonify(error=(
            "Eso es la TABLA DE SHADERS (shaders.*) y no se puede pasar de una "
            "plataforma a otra: los shaders van compilados para cada una, no son datos. "
            "Lo que sí se traslada es el arma/ropa/pared. Y si lo que quieres es que tus "
            "mods sigan funcionando cuando el juego se actualice, usa la pestaña "
            "«Códigos / tras update».")), 400
    log.append(f"Mod: {nmod} · {nobj_mod} objetos")
    if om.info["note"]:
        log.append(om.info["note"])

    tgt_buf = open(pt, "rb").read()
    if not bc.read_header(tgt_buf):
        shutil.rmtree(d, ignore_errors=True)
        return jsonify(error="El original de destino no es un UnityFS"), 400
    try:
        ot = bc.open_bundle(pt, KEY, ntgt)
    except Exception as e:
        shutil.rmtree(d, ignore_errors=True)
        return jsonify(error=f"El original de destino no se pudo abrir: {e}"), 400

    bm = ch.detectar_build(nmod, om.info, om.env)
    bt = ch.detectar_build(ntgt, ot.info, ot.env)
    log.append(f"Original de destino: {ntgt} · {bt['etiqueta']} · {len(tgt_buf)} bytes "
               f"· {len({str(o.path_id) for o, tt in bc.iter_objects(ot.env) if tt is not None})} objetos")
    if ot.info["note"]:
        log.append(ot.info["note"])
    dst_txt = ("original de iOS" if bt["plataforma"] == "ios"
               else "original de Android" if bt["plataforma"] == "android"
               else "original de destino")

    if ot.info.get("encrypted"):
        shutil.rmtree(d, ignore_errors=True)
        return jsonify(error="El original de iOS está cifrado de verdad (UnityCN). Puedo leerlo con "
                             "la clave, pero no puedo volver a cifrar la salida: el archivo saldría "
                             "en claro y el juego lo rechazaría. Súbeme el original de iOS ya "
                             "descifrado."), 400

    if bm["plataforma"] == "android" and bt["plataforma"] == "ios":
        log.append("dirección: Android → iOS ✔ (el archivo que sale es de iPhone)")
    elif bm["plataforma"] == "ios" and bt["plataforma"] == "android":
        log.append("dirección: iOS → Android (el archivo que sale es de Android). Esta pestaña es "
                   "para el camino contrario; si querías Android → iOS, cambia los archivos.")
    elif bm["plataforma"] == bt["plataforma"] == "android":
        log.append("aviso: el original de destino que subiste también es de Android. Si quieres ir a "
                   "iPhone, abajo tiene que ir el archivo de tu build de iOS.")
    elif bm["plataforma"] == bt["plataforma"] == "ios":
        log.append("aviso: los dos archivos son de iOS: esto no es un traslado cruzado.")
    else:
        log.append("aviso: no reconocí la plataforma por el nombre; sigo con lo que hay "
                   "(el contenedor y el nombre salen del original de destino).")

    if ot.info["flags"] & bc.UNITYCN_FLAG and not ot.info.get("encrypted"):
        log.append(f"el {dst_txt} trae la bandera de cifrado (0x200) puesta aunque el "
                   "contenido está en claro: la salida sale sin esa bandera, que es como el "
                   "juego la lee. Si se queda puesta, el bundle se descarta sin avisar.")

    if request.form.get("index", "1") == "1":
        try:
            n, l2 = bc.copy_index_from(om.env, ot.env)
            log += l2
            log.append(f"índice igualado al del {dst_txt}: {n} objeto(s)")
        except Exception as e:
            log.append(f"aviso: no pude copiar el índice del {dst_txt} ({e})")

    igualar_tam = request.form.get("size", "1") == "1"
    copiar_cabecera = not ot.info.get("reparado")
    if not copiar_cabecera:
        log.append(f"no copio la cabecera del {dst_txt} tal cual: venía con el contenedor "
                   f"desplazado ({ot.info.get('reparacion') or 'reparado'}) y arrastraría el fallo")

    def _guardar(cabecera: bool, tam: bool) -> bytes:
        data = bc.save_bundle(om.env, request.form.get("packer") or "original")
        if cabecera:
            data, note = bc.force_header_from(data, tgt_buf)
            if note:
                log.append(note)
        if tam:
            antes = len(data)
            data = bc.pad_to(data, len(tgt_buf))
            if len(data) != antes:
                log.append(f"tamaño igualado al {dst_txt}: {len(data)} bytes")
        return data

    name = ntgt if request.form.get("rename", "1") != "0" else nmod
    out = _guardar(copiar_cabecera, igualar_tam)
    out_name = os.path.join(d, "out.bin")
    open(out_name, "wb").write(out)

    def _abrir_tal_cual():
        o = bc.open_bundle(out_name, KEY, name)
        n = len({str(x.path_id) for x, tt in bc.iter_objects(o.env) if tt is not None})
        if o.info.get("reparado") or n == 0:
            raise ValueError("necesitó reparación al abrir o salió vacío")
        return o

    chk = None
    try:
        chk = _abrir_tal_cual()
    except Exception as e:
        log.append(f"la primera salida no abre tal cual ({e}): la rehago sin copiar la cabecera")
        out = _guardar(False, igualar_tam)
        open(out_name, "wb").write(out)
        try:
            chk = _abrir_tal_cual()
        except Exception as e2:
            shutil.rmtree(d, ignore_errors=True)
            return jsonify(error="El archivo resultante no abre tal cual, así que no te lo entrego: "
                                 f"{e2}", log=log), 400

    log.append("el archivo final abre tal cual, sin reparar nada ✔")

    # solo si lo piden: devolverle la bandera 0x200 que traía el original de iOS
    if request.form.get("flag") == "1" and (ot.info["flags"] & bc.UNITYCN_FLAG):
        h = bc.read_header(out)
        out = bc.fix_size(bc.set_flags(out, h, h["flags"] | bc.UNITYCN_FLAG))
        open(out_name, "wb").write(out)
        log.append("le he vuelto a poner la bandera de cifrado que traía tu original de iOS. "
                   "Si el juego dice que el archivo no vale, vuelve a generarlo sin marcar esa casilla.")
        try:
            o3 = bc.open_bundle(out_name, KEY, name)
            if o3.info.get("reparado"):
                log.append("ojo: con la bandera puesta el archivo necesita reparación al abrirlo. "
                           "Eso suele querer decir que el juego tampoco lo va a leer: quita la casilla.")
        except Exception as e:
            log.append(f"ojo: con la bandera puesta el archivo ya no abre ({e}): quita la casilla.")
    firma_out = ch.firma_mod(chk.env)
    dif_firma = ch.comparar_firmas(firma_src, firma_out)
    if dif_firma:
        log.append("✗ el mod no quedó igual que en el archivo de origen: " + "; ".join(dif_firma))
    elif firma_src["mallas"] == 0:
        log.append("firma del mod: este archivo no es un avatar (no hay antena ni huesos que "
                   "comprobar), así que solo se vigila que no se pierda ningún objeto")
    else:
        log.append("firma del mod comprobada: misma antena y mismos huesos que el archivo de origen")

    # qué cambia respecto al original de iOS que subiste
    cambios, borrados, resumen = [], [], {}
    try:
        with bc.silencio():
            ot2 = bc.open_bundle(pt, KEY, ntgt)
        cmp = bc.compare_envs(ot2.env, chk.env)
        cambios, borrados = cmp["cambios"], cmp["borrados"]
        log.append(f"comparado con tu {dst_txt}: {len(cambios)} campo(s) cambiados, "
                   f"{len(borrados)} objeto(s) desaparecidos, "
                   f"{len(cmp['agregados'])} objeto(s) nuevos")
        if borrados:
            log.append(f"ojo: el resultado no tiene objetos que sí están en el {dst_txt} "
                       "(mira el informe)")
        resumen = {"objetos": firma_out["objetos"],
                   "objetos_destino": len({str(o.path_id) for o, tt in bc.iter_objects(ot2.env)
                                           if tt is not None}),
                   "cambios": len(cambios), "objetos_cambiados": len(cmp["objetos_cambiados"]),
                   "borrados": [{"pid": b["pid"], "type": b["type"], "name": b["name"]}
                                for b in borrados[:60]],
                   "nuevos": [{"pid": b["pid"], "type": b["type"], "name": b["name"]}
                              for b in cmp["agregados"][:60]],
                   "tam_destino": len(tgt_buf), "tam_resultado": len(out)}
        if not ch.comparar_firmas(firma_src, ch.firma_mod(ot2.env)):
            log.append(f"ojo: el {dst_txt} que subiste ya trae lo mismo que el mod. El "
                       "resultado sale igual que ese archivo; si querías el original limpio de tu "
                       "build, súbelo sin tocar.")
    except Exception as e:
        log.append(f"aviso: no pude comparar con el {dst_txt} ({e})")

    open(os.path.join(d, "name.txt"), "w", encoding="utf-8").write(name)
    inf = ["INFORME DE TRASLADO (Android → iOS)",
           f"mod        : {nmod}  ({bm['etiqueta']})",
           f"original   : {ntgt}  ({bt['etiqueta']})",
           f"resultado  : {name}  ({len(out)} bytes)",
           f"objetos    : {firma_out['objetos']}",
           f"firma mod  : {'conservada' if not dif_firma else 'CAMBIADA'}",
           "", "--- DIARIO ---"] + log
    if dif_firma:
        inf += ["", "--- DIFERENCIAS DE LA FIRMA ---"] + dif_firma
    if cambios:
        inf += ["", "--- CAMBIOS RESPECTO AL ORIGINAL DE iOS ---"]
        inf += [f"{c['pid']} | {c['path']} | {c['a']} -> {c['b']}" for c in cambios]
    if borrados:
        inf += ["", "--- OBJETOS QUE NO ESTÁN EN EL RESULTADO ---"]
        inf += [f"{b['pid']} | {b['type']} | {b['name']}" for b in borrados]
    open(os.path.join(d, "informe-conversion.txt"), "w", encoding="utf-8").write("\n".join(inf))
    open(os.path.join(d, "log.txt"), "w", encoding="utf-8").write("\n".join(log))
    return jsonify(id=job, nombre=name, size=len(out), log=log, resumen=resumen,
                   destino=dst_txt,
                   firma={"conservada": not dif_firma, "dif": dif_firma,
                          "mod": firma_src, "resultado": firma_out},
                   cambios=cambios[:400],
                   borrados=[{"pid": b["pid"], "type": b["type"], "name": b["name"]}
                             for b in borrados],
                   descarga=f"/api/out/{job}",
                   informe_url=f"/api/file/{job}/informe-conversion.txt")


@app.post("/api/replicate")
def api_replicate():
    """Copia los cambios de una comparación a un bundle limpio de otro build."""
    ft = request.files.get("target")
    if not ft:
        return jsonify(error="Falta el archivo limpio donde aplicar los cambios"), 400
    try:
        rules = json.loads(request.form.get("rules") or "[]")
    except Exception:
        return jsonify(error="Las reglas no son JSON válido"), 400
    match = request.form.get("match") or "pid"
    try:
        borrar = json.loads(request.form.get("borrar") or "[]")
    except Exception:
        borrar = []
    if not rules and not borrar:
        return jsonify(error="No hay cambios que aplicar (compara dos archivos antes)"), 400
    job, d = new_job("rep")
    pt = os.path.join(d, "target.bin")
    ft.save(pt)
    ntgt = safe_name(ft.filename)
    open(os.path.join(d, "ntgt.txt"), "w", encoding="utf-8").write(ntgt)
    tgt_buf = open(pt, "rb").read()
    try:
        ot = bc.open_bundle(pt, KEY, ntgt)
    except Exception as e:
        shutil.rmtree(d, ignore_errors=True)
        return jsonify(error=f"No pude abrir el archivo limpio: {e}"), 400
    log = [f"base: {ntgt} · {len(borrar)} borrado(s) previstos · modo {match}"]
    if ot.info["note"]:
        log.append(ot.info["note"])
    ok, log = bc.apply_rules(ot.env, rules, log=log, match=match)
    n_borr = 0
    if request.form.get("deletes") == "1" and borrar:
        n_borr, log = bc.delete_objects(ot.env, borrar, log=log)
    if ok == 0 and n_borr == 0:
        return jsonify(error="No se pudo aplicar ningún cambio: los Path ID / nombres "
                             "no coinciden con este archivo. Prueba el modo 'Nombre'.",
                       log=log), 400
    out = bc.save_bundle(ot.env, request.form.get("packer") or "original")
    out, note = bc.force_header_from(out, tgt_buf)
    if note:
        log.append(note)
    if request.form.get("size") == "1" and len(out) < len(tgt_buf):
        out = bc.pad_to(out, len(tgt_buf))
        log.append(f"tamaño igualado al original: {len(out)} bytes")
    out_name = os.path.join(d, "out.bin")
    open(out_name, "wb").write(out)
    open(os.path.join(d, "name.txt"), "w", encoding="utf-8").write(ntgt)

    resumen, cambios, borrados = {}, [], []
    try:
        chk = bc.open_bundle(out_name, KEY, ntgt)
        n_obj = len({str(o.path_id) for o, tt in bc.iter_objects(chk.env)
                     if tt is not None})
        log.append(f"comprobación: el archivo final abre correctamente · {n_obj} objetos")
        with bc.silencio():
            ot2 = bc.open_bundle(pt, KEY, ntgt)
        cmp = bc.compare_envs(ot2.env, chk.env)
        cambios, borrados = cmp["cambios"], cmp["borrados"]
        log.append(f"comprobado: {len(cambios)} campo(s) cambiados respecto a la base")
        resumen = {"objetos": n_obj, "cambios": len(cambios),
                   "objetos_cambiados": len(cmp["objetos_cambiados"]),
                   "borrados_count": len(borrados)}
    except Exception as e:
        log.append(f"✗ AVISO: el archivo final no abre: {e}")
    inf = ["INFORME DE COPIA DE CAMBIOS", f"base: {ntgt}", f"resultado: {len(out)} bytes",
           "", "--- DIARIO ---"] + log
    if cambios:
        inf += ["", "--- CAMBIOS APLICADOS ---"]
        inf += [f"{c['pid']} | {c['path']} | {c['a']} -> {c['b']}" for c in cambios]
    open(os.path.join(d, "informe-conversion.txt"), "w", encoding="utf-8").write(
        "\n".join(inf))
    open(os.path.join(d, "log.txt"), "w", encoding="utf-8").write("\n".join(log))
    return jsonify(id=job, nombre=ntgt, size=len(out), log=log, resumen=resumen,
                   cambios=cambios[:400], descarga=f"/api/out/{job}",
                   informe_url=f"/api/file/{job}/informe-conversion.txt")


@app.post("/api/patch")
def api_patch():
    f = request.files.get("file")
    job = request.form.get("id")
    try:
        rules = json.loads(request.form.get("rules") or "[]")
    except Exception:
        return jsonify(error="Las reglas no son JSON válido"), 400
    try:
        if f:
            j, d = new_job("pat")
            p = os.path.join(d, "src.bin")
            f.save(p)
            name = safe_name(f.filename)
            open(os.path.join(d, "name.txt"), "w", encoding="utf-8").write(name)
        else:
            d = job_dir(job)
            p = os.path.join(d, "src.bin")
            name = read_name(d)
        op = bc.open_bundle(p, KEY, name)
    except Exception as e:
        return jsonify(error=str(e)), 400
    if not rules:
        return jsonify(error="No hay reglas para aplicar"), 400
    ok, log = bc.apply_rules(op.env, rules)
    if ok == 0:
        return jsonify(error="Ninguna regla se pudo aplicar", log=log), 400
    out = bc.save_bundle(op.env, request.form.get("packer") or "original")
    try:
        out = bc.pad_to(out, os.path.getsize(p))
    except Exception:  # noqa: BLE001
        pass
    log.append(f"{ok} cambio(s) aplicados")
    return download(out, name, log)


@app.post("/api/bones")
def api_bones():
    job = request.form.get("id")
    f = request.files.get("file")
    try:
        if f:
            j, d = new_job("bon")
            p = os.path.join(d, "src.bin")
            f.save(p)
            open(os.path.join(d, "name.txt"), "w", encoding="utf-8").write(safe_name(f.filename))
            job = j
        else:
            d = job_dir(job)
            p = os.path.join(d, "src.bin")
        op = bc.open_bundle(p, KEY, read_name(d))
    except Exception as e:
        return jsonify(error=str(e)), 400
    return jsonify(id=job, meshes=bc.bone_list(op.env))


@app.post("/api/bones/set")
def api_bones_set():
    """Aplica cambios de huesos (escala/posición) y devuelve el bundle."""
    job = request.form.get("id")
    try:
        edits = json.loads(request.form.get("edits") or "[]")
    except Exception:
        return jsonify(error="edits no es JSON válido"), 400
    try:
        d = job_dir(job)
        p = os.path.join(d, "src.bin")
        name = read_name(d)
        op = bc.open_bundle(p, KEY, name)
    except Exception as e:
        return jsonify(error=str(e)), 400
    rules = []
    for e in edits:
        pid, bi = str(e["pid"]), int(e["i"])
        for axis in ("scale", "position"):
            for k, ax in enumerate("xyz"):
                key = f"{axis}{ax}"
                if key in e and e[key] not in (None, ""):
                    rules.append({"pid": pid, "path": f"meshData.umaBones[{bi}].{axis}.{ax}",
                                  "value": e[key]})
    if not rules:
        return jsonify(error="No hay valores que cambiar"), 400
    ok, log = bc.apply_rules(op.env, rules)
    out = bc.save_bundle(op.env, "original")
    try:
        out = bc.pad_to(out, os.path.getsize(p))
    except Exception:  # noqa: BLE001
        pass
    log.append(f"{ok} hueso(s) cambiados")
    return download(out, name, log)


# ---------------------------------------------------------------- antena
def _antena_files():
    """Archivos subidos, con la clave UnityCN de la pestaña «Clave» ya puesta."""
    an.poner_clave(KEY)
    fs = request.files.getlist("file") or request.files.getlist("files")
    return [f for f in fs if f and f.filename]


def _flag(nombre):
    v = str(request.form.get(nombre) or "").strip().lower()
    return v in ("1", "true", "si", "sí", "yes", "on", "si")


def _perfil_form():
    try:
        return json.loads(request.form.get("perfil") or "{}") or {}
    except Exception:
        return None


def _clave_antena():
    """Pasa a antena la misma clave UnityCN que se usa en el resto de la app.

    Sin esto, un bundle cifrado de verdad se quedaba en «no pude descomprimir»
    aunque tuvieras la clave puesta en la pestaña Clave.
    """
    an.poner_clave(request.form.get("clave") or KEY or "")


@app.post("/api/antena/scan")
def api_antena_scan():
    """Radiografía de uno o varios avatares: matrices de bindPoses y su estado."""
    _clave_antena()
    fs = _antena_files()
    if not fs:
        return jsonify(error="Sube al menos un archivo"), 400
    profundo = _flag("profundo")
    salida = []
    tot = {"archivos": 0, "con_matrices": 0, "arrays": 0, "matrices": 0,
           "e33_1": 0, "e33_100": 0, "e33_otros": 0, "profundos": 0}
    for f in fs:
        nombre = safe_name(f.filename)
        raw = f.read()
        item = {"nombre": nombre, "peso": len(raw)}
        try:
            a = an.analizar(raw, profundo=profundo)
            item.update(ok=True, bundle=a["bundle"], mallas=a["mallas"],
                        totales=a["totales"], aviso=a.get("aviso", ""))
            tot["archivos"] += 1
            if a["totales"]["matrices"]:
                tot["con_matrices"] += 1
            for k in ("arrays", "matrices", "e33_1", "e33_100", "e33_otros"):
                tot[k] += a["totales"].get(k, 0)
            tot["profundos"] += a["totales"].get("matrices_profundas", 0)
        except Exception as e:
            item.update(ok=False, error=str(e), diag=an.diagnostico(raw))
        salida.append(item)
    return jsonify(archivos=salida, totales=tot, profundo=profundo)


@app.post("/api/antena/dump")
def api_antena_dump():
    """Descarga el volcado en texto de cada archivo (cabecera, bloques, objetos,
    matrices, reglas). Un .txt si subes uno; un ZIP si subes varios."""
    _clave_antena()
    fs = _antena_files()
    if not fs:
        return jsonify(error="Sube al menos un archivo"), 400
    profundo = _flag("profundo")
    perfil = _perfil_form()
    if perfil is None:
        return jsonify(error="Las reglas por archivo no son JSON válido"), 400
    salidas, log = [], []
    for f in fs:
        nombre = safe_name(f.filename)
        raw = f.read()
        reglas = None
        if perfil:
            v, m, pf = an.regla_para(nombre, perfil)
            reglas = {"archivo": nombre, "valor_e33": v, "modo": m, "profundo": pf}
        try:
            txt = an.dump(raw, nombre, reglas=reglas, profundo=profundo)
        except Exception as e:  # noqa: BLE001
            txt = ("DUMP ANTENA\n" + "=" * 72 + "\nArchivo: " + nombre +
                   "\n\nNo se pudo volcar:\n" + str(e) + "\n")
        base = os.path.splitext(nombre)[0] or "bundle"
        salidas.append((base + "_dump.txt", txt.encode("utf-8")))
        log.append("%s: dump de %d bytes" % (nombre, len(txt.encode("utf-8"))))
    if len(salidas) == 1:
        return download(salidas[0][1], salidas[0][0], log)
    return download(an.zip_de(salidas), "dumps-antena.zip", log)


@app.post("/api/antena/apply")
def api_antena_apply():
    """Pone e33 = valor en las matrices de bindPoses y devuelve el bundle (o un zip)."""
    _clave_antena()
    fs = _antena_files()
    if not fs:
        return jsonify(error="Sube al menos un archivo"), 400
    try:
        valor = float((request.form.get("valor") or "20").replace(",", "."))
    except Exception:
        return jsonify(error="El valor de e33 tiene que ser un número (ej.: 20)"), 400
    modo = (request.form.get("modo") or "antena").strip().lower()
    if modo not in an.MODOS_VALIDOS:
        modo = "antena"
    huesos = [x for x in str(request.form.get("huesos") or "").replace(";", ",").split(",")
              if x.strip()]
    profundo = _flag("profundo")
    guardadas = _perfil_form()
    if guardadas is None:
        return jsonify(error="Las reglas por archivo no son JSON válido"), 400
    # lo que vale es lo que hay en pantalla; las reglas guardadas solo mandan por nombre
    perfil = {"por_defecto": {"valor": valor, "modo": modo, "profundo": profundo},
              "reglas": (guardadas or {}).get("reglas") or []}

    log, detalle, salidas = [], [], []
    for f in fs:
        nombre = safe_name(f.filename)
        v, m, pf = an.regla_para(nombre, perfil)
        raw = f.read()
        try:
            data, cambios, resumen = an.aplicar(raw, v, m, pf, huesos)
        except an.AntenaError as e:
            log.append("%s: %s" % (nombre, e))
            detalle.append({"nombre": nombre, "ok": False, "motivo": str(e)})
            continue
        except Exception as e:  # noqa: BLE001
            log.append("%s: error inesperado (%s)" % (nombre, e))
            detalle.append({"nombre": nombre, "ok": False, "motivo": str(e)})
            continue
        ver = an.verificar(raw, data, v, pf)
        salidas.append((nombre, data))
        log.append("%s: %d matriz/matrices a e33 = %g (%s) · %d bytes cambiados · "
                   "verificado %d/%d · %d bytes"
                   % (nombre, resumen["tocadas"], v, resumen.get("nota") or m,
                      ver["bytes_distintos"], ver["e33_ok"], ver["matrices"], len(data)))
        detalle.append({"nombre": nombre, "ok": True, "valor": v, "modo": m,
                        "profundo": bool(pf), "cambios": cambios,
                        "resumen": resumen, "verificacion": ver,
                        "huesos": resumen.get("huesos") or []})

    if not salidas:
        return jsonify(error="No se pudo aplicar a ningún archivo", log=log, detalle=detalle), 400

    cab = {"X-Detalle": json.dumps(detalle, ensure_ascii=True)}
    if len(salidas) == 1:
        nombre, data = salidas[0]
        return download(data, nombre, log, cab)

    informe = ["INFORME ANTENA", "=" * 60, ""]
    informe += log
    informe += ["", "Detalle por archivo", "-" * 60]
    for d in detalle:
        if d.get("ok"):
            informe.append("%s  e33 = %g  modo %s%s"
                           % (d["nombre"], d["valor"], d["modo"],
                              " (escaneo profundo)" if d.get("profundo") else ""))
            if d.get("huesos"):
                informe.append("   huesos tocados: %s" % ", ".join(d["huesos"]))
            for c in d["cambios"]:
                informe.append("   · Path ID %s · %d matrices · %s -> %g%s"
                               % (c["path_id"], c["matrices"], c.get("antes"), c["despues"],
                                  (" · " + ", ".join(c["huesos"])) if c.get("huesos") else ""))
        else:
            informe.append("%s  SIN CAMBIOS: %s" % (d["nombre"], d.get("motivo", "")))
    paquete = an.zip_de(salidas + [("_informe-antena.txt", "\n".join(informe).encode("utf-8"))])
    return download(paquete, "avatares-antena.zip", log, cab)


# ---------------------------------------------------------------- colores
@app.post("/api/colores/scan")
def api_colores_scan():
    """Lista los colores del bundle: materiales y partículas (efectos)."""
    f = request.files.get("file")
    if not f:
        return jsonify(error="Sube un bundle"), 400
    raw = f.read()
    try:
        d = co.listar(raw)
    except co.ColorError as e:
        return jsonify(error=str(e)), 400
    except Exception as e:  # noqa: BLE001
        return jsonify(error="No pude leer los colores: %s" % e), 400
    d["nombre"] = safe_name(f.filename)
    d["peso"] = len(raw)
    d["paleta"] = {k: v for k, v in (
        ("rojo", "#FF2020"), ("sangre", "#8B0000"), ("naranja", "#FF7A00"),
        ("dorado", "#FFC400"), ("amarillo", "#FFE600"), ("lima", "#A6FF00"),
        ("verde", "#00FF66"), ("cyan", "#00E5FF"), ("celeste", "#3FA9FF"),
        ("azul", "#0044FF"), ("violeta", "#8A2BE2"), ("morado", "#C400FF"),
        ("rosa", "#FF2FA8"), ("blanco", "#FFFFFF"), ("hielo", "#BFE9FF"),
        ("negro", "#000000"))}
    return jsonify(d)


@app.post("/api/colores/apply")
def api_colores_apply():
    """Aplica los colores elegidos y devuelve el bundle con el mismo nombre."""
    f = request.files.get("file")
    if not f:
        return jsonify(error="Sube el bundle otra vez"), 400
    try:
        cambios = json.loads(request.form.get("cambios") or "[]")
    except Exception:
        return jsonify(error="Los colores no son JSON válido"), 400
    if not cambios:
        return jsonify(error="No hay ningún color marcado"), 400
    raw = f.read()
    nombre = safe_name(f.filename)
    try:
        data, log = co.aplicar(raw, cambios)
    except co.ColorError as e:
        return jsonify(error=str(e)), 400
    except Exception as e:  # noqa: BLE001
        return jsonify(error="No pude aplicar los colores: %s" % e), 400
    return download(data, nombre, log)


# ------------------------------------------------- paredes gloo (sin comparar)
@app.post("/api/walls/scan")
def api_walls_scan():
    """Solo mira la pared: cuántos colisionadores tiene y si lleva el parche."""
    fs = [f for f in (request.files.getlist("file") or request.files.getlist("files"))
          if f and f.filename]
    if not fs:
        return jsonify(error="Sube al menos una pared (optionalab_weapon_…)"), 400
    detalle = []
    for f in fs:
        nombre = safe_name(f.filename)
        raw = f.read()
        tmp = os.path.join(UP, "pared-eye-" + uuid.uuid4().hex[:10] + ".bundle")
        open(tmp, "wb").write(raw)
        try:
            ob = bc.open_bundle(tmp, KEY, nombre)
            ficha = ch.analizar_pared(ob.env)
            objetos = len({str(o.path_id) for o, tt in bc.iter_objects(ob.env)})
            detalle.append({"ok": True, "nombre": nombre, "peso": len(raw),
                            "objetos": objetos,
                            "colisionadores": ficha["colisionadores"],
                            "encendidos": ficha["encendidos"],
                            "parche": [x["nombre"] for x in ficha["parche"]],
                            "parche_extra": [x["nombre"] for x in ficha["parche_extra"]],
                            "icewall_objetos": ficha["icewall_objetos"]})
        except Exception as e:  # noqa: BLE001
            detalle.append({"ok": False, "nombre": nombre, "peso": len(raw),
                            "motivo": str(e)[:250]})
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
    return jsonify(archivos=detalle, total=len(detalle))


@app.post("/api/walls/apply")
def api_walls_apply():
    """Reglas fijas: colisionadores a false + fuera el script IceWall.

    No compara con nada ni necesita el original: sube la pared y sale lista.
    """
    fs = [f for f in (request.files.getlist("file") or request.files.getlist("files"))
          if f and f.filename]
    if not fs:
        return jsonify(error="Sube al menos una pared (optionalab_weapon_…)"), 400
    extra = _flag("extra")
    detalle, salidas, log = [], [], []
    for f in fs:
        nombre = safe_name(f.filename)
        try:
            r = paredes.aplicar(f.read(), nombre, KEY, extra, UP)
        except Exception as e:  # noqa: BLE001
            log.append("✗ %s · %s" % (nombre, str(e)[:200]))
            detalle.append({"ok": False, "nombre": nombre, "motivo": str(e)[:250]})
            continue
        salidas.append((nombre, r["data"]))
        a, b = r["antes"], r["despues"]
        log.append("✓ %s · colisionadores %d → %d encendidos · IceWall %s · %d bytes"
                   % (nombre, a["encendidos"], b["encendidos"],
                      "fuera" if a["parche"] and not b["parche"] else "no estaba",
                      r["bytes"]))
        detalle.append({"ok": True, "nombre": nombre, "antes": a, "despues": b,
                        "bytes": r["bytes"], "aviso": r["aviso"],
                        "colliders_apagados": r["colliders_apagados"],
                        "borrados": r["borrados"], "log": r["log"]})

    if not salidas:
        return jsonify(error="No se pudo preparar ninguna pared", detalle=detalle, log=log), 400

    cab = {"X-Detalle": json.dumps(detalle, ensure_ascii=True)}
    if len(salidas) == 1:
        return download(salidas[0][1], salidas[0][0], log, cab)
    paquete = an.zip_de(salidas + [("_informe-paredes.txt", paredes.informe(detalle))])
    return download(paquete, "paredes-traspasables.zip", log, cab)


# ------------------------------------------------------------ hologramas
@app.post("/api/holo/scan")
def api_holo_scan():
    """Lista los materiales del bundle, con su shader y en qué objeto se ven."""
    f = request.files.get("file")
    if not f:
        return jsonify(error="Sube el bundle (arma, ropa o pared)"), 400
    job, d = new_job("holo")
    pa = os.path.join(d, "a.bin")
    f.save(pa)
    na = safe_name(f.filename)
    open(os.path.join(d, "name.txt"), "w", encoding="utf-8").write(na)
    try:
        ob = bc.open_bundle(pa, KEY, na)
    except Exception as e:  # noqa: BLE001
        shutil.rmtree(d, ignore_errors=True)
        return jsonify(error="No pude abrir el archivo: " + _corto(e)), 400

    # El error nº1 de esta pestaña: subir el `shaders.*` (la tabla de shaders)
    # como si fuera el arma. Ahí no hay nada que pintar: hay que decirlo claro.
    if bc.es_tabla_shaders(ob.env):
        shutil.rmtree(d, ignore_errors=True)
        return jsonify(error=(
            "Esto es la TABLA DE SHADERS (shaders.*), no el arma. Aquí no se puede "
            "pintar nada: esta pestaña cambia el material del arma/ropa/pared. "
            "Súbelo así: arriba el bundle del arma (optionalab_weapon_058…) y el "
            "shaders.* en la casilla de abajo (o al revés, da igual la plataforma).")), 400

    try:
        res = holo.analizar(ob.env)
    except Exception as e:  # noqa: BLE001
        shutil.rmtree(d, ignore_errors=True)
        return jsonify(error="No pude leer los materiales: " + _corto(e)), 400

    res["shaders_propios"] = []
    res["resuelto_por_nombre"] = False
    fs = request.files.get("shaders")
    if fs and fs.filename:
        ps = os.path.join(d, "shaders.bin")
        fs.save(ps)
        try:
            obs = bc.open_bundle(ps, KEY, safe_name(fs.filename))
            lista = holo.shaders_de(obs.env)
            res["shaders_propios"] = [{"pid": x["pid"], "nombre": x["nombre"]} for x in lista[:400]]
            res["total_shaders"] = len(lista)
            res["recetas"] = holo.recetas_json(lista)
            res["resuelto_por_nombre"] = True
            open(os.path.join(d, "shaders.json"), "w", encoding="utf-8").write(_utf(
                json.dumps(lista, ensure_ascii=False)))
            # ¿los materiales del bundle apuntan a shaders que existen en ESTE build?
            conocidos = {x["pid"] for x in lista}
            nombres = {x["pid"]: x["nombre"] for x in lista}
            for m in res["materiales"]:
                if not m["shader_nombre"]:
                    m["shader_nombre"] = nombres.get(m["shader_pid"], "")
                if m["shader_file"]:
                    m["shader_existe"] = m["shader_pid"] in conocidos
            faltan = [m for m in res["materiales"]
                      if m["shader_file"] and m["shader_pid"] not in conocidos]
            res["shaders_que_faltan"] = len(faltan)
            res["ejemplos_faltan"] = [m["nombre"] for m in faltan[:8]]
        except Exception as e:  # noqa: BLE001
            res["aviso_shaders"] = ("No pude leer ese bundle de shaders: %s. Se usarán "
                                    "los Path ID de la tabla de siempre." % _corto(e))

    res["id"] = job
    res["nombre"] = na
    res["peso"] = os.path.getsize(pa)
    return jsonify(res)


@app.post("/api/holo/apply")
def api_holo_apply():
    """Cambia el shader (y el color) de los materiales elegidos, con una receta."""
    job = request.form.get("id", "")
    try:
        d = job_dir(job)
    except ValueError as e:
        return jsonify(error=str(e)), 400
    pa = os.path.join(d, "a.bin")
    if not os.path.exists(pa):
        return jsonify(error="Vuelve a subir el archivo: la sesión ya no está."), 400
    try:
        pids = json.loads(request.form.get("pids") or "[]")
    except Exception:
        return jsonify(error="La lista de materiales no es válida"), 400
    if not isinstance(pids, list) or not pids:
        return jsonify(error="Marca al menos un material"), 400

    receta_id = (request.form.get("receta") or "").strip()
    receta = holo.POR_ID.get(receta_id) if receta_id else None
    try:
        codigo = request.form.get("codigo") or (receta or {}).get("codigo") or ""
        shader_pid = holo.resolver_codigo(codigo)
    except ValueError as e:
        return jsonify(error=str(e)), 400

    # Si subió su `shaders.*`, mando el Path ID real de SU build para ese shader.
    lista = None
    ps = os.path.join(d, "shaders.json")
    if os.path.exists(ps):
        try:
            lista = json.load(open(ps, encoding="utf-8"))
        except Exception:
            lista = None
    if lista and receta:
        real = holo.resolver_por_nombre(lista, receta["shader"])
        if real:
            shader_pid = real
        elif receta["grupo"] in ("holo", "pared"):
            return jsonify(error=(
                "En el shaders.* que subiste no está '%s', así que ese efecto no puede "
                "funcionar en este build. Sube el shaders.* correcto o elige otro efecto."
                % receta["shader"])), 400

    color = None
    hexc = (request.form.get("color") or "").strip().lstrip("#")
    if hexc:
        try:
            if len(hexc) == 8:
                r, g, b, a = (int(hexc[i:i + 2], 16) / 255 for i in (0, 2, 4, 6))
            elif len(hexc) == 6:
                r, g, b = (int(hexc[i:i + 2], 16) / 255 for i in (0, 2, 4))
                a = 1.0
            else:
                raise ValueError
        except Exception:
            return jsonify(error="El color no es válido"), 400
        color = (round(r, 5), round(g, 5), round(b, 5), round(a, 3))
    prop = (request.form.get("prop") or "").strip()
    nombre_archivo = read_name(d)

    try:
        ob = bc.open_bundle(pa, KEY, nombre_archivo)
        transparente = str(request.form.get("transparente") or "1").strip().lower()
        r = holo.aplicar(ob.env, pids, shader_pid, color=color, prop=prop,
                         receta=receta,
                         transparente=transparente not in ("0", "false", "no", "off"))
        out = bc.save_bundle(ob.env)
        out = bc.pad_to(out, os.path.getsize(pa))
    except Exception as e:  # noqa: BLE001
        return jsonify(error="No pude escribir el archivo: " + _corto(e)), 400

    # comprobación de verdad: se reabre lo que se entrega y se mira el material
    ver = {"materiales": 0, "con_shader": 0, "color_aplicado": 0,
           "en_tu_build": None, "los_usa_un_renderer": 0}
    try:
        vt = os.path.join(d, "ver.bin")
        open(vt, "wb").write(out)
        ov = bc.open_bundle(vt, KEY, nombre_archivo)
        uso, _donde = holo._uso_materiales(ov.env)
        pids_s = [str(p) for p in pids]
        for o, tt in bc.iter_objects(ov.env):
            if o.type.name != "Material" or not isinstance(tt, dict):
                continue
            if str(o.path_id) not in pids_s:
                continue
            ver["materiales"] += 1
            if str((tt.get("m_Shader") or {}).get("m_PathID")) == str(shader_pid):
                ver["con_shader"] += 1
            if uso.get(str(o.path_id)):
                ver["los_usa_un_renderer"] += 1
            if color:
                objetivos_col = ([prop] if prop else []) + list(
                    (receta or {}).get("colores") or [])
                for par in (tt.get("m_SavedProperties") or {}).get("m_Colors") or []:
                    try:
                        if par[0] in objetivos_col and \
                                abs(par[1].get("r", 0) - color[0]) < 1e-3:
                            ver["color_aplicado"] += 1
                            break
                    except Exception:
                        pass
        os.remove(vt)
        if lista:
            ver["en_tu_build"] = any(x["pid"] == str(shader_pid) for x in lista)
    except Exception as e:  # noqa: BLE001
        ver["error"] = _corto(e)

    open(os.path.join(d, "out.bin"), "wb").write(out)
    return jsonify(ok=True, cambios=r["tocados"], fallidos=r["fallidos"],
                   shader=shader_pid, receta=receta_id or "manual",
                   props=r.get("props_escritas") or [], avisos=r.get("avisos") or [],
                   verificacion=ver, bytes=len(out),
                   descarga=f"/api/holo/out/{job}", nombre=nombre_archivo)


@app.post("/api/codigos/map")
def api_codigos_map():
    """Mapa de Path ID viejos → nuevos entre dos tablas de shaders."""
    fv, fn = request.files.get("viejo"), request.files.get("nuevo")
    if not fv or not fn:
        return jsonify(error="Faltan los dos shaders.*: el de la versión vieja y el de "
                             "la nueva (los dos del juego original, sin mods)"), 400
    job, d = new_job("cod")
    pv, pn = os.path.join(d, "viejo.bin"), os.path.join(d, "nuevo.bin")
    fv.save(pv)
    fn.save(pn)
    nv, nn = safe_name(fv.filename), safe_name(fn.filename)
    try:
        ov = bc.open_bundle(pv, KEY, nv)
        on = bc.open_bundle(pn, KEY, nn)
    except Exception as e:  # noqa: BLE001
        shutil.rmtree(d, ignore_errors=True)
        return jsonify(error="No pude abrir alguno de los dos: " + _corto(e)), 400
    if not bc.es_tabla_shaders(ov.env) or not bc.es_tabla_shaders(on.env):
        shutil.rmtree(d, ignore_errors=True)
        return jsonify(error="Alguno de los dos no es una tabla de shaders. Aquí van los "
                             "shaders.* del juego (el viejo y el nuevo), no el arma."), 400
    m = codigos.mapa(ov.env, on.env)
    open(os.path.join(d, "mapa.json"), "w", encoding="utf-8").write(_utf(
        json.dumps({"viejo": nv, "nuevo": nn, "filas": m["filas"],
                    "resumen": m["resumen"]}, ensure_ascii=False, indent=1)))
    open(os.path.join(d, "mapa.txt"), "w", encoding="utf-8").write(_utf(
        "SHADER\tVARIANTE\tPATH ID VIEJO\tPATH ID NUEVO\tESTADO\n" + "\n".join(
            f"{f['shader']}\t{f['variante']}\t{f['viejo']}\t{f['nuevo']}\t{f['estado']}"
            for f in m["filas"])))
    return jsonify(id=job, viejo=nv, nuevo=nn, resumen=m["resumen"],
                   filas=m["filas"][:1200], total=len(m["filas"]),
                   descargas={"txt": f"/api/file/{job}/mapa.txt",
                              "json": f"/api/file/{job}/mapa.json"})


@app.post("/api/codigos/apply")
def api_codigos_apply():
    """Reescribe los Path ID de shader de un mod con los de la versión nueva."""
    job = request.form.get("id", "")
    try:
        d = job_dir(job)
    except ValueError as e:
        return jsonify(error=str(e)), 400
    fm = request.files.get("mod")
    if not fm:
        return jsonify(error="Sube el mod (arma, ropa, pared o avatar) al que quieres "
                             "actualizarle los códigos"), 400
    try:
        mapa = json.load(open(os.path.join(d, "mapa.json"), encoding="utf-8"))
    except Exception:
        return jsonify(error="Primero calcula el mapa con los dos shaders.*"), 400
    pm = os.path.join(d, "mod.bin")
    fm.save(pm)
    nm = safe_name(fm.filename)
    try:
        om = bc.open_bundle(pm, KEY, nm)
    except Exception as e:  # noqa: BLE001
        return jsonify(error="No pude abrir el mod: " + _corto(e)), 400
    if bc.es_tabla_shaders(om.env):
        return jsonify(error="Eso es una tabla de shaders, no un mod. Sube el arma, ropa, "
                             "pared o avatar al que quieres actualizarle los códigos."), 400
    r = codigos.reescribir(om.env, mapa["filas"])
    try:
        out = bc.save_bundle(om.env)
        out = bc.pad_to(out, os.path.getsize(pm))
    except Exception as e:  # noqa: BLE001
        return jsonify(error="No pude escribir el archivo: " + _corto(e)), 400
    rev = {}
    try:
        vt = os.path.join(d, "ver.bin")
        open(vt, "wb").write(out)
        rev = codigos.revisar(bc.open_bundle(vt, KEY, nm).env,
                              bc.open_bundle(os.path.join(d, "nuevo.bin"), KEY).env)
        os.remove(vt)
    except Exception as e:  # noqa: BLE001
        rev = {"error": _corto(e)}
    open(os.path.join(d, "out.bin"), "wb").write(out)
    open(os.path.join(d, "nombre.txt"), "w", encoding="utf-8").write(nm)
    return jsonify(ok=True, cambios=r["tocados"], bytes=len(out), nombre=nm,
                   materiales_sin_shader=r["materiales_sin_shader"],
                   revision=rev, descarga=f"/api/codigos/out/{job}")


@app.get("/api/codigos/out/<job>")
def api_codigos_out(job):
    d = job_dir(job)
    p = os.path.join(d, "out.bin")
    if not os.path.exists(p):
        return jsonify(error="no existe"), 404
    nombre = "actualizado_" + (read_name(d) or "bundle")
    return download(open(p, "rb").read(), nombre)


@app.get("/api/holo/out/<job>")
def api_holo_out(job):
    d = job_dir(job)
    p = os.path.join(d, "out.bin")
    if not os.path.exists(p):
        return jsonify(error="no existe"), 404
    return download(open(p, "rb").read(), read_name(d))


@app.post("/api/key")
def api_key():
    global KEY
    d = request.get_json(force=True, silent=True) or {}
    k = (d.get("key") or "").strip()
    if k and len(k) != 16:
        return jsonify(error="La clave tiene que ser de 16 caracteres"), 400
    KEY = k
    an.poner_clave(k)
    return jsonify(ok=True, activa=bool(k))


@app.post("/api/key/find")
def api_key_find():
    """Busca la clave UnityCN dentro del global-metadata.dat (o un volcado de memoria)."""
    fb = request.files.get("bundle")
    fm = request.files.get("metadata")
    if not fb or not fm:
        return jsonify(error="Faltan el bundle cifrado y el global-metadata.dat"), 400
    job, d = new_job("key")
    pb, pm = os.path.join(d, "b.bin"), os.path.join(d, "m.dat")
    fb.save(pb)
    fm.save(pm)
    sigs = read_sigs(pb)
    if not sigs:
        return jsonify(error="Ese bundle no trae la bandera de cifrado: no hace falta clave"), 400
    key_sig, data_sig = sigs
    try:
        found = bc.brute_force_key(pm, key_sig, data_sig)
    except Exception as e:
        return jsonify(error=f"No pude buscar la clave: {e}"), 400
    if not found:
        return jsonify(error="No apareció la clave en ese archivo. Prueba con otro "
                             "global-metadata.dat o con un volcado de memoria del proceso."), 404
    global KEY
    KEY = found if isinstance(found, str) else found.decode()
    an.poner_clave(KEY)
    return jsonify(ok=True, key=KEY)


@app.get("/api/guide")
def api_guide():
    return jsonify(guia=GUIA)


# ---------------------------------------------------------------- guía
GUIA = [
    ("0. Pared gloo traspasable (lo más rápido)", [
        "Pestaña Paredes traspasables (la primera).",
        "Sube la pared: optionalab_weapon_… (la que choca en el juego).",
        "Pulsa 'Hacer traspasable y descargar'. No hay que subir el original ni comparar nada.",
        "Te devuelve el mismo archivo con su mismo nombre: colisionadores a false y fuera el",
        "script IceWall. Si quieres revisar antes sin tocar nada, usa 'Solo revisar'.",
    ]),
    ("0b. Hologramas (arma / ropa / pared) — paso a paso", [
        "Por qué tus hologramas no se veían: los códigos de los tutoriales (8393175, -333333…) son",
        "shaders GENÉRICOS. El de 'arma' es BRMobile/Special/PickupDiffuse, que es OPACO (Geometry+200):",
        "cambia el shader pero el arma sigue opaca, así que en el juego no se nota nada.",
        "El shader del efecto es BRMobile/ArtVFX/Hologram (tiene _TintColor, _RimColor, _ScanColor y",
        "cola Transparent). Esa es la receta que ahora viene por defecto: 'Holo real (Hologram)'.",
        "",
        "1) Pestaña Hologramas. Arriba: el bundle del arma / ropa / pared (optionalab_weapon_…).",
        "   OJO: el archivo 'shaders.*' NO va ahí. Ese es la tabla de shaders (si lo pones, te avisa).",
        "2) Abajo, en la casilla del shaders.*: el de TU build. Está en",
        "   .../contentcache/Optional/<android|ios>/gameassetbundles/shaders.*",
        "   Con él, la web busca cada shader por NOMBRE y escribe el Path ID de tu versión.",
        "3) 'Analizar materiales'. Verás cada material con su shader actual y una columna 'Dónde se ve'",
        "   (el nombre del objeto del juego donde está: ST_Grenade, Model, etc.).",
        "4) Receta: 'Holo real (Hologram)'. En 'Qué se va a escribir' ves el Path ID, la cola 3001 y",
        "   los ajustes de mezcla antes de tocar nada.",
        "5) Marca los materiales: filtra por nombre (ej. 3P_EW, cloth, skin) y dale a 'Marcar los",
        "   filtrados'. 'Solo los que usa un renderer' quita materiales de relleno que no se ven.",
        "6) Opcional: marca color y elige uno de la paleta de 36.",
        "7) 'Aplicar y descargar'. Abajo te dice cuántos materiales quedaron con el shader nuevo y si",
        "   ese Path ID existe en el shaders.* que subiste.",
        "",
        "Si aun así no se ve: prueba la receta 'Holo cristal (Glass)'; y confirma que metiste el archivo",
        "con su nombre exacto. El juego lo pruebas tú con cuenta secundaria.",
    ]),
    ("0c. Se actualizó el juego y mis mods dejaron de verse", [
        "Causa: el mod no lleva el shader dentro, lleva su Path ID. Al actualizar, esos números cambian.",
        "Pestaña 'Códigos / tras update'.",
        "1) Sube el shaders.* de la versión VIEJA (la que usabas) y el de la NUEVA (el original nuevo).",
        "2) 'Comparar los dos': te da la tabla nombre → Path ID viejo → Path ID nuevo (.txt y .json).",
        "3) Opcional: sube tu mod y pulsa 'Actualizar el mod y descargar': reescribe sus materiales con",
        "   los Path ID nuevos. Te avisa de los materiales cuyo shader ya no existe en la versión nueva",
        "   (esos no se pueden arreglar solos: hay que cambiar de efecto).",
        "Con esto, en cuanto salga la actualización, actualizas primero y los mods siguen vivos.",
    ]),
    ("1. Saca los archivos del juego", [
        "Instala ZArchiver (o MT Manager) en el móvil.",
        "Busca la carpeta de datos del juego: normalmente Android/data/…/files/… o la del OBB.",
        "Dentro hay una carpeta de avatares con archivos llamados 'assetindexer.XXXX~3D'.",
        "Copia SIEMPRE el original a otra carpeta antes de tocar nada: ese es tu respaldo.",
    ]),
    ("2. Mira qué archivo es (1 segundo)", [
        "Entra en la pestaña Escanear y súbelo.",
        "Arriba te dice: versión de Unity, formato, flags, si está cifrado y cuántos objetos tiene.",
        "Si pone que sobran bytes al final (la cabecera dice menos de lo que pesa), ese archivo está mal "
        "y muchos programas fallan con él: pulsa 'Descargar el archivo arreglado'.",
        "Si dice 'traía la bandera de cifrado puesta sin estarlo' ya sabes por qué tu mod no hacía nada.",
        "Guarda el texto de la versión de Unity: tiene que coincidir con el de tu build.",
    ]),
    ("3. Compara el mod con el original", [
        "Pestaña Comparar: sube el ORIGINAL de tu build y el MOD que quieres copiar.",
        "Descarga el informe .txt: ahí sale cada Path ID, cada campo y el valor antes/después.",
        "Mira la lista de 'objetos que desaparecieron': si el mod BORRA un script o un objeto que tu "
        "build sí tiene, copiarlo tal cual hace que el juego pierda cosas y no arranque igual.",
        "Si el informe dice 'no hay diferencias', ese mod no cambia nada por dentro.",
        "Al terminar la comparación, las reglas se guardan solas: ya están cargadas en la pestaña "
        "'Editar valores' (y siguen ahí aunque cierres el navegador).",
    ]),
    ("4. Lleva esos cambios a otro archivo (lo mejor para cambiar de build)", [
        "Pestaña 'Editar valores': arriba te dice de qué comparación vienen y cuántas reglas hay.",
        "La tabla trae cada campo con su valor 'a poner'. Puedes cambiar un número, desmarcar lo que "
        "no quieras, o filtrar (por ejemplo 'head' o 'scale') y marcar solo esos.",
        "Sube el archivo LIMPIO de tu build y pulsa 'Aplicar las marcadas': solo se escriben esos "
        "campos, nada más (el archivo queda con su nombre, su tamaño y sin bandera).",
        "Puedes elegir VARIOS archivos a la vez: se aplican las mismas reglas a todos.",
        "Modo 'Path ID': mismo build (aunque sea de otra plataforma). Modo 'Por nombre': otro build "
        "donde los Path ID ya no coinciden.",
        "Si en la comparación salían objetos borrados y los quieres copiar también, marca la casilla.",
        "También está en la pestaña Comparar, abajo: 'Aplicar estos cambios a otro bundle'.",
    ]),
    ("4. Convierte el mod a tu plataforma", [
        "Pestaña Convertir: arriba el MOD, abajo el ORIGINAL de tu build (el de tu móvil).",
        "Marca 'igualar el índice al destino' si el mod viene de otra plataforma.",
        "Marca 'mismo tamaño' solo si el juego se queja; no hace falta normalmente.",
        "Descarga: el archivo sale ya con el NOMBRE y la versión del original de tu build.",
    ]),
    ("4b. Traslado al revés (Android → iOS)", [
        "Pestaña 'Android → iOS': arriba el mod de Android, abajo el ORIGINAL de tu build de iPhone.",
        "El original de iOS tiene que ser el limpio (el que trae el juego), no otro mod: de él salen "
        "el nombre, la versión de Unity y el índice.",
        "Déjalo todo marcado como viene (índice, tamaño y nombre) y pulsa 'Trasladar a iPhone'.",
        "El resultado se comprueba solo: abre sin reparar, y la antena y los huesos salen igual que "
        "en el mod. Si algo no cuadra te lo dice en rojo y no te lo entrega.",
        "El archivo descargado va con el nombre del assetindexer de iOS: cópialo en la carpeta del "
        "juego del iPhone (guardando copia del original de siempre).",
    ]),
    ("5. Ponlo en el juego", [
        "Renombra/copia el archivo descargado con el nombre exacto del original.",
        "Reemplaza el original en su carpeta (sin dejar copias tipo 'archivo (1)').",
        "Cierra el juego del todo (quítalo de recientes) y vuelve a entrar.",
        "Si no cambia nada: vuelve a Escanear tu archivo final; si no abre o dice 0 objetos, no sirve.",
    ]),
    ("5b. Hacerlo todo desde ExaGear (paso a paso)", [
        "ExaGear es un Android dentro de tu PC. Lo que preparas en la web está en el PC; hay que "
        "meterlo en la carpeta del juego que ve ExaGear.",
        "1) En el PC, descarga el archivo desde la web (se va a la carpeta Descargas).",
        "2) Abre ExaGear y entra en el explorador de carpetas (icono de carpeta / 'Mi PC').",
        "3) Busca la carpeta Descargas del PC y copia el archivo que acabas de bajar.",
        "4) Dentro de ExaGear ve a la carpeta del juego: normalmente "
        "Android/data/<paquete del juego>/files/… o la carpeta del OBB.",
        "5) Pega y di que sí a sobrescribir. Si Android/data no deja pegar, instala ZArchiver "
        "DENTRO de ExaGear y dale permiso de almacenamiento: así sí deja.",
        "6) Cierra el juego del todo desde el administrador de tareas de ExaGear (no lo dejes en "
        "segundo plano) y vuelve a abrirlo.",
        "Truco: si el juego se cierra solo al entrar, casi siempre es tamaño o bandera del archivo. "
        "Vuelve a Escanear la versión final: tiene que abrir con los mismos objetos y sin la bandera.",
    ]),
    ("6. Ajustar hitbox / huesos", [
        "Pestaña Huesos: carga el bundle y elige BaseBoneMale_Mesh o BaseBoneFemale_Mesh.",
        "Cada hueso tiene posición, rotación y escala. La escala es lo que más se nota.",
        "Usa el buscador (head, hand, spine, weapon…) para quedarte solo con los huesos que te interesan.",
        "Con el buscador puesto, escribe la escala y pulsa 'Rellenar la escala': se la pone a los "
        "que quedan a la vista. Luego pulsa 'Guardar cambios y descargar'.",
        "Sube la escala de los huesos del cuerpo (1.3 a 1.6 suele bastar), no de todo el esqueleto.",
        "Cambia poco a poco: si exageras, el modelo se deforma y se ve raro.",
        "Los que llevan [cabeza] o [mano] son los que más afectan al hitbox.",
    ]),
    ("7. Reglas de oro para no perder tiempo", [
        "Nunca edites sobre un archivo ya modificado: siempre desde el original limpio.",
        "El nombre del archivo manda: si no se llama igual que el que espera tu build, no se carga.",
        "Un archivo con 0 objetos no hace nada: compruébalo antes de meterlo al juego.",
        "Prueba con cuenta secundaria y guarda copia del original.",
    ]),
    ("8. Antena sin deformar el cuerpo", [
        "Ve a la pestaña «Avatares antena» y sube el avatar.",
        "Deja el modo «Solo el hueso de la antena» (viene así por defecto).",
        "La fuerza: 20 es la normal, 40 grande, 80 enorme. Empieza por 20.",
        "Dale a Analizar: te dice qué hueso es el de la antena en ese archivo (bone_Spine1) y si ya trae valor.",
        "Aplicar y descargar. Si el archivo venía deformado de antes, la web lo normaliza en la misma pasada.",
        "NO uses «Todas las matrices»: eso estira el avatar entero, es el bug del vídeo.",
    ]),
    ("9. Saber qué estás modificando (cabeza / cuello / pecho)", [
        "En Comparar, arriba del todo sale «Qué es este mod, en claro».",
        "Ejemplo: «Aimbot de CUELLO: hueso falso bone_Head en esa zona, escala 1.56».",
        "La tabla de cambios trae una columna Zona y otra Hueso: filtra por head, cuello, pecho…",
        "La zona se calcula por dónde está colocado el hueso, no por su nombre (los aimbots renombran cosas).",
        "Para pasarlo a otro archivo: baja a «Aplicar estos cambios a otro bundle», sube tu original limpio y dale.",
    ]),
    ("10. Colores y hologramas", [
        "Pestaña «Colores / hologramas» → sube el bundle del efecto (balas, gloo, aura).",
        "Buscar colores: salen todos los materiales y el color inicial de las partículas.",
        "Filtra por nombre (gloo, bala, IceWall…) para encontrar el tuyo.",
        "Marca solo lo que quieras cambiar, pinta con la paleta o con el selector y dale a Aplicar.",
        "Si el efecto sigue saliendo blanco, ese color va en la textura: eso no se cambia desde aquí.",
    ]),
    ("11. Ponerle clave a tu web (que solo entres tú)", [
        "En Render, entra a tu servicio bundle-studio → pestaña Environment.",
        "Add Environment Variable → Key: ACCESS_KEYS · Value: la clave que quieras (12+ caracteres).",
        "Save Changes: Render vuelve a desplegar solo en 1 o 2 minutos.",
        "Al entrar te saldrá la pantalla 'Acceso privado'. Escribes la clave y ya está; dura 30 días.",
        "Arriba a la derecha tienes 'Salir 🔒' para cerrar la sesión en un móvil o PC prestado.",
        "Ojo: esta clave NO es la de UnityCN (la de 16 caracteres). Son dos cosas distintas.",
    ]),
]


# ---------------------------------------------------------------- UI
LOGIN_TPL = r"""<!doctype html>
<html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Bundle Studio · acceso</title>
<style>
:root{--bg:#0f1115;--panel:#181b21;--line:#2a2f38;--tx:#e9ecf2;--mut:#8d95a4;--ac:#5cc8ff;--bad:#ff6b6b}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
background:var(--bg);color:var(--tx);font:15px/1.55 system-ui,-apple-system,sans-serif;padding:20px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:24px;width:100%;max-width:360px}
h1{font-size:19px;margin:0 0 4px}
p.s{color:var(--mut);font-size:13px;margin:0 0 18px}
label{display:block;font-size:13px;color:var(--mut);margin:0 0 6px}
input{width:100%;font:inherit;color:var(--tx);background:var(--bg);border:1px solid var(--line);
border-radius:9px;padding:11px;letter-spacing:.5px}
input:focus{outline:0;border-color:var(--ac)}
button{width:100%;margin-top:14px;background:var(--ac);color:#06202e;border:0;font-weight:700;
font-size:15px;padding:12px;border-radius:9px;cursor:pointer}
.e{color:var(--bad);font-size:13px;margin:12px 0 0}
.sw{display:inline-block;width:24px;height:24px;border-radius:6px;border:1px solid #222;cursor:pointer;margin:2px}
.sw.on{outline:2px solid var(--ac);outline-offset:1px}
.mats{max-height:340px;overflow:auto;border:1px solid var(--line);border-radius:9px}
.mats table{margin:0}
.mats thead th{position:sticky;top:0;background:var(--panel);z-index:1}
.pill{display:inline-block;font-size:11px;border-radius:20px;padding:1px 8px;border:1px solid var(--line);color:var(--mut)}
.pill.holo{border-color:#2b6c4a;color:#6de0a4}
</style></head><body>
<form class="card" method="post" action="/login">
  <h1>Bundle Studio</h1>
  <p class="s">Acceso privado. Escribe tu clave para entrar.</p>
  <label>Clave</label>
  <input type="password" name="k" autofocus autocomplete="current-password" placeholder="••••••••">
  <button type="submit">Entrar</button>
  __ERR__
</form></body></html>"""


def pagina_login(err=""):
    bloque = f'<p class="e">{err}</p>' if err else ""
    return LOGIN_TPL.replace("__ERR__", bloque)


LINK_SALIR = ('<a href="/logout" style="float:right;font-size:12.5px;color:#8d95a4;'
              'text-decoration:none;border:1px solid #2a2f38;border-radius:8px;'
              'padding:5px 10px">Salir 🔒</a>')


# ---------------------------------------------------------------- modo fácil
def _uno(nombre="file"):
    f = request.files.get(nombre)
    if not f or not f.filename:
        return None, None, None
    return f.read(), safe_name(f.filename), f


@app.post("/api/facil/scan")
def api_facil_scan():
    """¿Qué mod es este y qué lleva dentro? (en palabras)"""
    raw, nombre, f = _uno()
    if not raw:
        return jsonify(error="Sube el archivo (assetindexer, optionalab_avatar…)"), 400
    try:
        a = facil.analizar(raw)
    except Exception as e:  # noqa: BLE001
        return jsonify(error="No pude abrirlo: " + _corto(e)), 400
    return jsonify(ok=True, nombre=nombre, **a,
                   zonas_ui=[{"id": k, "etiqueta": v["etiqueta"], "texto": v["texto"]}
                             for k, v in facil.ZONAS.items()],
                   explicacion=facil.EXPLICACION)


@app.post("/api/facil/apply")
def api_facil_apply():
    raw, nombre, f = _uno()
    if not raw:
        return jsonify(error="Sube el archivo"), 400
    try:
        zona = (request.form.get("zona") or "cabeza").strip().lower()
        escala = float((request.form.get("escala") or "1").replace(",", "."))
        mover_x = float((request.form.get("mover_x") or "0").replace(",", "."))
        mover_y = float((request.form.get("mover_y") or "0").replace(",", "."))
        e33 = float((request.form.get("e33") or "0").replace(",", "."))
        quitar = str(request.form.get("quitar") or "").lower() in ("1", "true", "on", "si", "sí")
        igualar = str(request.form.get("igualar") or "1").lower() not in ("0", "false", "no", "off")
        r = facil.aplicar(raw, zona, escala, mover_x, mover_y, e33, quitar, igualar)
    except ValueError as e:
        return jsonify(error=str(e)), 400
    except Exception as e:  # noqa: BLE001
        return jsonify(error="No pude escribirlo: " + _corto(e)), 400
    cab = {"X-Detalle": json.dumps({k: v for k, v in r.items() if k != "data"},
                                   ensure_ascii=True)}
    return download(r["data"], nombre, r["log"], cab)


# ---------------------------------------------------------------- exagear
@app.post("/api/exa/scan")
def api_exa_scan():
    raw, nombre, f = _uno()
    if not raw:
        return jsonify(error="Sube el bundle (shader, optional, assetindexer, cache_res…)"), 400
    try:
        a = exagear.analizar(raw)
    except Exception as e:  # noqa: BLE001
        return jsonify(error="No pude leerlo: " + _corto(e)), 400
    if not a.get("ok"):
        return jsonify(error=a["problemas"][0] if a.get("problemas") else "no se pudo leer"), 400
    return jsonify(nombre=nombre, leido=True, **a)


@app.post("/api/exa/fix")
def api_exa_fix():
    raw, nombre, f = _uno()
    if not raw:
        return jsonify(error="Sube el bundle"), 400
    def flag(k, defecto=True):
        v = request.form.get(k)
        if v is None:
            return defecto
        return str(v).lower() in ("1", "true", "on", "si", "sí")
    packer = (request.form.get("packer") or "lz4").strip().lower()
    if packer not in exagear.PACKERS:
        packer = "lz4"
    try:
        r = exagear.arreglar(raw, cifrado=flag("cifrado"), tamano=flag("tamano"),
                             recortar=flag("recortar"), packer=packer,
                             igualar=flag("igualar", False))
    except Exception as e:  # noqa: BLE001
        return jsonify(error="No pude arreglarlo: " + _corto(e)), 400
    if not r["ok"]:
        return jsonify(error="El resultado no se abre: " + (r.get("error") or "")), 400
    cab = {"X-Detalle": json.dumps({k: v for k, v in r.items() if k != "data"},
                                   ensure_ascii=True)}
    return download(r["data"], nombre, r["log"], cab)


# ---------------------------------------------------------------- shader dump
@app.post("/api/dumpsh/scan")
def api_dumpsh_scan():
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify(error="Sube el .txt del dump del Shader"), 400
    texto = f.read().decode("utf-8", "replace")
    try:
        a = dump_shader.analizar(texto)
    except Exception as e:  # noqa: BLE001
        return jsonify(error="No pude leer el dump: " + _corto(e)), 400
    if a["lineas"] < 5 or not a["propiedades"]:
        return jsonify(error="Eso no parece un dump de Shader. En el BundleExtractor: "
                             "abre el Shader → Export Dump → y sube ese .txt"), 400
    return jsonify(ok=True, nombre=safe_name(f.filename), **a,
                   recetas=[{"id": r["id"], "etiqueta": r["etiqueta"], "para": r["para"],
                             "prop": r["prop"], "alfa": r["alfa"], "ztest": r["ztest"],
                             "origen": r["patch_origen"],
                             "destino": r["patch_destino"]} for r in dump_shader.RECETAS])


@app.post("/api/dumpsh/apply")
def api_dumpsh_apply():
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify(error="Sube el .txt del dump"), 400
    texto = f.read().decode("utf-8", "replace")
    receta = (request.form.get("receta") or "").strip()
    hexc = (request.form.get("color") or "").strip().lstrip("#")
    rgba = None
    if hexc:
        try:
            if len(hexc) == 6:
                rgba = tuple(int(hexc[i:i + 2], 16) / 255 for i in (0, 2, 4))
            else:
                raise ValueError
        except Exception:
            return jsonify(error="El color tiene que ser de 6 dígitos (#RRGGBB)"), 400
    forzar = str(request.form.get("forzar") or "1").lower() not in ("0", "false", "no", "off")
    try:
        r = dump_shader.aplicar(texto, receta, rgba, forzar)
    except ValueError as e:
        return jsonify(error=str(e)), 400
    nombre = safe_name(f.filename).rsplit(".", 1)[0] + "-holo.txt"
    datos = r["texto"].encode("utf-8")
    cab = {"X-Detalle": json.dumps({"ok": r["ok"], "cambios": r["cambios"],
                                    "fallos": r["fallos"], "notas": r["notas"],
                                    "destino": r["receta"]["patch_destino"],
                                    "origen": r["receta"]["patch_origen"]},
                                   ensure_ascii=True)}
    return download(datos, nombre, r["cambios"], cab)


# ---------------------------------------------------------------- actualizar mod
@app.post("/api/portar/scan")
def api_portar_scan():
    fm, fv, fn = (request.files.get("mod"), request.files.get("viejo"),
                  request.files.get("nuevo"))
    if not (fm and fv and fn):
        return jsonify(error="Hacen falta tres archivos: tu mod, el original de la versión "
                             "vieja y el original de la versión nueva"), 400
    try:
        a = portar.analizar(fm.read(), fv.read(), fn.read())
    except Exception as e:  # noqa: BLE001
        return jsonify(error="No pude compararlos: " + _corto(e)), 400
    return jsonify(ok=True, **a)


@app.post("/api/portar/apply")
def api_portar_apply():
    fm, fv, fn = (request.files.get("mod"), request.files.get("viejo"),
                  request.files.get("nuevo"))
    if not (fm and fv and fn):
        return jsonify(error="Hacen falta los tres archivos"), 400
    nombre = safe_name(fm.filename)
    igualar = str(request.form.get("igualar") or "1").lower() not in ("0", "false", "no", "off")
    borrar = str(request.form.get("borrar") or "1").lower() not in ("0", "false", "no", "off")
    try:
        r = portar.portar(fm.read(), fv.read(), fn.read(), borrar_tambien=borrar,
                          igualar=igualar)
    except Exception as e:  # noqa: BLE001
        return jsonify(error="No pude escribirlo: " + _corto(e)), 400
    if not r["ok"]:
        return jsonify(error="El archivo final no vuelve a abrir: " + r.get("error", "")), 400
    texto = portar.informe(r, nombre)
    cab = {"X-Detalle": json.dumps({k: v for k, v in r.items() if k != "data"},
                                   ensure_ascii=True),
           "X-Informe": __import__("base64").b64encode(
               texto[:40000].encode("utf-8")).decode("ascii")}
    return download(r["data"], nombre, r["log"][:60], cab)


@app.get("/")
def home():
    return Response(PAGE.replace("<!--SALIR-->", LINK_SALIR if KEYS else ""), mimetype="text/html")


@app.get("/favicon.ico")
def favicon():
    return Response(b"", 204)


PAGE = r"""<!doctype html>
<html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>ANGXL CREATOR</title>
<style>
:root{--bg:#0f1115;--panel:#181b21;--line:#2a2f38;--tx:#e9ecf2;--mut:#8d95a4;--ac:#5cc8ff;--ok:#3ddc84;--bad:#ff6b6b}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--tx);font:15px/1.55 system-ui,-apple-system,sans-serif;padding:16px;max-width:860px;margin:auto}
h1{font-size:24px;margin:6px 0 2px;letter-spacing:.5px;font-weight:800}
.brandx{background:linear-gradient(90deg,#a855f7,#22d3ee);-webkit-background-clip:text;background-clip:text;color:transparent}
input[type=range]{width:100%}
p.s{color:var(--mut);margin:0 0 14px;font-size:13px}
.tabs{display:flex;gap:6px;flex-wrap:wrap;margin-bottom:12px}
.tabs button{background:var(--panel);color:var(--mut);border:1px solid var(--line);padding:7px 12px;border-radius:9px;font-size:13px;cursor:pointer}
.tabs button.on{background:var(--ac);color:#06202e;border-color:var(--ac);font-weight:600}
section{display:none;background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:14px;margin-bottom:14px}
section.on{display:block}
h2{font-size:15px;margin:0 0 10px}
label{display:block;font-size:13px;color:var(--mut);margin:10px 0 4px}
input[type=file],input[type=text],input[type=number],textarea,select{width:100%;font:inherit;color:var(--tx);background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:9px}
textarea{min-height:90px;font-family:ui-monospace,monospace;font-size:12px}
button.act{background:var(--ac);color:#06202e;border:0;font-weight:700;padding:10px 16px;border-radius:9px;cursor:pointer;margin-top:12px}
button.act:disabled{opacity:.5}
button.gh{background:transparent;color:var(--tx);border:1px solid var(--line);padding:8px 12px;border-radius:8px;cursor:pointer;margin:8px 6px 0 0}
pre{background:#0b0d11;border:1px solid var(--line);border-radius:9px;padding:10px;overflow:auto;font-size:12px;max-height:420px;white-space:pre-wrap}
.kv{display:grid;grid-template-columns:150px 1fr;gap:4px 10px;font-size:13px;margin:10px 0}
.kv b{color:var(--mut);font-weight:500}
.ok{color:var(--ok)}.bad{color:var(--bad)}
table{width:100%;border-collapse:collapse;font-size:12.5px;margin-top:8px}
th,td{text-align:left;padding:5px 6px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--mut);font-weight:500}
.bone input{width:64px;padding:4px;font-size:12px}
details{margin:8px 0}summary{cursor:pointer;color:var(--ac);font-size:13px}
.guia h3{font-size:14px;margin:14px 0 6px;color:var(--ac)}
.guia li{margin:3px 0;font-size:13.5px;color:#cfd5e0}
.hint{font-size:12.5px;color:var(--mut);margin-top:6px}
.box{background:#0b0d11;border:1px solid var(--line);border-radius:9px;padding:10px;font-size:13px;color:#cfd5e0}
.box b{color:var(--ac)}
tr.off td{opacity:.4}
td.val input{width:120px;padding:3px;font-size:12px}
.tags{display:inline-block;font-size:11px;border:1px solid var(--line);border-radius:6px;padding:1px 6px;color:var(--mut);margin-left:4px}
.res{border:1px solid var(--line);border-radius:9px;padding:8px 10px;margin-top:8px;font-size:13px}
</style></head><body>

<!--SALIR--><h1>ANGXL <span class="brandx">CREATOR</span></h1>
<p class="s">bundles · hologramas · antenas · aimbots · traslados · ExaGear</p>

<div class="tabs">
  <button data-t="facil">Modo fácil</button>
  <button class="on" data-t="scan">Escanear</button>
  <button data-t="pared">Paredes traspasables</button>
  <button data-t="cmp">Comparar</button>
  <button data-t="check">Chequear</button>
  <span class="tabsep"></span>
  <button data-t="cvt">Convertir</button>
  <button data-t="rev">Android → iOS</button>
  <span class="tabsep"></span>
  <button data-t="bones">Huesos / hitbox</button>
  <button data-t="antena">Avatares antena</button>
  <span class="tabsep"></span>
  <button data-t="holo">Hologramas</button>
  <button data-t="dump">Holo shader (dump)</button>
  <button data-t="colores">Colores / efectos</button>
  <button data-t="cod">Códigos / tras update</button>
  <span class="tabsep"></span>
  <button data-t="port">Actualizar mod</button>
  <button data-t="exa">ExaGear</button>
  <span class="tabsep"></span>
  <button data-t="edit">Editar valores</button>
  <button data-t="key">Clave</button>
  <button data-t="help">Guía</button>
</div>

<!-- PAREDES GLOO -->
<section id="s-pared">
  <h2>Paredes gloo traspasables</h2>
  <div class="que">
    <div><b>Qué hace</b><span>Aplica siempre las mismas dos reglas: <b>todos los colisionadores a
      <code>false</code></b> y <b>fuera el script <code>IceWall</code></b>.</span></div>
    <div><b>Qué necesitas</b><span>Solo la pared (<code>optionalab_weapon_…</code>). No hace falta
      el original ni comparar con otra pared.</span></div>
    <div><b>Qué sale</b><span>El mismo archivo, con el mismo nombre, listo para meterlo en el juego.</span></div>
  </div>

  <label>Paredes (puedes subir varias de golpe)</label>
  <input type="file" id="pr-files" multiple>

  <label style="text-transform:none;font-weight:400"><input type="checkbox" id="pr-extra">
    Quitar también <code>LevelIceWallExport</code> y <code>LevelIceWall</code>
    (opcional: no hacen falta para atravesarla)</label>

  <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:10px">
    <button class="act" id="pr-go">Hacer traspasable y descargar</button>
    <button class="gh" style="margin:0" id="pr-eye">Solo revisar (no toca nada)</button>
  </div>
  <div id="pr-out"></div>

  <details style="margin-top:16px"><summary>Qué se toca exactamente</summary>
    <p class="hint">1) Cada <code>BoxCollider</code>, <code>MeshCollider</code>, <code>SphereCollider</code>,
    <code>CapsuleCollider</code>, <code>TerrainCollider</code> y <code>WheelCollider</code> del archivo
    pasa a <b>m_Enabled = false</b>. Nada más se toca de esos objetos.</p>
    <p class="hint">2) Se borra el <b>MonoScript «IceWall»</b> (Path ID
    <code>5532336164867722471</code>). Se busca primero por Path ID y, si tu build trae otro número,
    por nombre exacto. Al quitarlo, los componentes que lo usaban se quedan sin él: eso es justo lo
    que hace que la pared deje de responder.</p>
    <p class="hint">Si tu archivo no trae ese script, te lo dice y no inventa nada. Los otros dos
    (<code>LevelIceWallExport</code>, <code>LevelIceWall</code>) se quedan dentro salvo que marques la
    casilla de arriba.</p>
    <p class="hint">Antes de entregarte el archivo se vuelve a abrir tal cual, sin reparar nada, y se
    cuentan los colisionadores que quedan encendidos. Si no abre, no te lo da.</p>
  </details>
</section>

<section id="s-cod">
  <p class="hint" style="margin-top:0">Para actualizar un <b>mod entero</b> (aimbot, antena, pared,
    ropa) a la temporada nueva, usa la pestaña <b>Actualizar mod</b>: ahí se trasladan los cambios
    al original nuevo por nombre. Esta pestaña es solo para los <b>Path ID de shader</b>.</p>
  <h2>Códigos de shaders · cuando el juego se actualiza</h2>
  <div class="que">
    <div><b>Qué hace</b><span>Saca la lista de <b>nombre → Path ID viejo → Path ID nuevo</b> entre dos
      versiones de la tabla de shaders, y si quieres se los escribe a tu mod para que siga funcionando.</span></div>
    <div><b>Qué necesitas</b><span>Los <b>dos <code>shaders.*</code> del juego original</b>: el de la
      versión vieja y el de la nueva. Nada de mods.</span></div>
    <div><b>Qué sale</b><span>La tabla en .txt/.json, y el mod ya actualizado con su nombre original.</span></div>
  </div>
  <p class="hint">Para qué sirve: un mod no lleva el shader dentro, lleva su <b>Path ID</b>. Cuando el
  juego se actualiza esos números cambian y el mod deja de verse. Aquí se traducen por <b>nombre</b>
  (el nombre del shader no cambia) y se reescriben en el mod.</p>

  <label>1 · <code>shaders.*</code> de la versión VIEJA</label>
  <input type="file" id="cod-viejo">
  <label>2 · <code>shaders.*</code> de la versión NUEVA (original, sin mods)</label>
  <input type="file" id="cod-nuevo">
  <button class="act" id="cod-map">Comparar los dos y sacar los códigos</button>
  <div id="cod-out"></div>

  <div id="cod-work" style="display:none">
    <h2>3 · Aplicar los códigos nuevos a un mod (opcional)</h2>
    <label>Mod a actualizar (arma, ropa, pared o avatar)</label>
    <input type="file" id="cod-mod">
    <button class="act" id="cod-go">Actualizar el mod y descargar</button>
    <div id="cod-res"></div>
  </div>
</section>

<!-- ESCANEAR -->
<section class="on" id="s-scan">
  <h2>1 · Escanear un bundle</h2>
  <label>Archivo</label>
  <input type="file" id="scan-file">
  <button class="act" id="scan-go">Escanear</button>
  <div id="scan-out"></div>
</section>

<!-- COMPARAR -->
<section id="s-cmp">
  <h2>2 · Comparar original vs modificado</h2>
  <label>Original (limpio)</label><input type="file" id="cmp-a">
  <label>Modificado</label><input type="file" id="cmp-b">
  <button class="act" id="cmp-go">Comparar</button>
  <div id="cmp-out"></div>
  <div id="cmp-rep" style="display:none;margin-top:16px;border-top:1px solid var(--line);padding-top:10px">
    <h2>Aplicar estos cambios a otro bundle</h2>
    <p class="hint">Coge solo los campos de arriba y los escribe en otro archivo limpio. Es lo que hay que
    hacer para pasar un mod de un build a otro: aquí el archivo queda bien de tamaño, de nombre y sin bandera.</p>
    <label>Bundle limpio donde aplicarlos (el original de tu build)</label><input type="file" id="rep-file">
    <label>Buscar los objetos por</label>
    <select id="rep-match">
      <option value="pid">Path ID igual (mismo build, incluso de otra plataforma)</option>
      <option value="name">Por nombre (otro build / otra versión, donde los Path ID cambian)</option>
    </select>
    <label><input type="checkbox" id="rep-del"> Copiar también los borrados (si el informe dice que desaparecieron objetos)</label>
    <label><input type="checkbox" id="rep-size"> Igualar el tamaño en bytes al original</label>
    <button class="act" id="rep-go">Aplicar los cambios y descargar</button>
    <div id="rep-out"></div>
  </div>
</section>

<!-- CONVERTIR -->
<section id="s-check">
  <h2>Chequear: ¿de qué build es y qué mod lleva?</h2>
  <div class="que">
    <div><b>Qué hace</b><span>Dice de qué build es el archivo y qué le metieron dentro (antena,
      aimbot, antena de mano, pared gloo o limpio).</span></div>
    <div><b>Qué necesitas</b><span>El archivo a revisar. Si además pones el original limpio de tu
      build, dice si el traslado va directo o por nombre.</span></div>
    <div><b>Qué sale</b><span>Una ficha con el riesgo y qué se puede hacer. No modifica nada.</span></div>
  </div>
  <label>Archivo a revisar</label><input type="file" id="chk-file">
  <label>Original / referencia (opcional, el limpio de tu build)</label><input type="file" id="chk-ref">
  <button class="act" id="chk-go">Chequear</button>
  <div id="chk-out"></div>
  <details style="margin-top:10px"><summary>Nombres de los assetindexer de Free Fire</summary>
    <table><tr><th>Build</th><th>Nombre del archivo</th></tr>
    <tr><td>FF Max · Android</td><td><code>assetindexer.U0jVgfPVdG5YZ2HvIuO5tFkQcCM~3D</code></td></tr>
    <tr><td>FF Normal (Play Store) · Android</td><td><code>assetindexer.JmRaFcMzOTGGfaDFykNaobjaaSw~3D</code></td></tr>
    <tr><td>FF Max · iOS</td><td><code>assetindexer.YJ~2FW7EkU5pRkVg51NrKyx4LXid8~3D</code></td></tr>
    <tr><td>FF Normal · iOS</td><td><code>assetindexer.U6Zffc4YIR3DslNj3cXvYGAqz58~3D</code></td></tr>
    <tr><td>Paredes gloo</td><td><code>optionalab_weapon_…</code></td></tr>
    <tr><td>Aspectos de personaje (antena)</td><td><code>optionalab_avatar_…</code></td></tr>
    </table>
  </details>
</section>

<!-- CONVERTIR -->
<section id="s-cvt">
  <h2>3 · Convertir un mod a otra plataforma / versión</h2>
  <p class="hint">El <b>original del destino</b> es el archivo original del build donde lo vas a usar
  (misma plataforma y misma versión que tu juego). De ahí se copian el nombre y la versión de Unity.</p>
  <label>Mod (el archivo que quieres llevar)</label><input type="file" id="cvt-mod">
  <label>Original del destino (tu build)</label><input type="file" id="cvt-tgt">
  <label><input type="checkbox" id="cvt-index" checked> Igualar el índice de assets al destino (recomendado si viene de otra plataforma)</label>
  <label><input type="checkbox" id="cvt-size"> Igualar el tamaño en bytes al original del destino</label>
  <label><input type="checkbox" id="cvt-rename" checked> Ponerle el nombre del original del destino</label>
  <button class="act" id="cvt-go">Convertir y descargar</button>
  <div id="cvt-out"></div>
</section>

<!-- HUESOS -->
<section id="s-rev">
  <h2>Traslado al revés (Android → iOS)</h2>
  <p class="hint">El camino de vuelta: coges un mod de Android y lo pasas a iPhone usando el
  <b>original de iOS</b> de tu build como molde (de ahí salen el nombre, la versión de Unity y el
  índice). El contenido del mod se copia tal cual; lo único que cambia es el envase.</p>
  <p class="hint">Se comprueba solo: el archivo final tiene que abrir <b>sin reparar nada</b> y la
  antena y los huesos tienen que salir <b>igual que en el mod</b>. Si algo no cuadra, te lo dice en
  vez de darte un archivo roto. Si te equivocas y pones los archivos cambiados de sitio, los
  coloca bien él.</p>
  <label>Mod de Android (el archivo que quieres llevar a iPhone)</label><input type="file" id="rev-mod">
  <label>Original de iOS (el limpio de tu build de iPhone)</label><input type="file" id="rev-tgt">
  <label><input type="checkbox" id="rev-index" checked> Igualar el índice de assets al del original de iOS</label>
  <label><input type="checkbox" id="rev-size" checked> Igualar el tamaño en bytes al original de iOS</label>
  <label><input type="checkbox" id="rev-rename" checked> Ponerle el nombre del original de iOS</label>
  <label><input type="checkbox" id="rev-flag"> Volver a ponerle la bandera de cifrado (0x200) que traía tu original de iOS</label>
  <p class="hint">Esa casilla déjala <b>sin marcar</b>. Solo pruébala si tu iPhone no carga el archivo:
  con la bandera puesta el juego intenta descifrar algo que está en claro. Si al marcarla el archivo
  ya no abre, es que tu juego tampoco lo va a leer.</p>
  <button class="act" id="rev-go">Trasladar a iPhone y descargar</button>
  <div id="rev-out"></div>
</section>

<!-- HUESOS -->
<section id="s-bones">
  <h2>4 · Huesos / hitbox</h2>
  <label>Bundle</label><input type="file" id="bn-file">
  <button class="act" id="bn-go">Cargar huesos</button>
  <div id="bn-tools" style="display:none;margin-top:12px;border-top:1px solid var(--line);padding-top:10px">
    <label>Buscar hueso (ej.: head, hand, spine, weapon)</label>
    <input type="text" id="bn-filter" placeholder="head">
    <label>Escala rápida para los huesos filtrados</label>
    <div style="display:flex;gap:8px;align-items:center">
      <input type="number" id="bn-scale" step="0.05" value="1.5" style="width:120px">
      <button class="gh" style="margin:0" onclick="applyScale()">Rellenar la escala</button>
    </div>
    <p class="hint">Rellenar solo cambia los números en pantalla: para que se guarden, pulsa
    «Guardar cambios y descargar» abajo del todo.</p>
  </div>
  <div id="bn-out"></div>
</section>

<!-- ANTENA -->
<section id="s-antena">
  <h2>5 · Avatares antena (e33) — sin deformar el cuerpo</h2>

  <div class="box">
    <p><b>Qué hace esto, en simple:</b> el avatar guarda una matriz por hueso
    (<code>meshData.bindPoses</code>). Si a una de esas matrices le subes el valor
    <code>e33</code>, se estira solo la parte del cuerpo que cuelga de ese hueso.</p>
    <p>La antena de verdad se hace tocando <b>UN solo hueso</b>: la matriz 0
    (<code>bone_Spine1</code>) con un valor bajo, sobre 20. Eso es lo que llevan los
    archivos que te funcionan.</p>
    <p class="bad">Si tocas TODAS las matrices se estira el avatar entero: ese es el
    bug del vídeo, el cuerpo sale deformado. Con la opción por defecto ya no pasa.</p>
  </div>

  <label>Archivos de avatar (puedes subir varios de golpe)</label>
  <input type="file" id="an-files" multiple>

  <div style="display:flex;gap:14px;flex-wrap:wrap;align-items:flex-end">
    <div style="flex:0 0 150px">
      <label>Fuerza de la antena (e33)</label>
      <input type="number" id="an-valor" step="1" value="20">
    </div>
    <div style="flex:1 1 320px">
      <label>Atajos de fuerza (se copian al número de la izquierda)</label>
      <div style="display:flex;gap:6px;flex-wrap:wrap">
        <button class="gh" style="margin:0" onclick="anPreset(10)">Suave · 10</button>
        <button class="gh" style="margin:0" onclick="anPreset(20)">Normal · 20</button>
        <button class="gh" style="margin:0" onclick="anPreset(40)">Grande · 40</button>
        <button class="gh" style="margin:0" onclick="anPreset(80)">Enorme · 80</button>
      </div>
    </div>
  </div>

  <label>Tipo de antena</label>
  <select id="an-modo">
    <option value="grande" selected>Antena grande (cuerpo) · matriz 0</option>
    <option value="mano">Antena de mano (arma) · matriz 4 + hueso falso</option>
    <option value="aspecto">Aspecto de personaje (optionalavatar) · extraBindPoses</option>
    <option value="huesos">Elegir hueso(s) a mano</option>
    <option value="uno">Todas las que están en 1 — DEFORMA el cuerpo entero</option>
    <option value="todas">Forzar todas — DEFORMA el cuerpo entero</option>
  </select>
  <p class="hint" id="an-modo-hint">Toca la matriz 0 de cada malla (hombre y mujer). El cuerpo
  queda igual; lo que se estira es la parte del hueso de la antena.</p>

  <div class="box" style="margin-top:12px">
    <p><b>Los tres tipos, en simple:</b></p>
    <p><b>Antena grande (cuerpo)</b> → va en el <code>assetindexer</code> del avatar. Estira
    el cuerpo entero hacia arriba. Valor normal <b>20</b>.</p>
    <p><b>Antena de mano</b> → también en el <code>assetindexer</code>. Sale fina desde el
    arma/mano: toca la matriz 4 y deja el hueso del arma como hueso falso de la antena.
    Valor normal <b>20</b>.</p>
    <p><b>Aspecto de personaje</b> → va en los <code>optionalab_avatar_…</code> (aspectos de
    la tienda). Ahí las matrices de la ropa están en <code>extraBindPoses</code>. Valor
    normal <b>100</b> (los que corren fuerte usan 3000).</p>
    <p class="hint">Si no sabes cuál es, dale a <b>Analizar</b>: te dice qué tipo de archivo es.</p>
  </div>

  <div id="an-huesos-box" style="display:none">
    <label>Huesos a tocar (nombres separados por coma, o números de matriz)</label>
    <input type="text" id="an-huesos" placeholder="bone_Head, bone_Neck, 0">
    <p class="hint">Nombres válidos: los que salen en la pestaña <b>4 · Huesos / hitbox</b>
    (bone_Head, bone_Neck, bone_Spine, bone_Spine1, bone_Hips…).</p>
  </div>

  <label style="text-transform:none;font-weight:400;margin-top:10px">
    <input type="checkbox" id="an-prof"> Escaneo profundo (assetindexer y arrays sin contador)
  </label>
  <p class="hint">Déjalo apagado salvo que el archivo salga «sin matrices».</p>

  <p class="hint">Primero <b>Analizar</b>: te dice qué hueso es el de la antena en ese archivo
  y si ya lleva valor. Luego <b>Aplicar y descargar</b>.</p>
  <div style="display:flex;gap:8px;flex-wrap:wrap">
    <button class="act" id="an-scan">Analizar</button>
    <button class="gh" style="margin:0" id="an-dump">⬇ Descargar dump (.txt / .zip)</button>
  </div>
  <div id="an-out"></div>

  <details style="margin-top:16px"><summary>Reglas por archivo (opcional, por nombre)</summary>
    <p class="hint">Si el nombre del archivo coincide con un patrón, se usa ese valor en vez del
    general. Ejemplos: <code>*keli*</code> → 40 · <code>optionalab_avatar_5*</code> → 20.
    Se guardan en este navegador.</p>
    <div id="an-reglas"></div>
    <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:8px">
      <button class="gh" style="margin:0" onclick="anAddRegla()">+ Añadir regla</button>
      <button class="gh" style="margin:0" onclick="anVaciarReglas()">✕ Vaciar reglas</button>
    </div>
  </details>

  <button class="act" id="an-go">Aplicar y descargar</button>
  <div id="an-res"></div>
</section>

<!-- COLORES -->
<section id="s-colores">
  <h2>5b · Colores / hologramas — pinta los efectos</h2>
  <div class="box">
    <p><b>Qué hace:</b> busca dentro del bundle todos los colores que se pueden cambiar:
    los de los <b>materiales</b> (la pared gloo, el arma, el efecto) y el <b>color inicial de
    las partículas</b> (balas mágicas, auras, hologramas, humo…).</p>
    <p><b>Qué NO hace:</b> no toca formas, ni hitbox, ni huesos, ni texturas. Solo el color.</p>
    <p class="hint">Si un efecto te sale blanco es porque el color va en la textura o en el
    gradiente de la partícula; esos casos no se cambian desde aquí.</p>
  </div>

  <label>Bundle donde están los efectos</label>
  <input type="file" id="co-file">
  <button class="act" id="co-scan">Buscar colores</button>

  <div id="co-paleta-box" style="display:none;margin-top:12px">
    <label>Paleta rápida (pinta todo lo marcado)</label>
    <div id="co-paleta" style="display:flex;gap:6px;flex-wrap:wrap"></div>
  </div>

  <div id="co-out"></div>
  <button class="act" id="co-go" style="display:none">Aplicar colores y descargar</button>
  <div id="co-res"></div>
</section>

<!-- EDITAR -->
<!-- HOLOGRAMAS -->
<section id="s-holo">
  <h2>Hologramas (arma, ropa y pared)</h2>
  <div class="que">
    <div><b>Qué hace</b><span>Le pone al material el <b>shader de holograma</b> del juego y el
      color que elijas. No reempaqueta nada raro: cambia el Path ID del shader y sus propiedades.</span></div>
    <div><b>Qué necesitas</b><span>Arriba el <b>bundle del arma / ropa / pared</b>
      (<code>optionalab_weapon_…</code>, <code>optionalab_avatar_…</code>). Abajo, recomendado:
      el <code>shaders.*</code> de tu build.</span></div>
    <div><b>Qué sale</b><span>El mismo archivo con el mismo nombre, listo para el juego.</span></div>
  </div>

  <div class="box" style="margin-bottom:10px">
    <b>El error más común:</b> subir aquí el <code>shaders.*</code>. Ese archivo es la
    <b>tabla de shaders</b>, no el arma: si lo pones arriba, no hay nada que pintar (la web te lo dirá).
    El <code>shaders.*</code> va en la casilla de abajo.
  </div>

  <label>1 · Bundle (arma, ropa o pared)</label>
  <input type="file" id="ho-file">

  <details style="margin-top:12px" open>
    <summary>2 · <code>shaders.*</code> de tu build (muy recomendable)</summary>
    <p class="hint">Con este archivo la web busca cada shader <b>por nombre</b> y escribe el
    Path ID real de <b>tu</b> versión. Sin él usa los números de la tabla de siempre, que pueden
    no coincidir con tu build y entonces el efecto no se ve. Está en
    <code>.../contentcache/Optional/&lt;android|ios&gt;/gameassetbundles/shaders.*</code>.</p>
    <input type="file" id="ho-shaders">
    <p class="hint" id="ho-shaders-info"></p>
  </details>

  <button class="act" id="ho-scan">Analizar materiales</button>
  <div id="ho-out"></div>

  <div id="ho-work" style="display:none">
    <h2>3 · Efecto</h2>
    <label>Receta</label>
    <select id="ho-codigo"></select>
    <p class="hint" id="ho-codinfo"></p>
    <details style="margin-top:8px">
      <summary>Qué se va a escribir en el material</summary>
      <div id="ho-detalle" class="hint"></div>
    </details>
    <details style="margin-top:8px">
      <summary>Soy avanzado: pegar un Path ID a mano</summary>
      <input id="ho-custom" placeholder="Path ID del shader (ej. -8478029966577821520)">
      <p class="hint">Si escribes uno aquí, manda sobre la receta. Solo funciona si ese shader
      existe en el <code>shaders.*</code> de tu juego.</p>
    </details>

    <h2>4 · Materiales</h2>
    <label>Filtrar por nombre</label>
    <input id="ho-filtro" placeholder="ej.: 3P_EW, cloth, skin, IceWall…">
    <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:8px">
      <button class="gh" style="margin:0" onclick="hoMarcar(1)">Marcar los filtrados</button>
      <button class="gh" style="margin:0" onclick="hoMarcar(0)">Desmarcar todos</button>
      <button class="gh" style="margin:0" onclick="hoMarcar(-1)">Solo los que usa un renderer</button>
    </div>
    <div class="mats" id="ho-tabla"></div>
    <p class="hint" id="ho-cuenta"></p>

    <h2>5 · Color (opcional)</h2>
    <label style="text-transform:none;font-weight:400"><input type="checkbox" id="ho-color">
      Cambiar el color del holograma</label>
    <div id="ho-colorbox" style="display:none;margin-top:8px">
      <div style="display:flex;gap:12px;flex-wrap:wrap;align-items:flex-end;margin-top:8px">
        <div><label>Color</label><input type="color" id="ho-hex" value="#00e5ff" style="width:70px;padding:2px"></div>
        <div><label>Alfa (transparencia)</label><input type="number" id="ho-alfa" min="0" max="1"
          step="0.05" value="1" style="width:90px"></div>
      </div>
      <p class="hint">Paleta rápida:</p>
      <div id="ho-paleta"></div>
    </div>

    <button class="act" id="ho-go" style="margin-top:14px">Aplicar y descargar</button>
    <div id="ho-res"></div>
  </div>
</section>

<!-- ESCANEAR -->
<section id="s-edit">
  <h2>6 · Editar valores · aplicar reglas</h2>
  <p class="hint">Las reglas de la última comparación se cargan aquí solas: no hay que escribir nada a mano.
  Cambia el valor que quieras, desmarca lo que no quieras aplicar y dale al botón.</p>

  <div class="box" id="ed-estado"></div>

  <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:8px">
    <button class="gh" style="margin:0" onclick="edCargarUltima()">↺ Reglas de la última comparación</button>
    <button class="gh" style="margin:0" onclick="document.getElementById('ed-json-file').click()">📂 Cargar un .json de reglas</button>
    <button class="gh" style="margin:0" onclick="edVaciar()">✕ Vaciar</button>
    <input type="file" id="ed-json-file" accept=".json,application/json" style="display:none">
  </div>

  <label>Bundle donde aplicar los cambios (tu archivo limpio)</label>
  <input type="file" id="ed-file" multiple>
  <p class="hint">Puedes elegir varios a la vez: se aplican las mismas reglas a todos y te los devuelve
  uno por uno. El nombre de cada archivo no cambia.</p>

  <label>Buscar los objetos por</label>
  <select id="ed-match">
    <option value="pid">Path ID igual (mismo build, aunque sea otra plataforma)</option>
    <option value="name">Por nombre (otro build / otra versión, donde los Path ID cambian)</option>
  </select>
  <label><input type="checkbox" id="ed-del"> Borrar también los objetos que el mod quita (los de la lista de «borrados»)</label>
  <label><input type="checkbox" id="ed-size"> Igualar el tamaño en bytes al archivo original</label>

  <label>Filtrar reglas (ej.: bone_Head, scale, m_Name)</label>
  <input type="text" id="ed-filter" placeholder="head">
  <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:8px">
    <button class="gh" style="margin:0" onclick="edMarcar(1)">Marcar todas</button>
    <button class="gh" style="margin:0" onclick="edMarcar(0)">Desmarcar todas</button>
    <button class="gh" style="margin:0" onclick="edMarcar(1,true)">Marcar solo las filtradas</button>
  </div>

  <div id="ed-tabla"></div>
  <button class="act" id="ed-go">Aplicar las marcadas a estos archivos</button>
  <div id="ed-out"></div>

  <details style="margin-top:14px"><summary>Ver / pegar las reglas como JSON</summary>
    <textarea id="ed-rules" placeholder='[{"pid":"-9165","path":"meshData.umaBones[8].scale.x","value":"1.5"}]'></textarea>
    <button class="gh" onclick="edUsarJson()">Usar este JSON</button>
    <p class="hint">Formato de cada regla: pid, name, type, path y value. El campo «type» solo se usa
    cuando buscas por nombre.</p>
  </details>
</section>

<!-- CLAVE -->
<section id="s-key">
  <h2>7 · Clave UnityCN (solo si el bundle está cifrado de verdad)</h2>
  <p class="hint">Esta clave <b>no</b> es la de acceso a la web. Esta es la de 16 caracteres del juego,
  y solo hace falta si al escanear sale "está cifrado de verdad". Puedes sacarla del
  <code>global-metadata.dat</code> del juego.</p>
  <label>Clave (16 caracteres)</label><input type="text" id="key-in" maxlength="16">
  <button class="act" id="key-go">Guardar clave</button>
  <hr style="border-color:#2a2f38;margin:16px 0">
  <label>Bundle cifrado (para sacar la firma)</label><input type="file" id="key-b">
  <label>global-metadata.dat del juego</label><input type="file" id="key-m">
  <button class="act" id="key-find">Buscar la clave</button>
  <div id="key-out"></div>
</section>

<!-- GUÍA -->
<section id="s-help"><h2>Guía paso a paso</h2><div class="guia" id="guia"></div></section>

<!-- MODO FÁCIL -->
<section id="s-facil">
  <h2>Modo fácil — ¿qué mod es y qué le quiero cambiar?</h2>
  <div class="que">
    <div><b>Paso 1</b><span>Sube el archivo y dale a <b>Analizar</b>: te dice en palabras si lleva
      aimbot, de qué zona (cabeza / cuello / pecho), si lleva antena y qué huesos están tocados.</span></div>
    <div><b>Paso 2</b><span>Elige la zona y la fuerza. No hace falta saberse los números: abajo tienes
      qué hace cada cosa.</span></div>
    <div><b>Paso 3</b><span><b>Aplicar y descargar</b>. El archivo sale con el mismo nombre y el mismo
      peso que el original.</span></div>
  </div>

  <label>Archivo (assetindexer, optionalab_avatar, arma o pared)</label>
  <input type="file" id="fa-file">
  <div style="display:flex;gap:8px;flex-wrap:wrap">
    <button class="act" id="fa-scan">Analizar</button>
  </div>
  <div id="fa-out"></div>

  <div id="fa-form" style="display:none;margin-top:6px">
    <label>¿Qué quieres tocar?</label>
    <select id="fa-zona">
      <option value="cabeza">Cabeza (headshot)</option>
      <option value="cuello">Cuello (el disimulado)</option>
      <option value="pecho">Pecho / torso</option>
      <option value="mano">Mano (donde engancha la antena)</option>
    </select>

    <label>Fuerza / tamaño de la zona (escala): <b id="fa-escala-v">1.00</b></label>
    <input type="range" id="fa-escala" min="1" max="2.5" step="0.05" value="1">

    <div style="display:flex;gap:10px;flex-wrap:wrap">
      <div style="flex:1;min-width:120px">
        <label>Mover en X (lado)</label>
        <input type="number" id="fa-mx" step="0.01" value="0">
      </div>
      <div style="flex:1;min-width:120px">
        <label>Mover en Y (arriba/abajo)</label>
        <input type="number" id="fa-my" step="0.01" value="0">
      </div>
      <div style="flex:1;min-width:120px">
        <label>e33 (antena; 20 = grande)</label>
        <input type="number" id="fa-e33" step="1" value="0">
      </div>
    </div>

    <label style="text-transform:none;font-weight:400"><input type="checkbox" id="fa-quitar">
      Quitar la antena (deja esos huesos en 1)</label>
    <label style="text-transform:none;font-weight:400"><input type="checkbox" id="fa-igualar" checked>
      Dejar el archivo con el mismo peso que el original</label>

    <button class="act" id="fa-go">Aplicar y descargar</button>
    <div id="fa-res"></div>
  </div>

  <details style="margin-top:16px"><summary>Qué hace cada valor (en simple)</summary>
    <p class="hint"><b>Escala</b> — agranda la caja del hueso. 1,5 = 50 % más de área donde el juego
      cuenta el impacto. Arriba de 2,2 el personaje se ve deformado.</p>
    <p class="hint"><b>Mover X / Y</b> — mueve el hueso. Y positivo y pequeño (0,02 – 0,08) sube la
      cabeza: el autoapuntado del juego engancha más arriba. X mueve el punto de lado.</p>
    <p class="hint"><b>e33</b> — es la antena. 1 = nada, 20 = antena grande, 3000 = hueso falso duro
      (el que traen los packs de aspectos). No es hitbox: es el efecto que estira la malla.</p>
    <p class="hint"><b>Zonas</b> — cabeza = rojos a la cabeza; cuello = el aimbot disimulado que sube
      solo; pecho = cuenta como cuerpo (con franco y balas mágicas es donde más pega).</p>
  </details>
</section>

<!-- HOLO POR SHADER (DUMP) -->
<section id="s-dump">
  <h2>Holo por shader (dump de texto) — arma y pared</h2>
  <div class="que">
    <div><b>Qué es</b><span>El método de las dumps: abres el <b>Shader</b> en el BundleExtractor,
      sacas su dump (.txt), aquí se cambian los números y lo vuelves a importar en los patch id.</span></div>
    <div><b>Arma</b><span>dump de <code>-627056</code> → importar en <code>-333333</code> (espalda) y
      <code>3504935</code> (mano).</span></div>
    <div><b>Pared</b><span>dump de <code>-5267951</code> → importar en <code>-5267951</code> y
      <code>893500</code>.</span></div>
  </div>

  <label>Dump del Shader (.txt)</label>
  <input type="file" id="ds-file">
  <button class="act" id="ds-scan">Analizar el dump</button>
  <div id="ds-out"></div>

  <div id="ds-form" style="display:none;margin-top:6px">
    <label>Qué vas a hacer</label>
    <select id="ds-receta">
      <option value="arma">Holo en arma (se ve a través de paredes)</option>
      <option value="pared">Pared transparente / de color</option>
    </select>
    <label>Color (opcional)</label>
    <input type="color" id="ds-color" value="#00e5ff">
    <label style="text-transform:none;font-weight:400"><input type="checkbox" id="ds-forzar" checked>
      Poner también zTest / zWrite (lo que hace que se vea a través)</label>
    <button class="act" id="ds-go">Generar el .txt y descargar</button>
    <div id="ds-res"></div>
  </div>

  <details style="margin-top:16px"><summary>Los valores que se escriben (y por qué)</summary>
    <p class="hint"><b>Arma:</b> <code>_MaskColor = (r, g, b, 0.00)</code> — el último en 0 es lo que
      deja que el color se vea. <code>zTest = 97</code> — atraviesa las paredes (por eso ves el arma
      aunque estés detrás de un muro).</p>
    <p class="hint"><b>Pared:</b> <code>_DimColor = (r, g, b, 0.55)</code> — 0,55 transparente,
      1,00 opaca, 0,00 invisible. <code>zTest = 4</code>.</p>
    <p class="hint"><b>Después, al guardar:</b> comprime con <b>«select file LZMA»</b> y
      <b>«file table LZMA»</b>, y guarda igualando los bytes del bundle original del shader.
      El .txt que sale de aquí tiene las mismas líneas que el original: no cambia la estructura,
      solo los números, para que el importador no reviente.</p>
  </details>
</section>

<!-- ACTUALIZAR MOD -->
<section id="s-port">
  <h2>Actualizar un mod a la versión nueva</h2>
  <div class="que">
    <div><b>Qué hace</b><span>Mira qué cambia tu mod respecto al original viejo y escribe esos mismos
      valores en el original <b>nuevo</b>, emparejando por <b>nombre</b> (los Path ID cambian entre
      temporadas; los nombres no).</span></div>
    <div><b>Qué necesitas</b><span>Tres archivos: tu mod, el original de la temporada vieja y el
      original de la nueva (el mismo tipo de archivo).</span></div>
    <div><b>Qué sale</b><span>El bundle nuevo con el mod dentro, y una lista de lo que ya no se pudo
      trasladar porque ese objeto desapareció del juego.</span></div>
  </div>

  <label>1 · Tu mod (aimbot, antena, pared, ropa…)</label>
  <input type="file" id="po-mod">
  <label>2 · Original de la versión VIEJA (limpio)</label>
  <input type="file" id="po-viejo">
  <label>3 · Original de la versión NUEVA (limpio)</label>
  <input type="file" id="po-nuevo">
  <label style="text-transform:none;font-weight:400"><input type="checkbox" id="po-borrar" checked>
    Respetar los objetos que el mod quitaba (p. ej. el IceWall de las paredes)</label>
  <label style="text-transform:none;font-weight:400"><input type="checkbox" id="po-igualar" checked>
    Dejar el mismo peso que el original nuevo</label>

  <div style="display:flex;gap:8px;flex-wrap:wrap">
    <button class="act" id="po-scan">Solo revisar</button>
    <button class="gh" style="margin:12px 0 0" id="po-go">Actualizar y descargar</button>
  </div>
  <div id="po-out"></div>
</section>

<!-- EXAGEAR -->
<section id="s-exa">
  <h2>Modo ExaGear — que abra en el BundleExtractor de 32 bits</h2>
  <div class="que">
    <div><b>Qué hace</b><span>Quita la bandera de cifrado falsa (0x200), cuadra el tamaño de la
      cabecera, recorta lo que sobra y puede reempaquetar en LZ4 normal, que es el que mejor acepta
      el extractor de 32 bits.</span></div>
    <div><b>Qué necesitas</b><span>El bundle tal cual lo tienes (shader, optional, assetindexer,
      cache_res…).</span></div>
    <div><b>Qué sale</b><span>El archivo con el mismo nombre, ya abrible. Antes de entregarlo se
      vuelve a abrir y se comprueba que no quede bandera ni descuadre.</span></div>
  </div>

  <label>Bundle</label>
  <input type="file" id="ex-file">
  <button class="act" id="ex-scan">Ver qué le pasa</button>
  <div id="ex-out"></div>

  <div id="ex-form" style="display:none;margin-top:6px">
    <label style="text-transform:none;font-weight:400"><input type="checkbox" id="ex-cifrado" checked>
      Quitar la bandera de cifrado falsa (0x200)</label>
    <label style="text-transform:none;font-weight:400"><input type="checkbox" id="ex-tamano" checked>
      Cuadrar el tamaño declarado con el real</label>
    <label style="text-transform:none;font-weight:400"><input type="checkbox" id="ex-recortar" checked>
      Recortar los bytes de más del final</label>
    <label>Compresión</label>
    <select id="ex-packer">
      <option value="original">No tocar la compresión (lo más seguro)</option>
      <option value="lz4">LZ4 normal (el que mejor acepta ExaGear)</option>
      <option value="none">Sin comprimir (el más compatible, pesa más)</option>
      <option value="lz4hc">LZ4HC (más comprimido)</option>
      <option value="lzma">LZMA (el que pide el flujo de shaders; el más pequeño)</option>
      <option value="original">Como el original</option>
    </select>
    <label style="text-transform:none;font-weight:400"><input type="checkbox" id="ex-igualar">
      Dejar el mismo peso que el original (relleno de ceros)</label>
    <button class="act" id="ex-go">Arreglar y descargar</button>
    <div id="ex-res"></div>
  </div>
</section>

<script>
const $ = s => document.querySelector(s);
const acc = localStorage.getItem('bskey') || '';
function headers(){ return acc ? {'X-Key': acc} : {}; }
function hdrsForm(fd){ if(acc) fd.append('key', acc); return fd; }
document.querySelectorAll('.tabs button').forEach(b=>{
  b.onclick=()=>irTab(b.dataset.t);
});
function irTab(name){
  document.querySelectorAll('.tabs button').forEach(x=>x.classList.toggle('on', x.dataset.t===name));
  document.querySelectorAll('section').forEach(x=>x.classList.remove('on'));
  const s=$('#s-'+name); if(s) s.classList.add('on');
  window.scrollTo({top:0,behavior:'smooth'});
}
function fmt(k,v,cls){ return `<div><b>${k}</b></div><div class="${cls||''}">${v}</div>`; }
async function leerJson(r){
  const t = await r.text();
  try{ return JSON.parse(t); }
  catch(e){
    return {error: r.ok
      ? 'La respuesta del servidor no era válida. Prueba otra vez.'
      : `El servidor se cortó (HTTP ${r.status}). Suele pasar con archivos muy grandes: ` +
        'vuelve a intentarlo o usa un archivo más pequeño.'};
  }
}
function busy(btn,on,txt){ btn.disabled=on; if(on){btn.dataset.o=btn.textContent;btn.textContent=txt||'Trabajando…';} else btn.textContent=btn.dataset.o; }
function saveBlob(resp, fallback){
  const cd = resp.headers.get('Content-Disposition')||'';
  let name = resp.headers.get('X-Filename');
  if(!name){ const m=cd.match(/filename\*?=(?:UTF-8'')?"?([^";]+)"?/i); name = m? decodeURIComponent(m[1]) : fallback; }
  return resp.blob().then(b=>{
    const a=document.createElement('a'); a.href=URL.createObjectURL(b); a.download=name;
    document.body.appendChild(a); a.click(); a.remove();
    return {name, size:b.size, log: (()=>{try{return JSON.parse(resp.headers.get('X-Log')||'[]')}catch(e){return []}})()};
  });
}

// ---------- escanear
$('#scan-go').onclick = async ()=>{
  const f = $('#scan-file').files[0]; if(!f) return alert('Elige un archivo');
  const btn=$('#scan-go'); busy(btn,true,'Escaneando…');
  const fd = new FormData(); fd.append('file', f);
  try{
    const r = await fetch('/api/scan',{method:'POST',body:hdrsForm(fd),headers:headers()});
    const j = await r.json();
    if(j.error){ $('#scan-out').innerHTML = `<pre class="bad">${j.error}</pre>`; return; }
    const i=j.info, dg=j.diag||{};
    let h = '<div class="kv">';
    h += fmt('Nombre', i.nombre);
    h += fmt('Tamaño', i.size+' bytes' + (dg.sobran && dg.sobran>0? ` <span class="bad">· la cabecera dice ${dg.declarado}: sobran ${dg.sobran} bytes</span>`:''));
    h += fmt('Unity', i.unity_revision+'  ('+i.unity_version+')');
    h += fmt('Formato UnityFS', 'v'+i.format);
    h += fmt('Flags', '0x'+i.flags.toString(16).toUpperCase());
    h += fmt('Cifrado real', i.encrypted? '<span class="bad">sí</span>' : '<span class="ok">no</span>');
    h += fmt('Bandera falsa', i.fake_flag? '<span class="bad">sí · la he quitado</span>' : 'no');
    h += fmt('Objetos', i.objetos + (i.objetos===0? ' <span class="bad">(vacío: este archivo no sirve para nada)</span>':''));
    h += '</div>';
    if(j.reparado) h += `<pre class="ok">Reparado: ${j.reparacion}
El archivo que abres aquí ya está limpio. Para usarlo fuera (ExaGear, el juego), descarga la versión arreglada.</pre>
    <button class="gh" onclick="fixNow('${j.id}')">Descargar el archivo arreglado</button>`;
    else if((dg.avisos||[]).length) h += `<pre class="ok">${dg.avisos.join(' ')}</pre>
    <button class="gh" onclick="fixNow('${j.id}')">Arreglar y descargar</button>`;
    if(i.note) h += `<pre>${i.note}</pre>`;
    if(dg && dg.ok===false) h += `<pre class="bad">${dg.mensaje||''}</pre>`;
    h += '<details><summary>Ver objetos ('+j.objects.length+')</summary><table><tr><th>Path ID</th><th>Tipo</th><th>Nombre</th></tr>';
    j.objects.forEach(o=> h+=`<tr><td>${o.id}</td><td>${o.type}</td><td>${o.name||''}</td></tr>`);
    h += '</table></details>';
    h += `<button class="gh" onclick="dump('${j.id}')">Descargar dump JSON</button>`;
    $('#scan-out').innerHTML = h;
  }catch(e){ $('#scan-out').innerHTML = '<pre class="bad">'+e+'</pre>'; }
  finally{ busy(btn,false); }
};
async function dump(id){
  const fd = new FormData(); fd.append('id', id);
  const r = await fetch('/api/dump',{method:'POST',body:hdrsForm(fd),headers:headers()});
  if(!r.ok){ alert((await r.json()).error||'error'); return; }
  const o = await saveBlob(r,'dump.json'); alert('Descargado: '+o.name);
}
async function fixNow(id){
  const fd = new FormData(); fd.append('id', id);
  const r = await fetch('/api/fix',{method:'POST',body:hdrsForm(fd),headers:headers()});
  if(!r.ok){ alert((await r.json()).error||'error'); return; }
  const o = await saveBlob(r,'arreglado.bin');
  alert('Descargado: '+o.name+' ('+o.size+' bytes)');
}

// ---------- comparar
let lastCmp=null;
const esc = s => String(s).replace(/[<>&"]/g,c=>({'<':'&lt;','>':'&gt;','&':'&amp;','"':'&quot;'}[c]));
$('#cmp-go').onclick = async ()=>{
  const a=$('#cmp-a').files[0], b=$('#cmp-b').files[0];
  if(!a||!b) return alert('Elige los dos archivos');
  const btn=$('#cmp-go'); busy(btn,true,'Comparando…');
  const fd=new FormData(); fd.append('a',a); fd.append('b',b);
  try{
    const r=await fetch('/api/compare',{method:'POST',body:hdrsForm(fd),headers:headers()});
    const j=await r.json();
    if(j.error){ $('#cmp-out').innerHTML=`<pre class="bad">${esc(j.error)}</pre>`; $('#cmp-rep').style.display='none'; return; }
    lastCmp=j;
    edSetReglas(j);

    // Dos tablas de shaders: se enseña la lista (nombre → Path ID viejo → nuevo),
    // no los "campos distintos" (ahí no hay campos que comparar).
    if(j.tipo === 'tabla_shaders'){
      const s2=j.a&&j.b ? {a:j.a,b:j.b} : null;
      let h = `<pre class="ok">${s2? `${esc(j.a.nombre)} · ${j.a.shaders} shaders\nvs\n${esc(j.b.nombre)} · ${j.b.shaders} shaders`:''}</pre>`;
      h += '<div class="box"><b>Qué es esto:</b><ul style="margin:8px 0 0 18px">';
      (j.resumen_mod||[]).forEach(x=>{ h += `<li>${esc(x)}</li>`; });
      h += '</ul></div>';
      h += `<button class="gh" onclick="dl('${j.id}','shaders.txt')">⬇ lista .txt</button>`;
      h += `<button class="gh" onclick="dl('${j.id}','shaders.json')">⬇ lista .json</button>`;
      h += `<div class="mats" style="max-height:420px;overflow:auto;margin-top:10px"><table>
        <thead><tr><th>Shader</th><th>Path ID original</th><th>Path ID modificado</th><th>Estado</th></tr></thead><tbody>`;
      const filas = (j.tabla||[]).filter(f=>f.estado!=='igual');
      const lista = filas.length? filas : (j.tabla||[]);
      lista.forEach(f=>{
        h += `<tr><td>${esc(f.shader)}</td><td class="hint">${esc(f.original||'—')}</td>` +
             `<td class="hint">${esc(f.modificado||'—')}</td><td>${esc(f.estado)}</td></tr>`;
      });
      if(!filas.length) h += '<tr><td colspan="4" class="hint">Todas las dos tablas son iguales.</td></tr>';
      h += '</tbody></table></div>';
      $('#cmp-out').innerHTML = h;
      $('#cmp-rep').style.display='none';
      return;
    }
    let h = `<div class="kv">
      ${fmt('Campos distintos', j.cambios.length)}
      ${fmt('Objetos tocados', j.objetos_cambiados.length)}
      ${fmt('Objetos borrados en el mod', j.borrados.length + (j.borrados.length? ' <span class="bad">(el mod los quita)</span>':''))}
      ${fmt('Objetos nuevos en el mod', j.agregados.length)}
      ${fmt('Cambios en el índice', (j.indice||[]).length)}</div>`;
    if((j.resumen_mod||[]).length){
      h += '<div class="box"><b>Qué es este mod, en claro:</b><ul style="margin:8px 0 0 18px">';
      j.resumen_mod.forEach(x=>{ h += `<li>${esc(x)}</li>`; });
      h += '</ul></div>';
    }
    h += `<div class="box">✅ ${(j.reglas||[]).length} regla(s) generadas y ya cargadas en
      <b>Editar valores</b>: ahí puedes retocar los valores y aplicarlas a cualquier archivo sin
      escribirlas a mano. <button class="gh" style="margin:6px 0 0" onclick="irTab('edit')">Ir a Editar valores →</button></div>`;
    h += `<button class="gh" onclick="dl('${j.id}','informe.txt')">Descargar informe .txt</button>`;
    h += `<button class="gh" onclick="dl('${j.id}','cambios.json')">Descargar .json</button>`;
    h += `<button class="gh" onclick="dl('${j.id}','reglas.json')">Descargar reglas .json</button>`;
    if(j.borrados.length){
      h += '<details open><summary>Objetos que el mod borra ('+j.borrados.length+')</summary><table><tr><th>Path ID</th><th>Tipo</th><th>Nombre</th></tr>';
      j.borrados.forEach(o=> h+=`<tr><td>${o.pid}</td><td>${esc(o.type)}${o.es_script?' <span class="bad">script</span>':''}</td><td>${esc(o.name||'')}</td></tr>`);
      h += '</table></details>';
    }
    if(j.agregados.length){
      h += '<details><summary>Objetos nuevos ('+j.agregados.length+')</summary><table><tr><th>Path ID</th><th>Tipo</th><th>Nombre</th></tr>';
      j.agregados.forEach(o=> h+=`<tr><td>${o.pid}</td><td>${esc(o.type)}</td><td>${esc(o.name||'')}</td></tr>`);
      h += '</table></details>';
    }
    if((j.cambios||[]).length){
      h += `<details open><summary>Cambios campo por campo (${j.cambios.length}) — con la zona</summary>
        <div style="display:flex;gap:8px;align-items:center;margin:6px 0">
          <input id="cmp-filtro" placeholder="filtrar: head, cuello, scale, pecho…" style="flex:1">
        </div>
        <table id="cmp-tabla"><tr><th>Path ID</th><th>Zona</th><th>Hueso</th><th>Campo</th><th>Antes</th><th>Después</th></tr>`;
      j.cambios.forEach(c=>{
        const z = c.zona ? `<span class="ok">${esc(c.zona)}</span>` : '';
        h += `<tr data-txt="${esc(((c.hueso||'')+' '+(c.zona||'')+' '+c.path).toLowerCase())}">
          <td>${c.pid}</td><td>${z}</td><td>${esc(c.hueso||'')}</td>
          <td>${esc(c.path)}</td><td>${esc(c.a)}</td><td>${esc(c.b)}</td></tr>`;
      });
      h += '</table></details>';
    }
    h += '<pre>'+esc(j.informe)+'</pre>';
    $('#cmp-out').innerHTML=h;
    const f = $('#cmp-filtro');
    if(f) f.oninput = ()=>{
      const q = f.value.toLowerCase().trim();
      document.querySelectorAll('#cmp-tabla tr[data-txt]').forEach(tr=>{
        tr.style.display = (!q || tr.dataset.txt.includes(q)) ? '' : 'none';
      });
    };
    $('#cmp-rep').style.display='block';
  }catch(e){ $('#cmp-out').innerHTML='<pre class="bad">'+esc(e)+'</pre>'; }
  finally{ busy(btn,false); }
};
async function dl(id,what){
  const r=await fetch('/api/file/'+id+'/'+what,{headers:headers()});
  if(!r.ok){ alert('no disponible'); return; }
  await saveBlob(r,what);
}
$('#rep-go').onclick = async ()=>{
  if(!lastCmp) return alert('Primero compara dos archivos');
  const f=$('#rep-file').files[0]; if(!f) return alert('Elige el bundle limpio donde aplicar los cambios');
  const btn=$('#rep-go'); busy(btn,true,'Aplicando…');
  const fd=new FormData();
  fd.append('target',f);
  fd.append('rules',JSON.stringify(lastCmp.reglas||[]));
  fd.append('match',$('#rep-match').value);
  fd.append('deletes',$('#rep-del').checked?'1':'0');
  fd.append('borrar',JSON.stringify((lastCmp.borrados||[]).map(b=>b.pid)));
  fd.append('size',$('#rep-size').checked?'1':'0');
  try{
    const r=await fetch('/api/replicate',{method:'POST',body:hdrsForm(fd),headers:headers()});
    const j=await r.json();
    if(j.error){ $('#rep-out').innerHTML=`<pre class="bad">${esc(j.error)}\n\n${esc((j.log||[]).join('\n'))}</pre>`; return; }
    const o=await saveBlob(await fetch(j.descarga+'?x='+Date.now(),{headers:headers()}), j.nombre);
    let h=`<pre class="ok">Listo: ${esc(o.name)} (${o.size} bytes)
`+esc(j.log.join('\n'))+'</pre>';
    if(j.cambios.length){
      h+='<details><summary>Cambios que se aplicaron ('+j.cambios.length+')</summary><table><tr><th>Path ID</th><th>Campo</th><th>Antes</th><th>Después</th></tr>';
      j.cambios.forEach(c=>h+=`<tr><td>${c.pid}</td><td>${esc(c.path)}</td><td>${esc(c.a)}</td><td>${esc(c.b)}</td></tr>`);
      h+='</table></details>';
    }
    h+=`<button class="gh" onclick="window.open('${j.informe_url}','_blank')">Ver informe completo</button>`;
    $('#rep-out').innerHTML=h;
  }catch(e){ $('#rep-out').innerHTML='<pre class="bad">'+esc(e)+'</pre>'; }
  finally{ busy(btn,false); }
};

// ---------- chequear
let ultimoChk=null;
$('#chk-go').onclick = async ()=>{
  const f=$('#chk-file').files[0]; if(!f) return alert('Elige el archivo a revisar');
  const ref=$('#chk-ref').files[0];
  const btn=$('#chk-go'); busy(btn,true,'Revisando…');
  const fd=new FormData(); fd.append('file',f); if(ref) fd.append('ref',ref);
  try{
    const r=await fetch('/api/check',{method:'POST',body:hdrsForm(fd),headers:headers()});
    const j=await leerJson(r);
    if(j.error){ $('#chk-out').innerHTML=`<pre class="bad">${esc(j.error)}</pre>`; return; }
    ultimoChk=j; pintarChequeo(j);
  }catch(e){ $('#chk-out').innerHTML='<pre class="bad">'+esc(e)+'</pre>'; }
  finally{ busy(btn,false); }
};

function pintarChequeo(j){
  const cls = j.riesgo.nivel>=3?'bad':(j.riesgo.nivel===1?'ok':'');
  let h = '<div class="box" style="margin-top:12px">';
  h += `<div style="font-size:17px;font-weight:700;margin-bottom:6px">${esc(j.tipo)}</div>`;
  h += '<div class="kv">';
  h += fmt('Build', `<b>${esc(j.build.etiqueta)}</b> <span class="tags">confianza ${j.build.confianza}</span>`);
  h += fmt('Archivo', esc(j.nombre));
  h += fmt('Objetos', j.objetos);
  h += fmt('Riesgo', `<span class="${cls}">${esc(j.riesgo.etiqueta)}</span>`);
  h += '</div>';
  h += '<ul style="margin:6px 0 0 18px;font-size:13px">' +
       j.riesgo.motivos.map(m=>`<li>${esc(m)}</li>`).join('') + '</ul>';
  if(j.build.pistas && j.build.pistas.length)
    h += `<p class="hint">${j.build.pistas.map(esc).join(' · ')}</p>`;
  h += '</div>';

  // detalle del mod
  const a=j.avatar||{};
  if(a.mallas){
    h += '<details open style="margin-top:10px"><summary>Qué se tocó en el avatar</summary>';
    h += `<div class="kv">${fmt('Mallas', a.mallas)}${fmt('Huesos', a.huesos)}${fmt('Matrices', a.matrices)}</div>`;
    if(a.antena) h += `<p class="hint">Antena: e33 = <b>${a.antena.valor}</b> en ${a.antena.matrices} de ${a.antena.total} matrices.</p>`;
    if(a.aimbot && a.aimbot.length){
      h += '<table><tr><th>Malla</th><th>Hueso</th><th>Índice</th><th>Escala</th></tr>';
      a.aimbot.forEach(x=> h+=`<tr><td>${esc(x.malla)}</td><td>${esc(x.hueso)}</td><td>${x.indice}</td><td>x${x.escala}</td></tr>`);
      h += '</table>';
    }
    if(a.antena_mano && a.antena_mano.length){
      h += '<table><tr><th>Malla</th><th>Hueso</th><th>Índice</th><th>Escala</th></tr>';
      a.antena_mano.forEach(x=> h+=`<tr><td>${esc(x.malla)}</td><td>${esc(x.hueso)}</td><td>${x.indice}</td><td>x${x.escala}</td></tr>`);
      h += '</table>';
    }
    if(!a.antena && !(a.aimbot||[]).length && !(a.antena_mano||[]).length)
      h += '<p class="hint">El avatar está limpio: ninguna matriz ni hueso tocado.</p>';
    h += '</details>';
  }

  // pared
  if(j.pared){
    const p=j.pared;
    const extra=(p.parche_extra||[]);
    h += '<details open style="margin-top:10px"><summary>Pared gloo</summary>';
    h += `<div class="kv">${fmt('Colisionadores', p.colisionadores)}` +
         `${fmt('Encendidos', p.encendidos + (p.encendidos? ' (la pared choca)' : ' (sin colisión)'))}` +
         `${fmt('Objetos IceWall', p.icewall_objetos)}${fmt('Parche IceWall', p.parche.length? 'sí, dentro' : 'no está')}</div>`;
    if(p.parche.length){
      h += '<table><tr><th>Path ID</th><th>Nombre</th><th>Tipo</th><th>Detectado por</th></tr>';
      p.parche.forEach(x=> h+=`<tr><td>${x.pid}</td><td>${esc(x.nombre)}</td><td>${x.tipo}</td><td>${esc(x.como||'')}</td></tr>`);
      h += '</table>';
      h += `<p class="hint">Ese es el script que se quita: <b>${esc(p.parche.map(x=>x.nombre).join(', '))}</b>
        (Path ID ${esc(p.parche.map(x=>x.pid).join(', '))}), el mismo que quitas tú en AssetStudio.</p>`;
    }
    if(extra.length){
      h += `<details style="margin-top:6px"><summary>Otros scripts IceWall dentro (${extra.length}) — opcional</summary>`;
      h += '<table><tr><th>Path ID</th><th>Nombre</th><th>Tipo</th></tr>';
      extra.forEach(x=> h+=`<tr><td>${x.pid}</td><td>${esc(x.nombre)}</td><td>${x.tipo}</td></tr>`);
      h += '</table><p class="hint">Estos no hacen falta para que la pared deje de chocar. Quitarlos es cosa tuya.</p></details>';
      h += `<label class="hint" style="display:block;margin-top:6px"><input type="checkbox" id="chk-extra">
        quitar también ${esc(extra.map(x=>x.nombre).join(', '))}</label>`;
    }
    h += `<p class="hint">Reglas de siempre: <b>todos los colisionadores en false</b> y
      <b>fuera el parche IceWall</b>. Al quitarlo, los componentes que usaban ese script se
      quedan sin él: eso es justo lo que hace que la pared deje de responder. El archivo sale
      con su mismo nombre.</p>`;
    h += `<button class="gh" onclick="chkAplicar('pared')">Aplicar las dos reglas y descargar</button>`;
    h += `<button class="gh" onclick="chkAplicar('pared_colliders')">Solo colisionadores en false</button>`;
    h += '</details>';
  }

  // referencia / traslado
  if(j.referencia){
    const c=j.referencia.compat;
    h += '<details open style="margin-top:10px"><summary>Traslado a otro build</summary>';
    h += `<div class="kv">${fmt('Tu build', esc(j.build.etiqueta))}` +
         `${fmt('Build destino', esc(j.referencia.build.etiqueta))}` +
         `${fmt('Path ID en común', c.pid+'%')}${fmt('Nombres en común', c.nombre+'%')}` +
         `${fmt('Cómo pasarlo', c.modo==='pid'? 'directo, por Path ID' : 'por nombre')}</div>`;
    h += `<p class="hint">${esc(c.veredicto)}</p>`;
    h += `<button class="gh" onclick="irTab('cvt')">Ir a Convertir →</button>`;
    h += '</details>';
  }

  if((j.avisos||[]).length) h += `<pre class="ok">${esc(j.avisos.join('\n'))}</pre>`;
  $('#chk-out').innerHTML = h;
}

async function chkAplicar(accion){
  if(!ultimoChk) return;
  const fd=new FormData(); fd.append('id', ultimoChk.id); fd.append('accion', accion);
  const cx=document.getElementById('chk-extra');
  if(cx && cx.checked) fd.append('extra','1');
  const r=await fetch('/api/check/apply',{method:'POST',body:hdrsForm(fd),headers:headers()});
  const j=await leerJson(r);
  if(j.error){ $('#chk-out').innerHTML += `<pre class="bad">${esc(j.error)}</pre>`; return; }
  const o = await saveBlob(await fetch(j.descarga+'?x='+Date.now(),{headers:headers()}), ultimoChk.nombre);
  const v=j.verificacion||{};
  let h = `<pre class="ok">Listo: ${esc(o.name)} (${o.size} bytes)
`+esc(j.log.join('\n'))+`

Comprobado al reabrir: ${v.objetos} objetos · ${v.colisionadores} colisionadores · ` +
`${v.encendidos} encendidos · parche IceWall: ${v.parche? 'sigue dentro ('+esc((v.pids||[]).join(', '))+')' : 'quitado'}.` +
((cx && cx.checked)? ` Otros scripts IceWall: ${v.parche_extra? 'siguen' : 'fuera'}.` : '') + `</pre>`;
  if(accion==='pared' && v.parche) h += `<pre class="bad">Ojo: el parche sigue dentro. Prueba otra vez.</pre>`;
  $('#chk-out').innerHTML += h;
}

// ---------- convertir
$('#cvt-go').onclick = async ()=>{
  const m=$('#cvt-mod').files[0], t=$('#cvt-tgt').files[0];
  if(!m||!t) return alert('Elige el mod y el original del destino');
  const btn=$('#cvt-go'); busy(btn,true,'Convirtiendo…');
  const fd=new FormData();
  fd.append('mod',m); fd.append('target',t);
  fd.append('index', $('#cvt-index').checked?'1':'0');
  fd.append('size', $('#cvt-size').checked?'1':'0');
  fd.append('rename', $('#cvt-rename').checked?'1':'0');
  try{
    const r=await fetch('/api/convert',{method:'POST',body:hdrsForm(fd),headers:headers()});
    const j=await r.json();
    if(!r.ok||j.error){ $('#cvt-out').innerHTML=`<pre class="bad">${esc(j.error||'error')}\n\n${esc((j.log||[]).join('\n'))}</pre>`; return; }
    let h=`<pre class="ok">`+esc(j.log.join('\n'))+'</pre>';
    const s=j.resumen||{};
    if(s.cambios!==undefined){
      h+=`<div class="kv">${fmt('Objetos en el resultado', s.objetos)}
        ${fmt('Campos cambiados vs tu original', s.cambios)}
        ${fmt('Objetos tocados', s.objetos_cambiados)}
        ${fmt('Objetos que faltan', (s.borrados||[]).length + ((s.borrados||[]).length? ' <span class="bad">(mira el informe)</span>':''))}</div>`;
    }
    if(j.cambios && j.cambios.length){
      h+='<details><summary>Qué se cambió respecto a tu original ('+j.cambios.length+')</summary><table><tr><th>Path ID</th><th>Campo</th><th>Antes</th><th>Después</th></tr>';
      j.cambios.forEach(c=>h+=`<tr><td>${c.pid}</td><td>${esc(c.path)}</td><td>${esc(c.a)}</td><td>${esc(c.b)}</td></tr>`);
      h+='</table></details>';
    }
    h+=`<button class="gh" onclick="window.open('${j.informe_url}','_blank')">Ver informe completo</button>`;
    h+=`<button class="gh" onclick="reDL('${j.descarga}','${esc(j.nombre)}')">Descargar otra vez</button>`;
    $('#cvt-out').innerHTML=h;
    await reDL(j.descarga, j.nombre);
  }catch(e){ $('#cvt-out').innerHTML='<pre class="bad">'+esc(e)+'</pre>'; }
  finally{ busy(btn,false); }
};
async function reDL(url,name){
  const r=await fetch(url,{headers:headers()});
  if(!r.ok){ alert('el archivo ya no está disponible, vuelve a convertir'); return; }
  const o=await saveBlob(r,name);
  alert('Descargado: '+o.name+' ('+o.size+' bytes)');
}

// ---------- traslado al revés (Android → iOS)
$('#rev-go').onclick = async ()=>{
  const m=$('#rev-mod').files[0], t=$('#rev-tgt').files[0];
  if(!m||!t) return alert('Elige el mod de Android y el original de iOS');
  const btn=$('#rev-go'); busy(btn,true,'Trasladando…');
  const fd=new FormData();
  fd.append('mod',m); fd.append('target',t);
  fd.append('index', $('#rev-index').checked?'1':'0');
  fd.append('size', $('#rev-size').checked?'1':'0');
  fd.append('rename', $('#rev-rename').checked?'1':'0');
  fd.append('flag', $('#rev-flag').checked?'1':'0');
  try{
    const r=await fetch('/api/reverse',{method:'POST',body:hdrsForm(fd),headers:headers()});
    const j=await leerJson(r);
    if(!r.ok||j.error){ $('#rev-out').innerHTML=`<pre class="bad">${esc(j.error||'error')}\n\n${esc((j.log||[]).join('\n'))}</pre>`; return; }
    let h=`<pre class="ok">`+esc(j.log.join('\n'))+'</pre>';
    const s=j.resumen||{}, f=j.firma||{}, dt=esc(j.destino||'tu original de iOS');
    h+=`<div class="kv">${fmt('Objetos en el resultado', s.objetos + (s.objetos_destino!==undefined? ' (tu '+dt+' tiene '+s.objetos_destino+')':''))}
      ${fmt('Campos cambiados vs tu '+dt, s.cambios)}
      ${fmt('Firma del mod (antena y huesos)', f.conservada? '<span class="ok">conservada ✔</span>' : '<span class="bad">cambiada</span>')}
      ${fmt('Tamaño del resultado', j.size+' bytes' + (s.tam_destino? ' (original: '+s.tam_destino+')':''))}
      ${fmt('Objetos que faltan', (s.borrados||[]).length + ((s.borrados||[]).length? ' <span class="bad">(mira el informe)</span>':''))}
      ${fmt('Objetos nuevos', (s.nuevos||[]).length)}</div>`;
    if(f.dif && f.dif.length){
      h+=`<details open><summary>Lo que no cuadró en la firma</summary><pre class="bad">${esc(f.dif.join('\n'))}</pre></details>`;
    }
    if(f.mod){
      const e33 = f.mod.e33!==undefined? f.mod.e33 : '?';
      const hue = (f.mod.huesos_escalados||[]).length;
      h+=`<p class="hint">Lo que trae tu mod: antena e33 = <b>${esc(e33)}</b>` +
         (hue? ` · <b>${hue}</b> hueso(s) escalado(s)`:'') + `.</p>`;
    }
    if(j.cambios && j.cambios.length){
      h+='<details><summary>Qué se cambió respecto a tu '+dt+' ('+j.cambios.length+')</summary><table><tr><th>Path ID</th><th>Campo</th><th>Antes</th><th>Después</th></tr>';
      j.cambios.forEach(c=>h+=`<tr><td>${c.pid}</td><td>${esc(c.path)}</td><td>${esc(c.a)}</td><td>${esc(c.b)}</td></tr>`);
      h+='</table></details>';
    }
    h+=`<button class="gh" onclick="window.open('${j.informe_url}','_blank')">Ver informe completo</button>`;
    h+=`<button class="gh" onclick="reDL('${j.descarga}','${esc(j.nombre)}')">Descargar otra vez</button>`;
    $('#rev-out').innerHTML=h;
    await reDL(j.descarga, j.nombre);
  }catch(e){ $('#rev-out').innerHTML='<pre class="bad">'+esc(e)+'</pre>'; }
  finally{ busy(btn,false); }
};
async function reDL(url,name){
  const r=await fetch(url,{headers:headers()});
  if(!r.ok){ alert('el archivo ya no está disponible, vuelve a convertir'); return; }
  const o=await saveBlob(r,name);
  alert('Descargado: '+o.name+' ('+o.size+' bytes)');
}

// ---------- huesos
let lastBones=null;
$('#bn-go').onclick = async ()=>{
  const f=$('#bn-file').files[0]; if(!f) return alert('Elige un archivo');
  const btn=$('#bn-go'); busy(btn,true,'Leyendo…');
  const fd=new FormData(); fd.append('file',f);
  try{
    const r=await fetch('/api/bones',{method:'POST',body:hdrsForm(fd),headers:headers()});
    const j=await r.json();
    if(j.error){ $('#bn-out').innerHTML=`<pre class="bad">${j.error}</pre>`; return; }
    lastBones=j;
    let h='';
    if(!j.meshes.length) h='<pre>Este bundle no tiene mallas de huesos (meshData).</pre>';
    j.meshes.forEach((m,mi)=>{
      h += `<details ${mi===0?'open':''}><summary>${m.name} · ${m.bones.length} huesos (Path ID ${m.pid})</summary>
      <table class="bone"><tr><th>#</th><th>Hueso</th><th>Escala x,y,z</th><th>Pos x,y,z</th></tr>`;
      m.bones.forEach(b=>{
        const zona = b.zona? ` <span class="ok">[${b.zona}]</span>`:'';
        h += `<tr data-name="${(b.name||'').toLowerCase()}" data-zona="${b.zona||''}"><td>${b.i}</td><td>${b.name}${zona}</td>
        <td><input data-mi="${mi}" data-b="${b.i}" data-k="scalex" value="${b.scale[0]}">
            <input data-mi="${mi}" data-b="${b.i}" data-k="scaley" value="${b.scale[1]}">
            <input data-mi="${mi}" data-b="${b.i}" data-k="scalez" value="${b.scale[2]}"></td>
        <td><input data-mi="${mi}" data-b="${b.i}" data-k="positionx" value="${b.pos[0]}">
            <input data-mi="${mi}" data-b="${b.i}" data-k="positiony" value="${b.pos[1]}">
            <input data-mi="${mi}" data-b="${b.i}" data-k="positionz" value="${b.pos[2]}"></td></tr>`;
      });
      h += '</table></details>';
    });
    h += `<button class="act" id="bn-save">Guardar cambios y descargar</button>`;
    $('#bn-out').innerHTML=h;
    $('#bn-tools').style.display='block';
    $('#bn-filter').oninput = filtroHuesos;
    $('#bn-save').onclick=saveBones;
  }catch(e){ $('#bn-out').innerHTML='<pre class="bad">'+e+'</pre>'; }
  finally{ busy(btn,false); }
};
function filtroHuesos(){
  const q=($('#bn-filter').value||'').trim().toLowerCase();
  document.querySelectorAll('#bn-out tr[data-name]').forEach(tr=>{
    tr.style.display = !q || tr.dataset.name.includes(q) || (tr.dataset.zona||'').includes(q) ? '' : 'none';
  });
}
function applyScale(){
  const v=$('#bn-scale').value;
  if(v==='') return;
  let n=0;
  document.querySelectorAll('#bn-out tr[data-name]').forEach(tr=>{
    if(tr.style.display==='none') return;
    tr.querySelectorAll('input[data-k^=scale]').forEach(i=>{ i.value=v; n++; });
  });
  if(!n) alert('No hay huesos filtrados: escribe algo en el buscador para elegir cuáles.');
}
async function saveBones(){
  const edits={};
  document.querySelectorAll('#bn-out input').forEach(inp=>{
    const mi=+inp.dataset.mi, bi=+inp.dataset.b, k=inp.dataset.k;
    const orig = lastBones.meshes[mi].bones.find(b=>b.i===bi);
    const axis=k.startsWith('scale')?'scale':'pos';
    const idx='xyz'.indexOf(k.slice(-1));
    const before = axis==='scale'? orig.scale[idx] : orig.pos[idx];
    if(Math.abs(parseFloat(inp.value)-before)>1e-7){
      const key = k.replace('position','position').replace('scale','scale');
      edits[mi+'|'+bi] = edits[mi+'|'+bi] || {pid:lastBones.meshes[mi].pid, i:bi};
      edits[mi+'|'+bi][key]=inp.value;
    }
  });
  const list=Object.values(edits);
  if(!list.length) return alert('No cambiaste ningún valor');
  const fd=new FormData(); fd.append('id',lastBones.id); fd.append('edits',JSON.stringify(list));
  const btn=$('#bn-save'); busy(btn,true,'Guardando…');
  try{
    const r=await fetch('/api/bones/set',{method:'POST',body:hdrsForm(fd),headers:headers()});
    if(!r.ok){ alert((await r.json()).error||'error'); return; }
    const o=await saveBlob(r,'huesos.bin');
    alert('Descargado: '+o.name);
  } finally { busy(btn,false); }
}

// ---------- editar valores con reglas de la comparación
const LSK='bs_reglas_v1';
let REGLAS={a:'',b:'',ts:0,reglas:[],borrados:[]};
let ED_RES=[];

function edPersistir(){
  try{
    const s=JSON.stringify(REGLAS);
    if(s.length<4000000) localStorage.setItem(LSK,s);
  }catch(e){}
}
function edRestaurar(){
  try{
    const s=localStorage.getItem(LSK); if(!s) return;
    const o=JSON.parse(s);
    if(o && Array.isArray(o.reglas)) REGLAS=o;
  }catch(e){}
}
function edFecha(ts){
  if(!ts) return '';
  try{ return new Date(ts).toLocaleString(); }catch(e){ return ''; }
}
function edEstado(){
  const n=REGLAS.reglas.length;
  if(!n) return '<b>Sin reglas cargadas.</b> Ve a «Comparar», compara el original con el mod ' +
    'y las reglas aparecen aquí solas, listas para retocar y aplicar.';
  const on=REGLAS.reglas.filter(r=>r.on!==false).length;
  return `<b>${n} regla(s)</b> de la comparación ${esc(REGLAS.a||'?')} → ${esc(REGLAS.b||'?')}`
    + (REGLAS.ts? ` <span class="tags">${edFecha(REGLAS.ts)}</span>`:'')
    + ` · marcadas ${on}/${n}`
    + (REGLAS.borrados.length? ` · ${REGLAS.borrados.length} borrado(s)`:'');
}
function edSetReglas(j){
  if(!j || !j.reglas) return;
  REGLAS={
    a:(j.a&&j.a.nombre)||'', b:(j.b&&j.b.nombre)||'', ts:Date.now(),
    reglas:j.reglas.map(r=>({pid:r.pid, name:r.name, type:r.type, path:r.path,
                             a:r.a, value:r.value, on:true})),
    borrados:(j.borrados||[]).map(b=>({pid:b.pid, name:b.name, type:b.type, on:true}))
  };
  edPersistir(); edPintar();
}
function edPintar(){
  $('#ed-estado').innerHTML=edEstado();
  if(!REGLAS.reglas.length){ $('#ed-tabla').innerHTML=''; }
  else{
    let h='<table class="reglas"><tr><th></th><th>Path ID</th><th>Objeto</th>' +
          '<th>Campo</th><th>Antes</th><th>Valor a poner</th></tr>';
    REGLAS.reglas.forEach((r,i)=>{
      h+=`<tr data-i="${i}" class="${r.on===false?'off':''}">
        <td><input type="checkbox" class="ed-on" ${r.on===false?'':'checked'}></td>
        <td>${esc(r.pid||'')}</td>
        <td>${esc(r.name||'')}${r.type?`<span class="tags">${esc(r.type)}</span>`:''}</td>
        <td>${esc(r.path||'')}</td>
        <td>${esc(r.a===undefined||r.a===null?'':r.a)}</td>
        <td class="val"><input class="ed-val" value="${esc(r.value===undefined||r.value===null?'':r.value)}"></td>
      </tr>`;
    });
    h+='</table>';
    $('#ed-tabla').innerHTML=h;
  }
  const ta=$('#ed-rules');
  if(ta && document.activeElement!==ta){
    ta.value=JSON.stringify(REGLAS.reglas.map(r=>({pid:r.pid,name:r.name,type:r.type,
                                                   path:r.path,value:r.value})),null,1);
  }
  edFiltrar();
}
function edFiltrar(){
  const q=($('#ed-filter').value||'').trim().toLowerCase();
  document.querySelectorAll('#ed-tabla tr[data-i]').forEach(tr=>{
    const r=REGLAS.reglas[+tr.dataset.i]||{};
    const txt=((r.path||'')+' '+(r.name||'')+' '+(r.pid||'')+' '+(r.type||'')).toLowerCase();
    tr.style.display=(!q||txt.includes(q))?'':'none';
  });
}
$('#ed-filter').oninput=edFiltrar;
function edTocar(e){
  const tr=e.target.closest('tr[data-i]'); if(!tr) return;
  const i=+tr.dataset.i, r=REGLAS.reglas[i]; if(!r) return;
  if(e.target.classList.contains('ed-val')){ r.value=e.target.value; return; }
  if(e.target.classList.contains('ed-on')){
    r.on=e.target.checked;
    tr.classList.toggle('off', !e.target.checked);
    $('#ed-estado').innerHTML=edEstado();
  }
}
$('#ed-tabla').addEventListener('input',edTocar);
$('#ed-tabla').addEventListener('change',edTocar);
function edMarcar(v, soloFiltradas){
  document.querySelectorAll('#ed-tabla tr[data-i]').forEach(tr=>{
    if(soloFiltradas && tr.style.display==='none') return;
    REGLAS.reglas[+tr.dataset.i].on=!!v;
    const cb=tr.querySelector('.ed-on'); if(cb) cb.checked=!!v;
    tr.classList.toggle('off', !v);
  });
  $('#ed-estado').innerHTML=edEstado(); edPersistir();
}
function edVaciar(){
  REGLAS={a:'',b:'',ts:0,reglas:[],borrados:[]};
  edPersistir(); edPintar(); $('#ed-out').innerHTML='';
}
function edCargarUltima(){
  if(lastCmp){ edSetReglas(lastCmp); irTab('edit'); }
  else if(REGLAS.reglas.length){ irTab('edit'); alert('Estas son las últimas reglas guardadas en este navegador. Para generar otras, compara dos archivos.'); }
  else alert('Todavía no has comparado nada. Ve a «Comparar», sube el original y el mod.');
}
$('#ed-json-file').onchange = async ()=>{
  const f=$('#ed-json-file').files[0]; if(!f) return;
  try{
    const txt=await f.text();
    let j=JSON.parse(txt);
    if(!Array.isArray(j)) j=j.reglas||j.cambios||[];
    if(!Array.isArray(j) || !j.length) throw new Error('el archivo no trae reglas');
    REGLAS={a:REGLAS.a, b:f.name, ts:Date.now(),
            reglas:j.map(r=>({pid:r.pid, name:r.name, type:r.type, path:r.path,
                              a:r.a, value:(r.value!==undefined?r.value:r.b), on:true})),
            borrados:REGLAS.borrados};
    edPersistir(); edPintar(); irTab('edit');
  }catch(e){ alert('No pude leer esas reglas: '+e.message); }
  finally{ $('#ed-json-file').value=''; }
};
function edUsarJson(){
  try{
    const j=JSON.parse($('#ed-rules').value||'[]');
    if(!Array.isArray(j)) throw new Error('tiene que ser una lista [ ... ]');
    REGLAS={a:REGLAS.a, b:REGLAS.b, ts:REGLAS.ts,
            reglas:j.map(r=>({pid:r.pid, name:r.name, type:r.type, path:r.path,
                              a:r.a, value:(r.value!==undefined?r.value:r.b), on:true})),
            borrados:REGLAS.borrados};
    edPersistir(); edPintar();
    alert('Cargadas '+REGLAS.reglas.length+' regla(s) desde el JSON.');
  }catch(e){ alert('JSON inválido: '+e.message); }
}
function edResultado(){
  let h='';
  ED_RES.forEach((it,k)=>{
    const j=it.j;
    if(j.error){
      h+=`<div class="res"><b class="bad">${esc(it.file)}</b>
        <pre class="bad">${esc(j.error)}${(j.log&&j.log.length)?'\n'+esc(j.log.join('\n')):''}</pre></div>`;
      return;
    }
    h+=`<div class="res"><b class="ok">${esc(it.file)}</b> → <b>${esc(j.nombre)}</b> · ${j.size} bytes
      <button class="gh" style="margin:6px 0 0" onclick="edBajar(${k})">⬇ Descargar</button>
      <button class="gh" onclick="window.open('${j.informe_url}','_blank')">Ver informe</button>`;
    if(j.cambios && j.cambios.length){
      h+=`<details><summary>${j.cambios.length} cambio(s) aplicados</summary>
        <table><tr><th>Path ID</th><th>Campo</th><th>Antes</th><th>Después</th></tr>`;
      j.cambios.forEach(c=>h+=`<tr><td>${esc(c.pid)}</td><td>${esc(c.path)}</td>
        <td>${esc(c.a)}</td><td>${esc(c.b)}</td></tr>`);
      h+='</table></details>';
    }
    h+=`<details><summary>Diario (${j.log.length} líneas)</summary>
      <pre>${esc(j.log.join('\n'))}</pre></details></div>`;
  });
  $('#ed-out').innerHTML=h;
}
async function edBajar(k){
  const it=ED_RES[k]; if(!it||it.j.error) return;
  try{
    const r=await fetch(it.j.descarga+'?x='+Date.now(),{headers:headers()});
    if(!r.ok){ alert('el archivo ya no está disponible, vuelve a aplicar'); return; }
    const o=await saveBlob(r,it.j.nombre);
    alert('Descargado: '+o.name+' ('+o.size+' bytes)');
  }catch(e){ alert('fallo al descargar: '+e); }
}
$('#ed-go').onclick = async ()=>{
  const files=Array.from($('#ed-file').files||[]);
  if(!files.length) return alert('Elige el archivo (o archivos) donde aplicar los cambios');
  const rules=REGLAS.reglas.filter(r=>r.on!==false)
    .map(r=>({pid:r.pid, name:r.name, type:r.type, path:r.path, value:r.value}));
  const borrar=($('#ed-del').checked? REGLAS.borrados.filter(b=>b.on!==false).map(b=>b.pid):[]);
  if(!rules.length && !borrar.length)
    return alert('No hay reglas marcadas. Compara dos archivos en «Comparar» y vuelven aquí solas.');
  const btn=$('#ed-go'); busy(btn,true,'Aplicando…');
  ED_RES=[];
  $('#ed-out').innerHTML='<pre>Trabajando…</pre>';
  try{
    for(const f of files){
      const fd=new FormData();
      fd.append('target',f);
      fd.append('rules',JSON.stringify(rules));
      fd.append('match',$('#ed-match').value);
      fd.append('deletes',borrar.length?'1':'0');
      fd.append('borrar',JSON.stringify(borrar));
      fd.append('size',$('#ed-size').checked?'1':'0');
      const r=await fetch('/api/replicate',{method:'POST',body:hdrsForm(fd),headers:headers()});
      let j;
      try{ j=await r.json(); }catch(e){ j={error:'respuesta inesperada del servidor'}; }
      ED_RES.push({file:f.name, j});
    }
    edResultado();
    if(ED_RES.length===1 && !ED_RES[0].j.error){
      const j=ED_RES[0].j;
      const rr=await fetch(j.descarga+'?x='+Date.now(),{headers:headers()});
      if(rr.ok) await saveBlob(rr,j.nombre);
      else alert('Se aplicó, pero la descarga falló: usa el botón «Descargar».');
    }
  }catch(e){ $('#ed-out').innerHTML='<pre class="bad">'+esc(e)+'</pre>'; }
  finally{ busy(btn,false); }
};

// ---------- clave
$('#key-go').onclick = async ()=>{
  const v=$('#key-in').value.trim();
  const r=await fetch('/api/key',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({key:v})});
  const j=await r.json();
  $('#key-out').innerHTML = j.error? `<pre class="bad">${j.error}</pre>` :
    `<pre class="ok">Clave ${j.activa?'guardada':'borrada'}.</pre>`;
};
$('#key-find').onclick = async ()=>{
  const b=$('#key-b').files[0], m=$('#key-m').files[0];
  if(!b||!m) return alert('Elige el bundle cifrado y el global-metadata.dat');
  const fd=new FormData(); fd.append('bundle',b); fd.append('metadata',m);
  const btn=$('#key-find'); busy(btn,true,'Buscando…');
  try{
    const r=await fetch('/api/key/find',{method:'POST',body:hdrsForm(fd),headers:headers()});
    const j=await r.json();
    $('#key-out').innerHTML = j.error? `<pre class="bad">${j.error}</pre>` :
      `<pre class="ok">Clave encontrada: ${j.key}</pre>`;
  }catch(e){ $('#key-out').innerHTML='<pre class="bad">'+e+'</pre>'; }
  finally{ busy(btn,false); }
};

// ---------- arranque
edRestaurar();
edPintar();

// ---------- guía
fetch('/api/guide').then(r=>r.json()).then(j=>{
  let h='';
  j.guia.forEach(([t,l])=>{ h+=`<h3>${t}</h3><ul>`; l.forEach(x=>h+=`<li>${x}</li>`); h+='</ul>'; });
  $('#guia').innerHTML=h;
});
// ---------- avatares antena
const AN_KEY = 'bs_antena_reglas';
let anReglas = [];
let anFiles = [];        // File objects de la última tanda (para el dump por archivo)
function anCargarReglas(){
  try{ anReglas = JSON.parse(localStorage.getItem(AN_KEY)||'[]'); }catch(e){ anReglas = []; }
  if(!Array.isArray(anReglas)) anReglas = [];
  anPintarReglas();
}
function anGuardarReglas(){ try{ localStorage.setItem(AN_KEY, JSON.stringify(anReglas)); }catch(e){} }
function anPintarReglas(){
  const box = $('#an-reglas'); if(!box) return;
  if(!anReglas.length){
    box.innerHTML = '<p class="hint">Sin reglas: se usa el valor general para todos los archivos.</p>';
    return;
  }
  let h = '<table><tr><th>Patrón del nombre</th><th>Valor e33</th><th>Modo</th><th>Profundo</th><th></th></tr>';
  anReglas.forEach((r,i)=>{
    const pf = r.profundo===true?'si':(r.profundo===false?'no':'auto');
    h += `<tr><td><input data-i="${i}" data-k="patron" value="${esc(r.patron||'')}" placeholder="*keli*"></td>
      <td><input data-i="${i}" data-k="valor" value="${esc(r.valor===undefined||r.valor===null?'':r.valor)}" style="width:90px"></td>
      <td><select data-i="${i}" data-k="modo">
        <option value="antena"${(!r.modo||r.modo==='antena')?' selected':''}>antena</option>
        <option value="uno"${r.modo==='uno'?' selected':''}>todas las de 1</option>
        <option value="todas"${r.modo==='todas'?' selected':''}>forzar todas</option></select></td>
      <td><select data-i="${i}" data-k="profundo">
        <option value="auto"${pf==='auto'?' selected':''}>auto</option>
        <option value="si"${pf==='si'?' selected':''}>sí</option>
        <option value="no"${pf==='no'?' selected':''}>no</option></select></td>
      <td><button class="gh" style="margin:0" onclick="anBorrarRegla(${i})">✕</button></td></tr>`;
  });
  box.innerHTML = h + '</table>';
  box.querySelectorAll('input,select').forEach(el=>{
    el.onchange = ()=>{
      const i = +el.dataset.i, k = el.dataset.k, v = el.value;
      if(k==='profundo'){
        if(v==='auto') delete anReglas[i].profundo;
        else anReglas[i].profundo = (v==='si');
      } else {
        anReglas[i][k] = v;
      }
      anGuardarReglas();
    };
  });
}
function anAddRegla(){ anReglas.push({patron:'', valor:'20', modo:'antena'}); anGuardarReglas(); anPintarReglas(); }
function anBorrarRegla(i){ anReglas.splice(i,1); anGuardarReglas(); anPintarReglas(); }
function anVaciarReglas(){
  if(!confirm('¿Vaciar las reglas de antena guardadas en este navegador?')) return;
  anReglas = []; anGuardarReglas(); anPintarReglas();
}
function anProfundo(){ const c = $('#an-prof'); return !!(c && c.checked); }
function anPreset(v){ const i=$('#an-valor'); if(i) i.value = v; }
function anModo(ponerValor){
  const m = ($('#an-modo').value||'grande');
  const box = $('#an-huesos-box'); if(box) box.style.display = (m==='huesos')?'block':'none';
  const h = $('#an-modo-hint');
  if(h){
    if(m==='grande') h.textContent = 'Antena grande: toca la matriz 0 (el hueso del cuerpo) en hombre y mujer. El cuerpo queda igual de ancho; se estira hacia arriba. Valor normal 20.';
    else if(m==='mano') h.textContent = 'Antena de mano: toca la matriz 4 (el hueso del arma) y deja el hueso del arma como hueso falso de la antena. Sale fina desde el arma. Valor normal 20.';
    else if(m==='aspecto') h.textContent = 'Aspecto de personaje: toca TODAS las extraBindPoses de la ropa (falda, telas, huesos Cheat). Valor normal 100; los que corren fuerte usan 3000.';
    else if(m==='huesos') h.textContent = 'Toca solo los huesos que escribas abajo. Útil para probar: por ejemplo bone_Head solo.';
    else if(m==='uno') h.textContent = 'OJO: toca 46 + 40 matrices. El avatar entero se estira: es el bug del vídeo.';
    else h.textContent = 'OJO: fuerza todas las matrices del array. El avatar entero se estira.';
  }
  if(ponerValor){
    const i = $('#an-valor');
    if(i) i.value = (m==='aspecto') ? 100 : 20;
  }
}
function anHuesosSel(){ const i=$('#an-huesos'); return i ? i.value : ''; }
if($('#an-modo')){ $('#an-modo').onchange = ()=>anModo(true); anModo(false); }
function anPerfil(){
  return {por_defecto:{valor:$('#an-valor').value, modo:$('#an-modo').value},
          reglas: anReglas.filter(r=>(r.patron||'').trim())};
}
function anSel(){
  const fs = $('#an-files').files;
  if(!fs || !fs.length){ alert('Elige uno o varios archivos de avatar'); return null; }
  anFiles = [...fs];
  return anFiles;
}
anCargarReglas();

$('#an-scan').onclick = async ()=>{
  const fl = anSel(); if(!fl) return;
  const btn = $('#an-scan'); busy(btn,true,'Analizando…');
  const fd = new FormData(); fl.forEach(f=>fd.append('file', f));
  if(anProfundo()) fd.append('profundo','1');
  try{
    const r = await fetch('/api/antena/scan',{method:'POST',body:hdrsForm(fd),headers:headers()});
    const j = await r.json();
    if(j.error){ $('#an-out').innerHTML = `<pre class="bad">${esc(j.error)}</pre>`; return; }
    let h = `<div class="kv">${fmt('Archivos', j.totales.archivos)}
      ${fmt('Con matrices', j.totales.con_matrices)}
      ${fmt('Matrices en total', j.totales.matrices)}
      ${fmt('Con e33 = 1 (para aplicar)', j.totales.e33_1)}
      ${fmt('Ya tocadas', j.totales.e33_100 + j.totales.e33_otros)}
      ${fmt('Tandas profundas', j.totales.profundos||0)}</div>`;
    if(j.profundo) h += '<p class="hint">Escaneo profundo activado: las tandas marcadas «barrido» no vienen de un array con contador.</p>';
    h += '<table><tr><th>Archivo</th><th>Peso</th><th>Compresión</th><th>Objetos</th><th>Arrays</th><th>Matrices</th><th>e33=1</th><th>Estado</th><th></th></tr>';
    j.archivos.forEach((a,ix)=>{
      if(!a.ok){
        const d = a.diag||{};
        let extra = `<span class="bad">${esc(a.error)}</span>`;
        if(d.declarado!==undefined) extra += `<div class="hint">real ${d.real} · declarado ${d.declarado} · sobran ${d.sobran} · faltan ${d.faltan}</div>`;
        if(d.pista) extra += `<div class="hint">${esc(d.pista)}</div>`;
        h += `<tr class="off"><td>${esc(a.nombre)}</td><td colspan="8">${extra}</td></tr>`;
        return;
      }
      const t = a.totales, b = a.bundle;
      let estado;
      if(!t.matrices) estado = '<span class="bad">sin matrices (¿es un avatar?)</span>';
      else if(t.e33_1) estado = '<span class="ok">listo para aplicar</span>';
      else estado = '<span>ya modificado</span>';
      if(t.e33_1 && t.e33_otros) estado += ' <span class="hint">(mixto)</span>';
      h += `<tr><td>${esc(a.nombre)}</td><td>${Math.round(a.peso/1024)} KB</td>
        <td>${esc(b.compresion)}${b.cifrado?' · cifrado':''}</td>
        <td>${b.objetos}</td><td>${t.arrays}</td><td>${t.matrices}</td><td>${t.e33_1}</td>
        <td>${estado}</td>
        <td><button class="gh" style="margin:0" onclick="anDumpUno(${ix})">⬇ dump</button></td></tr>`;
      if(a.aviso) h += `<tr><td colspan="9" class="hint">${esc(a.aviso)}</td></tr>`;
    });
    h += '</table>';
    j.archivos.filter(a=>a.ok).forEach(a=>{
      const b = a.bundle;
      h += `<details><summary>${esc(a.nombre)} · cabecera y arrays</summary>
        <div class="kv">
          ${fmt('Unity', esc(b.unity))}${fmt('Formato', b.formato)}${fmt('Tabla', esc(b.tabla))}
          ${fmt('Tamaño', b.tamano + ' bytes')}${fmt('Declarado', b.declarado + ' bytes')}
          ${fmt('Relleno', b.relleno + ' bytes')}${fmt('Descomprimido', (b.archivos||'') + ' archivo(s)')}
        </div>`;
      if(!a.mallas || !a.mallas.length){
        h += '<p class="hint">Sin arrays de matrices reconocibles.</p></details>';
        return;
      }
      h += `<table><tr><th>Path ID</th><th>Malla</th><th>Matrices</th><th>Hueso de la antena (matriz 0)</th><th>Ya tocado</th><th>e33 (valores)</th></tr>`;
      a.mallas.forEach(m=>{
        const ha = m.hueso_antena||{};
        const toc = (m.tocado||[]).length
          ? m.tocado.slice(0,6).map(t=>`${t.name||('matriz '+t.i)} = ${t.v}`).join('<br>')
            + ((m.tocado.length>6)?`<br>… +${m.tocado.length-6}`:'')
          : '<span class="ok">limpio</span>';
        h += `<tr><td>${m.path_id}</td><td>${esc(m.archivo||'')}</td>
          <td>${m.matrices}</td>
          <td>${esc(ha.name||'?')}${ha.zona?` <span class="hint">· ${esc(ha.zona)}</span>`:''}</td>
          <td>${toc}</td><td>${m.e33_valores.join(', ')}</td></tr>`;
      });
      h += '</table></details>';
    });
    $('#an-out').innerHTML = h;
  }catch(e){ $('#an-out').innerHTML = '<pre class="bad">'+esc(e)+'</pre>'; }
  finally{ busy(btn,false); }
};

$('#an-dump').onclick = async ()=>{
  const fl = anSel(); if(!fl) return;
  const btn = $('#an-dump'); busy(btn,true,'Volcando…');
  const fd = new FormData(); fl.forEach(f=>fd.append('file', f));
  if(anProfundo()) fd.append('profundo','1');
  fd.append('perfil', JSON.stringify(anPerfil()));
  try{
    const r = await fetch('/api/antena/dump',{method:'POST',body:hdrsForm(fd),headers:headers()});
    const tipo = r.headers.get('Content-Type')||'';
    if(!r.ok || tipo.includes('application/json')){
      const j = await r.json().catch(()=>({}));
      $('#an-out').innerHTML = `<pre class="bad">${esc(j.error||'No se pudo volcar')}</pre>`;
      return;
    }
    const o = await saveBlob(r, 'dumps-antena.zip');
    $('#an-out').insertAdjacentHTML('afterbegin',
      `<pre class="ok">Dump descargado: ${esc(o.name)} (${o.size} bytes)</pre>`);
  }catch(e){ $('#an-out').innerHTML = '<pre class="bad">'+esc(e)+'</pre>'; }
  finally{ busy(btn,false); }
};

async function anDumpUno(ix){
  const f = anFiles[ix]; if(!f) return;
  const fd = new FormData(); fd.append('file', f);
  if(anProfundo()) fd.append('profundo','1');
  fd.append('perfil', JSON.stringify(anPerfil()));
  const r = await fetch('/api/antena/dump',{method:'POST',body:hdrsForm(fd),headers:headers()});
  const tipo = r.headers.get('Content-Type')||'';
  if(!r.ok || tipo.includes('application/json')){
    const j = await r.json().catch(()=>({}));
    return alert(j.error||'No se pudo volcar');
  }
  await saveBlob(r, 'dump.txt');
}

$('#an-go').onclick = async ()=>{
  const fl = anSel(); if(!fl) return;
  const v = $('#an-valor').value;
  if(v==='' || isNaN(parseFloat(v))) return alert('Pon un valor numérico de e33 (ej.: 100)');
  const btn = $('#an-go'); busy(btn,true,'Aplicando…');
  const fd = new FormData();
  fl.forEach(f=>fd.append('file', f));
  fd.append('valor', v);
  fd.append('modo', $('#an-modo').value);
  if($('#an-modo').value==='huesos') fd.append('huesos', anHuesosSel());
  if(anProfundo()) fd.append('profundo','1');
  fd.append('perfil', JSON.stringify(anPerfil()));
  try{
    const r = await fetch('/api/antena/apply',{method:'POST',body:hdrsForm(fd),headers:headers()});
    const tipo = r.headers.get('Content-Type')||'';
    if(!r.ok || tipo.includes('application/json')){
      const j = await r.json().catch(()=>({}));
      $('#an-res').innerHTML = `<pre class="bad">${esc(j.error||'No se pudo aplicar')}\n\n${esc((j.log||[]).join('\n'))}</pre>`;
      return;
    }
    const o = await saveBlob(r, 'avatares-antena.zip');
    let h = `<pre class="ok">Listo: ${esc(o.name)} (${o.size} bytes)\n`+esc((o.log||[]).join('\n'))+'</pre>';
    h += `<p class="hint">Mete cada archivo en la carpeta del juego y guarda copia del original.
      El nombre no cambia: si el bundle se llama distinto al que espera tu build, no se carga.</p>`;
    $('#an-res').innerHTML = h;
  }catch(e){ $('#an-res').innerHTML = '<pre class="bad">'+esc(e)+'</pre>'; }
  finally{ busy(btn,false); }
};

// ---------- colores / hologramas
let coData = null;
function coFilas(){
  return [...document.querySelectorAll('#co-tabla tr[data-i]')];
}
function coPintarPaleta(pal){
  const box = $('#co-paleta'); if(!box) return;
  const nombres = {rojo:'Rojo',sangre:'Sangre',naranja:'Naranja',dorado:'Dorado',amarillo:'Amarillo',
    lima:'Lima',verde:'Verde',cyan:'Cyan',celeste:'Celeste',azul:'Azul',violeta:'Violeta',
    morado:'Morado',rosa:'Rosa',blanco:'Blanco',hielo:'Hielo',negro:'Negro'};
  box.innerHTML = Object.keys(pal||{}).map(k=>
    `<button class="gh" style="margin:0;display:flex;align-items:center;gap:6px" onclick="coAplicarPaleta('${pal[k]}')">
      <span style="display:inline-block;width:16px;height:16px;border-radius:4px;background:${pal[k]};border:1px solid #0004"></span>
      ${nombres[k]||k}</button>`).join('');
}
function coAplicarPaleta(hex){
  const q = ($('#co-filtro')?.value||'').toLowerCase().trim();
  let n = 0;
  coFilas().forEach(tr=>{
    if(q && !(tr.dataset.txt||'').includes(q)) return;
    const chk = tr.querySelector('input[type=checkbox]');
    if(chk && !chk.checked) return;
    const col = tr.querySelector('input[type=color]');
    if(col){ col.value = hex; n++; }
    const val = tr.querySelector('.co-hex');
    if(val) val.textContent = hex;
  });
  if(!n) alert('No hay colores marcados que pintar. Marca las casillas primero.');
}

$('#co-scan').onclick = async ()=>{
  const f = $('#co-file').files[0];
  if(!f) return alert('Elige el bundle');
  const btn = $('#co-scan'); busy(btn,true,'Buscando colores…');
  const fd = new FormData(); fd.append('file', f);
  try{
    const r = await fetch('/api/colores/scan',{method:'POST',body:hdrsForm(fd),headers:headers()});
    const j = await r.json();
    if(j.error){ $('#co-out').innerHTML = `<pre class="bad">${esc(j.error)}</pre>`; return; }
    coData = j;
    if(!j.colores.length){
      $('#co-out').innerHTML = `<pre class="bad">Este bundle no trae colores editables (materiales ni partículas). Suele pasar con los assetindexer de avatar.</pre>`;
      $('#co-go').style.display='none';
      return;
    }
    let h = `<div class="kv">${fmt('Colores encontrados', j.colores.length)}
      ${fmt('Materiales', j.materiales)}${fmt('Partículas', j.particulas)}
      ${fmt('Objetos', j.objetos)}</div>
      <div style="display:flex;gap:8px;align-items:center;margin:8px 0">
        <input id="co-filtro" placeholder="filtrar por nombre: gloo, bala, VFX_IceWall…" style="flex:1">
        <button class="gh" style="margin:0" onclick="coFilas().forEach(t=>{const c=t.querySelector('input[type=checkbox]');if(c)c.checked=true;})">Marcar todos</button>
        <button class="gh" style="margin:0" onclick="coFilas().forEach(t=>{const c=t.querySelector('input[type=checkbox]');if(c)c.checked=false;})">Desmarcar</button>
      </div>
      <table id="co-tabla"><tr><th>✓</th><th>Color</th><th>Dónde</th><th>Qué</th><th>Tipo</th></tr>`;
    j.colores.forEach((c,i)=>{
      const et = (c.etiqueta||'').replace(/</g,'&lt;');
      h += `<tr data-i="${i}" data-txt="${(et).toLowerCase()}">
        <td><input type="checkbox" ${i<3?'checked':''}></td>
        <td><input type="color" value="${c.hex}" data-i="${i}"> <span class="co-hex">${c.hex}</span></td>
        <td>${esc(c.nombre||'')}</td><td>${esc(c.campo||'')}</td><td>${esc(c.tipo)}</td></tr>`;
    });
    h += '</table><p class="hint">Marca solo lo que quieras cambiar. Si pintas todo, el efecto entero cambia de color.</p>';
    $('#co-out').innerHTML = h;
    coPintarPaleta(j.paleta||{});
    $('#co-paleta-box').style.display='block';
    $('#co-go').style.display='inline-block';
    $('#co-filtro').oninput = ()=>{};
    coFilas().forEach(tr=>{
      const col = tr.querySelector('input[type=color]');
      if(col) col.oninput = ()=>{ tr.querySelector('.co-hex').textContent = col.value; };
    });
  }catch(e){ $('#co-out').innerHTML = '<pre class="bad">'+esc(e)+'</pre>'; }
  finally{ busy(btn,false); }
};

$('#co-go').onclick = async ()=>{
  const f = $('#co-file').files[0];
  if(!f || !coData) return alert('Primero busca los colores');
  const cambios = [];
  coFilas().forEach(tr=>{
    const chk = tr.querySelector('input[type=checkbox]');
    if(!chk || !chk.checked) return;
    const col = tr.querySelector('input[type=color]');
    const i = +tr.dataset.i;
    const c = coData.colores[i];
    if(!c || !col) return;
    if(col.value.toUpperCase() === (c.hex||'').toUpperCase()) return;
    cambios.push({pid:c.pid, tipo:c.tipo, campo:c.campo, hex:col.value});
  });
  if(!cambios.length) return alert('No cambiaste ningún color respecto al original');
  const btn = $('#co-go'); busy(btn,true,'Aplicando…');
  const fd = new FormData(); fd.append('file', f);
  fd.append('cambios', JSON.stringify(cambios));
  try{
    const r = await fetch('/api/colores/apply',{method:'POST',body:hdrsForm(fd),headers:headers()});
    const tipo = r.headers.get('Content-Type')||'';
    if(!r.ok || tipo.includes('application/json')){
      const j = await r.json().catch(()=>({}));
      $('#co-res').innerHTML = `<pre class="bad">${esc(j.error||'No se pudo aplicar')}</pre>`;
      return;
    }
    const o = await saveBlob(r, f.name);
    $('#co-res').innerHTML = `<pre class="ok">Listo: ${esc(o.name)} (${o.size} bytes)
${cambios.length} color(es) cambiados</pre>
      <p class="hint">Guarda el original antes de sustituirlo en el juego.</p>`;
  }catch(e){ $('#co-res').innerHTML = '<pre class="bad">'+esc(e)+'</pre>'; }
  finally{ busy(btn,false); }
};

// ==================== PAREDES GLOO TRASPASABLES ====================
function prFiles(){
  const fs = $('#pr-files').files;
  if(!fs || !fs.length){ alert('Elige la pared: optionalab_weapon_…'); return null; }
  return [...fs];
}
$('#pr-eye').onclick = async ()=>{
  const fl = prFiles(); if(!fl) return;
  const btn = $('#pr-eye'); busy(btn,true,'Revisando…');
  const fd = new FormData(); fl.forEach(f=>fd.append('file', f));
  try{
    const r = await fetch('/api/walls/scan',{method:'POST',body:hdrsForm(fd),headers:headers()});
    const j = await leerJson(r);
    if(j.error){ $('#pr-out').innerHTML = `<pre class="bad">${esc(j.error)}</pre>`; return; }
    let h = '<table><tr><th>Archivo</th><th>Peso</th><th>Objetos</th><th>Colisionadores</th>' +
            '<th>Encendidos</th><th>Script IceWall</th><th>Estado</th></tr>';
    j.archivos.forEach(a=>{
      if(!a.ok){
        h += `<tr class="off"><td>${esc(a.nombre)}</td><td colspan="6"><span class="bad">${esc(a.motivo)}</span></td></tr>`;
        return;
      }
      const est = a.encendidos
        ? '<span class="bad">choca (hay que pasarla)</span>'
        : '<span class="ok">ya es traspasable</span>';
      h += `<tr><td>${esc(a.nombre)}</td><td>${Math.round(a.peso/1024)} KB</td>
        <td>${a.objetos}</td><td>${a.colisionadores}</td><td>${a.encendidos}</td>
        <td>${a.parche.length ? 'sí ('+esc(a.parche.join(', '))+')' : 'no está'}</td>
        <td>${est}</td></tr>`;
    });
    h += '</table>';
    $('#pr-out').innerHTML = h;
  }catch(e){ $('#pr-out').innerHTML = '<pre class="bad">'+esc(e)+'</pre>'; }
  finally{ busy(btn,false); }
};

$('#pr-go').onclick = async ()=>{
  const fl = prFiles(); if(!fl) return;
  const btn = $('#pr-go'); busy(btn,true,'Aplicando…');
  const fd = new FormData(); fl.forEach(f=>fd.append('file', f));
  if($('#pr-extra').checked) fd.append('extra','1');
  try{
    const r = await fetch('/api/walls/apply',{method:'POST',body:hdrsForm(fd),headers:headers()});
    const tipo = r.headers.get('Content-Type')||'';
    if(!r.ok || tipo.includes('application/json')){
      const j = await r.json().catch(()=>({}));
      $('#pr-out').innerHTML = `<pre class="bad">${esc(j.error||'No se pudo preparar la pared')}</pre>`;
      return;
    }
    const det = JSON.parse(r.headers.get('X-Detalle')||'[]');
    const o = await saveBlob(r, 'pared-traspasable.bundle');
    let h = `<pre class="ok">Listo: ${esc(o.name)} (${o.size} bytes)</pre>`;
    h += '<table><tr><th>Archivo</th><th>Encendidos antes</th><th>Encendidos ahora</th>' +
         '<th>IceWall</th><th>Objetos</th><th>Comprobación</th></tr>';
    det.forEach(d=>{
      if(!d.ok){
        h += `<tr class="off"><td>${esc(d.nombre)}</td><td colspan="5"><span class="bad">${esc(d.motivo)}</span></td></tr>`;
        return;
      }
      h += `<tr><td>${esc(d.nombre)}</td><td>${d.antes.encendidos}</td><td>${d.despues.encendidos}</td>
        <td>${d.antes.parche.length ? (d.despues.parche.length ? '<span class="bad">sigue dentro</span>' : '<span class="ok">quitado</span>') : '<span class="hint">no estaba</span>'}</td>
        <td>${d.despues.objetos}</td>
        <td>${d.aviso ? '<span class="bad">'+esc(d.aviso)+'</span>' : '<span class="ok">abre bien</span>'}</td></tr>`;
    });
    h += '</table>';
    h += '<p class="hint">Mete el archivo en la carpeta del juego con el mismo nombre. Ten siempre ' +
         'copia del original antes de reemplazar.</p>';
    $('#pr-out').innerHTML = h;
  }catch(e){ $('#pr-out').innerHTML = '<pre class="bad">'+esc(e)+'</pre>'; }
  finally{ busy(btn,false); }
};

// ============================ HOLOGRAMAS ============================
const HO = {id:'', mats:[], props:[], nombre:'', sel:new Set(), recetas:[], shaders:false};
const PALETA = [
  ['#D91A1A','Rojo intenso'],['#FF4040','Rojo neón'],['#B3004D','Rojo carmesí'],['#E65926','Rojo fuego'],
  ['#004D99','Azul profundo'],['#008CE6','Azul cielo'],['#00B3FF','Azul eléctrico'],['#2673D9','Azul brillante'],
  ['#4099D9','Celeste'],['#1AB3CC','Cian suave'],['#00D9F2','Cian eléctrico'],['#0099BF','Turquesa'],
  ['#0D5919','Verde oscuro'],['#008C40','Verde selva'],['#33BF4D','Verde vivo'],['#59F259','Verde neón'],
  ['#8CCC1A','Verde lima'],['#F2D926','Amarillo fuerte'],['#FFBF1A','Dorado'],['#FFE666','Amarillo eléctrico'],
  ['#E6661A','Naranja fuego'],['#FF8C33','Naranja'],['#D94D00','Naranja intenso'],
  ['#661A8C','Morado oscuro'],['#8C00CC','Morado fuerte'],['#C73BFA','Violeta neón'],['#9959D9','Púrpura'],
  ['#F23380','Rosa intenso'],['#FF66B3','Rosa neón'],['#D92673','Rosa oscuro'],
  ['#00F2F2','Cian rayo'],['#59FF59','Verde plasma'],['#FF5900','Naranja rayo'],['#CC00FF','Morado eléctrico'],
  ['#FFFFFF','Blanco'],['#C7B18C','Blanco crema']
];
$('#ho-paleta').innerHTML = PALETA.map(([hx,nm],i)=>
  `<span class="sw" data-i="${i}" title="${esc(nm)} ${hx}" style="background:${hx}"></span>`).join('');
$('#ho-paleta').addEventListener('click', ev=>{
  const s = ev.target.closest('.sw'); if(!s) return;
  document.querySelectorAll('#ho-paleta .sw').forEach(x=>x.classList.toggle('on', x===s));
  $('#ho-hex').value = PALETA[+s.dataset.i][0];
});

$('#ho-color').onchange = ()=>{ $('#ho-colorbox').style.display = $('#ho-color').checked ? '' : 'none'; };

$('#ho-codigo').onchange = ()=>{
  const o = $('#ho-codigo').selectedOptions[0];
  if(!o) return;
  const r = HO.recetas.find(x=>x.id===o.value) || {};
  let txt = (r.para||'');
  $('#ho-codinfo').textContent = txt;
  let det = `<div><b>Shader:</b> <code>${esc(r.shader||'')}</code></div>`;
  det += `<div><b>Path ID que se va a escribir:</b> <code>${esc(r.pid_local||r.codigo||'')}</code>` +
         (HO.shaders ? (r.en_tu_build ? ' <span class="ok">(existe en tu shaders.*)</span>'
                                      : ' <span class="bad">(no está en tu shaders.*)</span>') : '') + '</div>';
  if(r.queue) det += `<div><b>Cola de dibujo:</b> ${r.queue} (transparente)</div>`;
  const fl = Object.entries(r.blend||{});
  if(fl.length) det += `<div><b>Mezcla / ajustes:</b> ` + fl.map(([k,v])=>`<code>${esc(k)}=${v}</code>`).join(' ') + '</div>';
  det += `<div><b>Color:</b> se escribe en las propiedades de color de la receta (si el shader las tiene).</div>`;
  $('#ho-detalle').innerHTML = det;
};

$('#ho-custom').addEventListener('input', ()=>{
  const v = ($('#ho-custom').value||'').trim().replace(/\s/g,'');
  if(!v) return;
  const neg = v.startsWith('-');
  const cuerpo = (neg ? v.slice(1) : v);
  const hit = (HO.cods||[]).some(c=>{
    const cn = c.startsWith('-');
    return cn===neg && (c.replace('-','')===cuerpo || c.replace('-','').startsWith(cuerpo));
  });
  $('#ho-codinfo').textContent = hit
    ? 'Código de la lista: vale.'
    : 'Código nuevo: se usará tal cual (solo funciona si ese shader existe en el shaders.* de tu juego).';
});

$('#ho-scan').onclick = async ()=>{
  const f = $('#ho-file').files[0];
  if(!f) return alert('Elige el bundle (arma, ropa o pared)');
  const btn = $('#ho-scan'); busy(btn,true,'Analizando…');
  const fd = new FormData(); fd.append('file', f);
  const fsx = $('#ho-shaders') && $('#ho-shaders').files[0];
  if(fsx) fd.append('shaders', fsx);
  try{
    const r = await fetch('/api/holo/scan',{method:'POST',body:hdrsForm(fd),headers:headers()});
    const j = await leerJson(r);
    if(j.error){ $('#ho-out').innerHTML = `<pre class="bad">${esc(j.error)}</pre>`; return; }
    HO.id = j.id; HO.mats = j.materiales; HO.props = j.propiedades_color;
    HO.nombre = j.nombre; HO.sel = new Set();
    HO.recetas = j.recetas || []; HO.shaders = !!j.resuelto_por_nombre;
    if($('#ho-shaders-info')){
      if(j.resuelto_por_nombre){
        $('#ho-shaders-info').innerHTML = '<b>Shaders de tu build leídos.</b> Los códigos se ' +
          'traducen por nombre, así que también valen para iOS.';
      } else if(j.aviso_shaders){
        $('#ho-shaders-info').innerHTML = '<span class="bad">' + esc(j.aviso_shaders) + '</span>';
      } else {
        $('#ho-shaders-info').textContent = '';
      }
    }

    let sel = '';
    const grupos = [['holo','Hologramas de verdad'],['pared','Paredes'],
                    ['otro','Otros efectos'],['legacy','Códigos viejos (no hacen holo)']];
    grupos.forEach(([g,tit])=>{
      const cs = (HO.recetas||[]).filter(c=>c.grupo===g);
      if(!cs.length) return;
      sel += `<optgroup label="${tit}">`;
      cs.forEach(c=>{
        const aviso = HO.shaders ? (c.en_tu_build ? '' : ' — no está en tu build') : '';
        sel += `<option value="${c.id}">${esc(c.etiqueta)}${aviso}</option>`;
      });
      sel += '</optgroup>';
    });
    $('#ho-codigo').innerHTML = sel;
    $('#ho-codigo').onchange();


    hoTabla();
    $('#ho-work').style.display = '';
    $('#ho-out').innerHTML = `<pre class="ok">${esc(j.nombre)}: ${j.materiales.length} materiales · ` +
      `${Math.round(j.peso/1024)} KB · ${j.objetos} objetos</pre>` +
      (j.resuelto_por_nombre
        ? `<p class="hint">Shaders de tu build leídos: <b>${j.total_shaders}</b>. Las recetas se traducen ` +
          `por nombre, así que el Path ID es el de tu versión.</p>`
        : `<p class="hint"><b>Sin el <code>shaders.*</code></b> se usan los Path ID de la tabla de siempre: ` +
          `si el efecto no se ve, es lo primero que hay que subir.</p>`) +
      `<p class="hint">Abajo eliges la receta y marcas los materiales. La columna <b>Dónde se ve</b> ` +
      `te dice en qué objeto del juego está cada material.</p>`;
  }catch(e){ $('#ho-out').innerHTML = '<pre class="bad">'+esc(e)+'</pre>'; }
  finally{ busy(btn,false); }
};

function hoFiltro(){ return ($('#ho-filtro').value||'').trim().toLowerCase(); }
function hoVisibles(){
  const q = hoFiltro();
  return HO.mats.filter(m=>!q || m.nombre.toLowerCase().includes(q));
}
function hoTabla(){
  const lista = hoVisibles();
  let h = '<table><thead><tr><th></th><th>Material</th><th>Shader actual</th><th>Dónde se ve</th>' +
          '<th>Path ID</th></tr></thead><tbody>';
  lista.forEach(m=>{
    const holo = m.holo ? ` <span class="pill holo">${esc(m.holo)}</span>` : '';
    const on = HO.sel.has(m.pid) ? ' checked' : '';
    h += `<tr><td><input type="checkbox" class="ho-chk" value="${m.pid}"${on}></td>
      <td>${esc(m.nombre)}${holo}</td>
      <td>${esc(m.shader_nombre||'(interno)')}<div class="hint">${m.shader_pid}${m.shader_file?' · file '+m.shader_file:''}</div></td>
      <td>${(m.donde&&m.donde.length)? esc(m.donde.join(', ')) : (m.usado_por? m.usado_por+' renderer(s)' : '—')}</td><td class="hint">${m.pid}</td></tr>`;
  });
  if(!lista.length) h += '<tr><td colspan="5" class="hint">Ningún material coincide con el filtro.</td></tr>';
  h += '</tbody></table>';
  $('#ho-tabla').innerHTML = h;
  hoCuenta();
}
function hoCuenta(){
  const n = HO.sel.size;
  $('#ho-cuenta').textContent = n ? `${n} material(es) marcados` : 'Ningún material marcado';
}
$('#ho-tabla').addEventListener('change', ev=>{
  if(!ev.target.classList.contains('ho-chk')) return;
  if(ev.target.checked) HO.sel.add(ev.target.value); else HO.sel.delete(ev.target.value);
  hoCuenta();
});
$('#ho-filtro').addEventListener('input', hoTabla);

function hoMarcar(modo){
  if(modo===0){ HO.sel.clear(); hoTabla(); return; }
  if(modo===1) hoVisibles().forEach(m=>HO.sel.add(m.pid));
  else HO.mats.filter(m=>m.usado_por>0).forEach(m=>HO.sel.add(m.pid));
  hoTabla();
}

$('#ho-go').onclick = async ()=>{
  if(!HO.id) return alert('Primero analiza el bundle');
  const pids = [...HO.sel];
  if(!pids.length) return alert('Marca al menos un material');
  const custom = ($('#ho-custom').value||'').trim();
  const receta = custom ? '' : $('#ho-codigo').value;
  const codigo = custom || '';
  let color = '';
  if($('#ho-color').checked){
    const alfa = Math.max(0, Math.min(1, parseFloat($('#ho-alfa').value||'1')));
    const hex = ($('#ho-hex').value||'#00e5ff').replace('#','');
    color = hex + Math.round(alfa*255).toString(16).padStart(2,'0');
  }
  const btn = $('#ho-go'); busy(btn,true,'Aplicando…');
  const fd = new FormData();
  fd.append('id', HO.id);
  fd.append('pids', JSON.stringify(pids));
  if(codigo) fd.append('codigo', codigo);
  if(receta) fd.append('receta', receta);
  if(color){ fd.append('color', color); }
  try{
    const r = await fetch('/api/holo/apply',{method:'POST',body:hdrsForm(fd),headers:headers()});
    const j = await leerJson(r);
    if(j.error){ $('#ho-res').innerHTML = `<pre class="bad">${esc(j.error)}</pre>`; return; }
    const dr = await fetch(j.descarga,{headers:headers()});
    if(!dr.ok){ $('#ho-res').innerHTML = '<pre class="bad">No se pudo descargar el resultado</pre>'; return; }
    const o = await saveBlob(dr, HO.nombre || 'bundle-mod.bundle');
    const v = j.verificacion||{};
    let h = `<pre class="ok">Listo: ${esc(o.name)} (${o.size} bytes)\n` +
      `materiales cambiados: ${j.cambios}${j.fallidos? ' · con fallo: '+j.fallidos : ''}\n` +
      `comprobado al reabrir: ${v.con_shader||0}/${v.materiales||0} con el shader nuevo\n` +
      `shader escrito: ${esc(j.shader||'')}` +
      (v.en_tu_build===false ? '  (OJO: ese Path ID no está en el shaders.* que subiste)' : '') +
      (color ? `\ncolor puesto en ${v.color_aplicado||0} material(es)` : '') + '</pre>';
    if(j.props && j.props.length){
      h += `<p class="hint">Propiedades escritas: ` + j.props.map(p=>`<code>${esc(p)}</code>`).join(' ') + `</p>`;
    }
    if(color && v.color_aplicado===0){
      h += `<p class="hint">El color no se pudo comprobar: ese material no declara las propiedades ` +
           `de color de la receta.</p>`;
    }
    h += `<p class="hint">Si el efecto no se ve en el juego: 1) mete el archivo con su nombre exacto, ` +
         `2) prueba la receta <b>Holo cristal</b>, 3) mándame el .zip y lo miro con tus archivos.</p>`;
    h += '<p class="hint">El archivo sale con el nombre original: reemplaza el del juego y ten copia ' +
         'del original. Si el efecto no se ve, prueba otro código (A/B).</p>';
    $('#ho-res').innerHTML = h;
  }catch(e){ $('#ho-res').innerHTML = '<pre class="bad">'+esc(e)+'</pre>'; }
  finally{ busy(btn,false); }
};

// ============================ CÓDIGOS / TRAS UPDATE ============================
const COD = {id:'', filas:[]};
$('#cod-map').onclick = async ()=>{
  const fv = $('#cod-viejo').files[0], fn = $('#cod-nuevo').files[0];
  if(!fv || !fn) return alert('Faltan los dos shaders.* (el viejo y el nuevo)');
  const btn = $('#cod-map'); busy(btn,true,'Comparando…');
  const fd = new FormData(); fd.append('viejo', fv); fd.append('nuevo', fn);
  try{
    const r = await fetch('/api/codigos/map',{method:'POST',body:hdrsForm(fd),headers:headers()});
    const j = await leerJson(r);
    if(j.error){ $('#cod-out').innerHTML = `<pre class="bad">${esc(j.error)}</pre>`; return; }
    COD.id = j.id; COD.filas = j.filas;
    const s2 = j.resumen||{};
    let h = `<pre class="ok">${esc(j.viejo)} (${s2.shaders_viejos} shaders)\n` +
      `vs ${esc(j.nuevo)} (${s2.shaders_nuevos} shaders)\n` +
      `cambian de Path ID: ${s2.cambian} · iguales: ${s2.iguales} · ` +
      `desaparecen: ${s2.borrados} · nuevos: ${s2.nuevos}</pre>`;
    h += `<div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:6px">
      <a class="gh" style="margin:0" href="${j.descargas.txt}" target="_blank">⬇ mapa .txt</a>
      <a class="gh" style="margin:0" href="${j.descargas.json}" target="_blank">⬇ mapa .json</a></div>`;
    const cambian = j.filas.filter(f=>f.estado!=='igual').slice(0,60);
    h += '<div class="mats" style="max-height:320px;overflow:auto;margin-top:10px"><table><thead><tr>' +
         '<th>Shader</th><th>Path ID viejo</th><th>Path ID nuevo</th><th>Estado</th></tr></thead><tbody>';
    (cambian.length?cambian:j.filas.slice(0,20)).forEach(f=>{
      h += `<tr><td>${esc(f.shader)}${f.variante>1?` <span class="hint">#${f.variante}</span>`:''}</td>` +
           `<td class="hint">${esc(f.viejo||'—')}</td><td class="hint">${esc(f.nuevo||'—')}</td>` +
           `<td>${esc(f.estado)}</td></tr>`;
    });
    if(!cambian.length) h += '<tr><td colspan="4" class="hint">Todos los Path ID son iguales: ' +
      'esta actualización no tocó los shaders.</td></tr>';
    h += '</tbody></table></div>';
    $('#cod-out').innerHTML = h;
    $('#cod-work').style.display = '';
  }catch(e){ $('#cod-out').innerHTML = '<pre class="bad">'+esc(e)+'</pre>'; }
  finally{ busy(btn,false); }
};

$('#cod-go').onclick = async ()=>{
  if(!COD.id) return alert('Primero saca el mapa con los dos shaders.*');
  const f = $('#cod-mod').files[0];
  if(!f) return alert('Elige el mod a actualizar');
  const btn = $('#cod-go'); busy(btn,true,'Actualizando…');
  const fd = new FormData(); fd.append('id', COD.id); fd.append('mod', f);
  try{
    const r = await fetch('/api/codigos/apply',{method:'POST',body:hdrsForm(fd),headers:headers()});
    const j = await leerJson(r);
    if(j.error){ $('#cod-res').innerHTML = `<pre class="bad">${esc(j.error)}</pre>`; return; }
    const dr = await fetch(j.descarga,{headers:headers()});
    const o = await saveBlob(dr, j.nombre || 'mod.bundle');
    const rv = j.revision||{};
    let h = `<pre class="ok">Listo: ${esc(o.name)} (${o.size} bytes)\n` +
      `materiales con código nuevo: ${j.cambios}\n` +
      `materiales del mod: ${rv.materiales||0} · sin shader en la versión nueva: ${rv.sin_shader||0}</pre>`;
    if(rv.sin_shader){
      h += `<p class="hint">Estos materiales usan shaders que ya no existen en la versión nueva ` +
           `(no se pueden arreglar solos): ` + (rv.ejemplos||[]).map(esc).join(', ') + `</p>`;
    }
    if(j.materiales_sin_shader && j.materiales_sin_shader.length){
      h += `<p class="hint">Materiales que apuntaban a un shader borrado: ` +
           j.materiales_sin_shader.map(x=>esc(x.material+' → '+x.shader)).join(' · ') + `</p>`;
    }
    $('#cod-res').innerHTML = h;
  }catch(e){ $('#cod-res').innerHTML = '<pre class="bad">'+esc(e)+'</pre>'; }
  finally{ busy(btn,false); }
};


// ============================ MODO FÁCIL ============================
const FA = {zona:'cabeza'};
$('#fa-escala').oninput = ()=>{ $('#fa-escala-v').textContent = (+$('#fa-escala').value).toFixed(2); };
$('#fa-scan').onclick = async ()=>{
  const f = $('#fa-file').files[0]; if(!f) return alert('Elige un archivo');
  const btn=$('#fa-scan'); busy(btn,true,'Analizando…');
  try{
    const fd = hdrsForm(new FormData()); fd.append('file', f);
    const r = await fetch('/api/facil/scan',{method:'POST',body:fd,headers:headers()});
    const j = await r.json();
    if(!r.ok || j.error){ $('#fa-out').innerHTML = `<pre class="bad">${esc(j.error||'No se pudo')}</pre>`; return; }
    let h = `<div class="res"><b>${esc(j.nombre)}</b> · ${j.bytes} bytes · ${esc(j.unity||'')}</div>`;
    if(j.frases && j.frases.length){
      h += '<ul class="guia">' + j.frases.map(x=>`<li>${esc(x)}</li>`).join('') + '</ul>';
    }
    if(j.tocados && j.tocados.length){
      h += '<table><tr><th>Hueso</th><th>Zona</th><th>Escala</th><th>e33</th></tr>';
      j.tocados.forEach(t=>{
        h += `<tr><td>${esc(t.hueso||('matriz '+t.i))}</td><td>${esc(t.zona||'—')}</td>
          <td>${(t.escala||[]).map(x=>x.toFixed(2)).join(' / ')}</td><td>${t.e33}</td></tr>`;
      });
      h += '</table>';
    }
    if(j.antenas && j.antenas.length){
      h += '<p class="hint">Antenas / huesos falsos: ' +
        j.antenas.map(a=>esc((a.hueso||('matriz '+a.i))+' e33='+a.e33)).join(' · ') + '</p>';
    }
    $('#fa-out').innerHTML = h;
    $('#fa-form').style.display = j.es_avatar ? 'block' : 'none';
    if(!j.es_avatar){
      $('#fa-out').innerHTML += '<p class="hint">Este archivo no es un avatar: para armas o paredes ' +
        'usa las pestañas de hologramas o paredes.</p>';
    }
  }catch(e){ $('#fa-out').innerHTML = `<pre class="bad">${esc(e)}</pre>`; }
  finally{ busy(btn,false); }
};

$('#fa-go').onclick = async ()=>{
  const f = $('#fa-file').files[0]; if(!f) return alert('Elige un archivo');
  const btn=$('#fa-go'); busy(btn,true,'Aplicando…');
  try{
    const fd = hdrsForm(new FormData());
    fd.append('file', f);
    fd.append('zona', $('#fa-zona').value);
    fd.append('escala', $('#fa-escala').value);
    fd.append('mover_x', $('#fa-mx').value || '0');
    fd.append('mover_y', $('#fa-my').value || '0');
    fd.append('e33', $('#fa-e33').value || '0');
    if($('#fa-quitar').checked) fd.append('quitar','1');
    if($('#fa-igualar').checked) fd.append('igualar','1');
    const r = await fetch('/api/facil/apply',{method:'POST',body:fd,headers:headers()});
    const tipo = r.headers.get('Content-Type')||'';
    if(!r.ok || tipo.includes('application/json')){
      const j = await r.json().catch(()=>({}));
      $('#fa-res').innerHTML = `<pre class="bad">${esc(j.error||'No se pudo aplicar')}</pre>`;
      return;
    }
    const det = JSON.parse(r.headers.get('X-Detalle')||'{}');
    const o = await saveBlob(r, 'mod-listo.bundle');
    let h = `<pre class="ok">Listo: ${esc(o.name)} · ${o.size} bytes (antes ${det.bytes_antes||0})</pre>`;
    if(det.cambios && det.cambios.length){
      h += '<table><tr><th>Hueso</th><th>Zona</th><th>Antes</th><th>Ahora</th></tr>';
      det.cambios.forEach(c=>{
        h += `<tr><td>${esc(c.hueso)}</td><td>${esc(c.zona||'')}</td>
          <td>${(c.antes.escala||[]).map(x=>x.toFixed(2)).join('/')} · e33 ${c.antes.e33}</td>
          <td>${(c.despues.escala||[]).map(x=>x.toFixed(2)).join('/')} · e33 ${c.despues.e33}</td></tr>`;
      });
      h += '</table>';
    }
    if(det.verificacion){
      h += `<p class="hint">Comprobado al reabrir: ${det.verificacion.cumple?'<span class="ok">el cambio está dentro</span>':'<span class="bad">no lo veo al reabrir</span>'} ·
        ${esc((det.verificacion.frases||[]).join(' '))}</p>`;
    }
    h += '<p class="hint">Renombra el archivo al nombre original antes de meterlo al juego.</p>';
    $('#fa-res').innerHTML = h;
  }catch(e){ $('#fa-res').innerHTML = `<pre class="bad">${esc(e)}</pre>`; }
  finally{ busy(btn,false); }
};

// ============================ HOLO SHADER DUMP ============================
$('#ds-scan').onclick = async ()=>{
  const f = $('#ds-file').files[0]; if(!f) return alert('Elige el dump (.txt)');
  const btn=$('#ds-scan'); busy(btn,true,'Leyendo…');
  try{
    const fd = hdrsForm(new FormData()); fd.append('file', f);
    const r = await fetch('/api/dumpsh/scan',{method:'POST',body:fd,headers:headers()});
    const j = await r.json();
    if(!r.ok || j.error){ $('#ds-out').innerHTML = `<pre class="bad">${esc(j.error||'No se pudo')}</pre>`; return; }
    let h = `<div class="res"><b>${esc(j.nombre)}</b> · ${j.lineas} líneas ·
      detectado: <b>${j.tipo === 'arma' ? 'dump de ARMA' : j.tipo === 'pared' ? 'dump de PARED' : 'no lo reconozco'}</b></div>`;
    const props = j.propiedades.filter(p=>['_MaskColor','_DimColor','_MainColor'].includes(p.nombre));
    if(props.length){
      h += '<p class="hint">Colores que trae ahora: ' + props.map(p=>
        `<code>${esc(p.nombre)}</code> (${[0,1,2,3].map(i=>(p.defs[i]!==undefined?p.defs[i]:'-')).join(', ')})`).join(' · ') + '</p>';
    }
    h += `<p class="hint">zTest = ${j.passes.zTest!==undefined?j.passes.zTest:'—'} ·
      zWrite = ${j.passes.zWrite!==undefined?j.passes.zWrite:'—'}</p>`;
    $('#ds-out').innerHTML = h;
    $('#ds-form').style.display = 'block';
    if(j.propuesta) $('#ds-receta').value = j.propuesta;
  }catch(e){ $('#ds-out').innerHTML = `<pre class="bad">${esc(e)}</pre>`; }
  finally{ busy(btn,false); }
};

$('#ds-go').onclick = async ()=>{
  const f = $('#ds-file').files[0]; if(!f) return alert('Elige el dump (.txt)');
  const btn=$('#ds-go'); busy(btn,true,'Generando…');
  try{
    const fd = hdrsForm(new FormData());
    fd.append('file', f);
    fd.append('receta', $('#ds-receta').value);
    fd.append('color', $('#ds-color').value);
    if($('#ds-forzar').checked) fd.append('forzar','1');
    const r = await fetch('/api/dumpsh/apply',{method:'POST',body:fd,headers:headers()});
    const tipo = r.headers.get('Content-Type')||'';
    if(!r.ok || tipo.includes('application/json')){
      const j = await r.json().catch(()=>({}));
      $('#ds-res').innerHTML = `<pre class="bad">${esc(j.error||'No se pudo')}</pre>`; return;
    }
    const det = JSON.parse(r.headers.get('X-Detalle')||'{}');
    const o = await saveBlob(r, 'dump-holo.txt');
    let h = `<pre class="ok">Listo: ${esc(o.name)} · ${o.size} bytes</pre>`;
    h += '<ul class="guia">' + (det.cambios||[]).map(x=>`<li>${esc(x)}</li>`).join('') + '</ul>';
    if(det.notas && det.notas.length) h += `<p class="bad">${esc(det.notas.join(' · '))}</p>`;
    if(det.destino && det.destino.length){
      h += '<p class="hint"><b>Ahora en el BundleExtractor:</b> Import Dump de este .txt en ' +
        det.destino.map(x=>`<code>${esc(x)}</code>`).join(' y en ') +
        '. Después: <b>select file LZMA</b> + <b>file table LZMA</b>, y guarda igualando los bytes ' +
        'del bundle original del shader.</p>';
    }
    $('#ds-res').innerHTML = h;
  }catch(e){ $('#ds-res').innerHTML = `<pre class="bad">${esc(e)}</pre>`; }
  finally{ busy(btn,false); }
};

// ============================ ACTUALIZAR MOD ============================
function poForm(){
  const m=$('#po-mod').files[0], v=$('#po-viejo').files[0], n=$('#po-nuevo').files[0];
  if(!m||!v||!n){ alert('Hacen falta los tres: tu mod, el original viejo y el original nuevo'); return null; }
  const fd = hdrsForm(new FormData());
  fd.append('mod', m); fd.append('viejo', v); fd.append('nuevo', n);
  if($('#po-borrar').checked) fd.append('borrar','1');
  if($('#po-igualar').checked) fd.append('igualar','1');
  return fd;
}
$('#po-scan').onclick = async ()=>{
  const fd = poForm(); if(!fd) return;
  const btn=$('#po-scan'); busy(btn,true,'Comparando…');
  try{
    const r = await fetch('/api/portar/scan',{method:'POST',body:fd,headers:headers()});
    const j = await r.json();
    if(!r.ok || j.error){ $('#po-out').innerHTML = `<pre class="bad">${esc(j.error||'No se pudo')}</pre>`; return; }
    let h = `<div class="res">Cambios que lleva tu mod: <b>${j.reglas.length}</b> ·
      se pueden trasladar: <b class="ok">${j.aplicables}</b> ·
      se pierden: <b class="${j.perdidas?'bad':'ok'}">${j.perdidas}</b></div>`;
    if(j.sin_objeto_en_nuevo && j.sin_objeto_en_nuevo.length){
      h += '<p class="hint"><b>Objetos que ya no existen en la versión nueva</b> (esos cambios se pierden):</p><ul class="guia">' +
        j.sin_objeto_en_nuevo.map(x=>`<li>${esc(x)}</li>`).join('') + '</ul>';
    }
    if(j.borrados && j.borrados.length){
      h += '<p class="hint">Objetos que tu mod quitaba y se van a quitar también: ' +
        j.borrados.map(b=>`<code>${esc(b.name)}</code>`).join(', ') + '</p>';
    }
    if(j.objetos_nuevos && j.objetos_nuevos.length){
      h += `<p class="hint">Objetos nuevos de la temporada: ${j.objetos_nuevos.length} ` +
        `(el mod no los toca): ${j.objetos_nuevos.slice(0,10).map(esc).join(', ')}…</p>`;
    }
    $('#po-out').innerHTML = h;
  }catch(e){ $('#po-out').innerHTML = `<pre class="bad">${esc(e)}</pre>`; }
  finally{ busy(btn,false); }
};
$('#po-go').onclick = async ()=>{
  const fd = poForm(); if(!fd) return;
  const btn=$('#po-go'); busy(btn,true,'Actualizando…');
  try{
    const r = await fetch('/api/portar/apply',{method:'POST',body:fd,headers:headers()});
    const tipo = r.headers.get('Content-Type')||'';
    if(!r.ok || tipo.includes('application/json')){
      const j = await r.json().catch(()=>({}));
      $('#po-out').innerHTML = `<pre class="bad">${esc(j.error||'No se pudo')}</pre>`; return;
    }
    const det = JSON.parse(r.headers.get('X-Detalle')||'{}');
    const o = await saveBlob(r, 'mod-actualizado.bundle');
    let inf = '';
    try{ inf = b64utf8(r.headers.get('X-Informe')||''); }catch(e){ inf=''; }
    let h = `<pre class="ok">Listo: ${esc(o.name)} · ${o.size} bytes</pre>`;
    h += `<div class="res">Reglas trasladadas: <b>${det.reglas_ok}/${det.reglas_total}</b> ·
      borrados: ${det.borrados} · objetos finales: ${det.objetos_final}</div>`;
    if(inf) h += `<details open><summary>Informe</summary><pre>${esc(inf)}</pre></details>`;
    $('#po-out').innerHTML = h;
  }catch(e){ $('#po-out').innerHTML = `<pre class="bad">${esc(e)}</pre>`; }
  finally{ busy(btn,false); }
};

function b64utf8(s){
  if(!s) return '';
  const bin = atob(s); const b = new Uint8Array(bin.length);
  for(let i=0;i<bin.length;i++) b[i]=bin.charCodeAt(i);
  try{ return new TextDecoder().decode(b); }catch(e){ return bin; }
}

// ============================ EXAGEAR ============================
$('#ex-scan').onclick = async ()=>{
  const f = $('#ex-file').files[0]; if(!f) return alert('Elige un bundle');
  const btn=$('#ex-scan'); busy(btn,true,'Mirando…');
  try{
    const fd = hdrsForm(new FormData()); fd.append('file', f);
    const r = await fetch('/api/exa/scan',{method:'POST',body:fd,headers:headers()});
    const j = await r.json();
    if(!r.ok || j.error){ $('#ex-out').innerHTML = `<pre class="bad">${esc(j.error||'No se pudo')}</pre>`; return; }
    let h = `<div class="res"><b>${esc(j.nombre)}</b> · ${j.bytes} bytes ·
      flags 0x${(j.flags||0).toString(16).toUpperCase()} · ${esc(j.compresion||'')} ·
      ${esc(j.unity||'')}</div>`;
    h += '<p class="hint"><b>Qué le pasa:</b></p><ul class="guia">' +
      (j.problemas||[]).map(x=>`<li>${esc(x)}</li>`).join('') + '</ul>';
    if(j.notas && j.notas.length){
      h += '<p class="hint">' + j.notas.map(x=>esc(x)).join(' ') + '</p>';
    }
    if(j.arreglos && j.arreglos.length){
      h += '<p class="hint"><b>Qué se le puede hacer:</b></p><ul class="guia">' +
        j.arreglos.map(x=>`<li>${esc(x)}</li>`).join('') + '</ul>';
    }
    $('#ex-out').innerHTML = h;
    $('#ex-form').style.display = 'block';
  }catch(e){ $('#ex-out').innerHTML = `<pre class="bad">${esc(e)}</pre>`; }
  finally{ busy(btn,false); }
};
$('#ex-go').onclick = async ()=>{
  const f = $('#ex-file').files[0]; if(!f) return alert('Elige un bundle');
  const btn=$('#ex-go'); busy(btn,true,'Arreglando…');
  try{
    const fd = hdrsForm(new FormData());
    fd.append('file', f);
    fd.append('packer', $('#ex-packer').value);
    ['cifrado','tamano','recortar','igualar'].forEach(k=>{
      if($('#ex-'+k).checked) fd.append(k==='tamano'?'tamano':k,'1');
    });
    const r = await fetch('/api/exa/fix',{method:'POST',body:fd,headers:headers()});
    const tipo = r.headers.get('Content-Type')||'';
    if(!r.ok || tipo.includes('application/json')){
      const j = await r.json().catch(()=>({}));
      $('#ex-res').innerHTML = `<pre class="bad">${esc(j.error||'No se pudo')}</pre>`; return;
    }
    const det = JSON.parse(r.headers.get('X-Detalle')||'{}');
    const o = await saveBlob(r, 'exagear-'+(f.name||'bundle'));
    let h = `<pre class="ok">Listo: ${esc(o.name)} · ${o.size} bytes (antes ${det.bytes_antes||0})</pre>`;
    h += '<ul class="guia">' + (det.log||[]).map(x=>`<li>${esc(x)}</li>`).join('') + '</ul>';
    h += `<p class="hint">Ahora: ${esc(det.despues.compresion)} · flags 0x${(det.despues.flags||0).toString(16).toUpperCase()}` +
      `${det.ok?' · <span class="ok">se vuelve a abrir</span>':''}</p>`;
    $('#ex-res').innerHTML = h;
  }catch(e){ $('#ex-res').innerHTML = `<pre class="bad">${esc(e)}</pre>`; }
  finally{ busy(btn,false); }
};

</script></body></html>"""


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
