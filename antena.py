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
import time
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


# ------------------------------------------------------------------ descifrado
# UnityCN: en los bundles cifrados de verdad los bloques de datos van con AES-CTR.
# UnityPy ya sabe montar el descifrador a partir de la clave de 16 caracteres del
# juego, así que se lo pedimos a él en vez de reimplementar la criptografía.
# El cifrado es CTR (XOR con el keystream), así que la misma operación sirve para
# descifrar y para volver a cifrar al guardar.
CLAVE = ""


def poner_clave(k):
    """Clave UnityCN activa (la de la pestaña «Clave»). Vacío = sin clave."""
    global CLAVE
    CLAVE = (k or "").strip()


def _descifrador(raw):
    if not CLAVE:
        return None
    try:
        from UnityPy.helpers.ArchiveStorageManager import (
            ArchiveStorageDecryptor, set_assetbundle_decrypt_key)
        from UnityPy.streams import EndianBinaryReader
        set_assetbundle_decrypt_key(CLAVE)
        return ArchiveStorageDecryptor(EndianBinaryReader(io.BytesIO(bytes(raw))))
    except Exception:
        return None


# --------------------------------------------------------------------------- lz4
def _lz4():
    try:
        import lz4.block
        return lz4.block
    except Exception:
        raise AntenaError("Falta la librería lz4 (pip install lz4)")


def _tamanos(usize):
    """Tamaños de destino que se prueban al descomprimir.

    Unity a veces declara mal el tamaño del bloque. Con «insufficient space» el
    descompresor no dice el tamaño bueno, pero sí acepta un buffer MÁS GRANDE y
    devuelve lo que realmente ocupaba: por eso se prueban varios.
    """
    vistos, out = set(), []
    for n in (usize, usize + 1, usize * 2, usize * 4, usize * 16, 1 << 26):
        n = int(n)
        if n > 0 and n not in vistos:
            vistos.add(n)
            out.append(n)
    return out


def _descomprimir_lz4(blob, usize):
    """LZ4 con tolerancia a tamaños mentirosos.

    El error «corrupt input or insufficient space in destination buffer» es casi
    siempre esto: la tabla dice que el bloque descomprime a N bytes y en realidad
    son más. lz4.block acepta un buffer mayor y devuelve la longitud real, así que
    se prueban varios tamaños antes de darse por vencido.
    """
    mod = _lz4()
    ultimo = None
    b = bytes(blob)
    for n in _tamanos(usize):
        try:
            return mod.decompress(b, uncompressed_size=n)
        except Exception as e:  # noqa: BLE001
            ultimo = e
    try:  # el bloque trae su propio tamaño (store_size=True)
        return mod.decompress(b)
    except Exception as e:  # noqa: BLE001
        ultimo = e
    try:  # último cartucho: marco LZ4 (no es lo normal en UnityFS)
        import lz4.frame
        return lz4.frame.decompress(b)
    except Exception:
        pass
    raise AntenaError("bloque LZ4 ilegible (%s)" % ultimo)


def _descomprimir_lzma(blob, usize):
    """LZMA tolerando tamaños mal declarados.

    Ojo: `decompress(data, max_length)` NO falla si el tope es pequeño, corta y
    sigue. Eso dejaba tablas a medias en silencio, así que aquí se descomprime
    entero y se comprueba la longitud.
    """
    import lzma
    errores = []
    props = bytes(blob[:5])
    if len(props) < 5:
        raise AntenaError("Bloque LZMA truncado")
    cuerpo = bytes(blob[5:])
    try:  # lo normal en Unity: 5 bytes de propiedades + stream crudo LZMA1
        dic = int.from_bytes(props[1:5], "little")
        filtros = [{
            "id": lzma.FILTER_LZMA1,
            "dict_size": max(dic, 4096),
            "lc": props[0] % 9,
            "lp": (props[0] // 9) % 5,
            "pb": props[0] // 45,
        }]
        d = lzma.LZMADecompressor(format=lzma.FORMAT_RAW, filters=filtros)
        out = d.decompress(cuerpo)  # sin tope: devuelve todo lo que haya
        if out:
            return out
        errores.append("vacío")
    except Exception as e:  # noqa: BLE001
        errores.append(e)
    try:  # por si viene con cabecera «alone» completa
        return lzma.LZMADecompressor(format=lzma.FORMAT_ALONE).decompress(bytes(blob))
    except Exception as e:  # noqa: BLE001
        errores.append(e)
    try:
        return lzma.LZMADecompressor().decompress(bytes(blob))
    except Exception as e:  # noqa: BLE001
        errores.append(e)
    raise AntenaError("bloque LZMA ilegible (%s)" % errores[-1])


def _descomprimir(blob, comp, usize, dec=None, indice=None):
    """Descomprime un bloque con paciencia.

    Prueba, en este orden: tal cual y (si hay clave UnityCN) descifrado; y dentro
    de cada uno el tipo de compresión que dice la cabecera y luego los demás.
    Así un bloque que en realidad va sin comprimir, o con otro LZ4, o con la
    bandera de cifrado mentirosa, también sale.
    """
    bruto = bytes(blob)
    variantes = [("tal cual", bruto)]
    if dec is not None and indice is not None:
        try:
            variantes.append(("descifrado", dec.decrypt_block(bruto, indice)))
        except Exception:  # noqa: BLE001
            pass
    orden = [comp] + [c for c in (NONE, LZ4, LZ4HC, LZMA) if c != comp]
    errores = []
    for etiqueta, datos in variantes:
        for tipo in orden:
            try:
                if tipo == NONE:
                    # si la tabla miente con el tamaño, el bloque crudo sigue
                    # siendo bueno: vale con que tenga al menos lo declarado
                    if len(datos) != usize and len(datos) < usize:
                        raise AntenaError("no es un bloque sin comprimir")
                    return datos
                if tipo in (LZ4, LZ4HC):
                    return _descomprimir_lz4(datos, usize)
                if tipo == LZMA:
                    return _descomprimir_lzma(datos, usize)
            except Exception as e:  # noqa: BLE001
                errores.append("%s/%s: %s" % (etiqueta, NOMBRE_COMP.get(tipo, tipo), e))
        try:  # algunos repacks guardan los bloques con zlib/deflate
            import zlib
            return zlib.decompress(datos)
        except Exception:
            try:
                import zlib
                return zlib.decompress(datos, -15)
            except Exception:
                pass
    raise AntenaError("No pude descomprimir un bloque del bundle (%s)"
                      % (errores[0] if errores else "sin datos"))


def _comprimir(data, comp, dec=None, indice=None):
    if comp == NONE:
        fuera = bytes(data)
    elif comp in (LZ4, LZ4HC):
        mod = _lz4()
        modo = "high_compression" if comp == LZ4HC else "default"
        fuera = mod.compress(bytes(data), mode=modo, store_size=False)
    elif comp == LZMA:
        import lzma
        blob = lzma.compress(bytes(data), format=lzma.FORMAT_ALONE)
        # Unity guarda las LZMA como 5 bytes de propiedades + stream (sin el tamaño)
        fuera = blob[:5] + blob[13:]
    else:
        raise AntenaError("Compresión desconocida (%d)" % comp)
    if dec is not None and indice is not None:  # CTR: la misma operación re-cifra
        fuera = dec.decrypt_block(fuera, indice)
    return fuera


# ------------------------------------------------------------------------- bundle
def es_bundle(raw):
    return raw[:len(FIRMA)] == FIRMA


def _recortar(raw):
    """Algunos repacks meten basura delante del «UnityFS». Se localiza y se corta.

    Los offsets del archivo se recalculan solos porque todo se lee desde el inicio
    del recorte, así que para el resto del motor es como si viniera limpio.
    """
    raw = bytes(raw)
    if es_bundle(raw):
        return raw
    pos = raw.find(FIRMA, 0, min(len(raw), 262144))
    if pos > 0:
        return raw[pos:]
    return raw


def _cstr(raw, p):
    fin = raw.find(b"\x00", p)
    if fin < 0:
        raise AntenaError("Cadena sin terminar en la cabecera del bundle")
    return raw[p:fin].decode("utf-8", "replace"), fin + 1


def _cabecera(raw):
    """Lee solo la cabecera del UnityFS (la cabecera nunca va cifrada)."""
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
    return {"version": version, "unity_version": unity_version,
            "unity_revision": unity_revision, "declarado": declarado,
            "ci": ci, "ui": ui, "flags": flags, "p": p,
            "comp": flags & 0x3F, "al_final": bool(flags & F_INFO_AL_FINAL),
            "cifrado": bool(flags & 0x200)}


def _candidatos_info(raw, h):
    """Dónde puede estar la tabla de bloques, y dónde empiezan los datos.

    Los repacks son un desastre: unos dicen «tabla al final» y dejan relleno
    detrás, otros mienten en el tamaño declarado, otros meten bytes de más. En vez
    de creernos una sola interpretación se prueban todas y gana la que cuadra de
    verdad (la que descomprime y encaja con el tamaño del archivo).

    La meta de Unity empieza siempre por 16 bytes de hash que aquí vienen a cero,
    así que sirve de baliza para localizar la tabla cuando el relleno estorba.
    """
    ci, p, decl = h["ci"], h["p"], h["declarado"]
    out, vistos = [], set()

    def add(etiqueta, info, inicio):
        if len(info) != ci or inicio < p:
            return
        k = (bytes(info), inicio)  # la tabla entera: dos tandas de ceros no son la misma
        if k in vistos:
            return
        vistos.add(k)
        out.append((etiqueta, info, inicio))

    # 1) tabla justo detrás de la cabecera (lo de libro) y, por si el archivo
    #    trae relleno de alineación que la cabecera no declara, unos bytes más allá
    add("tabla al principio", raw[p:p + ci], p + ci)
    for extra in range(4, 17, 4):
        if raw[p:p + extra] == b"\x00" * extra:
            add("tabla al principio (+%d de alineación)" % extra,
                raw[p + extra:p + extra + ci], p + extra + ci)

    # 2) tabla al final: tal cual, y quitando primero el relleno de detrás
    #    (los repacks dejan cientos de KB de ceros o de 0xFF al final)
    add("tabla al final del archivo", raw[-ci:], p)
    fin = len(raw)
    while fin > p + ci and raw[fin - 1] == raw[fin - 2]:
        fin -= 1
    relleno = len(raw) - fin
    if relleno > 32 and fin - ci > p:
        # el último byte de la tabla puede coincidir con el del relleno y comerse
        # algún byte de más: se prueban unos cuantos desplazamientos
        for d in (0, 1, 2, 3, 4, -1, -2, -3, -4):
            ini = fin - ci + d
            if ini > p:
                add("tabla al final (quitando %d de relleno, ajuste %+d)" % (relleno, d),
                    raw[ini:ini + ci], p)

    def por_baliza(etiqueta, desde, hasta):
        """Busca el inicio de la meta por los 16 ceros, de atrás hacia delante.

        La meta de Unity empieza por 16 bytes de hash que en estos builds vienen a
        cero, así que se buscan TANDAS de ceros (no cada posición: dentro de un
        relleno de 1 MB hay millones y se agotaría el cupo) y se prueban de la
        última a la primera.
        """
        import re as _re
        desde = max(p, desde)
        hasta = min(len(raw) - ci, hasta)
        if hasta < desde:
            return
        sitios = [m.start() for m in _re.finditer(rb"\x00{16,}", raw[desde:hasta + 64])]
        for rel in reversed(sitios[-2000:]):
            pos = desde + rel
            add("%s (baliza en %d)" % (etiqueta, pos), raw[pos:pos + ci], p)

    if 0 < decl <= len(raw):
        add("tabla al final (hasta el tamaño declarado)", raw[decl - ci:decl], p)
        por_baliza("tabla con relleno hasta el tamaño declarado",
                   decl - ci - 4096, decl)

    if len(raw) > ci + p:
        por_baliza("tabla con relleno al final", max(p, len(raw) - (4 << 20)),
                   len(raw) - ci)
    if decl < len(raw):
        por_baliza("tabla con bytes de más al final", decl - ci - 4096, decl)
    return out


def _parse_meta(meta):
    q = 16  # hash de 16 bytes (no se usa)
    nblk = struct.unpack_from(">i", meta, q)[0]
    q += 4
    if not (1 <= nblk <= 100000):
        raise AntenaError("número de bloques imposible (%d)" % nblk)
    bloques = []
    for _ in range(nblk):
        usize, csize, bflags = struct.unpack_from(">IIH", meta, q)
        q += 10
        bloques.append((usize, csize, bflags & 0x3F))
    nnod = struct.unpack_from(">i", meta, q)[0]
    q += 4
    if not (0 <= nnod <= 4096):
        raise AntenaError("número de archivos imposible (%d)" % nnod)
    nodos = []
    for _ in range(nnod):
        off, size, nflags = struct.unpack_from(">qqI", meta, q)
        q += 20
        nombre, q = _cstr(meta, q)
        nodos.append({"offset": off, "size": size, "flags": nflags, "nombre": nombre})
    return bloques, nodos


def leer(raw):
    """Devuelve la estructura del UnityFS con los datos ya descomprimidos.

    Claves: version, unity_version, unity_revision, flags, comp, comp_bloque,
    info_al_final, blocksize, nodes [{offset,size,flags,nombre}], data (bytes),
    declarado (tamaño que dice la cabecera), size (tamaño real del archivo),
    tabla (qué interpretación cuadró), cifrado (si hubo que descifrar de verdad).
    """
    raw = _recortar(raw)
    h = _cabecera(raw)
    dec = _descifrador(raw) if h["cifrado"] else None
    fallos = []
    for etiqueta, info, inicio in _candidatos_info(raw, h):
        try:
            meta = _descomprimir(info, h["comp"], h["ui"], dec)
        except AntenaError as e:
            fallos.append("%s: %s" % (etiqueta, e))
            continue
        try:
            bloques, nodos = _parse_meta(meta)
        except Exception as e:  # noqa: BLE001
            fallos.append("%s: tabla ilegible (%s)" % (etiqueta, e))
            continue
        total_c = sum(c for _u, c, _b in bloques)
        if inicio + total_c > len(raw) + 4096:
            # la tabla miente con el tamaño de los bloques; se intenta igual
            # recortando a lo que hay de verdad y que decida el descompresor
            pass

        ptr, partes, crudos, usa_dec, roto = inicio, [], [], False, None
        for i, (usize, csize, bcomp) in enumerate(bloques):
            trozo = raw[ptr:ptr + csize]
            ptr += csize
            crudos.append(trozo)
            if len(trozo) < csize and i < len(bloques) - 1:
                roto = "falta un bloque de datos (el archivo está cortado)"
                break
            try:
                if i == 0:
                    try:  # primero en claro: hay bundles con la bandera de adorno
                        partes.append(_descomprimir(trozo, bcomp, usize))
                    except AntenaError:
                        partes.append(_descomprimir(trozo, bcomp, usize, dec, i))
                        usa_dec = True
                else:
                    partes.append(_descomprimir(trozo, bcomp, usize,
                                                dec if usa_dec else None, i))
            except AntenaError as e:
                roto = str(e)
                break
        if roto:
            fallos.append("%s: %s" % (etiqueta, roto))
            continue

        data = b"".join(partes)
        try:
            necesito = max([n["offset"] + n["size"] for n in nodos] or [0])
        except Exception:  # noqa: BLE001
            necesito = 0
        if necesito and len(data) < necesito:
            fallos.append("%s: lo descomprimido no llega al tamaño del índice (%d < %d)"
                          % (etiqueta, len(data), necesito))
            continue

        cuenta = {}
        for _u, _c, bc in bloques:
            cuenta[bc] = cuenta.get(bc, 0) + 1
        comp_bloque = max(cuenta, key=cuenta.get) if cuenta else h["comp"]
        bloque_max = max((u for u, _c, _b in bloques), default=TAM_BLOQUE) or TAM_BLOQUE

        return {
            "version": h["version"],
            "unity_version": h["unity_version"],
            "unity_revision": h["unity_revision"],
            "flags": h["flags"],
            "comp": h["comp"],
            "comp_bloque": comp_bloque,
            "info_al_final": h["al_final"],
            "blocksize": bloque_max,
            "bloques": bloques,
            "crudos": crudos,
            "nodes": nodos,
            "data": data,
            "declarado": h["declarado"],
            "size": len(raw),
            "tabla": etiqueta,
            "cifrado": usa_dec,
            "dec": dec if usa_dec else None,
        }

    detalle = " · ".join(fallos[:3]) if fallos else "la cabecera no trae una tabla utilizable"
    pista = ""
    if h["cifrado"] and not CLAVE:
        pista = (" Trae la bandera de cifrado UnityCN y aquí no hay clave: pégala en "
                 "la pestaña «Clave» (o pásame el global-metadata.dat y te la saco).")
    elif h["cifrado"]:
        pista = " La clave de la pestaña «Clave» no abre este bundle: mira que sea la de tu build."
    raise AntenaError("No pude abrir el bundle. %s%s" % (detalle, pista))


def escribir(b, data):
    """Reempaqueta un UnityFS con `data` como contenido, respetando el original."""
    comp = b["comp"]
    comp_bloque = b["comp_bloque"]
    tam = b.get("blocksize") or TAM_BLOQUE
    trozos = [data[i:i + tam] for i in range(0, len(data), tam)] or [b""]

    dec = b.get("dec")  # si el original venía cifrado, se vuelve a cifrar igual
    # Si el reparto de bloques cuadra con el original, se reutilizan tal cual los
    # bloques que no han cambiado (mismo bitstream, mismo tamaño): así el archivo
    # de salida se diferencia del original solo en el bloque tocado. Eso es lo que
    # hace que el juego lo cargue igual que el de siempre.
    viejos = b.get("crudos") or []
    viejos_u = [u for u, _c, _bl in b.get("bloques", [])]
    reusar = (len(viejos) == len(trozos) and len(viejos_u) == len(trozos)
              and viejos_u == [len(t) for t in trozos])
    data_orig = b.get("data") or b""
    trozos_comp, meta_bloques = [], []
    pos = 0
    for i, t in enumerate(trozos):
        if reusar and data_orig[pos:pos + len(t)] == t:
            c = viejos[i]
        else:
            c = _comprimir(t, comp_bloque, dec, i)
        pos += len(t)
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


CERO12 = b"\x00" * 12


def _e33s(buf, ini, n):
    return [round(_f32(buf, ini + k * TAM_MATRIZ + OFF_E33), 6) for k in range(n)]


def _entrada(idx, o, offset_abs, n, e33, modo):
    return {"objeto": idx, "path_id": o.get("path_id", 0), "archivo": o.get("archivo", ""),
            "offset": offset_abs, "matrices": n, "e33": e33, "modo": modo}


def _arrays_estrictos(buf, idx, o, base):
    """Arrays «de libro»: int32 con la cuenta + exactamente esas matrices.

    Es la vía buena (la de meshData.bindPoses). Vale para cualquier clase de
    objeto, así que también pilla los Mesh (m_BindPose) de los assetindexer.
    """
    salida, pos, fin = [], 0, len(buf)
    while True:
        hit = buf.find(CERO12, pos, fin)
        if hit < 0:
            break
        ini = hit - 48          # la fila (e30,e31,e32) son 12 ceros en +48
        if ini >= 4 and ini + TAM_MATRIZ <= fin and _matriz_ok(buf, ini):
            n = struct.unpack_from("<i", buf, ini - 4)[0]
            if (1 <= n <= MAX_MATRICES and ini + n * TAM_MATRIZ <= fin
                    and all(_matriz_ok(buf, ini + k * TAM_MATRIZ) for k in range(n))):
                salida.append(_entrada(idx, o, base + ini, n, _e33s(buf, ini, n), "estricto"))
                pos = ini + n * TAM_MATRIZ
                continue
        pos = hit + 1
    return salida


def _arrays_profundos(buf, idx, o, base, minimo=2):
    """Barrido a lo bruto: tandas de matrices seguidas aunque no haya contador.

    Es el plan B para los bundles donde el array no lleva la cuenta delante (o el
    árbol de tipos no cuadra). Se exige un mínimo de matrices SEGUIDAS para no
    colar matrices sueltas que casualmente valgan 1: eso era lo que metía ruido
    antes. Con dos o más pegadas, en datos de textura no aparece ni de casualidad.
    """
    salida, pos, fin = [], 0, len(buf)
    while True:
        hit = buf.find(CERO12, pos, fin)
        if hit < 0:
            break
        ini = hit - 48
        if ini >= 0 and _matriz_ok(buf, ini):
            n = 1
            while ini + (n + 1) * TAM_MATRIZ <= fin and _matriz_ok(buf, ini + n * TAM_MATRIZ):
                n += 1
            if n >= minimo:
                salida.append(_entrada(idx, o, base + ini, n, _e33s(buf, ini, n), "profundo"))
                pos = ini + n * TAM_MATRIZ
                continue
        pos = hit + 1
    return salida


def matrices(b, objetos=None, profundo=False):
    """Arrays de Matrix4x4f del bundle, eligiendo el grupo correcto.

    Se va por fases, de lo más fiable a lo más bruto, y en cuanto una fase
    encuentra algo se devuelve eso (no se mezclan grupos, que es lo que metía
    matrices de más):

      1. MonoBehaviour (clase 114) con contador -> es el meshData.bindPoses de
         los avatares UMA. Es la receta exacta: en Kelly da 4 arrays / 47.
      2. Mesh (clase 43) con contador -> el m_BindPose de los bundles que no
         traen el MonoBehaviour parseable (los assetindexer, por ejemplo).
      3. Otras clases con contador.
      4. Barrido profundo (tandas de 2 o más matrices seguidas, sin contador).
    """
    data = b["data"]
    if objetos is None:
        objetos = _objetos(b)

    grupos = {"monobehaviour": [], "mesh": [], "otros": []}
    for idx, o in enumerate(objetos):
        ini, tam = o["offset"], o["size"]
        if tam < 4 + TAM_MATRIZ or ini < 0 or ini + tam > len(data):
            continue
        trozo = data[ini:ini + tam]
        hallados = _arrays_estrictos(trozo, idx, o, ini)
        if not hallados:
            continue
        clase = o.get("clase", -1)
        clave = "monobehaviour" if clase == 114 else ("mesh" if clase == 43 else "otros")
        grupos[clave].extend(hallados)

    estrictos = []
    for clave in ("monobehaviour", "mesh", "otros"):
        if grupos[clave]:
            for a in grupos[clave]:
                a["origen"] = clave
            estrictos = grupos[clave]
            break

    # Con detección estricta se devuelve ESO y nada más, aunque esté pedido el
    # profundo. El barrido en un archivo que ya se detecta bien encuentra tandas
    # de matrices sueltas que no son bindPoses (en Kelly: 47 buenas y 25 de más)
    # y tocarlas rompería partes del avatar. El profundo es plan B, no un extra.
    # Lo que sí se hace es CONTAR lo que añadiría el barrido, para enseñarlo en
    # el análisis y que se vea si hay algo más ahí sin tocarlo.
    if estrictos:
        if profundo:
            extra, vistos = [], set()
            for idx, o in enumerate(objetos):
                ini, tam = o["offset"], o["size"]
                if tam < 2 * TAM_MATRIZ or ini < 0 or ini + tam > len(data):
                    continue
                for a in _arrays_profundos(data[ini:ini + tam], idx, o, ini):
                    dentro = False
                    for e in estrictos:
                        if (e["objeto"] == a["objeto"] and
                                a["offset"] < e["offset"] + e["matrices"] * TAM_MATRIZ and
                                e["offset"] < a["offset"] + a["matrices"] * TAM_MATRIZ):
                            dentro = True
                            break
                    if dentro:
                        continue
                    k = (a["offset"], a["matrices"])
                    if k in vistos:
                        continue
                    vistos.add(k)
                    extra.append(a)
            b["_extra_barrido"] = {"arrays": len(extra),
                                   "matrices": sum(x["matrices"] for x in extra)}
        for a in estrictos:
            a["profundo_ignorado"] = bool(profundo)
        return estrictos

    if not profundo:
        return []

    # Escaneo profundo: se añade lo que falte, sin repetir lo ya detectado.
    # Así un archivo a medias (o un assetindexer con unos arrays con contador y
    # otros sin él) no se queda con media detección, y aun así no se duplican
    # matrices ni se mezclan tandas que ya estaban localizadas.
    def pisa(a):
        ini, fin = a["offset"], a["offset"] + a["matrices"] * TAM_MATRIZ
        for e in estrictos:
            if e["objeto"] != a["objeto"]:
                continue
            if ini < e["offset"] + e["matrices"] * TAM_MATRIZ and e["offset"] < fin:
                return True
        return False

    salida = list(estrictos)
    for idx, o in enumerate(objetos):
        ini, tam = o["offset"], o["size"]
        if tam < 2 * TAM_MATRIZ or ini < 0 or ini + tam > len(data):
            continue
        for a in _arrays_profundos(data[ini:ini + tam], idx, o, ini):
            if pisa(a):
                continue
            a["origen"] = "barrido"
            salida.append(a)
    if not salida:
        for a in _arrays_profundos(data, -1, {"path_id": 0, "archivo": ""}, 0):
            a["origen"] = "barrido"
            salida.append(a)
    return salida


# -------------------------------------------------------------------- acciones
def analizar(raw, profundo=False):
    """Radiografía: qué mallas hay, cuántas matrices y en qué estado."""
    b = leer(raw)
    objs = _objetos(b)
    arrays = matrices(b, objs, profundo=profundo)
    aviso = ""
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
            "modo": a.get("modo", "estricto"),
            "e33_1": sum(1 for v in a["e33"] if abs(v - 1.0) < 1e-6),
            "e33_100": sum(1 for v in a["e33"] if abs(v - 100.0) < 1e-3),
            "e33_valores": sorted(set(a["e33"]))[:8],
        })
    if not arrays:
        # Ni un array con contador: puede ser un bundle donde el array no lo lleva
        # (assetindexer de otras builds). Se cuenta aparte, sin aplicar nada.
        posibles = _arrays_profundos(b["data"], -1, {"path_id": 0, "archivo": ""}, 0) \
            if profundo else []
        if not profundo:
            for idx, o in enumerate(objs):
                ini, tam = o["offset"], o["size"]
                if tam < 2 * TAM_MATRIZ or ini < 0 or ini + tam > len(b["data"]):
                    continue
                posibles.extend(_arrays_profundos(b["data"][ini:ini + tam], idx, o, ini))
        if posibles:
            aviso = ("Este bundle no trae la cuenta delante del array, pero barriendo "
                     "aparecen %d tanda(s) / %d matriz(es). Marca «Escaneo profundo» y "
                     "dale a Analizar para trabajar con ellas."
                     % (len(posibles), sum(x["matrices"] for x in posibles)))
    profundos = sum(1 for a in arrays if a.get("origen") == "barrido")
    extra = b.get("_extra_barrido") or {}
    if extra.get("matrices") and not aviso:
        aviso = ("Detección buena: %d matrices de bindPoses. El barrido profundo "
                 "encontraría %d tanda(s) / %d matriz(es) más que NO son bindPoses "
                 "seguras, así que no se tocan." %
                 (total, extra.get("arrays", 0), extra.get("matrices", 0)))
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
            "tabla": b.get("tabla", ""),
            "cifrado": bool(b.get("cifrado")),
        },
        "aviso": aviso,
        "mallas": mallas,
        "totales": {
            "arrays": len(arrays),
            "matrices": total,
            "e33_1": unos,
            "e33_100": cien,
            "e33_otros": otros,
            "arrays_profundos": profundos,
            "matrices_profundas": sum(a["matrices"] for a in arrays
                                      if a.get("origen") == "barrido"),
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
        "cifrado": h["cifrado"], "tabla_al_final": h["al_final"],
        "version": h["version"], "unity": h["unity_revision"],
    })
    try:
        b = leer(raw)
        d["ok"] = True
        d["tabla"] = b.get("tabla", "")
        d["cifrado_de_verdad"] = bool(b.get("cifrado"))
        d["descomprimido"] = len(b["data"])
        return d
    except AntenaError as e:
        d["mensaje"] = str(e)
    if d["cifrado"] and not CLAVE:
        d["pista"] = ("Viene con cifrado UnityCN y no hay clave puesta. Pega la clave de "
                      "tu build en la pestaña «Clave» (o pásame el global-metadata.dat y "
                      "te la saco) y vuelve a darle a Analizar.")
    elif d["cifrado"]:
        d["pista"] = "La clave puesta en «Clave» no abre este archivo. Revisa que sea la de tu build."
    elif d["sobran"]:
        d["pista"] = ("La cabecera dice %d bytes y el archivo pesa %d: sobran %d. "
                      "Con el botón «Reparar» de la pestaña Escanear se arregla."
                      % (d["declarado"], d["real"], d["sobran"]))
    elif d["faltan"]:
        d["pista"] = "El archivo está cortado: le faltan %d bytes. Vuelve a copiarlo del juego." % d["faltan"]
    return d


def dump(raw, nombre="", reglas=None, profundo=False, max_objetos=20000):
    """Volcado en texto de todo lo que hay dentro del bundle (para descargar).

    Trae: cabecera, tabla de bloques, archivos (ruta/flags), objetos con su Path ID
    y su clase, y cada array de matrices con su offset y sus valores de e33. Sirve
    para comparar dos patches, para revisar un archivo que falla y como justificante
    de lo que se ha tocado.
    """
    lineas = []
    w = lineas.append
    w("DUMP ANTENA")
    w("=" * 72)
    w("Archivo      : %s" % (nombre or "(sin nombre)"))
    w("Fecha        : %s" % time.strftime("%Y-%m-%d %H:%M:%S"))
    w("")
    try:
        b = leer(raw)
    except AntenaError as e:
        w("NO SE PUDO ABRIR")
        w("-" * 72)
        w(str(e))
        d = diagnostico(raw)
        w("")
        w("Diagnóstico de cabecera")
        for k in ("real", "declarado", "sobran", "faltan", "flags", "compresion",
                  "cifrado", "tabla_al_final", "version", "unity", "pista"):
            if k in d and d[k] not in (None, ""):
                w("  %-18s %s" % (k + ":", d[k]))
        return "\n".join(lineas)

    w("BUNDLE")
    w("-" * 72)
    w("  Formato UnityFS   : %d" % b["version"])
    w("  Versión Unity     : %s %s" % (b["unity_version"], b["unity_revision"]))
    w("  Flags             : 0x%02X  (compresión %s%s)"
      % (b["flags"], NOMBRE_COMP.get(b["comp"], b["comp"]),
         ", cifrado UnityCN" if b.get("cifrado") else ""))
    w("  Tabla de bloques  : %s" % b.get("tabla", ""))
    w("  Tamaño real       : %d bytes" % b["size"])
    w("  Tamaño declarado  : %d bytes" % b["declarado"])
    w("  Relleno sobrante  : %d bytes" % max(0, b["size"] - b["declarado"]))
    w("  Descomprimido     : %d bytes" % len(b["data"]))
    w("")

    w("BLOQUES (%d)" % len(b["bloques"]))
    w("-" * 72)
    w("  %3s  %12s  %12s  %-8s" % ("#", "descomprimido", "comprimido", "tipo"))
    for i, (u, c, comp) in enumerate(b["bloques"][:2000]):
        w("  %3d  %12d  %12d  %-8s" % (i, u, c, NOMBRE_COMP.get(comp, comp)))
    if len(b["bloques"]) > 2000:
        w("  … %d bloques más" % (len(b["bloques"]) - 2000))
    w("")

    w("ARCHIVOS DENTRO DEL BUNDLE (%d)" % len(b["nodes"]))
    w("-" * 72)
    w("  %-52s %10s %8s  %s" % ("ruta", "tamaño", "offset", "flags"))
    for n in b["nodes"]:
        w("  %-52s %10d %8d  0x%02X%s"
          % (n["nombre"][:52], n["size"], n["offset"], n["flags"],
             "  (SerializedFile)" if n["flags"] & 0x04 else ""))
    w("")

    objs = _objetos(b)
    w("OBJETOS (%d)" % len(objs))
    w("-" * 72)
    w("  %-22s %-46s %6s %10s %8s" % ("path_id", "archivo", "clase", "offset", "tamaño"))
    for o in objs[:max_objetos]:
        w("  %-22s %-46s %6s %10d %8d"
          % (o["path_id"], o.get("archivo", "")[:46], o.get("clase", ""),
             o["offset"], o["size"]))
    if len(objs) > max_objetos:
        w("  … %d objetos más (recortado a %d líneas)" % (len(objs) - max_objetos, max_objetos))
    w("")

    arrays = matrices(b, objs, profundo=profundo)
    total = sum(a["matrices"] for a in arrays)
    w("MATRICES bindPoses (%d array(s), %d matriz/matrices, modo %s)"
      % (len(arrays), total, "profundo" if profundo else "normal"))
    w("-" * 72)
    if not arrays:
        w("  Este archivo no trae ningún array de matrices reconocible.")
        w("  Si es un assetindexer o una build rara, repite el dump con «Escaneo profundo».")
    for a in arrays:
        w("  Path ID %s · %s" % (a["path_id"], a.get("archivo", "")))
        w("     offset %d · %d matrices · origen %s"
          % (a["offset"], a["matrices"], a.get("origen", a.get("modo", ""))))
        for k, v in enumerate(a["e33"]):
            w("       [%3d]  offset %8d  e33 = %g"
              % (k, a["offset"] + k * TAM_MATRIZ + OFF_E33, v))
        w("")

    if reglas:
        w("REGLAS UTILIZADAS")
        w("-" * 72)
        w(json.dumps(reglas, ensure_ascii=False, indent=2))
        w("")
    return "\n".join(lineas)


def aplicar(raw, valor=100.0, modo="uno", profundo=False):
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
    arrays = matrices(b, objs, profundo=profundo)
    if not arrays:
        raise AntenaError(
            "No he encontrado ninguna matriz de bindPoses en este archivo. "
            "Si es un assetindexer o una build rara, marca «Escaneo profundo» y "
            "vuelve a probar; si tampoco, no es un bundle de avatar.")

    data = bytearray(b["data"])
    cambios, vistos = [], set()
    resumen = {"arrays": len(arrays), "matrices": 0, "tocadas": 0, "saltadas": 0,
               "ya": 0, "valores": []}
    for a in arrays:
        tocadas = 0
        for k in range(a["matrices"]):
            p = a["offset"] + k * TAM_MATRIZ + OFF_E33
            antes = struct.unpack_from("<f", data, p)[0]
            resumen["matrices"] += 1
            vistos.add(round(antes, 4))
            if abs(antes - valor) < 1e-6:
                resumen["ya"] += 1     # ya está en el valor pedido: no hay nada que hacer
                continue
            if modo == "uno" and abs(antes - 1.0) > 1e-6:
                resumen["saltadas"] += 1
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

    resumen["valores"] = sorted(vistos)[:10]
    if not cambios:
        if resumen["ya"] and not resumen["saltadas"]:
            raise AntenaError(
                "Ya está todo a %g: las %d matrices ya llevan ese valor, no hay nada que "
                "cambiar. Pon otro valor si quieres moverlas." % (valor, resumen["ya"]))
        if resumen["ya"]:
            raise AntenaError(
                "Nada que cambiar con la receta normal: %d matriz/matrices ya están a %g y "
                "%d no valen 1 (las tocó otra herramienta). Usa el modo «forzar todas las "
                "matrices» para ponerlas todas a %g."
                % (resumen["ya"], valor, resumen["saltadas"], valor))
        raise AntenaError(
            "Ninguna matriz está en 1 en este archivo (ahora valen: %s). Ya lo tocó otra "
            "herramienta: elige el modo «forzar todas las matrices» para ponerlas a %g."
            % (", ".join("%g" % v for v in resumen["valores"][:6]) or "?", valor))

    salida = escribir(b, bytes(data))
    return salida, cambios, resumen


def verificar(raw_entrada, raw_salida, valor=100.0, profundo=False):
    """Comprueba el resultado releyendo la salida en los mismos offsets.

    Se toman los arrays detectados en la ENTRADA y se mira, byte a byte, qué e33
    tiene ahora la SALIDA en esas mismas posiciones. Así vale igual para el modo
    normal y para el profundo (que localiza arrays distintos).
    """
    a = leer(raw_entrada)
    b = leer(raw_salida)
    if len(a["data"]) != len(b["data"]):
        return {"ok": False, "motivo": "el contenido cambió de tamaño"}
    objs_a, objs_b = _objetos(a), _objetos(b)
    if len(objs_a) != len(objs_b):
        return {"ok": False, "motivo": "cambió el número de objetos"}
    arrays = matrices(a, objs_a, profundo=profundo)
    total = sum(x["matrices"] for x in arrays)
    puestas, fuera = 0, []
    for x in arrays:
        for k in range(x["matrices"]):
            o = x["offset"] + k * TAM_MATRIZ + OFF_E33
            if o + 4 > len(b["data"]):
                continue
            v = struct.unpack_from("<f", b["data"], o)[0]
            if abs(v - float(valor)) < 1e-3:
                puestas += 1
            elif len(fuera) < 6:
                fuera.append(v)
    bytes_distintos = sum(1 for x, y in zip(a["data"], b["data"]) if x != y)
    return {
        "ok": puestas > 0 and puestas == total,
        "objetos": len(objs_b),
        "matrices": total,
        "e33_ok": puestas,
        "bytes_distintos": bytes_distintos,
        "fuera": fuera,
    }


# ------------------------------------------------------------------- ficheros
def procesar_archivo(ruta, valor=100.0, modo="uno", destino=None, profundo=False):
    with open(ruta, "rb") as fh:
        raw = fh.read()
    salida, cambios, resumen = aplicar(raw, valor, modo, profundo)
    informe = verificar(raw, salida, valor, profundo)
    if destino is None:
        destino = ruta + ".antena"
    with open(destino, "wb") as fh:
        fh.write(salida)
    return {"archivo": os.path.basename(ruta), "salida": destino,
            "cambios": cambios, "resumen": resumen, "verificacion": informe}


def zip_de(ficheros):
    """ficheros = [(nombre, bytes)] -> bytes de un .zip

    Si dos archivos de la tanda se llaman igual (mismo avatar repetido, o un
    assetindexer en dos carpetas), el segundo entra como «nombre (2)». Antes se
    perdía uno dentro del ZIP.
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



# ------------------------------------------------------------- reglas / lote
def regla_para(nombre, perfil=None):
    """(valor, modo) que toca a un archivo según el perfil de reglas.

    El perfil es lo que manda la web / el CLI:
        {"por_defecto": {"valor": 100, "modo": "uno"},
         "reglas": [{"patron": "*keli*", "valor": 60, "modo": "uno", "activo": true}, ...]}
    El patrón va contra el nombre del archivo (sin carpeta), admite * y ?.
    Gana la última regla que coincida; si ninguna coincide, el valor por defecto.
    Devuelve (valor, modo, profundo).
    """
    from fnmatch import fnmatchcase

    valor, modo, profundo = 100.0, "uno", False
    perfil = perfil or {}
    d = perfil.get("por_defecto") or {}
    if d.get("valor") not in (None, ""):
        valor = _num(d["valor"], 100.0)
    if d.get("modo") in ("uno", "todas"):
        modo = d["modo"]
    if d.get("profundo"):
        profundo = True
    base = os.path.basename(str(nombre or "")).lower()
    # Gana la regla MÁS ESPECÍFICA que coincida, no la última de la lista: así
    # una regla general («*» -> 100) puesta al final no pisa a «*keli*» -> 60.
    # Especificidad = caracteres literales del patrón (los comodines no cuentan);
    # a igualdad, gana la que esté más abajo (la última que escribiste).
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
        if mejor.get("modo") in ("uno", "todas"):
            modo = mejor["modo"]
        if mejor.get("profundo") is not None:
            profundo = bool(mejor["profundo"])
    return float(valor), modo, profundo


def _num(x, defecto):
    try:
        return float(str(x).replace(",", "."))
    except Exception:
        return float(defecto)


def lote(entrada, salida=None, perfil=None, valor=100.0, modo="uno", zip_out=None,
         profundo=False):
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
        print("uso: python antena.py avatar.bundle [valor] [uno|todas]")
        raise SystemExit(1)
    v = float(sys.argv[2]) if len(sys.argv) > 2 else 100.0
    m = sys.argv[3] if len(sys.argv) > 3 else "uno"
    r = procesar_archivo(sys.argv[1], v, m)
    print(json.dumps(r, indent=2, ensure_ascii=False))
