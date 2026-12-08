"""Editor web de bundles de Unity (juegos offline).
Uso:  pip install -r requirements.txt  &&  python app.py  ->  http://localhost:5000

Replica el flujo manual de UABE:
  - "Desactivar objeto": GameObject con ese nombre, m_IsActive true -> false   (Export Dump / Import Dump)
  - "Quitar asset":      borra el asset (ej. MonoScript 'IceWall')              (Remove)
"""
import hashlib, hmac, json, os, re, shutil, time, uuid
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


# ---------------------------------------------------------------------------
# Bandera UnityCN (0x200). Muchos bundles repackeados la traen puesta sin estar
# cifrados de verdad: UnityPy la ve y se niega a abrir ("BundleFile is encrypted").
# Aquí se detecta, se apaga ese bit (solo 4 bytes del header) y se reintenta.
# Si aun así no abre, el cifrado es real y hace falta la clave (UNITYCN_KEY).
# ---------------------------------------------------------------------------
UNITYCN_FLAG = 0x200
UNITYCN_KEY = os.environ.get("UNITYCN_KEY", "").strip()


def read_header(buf):
    """Lee la cabecera UnityFS. Devuelve dict con offsets, o None si no es UnityFS."""
    try:
        if not buf[:8] == b"UnityFS\0":
            return None
        h = {"version": int.from_bytes(buf[8:12], "big")}
        i = 12
        for k in ("unity_version", "unity_revision"):
            j = buf.index(b"\0", i)
            h[k] = buf[i:j].decode("utf-8", "replace")
            i = j + 1
        h["size_pos"] = i
        h["size"] = int.from_bytes(buf[i:i + 8], "big", signed=True)
        i += 8
        h["blocks_info_size"] = int.from_bytes(buf[i:i + 4], "big")
        i += 4
        h["blocks_info_uncompressed"] = int.from_bytes(buf[i:i + 4], "big")
        i += 4
        h["flags_pos"] = i
        h["flags"] = int.from_bytes(buf[i:i + 4], "big")
        i += 4
        h["header_end"] = i
        return h
    except Exception:
        return None


def with_flags(buf, h, flags):
    """Devuelve el mismo archivo con el campo flags cambiado (4 bytes)."""
    p = h["flags_pos"]
    return buf[:p] + int(flags).to_bytes(4, "big") + buf[p + 4:]


def prepare_bundle(path):
    """Abre el bundle limpiando la bandera UnityCN falsa si la trae.

    Devuelve (Environment, info). Si la bandera estaba de más, el archivo en
    `path` queda ya limpio (4 bytes cambiados) para que todo lo demás lo lea igual.
    """
    with open(path, "rb") as fh:
        buf = fh.read()
    info = {"fake_flag": False, "flags": None, "flags_out": None,
            "extra": 0, "note": ""}
    h = read_header(buf)
    if h:
        info["flags"] = h["flags"]
        if 0 < h["size"] < len(buf):
            info["extra"] = len(buf) - h["size"]
        if h["flags"] & UNITYCN_FLAG:
            # 1) si hay clave configurada, se intenta abrir de verdad
            if UNITYCN_KEY and hasattr(UnityPy, "set_assetbundle_decrypt_key"):
                try:
                    UnityPy.set_assetbundle_decrypt_key(UNITYCN_KEY)
                    env = UnityPy.load(path)
                    info["flags_out"] = h["flags"]
                    info["note"] = "Bundle cifrado (UnityCN), abierto con la clave UNITYCN_KEY"
                    return env, info
                except Exception:
                    pass
            # 2) bandera falsa: se apaga el bit y se reintenta
            limpio = with_flags(buf, h, h["flags"] & ~UNITYCN_FLAG)
            with open(path, "wb") as fh:
                fh.write(limpio)
            try:
                env = UnityPy.load(path)
            except Exception as e:
                with open(path, "wb") as fh:      # se deja como estaba
                    fh.write(buf)
                raise ValueError(
                    "Este bundle sí está cifrado de verdad (UnityCN): la bandera no era falsa "
                    "y hace falta la clave. Configura UNITYCN_KEY en Render.") from e
            info["fake_flag"] = True
            info["flags_out"] = h["flags"] & ~UNITYCN_FLAG
            info["note"] = ("Traía la bandera de cifrado UnityCN puesta sin estarlo: "
                            f"0x{h['flags']:X} → 0x{info['flags_out']:X} (4 bytes). Ya abre en cualquier herramienta.")
            return env, info
    try:
        env = UnityPy.load(path)
    except Exception as e:
        raise ValueError(f"No pude abrir el bundle: {e}")
    info["flags_out"] = info["flags"]
    return env, info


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


def sel(o, namefn, q, exact, ids):
    """Selecciona por Path ID si la regla trae ids; si no, por nombre."""
    return (str(o.path_id) in ids) if ids else hit(namefn(), q, exact)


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
        ids = {str(x) for x in (r.get("ids") or [])}
        if not q and not ids:
            continue

        if act == "deactivate":
            # GameObject llamado 'Collider': m_IsActive true -> false
            found = changed = 0
            for o in env.objects:
                if o.type.name != "GameObject":
                    continue
                t = tree(o)
                if not t or not sel(o, lambda: t.get("m_Name"), q, exact, ids):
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
                if o.type.name in COLLIDERS and sel(o, lambda: owner_name(o, names), q, exact, ids):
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
                       if o.type.name == typ and sel(o, lambda: own_name(o), q, exact, ids)]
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

        elif act == "set_field":
            # Cambia cualquier campo del dump (como editar el .txt en Export/Import Dump)
            field = (r.get("field") or "").strip()
            if not field or not typ:
                log.append("Cambiar campo: falta el tipo o el campo, se omitió")
                continue
            found = changed = errs = 0
            err = ""
            for o in env.objects:
                if o.type.name != typ or (ids and str(o.path_id) not in ids):
                    continue
                t = tree(o)
                if not t:
                    continue
                if not ids and not hit(t.get("m_Name") or owner_name(o, names), q, exact):
                    continue
                found += 1
                try:
                    if set_path(t, field, r.get("value")):
                        o.save_typetree(t)
                        changed += 1
                except Exception as e:
                    errs += 1
                    err = str(e)
            where = f"{len(ids)} Path ID" if ids else f"'{q}'"
            log.append(f"{typ}.{field} = {r.get('value')} ({where}): {changed} de {found} encontrados"
                       + (f", {errs} con error: {err}" if errs else ""))
    return log


def coerce(old, raw):
    """Convierte el valor escrito al mismo tipo que ya tenía el campo."""
    s = str(raw).strip()
    if isinstance(old, bool):
        if s.lower() in ("true", "1"):
            return True
        if s.lower() in ("false", "0"):
            return False
        raise ValueError(f"'{raw}' no es true/false")
    if isinstance(old, int):
        return int(s)
    if isinstance(old, float):
        return float(s)
    if isinstance(old, str):
        return str(raw)
    raise ValueError(f"tipo de campo no soportado ({type(old).__name__})")


def set_path(t, path, raw):
    """Pone t[ruta] = valor, con rutas como a.b[0].c. Devuelve True si cambió."""
    toks = [int(i) if i else k for i, k in re.findall(r"\[(\d+)\]|([^.\[\]]+)", path)]
    if not toks:
        raise ValueError("campo vacío")
    cur = t
    for k in toks[:-1]:
        cur = cur[k]
    old = cur[toks[-1]]
    new = coerce(old, raw)
    if new == old and type(new) is type(old):
        return False
    cur[toks[-1]] = new
    return True


_IDX = {"job": None, "data": None}


def index_for(job):
    """Índice de dumps aplanados de todo el bundle (se guarda en memoria para la última sesión)."""
    if _IDX["job"] != job:
        env, _ = prepare_bundle(os.path.join(folder(job), "src.bin"))
        names, _ = go_names(env)
        data = {}
        for o in env.objects:
            t = tree(o)
            data[str(o.path_id)] = (o.type.name, owner_name(o, names), flat(t) if t is not None else None)
        _IDX.update(job=job, data=data)
    return _IDX["data"]


@app.post("/api/search")
def search():
    d = request.get_json(force=True, silent=True) or {}
    try:
        idx = index_for(d.get("id"))
    except Exception as e:
        return jsonify(error=str(e)), 400
    q = (d.get("q") or "").strip().lower()
    typ = (d.get("type") or "").strip().lower()
    if not q and not typ:
        return jsonify(error="Escribe qué buscar o un type")
    fq = vq = None
    if "=" in q:                       # formato campo=valor, ej: m_IsActive=false
        fq, vq = (s.strip() for s in q.split("=", 1))
    res, total, unreadable = [], 0, 0
    for pid, (t, name, fl) in idx.items():
        if typ and typ not in t.lower():
            continue
        hits = []
        if fl is None:
            unreadable += 1
        elif fq is not None:
            hits = [(k, v) for k, v in fl.items() if fq in k.lower() and vq in str(v).lower()]
        elif q:
            hits = [(k, v) for k, v in fl.items() if q in k.lower() or q in str(v).lower()]
        name_hit = bool(q) and fq is None and (q in (name or "").lower() or q in t.lower())
        if q and not hits and not name_hit:
            continue
        total += 1
        if len(res) < 200:
            res.append({"id": pid, "type": t, "name": name, "n": len(hits),
                        "hits": [{"f": k, "v": short(v, 60)} for k, v in hits[:5]]})
    return jsonify(results=res, total=total, unreadable=unreadable)


@app.post("/api/dump")
def dump():
    d = request.get_json(force=True, silent=True) or {}
    try:
        e = index_for(d.get("id")).get(str(d.get("pid")))
    except Exception as ex:
        return jsonify(error=str(ex)), 400
    if not e:
        return jsonify(error="Objeto no encontrado"), 404
    t, name, fl = e
    if fl is None:
        return jsonify(error="Este objeto no se puede leer (sin TypeTree)"), 400
    return jsonify(type=t, name=name,
                   fields=[{"f": k, "v": short(v, 200)} for k, v in list(fl.items())[:1500]])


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


def short(v, n=80):
    s = v if isinstance(v, str) else repr(v)
    return s if len(s) <= n else s[:n] + "…"


def flat(v, p="", out=None):
    """Aplana un dump (typetree) a {ruta: valor}; listas/bytes grandes se resumen con un hash."""
    if out is None:
        out = {}
    if len(out) > 3000:
        return out
    if isinstance(v, dict):
        for k, x in v.items():
            flat(x, f"{p}.{k}" if p else str(k), out)
    elif isinstance(v, (list, tuple)):
        if len(v) > 64:
            out[p] = f"[{len(v)} items #{hashlib.sha1(repr(v).encode()).hexdigest()[:8]}]"
        else:
            for i, x in enumerate(v):
                flat(x, f"{p}[{i}]", out)
    elif isinstance(v, (bytes, bytearray)):
        out[p] = f"[{len(v)} bytes #{hashlib.sha1(bytes(v)).hexdigest()[:8]}]"
    else:
        out[p] = v
    return out


def diff_fields(ta, tb, cap=40):
    fa, fb = flat(ta), flat(tb)
    res = []
    for k in sorted(set(fa) | set(fb)):
        x, y = fa.get(k, "∅"), fb.get(k, "∅")
        if x != y:
            res.append({"f": k, "a": short(x), "b": short(y)})
            if len(res) >= cap:
                break
    return res


def snapshot(env):
    names, _ = go_names(env)
    d = {}
    for o in env.objects:
        try:
            raw = bytes(o.get_raw_data())
        except Exception:
            raw = b""
        d[o.path_id] = (o, o.type.name, owner_name(o, names), hashlib.sha1(raw).hexdigest())
    return d


def compare_envs(ea, eb, limit=500):
    """Compara dos bundles por Path ID: qué cambió, qué es nuevo y qué se quitó."""
    A, B = snapshot(ea), snapshot(eb)
    same, counts, changes = 0, {"changed": 0, "added": 0, "removed": 0}, []
    for pid in sorted(set(A) | set(B)):
        a, b = A.get(pid), B.get(pid)
        if a and b:
            if a[3] == b[3]:
                same += 1
                continue
            ch = {"id": str(pid), "type": a[1], "name": b[2] or a[2], "kind": "changed", "fields": [], "note": ""}
            ta, tb = tree(a[0]), tree(b[0])
            if ta is not None and tb is not None:
                ch["fields"] = diff_fields(ta, tb)
            else:
                ra, rb = bytes(a[0].get_raw_data()), bytes(b[0].get_raw_data())
                first = next((i for i, (x, y) in enumerate(zip(ra, rb)) if x != y), min(len(ra), len(rb)))
                ch["note"] = f"sin TypeTree: {len(ra)} → {len(rb)} bytes, primer cambio en offset {first}"
        elif b:
            ch = {"id": str(pid), "type": b[1], "name": b[2], "kind": "added", "fields": [], "note": ""}
        else:
            ch = {"id": str(pid), "type": a[1], "name": a[2], "kind": "removed", "fields": [], "note": ""}
        counts[ch["kind"]] += 1
        if len(changes) < limit:
            changes.append(ch)
    return {"summary": dict(same=same, **counts), "changes": changes,
            "truncated": sum(counts.values()) > len(changes)}


def trailing_zeros(path, blk=1 << 16):
    """Cuenta los ceros de relleno al final del archivo (se ignoran al comparar)."""
    n = 0
    with open(path, "rb") as fh:
        pos = fh.seek(0, 2)
        while pos > 0:
            step = min(blk, pos)
            pos -= step
            fh.seek(pos)
            chunk = fh.read(step)
            z = len(chunk) - len(chunk.rstrip(b"\0"))
            n += z
            if z < len(chunk):
                break
    return n


@app.post("/api/compare")
def compare():
    fa, fb = request.files.get("a"), request.files.get("b")
    if not fa or not fb:
        return jsonify(error="Faltan los dos archivos (original y modificado)")
    cleanup()
    d = os.path.join(UP, "cmp-" + uuid.uuid4().hex)
    os.makedirs(d)
    try:
        pa, pb = os.path.join(d, "a.bin"), os.path.join(d, "b.bin")
        fa.save(pa)
        fb.save(pb)
        ea, ca = prepare_bundle(pa)
        eb, cb = prepare_bundle(pb)
        res = compare_envs(ea, eb)
        for key, f, p, c in (("a", fa, pa, ca), ("b", fb, pb, cb)):
            res[key] = {"name": os.path.basename((f.filename or "").replace("\\", "/")),
                        "size": os.path.getsize(p), "pad": trailing_zeros(p),
                        "flags": c.get("flags"), "crypto": c.get("note", "")}
    except Exception as e:
        return jsonify(error=f"No pude comparar: {e}")
    finally:
        shutil.rmtree(d, ignore_errors=True)
    return jsonify(res)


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
        env, cinfo = prepare_bundle(os.path.join(d, "src.bin"))
        with open(os.path.join(d, "flags.json"), "w", encoding="utf-8") as fh:
            json.dump({"flags": cinfo.get("flags") or 0}, fh)
        names, fails = go_names(env)
        rows = [{"id": str(o.path_id), "type": o.type.name, "name": owner_name(o, names)}
                for o in env.objects]
    except Exception as e:
        return jsonify(error=f"No pude leer el bundle: {e}")
    warn = f"{fails} GameObjects no se pudieron leer (sin TypeTree); las reglas no los verán." if fails else ""
    if cinfo.get("extra"):
        warn = (warn + " · " if warn else "") + \
               f"Trae {cinfo['extra']} bytes de más al final (restos de un repack): se ignoran."
    return jsonify(id=job, name=name, rows=rows, warn=warn, crypto=cinfo)


@app.post("/api/unlock")
def unlock():
    """Devuelve el mismo bundle con la bandera UnityCN falsa apagada (4 bytes)."""
    f = request.files.get("file")
    if not f:
        return jsonify(error="Falta el archivo"), 400
    cleanup()
    d = os.path.join(UP, "ulk-" + uuid.uuid4().hex)
    os.makedirs(d)
    name = os.path.basename((f.filename or "").replace("\\", "/")) or "bundle"
    p = os.path.join(d, "src.bin")
    f.save(p)
    try:
        _, info = prepare_bundle(p)
    except Exception as e:
        shutil.rmtree(d, ignore_errors=True)
        return jsonify(error=str(e)), 400
    dst = os.path.join(d, "out.bin")
    shutil.copyfile(p, dst)
    resp = send_file(dst, as_attachment=True, download_name=name)
    resp.headers["X-Filename"] = quote(name, safe="")
    resp.headers["X-Note"] = quote(info.get("note") or "No traía la bandera puesta: el archivo ya estaba limpio.",
                                   safe="")
    resp.headers["Access-Control-Expose-Headers"] = "X-Filename, X-Note"
    return resp


@app.post("/api/build")
def build():
    data = request.get_json(force=True, silent=True) or {}
    try:
        d = folder(data.get("id"))
        with open(os.path.join(d, "name.txt"), encoding="utf-8") as fh:
            name = fh.read()
        # siempre el original, nunca el ya modificado
        env, cinfo = prepare_bundle(os.path.join(d, "src.bin"))
        log = [cinfo["note"]] if cinfo.get("note") else []
        log += apply_rules(env, data.get("rules", []))
        if data.get("match_size"):
            out, note = fit_size(env, os.path.getsize(os.path.join(d, "src.bin")))
            log.append(note)
        else:
            try:
                out = env.file.save(packer="original")
            except Exception:
                out = env.file.save()
        if data.get("keep_flag"):
            try:
                with open(os.path.join(d, "flags.json"), encoding="utf-8") as fh:
                    orig = json.load(fh).get("flags") or 0
            except Exception:
                orig = 0
            h = read_header(out)
            if h and (orig & UNITYCN_FLAG) and not (h["flags"] & UNITYCN_FLAG):
                out = with_flags(out, h, h["flags"] | UNITYCN_FLAG)
                log.append(f"Bandera de cifrado original devuelta: 0x{h['flags']:X} → 0x{orig:X}")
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
.fl{display:flex;flex-direction:column;gap:4px;color:var(--mut);font-size:13px}
.d td{vertical-align:top;word-break:break-word}
.r small{color:var(--mut)}.r small.z{color:var(--warn)}
#log{color:var(--mut);white-space:pre-wrap}.w{color:var(--warn)}
</style></head><body>
<h1>Bundle Editor</h1><p class="s">Para juegos offline hechos con Unity. Sube el bundle, elige qué cambiar y descarga el modificado.</p>

<section><h2>0. Clave de acceso</h2>
<div class="row"><input id="key" type="password" placeholder="Tu clave" autocomplete="off"><button onclick="sk()">Guardar</button></div>
<div id="kst" class="s"></div></section>

<section><h2>1. Abrir bundle</h2>
<div class="row"><input type="file" id="file"><button onclick="up()">Leer</button><button class="g" onclick="ul()">Quitar falso cifrado</button></div>
<div id="st" class="s"></div><div id="wn" class="w"></div></section>

<section><h2>2. Info del bundle <small style="color:var(--mut);font-weight:400">(toca una fila para llenar el cambio)</small></h2>
<div class="row"><input id="fn" placeholder="Filtrar por name" oninput="draw()"><input id="ft" placeholder="Filtrar por type" oninput="draw()"></div>
<div class="tb"><table><thead><tr><th>Path ID</th><th>Type</th><th>Name</th></tr></thead><tbody id="tb"></tbody></table></div></section>

<section><h2>3. Buscar a fondo <small style="color:var(--mut);font-weight:400">(dentro de todos los dumps)</small></h2>
<div class="row"><input id="sq" placeholder="Texto o campo=valor, ej: wall  /  m_IsActive=true"><input id="sty" placeholder="Type (opcional)"><button onclick="sr()">Buscar</button></div>
<div id="ss" class="s"></div>
<div class="tb"><table class="d"><thead><tr><th>Path ID</th><th>Type</th><th>Name</th><th>Coincidencias</th></tr></thead><tbody id="sb"></tbody></table></div>
<div id="dx" style="display:none;margin-top:10px"><div id="dh" style="font-weight:600;margin-bottom:6px"></div>
<div class="tb" id="dt"></div>
<div class="row" style="margin-top:8px"><input id="df" placeholder="Campo (toca una fila)"><input id="dg" placeholder="Nuevo valor"></div>
<div class="row"><button onclick="sf()">Añadir cambio a este objeto</button><button class="g" onclick="rq()">Quitar este objeto</button></div></div></section>

<section><h2>4. Cambios</h2>
<div class="row"><select id="ac" onchange="acch()">
<option value="deactivate">Desactivar objeto (m_IsActive true → false)</option>
<option value="remove">Quitar asset (Remove)</option>
<option value="disable_colliders">Desactivar componente Collider (m_Enabled)</option></select>
<input id="ty" placeholder="Type" list="tys" value="GameObject">
<datalist id="tys"><option value="GameObject"><option value="MonoScript"><option value="MonoBehaviour"><option value="Transform"></datalist></div>
<div class="row"><input id="mt" placeholder="Nombre, ej: Collider"><label class="ck"><input type="checkbox" id="ex" checked> Nombre exacto</label><button onclick="add()">Añadir</button></div>
<div id="rl"></div></section>

<section><h2>5. Comparar archivos<small style="color:var(--mut);font-weight:400">(qué cambió y en qué Path ID)</small></h2>
<div class="row"><label class="fl">Original<input type="file" id="fa"></label><label class="fl">Modificado<input type="file" id="fb"></label></div>
<div class="row"><button onclick="cmp()">Comparar</button><button class="g" onclick="$('pj').click()">Cargar parche (.json)</button><input type="file" id="pj" accept=".json" style="display:none" onchange="lp()"></div>
<div id="cs" class="s"></div>
<div id="cr" class="tb" style="display:none"></div>
<div class="row" id="cb" style="display:none;margin-top:8px"><button onclick="dp()">Descargar parche (JSON)</button><button onclick="ur()">Usar como reglas</button></div></section>

<section><label class="ck" style="margin-bottom:10px"><input type="checkbox" id="ms" checked> Igualar el peso exacto al del archivo original</label>
<label class="ck" style="margin-bottom:10px"><input type="checkbox" id="kf"> Devolver la bandera de cifrado del original (solo si el juego la exige)</label>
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
const LB={set_field:"Cambiar campo",disable_colliders:"Desactivar collider",deactivate:"Desactivar objeto",remove:"Quitar asset"};
const DT={deactivate:"GameObject",remove:"MonoScript",disable_colliders:""};
function acch(){const a=$("ac").value;$("ty").disabled=a==="disable_colliders";$("ty").value=DT[a]}
async function up(){const f=$("file").files[0];if(!f)return;$("st").textContent="Leyendo…";$("wn").textContent="";
 const fd=new FormData();fd.append("file",f);
 try{const r=await fetch("/api/scan",{method:"POST",headers:H(),body:fd});const d=await r.json();
 if(d.error){$("st").textContent=d.error;return}
 jid=d.id;rows=d.rows;$("st").textContent=d.name+": "+rows.length+" objetos"+((d.crypto&&d.crypto.note)?" · "+d.crypto.note:"");$("wn").textContent=d.warn||"";draw();rl()}
 catch(e){$("st").textContent="Error al subir el archivo"}}
async function ul(){const f=$("file").files[0];if(!f){$("st").textContent="Elige un archivo primero";return}
 $("st").textContent="Limpiando…";const fd=new FormData();fd.append("file",f);
 try{const r=await fetch("/api/unlock",{method:"POST",headers:H(),body:fd});
 if(!r.ok){let m="Error "+r.status;try{m=(await r.json()).error||m}catch(_){}$("st").textContent=m;return}
 const note=decodeURIComponent(r.headers.get("X-Note")||""),name=decodeURIComponent(r.headers.get("X-Filename")||f.name);
 const b=await r.blob(),a=document.createElement("a");a.href=URL.createObjectURL(b);a.download=name;a.click();
 $("st").textContent=note||"Listo"}
 catch(e){$("st").textContent="Error al limpiar el archivo"}}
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
function cnt(r){if(r.ids&&r.ids.length)return rows.filter(x=>r.ids.includes(x.id)).length;const q=r.match.trim().toLowerCase(),ok=n=>{n=n.trim().toLowerCase();return r.exact?n===q:n.includes(q)};
 return rows.filter(x=>(r.action==="disable_colliders"?/Collider/.test(x.type):x.type===r.type)&&ok(x.name)).length}
function rl(){$("rl").innerHTML=rules.map((r,i)=>{const c=rows.length?cnt(r):null;
 const info=c===null?"":` <small class="${c?"":"z"}">· ${c} en el bundle</small>`;
 return `<div class="r"><span>${LB[r.action]}${r.type?" ["+esc(r.type)+"]":""}${r.field?" "+esc(r.field)+" = "+esc(r.value):""}: <b>${esc(r.match)||"(sin nombre)"}</b> <small>${r.ids&&r.ids.length?"(por Path ID: "+r.ids.length+")":(r.exact?"(exacto)":"(contiene)")}</small>${info}</span><button class="g" onclick="rules.splice(${i},1);rl()">Quitar</button></div>`}).join("")||'<p class="s">Sin cambios todavía.</p>'}
let cres=null;const KL={changed:"Cambió",added:"Nuevo",removed:"Quitado"};
async function cmp(){const a=$("fa").files[0],b=$("fb").files[0];if(!a||!b){$("cs").textContent="Elige el original y el modificado";return}
 $("cs").textContent="Comparando…";const fd=new FormData();fd.append("a",a);fd.append("b",b);
 try{const r=await fetch("/api/compare",{method:"POST",headers:H(),body:fd});const d=await r.json();
 if(d.error){$("cs").textContent=d.error;return}
 cres=d;const s=d.summary,flg=x=>x.flags?(("0x"+x.flags.toString(16).toUpperCase())+(x.crypto?" (falso, limpiado)":"")):"?";
 $("cs").textContent=`Original ${d.a.size} B · Modificado ${d.b.size} B · flags A ${flg(d.a)} / B ${flg(d.b)} · relleno de ceros ignorado (${d.a.pad} / ${d.b.pad}) · iguales ${s.same} · cambiados ${s.changed} · nuevos ${s.added} · quitados ${s.removed}`+(d.truncated?" · lista recortada a "+d.changes.length:"");
 $("cr").style.display="";$("cb").style.display="";
 $("cr").innerHTML='<table class="d"><thead><tr><th></th><th>Path ID</th><th>Type</th><th>Name</th><th>Cambio</th></tr></thead><tbody>'+
  d.changes.map(c=>`<tr><td>${KL[c.kind]}</td><td>${esc(c.id)}</td><td>${esc(c.type)}</td><td>${esc(c.name)}</td><td>${c.fields.length?c.fields.map(f=>esc(f.f)+": "+esc(f.a)+" → "+esc(f.b)).join("<br>"):esc(c.note)}</td></tr>`).join("")+"</tbody></table>"}
 catch(e){$("cs").textContent="Error al comparar (¿archivos muy pesados o clave mala?)"}}
const bad=v=>v===undefined||v==="∅"||/…$/.test(v)||/^\[\d+ (items|bytes) #/.test(v);
function mk(ch){const g={};  // cualquier campo cambiado -> regla "cambiar campo" por Path ID; quitados -> "quitar asset"
 const put=(k,r,id)=>{(g[k]=g[k]||Object.assign(r,{ids:[]})).ids.push(id)};
 for(const c of ch){
  if(c.kind==="removed")put("rm|"+c.type+"|"+c.name,{action:"remove",type:c.type,match:c.name,exact:true},c.id);
  else if(c.kind==="changed")for(const f of c.fields){if(bad(f.a)||bad(f.b))continue;
   put("sf|"+c.type+"|"+f.f+"|"+f.b,{action:"set_field",type:c.type,match:c.name,exact:true,field:f.f,value:f.b},c.id)}}
 return Object.values(g)}
let cur=null;
async function sr(){if(!jid){$("ss").textContent="Primero abre un bundle.";return}
 $("ss").textContent="Buscando…";
 try{const r=await fetch("/api/search",{method:"POST",headers:H({"Content-Type":"application/json"}),body:JSON.stringify({id:jid,q:$("sq").value,type:$("sty").value})});
 const d=await r.json();if(d.error){$("ss").textContent=d.error;return}
 $("ss").textContent=d.total+" objetos coinciden"+(d.total>d.results.length?" (mostrando "+d.results.length+")":"")+(d.unreadable?" · "+d.unreadable+" sin TypeTree no se pueden buscar":"")+" · toca una fila para ver su dump";
 $("sb").innerHTML=d.results.map(x=>`<tr data-id="${esc(x.id)}" data-t="${esc(x.type)}" data-n="${esc(x.name)}"><td>${esc(x.id)}</td><td>${esc(x.type)}</td><td>${esc(x.name)}</td><td>${x.hits.map(h=>esc(h.f)+" = "+esc(h.v)).join("<br>")}${x.n>x.hits.length?"<br>…+"+(x.n-x.hits.length)+" más":""}</td></tr>`).join("")}
 catch(e){$("ss").textContent="Error al buscar"}}
$("sb").onclick=e=>{const tr=e.target.closest("tr");if(tr&&tr.dataset.id)sd(tr.dataset)};
async function sd(ds){cur={id:ds.id,type:ds.t,name:ds.n};$("dx").style.display="";
 $("dh").textContent=ds.t+" · "+(ds.n||"(sin nombre)")+" · Path ID "+ds.id;$("dt").textContent="Cargando…";
 try{const r=await fetch("/api/dump",{method:"POST",headers:H({"Content-Type":"application/json"}),body:JSON.stringify({id:jid,pid:ds.id})});const d=await r.json();
 if(d.error){$("dt").textContent=d.error;return}
 $("dt").innerHTML='<table class="d"><tbody>'+d.fields.map(f=>`<tr data-f="${esc(f.f)}" data-v="${esc(f.v)}"><td>${esc(f.f)}</td><td>${esc(f.v)}</td></tr>`).join("")+"</tbody></table>"}
 catch(e){$("dt").textContent="Error al cargar el dump"}}
$("dt").onclick=e=>{const tr=e.target.closest("tr");if(tr&&tr.dataset.f!==undefined){$("df").value=tr.dataset.f;$("dg").value=tr.dataset.v}};
function sf(){if(!cur||!$("df").value.trim())return;
 rules.push({action:"set_field",type:cur.type,match:cur.name,exact:true,field:$("df").value.trim(),value:$("dg").value,ids:[cur.id]});rl();$("ss").textContent="Cambio agregado en 4. Cambios"}
function rq(){if(!cur)return;rules.push({action:"remove",type:cur.type,match:cur.name,exact:true,ids:[cur.id]});rl();$("ss").textContent="Quitar objeto agregado en 4. Cambios"}
function ur(){if(!cres)return;const n=mk(cres.changes);rules.push(...n);rl();$("cs").textContent=n.length+" reglas agregadas en 4. Cambios (por Path ID). Revísalas antes de generar."}
function dp(){if(!cres)return;const p={format:"bundle-patch-1",a:{name:cres.a.name,size:cres.a.size},b:{name:cres.b.name,size:cres.b.size},summary:cres.summary,changes:cres.changes,rules:mk(cres.changes)};
 const a=document.createElement("a");a.href=URL.createObjectURL(new Blob([JSON.stringify(p,null,1)],{type:"application/json"}));a.download="parche-"+cres.b.name+".json";a.click()}
async function lp(){const f=$("pj").files[0];if(!f)return;
 try{const p=JSON.parse(await f.text());const rs=(p.rules||[]).filter(r=>r&&r.action&&"match" in r);
 rules.push(...rs);rl();$("cs").textContent=rs.length+" reglas cargadas del parche"}
 catch(e){$("cs").textContent="El archivo no es un parche válido"}$("pj").value=""}
async function go(){if(!jid){$("log").textContent="Primero abre un bundle.";return}
 $("log").textContent="Generando…";
 try{const r=await fetch("/api/build",{method:"POST",headers:H({"Content-Type":"application/json"}),body:JSON.stringify({id:jid,rules,match_size:$("ms").checked,keep_flag:$("kf").checked})});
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
