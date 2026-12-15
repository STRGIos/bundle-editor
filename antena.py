#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Antena — motor de la pestaña «Avatares antena». Versión 3: sobre UnityPy.

QUÉ HACE
========
Coge un bundle de avatar (UnityFS) y le pone un valor a `e33` en las matrices de
`meshData.bindPoses` (tipo Matrix4x4f). Ese es el efecto «antena».

POR QUÉ FUNCIONA
================
Cada avatar UMA guarda en `meshData.bindPoses` un array de Matrix4x4f: las matrices
inversas de bind pose del skinning, una por hueso. Cada matriz son 16 floats:

    e00 e01 e02 e03 | e10 e11 e12 e13 | e20 e21 e22 e23 | e30 e31 e32 e33

En un avatar sano la última fila es (0, 0, 0, 1). e33 multiplica la componente w
(homogénea): al subirlo a 100, cada vértice sale con w ≈ 100 y el pipeline estira
el modelo hacia arriba. Solo cambian 4 bytes por matriz (de hecho 2: 80 3F → C8 42).

POR QUÉ AHORA ABRE TODO (lo que fallaba antes)
==============================================
La versión anterior leía el contenedor UnityFS a mano. Eso se rompía con:
  · la bandera 0x200, que según la versión de Unity significa «cifrado UnityCN»
    (builds viejas) o «la tabla de bloques va con relleno de alineación» (2022+);
  · bloques LZ4/LZ4HC/LZMA con relleno de alineación entre bloques;
  · bundles con varios archivos internos y árboles de tipos.
Ahora el contenedor y el SerializedFile los lee UnityPy (la referencia del sector):
sabe de todo eso, y además interpreta el árbol de tipos, así que las matrices se
localizan por su nombre real (`meshData.bindPoses`), no por heurística de bytes.

Se conserva el barrido de bytes como plan B para los objetos cuyo árbol de tipos
no viene en el archivo (ahí no hay forma de saber el nombre del campo).

FORMATO DE SALIDA
=================
Se guarda con la compresión original del archivo y se corrige el tamaño declarado
en la cabecera. La bandera de cifrado falsa (0x200 en builds viejas con el
contenido en claro) se queda fuera: era la culpable de que el juego descartara el
archivo «sin hacer nada».
"""

from __future__ import annotations

import contextlib
import io
import json
import math
import os
import re
import struct
import time
import zipfile

import UnityPy

FIRMA = b"UnityFS"

NONE, LZMA, LZ4, LZ4HC = 0, 1, 2, 3
NOMBRE_COMP = {NONE: "sin comprimir", LZMA: "LZMA", LZ4: "LZ4", LZ4HC: "LZ4HC"}

F_COMBINADO = 0x40
F_INFO_AL_FINAL = 0x80
F_200 = 0x200

TAM_MATRIZ = 64          # Matrix4x4f = 16 floats
OFF_E33 = 60             # e33 = el decimosexto float
MAX_MATRICES = 8192      # tope de cordura por array

# Clave UnityCN activa (la de la pestaña «Clave»). Vacío = sin clave.
CLAVE = ""


class AntenaError(Exception):
    """Error de formato, explicado en cristiano para que la web lo pueda mostrar."""


@contextlib.contextmanager
def silencio():
    """UnityPy escupe avisos por stdout cuando algo falla: aquí se tapan."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        yield


def poner_clave(k):
    """Clave UnityCN activa (16 caracteres). Vacío = sin clave."""
    global CLAVE
    CLAVE = (k or "").strip()


# ---------------------------------------------------------------------------
# cabecera UnityFS (solo para diagnóstico; no se usa para leer datos)
# ---------------------------------------------------------------------------
def es_bundle(raw):
    return bytes(raw[:len(FIRMA)]) == FIRMA


def _cstr(raw, p):
    fin = raw.find(b"\x00", p)
    if fin < 0:
        raise AntenaError("Cadena sin terminar en la cabecera del bundle")
    return raw[p:fin].decode("utf-8", "replace"), fin + 1


def _version_unity(txt):
    """'2022.3.47f1' -> (2022, 3, 47). Si no se entiende, (0,)."""
    m = re.match(r"\s*(\d+)(?:\.(\d+))?(?:\.(\d+))?", txt or "")
    if not m:
        return (0,)
    return tuple(int(x) for x in m.groups() if x is not None)


def _200_es_cifrado(h):
    """¿La bandera 0x200 de este archivo significa cifrado o relleno?

    Unity cambió el significado a partir de 2020.3.34 / 2021.3.2 / 2022.1.1:
    antes era «UnityCN cifrado», después «la tabla de bloques lleva relleno de
    alineación». Confundirlas es lo que hacía que unos archivos no abrieran y que
    a otros se les intentara quitar una bandera que no sobraba.
    """
    v = _version_unity(h["unity_revision"])
    if v < (2020,):
        return True
    if v[0] == 2020 and v < (2020, 3, 34):
        return True
    if v[0] == 2021 and v < (2021, 3, 2):
        return True
    if v[0] == 2022 and v < (2022, 1, 1):
        return True
    return False


def _cabecera(raw):
    """Lee la cabecera del UnityFS (la cabecera nunca va cifrada)."""
    if not es_bundle(raw):
        raise AntenaError("No es un bundle UnityFS (no empieza por «UnityFS»)")
    p = len(FIRMA)
    if raw[p:p + 1] != b"\x00":
        raise AntenaError("Cabecera UnityFS rara: falta el terminador")
    p += 1
    version = struct.unpack_from(">I", raw, p)[0]
    p += 4
    unity_version, p = _cstr(raw, p)
    unity_revision, p = _cstr(raw, p)
    declarado = struct.unpack_from(">q", raw, p)[0]
    p += 8
    ci = struct.unpack_from(">I", raw, p)[0]
    p += 4
    ui = struct.unpack_from(">I", raw, p)[0]
    p += 4
    pos_flags = p
    flags = struct.unpack_from(">I", raw, p)[0]
    p += 4
    if version >= 7:
        p = (p + 15) // 16 * 16
    if ci == 0 or ui == 0:
        raise AntenaError("La cabecera dice que la tabla de bloques está vacía")
    return {"version": version, "unity_version": unity_version,
            "unity_revision": unity_revision, "declarado": declarado,
            "ci": ci, "ui": ui, "flags": flags, "pos_flags": pos_flags, "p": p,
            "comp": flags & 0x3F, "al_final": bool(flags & F_INFO_AL_FINAL),
            "b200": bool(flags & F_200)}


def _poner_flags(raw, pos, flags):
    return raw[:pos] + struct.pack(">I", flags) + raw[pos + 4:]


def _fix_size(out):
    """Deja el tamaño declarado en la cabecera igual al real (nada de relleno)."""
    try:
        h = _cabecera(out)
    except AntenaError:
        return out
    if h["declarado"] == len(out):
        return out
    # el tamaño está justo detrás de los dos strings de versión
    p = len(FIRMA) + 1 + 4
    _uv, p = _cstr(out, p)
    _ur, p = _cstr(out, p)
    return out[:p] + struct.pack(">q", len(out)) + out[p + 8:]


# ---------------------------------------------------------------------------
# reconstruir el contenedor (archivos escritos con los datos desplazados)
# ---------------------------------------------------------------------------
def _fuera_cabecera(raw):
    """Offset donde empieza la tabla de bloques (ya alineado) y los dos strings."""
    p = len(FIRMA) + 1 + 4
    vp, p = _cstr(raw, p)
    ve, p = _cstr(raw, p)
    return p, vp, ve          # p = offset del tamaño declarado


def _tabla(raw, h):
    """Descomprime la tabla de bloques: (bloques, nodos, bytes_de_la_tabla)."""
    p = (h["p"] + 15) // 16 * 16
    comp = raw[p:p + h["ci"]]
    if len(comp) < h["ci"]:
        return None
    try:
        if h["comp"] == LZMA:
            import lzma
            info = lzma.decompress(comp)
        elif h["comp"] in (LZ4, LZ4HC):
            import lz4.block
            info = lz4.block.decompress(comp, uncompressed_size=h["ui"])
        else:
            info = comp
    except Exception:  # noqa: BLE001
        return None
    if len(info) < 20:
        return None
    q = 16
    try:
        nblk = struct.unpack_from(">I", info, q)[0]
        q += 4
        if nblk <= 0 or nblk > 100000:
            return None
        bloques = []
        for _ in range(nblk):
            u, c, f = struct.unpack_from(">IIH", info, q)
            q += 10
            bloques.append((u, c, f))
        nnode = struct.unpack_from(">I", info, q)[0]
        q += 4
        if nnode < 0 or nnode > 100000:
            return None
        nodos = []
        for _ in range(nnode):
            off, size, fl = struct.unpack_from(">QQI", info, q)
            q += 20
            fin = info.find(b"\x00", q)
            if fin < 0:
                return None
            nombre = info[q:fin].decode("utf-8", "replace")
            q = fin + 1
            nodos.append((off, size, fl, nombre))
    except struct.error:
        return None
    return bloques, nodos, info


def _construir(raw, h, info, bloques, cuerpo):
    """Arma un UnityFS limpio: cabecera + tabla comprimida + datos seguidos."""
    p, vp, ve = _fuera_cabecera(raw)
    comp = info
    if h["comp"] in (LZ4, LZ4HC, LZMA):
        try:
            if h["comp"] == LZMA:
                import lzma
                comp = lzma.compress(info)
            else:
                import lz4.block
                comp = lz4.block.compress(info, store_size=False,
                                          mode="high_compression" if h["comp"] == LZ4HC
                                          else "default")
        except Exception:  # noqa: BLE001
            comp = info
    flags = h["flags"] & ~F_200
    if comp is info:
        flags &= ~0x3F
    cab = bytearray()
    cab += FIRMA + b"\x00"
    cab += struct.pack(">I", h["version"])
    cab += vp.encode() + b"\x00" + ve.encode() + b"\x00"
    cab += struct.pack(">q", 0)                 # tamaño (se rellena al final)
    cab += struct.pack(">I", len(comp)) + struct.pack(">I", len(info))
    cab += struct.pack(">I", flags)
    while len(cab) % 16:
        cab += b"\x00"
    out = bytes(cab) + comp + cuerpo
    return _fix_size(out)


def _reconstruir(raw, h):
    """Rehace el bundle probando dónde empiezan de verdad los datos.

    Sirve para los archivos que salieron de un escritor que alineó los datos a 16
    pero no lo anotó en la cabecera: el lector empieza un byte antes, saca basura
    y el archivo «abre» con 0 objetos (o suelta un error de descompresión).
    Devuelve (bytes, desplazamiento, objetos) o None.
    """
    t = _tabla(raw, h)
    if not t:
        return None
    bloques, nodos, info = t
    total = sum(b[1] for b in bloques)
    if total <= 0:
        return None
    base = (h["p"] + 15) // 16 * 16 + h["ci"]
    for k in range(0, 16):
        ini = base + k
        if ini + total > len(raw):
            continue
        cuerpo = raw[ini:ini + total]
        if not cuerpo:
            continue
        try:
            dt = _construir(raw, h, info, bloques, cuerpo)
        except Exception:  # noqa: BLE001
            continue
        par, _err = _cargar(dt)
        if par and par[1] > 0:
            return dt, k, par[0], par[1]
    return None


def reconstruir(raw):
    """API pública: rehace el contenedor si los datos vienen desplazados.

    Devuelve (bytes_nuevos, desplazamiento, env, n_objetos) o None.
    """
    try:
        h = _cabecera(raw)
    except AntenaError:
        return None
    return _reconstruir(raw, h)


# ---------------------------------------------------------------------------
# abrir (UnityPy)
# ---------------------------------------------------------------------------
def _limpiar_error(e):
    txt = str(e).strip()
    primera = txt.splitlines()[0] if txt else e.__class__.__name__
    bajo = txt.lower()
    if "no key was provided" in bajo or "is encrypted" in bajo:
        return "viene cifrado con UnityCN y no hay clave puesta"
    if "corrupt input" in bajo or "decompress" in bajo:
        return "los bloques de datos no se descomprimen (bloque dañado o cortado)"
    if "none of the following" in bajo or "unsupported" in bajo:
        return "formato no soportado por el lector"
    return primera[:200]


def _cargar(dt):
    """(env, n_objetos) o (None, error legible)."""
    try:
        with silencio():
            env = UnityPy.load(io.BytesIO(dt))
        if env is None:
            return None, "el lector no devolvió nada"
        n = len(env.objects)
        return (env, n), ""
    except Exception as e:  # noqa: BLE001
        return None, _limpiar_error(e)


def _variantes(raw, h):
    """Interpretaciones razonables del archivo, de la más fiel a la más reparada.

    Devuelve (etiqueta, bytes, reparacion) — reparacion = "" si no se tocó nada.
    """
    out = [("tal cual", raw, "")]
    if 0 < h["declarado"] < len(raw):
        out.append(("sin los %d bytes que sobran al final" % (len(raw) - h["declarado"]),
                    raw[:h["declarado"]], "recortado"))
    if h["b200"] and _200_es_cifrado(h):
        base = list(out)
        for etiqueta, dt, rep in base:
            hh = _cabecera(dt)
            dt2 = _poner_flags(dt, hh["pos_flags"], hh["flags"] & ~F_200)
            out.append((etiqueta + " y sin la bandera de cifrado falsa", dt2,
                        (rep + "+sinbandera").strip("+")))
    return out


def _info(h, tamano, etiqueta, rep, objetos, con_clave, nota=""):
    return {
        "version": h["version"],
        "unity_version": h["unity_version"],
        "unity_revision": h["unity_revision"],
        "flags": h["flags"],
        "flags_out": (h["flags"] & ~F_200) if "sinbandera" in rep else h["flags"],
        "comp": h["comp"],
        "tamano": tamano,
        "declarado": h["declarado"],
        "relleno": max(0, tamano - h["declarado"]) if h["declarado"] else 0,
        "reparado": rep,
        "reparacion": etiqueta,
        "cifrado": con_clave,
        "flag_falsa": "sinbandera" in rep,
        "objetos": objetos,
        "nota": nota,
    }


def _alineadas(raw, h):
    """Variantes con relleno detrás de la tabla de bloques.

    Hay escritores (entre ellos la web vieja) que comprimen la tabla de bloques un
    byte o dos más corta que el original y dejan los datos sin alinear a 16. El
    lector, entonces, empieza a leer los datos un byte antes, saca basura y el
    archivo «abre» con 0 objetos — o directamente revienta con un error de
    descompresión. Metiendo el relleno justo ahí vuelve a cuadrar.
    """
    base = ((h["p"] + 15) // 16 * 16) + h["ci"]
    if base >= len(raw):
        return []
    orden = [(-base) % 16] + [k for k in range(1, 16) if k != (-base) % 16]
    out = []
    for k in orden:
        if k <= 0:
            continue
        for etiqueta, dt, rep in _variantes(raw, h):
            if len(dt) != len(raw):
                continue
            dt2 = _fix_size(dt[:base] + b"\x00" * k + dt[base:])
            out.append((etiqueta + " · %d byte(s) de relleno para alinear los datos" % k,
                        dt2, (rep + "+alineado").strip("+")))
    return out


def _probar(variantes, intentos, vacio):
    """Prueba una tanda de variantes. Devuelve ((env, info) | None, vacio)."""
    for etiqueta, dt, rep in variantes:
        par, err = _cargar(dt)
        intentos.append("%s → %s" % (etiqueta, "ok" if par else err))
        if par is None:
            continue
        env, n = par
        if n == 0:
            if vacio is None:
                vacio = (env, etiqueta, rep)
            continue
        nota = "Abierto con la variante: %s." % etiqueta if rep else ""
        try:
            hh = _cabecera(dt)
        except AntenaError:
            hh = {"version": 0, "unity_version": "", "unity_revision": "",
                  "flags": 0, "pos_flags": 0, "declarado": len(dt), "comp": 0, "p": 0,
                  "al_final": False, "b200": False}
        return (env, _info(hh, len(dt), etiqueta, rep, n, False, nota)), vacio
    return None, vacio


def abrir(raw):
    """Abre el bundle con UnityPy probando las interpretaciones razonables.

    Devuelve (env, info). Lanza AntenaError con un mensaje útil si no hay forma.
    """
    h = _cabecera(raw)
    intentos, vacio = [], None

    # 1) tal cual, recortado, sin la bandera falsa
    res, vacio = _probar(_variantes(raw, h), intentos, vacio)
    if res is not None:
        return res

    # 2) con los datos realineados (archivos escritos por herramientas chapuceras)
    res, vacio = _probar(_alineadas(raw, h), intentos, vacio)
    if res is not None:
        return res

    # 3) rehaciendo el contenedor: el escritor movió los datos y no lo anotó
    rec = _reconstruir(raw, h)
    if rec is not None:
        dt, k, env, n = rec
        try:
            hh = _cabecera(dt)
        except AntenaError:
            hh = h
        nota = ("Los datos venían %d byte(s) desplazados y la cabecera no lo decía: "
                "le he rehecho el contenedor y ya abre con %d objetos. Al aplicar el "
                "cambio se guarda ya bien." % (k, n))
        return env, _info(hh, len(dt), "contenedor reconstruido", "reconstruido", n,
                          False, nota)

    # 3.5) contenido entero dentro de un LZMA suelto, con el índice perdido
    try:
        import bundlecore as _bc
        res_lz = _bc.desenvolver_lzma(raw)
    except Exception:  # noqa: BLE001
        res_lz = None
    if res_lz:
        dt, datos = res_lz
        par, _err = _cargar(dt)
        if par:
            try:
                hh = _cabecera(dt)
            except AntenaError:
                hh = h
            nota = ("El contenido de este archivo venía entero dentro de un flujo LZMA, "
                    "con la tabla de bloques perdida y %s de ceros al final: por eso no "
                    "lo abría ningún lector. Sacado y reempaquetado en un contenedor "
                    "nuevo, abre con %d objetos."
                    % (_bc._legible(datos["relleno"]), datos["objetos"]))
            return par[0], _info(hh, len(dt), "contenido LZMA reempaquetado",
                                 "reconstruido", datos["objetos"], False, nota)

    # 3) con la clave UnityCN puesta
    if CLAVE:
        UnityPy.set_assetbundle_decrypt_key(CLAVE)
        try:
            tanda = _variantes(raw, h) + _alineadas(raw, h)
            for etiqueta, dt, rep in tanda:
                par, err = _cargar(dt)
                intentos.append("con la clave · %s → %s" % (etiqueta, "ok" if par else err))
                if par and par[1] > 0:
                    return par[0], _info(h, len(raw), etiqueta + " (con la clave)", rep,
                                         par[1], True,
                                         "Cifrado UnityCN de verdad, abierto con la clave.")
        finally:
            UnityPy.set_assetbundle_decrypt_key("")

    # 4) nada: explicar por qué
    if h["declarado"] and len(raw) < h["declarado"]:
        raise AntenaError(
            "El archivo viene CORTADO: la cabecera dice %d bytes y solo hay %d "
            "(faltan %d). Cópialo otra vez completo desde el juego/la ROM y vuelve a "
            "probarlo." % (h["declarado"], len(raw), h["declarado"] - len(raw)))

    if vacio is not None:
        env, etiqueta, rep = vacio
        extra = ""
        if "alineado" in (rep or ""):
            extra = (" Le he puesto el relleno que le faltaba y sigue sin objetos: "
                     "el contenido de dentro está dañado, no solo la cabecera.")
        return env, _info(h, len(raw), etiqueta, rep, 0, False,
                          "El archivo abre pero está VACÍO por dentro (0 objetos): "
                          "no sirve como mod, no cambia nada en el juego." + extra)

    raise AntenaError(
        "No pude abrir este bundle. Probé: " + " | ".join(intentos[:8]) +
        ". Puede estar cifrado de verdad (haría falta la clave UnityCN de tu build) "
        "o venir cortado/dañado al copiarlo.")


def leer(raw):
    """Datos del contenedor, sin las matrices (para informes y el dump)."""
    env, info = abrir(raw)
    nombres = []
    try:
        nombres = list(getattr(env.file, "files", {}) or {})
    except Exception:  # noqa: BLE001
        nombres = []
    d = dict(info)
    d.update({"size": info["tamano"], "nodes": nombres,
              "tabla": info["reparacion"] or "tal cual",
              "objetos": info["objetos"]})
    return d


# ---------------------------------------------------------------------------
# encontrar las matrices
# ---------------------------------------------------------------------------
def _nombre(o, tt):
    if isinstance(tt, dict) and tt.get("m_Name"):
        return str(tt["m_Name"])
    try:
        return o.peek_name() or ""
    except Exception:  # noqa: BLE001
        return ""


def _e33_de(mat):
    """Valor de e33 de una matriz del árbol de tipos (dict o lista de 16)."""
    try:
        if isinstance(mat, dict):
            v = mat.get("e33")
            return float(v) if v is not None else None
        if isinstance(mat, (list, tuple)) and len(mat) >= 16:
            return float(mat[15])
    except (TypeError, ValueError):
        return None
    return None


def _poner(mat, valor, fila=False):
    """Escribe e33 (o la fila entera e30..e33) en una matriz.

    La antena grande y la de mano de los archivos que funcionan llevan la FILA
    completa a 20: (e30, e31, e32, e33) = (20, 20, 20, 20). Con solo e33 el
    resultado se queda corto. Por eso `fila=True` escribe los cuatro.
    """
    v = float(valor)
    if isinstance(mat, dict):
        mat["e33"] = v
        if fila:
            mat["e30"] = v
            mat["e31"] = v
            mat["e32"] = v
        return True
    if isinstance(mat, list) and len(mat) >= 16:
        mat[15] = v
        if fila:
            mat[12] = v
            mat[13] = v
            mat[14] = v
        return True
    return False


def _fila_de(mat):
    """(e30, e31, e32, e33) de una matriz del árbol."""
    try:
        if isinstance(mat, dict):
            return (float(mat.get("e30", 0.0)), float(mat.get("e31", 0.0)),
                    float(mat.get("e32", 0.0)), float(mat.get("e33", 0.0)))
        if isinstance(mat, (list, tuple)) and len(mat) >= 16:
            return tuple(float(x) for x in mat[12:16])
    except (TypeError, ValueError):
        pass
    return None


def _fila_sana(mat):
    """¿La matriz sigue siendo afín normal, (0,0,0,1)?"""
    f = _fila_de(mat)
    return bool(f) and all(abs(x) < 1e-6 for x in f[:3]) and abs(f[3] - 1.0) < 1e-6


def _normalizar(mat):
    """Devuelve la matriz a la fila (0,0,0,1). True si hubo que tocarla."""
    if _fila_sana(mat):
        return False
    return _poner(mat, 1.0, fila=False) and _cero_fila(mat)


def _cero_fila(mat):
    if isinstance(mat, dict):
        mat["e30"] = 0.0
        mat["e31"] = 0.0
        mat["e32"] = 0.0
        return True
    if isinstance(mat, list) and len(mat) >= 16:
        mat[12] = 0.0
        mat[13] = 0.0
        mat[14] = 0.0
        return True
    return False


def _matriz_ok(buf, o):
    """¿Hay aquí una Matrix4x4f de bind pose?

    Tiene que ser afín de verdad: última fila (0, 0, 0, e33). Y el e33 tiene que
    estar en uno de los dos estados posibles:
        · ~1.0   → avatar normal (la receta se aplica aquí)
        · >= 2   → ya lleva un valor de antena puesto
    """
    if o < 0 or o + TAM_MATRIZ > len(buf):
        return False
    try:
        v = struct.unpack_from("<16f", buf, o)
    except Exception:  # noqa: BLE001
        return False
    if v[12] != 0.0 or v[13] != 0.0 or v[14] != 0.0:
        return False
    e33 = v[15]
    if not math.isfinite(e33):
        return False
    if not (abs(e33 - 1.0) <= 1e-3 or 2.0 <= e33 <= 1e6):
        return False
    for x in v[:12]:
        if not math.isfinite(x) or abs(x) > 1e6:
            return False
    return True


def _barrido(buf, idx, o, minimo=1):
    """Busca arrays de matrices dentro de los bytes de UN objeto.

    Plan B para objetos sin árbol de tipos: se apoya en la forma de la matriz
    (la fila de ceros de e30/e31/e32) y, si el array lleva la cuenta delante
    (int32 = número de matrices), se exige que cuadre exacto.
    """
    salida, pos, fin = [], 0, len(buf)
    cero12 = b"\x00" * 12
    while True:
        hit = buf.find(cero12, pos, fin)
        if hit < 0:
            break
        ini = hit - 48          # (e30, e31, e32) son 12 ceros en +48
        if ini >= 0 and _matriz_ok(buf, ini):
            n = 0
            while ini + (n + 1) * TAM_MATRIZ <= fin and _matriz_ok(buf, ini + n * TAM_MATRIZ):
                n += 1
            cuenta = struct.unpack_from("<i", buf, ini - 4)[0] if ini >= 4 else 0
            if n >= minimo and (1 <= cuenta == n or n >= 2 or cuenta <= 0):
                e33 = [round(struct.unpack_from("<f", buf, ini + k * TAM_MATRIZ + OFF_E33)[0], 6)
                       for k in range(n)]
                salida.append({"objeto": idx, "path_id": o.path_id,
                               "tipo": getattr(o.type, "name", ""),
                               "nombre": _nombre(o, None), "campo": "barrido de bytes",
                               "matrices": n, "e33": e33, "origen": "barrido",
                               "ini": ini})
                pos = ini + n * TAM_MATRIZ
                continue
        pos = hit + 1
    return salida


def _mallas(env, profundo=False):
    """Arrays de matrices del bundle, con su referencia para poder tocarlos.

    Primero por árbol de tipos (nombre real del campo) y, si un objeto no tiene
    árbol o no se le encuentra nada, barrido de bytes de ese objeto.
    """
    mallas, pares = [], []
    for idx, o in enumerate(env.objects):
        try:
            with silencio():
                tt = o.read_typetree()
        except Exception:  # noqa: BLE001
            tt = None
        pares.append((o, tt))

        encontrado = False
        if isinstance(tt, dict):
            md = tt.get("meshData")
            if isinstance(md, dict):
                for clave, campo, extra in (("bindPoses", "meshData.bindPoses", False),
                                            ("extraBindPoses", "meshData.extraBindPoses", True)):
                    cont = md.get(clave)
                    if isinstance(cont, list) and cont:
                        mallas.append(_de_arbol(idx, o, tt, cont, campo, md=md, extra=extra))
                        encontrado = True
            if not encontrado:
                cont = tt.get("m_BindPose")
                if isinstance(cont, list) and cont:
                    mallas.append(_de_arbol(idx, o, tt, cont, "m_BindPose"))
                    encontrado = True

        if encontrado:
            continue
        if isinstance(tt, dict) and isinstance(tt.get("meshData"), dict):
            # trae meshData pero sin matrices: no hay nada que buscar a ciegas
            continue
        try:
            crudo = o.get_raw_data()
        except Exception:  # noqa: BLE001
            continue
        if not crudo:
            continue
        for e in _barrido(crudo, idx, o, minimo=2 if profundo else 1):
            e["_obj"] = o
            e["_buf"] = bytearray(crudo)
            mallas.append(e)
    return mallas, pares


def zona_hueso(nombre):
    """A qué parte del cuerpo pertenece un hueso. Para que la web lo diga claro."""
    n = (nombre or "").lower()
    if not n:
        return ""
    if "head" in n:
        return "cabeza"
    if "neck" in n:
        return "cuello"
    if "clav" in n:
        return "hombro/pecho"
    if "spine" in n:
        return "pecho/columna"
    if "hip" in n or "pelvis" in n or n.startswith("bip01") or "root" in n:
        return "cadera/raíz"
    if "hand" in n or "finger" in n or "wrist" in n:
        return "mano"
    if "forearm" in n:
        return "antebrazo"
    if "arm" in n:
        return "brazo"
    if "ankle" in n or "toe" in n or "foot" in n:
        return "pie"
    if "leg" in n or "thigh" in n or "calf" in n:
        return "pierna"
    if "weapon" in n:
        return "arma"
    if "backpack" in n:
        return "mochila"
    return ""


def tabla_huesos(md, extra=False):
    """Mapa índice-de-matriz → nombre del hueso, en el ORDEN de bindPoses.

    `meshData.bindPoses[i]` es la matriz del hueso `meshData.boneNameHashes[i]`, y
    ese hash se resuelve a un nombre con la lista `meshData.umaBones`. Con esto la
    web puede decir «estás tocando el hueso tal, zona cuello» en vez de «matriz 8».

    Con `extra=True` usa `extraBindPoses` / `extraBoneNameHashes` / `extraBones`,
    que es donde los aspectos de personaje (optionalavatar) guardan las matrices
    de la ropa: faldas, telas y huesos «Cheat_L / Cheat_R».
    """
    if not isinstance(md, dict):
        return []
    if extra:
        hashes = md.get("extraBoneNameHashes")
        lista = md.get("extraBones")
    else:
        hashes = md.get("boneNameHashes")
        lista = md.get("umaBones")
    if not isinstance(hashes, list):
        return []
    por_hash = {}
    for b in lista or []:
        if isinstance(b, dict) and "hash" in b:
            por_hash[b.get("hash")] = str(b.get("name") or "")
    out = []
    for i, h in enumerate(hashes):
        nombre = por_hash.get(h, "")
        out.append({"i": i, "name": nombre, "zona": zona_hueso(nombre)})
    return out


def _de_arbol(idx, o, tt, cont, campo, md=None, extra=False):
    e33 = []
    for mat in cont:
        v = _e33_de(mat)
        e33.append(round(v, 6) if v is not None else None)
    if md is None and isinstance(tt, dict):
        md = tt.get("meshData")
    return {"objeto": idx, "path_id": o.path_id,
            "tipo": getattr(o.type, "name", ""), "nombre": _nombre(o, tt),
            "campo": campo, "matrices": len(cont), "e33": e33, "origen": "arbol",
            "extra": bool(extra),
            "huesos": tabla_huesos(md, extra=extra) if isinstance(md, dict) else [],
            "_tt": tt, "_cont": cont}


# ---------------------------------------------------------------------------
# acciones
# ---------------------------------------------------------------------------
def analizar(raw, profundo=False):
    """Radiografía: qué matrices trae, cuántas y en qué estado."""
    env, info = abrir(raw)
    mallas, pares = _mallas(env, profundo=profundo)

    total = sum(m["matrices"] for m in mallas)
    unos = sum(1 for m in mallas for v in m["e33"] if v is not None and abs(v - 1.0) < 1e-6)
    cien = sum(1 for m in mallas for v in m["e33"] if v is not None and abs(v - 100.0) < 1e-3)
    otros = sum(1 for m in mallas for v in m["e33"] if v is None or abs(v - 1.0) >= 1e-6
                and abs(v - 100.0) >= 1e-3)

    lista = []
    for m in mallas:
        vals = sorted({v for v in m["e33"] if v is not None})
        hs = m.get("huesos") or []
        antena_h = hs[0] if hs else {"i": 0, "name": "", "zona": ""}
        lista.append({
            "path_id": m["path_id"],
            "archivo": m["nombre"],
            "offset": 0,
            "matrices": m["matrices"],
            "modo": m["origen"],
            "campo": m["campo"],
            "tipo": m["tipo"],
            "extra": bool(m.get("extra")),
            "e33_1": sum(1 for v in m["e33"] if v is not None and abs(v - 1.0) < 1e-6),
            "e33_100": sum(1 for v in m["e33"] if v is not None and abs(v - 100.0) < 1e-3),
            "e33_valores": vals[:8],
            "huesos": hs,
            "hueso_antena": antena_h,
            "tocado": [{"i": i, "name": (hs[i]["name"] if i < len(hs) else ""),
                        "v": v}
                       for i, v in enumerate(m["e33"])
                       if v is not None and abs(v - 1.0) > 1e-3][:80],
        })

    aviso = ""
    es_avatar = any((h.get("name") or "").lower() == "bone_head"
                    for m in mallas if not m.get("extra") for h in (m.get("huesos") or []))
    es_aspecto = any(m.get("extra") for m in mallas)
    if info["objetos"] == 0:
        aviso = ("El archivo está VACÍO por dentro (0 objetos). No es un mod: no "
                 "cambia nada en el juego.")
    elif not mallas:
        aviso = ("El archivo abre bien (%d objetos) pero no trae matrices de "
                 "bindPoses: no es un bundle de avatar, o las guarda de otra forma. "
                 "Prueba «Escaneo profundo»." % info["objetos"])
    elif mallas and es_aspecto and not es_avatar:
        aviso = ("Es un ASPECTO DE PERSONAJE (optionalavatar): sus matrices de ropa van en "
                 "extraBindPoses. Para este archivo elige el tipo «Aspecto de personaje» y "
                 "un valor de 100 (o el que quieras): eso es la antena de los aspectos.")
    elif mallas and not es_avatar:
        aviso = ("Este archivo NO es un avatar (no tiene el hueso bone_Head): es un "
                 "arma, una pared o un efecto. El modo antena no se le puede aplicar; "
                 "las matrices que salen aquí son ruido del barrido de bytes.")
    elif all(m["origen"] == "barrido" for m in mallas):
        aviso = ("Las matrices las he encontrado barriendo bytes (este archivo no "
                 "trae el árbol de tipos). Van bien, pero revisa el número antes de "
                 "aplicar.")
    elif info["flag_falsa"]:
        try:
            orig = _cabecera(raw)["flags"]
        except AntenaError:
            orig = info["flags"]
        aviso = ("Traía la bandera de cifrado puesta sin estarlo (0x%X → 0x%X). "
                 "Al aplicar se queda fuera, que era lo que hacía que el juego "
                 "descartara el archivo." % (orig, info["flags_out"]))

    return {
        "ok": True,
        "bundle": {
            "formato": info["version"],
            "unity": info["unity_revision"],
            "flags": "0x%02X" % info["flags"],
            "flags_out": "0x%02X" % info["flags_out"],
            "compresion": NOMBRE_COMP.get(info["comp"], str(info["comp"])),
            "tamano": info["tamano"],
            "declarado": info["declarado"],
            "relleno": info["relleno"],
            "archivos": len(info.get("nodes") or []) or 1,
            "objetos": info["objetos"],
            "tabla": info["reparacion"] or "tal cual",
            "cifrado": info["cifrado"],
            "bandera_falsa": info["flag_falsa"],
            "nota": info["nota"],
        },
        "aviso": aviso,
        "tipo": ("aspecto" if es_aspecto and not es_avatar
                 else "avatar" if es_avatar else "otro"),
        "mallas": lista,
        "totales": {
            "arrays": len(mallas),
            "matrices": total,
            "e33_1": unos,
            "e33_100": cien,
            "e33_otros": otros,
            "arrays_profundos": sum(1 for m in mallas if m["origen"] == "barrido"),
            "matrices_profundas": sum(m["matrices"] for m in mallas
                                      if m["origen"] == "barrido"),
        },
    }


def diagnostico(raw):
    """Explica qué le pasa a un archivo aunque no se pueda abrir (para la web)."""
    d = {"ok": False, "mensaje": "", "pista": ""}
    try:
        h = _cabecera(raw)
    except AntenaError as e:
        d["mensaje"] = str(e)
        return d
    d.update({
        "real": len(raw), "declarado": h["declarado"],
        "sobran": max(0, len(raw) - h["declarado"]) if h["declarado"] else 0,
        "faltan": max(0, h["declarado"] - len(raw)) if h["declarado"] else 0,
        "flags": "0x%02X" % h["flags"],
        "compresion": NOMBRE_COMP.get(h["comp"], str(h["comp"])),
        "cifrado": bool(h["b200"]) and _200_es_cifrado(h),
        "bandera_200_es_relleno": bool(h["b200"]) and not _200_es_cifrado(h),
        "tabla_al_final": h["al_final"],
        "version": h["version"], "unity": h["unity_revision"],
    })
    try:
        env, info = abrir(raw)
        d["ok"] = True
        d["objetos"] = info["objetos"]
        d["como_abre"] = info["reparacion"] or "tal cual"
        d["cifrado_de_verdad"] = info["cifrado"]
        d["flags_salida"] = "0x%02X" % info["flags_out"]
        return d
    except AntenaError as e:
        d["mensaje"] = str(e)

    if d["bandera_200_es_relleno"]:
        d["pista"] = ("En tu versión de Unity (2022+) la bandera 0x200 no es cifrado: "
                      "significa que la tabla de bloques lleva relleno de alineación. "
                      "No hay que quitarla.")
    elif d["cifrado"] and not CLAVE:
        d["pista"] = ("Viene con cifrado UnityCN y no hay clave puesta. Pega la clave de "
                      "tu build en la pestaña «Clave» (o pásame el global-metadata.dat y "
                      "te la saco) y vuelve a darle a Analizar.")
    elif d["cifrado"]:
        d["pista"] = "La clave puesta en «Clave» no abre este archivo. Revisa que sea la de tu build."
    elif d["sobran"]:
        d["pista"] = ("La cabecera dice %d bytes y el archivo pesa %d: sobran %d. "
                      "Con el botón «Arreglar» de la pestaña Escanear se arregla."
                      % (d["declarado"], d["real"], d["sobran"]))
    elif d["faltan"]:
        d["pista"] = "El archivo está cortado: le faltan %d bytes." % d["faltan"]
    return d


def dump(raw, nombre="", reglas=None, profundo=False, max_objetos=20000):
    """Volcado en texto de todo lo que hay dentro del bundle (para descargar)."""
    lineas = []
    w = lineas.append
    w("DUMP ANTENA")
    w("=" * 72)
    w("Archivo      : %s" % (nombre or "(sin nombre)"))
    w("Fecha        : %s" % time.strftime("%Y-%m-%d %H:%M:%S"))
    w("")

    try:
        h = _cabecera(raw)
    except AntenaError as e:
        w("NO SE PUDO LEER NI LA CABECERA")
        w("-" * 72)
        w(str(e))
        return "\n".join(lineas)

    w("CABECERA")
    w("-" * 72)
    w("  Formato UnityFS   : %d" % h["version"])
    w("  Versión Unity     : %s %s" % (h["unity_version"], h["unity_revision"]))
    w("  Flags             : 0x%02X  (compresión %s)" % (h["flags"],
                                                         NOMBRE_COMP.get(h["comp"], h["comp"])))
    w("  Bandera 0x200     : %s" % ("sí" if h["b200"] else "no"))
    if h["b200"]:
        w("     significado    : %s" % ("cifrado UnityCN" if _200_es_cifrado(h)
                                        else "relleno de alineación (no es cifrado)"))
    w("  Tabla de bloques  : %s" % ("al final" if h["al_final"] else "al principio"))
    w("  Tamaño real       : %d bytes" % len(raw))
    w("  Tamaño declarado  : %d bytes" % h["declarado"])
    w("  Relleno sobrante  : %d bytes" % max(0, len(raw) - h["declarado"]))
    w("")

    try:
        env, info = abrir(raw)
    except AntenaError as e:
        w("NO SE PUDO ABRIR")
        w("-" * 72)
        w(str(e))
        w("")
        d = diagnostico(raw)
        for k in ("sobran", "faltan", "cifrado", "pista"):
            if d.get(k) not in (None, ""):
                w("  %-16s %s" % (k + ":", d[k]))
        return "\n".join(lineas)

    w("APERTURA")
    w("-" * 72)
    w("  Variante usada    : %s" % (info["reparacion"] or "tal cual"))
    w("  Cifrado de verdad : %s" % ("sí (abierto con la clave)" if info["cifrado"] else "no"))
    w("  Flags de salida   : 0x%02X" % info["flags_out"])
    w("  Objetos           : %d" % info["objetos"])
    if info["nota"]:
        w("  Nota              : %s" % info["nota"])
    w("")

    mallas, pares = _mallas(env, profundo=profundo)
    w("OBJETOS (%d)" % len(pares))
    w("-" * 72)
    w("  %-22s %-14s %-46s %8s" % ("path_id", "tipo", "nombre", "bytes"))
    for o, tt in pares[:max_objetos]:
        try:
            tam = o.byte_size
        except Exception:  # noqa: BLE001
            tam = 0
        w("  %-22s %-14s %-46s %8d"
          % (o.path_id, getattr(o.type, "name", "?"), _nombre(o, tt)[:46], tam))
    if len(pares) > max_objetos:
        w("  … %d objetos más (recortado a %d líneas)" % (len(pares) - max_objetos, max_objetos))
    w("")

    total = sum(m["matrices"] for m in mallas)
    w("MATRICES (%d array(s), %d matriz/matrices, modo %s)"
      % (len(mallas), total, "profundo" if profundo else "normal"))
    w("-" * 72)
    if not mallas:
        w("  Este archivo no trae ningún array de matrices reconocible.")
        w("  Si es un assetindexer o una build rara, repite el dump con «Escaneo profundo».")
    for m in mallas:
        w("  Path ID %s · %s · %s" % (m["path_id"], m["nombre"], m["campo"]))
        w("     tipo %s · %d matrices · origen %s"
          % (m["tipo"], m["matrices"], m["origen"]))
        for k, v in enumerate(m["e33"]):
            w("       [%3d]  e33 = %s" % (k, "?" if v is None else ("%g" % v)))
        w("")

    if reglas:
        w("REGLAS UTILIZADAS")
        w("-" * 72)
        w(json.dumps(reglas, ensure_ascii=False, indent=2))
        w("")
    return "\n".join(lineas)


def _destino_k(modo, objetivo, k, valor):
    """Qué valor hay que dejar en la matriz k. None = no se toca.

    En los modos de antena se normaliza todo a 1 y solo la matriz del hueso de la
    antena se queda con el valor. Así un archivo que ya venía deformado vuelve a
    quedar bien en la misma pasada.
    """
    if objetivo is None:
        return valor
    if modo in MODOS_ANTENA:
        return valor if k in objetivo else 1.0
    return valor if k in objetivo else None


MODOS_ANTENA = ("antena", "grande", "mano")

# Índice de matriz de cada tipo de antena en un avatar (assetindexer).
#   · grande → matriz 0: el hueso raíz/cuerpo. Estira el avatar entero hacia arriba.
#   · mano   → matriz 4: el hueso del arma en la mano. Sale una antena fina del arma.
# Los dos se escriben con la FILA completa a `valor`, que es como vienen los
# archivos que funcionan en el juego: (e30,e31,e32,e33) = (20,20,20,20).
ANTENA_IDX = {"antena": 0, "grande": 0, "mano": 4}

# Receta del hueso de la mano: el archivo bueno renombra el hueso del arma
# (bone_Left_Weapon) a bone_Spine1, lo cuelga de la clavícula y lo escala.
# Se aplica solo en el modo «mano»; los números salen del archivo que funciona.
HUESO_MANO = {
    "desde": "bone_left_weapon",
    "nombre": "bone_Spine1",
    "padre": "bone_leftclav",
    "rot": (0.0, 0.6863211989402771, 3.6239077871869085e-06, 9.350973186883493e-07),
    "escala": {"male": 3.5555556, "female": 3.0},
}


def _indices_objetivo(modo, huesos, tabla):
    """Qué índices de matriz hay que tocar según el modo.

    Devuelve (set_de_indices | None, nota). None = todas las que cumplan la regla.
    """
    if modo in ANTENA_IDX:
        k = ANTENA_IDX[modo]
        nombre = ""
        if 0 <= k < len(tabla):
            nombre = tabla[k].get("name") or ""
        etiqueta = "antena grande (cuerpo)" if modo in ("antena", "grande") else "antena de mano"
        return {k}, "%s: matriz %d%s" % (
            etiqueta, k, (" · " + nombre) if nombre else "")
    if modo == "aspecto":
        return None, "aspecto de personaje: todas las extraBindPoses"
    if modo == "huesos":
        pedidos = huesos or []
        nombres = {str((h or {}).get("name") or "").lower(): (h or {}).get("i")
                   for h in tabla}
        idx = set()
        for x in pedidos:
            s = str(x).strip()
            if not s:
                continue
            if s.lstrip("-").isdigit():
                idx.add(int(s))
            elif s.lower() in nombres and nombres[s.lower()] is not None:
                idx.add(int(nombres[s.lower()]))
        return idx, "%d hueso(s) elegidos a mano" % len(idx)
    if modo == "todas":
        return None, "todas las matrices del array"
    return None, "las que están en 1"


def _rehacer_hueso_mano(tt, is_male):
    """Convierte el hueso del arma en el hueso falso de la antena de mano.

    Es lo que hace el archivo que funciona: bone_Left_Weapon pasa a llamarse
    bone_Spine1, se cuelga de la clavícula, se le pone escala 3.0/3.55 y una
    rotación de 180° en Y. Sin esto la matriz 4 no arrastra nada y no sale antena.
    """
    md = tt.get("meshData") if isinstance(tt, dict) else None
    if not isinstance(md, dict):
        return None
    bones = md.get("umaBones")
    if not isinstance(bones, list):
        return None
    por_nombre = {str(b.get("name") or "").lower(): b for b in bones if isinstance(b, dict)}
    objetivo = por_nombre.get(HUESO_MANO["desde"])
    padre = por_nombre.get(HUESO_MANO["padre"])
    if objetivo is None:
        return None
    # el hueso falso se cuelga del padre de la clavícula (el pecho), no de la
    # clavícula misma: es lo que lleva el archivo que funciona.
    if padre is not None and padre.get("parent") is not None:
        objetivo["parent"] = padre["parent"]
    elif padre is not None and "hash" in padre:
        objetivo["parent"] = padre["hash"]
    objetivo["name"] = HUESO_MANO["nombre"]
    pos = objetivo.get("position")
    if isinstance(pos, dict):
        pos["x"] = pos["y"] = pos["z"] = 0.0
    rot = objetivo.get("rotation")
    if isinstance(rot, dict):
        rot["x"], rot["y"], rot["z"], rot["w"] = HUESO_MANO["rot"]
    esc = objetivo.get("scale")
    if isinstance(esc, dict):
        v = HUESO_MANO["escala"]["male" if is_male else "female"]
        esc["x"] = esc["y"] = esc["z"] = v
    return "%s → %s" % (HUESO_MANO["desde"], HUESO_MANO["nombre"])


def aplicar(raw, valor=20.0, modo="antena", profundo=False, huesos=None, igualar=True):
    """Pone el valor de la antena.

    modo="antena"/"grande" → matriz 0 (cuerpo). El avatar se estira entero hacia
                             arriba. Es la antena grande de siempre.
    modo="mano"            → matriz 4 (el hueso del arma) + hueso falso de mano.
                             Antena fina que sale del arma/mano.
    modo="aspecto"         → aspectos de personaje (optionalavatar): todas las
                             `extraBindPoses` a `valor`. Aquí el valor normal es 100.
    modo="huesos"          → solo las matrices indicadas en `huesos`.
    modo="uno"/"todas"     → experimentos (deforman el cuerpo entero).

    Devuelve (bytes_nuevos, cambios, resumen).
    """
    valor = float(valor)
    if not math.isfinite(valor) or valor == 0:
        raise AntenaError("El valor tiene que ser un número distinto de 0")

    env, info = abrir(raw)
    if info["objetos"] == 0:
        raise AntenaError(
            "Este archivo está vacío por dentro (0 objetos): no es un mod, no hay "
            "nada que modificar. Seguramente se guardó mal al extraerlo.")

    mallas, pares = _mallas(env, profundo=profundo)
    if not mallas:
        raise AntenaError(
            "No he encontrado ninguna matriz de bindPoses en este archivo. "
            "Si es un assetindexer o una build rara, marca «Escaneo profundo» y "
            "vuelve a probar; si tampoco, no es un bundle de avatar.")

    fila = modo in MODOS_ANTENA
    cambios, vistos, tocados = [], set(), []
    resumen = {"arrays": len(mallas), "matrices": 0, "tocadas": 0, "saltadas": 0,
               "ya": 0, "restauradas": 0, "valores": [],
               "como": info["reparacion"] or "tal cual",
               "solo_e33": not fila, "modo": modo, "huesos": [], "nota": "",
               "huesos_cambiados": []}
    pendientes_barrido = {}

    avatares = aspectos = 0
    for m in mallas:
        cont = m.get("_cont")
        tabla = m.get("huesos") or []
        es_extra = bool(m.get("extra"))
        es_avatar = any((h.get("name") or "").lower() == "bone_head" for h in tabla)

        if modo == "aspecto":
            if not es_extra:
                continue
            aspectos += 1
        else:
            if es_extra:
                # las matrices de ropa no son la antena del cuerpo
                continue
            if es_avatar:
                avatares += 1
            if modo in MODOS_ANTENA or modo == "huesos":
                if not es_avatar:
                    continue

        objetivo, nota = _indices_objetivo(modo, huesos, tabla)
        resumen["nota"] = nota
        tocadas, antes_lista = 0, []
        if cont is not None:
            for k, mat in enumerate(cont):
                antes = _e33_de(mat)
                resumen["matrices"] += 1
                if antes is None:
                    resumen["saltadas"] += 1
                    continue
                vistos.add(round(antes, 4))
                antes_lista.append(round(antes, 4))
                destino = _destino_k(modo, objetivo, k, valor)
                if destino is None:
                    resumen["saltadas"] += 1
                    continue
                # en los modos de antena, las demás matrices se dejan limpias
                if fila and destino != valor and not _fila_sana(mat):
                    if _poner(mat, 1.0) and _cero_fila(mat):
                        tocadas += 1
                        resumen["restauradas"] += 1
                    continue
                if abs(antes - destino) < 1e-6 and (not fila or _fila_sana(mat) == (destino == 1.0)):
                    resumen["ya"] += 1
                    continue
                if _poner(mat, destino, fila=fila):
                    tocadas += 1
                    if abs(destino - valor) < 1e-9:
                        tocados.append(_nombre_hueso(tabla, k))
                    elif destino != 1.0:
                        resumen["restauradas"] += 1
            if tocadas:
                o = pares[m["objeto"]][0]
                with silencio():
                    o.save_typetree(m["_tt"])
        else:
            buf = pendientes_barrido.get(m["objeto"])
            if buf is None:
                buf = m["_buf"]
                pendientes_barrido[m["objeto"]] = buf
            ini = m["ini"]
            for k in range(m["matrices"]):
                p = ini + k * TAM_MATRIZ + OFF_E33
                if p + 4 > len(buf):
                    resumen["saltadas"] += 1
                    continue
                antes = struct.unpack_from("<f", buf, p)[0]
                resumen["matrices"] += 1
                vistos.add(round(antes, 4))
                antes_lista.append(round(antes, 4))
                destino = _destino_k(modo, objetivo, k, valor)
                if destino is None:
                    resumen["saltadas"] += 1
                    continue
                if abs(antes - destino) < 1e-6:
                    resumen["ya"] += 1
                    continue
                struct.pack_into("<f", buf, p, destino)
                if fila:
                    for j, off in enumerate((48, 52, 56)):
                        struct.pack_into("<f", buf, ini + k * TAM_MATRIZ + off, destino)
                tocadas += 1
                if abs(destino - valor) < 1e-9:
                    tocados.append(_nombre_hueso(tabla, k))
                elif destino != 1.0:
                    resumen["restauradas"] += 1

        if tocadas:
            resumen["tocadas"] += tocadas
            cambios.append({
                "path_id": m["path_id"],
                "archivo": m["nombre"],
                "campo": m["campo"],
                "offset": 0,
                "matrices": tocadas,
                "antes": sorted(set(antes_lista)),
                "despues": valor,
                "huesos": [x for x in tocados if x],
            })

    # modo mano: además hay que rehacer el hueso del arma
    if modo == "mano" and cambios:
        for m in mallas:
            if m.get("extra") or not m.get("huesos"):
                continue
            tt = m.get("_tt")
            md = tt.get("meshData") if isinstance(tt, dict) else None
            if not isinstance(md, dict):
                continue
            hecho = _rehacer_hueso_mano(tt, bool(md.get("isMale")))
            if hecho:
                o = pares[m["objeto"]][0]
                with silencio():
                    o.save_typetree(tt)
                resumen["huesos_cambiados"].append(hecho)

    for idx, buf in pendientes_barrido.items():
        o = pares[idx][0]
        try:
            with silencio():
                o.set_raw_data(bytes(buf))
        except Exception:  # noqa: BLE001
            pass

    resumen["huesos"] = sorted(set(x for x in tocados if x))
    resumen["avatares"] = avatares
    resumen["aspectos"] = aspectos
    resumen["valores"] = sorted(vistos)[:10]
    if not cambios:
        if resumen["ya"] and not resumen["saltadas"]:
            raise AntenaError(
                "Ya está todo a %g: no hay nada que cambiar. Pon otro valor si quieres "
                "ajustarlo." % valor)
        if modo == "aspecto" and not aspectos:
            raise AntenaError(
                "Este archivo no trae matrices de ropa (extraBindPoses): no es un aspecto "
                "de personaje. Si es un assetindexer, usa «Antena grande» o «Antena mano».")
        if modo in MODOS_ANTENA or modo == "huesos":
            if modo in MODOS_ANTENA and not avatares:
                raise AntenaError(
                    "Este archivo no es un avatar (no tiene el hueso bone_Head): es un arma, "
                    "una pared o un efecto. Si es un aspecto de personaje "
                    "(optionalab_avatar…), elige «Aspecto de personaje».")
            if resumen["ya"]:
                raise AntenaError(
                    "Ese hueso ya está a %g en este archivo: no hay nada que cambiar. "
                    "Pon otra fuerza (por ejemplo 40) si quieres más antena." % valor)
            raise AntenaError(
                "Este archivo no trae la matriz del hueso elegido (probablemente no es un "
                "avatar). Prueba «Todas las matrices» solo si sabes lo que haces: eso "
                "estira el cuerpo entero.")
        raise AntenaError(
            "Ninguna matriz encaja con este modo (ahora valen: %s). Elige «Solo el hueso "
            "de la antena» para el efecto normal."
            % (", ".join("%g" % v for v in resumen["valores"][:6]) or "?"))

    with silencio():
        try:
            out = env.file.save(packer="original")
        except Exception:  # noqa: BLE001
            out = env.file.save()
    out = _fix_size(bc.strip_encrypt_flag(bytes(out))) if "bc" in globals() else _fix_size(bytes(out))
    # mismo tamaño que el original: si traía relleno de ceros, se repone
    import tamano as tm
    out, nota = tm.aplicar(out, raw, igualar)
    if nota:
        resumen["tamano"] = nota
    return out, cambios, resumen


def _nombre_hueso(tabla, k):
    if 0 <= k < len(tabla):
        nombre = tabla[k].get("name") or ""
        zona = tabla[k].get("zona") or ""
        if nombre:
            return "%s (%s)" % (nombre, zona) if zona else nombre
    return "matriz %d" % k


def verificar(raw_entrada, raw_salida, valor=100.0, profundo=False):
    """Comprueba el resultado releyendo la salida con el mismo motor."""
    a_env, a_info = abrir(raw_entrada)
    b_env, b_info = abrir(raw_salida)
    mallas_a, _ = _mallas(a_env, profundo=profundo)
    mallas_b, _ = _mallas(b_env, profundo=profundo)

    total = sum(m["matrices"] for m in mallas_b)
    puestas, fuera = 0, []
    for m in mallas_b:
        for v in m["e33"]:
            if v is None:
                continue
            if abs(float(v) - float(valor)) < 1e-3:
                puestas += 1
            elif len(fuera) < 6:
                fuera.append(v)

    distintos = sum(1 for x, y in zip(raw_entrada, raw_salida) if x != y)
    distintos += abs(len(raw_entrada) - len(raw_salida))

    return {
        "ok": puestas > 0 and b_info["objetos"] > 0,
        "objetos": b_info["objetos"],
        "matrices": total,
        "arrays_entrada": len(mallas_a),
        "e33_ok": puestas,
        "bytes_distintos": distintos,
        "fuera": fuera,
        "bytes_salida": len(raw_salida),
        "bandera_salida": "0x%02X" % b_info["flags_out"],
        "cifrado_salida": b_info["cifrado"],
    }


# ---------------------------------------------------------------------------
# ficheros
# ---------------------------------------------------------------------------
def procesar_archivo(ruta, valor=20.0, modo="antena", destino=None, profundo=False,
                     huesos=None):
    with open(ruta, "rb") as fh:
        raw = fh.read()
    salida, cambios, resumen = aplicar(raw, valor, modo, profundo, huesos)
    informe = verificar(raw, salida, valor, profundo)
    if destino is None:
        destino = ruta + ".antena"
    with open(destino, "wb") as fh:
        fh.write(salida)
    return {"archivo": os.path.basename(ruta), "salida": destino,
            "cambios": cambios, "resumen": resumen, "verificacion": informe}


def zip_de(ficheros):
    """ficheros = [(nombre, bytes)] -> bytes de un .zip

    Si dos archivos de la tanda se llaman igual, el segundo entra como «nombre (2)».
    """
    buf = io.BytesIO()
    usados = set()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for nombre, datos in ficheros:
            base, ext = os.path.splitext(nombre)
            n, final = 1, nombre
            while final.lower() in usados:
                n += 1
                final = "%s (%d)%s" % (base, n, ext)
            usados.add(final.lower())
            z.writestr(final, datos)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# reglas / lote
# ---------------------------------------------------------------------------
MODOS_VALIDOS = ("antena", "grande", "mano", "aspecto", "huesos", "uno", "todas")


def regla_para(nombre, perfil=None):
    """(valor, modo, profundo) que toca a un archivo según el perfil de reglas.

    El perfil es lo que manda la web / el CLI:
        {"por_defecto": {"valor": 100, "modo": "uno", "profundo": false},
         "reglas": [{"patron": "*keli*", "valor": 60, "modo": "uno", "activo": true}, ...]}
    Gana la regla MÁS ESPECÍFICA que coincida (más caracteres literales en el
    patrón); a igualdad, la última escrita.
    """
    from fnmatch import fnmatchcase

    valor, modo, profundo = 20.0, "antena", False
    perfil = perfil or {}
    d = perfil.get("por_defecto") or {}
    if d.get("valor") not in (None, ""):
        valor = _num(d["valor"], 100.0)
    if d.get("modo") in MODOS_VALIDOS:
        modo = d["modo"]
    if d.get("profundo"):
        profundo = True

    base = os.path.basename(str(nombre or "")).lower()
    mejor, mejor_peso = None, (-1, -1)
    for i, r in enumerate(perfil.get("reglas") or []):
        if r.get("activo") is False:
            continue
        pat = (r.get("patron") or "").strip().lower()
        if not pat or not fnmatchcase(base, pat):
            continue
        peso = (sum(1 for c in pat if c not in "*?"), i)
        if peso >= mejor_peso:
            mejor, mejor_peso = r, peso
    if mejor is not None:
        if mejor.get("valor") not in (None, ""):
            valor = _num(mejor["valor"], valor)
        if mejor.get("modo") in MODOS_VALIDOS:
            modo = mejor["modo"]
        if mejor.get("profundo") is not None:
            profundo = bool(mejor["profundo"])
    return float(valor), modo, profundo


def _num(x, defecto):
    try:
        return float(str(x).replace(",", "."))
    except Exception:  # noqa: BLE001
        return float(defecto)


def lote(entrada, salida=None, perfil=None, valor=20.0, modo="antena", zip_out=None,
         profundo=False):
    """Procesa una carpeta (o una lista de archivos) entera, en plan autómata."""
    if isinstance(entrada, str):
        rutas = sorted(os.path.join(entrada, n) for n in os.listdir(entrada)
                       if os.path.isfile(os.path.join(entrada, n)))
    else:
        rutas = list(entrada)
    res, hechos = [], []
    for ruta in rutas:
        nombre = os.path.basename(ruta)
        v, m, pf = regla_para(nombre, perfil) if perfil else (valor, modo, profundo)
        item = {"archivo": nombre, "valor": v, "modo": m, "profundo": pf}
        try:
            with open(ruta, "rb") as fh:
                crudo = fh.read()
            if not es_bundle(crudo):
                item.update(ok=False, estado="no es un bundle")
                res.append(item)
                continue
            data, cambios, resumen = aplicar(crudo, v, m, pf)
            ver = verificar(crudo, data, v, pf)
            destino = os.path.join(salida or os.path.dirname(ruta) or ".", nombre)
            with open(destino, "wb") as fh:
                fh.write(data)
            item.update(ok=True, estado="aplicado", salida=destino,
                        matrices=resumen["tocadas"], cambios=cambios, verificacion=ver)
            hechos.append((nombre, data))
        except AntenaError as e:
            item.update(ok=False, estado=str(e))
        except Exception as e:  # noqa: BLE001
            item.update(ok=False, estado="error inesperado: %s" % e)
        res.append(item)
    if zip_out and hechos:
        with open(zip_out, "wb") as fh:
            fh.write(zip_de(hechos))
    return res


if __name__ == "__main__":  # uso rápido: python antena.py archivo [valor]
    import sys
    if len(sys.argv) < 2:
        print("uso: python antena.py avatar.bundle [valor] [antena|huesos|uno|todas]")
        raise SystemExit(1)
    v = float(sys.argv[2]) if len(sys.argv) > 2 else 20.0
    m = sys.argv[3] if len(sys.argv) > 3 else "antena"
    r = procesar_archivo(sys.argv[1], v, m)
    print(json.dumps(r, indent=2, ensure_ascii=False))
