"""Holo por shader (dump de texto) — arma y pared.

Aquí se trabaja con el .txt que saca el BundleExtractor al abrir el Shader
(la "dump"), no con el bundle. Es el método que ya te funciona:

  ARMA    dump del patch id -627056
          → _MaskColor = (r, g, b, 0.00)   ← el 0.00 hace que el color se vea
          → zTest = 97                      ← se ve a través de las paredes
          → se importa en -333333 (arma en la espalda) y en 3504935 (en la mano)

  PARED   dump del patch id -5267951
          → _DimColor = (r, g, b, 0.55)     ← 0.55 = transparente, 1.00 = no, 0 = invisible
          → zTest = 4
          → se importa en -5267951 y en 893500

Después: comprimir con "select file LZMA" y "file table LZMA" y guardar
igualando los bytes del bundle original.

El editor cambia SOLO los números, sin tocar la estructura: el .txt modificado
tiene las mismas líneas que el original (si no, el importador revienta).
"""
from __future__ import annotations

import re

RECETAS = [
    {
        "id": "arma",
        "etiqueta": "Holo en arma",
        "para": "arma en la mano y en la espalda. Se ve a través de las paredes.",
        "prop": "_MaskColor",
        "alfa": 0.0,
        "ztest": 97,
        "zwrite": 1,
        "otros": [0.65, 0.35],
        "patch_origen": "-627056",
        "patch_destino": ["-333333 (arma en la espalda)", "3504935 (arma en la mano)"],
    },
    {
        "id": "pared",
        "etiqueta": "Pared transparente / de color",
        "para": "pared gloo: se ve a través y se le pone el color que quieras.",
        "prop": "_DimColor",
        "alfa": 0.55,
        "ztest": 4,
        "zwrite": 0,
        "otros": [0.0, 0.0],
        "patch_origen": "-5267951",
        "patch_destino": ["-5267951 (color de la pared)", "893500 (segunda copia)"],
    },
]

POR_ID = {r["id"]: r for r in RECETAS}

_RE_NAME = re.compile(r'^\s*1 string m_Name = "([^"]*)"\s*$')
_RE_DEF = re.compile(r"^(\s*0 float m_DefValue\[(\d)\]:?\s*=\s*)(-?[\d.]+)\s*$")
_RE_SFLOAT = re.compile(r"^\s*0 SerializedShaderFloatValue (\w+)\s*$")
_RE_VAL = re.compile(r"^(\s*0 float val = )(-?[\d.]+)\s*$")
_RE_QUEUE = re.compile(r"^(\s*0 int m_CustomRenderQueue = )(-?\d+)\s*$")


def _num_txt(valor: float, ejemplo: str) -> str:
    """Escribe el número con el mismo estilo que el original.

    "1.00" → dos decimales; "0.65" → dos decimales; "97" → entero. Así el .txt
    queda igual de largo y con el mismo formato que el que hizo el juego.
    """
    ej = (ejemplo or "").strip()
    if "." in ej:
        dec = len(ej.split(".")[1])
        return "%.*f" % (dec, float(valor))
    return str(int(round(float(valor))))


def analizar(texto: str) -> dict:
    lineas = texto.splitlines()
    props, passes, queue = [], {}, None
    actual = None
    for i, ln in enumerate(lineas):
        m = _RE_NAME.match(ln)
        if m:
            actual = {"nombre": m.group(1), "linea": i, "vals": [], "defs": {}}
            props.append(actual)
            continue
        m = _RE_DEF.match(ln)
        if m and actual is not None and 0 <= int(m.group(2)) <= 3:
            actual["vals"].append((int(m.group(2)), float(m.group(3)), i, m.group(1)))
            actual["defs"][int(m.group(2))] = float(m.group(3))
            continue
        m = _RE_SFLOAT.match(ln)
        if m:
            campo = m.group(1)
            if i + 1 < len(lineas):
                m2 = _RE_VAL.match(lineas[i + 1])
                if m2:
                    passes[campo] = {"valor": float(m2.group(2)), "linea": i + 1,
                                     "prefijo": m2.group(1)}
            continue
        m = _RE_QUEUE.match(ln)
        if m:
            queue = {"valor": int(m.group(2)), "linea": i, "prefijo": m.group(1)}

    nombres = {p["nombre"] for p in props}
    tipo = "otro"
    if "_MaskColor" in nombres:
        tipo = "arma"
    elif "_DimColor" in nombres:
        tipo = "pared"

    return {"lineas": len(lineas), "propiedades": [
        {"nombre": p["nombre"], "defs": p["defs"]} for p in props if p["nombre"]],
        "passes": {k: v["valor"] for k, v in passes.items()},
        "queue": queue["valor"] if queue else None,
        "tipo": tipo,
        "propuesta": next((r["id"] for r in RECETAS if r["id"] == tipo), ""),
    }


def _poner_def(lineas, prop: str, idx: int, valor: float) -> bool:
    dentro = False
    for i, ln in enumerate(lineas):
        m = _RE_NAME.match(ln)
        if m:
            dentro = (m.group(1) == prop)
            continue
        if not dentro:
            continue
        m = _RE_DEF.match(ln)
        if m and int(m.group(2)) == idx:
            lineas[i] = m.group(1) + _num_txt(valor, m.group(3))
            return True
    return False


def _poner_pass(lineas, campo: str, valor: float) -> int:
    """Cambia el campo en TODOS los passes del shader (un shader puede tener 2)."""
    n = 0
    for i, ln in enumerate(lineas):
        m = _RE_SFLOAT.match(ln)
        if m and m.group(1) == campo and i + 1 < len(lineas):
            m2 = _RE_VAL.match(lineas[i + 1])
            if m2:
                lineas[i + 1] = m2.group(1) + _num_txt(valor, m2.group(2))
                n += 1
    return n


def aplicar(texto: str, receta: str = "", rgba=None, forzar: bool = True) -> dict:
    """Devuelve el .txt modificado. `rgba` = (r, g, b) de 0 a 1."""
    info = analizar(texto)
    rid = receta or info.get("propuesta") or ""
    rec = POR_ID.get(rid)
    if not rec:
        raise ValueError("No sé qué receta aplicar: elige «Holo en arma» o «Pared»")

    lineas = texto.splitlines(keepends=False)
    cambios, fallos = [], []

    if rgba:
        r, g, b = [max(0.0, min(1.0, float(x))) for x in rgba]
        for idx, val in ((0, r), (1, g), (2, b), (3, rec["alfa"])):
            if _poner_def(lineas, rec["prop"], idx, val):
                cambios.append("%s[%d] = %.2f" % (rec["prop"], idx, val))
            else:
                fallos.append("%s[%d] no está en este dump" % (rec["prop"], idx))
    else:
        # sin color: solo deja el alfa bueno (y los otros dos como el ejemplo)
        if _poner_def(lineas, rec["prop"], 3, rec["alfa"]):
            cambios.append("%s[3] = %.2f (alfa)" % (rec["prop"], rec["alfa"]))

    if forzar:
        n = _poner_pass(lineas, "zTest", rec["ztest"])
        if n:
            cambios.append("zTest = %s%s" % (rec["ztest"],
                                             " (en los %d passes)" % n if n > 1 else ""))
        else:
            fallos.append("no encontré zTest")
        n = _poner_pass(lineas, "zWrite", rec["zwrite"])
        if n:
            cambios.append("zWrite = %s%s" % (rec["zwrite"],
                                              " (en los %d passes)" % n if n > 1 else ""))

    fin = "\r\n" if "\r\n" in texto else "\n"
    nuevo = fin.join(lineas) + (fin if texto.endswith(("\n", "\r")) else "")

    # verificación: mismas líneas, valores puestos, se puede volver a leer
    ver = analizar(nuevo)
    ok = True
    notas = []
    if ver["lineas"] != info["lineas"]:
        ok = False
        notas.append("¡ojo! el número de líneas cambió (%d → %d)"
                     % (info["lineas"], ver["lineas"]))
    prop_final = next((p["defs"] for p in ver["propiedades"] if p["nombre"] == rec["prop"]), {})
    if forzar:
        if ver["passes"].get("zTest") != rec["ztest"]:
            ok = False
            notas.append("zTest no quedó en %s" % rec["ztest"])
        if ver["passes"].get("zWrite") != rec["zwrite"]:
            notas = notas + ["zWrite no quedó en %s" % rec["zwrite"]]
    if rgba and abs(prop_final.get(3, -1) - rec["alfa"]) > 1e-6:
        ok = False
        notas.append("el alfa de %s no quedó en %.2f" % (rec["prop"], rec["alfa"]))

    return {"ok": ok, "texto": nuevo, "cambios": cambios, "fallos": fallos,
            "notas": notas, "antes": info, "despues": ver, "receta": rec,
            "bytes": len(nuevo.encode("utf-8"))}
