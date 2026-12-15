"""Núcleo de bundles UnityFS: abrir, leer, comparar, editar y reempaquetar.

No depende de ningún juego concreto: trabaja con archivos UnityFS (`.bundle`,
`assetindexer.*`, cualquier cosa con la firma "UnityFS").
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import re
import struct
import tempfile

import UnityPy

UNITYCN_FLAG = 0x200


# --------------------------------------------------------------------------
# utilidades
# --------------------------------------------------------------------------
@contextlib.contextmanager
def silencio():
    """UnityPy escupe avisos por stdout cuando un archivo falla: aquí se tapan."""
    buf_out, buf_err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
        yield


# --------------------------------------------------------------------------
# cabecera UnityFS
# --------------------------------------------------------------------------
def read_header(buf: bytes):
    """Lee la cabecera UnityFS (no cifrada). Devuelve dict o None."""
    try:
        if buf[:8] != b"UnityFS\x00":
            return None
        h = {"version": int.from_bytes(buf[8:12], "big")}
        i = 12
        for k in ("unity_version", "unity_revision"):
            j = buf.index(b"\x00", i)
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


def set_flags(buf: bytes, h: dict, flags: int) -> bytes:
    p = h["flags_pos"]
    return buf[:p] + int(flags).to_bytes(4, "big") + buf[p + 4:]


def set_size(buf: bytes, h: dict, size: int) -> bytes:
    p = h["size_pos"]
    return buf[:p] + int(size).to_bytes(8, "big", signed=True) + buf[p + 8:]


def fix_size(buf: bytes) -> bytes:
    h = read_header(buf)
    if h and h["size"] != len(buf):
        return set_size(buf, h, len(buf))
    return buf


def strip_encrypt_flag(buf: bytes) -> bytes:
    h = read_header(buf)
    if h and (h["flags"] & UNITYCN_FLAG):
        return set_flags(buf, h, h["flags"] & ~UNITYCN_FLAG)
    return buf


def _cstr(txt: str) -> bytes:
    return txt.encode("utf-8", "replace") + b"\x00"


def _legible(n: int) -> str:
    """1536000 -> '1,5 MB' (para los mensajes)."""
    try:
        n = int(n)
    except Exception:  # noqa: BLE001
        return str(n)
    if n >= 1024 * 1024:
        return ("%.1f MB" % (n / 1024 / 1024)).replace(".", ",")
    if n >= 1024:
        return "%d KB" % (n // 1024)
    return "%d bytes" % n


def empaquetar(cuerpo: bytes, unity_version: str = "5.x.x",
               unity_revision: str = "2022.3.47f1",
               nombre: str = "CAB-00000000000000000000000000000000",
               bloque: int = 131072) -> bytes:
    """Envuelve un cuerpo ya descomprimido en un UnityFS limpio (bloques LZ4HC).

    Se usa para rescatar archivos cuyo contenido está entero pero cuyo contenedor
    está roto (índice perdido, compresión mal etiquetada, relleno de ceros...).
    """
    import lz4.block as _lz4

    trozos = [cuerpo[i:i + bloque] for i in range(0, len(cuerpo), bloque)] or [b""]
    comps = [_lz4.compress(t, store_size=False, mode="high_compression") for t in trozos]

    info = b"\x00" * 16
    info += len(trozos).to_bytes(4, "big")
    for t, c in zip(trozos, comps):
        info += (len(t).to_bytes(4, "big") + len(c).to_bytes(4, "big")
                 + (3).to_bytes(2, "big"))          # 3 = LZ4HC
    info += (1).to_bytes(4, "big")                    # un solo nodo
    info += ((0).to_bytes(8, "big", signed=True)
             + len(cuerpo).to_bytes(8, "big", signed=True)
             + (4).to_bytes(4, "big") + _cstr(nombre))

    cab = (b"UnityFS\x00" + (8).to_bytes(4, "big") + _cstr(unity_version)
           + _cstr(unity_revision))
    cab += (0).to_bytes(8, "big", signed=True)     # tamaño: se rellena abajo
    cab += (len(info).to_bytes(4, "big")           # tamaño comprimido del índice
            + len(info).to_bytes(4, "big")         # tamaño real del índice
            + (0x40).to_bytes(4, "big"))           # índice sin comprimir; los bloques llevan LZ4HC
    cab += b"\x00" * ((-len(cab)) % 16)            # versión 8: índice alineado a 16
    total = len(cab) + len(info) + sum(len(c) for c in comps)
    cab = cab[:30] + total.to_bytes(8, "big", signed=True) + cab[38:]
    return cab + info + b"".join(comps)


def _nombre_cab(cuerpo: bytes) -> str:
    """Saca el nombre 'CAB-...' de dentro del cuerpo (para no inventarlo)."""
    i = cuerpo.find(b"CAB-")
    if i < 0:
        return "CAB-00000000000000000000000000000000"
    j = i
    while j < len(cuerpo) and 32 <= cuerpo[j] < 127 and j - i < 48:
        if cuerpo[j:j + 1] == b"/":            # el nombre acaba donde empieza la ruta
            break
        j += 1
    return cuerpo[i:j].decode("ascii", "replace")


def desenvolver_lzma(raw: bytes):
    """Rescata bundles cuyo contenido va en un flujo LZMA suelto.

    Caso real: un mod trae la cabecera UnityFS diciendo «bloques LZ4», pero detrás
    no hay índice ni bloques: hay un LZMA en crudo con TODO el contenido, terminado
    correctamente, y luego 1,5 MB de ceros hasta igualar el tamaño del original.
    Ningún lector lo abre así (ni ExaGear ni UnityPy: «decompression failed»), pero
    el contenido está entero: se descomprime y se vuelve a empaquetar limpio.

    Devuelve (bytes_nuevos, datos) o None.
    """
    import lzma

    h = read_header(raw)
    if not h:
        return None
    candidatos = [h["header_end"]]
    alin = (h["header_end"] + 15) // 16 * 16
    if alin != h["header_end"]:
        candidatos.append(alin)

    for off in candidatos:
        if off >= len(raw) or raw[off] != 0x5D:      # 0x5D = propiedades LZMA típicas
            continue
        props = raw[off]
        declarado = int.from_bytes(raw[off + 1:off + 5], "big")
        lc = props % 9
        resto = props // 9
        lp, pb = resto % 5, resto // 5
        if lc > 4 or lp > 4 or pb > 4:
            continue
        # el tamaño de diccionario que anuncia la cabecera miente a menudo
        # (pone 32 KB y el flujo necesita varios MB): se prueban de menor a mayor
        tamanos = [declarado] + [n for n in (1 << k for k in range(12, 28))
                                 if n != declarado]
        for dict_size in tamanos:
            filtros = [{"id": lzma.FILTER_LZMA1, "dict_size": dict_size,
                        "lc": lc, "lp": lp, "pb": pb}]
            try:
                d = lzma.LZMADecompressor(format=lzma.FORMAT_RAW, filters=filtros)
                cuerpo = d.decompress(raw[off + 5:])
            except Exception:  # noqa: BLE001
                continue
            if not d.eof or len(cuerpo) < 1024:
                continue                          # el flujo no está completo
            nombre = _nombre_cab(cuerpo)
            nuevo = empaquetar(cuerpo, h["unity_version"], h["unity_revision"], nombre)
            env, n, _err = _try_load(nuevo)
            if env is None or n == 0:
                continue
            usado = len(raw[off + 5:]) - len(d.unused_data)
            return nuevo, {
                "objetos": n,
                "cuerpo": len(cuerpo),
                "comprimido": usado,
                "relleno": len(d.unused_data),
                "nombre": nombre,
                "offset": off,
            }
    return None


def crypto_sigs(buf: bytes):
    """Saca (key_sig, data_sig) del bloque que precede a la info de bloques."""
    h = read_header(buf)
    if not h or not (h["flags"] & UNITYCN_FLAG):
        return None
    p = h["header_end"] + 4          # unknown_1
    p += 0x10 + 0x10 + 1             # data + key + pad
    data_sig = buf[p:p + 0x10]
    key_sig = buf[p + 0x10:p + 0x20]
    return key_sig, data_sig


# --------------------------------------------------------------------------
# abrir
# --------------------------------------------------------------------------
class Opened:
    def __init__(self, env, info, path, name):
        self.env = env
        self.info = info
        self.path = path
        self.name = name


def diagnostico(raw: bytes) -> dict:
    """Qué le pasa al archivo por fuera: tamaño declarado, bytes de más o de menos."""
    h = read_header(raw)
    if not h:
        return {"ok": False, "mensaje": "No empieza por 'UnityFS': no es un bundle UnityFS."}
    real, decl = len(raw), h["size"]
    sobran = max(0, real - decl)
    relleno = bool(sobran) and not raw[decl:].strip(b"\x00")
    faltan = max(0, decl - real)
    avisos = []
    if sobran:
        cola = raw[decl:]
        if cola and not cola.strip(b"\x00"):
            # relleno de ceros: así vienen los bundles del juego (se hace para que el
            # archivo pese igual que el de fábrica). No es un problema.
            avisos.append(f"El archivo lleva {sobran} bytes de relleno (ceros) al final: "
                          f"es normal en estos bundles, se hace para que pese igual que el "
                          f"original. El bundle de verdad ocupa {decl} bytes.")
        else:
            avisos.append(f"El archivo pesa {real} bytes pero su cabecera dice {decl}: "
                          f"le sobran {sobran} bytes al final que no son ceros. Muchos "
                          f"programas (y ExaGear) fallan con eso; con recortarlo basta.")
    if faltan:
        avisos.append(f"El archivo está cortado: pesa {real} y la cabecera dice {decl} "
                      f"(faltan {faltan} bytes).")
    if h["flags"] & UNITYCN_FLAG:
        avisos.append(f"Trae activada la bandera de cifrado (flags 0x{h['flags']:X}). "
                      f"Si el contenido está en claro, el juego intenta descifrarlo, "
                      f"falla y descarta el bundle sin avisar: el mod 'no hace nada'.")
    hdr = h["header_end"]
    comp = h["flags"] & 0x3F
    if (comp != 1 and raw[hdr:hdr + 1] == b"\x5d"
            and raw[-4096:].count(0) > 4000):
        avisos.append("El contenido de dentro está metido en un flujo LZMA suelto, con la "
                      "tabla de bloques perdida y relleno de ceros al final: ningún lector "
                      "lo abre así. El contenido está entero, dale a «Arreglar» y te lo "
                      "devuelve reempaquetado y usable.")
    return {"ok": True, "declarado": decl, "real": real, "sobran": sobran, "faltan": faltan,
            "relleno_ceros": relleno,
            "flags": h["flags"], "bandera_cifrado": bool(h["flags"] & UNITYCN_FLAG),
            "avisos": avisos}


def _tmp_with(data: bytes):
    fd, p = tempfile.mkstemp(suffix=".bundle")
    os.close(fd)
    with open(p, "wb") as fh:
        fh.write(data)
    return p


def _try_load(data: bytes):
    """Devuelve (env, n_objetos, error_legible)."""
    p = _tmp_with(data)
    try:
        with silencio():
            env = UnityPy.load(p)
        n = len(list(env.objects))
        return env, n, ""
    except Exception as e:
        txt = str(e).strip().splitlines()[0][:220]
        return None, 0, txt
    finally:
        try:
            os.remove(p)
        except OSError:
            pass


def open_bundle(path: str, key: str = "", name: str = "") -> Opened:
    raw = open(path, "rb").read()
    h = read_header(raw)
    if not h:
        raise ValueError("No es un UnityFS (falta la firma 'UnityFS' al principio).")
    d = diagnostico(raw)
    info = {
        "unity_version": h["unity_version"], "unity_revision": h["unity_revision"],
        "format": h["version"], "flags": h["flags"], "flags_out": h["flags"],
        "size": len(raw), "fake_flag": False, "encrypted": False,
        "header_size": h["header_end"], "note": "",
        "extra_bytes": d["sobran"], "declarado": d["declarado"], "faltan": d["faltan"],
        "reparado": False, "reparacion": "", "reparaciones": [], "diag": d,
    }

    variantes = [("tal cual", raw, False)]
    if d["sobran"]:
        variantes.append(
            (f"recortado al tamaño declarado (quita {d['sobran']} bytes sobrantes del final)",
             raw[:h["size"]], True))
    if h["flags"] & UNITYCN_FLAG:
        for lbl, dt, rep in list(variantes):
            hh = read_header(dt)
            variantes.append((lbl + " + bandera de cifrado quitada",
                              set_flags(dt, hh, hh["flags"] & ~UNITYCN_FLAG), True))

    vacio = None
    for lbl, dt, es_rep in variantes:
        env, n, err = _try_load(dt)
        info["reparaciones"].append({"intento": lbl, "ok": env is not None,
                                     "objetos": n, "error": err})
        if env is None:
            continue
        if n == 0:
            if vacio is None:
                vacio = (env, lbl, es_rep)
            continue
        if es_rep:
            info["reparado"] = True
            info["reparacion"] = lbl
            info["note"] = f"Archivo reparado: {lbl}."
        if "bandera" in lbl:
            info["fake_flag"] = True
            info["flags_out"] = h["flags"] & ~UNITYCN_FLAG
            info["note"] = (f"Traía la bandera de cifrado puesta sin estarlo "
                            f"(0x{h['flags']:X} → 0x{info['flags_out']:X}).")
        return Opened(env, info, path, name)

    # ¿el escritor desplazó los datos y no lo anotó en la cabecera?
    rec = None
    try:
        from antena import reconstruir as _reconstruir
        rec = _reconstruir(raw)
    except Exception:  # noqa: BLE001
        rec = None
    if rec:
        dt, k, env, n = rec
        info["reparado"] = True
        info["reparacion"] = "contenedor reconstruido (%d byte(s) desplazados)" % k
        info["note"] = ("Los datos venían %d byte(s) desplazados y la cabecera no lo "
                        "decía: contenedor rehecho, ahora abre con %d objetos." % (k, n))
        info["reparaciones"].append({"intento": "contenedor reconstruido",
                                     "ok": True, "objetos": n, "error": ""})
        return Opened(env, info, path, name)

    # ¿el contenido va en un LZMA suelto con el índice perdido?
    res_lz = desenvolver_lzma(raw)
    if res_lz:
        dt, datos = res_lz
        info["reparado"] = True
        info["reparacion"] = "contenido LZMA reempaquetado (%d objetos)" % datos["objetos"]
        info["note"] = (
            "Este archivo traía TODO su contenido dentro de un flujo LZMA, con la tabla "
            "de bloques perdida y %s de relleno de ceros al final: por eso no lo abría "
            "ningún lector. Le he sacado el contenido y le he hecho un contenedor nuevo: "
            "abre con %d objetos. El botón «Arreglar» te da el archivo listo."
            % (_legible(datos["relleno"]), datos["objetos"]))
        info["reparaciones"].append({"intento": "contenido LZMA reempaquetado",
                                     "ok": True, "objetos": datos["objetos"], "error": ""})
        env, n, err = _try_load(dt)
        if env is not None and n > 0:
            return Opened(env, info, path, name)

    if key:
        UnityPy.set_assetbundle_decrypt_key(key)
        try:
            for lbl, dt, _ in variantes:
                env, n, err = _try_load(dt)
                info["reparaciones"].append({"intento": "con la clave · " + lbl,
                                             "ok": env is not None, "objetos": n, "error": err})
                if env is not None and n > 0:
                    info["encrypted"] = True
                    info["note"] = "Cifrado UnityCN de verdad, abierto con la clave."
                    return Opened(env, info, path, name)
        finally:
            UnityPy.set_assetbundle_decrypt_key("")
        raise ValueError("La clave no abre este archivo. Revisa que sea la de 16 caracteres "
                         "de tu build (no la de acceso a la web).")

    if vacio is not None:
        env, lbl, es_rep = vacio
        info["note"] = ("El archivo abre pero está VACÍO por dentro (0 objetos): "
                        "no sirve como mod, no cambia nada en el juego.")
        if es_rep:
            info["reparado"] = True
            info["reparacion"] = lbl
        return Opened(env, info, path, name)

    probados = "; ".join(x["intento"] for x in info["reparaciones"])
    ultimo = info["reparaciones"][-1]["error"] if info["reparaciones"] else ""
    raise ValueError("No pude abrir este bundle. Probé: " + probados + ". Último error: " +
                     ultimo + " · Puede estar cifrado de verdad (necesita la clave UnityCN "
                     "del juego) o estar dañado/cortado.")


def reparar_bytes(raw: bytes):
    """Arregla solo lo de fuera (tamaño y bandera falsa) sin reempaquetar nada."""
    h = read_header(raw)
    if not h:
        raise ValueError("No es un UnityFS.")
    log = []
    data = raw
    if 0 < h["size"] < len(raw):
        log.append(f"recortados {len(raw) - h['size']} bytes sobrantes del final")
        data = raw[:h["size"]]
        h = read_header(data)
    if h["flags"] & UNITYCN_FLAG:
        cand = set_flags(data, h, h["flags"] & ~UNITYCN_FLAG)
        env, n, _ = _try_load(cand)
        if env is not None and n > 0:
            log.append(f"bandera de cifrado quitada (0x{h['flags']:X} → 0x{h['flags'] & ~UNITYCN_FLAG:X})")
            data = cand
            h = read_header(data)
        else:
            log.append("la bandera de cifrado parece de verdad: no se toca")
    data = fix_size(data)
    env, n, err = _try_load(data)
    if env is None or n == 0:
        # ¿contenido entero metido en un LZMA suelto con el índice perdido?
        res_lz = desenvolver_lzma(raw)
        if res_lz:
            dt, datos = res_lz
            log[:] = [x for x in log if "parece de verdad" not in x]
            log.append("el contenido venía dentro de un flujo LZMA con la tabla de bloques "
                       "perdida y %s de ceros al final: sacado y reempaquetado en un "
                       "contenedor nuevo" % _legible(datos["relleno"]))
            log.append("comprobado: abre y tiene %d objetos" % datos["objetos"])
            return dt, log, datos["objetos"]
        # último recurso: rehacer el contenedor (datos desplazados por el escritor)
        rec = None
        try:
            from antena import reconstruir as _reconstruir
            rec = _reconstruir(raw)
        except Exception:  # noqa: BLE001
            rec = None
        if rec:
            dt, k, env2, n2 = rec
            if any("parece de verdad" in x for x in log):
                # no era cifrado real: lo que fallaba era el contenedor desalineado
                log[:] = [x for x in log if "parece de verdad" not in x]
                try:
                    hh = read_header(dt)
                    log.insert(0, "bandera de cifrado quitada (0x%X → 0x%X)"
                               % (read_header(raw)["flags"], hh["flags"]))
                except Exception:  # noqa: BLE001
                    pass
            log.append("contenedor reconstruido: los datos venían %d byte(s) "
                       "desplazados y la cabecera no lo decía" % k)
            log.append("comprobado: abre y tiene %d objetos" % n2)
            return dt, log, n2
        raise ValueError("aun así no abre" + (f": {err}" if err else " (0 objetos)"))
    log.append(f"comprobado: abre y tiene {n} objetos")
    return data, log, n


def brute_force_key(meta_path: str, key_sig: bytes, data_sig: bytes):
    from UnityPy.helpers.ArchiveStorageManager import brute_force_key as bf
    with silencio():
        return bf(meta_path, key_sig, data_sig)


# --------------------------------------------------------------------------
# objetos
# --------------------------------------------------------------------------
def iter_objects(env):
    for o in env.objects:
        try:
            with silencio():
                tt = o.read_typetree()
        except Exception:
            tt = None
        yield o, tt


def obj_name(o, tt) -> str:
    if isinstance(tt, dict):
        n = tt.get("m_Name")
        if n:
            return n
    try:
        return o.peek_name() or ""
    except Exception:
        return ""


def list_objects(env):
    rows = []
    for o, tt in iter_objects(env):
        rows.append({"id": str(o.path_id), "type": o.type.name,
                     "name": obj_name(o, tt), "readable": tt is not None})
    return rows


def flat(v, p="", out=None, max_list=600):
    out = {} if out is None else out
    if isinstance(v, dict):
        for k, x in v.items():
            flat(x, f"{p}.{k}" if p else k, out, max_list)
    elif isinstance(v, (list, tuple)):
        for i, x in enumerate(v[:max_list]):
            flat(x, f"{p}[{i}]", out, max_list)
        if len(v) > max_list:
            out[p + "._len"] = len(v)
    else:
        out[p] = v
    return out


def short(v, n=200):
    """Texto corto y seguro para la tabla: nunca revienta con bytes ni objetos raros."""
    if isinstance(v, str):
        s = v
    elif isinstance(v, (bytes, bytearray)):
        s = "<%d bytes>" % len(v)
    else:
        try:
            s = json.dumps(v, ensure_ascii=False, default=str)
        except Exception:  # noqa: BLE001
            s = str(v)
    s = s.encode("utf-8", "replace").decode("utf-8")   # fuera surrogates sueltos
    return s if len(s) <= n else s[:n] + "…"


def deep_diff(a, b, path="", out=None, limit=40000):
    out = [] if out is None else out
    if len(out) >= limit:
        return out
    if isinstance(a, dict) and isinstance(b, dict):
        for k in a:
            if k not in b:
                out.append({"path": f"{path}.{k}" if path else k, "a": short(a[k]), "b": None})
            else:
                deep_diff(a[k], b[k], f"{path}.{k}" if path else k, out, limit)
        for k in b:
            if k not in a:
                out.append({"path": f"{path}.{k}" if path else k, "a": None, "b": short(b[k])})
        return out
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        for i in range(min(len(a), len(b))):
            deep_diff(a[i], b[i], f"{path}[{i}]", out, limit)
        if len(a) != len(b):
            out.append({"path": path + "._len", "a": len(a), "b": len(b)})
        return out
    if a != b:
        out.append({"path": path, "a": short(a), "b": short(b)})
    return out


_PART = re.compile(r"[^.\[\]]+|\[\d+\]")


def get_by_path(root, path):
    cur = root
    for part in _PART.findall(path):
        if part.startswith("["):
            cur = cur[int(part[1:-1])]
        else:
            cur = cur[part]
    return cur


def set_by_path(root, path, value):
    parts = _PART.findall(path)
    cur = root
    for i, part in enumerate(parts):
        last = i == len(parts) - 1
        if part.startswith("["):
            idx = int(part[1:-1])
            if not isinstance(cur, list) or idx >= len(cur):
                raise ValueError(f"no existe {part}")
            if last:
                cur[idx] = value
                return
            cur = cur[idx]
        else:
            if not isinstance(cur, dict) or part not in cur:
                raise ValueError(f"no existe el campo {part}")
            if last:
                cur[part] = value
                return
            cur = cur[part]


def coerce(old, raw):
    if isinstance(old, bool):
        return str(raw).lower() in ("1", "true", "si", "sí", "yes")
    if isinstance(old, int) and not isinstance(old, bool):
        return int(float(raw))
    if isinstance(old, float):
        return float(raw)
    if isinstance(old, str):
        return str(raw)
    if old is None:
        return raw
    raise ValueError(f"tipo no soportado ({type(old).__name__})")


CLAVES_RESUMEN = ("m_Name", "m_Script", "m_GameObject", "m_Container", "m_PreloadTable",
                  "m_Assets", "m_ClassName", "m_ClassName", "m_AssetBundleName")
TIPOS_SCRIPT = ("MonoScript", "MonoBehaviour")


def resumen_objeto(o, tt):
    """Foto corta de un objeto, para poder decir qué era algo que desapareció."""
    d = {"pid": str(o.path_id), "type": o.type.name, "name": obj_name(o, tt),
         "campos": []}
    try:
        f = flat(tt, max_list=40)
    except Exception:
        f = {}
    for p, v in f.items():
        if len(d["campos"]) >= 8:
            break
        if any(k in p for k in CLAVES_RESUMEN):
            d["campos"].append({"path": p, "value": short(v, 140)})
    d["es_script"] = o.type.name in TIPOS_SCRIPT
    return d


def _categoria(path):
    if any(k in path for k in ("m_Container", "m_PreloadTable", "m_Assets")):
        return "indice"
    if "m_Name" in path:
        return "nombre"
    return "campo"


# Tipos cuyo contenido no tiene sentido comparar campo por campo: son programas
# ya compilados (o blobs) y entre dos builds cambia todo por dentro. Compararlos
# así generaba cientos de miles de filas y tumbaba la web (JSON de 400 MB).
SIN_DIFF_INTERNO = {"Shader", "TextAsset", "AudioClip", "Mesh"}

MAX_CAMBIOS = 4000


def es_tabla_shaders(env) -> bool:
    """¿Este bundle es la tabla de shaders (`shaders.*`) y no un arma/ropa/pared?"""
    sh = mat = 0
    for o in env.objects:
        if o.type.name == "Shader":
            sh += 1
        elif o.type.name == "Material":
            mat += 1
    return sh >= 20 and mat <= max(6, sh * 0.35)


def mapa_shaders(env) -> dict:
    """{nombre: [path_id, ...]} de los shaders del bundle."""
    out = {}
    for o, tt in iter_objects(env):
        if o.type.name != "Shader" or not isinstance(tt, dict):
            continue
        nm = ""
        pf = tt.get("m_ParsedForm")
        if isinstance(pf, dict):
            nm = pf.get("m_Name") or ""
        if not nm:
            nm = tt.get("m_Name") or ""
        out.setdefault(str(nm), []).append(str(o.path_id))
    return out


def compare_envs(env_a, env_b):
    """Diferencias completas: campos cambiados, objetos borrados y objetos nuevos."""
    A = {str(o.path_id): (o, tt) for o, tt in iter_objects(env_a) if tt is not None}
    B = {str(o.path_id): (o, tt) for o, tt in iter_objects(env_b) if tt is not None}
    cambios = []
    truncado = False
    for pid in sorted(set(A) & set(B), key=str):
        oa_, ta = A[pid]
        tb = B[pid][1]
        nm = ta.get("m_Name") or obj_name(oa_, ta)
        if oa_.type.name in SIN_DIFF_INTERNO:
            if ta != tb:
                cambios.append({"pid": pid, "name": nm, "type": oa_.type.name,
                                "path": "(contenido compilado)",
                                "a": short(ta, 60), "b": short(tb, 60),
                                "categoria": "contenido"})
            continue
        for ch in deep_diff(ta, tb):
            if len(cambios) >= MAX_CAMBIOS:
                truncado = True
                break
            cambios.append({"pid": pid, "name": nm, "type": oa_.type.name,
                            "path": ch["path"], "a": ch["a"], "b": ch["b"],
                            "categoria": _categoria(ch["path"])})
        if truncado:
            break
    borrados = [resumen_objeto(*A[p]) for p in sorted(set(A) - set(B), key=str)]
    agregados = [resumen_objeto(*B[p]) for p in sorted(set(B) - set(A), key=str)]
    indice = [c for c in cambios if c["categoria"] == "indice"]
    return {"cambios": cambios, "borrados": borrados, "agregados": agregados,
            "indice": indice, "objetos_cambiados": sorted({c["pid"] for c in cambios}, key=str),
            "solo_original": borrados, "solo_mod": agregados, "truncado": truncado,
            "objetos_a": len(A), "objetos_b": len(B)}


def apply_rules(env, rules, log=None, match="pid"):
    """Aplica reglas. Cada regla: {pid|name, path, value}; match='pid'|'name'."""
    log = [] if log is None else log
    cache = {str(o.path_id): (o, tt) for o, tt in iter_objects(env) if tt is not None}
    por_nombre = {}
    for pid, (o, tt) in cache.items():
        nm = str(tt.get("m_Name") or "").strip()
        if nm:
            por_nombre.setdefault(nm.lower(), []).append(pid)
    ok = 0
    for r in rules:
        pid = str(r.get("pid", ""))
        path = (r.get("path") or "").strip()
        modo = r.get("match") or match
        objetivo = pid if pid in cache else None
        if objetivo is None or modo == "name":
            nm = str(r.get("name") or "").lower()
            cands = por_nombre.get(nm, []) if nm else []
            if r.get("type"):
                cands = [p for p in cands
                         if cache[p][0].type.name.lower() == str(r["type"]).lower()]
            if cands:
                objetivo = cands[0]
                if len(cands) > 1:
                    log.append(f"· '{r.get('name')}' aparece {len(cands)} veces: "
                               f"uso el Path ID {objetivo}")
        if objetivo is None:
            log.append(f"✗ no encuentro el objeto {r.get('name') or ('Path ID ' + pid)}")
            continue
        o, tt = cache[objetivo]
        try:
            old = get_by_path(tt, path)
            new = coerce(old, r.get("value"))
            set_by_path(tt, path, new)
            with silencio():
                o.save_typetree(tt)
            cache[objetivo] = (o, tt)
            ok += 1
            log.append(f"✓ {objetivo} · {path}: {old} → {new}")
        except Exception as e:
            log.append(f"✗ {objetivo} · {path}: {e}")
    return ok, log


def _serialized_files(env):
    out, seen = [], set()
    for f in env.files.values():
        subs = getattr(f, "files", None)
        if isinstance(subs, dict):
            for sf in subs.values():
                objs = getattr(sf, "objects", None)
                if isinstance(objs, dict) and id(sf) not in seen:
                    seen.add(id(sf))
                    out.append(sf)
        objs = getattr(f, "objects", None)
        if isinstance(objs, dict) and id(f) not in seen:
            seen.add(id(f))
            out.append(f)
    return out


def delete_objects(env, pids, log=None):
    """Borra objetos por Path ID y limpia las referencias del índice del bundle."""
    log = [] if log is None else log
    pids = {str(p) for p in pids}
    n = 0
    for sf in _serialized_files(env):
        for pid in list(sf.objects):
            if str(pid) in pids:
                del sf.objects[pid]
                n += 1
    log.append(f"borrados {n} objeto(s)")
    if not n:
        return 0, log
    for o, tt in list(iter_objects(env)):
        if not isinstance(tt, dict):
            continue
        tocado = False
        for key in ("m_Container", "m_PreloadTable", "m_Assets"):
            cont = tt.get(key)
            if not isinstance(cont, list):
                continue
            nuevos = []
            for e in cont:
                asset = e.get("asset") if isinstance(e, dict) else None
                ref = str(asset.get("m_PathID", "")) if isinstance(asset, dict) else ""
                if ref and ref in pids:
                    tocado = True
                    continue
                nuevos.append(e)
            if len(nuevos) != len(cont):
                tt[key] = nuevos
        if tocado:
            try:
                with silencio():
                    o.save_typetree(tt)
                log.append(f"índice de {tt.get('m_Name') or o.path_id}: "
                           f"referencias a lo borrado quitadas")
            except Exception as e:
                log.append(f"✗ no pude limpiar el índice de {o.path_id}: {e}")
    return n, log


# --------------------------------------------------------------------------
# huesos (hitbox)
# --------------------------------------------------------------------------
def _marca_hitbox(nombre: str) -> str:
    n = (nombre or "").lower()
    if "head" in n:
        return "cabeza"
    if "neck" in n:
        return "cuello"
    if "spine" in n:
        return "columna"
    if "hip" in n or "pelvis" in n:
        return "cadera"
    if "hand" in n or "wrist" in n:
        return "mano"
    if "foot" in n or "ankle" in n:
        return "pie"
    if "weapon" in n:
        return "arma"
    return ""


def bone_list(env):
    out = []
    for o, tt in iter_objects(env):
        if not isinstance(tt, dict):
            continue
        md = tt.get("meshData")
        if isinstance(md, dict) and isinstance(md.get("umaBones"), list):
            bones = []
            for i, b in enumerate(md["umaBones"]):
                if not isinstance(b, dict):
                    continue
                nombre = b.get("name", "")
                bones.append({
                    "i": i,
                    "name": nombre,
                    "parent": b.get("parent", 0),
                    "pos": [round(float(b.get("position", {}).get(k, 0)), 5) for k in "xyz"],
                    "rot": [round(float(b.get("rotation", {}).get(k, 0)), 5) for k in "xyzw"],
                    "scale": [round(float(b.get("scale", {}).get(k, 0)), 5) for k in "xyz"],
                    "zona": _marca_hitbox(nombre),
                })
            out.append({"pid": str(o.path_id), "name": tt.get("m_Name", ""),
                        "mesh": tt.get("meshName", ""), "bones": bones,
                        "con_huesos": len(bones)})
    return out


# --------------------------------------------------------------------------
# guardar
# --------------------------------------------------------------------------
def save_bundle(env, packer="original"):
    with silencio():
        try:
            out = env.file.save(packer=packer)
        except Exception:
            out = env.file.save()
    return fix_size(strip_encrypt_flag(out))


def force_header_from(out: bytes, target_buf: bytes):
    """Iguala la versión de Unity declarada a la del bundle de destino (si cabe igual)."""
    ho, ht = read_header(out), read_header(target_buf)
    if not ho or not ht:
        return out, ""
    if (ho["unity_version"], ho["unity_revision"]) == (ht["unity_version"], ht["unity_revision"]):
        return out, ""
    if ho["header_end"] != ht["header_end"]:
        return out, "la versión de Unity del destino no se pudo copiar (cabecera distinta)"
    body = out[12:]
    out2 = out[:12] + target_buf[12:ht["header_end"]] + body[ht["header_end"] - 12:]
    return fix_size(out2), f"versión de Unity ajustada a {ht['unity_revision']}"


def pad_to(out: bytes, size: int) -> bytes:
    """Rellena con ceros hasta `size` SIN tocar el tamaño declarado en la cabecera.

    Es lo que hacen los bundles del juego: declaran lo que ocupa el bundle de
    verdad (p. ej. 20172) y luego llevan ceros hasta igualar el del de fábrica
    (46640). Si se declarara el total, el lector buscaría la tabla de bloques al
    final y caería en los ceros → «no se descomprime».
    """
    if len(out) >= size:
        return out
    h = read_header(out)
    declarado = len(out)
    total = out + b"\x00" * (size - len(out))
    if h:
        h2 = dict(h)
        h2["size"] = declarado
        try:
            total = set_size(total, h, declarado)
        except Exception:  # noqa: BLE001
            pass
    return total


def copy_index_from(env_src, env_tgt, log=None):
    """Iguala el índice (listas 'Items') al del bundle de destino."""
    log = [] if log is None else log
    src = {str(o.path_id): (o, tt) for o, tt in iter_objects(env_src) if tt is not None}
    n = 0
    for o, tt in iter_objects(env_tgt):
        if not isinstance(tt, dict) or "Items" not in tt:
            continue
        pid = str(o.path_id)
        if pid not in src:
            continue
        so, _ = src[pid]
        try:
            with silencio():
                so.save_typetree(tt)
            n += 1
            log.append(f"índice igualado al destino en Path ID {pid} ({tt.get('m_Name') or 'indexer'})")
        except Exception as e:
            log.append(f"✗ no pude copiar el índice {pid}: {e}")
    return n, log
