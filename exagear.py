"""Modo ExaGear — que el bundle abra en el BundleExtractor de 32 bits.

En ExaGear (emulador de Windows en Android) se usa el BundleExtractor de 32 bits,
que es mucho más estricto que Unity. Los archivos que "no se pueden abrir" casi
siempre traen una de estas tres cosas:

  1) la bandera de cifrado 0x200 puesta sin estar cifrados (flags 0x243…);
  2) el tamaño declarado en la cabecera distinto del real (le sobran o faltan bytes);
  3) compresión LZMA o LZ4HC, que el extractor de 32 bits no siempre traga.

Aquí se corrigen las tres por separado, se puede reempaquetar en LZ4 normal
(el que mejor acepta) y el archivo se vuelve a abrir antes de entregarlo.
"""
from __future__ import annotations

import struct

import antena as an
import bundlecore as bc
import tamano as tm

PACKERS = {
    "original": "como el original",
    "lz4": "LZ4 normal (el que mejor acepta ExaGear)",
    "lz4hc": "LZ4HC (más comprimido, más lento)",
    "none": "sin comprimir (más grande, el más compatible)",
    "lzma": "LZMA (el más pequeño, el menos compatible)",
}

COMP_NOMBRE = {0: "sin comprimir", 1: "LZMA", 2: "LZ4", 3: "LZ4HC"}


def analizar(raw: bytes) -> dict:
    """Dice qué le impide abrirse en el BundleExtractor de 32 bits."""
    d = bc.diagnostico(raw)
    h = an._cabecera(raw) if raw[:7] == b"UnityFS" else {}
    problemas, arreglos, notas = [], [], []

    if not d.get("ok"):
        return {"ok": False, "bytes": len(raw),
                "problemas": [d.get("error") or "no es un UnityFS que se pueda leer"],
                "arreglos": [], "notas": [], "ficha": tm.ficha(raw)}

    if d.get("bandera_cifrado"):
        problemas.append("Bandera de cifrado 0x200 puesta (flags 0x%02X) sin estar cifrado: "
                         "el extractor intenta descifrar, falla y no abre." % d["flags"])
        arreglos.append("Quitar la bandera de cifrado (queda en 0x%02X)"
                        % (d["flags"] & ~0x200))

    if d.get("sobran") and not d.get("relleno_ceros"):
        problemas.append("La cabecera declara %d bytes y el archivo tiene %d: le sobran %d "
                         "al final." % (d["declarado"], d["real"], d["sobran"]))
        arreglos.append("Recortar los %d bytes de más (o corregir el tamaño declarado)"
                        % d["sobran"])
    if d.get("faltan"):
        problemas.append("Al archivo le faltan %d bytes de los que declara la cabecera."
                         % d["faltan"])
        arreglos.append("Corregir el tamaño declarado a lo que hay de verdad")

    comp = h.get("comp")
    if comp == 1:
        problemas.append("Está comprimido en LZMA: el extractor de 32 bits no siempre lo abre.")
        arreglos.append("Reempaquetar en LZ4 normal")
    elif comp == 3:
        notas.append("Está comprimido en LZ4HC (bloques de alta compresión). Si el extractor "
                     "de 32 bits se queja, reempaqueta en LZ4 normal.")

    ficha = tm.ficha(raw)
    if ficha["tiene_relleno"]:
        problemas.append("Trae %d bytes de relleno de ceros al final: es normal (así pesa igual "
                         "que el de fábrica). No es el problema, y no hace falta quitarlo."
                         % ficha["relleno"])

    if not problemas:
        problemas.append("No veo nada raro: este archivo debería abrir tal cual.")

    return {"ok": True, "bytes": len(raw), "flags": d["flags"],
            "declarado": d["declarado"], "real": d["real"],
            "compresion": COMP_NOMBRE.get(comp, "?"), "comp": comp,
            "unity": h.get("unity_revision"), "version": h.get("version"),
            "problemas": problemas, "arreglos": arreglos, "notas": notas, "ficha": ficha,
            "bandera_cifrado": bool(d.get("bandera_cifrado"))}


def _quitar_cifrado(raw: bytes) -> tuple[bytes, str]:
    h = bc.read_header(raw)
    if not h or not (h.get("flags", 0) & 0x200):
        return raw, ""
    nuevo = bc.set_flags(raw, h, h["flags"] & ~0x200)
    return nuevo, "bandera de cifrado 0x200 quitada (flags 0x%02X → 0x%02X)" % (
        h["flags"], h["flags"] & ~0x200)


def _corregir_tamano(raw: bytes) -> tuple[bytes, str]:
    h = bc.read_header(raw)
    if not h or h.get("size") == len(raw):
        return raw, ""
    viejo = h["size"]
    return bc.set_size(raw, h, len(raw)), "tamaño declarado corregido: %d → %d" % (
        viejo, len(raw))


def _recortar(raw: bytes) -> tuple[bytes, str]:
    h = bc.read_header(raw)
    if h and h.get("size") and h["size"] < len(raw):
        return raw[:h["size"]], "recortados %d bytes de más al final" % (
            len(raw) - h["size"])
    return raw, ""


def arreglar(raw: bytes, cifrado: bool = True, tamano: bool = True,
             recortar: bool = True, packer: str = "lz4",
             igualar: bool = False) -> dict:
    """Deja el bundle listo para ExaGear. Devuelve dict con data/log/antes/despues."""
    antes = analizar(raw)
    log: list[str] = []
    out = raw

    if cifrado:
        out, n = _quitar_cifrado(out)
        if n:
            log.append(n)
    if tamano:
        out, n = _corregir_tamano(out)
        if n:
            log.append(n)
    if recortar:
        out, n = _recortar(out)
        if n:
            log.append(n)

    comp_actual = antes.get("comp")
    quiere = {"lz4": 2, "lz4hc": 3, "lzma": 1, "none": 0}.get(
        (packer or "original").lower())
    if quiere is not None and quiere != comp_actual:
        tmp = "/tmp/exa-%s.bundle" % abs(hash(out[:64]))
        open(tmp, "wb").write(out)
        try:
            ob = bc.open_bundle(tmp)
            try:
                nuevo = bytes(ob.env.file.save(packer=packer))
            except Exception:  # noqa: BLE001
                nuevo = bytes(ob.env.file.save())
        finally:
            try:
                import os
                os.remove(tmp)
            except OSError:
                pass
        out = bc.fix_size(bc.strip_encrypt_flag(nuevo))
        log.append("reempaquetado en %s" % PACKERS.get(packer, packer))
    elif packer == "original":
        log.append("compresión como el original (%s)" % antes.get("compresion"))

    if igualar:
        out, nota = tm.igualar(out, raw)
        if nota:
            log.append(nota)

    out = bc.fix_size(bc.strip_encrypt_flag(out))

    # verificación: se abre tal cual lo que se entrega
    ok, error = True, ""
    try:
        h = an._cabecera(out)
        ver = bc.diagnostico(out)
        if not ver.get("ok"):
            ok, error = False, ver.get("error") or "no vuelve a abrir"
        elif ver.get("bandera_cifrado"):
            ok, error = False, "la bandera de cifrado sigue puesta"
        elif ver.get("sobran") or ver.get("faltan"):
            ok, error = False, "el tamaño declarado sigue sin cuadrar"
        del h
    except Exception as e:  # noqa: BLE001
        ok, error = False, str(e)[:200]

    despues = analizar(out)
    return {"ok": ok, "error": error, "data": out, "log": log, "antes": antes,
            "despues": despues, "bytes_antes": len(raw), "bytes_despues": len(out)}
