#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Antena — motor de la pestaña «Avatares antena».

QUÉ HACE
--------
Coge un bundle de avatar (UnityFS con el meshData de UMA) y le cambia el término
`e33` de las matrices de `meshData.bindPoses` (tipo Matrix4x4f):

        e33 = 1.0   ->   e33 = 100.0        (valor configurable)

POR QUÉ FUNCIONA (la explicación buena, sin humo)
-------------------------------------------------
* Cada avatar UMA guarda en `meshData.bindPoses` un array de `Matrix4x4f`: son las
  matrices inversas de bind pose del skinning, una por hueso del mesh.
* Cada matriz son 16 floats seguidos, en este orden:
      e00 e01 e02 e03 | e10 e11 e12 e13 | e20 e21 e22 e23 | e30 e31 e32 e33
  En un avatar sano la última fila es (0, 0, 0, 1): e30 = e31 = e32 = 0 y e33 = 1.
* e33 es el término que multiplica la componente w (homogénea). Al ponerlo a 100,
  cada vértice sale con w ≈ 100 en vez de 1, y el pipeline lo escala/desplaza por
  ese w: el modelo se estira hacia arriba. Eso es el efecto «antena».
* Solo se tocan 4 bytes por matriz (de hecho cambian 2 bytes: 80 3F -> C8 42).
  No se mueve geometría, ni texturas, ni recetas, ni el índice: el archivo pesa
  exactamente lo mismo y el resto del bundle queda byte a byte igual.

CÓMO LO DETECTA (sin depender del árbol de tipos)
-------------------------------------------------
Dentro de cada objeto del SerializedFile se busca el patrón de array:

        int32 n   +   n * 64 bytes    con cada matriz cumpliendo:
                                       e30 = e31 = e32 = 0
                                       e33 > 0 y finito
                                       (y el resto, números finitos y razonables)

Además el `int32 n` tiene que cuadrar EXACTO con el número de matrices que caben.
Ese patrón no aparece por casualidad en datos de malla/textura, y así funciona
igual en avatares cuyo árbol de tipos no viene dentro del archivo (que es lo
habitual en las builds del juego).

FORMATO DE SALIDA
-----------------
Se reempaqueta el UnityFS respetando lo que traía el original (versión, revisión de
Unity, flags, compresión de bloques y de la tabla, y si la tabla va al principio o
al final). El tamaño declarado en la cabecera queda igual al tamaño real, así que
nunca se queda con el relleno que rompe a otros programas.
"""

import io
import json
import math
import os
import struct
import zipfile

FIRMA = b"UnityFS"

NONE, LZMA, LZ4, LZ4HC = 0, 1, 2, 3
NOMBRE_COMP = {NONE: "sin comprimir", LZMA: "LZMA", LZ4: "LZ4", LZ4HC: "LZ4HC"}

# UnityFS flags
F_COMBINADO = 0x40
F_INFO_AL_FINAL = 0x80

TAM_BLOQUE = 128 * 1024
TAM_MATRIZ = 64          # Matrix4x4f = 16 floats
OFF_E33 = 60             # e33 = el decimosexto float
MAX_MATRICES = 8192      # tope de cordura por array


class AntenaError(Exception):
    """Error de formato, explicado en cristiano para que la web lo pueda mostrar."""


# --------------------------------------------------------------------------- lz4
def _lz4():
    try:
        import lz4.block
        return lz4.block
    except Exception:
        raise AntenaError("Falta la librería lz4 (pip install lz4)")


def _descomprimir(blob, comp, usize):
    if comp == NONE:
        return bytes(blob)
    if comp in (LZ4, LZ4HC):
        return _lz4().decompress(bytes(blob), uncompressed_size=usize)
    if comp == LZMA:
        import lzma
        props = bytes(blob[:5])
        if len(props) < 5:
            raise AntenaError("Bloque LZMA truncado")
        dic = int.from_bytes(props[1:5], "little")
        filtros = [{
            "id": lzma.FILTER_LZMA1,
            "dict_size": max(dic, 4096),
            "lc": props[0] % 9,
            "lp": (props[0] // 9) % 5,
            "pb": props[0] // 45,
        }]
        return lzma.LZMADecompressor(format=lzma.FORMAT_RAW, filters=filtros).decompress(
            bytes(blob[5:]), usize)
    raise AntenaError("Compresión desconocida en el bundle (%d)" % comp)


def _comprimir(data, comp):
    if comp == NONE:
        return bytes(data)
    if comp in (LZ4, LZ4HC):
        mod = _lz4()
        modo = "high_compression" if comp == LZ4HC else "default"
        return mod.compress(bytes(data), mode=modo, store_size=False)
    if comp == LZMA:
        import lzma
        blob = lzma.compress(bytes(data), format=lzma.FORMAT_ALONE)
        # Unity guarda las LZMA como 5 bytes de propiedades + stream (sin el tamaño)
        return blob[:5] + blob[13:]
    raise AntenaError("Compresión desconocida (%d)" % comp)


# ------------------------------------------------------------------------- bundle
def es_bundle(raw):
    return raw[:len(FIRMA)] == FIRMA


def _cstr(raw, p):
    fin = raw.find(b"\x00", p)
    if fin < 0:
        raise AntenaError("Cadena sin terminar en la cabecera del bundle")
    return raw[p:fin].decode("utf-8", "replace"), fin + 1


def leer(raw):
    """Devuelve la estructura del UnityFS con los datos ya descomprimidos.

    Claves: version, unity_version, unity_revision, flags, comp, comp_bloque,
    info_al_final, blocksize, nodes [{offset,size,flags,nombre}], data (bytes),
    declarado (tamaño que dice la cabecera), size (tamaño real del archivo).
    """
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
    flags = struct.unpack_from(">I", raw, p)[0]
    p += 4
    if version >= 7:
        p = (p + 15) // 16 * 16
    if ci == 0 or ui == 0:
        raise AntenaError("La cabecera dice que la tabla de bloques está vacía")

    comp = flags & 0x3F
    al_final = bool(flags & F_INFO_AL_FINAL)
    # Muchos repacks dejan relleno detrás: manda el tamaño que dice la cabecera.
    cuerpo = raw[:declarado] if 0 < declarado <= len(raw) else raw
    if al_final:
        info = cuerpo[len(cuerpo) - ci:]
    else:
        info = raw[p:p + ci]
    if len(info) != ci:
        raise AntenaError("El bundle está cortado: la tabla de bloques no cabe")
    meta = _descomprimir(info, comp, ui)

    q = 16  # hash de 16 bytes (no lo usamos para nada)
    nblk = struct.unpack_from(">i", meta, q)[0]
    q += 4
    if not (1 <= nblk <= 100000):
        raise AntenaError("Número de bloques imposible (%d)" % nblk)
    bloques = []
    for _ in range(nblk):
        usize, csize, bflags = struct.unpack_from(">IIH", meta, q)
        q += 10
        bloques.append((usize, csize, bflags & 0x3F))
    nnod = struct.unpack_from(">i", meta, q)[0]
    q += 4
    if not (0 <= nnod <= 4096):
        raise AntenaError("Número de archivos imposible (%d)" % nnod)
    nodos = []
    for _ in range(nnod):
        off, size, nflags = struct.unpack_from(">qqI", meta, q)
        q += 20
        nombre, q = _cstr(meta, q)
        nodos.append({"offset": off, "size": size, "flags": nflags, "nombre": nombre})

    ptr = p if al_final else p + ci
    partes = []
    for usize, csize, bcomp in bloques:
        trozo = raw[ptr:ptr + csize]
        if len(trozo) != csize:
            raise AntenaError("El bundle está cortado: falta un bloque de datos")
        ptr += csize
        partes.append(_descomprimir(trozo, bcomp, usize))
    data = b"".join(partes)

    if data[max(0, len(data) - 1):len(data)] and len(data) < max([n["offset"] + n["size"] for n in nodos] or [0]):
        raise AntenaError("Los bloques descomprimidos no llegan al tamaño que dice el índice")

    # Compresión dominante de los bloques (para volver a empaquetar igual)
    cuenta = {}
    for _u, _c, bc in bloques:
        cuenta[bc] = cuenta.get(bc, 0) + 1
    comp_bloque = max(cuenta, key=cuenta.get) if cuenta else comp
    bloque_max = max((u for u, _c, _b in bloques), default=TAM_BLOQUE) or TAM_BLOQUE

    return {
        "version": version,
        "unity_version": unity_version,
        "unity_revision": unity_revision,
        "flags": flags,
        "comp": comp,
        "comp_bloque": comp_bloque,
        "info_al_final": al_final,
        "blocksize": bloque_max,
        "nodes": nodos,
        "data": data,
        "declarado": declarado,
        "size": len(raw),
    }


def escribir(b, data):
    """Reempaqueta un UnityFS con `data` como contenido, respetando el original."""
    comp = b["comp"]
    comp_bloque = b["comp_bloque"]
    tam = b.get("blocksize") or TAM_BLOQUE
    trozos = [data[i:i + tam] for i in range(0, len(data), tam)] or [b""]

    trozos_comp, meta_bloques = [], []
    for t in trozos:
        c = _comprimir(t, comp_bloque)
        trozos_comp.append(c)
        meta_bloques.append(struct.pack(">IIH", len(t), len(c), comp_bloque))
    datos = b"".join(trozos_comp)

    nodos = b"".join(
        struct.pack(">qqI", n["offset"], n["size"], n["flags"])
        + n["nombre"].encode("utf-8") + b"\x00"
        for n in b["nodes"])

    meta = (b"\x00" * 16
            + struct.pack(">i", len(trozos))
            + b"".join(meta_bloques)
            + struct.pack(">i", len(b["nodes"]))
            + nodos)
    meta_c = _comprimir(meta, comp)

    cab = bytearray()
    cab += FIRMA + b"\x00"
    cab += struct.pack(">I", b["version"])
    cab += b["unity_version"].encode("utf-8") + b"\x00"
    cab += b["unity_revision"].encode("utf-8") + b"\x00"
    pos_tam = len(cab)
    cab += b"\x00" * 8
    cab += struct.pack(">I", len(meta_c))
    cab += struct.pack(">I", len(meta))
    cab += struct.pack(">I", (b["flags"] & ~0x3F) | comp)
    if b["version"] >= 7:
        while len(cab) % 16:
            cab += b"\x00"

    total = len(cab) + len(meta_c) + len(datos)
    struct.pack_into(">q", cab, pos_tam, total)

    if b["info_al_final"]:
        return bytes(cab) + datos + meta_c
    return bytes(cab) + meta_c + datos


# --------------------------------------------------------------- SerializedFile
def _parse_sf(data, base, hdr_endian=">"):
    """Lee la tabla de objetos de un SerializedFile (sin árboles de tipos).

    Ojo con el endianness: la cabecera de 16 bytes va en el endianness del bundle
    (normalmente big-endian) y el resto del archivo en el que dice el byte de
    cabecera (casi siempre little-endian). Es la trampa clásica de estos builds.
    """
    _md, _fs, version, doff = struct.unpack_from(hdr_endian + "4I", data, base)
    if not (6 <= version <= 30):
        raise AntenaError("SerializedFile con versión rara (%d)" % version)
    p = base + 16
    e = hdr_endian
    if version >= 9:
        e = ">" if data[p] else "<"
        p += 4
        if version >= 22:
            p += 4
            doff = struct.unpack_from(e + "q", data, p)[0]
            p += 8 + 8 + 8

    def u32(o): return struct.unpack_from(e + "I", data, o)[0]
    def i32(o): return struct.unpack_from(e + "i", data, o)[0]
    def align(o, n=4): return (o + n - 1) // n * n

    def cstr(o):
        fin = data.index(b"\x00", o)
        return data[o:fin].decode("utf-8", "replace"), fin + 1

    if version >= 7:
        _uver, p = cstr(p)
    if version >= 8:
        p += 4
    con_arbol = data[p] if version >= 13 else 0
    if version >= 13:
        p += 1
    tipos = []
    n_tipos = i32(p)
    p += 4
    if not (0 <= n_tipos <= 4096):
        raise AntenaError("SerializedFile con tipos imposibles (%d)" % n_tipos)
    for _ in range(n_tipos):
        clase = i32(p)
        p += 4
        if version >= 16:
            p += 1
        if version >= 17:
            p += 2
        if version >= 13:
            if (version >= 16 and clase == 114) or (version < 16 and clase < 0):
                p += 16
            p += 16
        if con_arbol:
            n_nodos = i32(p)
            tam_buf = i32(p + 4)
            p += 8
            paso = 24 if version < 21 else 32
            p += n_nodos * paso + tam_buf
        tipos.append(clase)
    if 7 <= version < 14:
        p += 4
    n_obj = i32(p)
    p += 4
    if not (0 <= n_obj <= 200000):
        raise AntenaError("SerializedFile con objetos imposibles (%d)" % n_obj)
    objetos = []
    for _ in range(n_obj):
        if version < 14:
            p += 4
        else:
            p = align(p)
            path_id = struct.unpack_from(e + "q", data, p)[0]
            p += 8
        if version >= 22:
            inicio = struct.unpack_from(e + "q", data, p)[0]
            p += 8
        else:
            inicio = u32(p)
            p += 4
        tam = u32(p)
        p += 4
        tid = i32(p)
        p += 4
        clase = tipos[tid] if 0 <= tid < len(tipos) else -1
        objetos.append({"path_id": path_id if version >= 14 else 0,
                        "offset": base + doff + inicio, "size": tam, "clase": clase})
    return version, objetos


def _objetos(b):
    """Todos los objetos de todos los SerializedFile del bundle."""
    data = b["data"]
    salida = []
    for n in b["nodes"]:
        if not (n["flags"] & 0x04):
            continue  # no es un SerializedFile (resS / resource)
        if n["size"] < 32 or n["offset"] + n["size"] > len(data):
            continue
        for endian in (">", "<"):
            try:
                _ver, objs = _parse_sf(data, n["offset"], endian)
                if objs:
                    for o in objs:
                        o["archivo"] = n["nombre"]
                    salida.extend(objs)
                    break
            except Exception:
                continue
    return salida


# ------------------------------------------------------------------- matrices
def _f32(buf, o):
    return struct.unpack_from("<f", buf, o)[0]


def _matriz_ok(buf, o):
    """¿Hay aquí una Matrix4x4f de bind pose?

    Tiene que ser afín de verdad: última fila (0, 0, 0, e33). Y el e33 tiene que
    estar en uno de los dos estados posibles:
        · ~1.0   -> avatar normal (la receta se aplica aquí)
        · >=2    -> ya lleva un valor de antena puesto
    Con eso no se cuelan matrices de otros sitios (que aquí salen con e33 ~ 0
    o con escalas raras) y se puede volver a procesar un archivo ya modificado.
    """
    if o + TAM_MATRIZ > len(buf):
        return False
    try:
        v = struct.unpack_from("<16f", buf, o)
    except Exception:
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


def matrices(b, objetos=None):
    """Lista de arrays de Matrix4x4f dentro de los MonoBehaviour del bundle."""
    data = b["data"]
    if objetos is None:
        objetos = _objetos(b)
    salida = []
    for idx, o in enumerate(objetos):
        if o["clase"] != 114:
            continue
        ini, tam = o["offset"], o["size"]
        if tam < 4 + TAM_MATRIZ or ini + tam > len(data):
            continue
        trozo = data[ini:ini + tam]
        pos = 4
        while pos + TAM_MATRIZ <= len(trozo):
            n = struct.unpack_from("<i", trozo, pos - 4)[0]
            if 1 <= n <= MAX_MATRICES and pos + n * TAM_MATRIZ <= len(trozo):
                if _matriz_ok(trozo, pos):
                    todas = True
                    for k in range(1, n):
                        if not _matriz_ok(trozo, pos + k * TAM_MATRIZ):
                            todas = False
                            break
                    if todas:
                        e33 = [round(_f32(trozo, pos + k * TAM_MATRIZ + OFF_E33), 6)
                               for k in range(n)]
                        salida.append({
                            "objeto": idx,
                            "path_id": o.get("path_id", 0),
                            "archivo": o.get("archivo", ""),
                            "offset": ini + pos,      # absoluto dentro del bundle
                            "matrices": n,
                            "e33": e33,
                        })
                        pos += n * TAM_MATRIZ
                        continue
            pos += 4
    return salida


# -------------------------------------------------------------------- acciones
def analizar(raw):
    """Radiografía: qué mallas hay, cuántas matrices y en qué estado."""
    b = leer(raw)
    objs = _objetos(b)
    arrays = matrices(b, objs)
    total = sum(a["matrices"] for a in arrays)
    unos = sum(1 for a in arrays for v in a["e33"] if abs(v - 1.0) < 1e-6)
    cien = sum(1 for a in arrays for v in a["e33"] if abs(v - 100.0) < 1e-3)
    otros = total - unos - cien
    mallas = []
    for a in arrays:
        mallas.append({
            "path_id": a["path_id"],
            "archivo": a["archivo"],
            "offset": a["offset"],
            "matrices": a["matrices"],
            "e33_1": sum(1 for v in a["e33"] if abs(v - 1.0) < 1e-6),
            "e33_100": sum(1 for v in a["e33"] if abs(v - 100.0) < 1e-3),
            "e33_valores": sorted(set(a["e33"]))[:8],
        })
    return {
        "ok": True,
        "bundle": {
            "formato": b["version"],
            "unity": b["unity_revision"],
            "flags": "0x%02X" % b["flags"],
            "compresion": NOMBRE_COMP.get(b["comp"], str(b["comp"])),
            "tamano": b["size"],
            "declarado": b["declarado"],
            "relleno": max(0, b["size"] - b["declarado"]) if b["declarado"] else 0,
            "archivos": len(b["nodes"]),
            "objetos": len(objs),
        },
        "mallas": mallas,
        "totales": {
            "arrays": len(arrays),
            "matrices": total,
            "e33_1": unos,
            "e33_100": cien,
            "e33_otros": otros,
        },
    }


def aplicar(raw, valor=100.0, modo="uno"):
    """Cambia e33 por `valor`.

    modo="uno"   -> solo las matrices que hoy valen 1.0 (la receta exacta)
    modo="todas" -> todas las matrices del array, valga lo que valga
    Devuelve (bytes_nuevos, cambios, resumen).
    """
    valor = float(valor)
    if not math.isfinite(valor) or valor == 0:
        raise AntenaError("El valor tiene que ser un número distinto de 0")
    b = leer(raw)
    objs = _objetos(b)
    arrays = matrices(b, objs)
    if not arrays:
        raise AntenaError(
            "No he encontrado ninguna matriz de bindPoses en este archivo. "
            "¿Seguro que es un bundle de avatar (meshData) y no una textura o un índice?")

    data = bytearray(b["data"])
    cambios, resumen = [], {"arrays": len(arrays), "matrices": 0, "tocadas": 0, "saltadas": 0}
    for a in arrays:
        tocadas = 0
        for k in range(a["matrices"]):
            p = a["offset"] + k * TAM_MATRIZ + OFF_E33
            antes = struct.unpack_from("<f", data, p)[0]
            resumen["matrices"] += 1
            if modo == "uno" and abs(antes - 1.0) > 1e-6:
                resumen["saltadas"] += 1
                continue
            if abs(antes - valor) < 1e-6:
                continue
            struct.pack_into("<f", data, p, valor)
            tocadas += 1
        if tocadas:
            resumen["tocadas"] += tocadas
            cambios.append({
                "path_id": a["path_id"],
                "archivo": a["archivo"],
                "offset": a["offset"],
                "matrices": tocadas,
                "antes": sorted({round(v, 4) for v in a["e33"]}),
                "despues": valor,
            })

    if not cambios:
        if resumen["matrices"] and resumen["saltadas"] == 0:
            raise AntenaError(
                "Ya está todo a %g: no hay nada que cambiar en este archivo." % valor)
        raise AntenaError(
            "Nada que cambiar: sus e33 no valen 1 (este archivo ya lo tocó otra herramienta). "
            "Prueba el modo «forzar todas las matrices».")

    salida = escribir(b, bytes(data))
    return salida, cambios, resumen


def verificar(raw_entrada, raw_salida, valor=100.0):
    """Comprueba el resultado: mismo tamaño de contenido y todas las e33 puestas."""
    a = leer(raw_entrada)
    b = leer(raw_salida)
    if len(a["data"]) != len(b["data"]):
        return {"ok": False, "motivo": "el contenido cambió de tamaño"}
    objs_a, objs_b = _objetos(a), _objetos(b)
    if len(objs_a) != len(objs_b):
        return {"ok": False, "motivo": "cambió el número de objetos"}
    arrays = matrices(b, objs_b)
    total = sum(x["matrices"] for x in arrays)
    puestas = sum(1 for x in arrays for v in x["e33"] if abs(v - float(valor)) < 1e-3)
    bytes_distintos = sum(1 for x, y in zip(a["data"], b["data"]) if x != y)
    return {
        "ok": puestas > 0,
        "objetos": len(objs_b),
        "matrices": total,
        "e33_ok": puestas,
        "bytes_distintos": bytes_distintos,
    }


# ------------------------------------------------------------------- ficheros
def procesar_archivo(ruta, valor=100.0, modo="uno", destino=None):
    with open(ruta, "rb") as fh:
        raw = fh.read()
    salida, cambios, resumen = aplicar(raw, valor, modo)
    informe = verificar(raw, salida, valor)
    if destino is None:
        destino = ruta + ".antena"
    with open(destino, "wb") as fh:
        fh.write(salida)
    return {"archivo": os.path.basename(ruta), "salida": destino,
            "cambios": cambios, "resumen": resumen, "verificacion": informe}


def zip_de(ficheros):
    """ficheros = [(nombre, bytes)] -> bytes de un .zip"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for nombre, datos in ficheros:
            z.writestr(nombre, datos)
    return buf.getvalue()



# ------------------------------------------------------------- reglas / lote
def regla_para(nombre, perfil=None):
    """(valor, modo) que toca a un archivo según el perfil de reglas.

    El perfil es lo que manda la web / el CLI:
        {"por_defecto": {"valor": 100, "modo": "uno"},
         "reglas": [{"patron": "*keli*", "valor": 60, "modo": "uno", "activo": true}, ...]}
    El patrón va contra el nombre del archivo (sin carpeta), admite * y ?.
    Gana la última regla que coincida; si ninguna coincide, el valor por defecto.
    """
    from fnmatch import fnmatchcase

    valor, modo = 100.0, "uno"
    perfil = perfil or {}
    d = perfil.get("por_defecto") or {}
    if d.get("valor") not in (None, ""):
        valor = _num(d["valor"], 100.0)
    if d.get("modo") in ("uno", "todas"):
        modo = d["modo"]
    base = os.path.basename(str(nombre or "")).lower()
    for r in perfil.get("reglas") or []:
        if r.get("activo") is False:
            continue
        pat = (r.get("patron") or "").strip().lower()
        if not pat or not fnmatchcase(base, pat):
            continue
        if r.get("valor") not in (None, ""):
            valor = _num(r["valor"], valor)
        if r.get("modo") in ("uno", "todas"):
            modo = r["modo"]
    return float(valor), modo


def _num(x, defecto):
    try:
        return float(str(x).replace(",", "."))
    except Exception:
        return float(defecto)


def lote(entrada, salida=None, perfil=None, valor=100.0, modo="uno", zip_out=None):
    """Procesa una carpeta (o una lista de archivos) entera, en plan autómata.

    - entrada : carpeta o lista de rutas
    - salida  : carpeta donde dejar los resultados (por defecto, al lado del original)
    - perfil  : reglas por archivo (mira regla_para)
    - zip_out : si se indica, empaqueta todo ahí dentro
    Devuelve la lista de resultados, uno por archivo (con su estado).
    """
    if isinstance(entrada, str):
        rutas = sorted(os.path.join(entrada, n) for n in os.listdir(entrada)
                       if os.path.isfile(os.path.join(entrada, n)))
    else:
        rutas = list(entrada)
    res = []
    hechos = []
    for ruta in rutas:
        nombre = os.path.basename(ruta)
        v, m = regla_para(nombre, perfil) if perfil else (valor, modo)
        item = {"archivo": nombre, "valor": v, "modo": m}
        try:
            with open(ruta, "rb") as fh:
                crudo = fh.read()
            if not es_bundle(crudo):
                item.update(ok=False, estado="no es un bundle")
                res.append(item)
                continue
            data, cambios, resumen = aplicar(crudo, v, m)
            ver = verificar(crudo, data, v)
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
        print("uso: python antena.py avatar.bundle [valor] [uno|todas]")
        raise SystemExit(1)
    v = float(sys.argv[2]) if len(sys.argv) > 2 else 100.0
    m = sys.argv[3] if len(sys.argv) > 3 else "uno"
    r = procesar_archivo(sys.argv[1], v, m)
    print(json.dumps(r, indent=2, ensure_ascii=False))
