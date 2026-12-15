#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Colores / hologramas — cambiar los colores de un bundle sin tocar nada más.

QUÉ HACE
========
Recorre el bundle y saca todos los colores que se pueden tocar:
  · Materiales: cada propiedad de `m_SavedProperties.m_Colors` (_Color,
    _SpecularColor, _DecalColor, _TintColor, _ColorAlphaBrightnessContrast…).
  · Partículas: el color inicial de cada ParticleSystem (minColor / maxColor), que
    es el que pinta los efectos tipo balas mágicas, gloo, auras, hologramas…

Y los vuelve a escribir tal cual, con el resto del archivo intacto.

POR QUÉ POR NOMBRE Y NO POR OFFSET
==================================
Porque el árbol de tipos de Unity da el nombre real del objeto (el material
«VFX_X065_4x4_fire_A_LX», el GameObject del efecto). Así la web puede enseñar
«esto es el hielo», «esto es la bala», y tú eliges sin adivinar.
"""

from __future__ import annotations

import io

import UnityPy

import antena as an

TIPOS_COLOR = {"Color", "Color32"}


class ColorError(Exception):
    pass


def hex_de(c):
    """{r,g,b,a} (0..1) → '#RRGGBB'."""
    try:
        r, g, b = (max(0, min(255, int(round(float(c.get(k, 0)) * 255)))) for k in "rgb")
        return "#%02X%02X%02X" % (r, g, b)
    except Exception:  # noqa: BLE001
        return "#000000"


def rgba_de_hex(h, a=1.0):
    h = (h or "").strip().lstrip("#")
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    if len(h) != 6:
        raise ColorError("Color no válido: %r" % h)
    try:
        r, g, b = (int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
    except ValueError:
        raise ColorError("Color no válido: %r" % h) from None
    return {"r": round(r, 6), "g": round(g, 6), "b": round(b, 6), "a": round(float(a), 6)}


def _env(raw):
    env, info = an.abrir(raw)
    if info["objetos"] == 0:
        raise ColorError("El archivo está vacío por dentro (0 objetos): no hay nada que pintar.")
    return env, info


def _nombre_go(env, tt):
    """Nombre del GameObject dueño del objeto (para que el usuario lo reconozca)."""
    go = (tt or {}).get("m_GameObject") or {}
    pid = go.get("m_PathID")
    if pid in (None, 0):
        return ""
    try:
        for o in env.objects:
            if o.path_id == pid:
                return str((o.read_typetree() or {}).get("m_Name") or "")
    except Exception:  # noqa: BLE001
        return ""
    return ""


def _nombre_material(env, nt, tt, campos):
    if nt == "Material":
        return str(tt.get("m_Name") or "")
    if nt == "ParticleSystem":
        return _nombre_go(env, tt) or ("partículas " + str(campos.get("pid", "")))
    return ""


def listar(raw, solo_color=True):
    """Colores que trae el bundle: materiales y partículas."""
    env, info = _env(raw)
    salida = []
    mats = 0
    parts = 0

    for idx, o in enumerate(env.objects):
        nt = o.type.name
        if nt not in ("Material", "ParticleSystem"):
            continue
        try:
            with an.silencio():
                tt = o.read_typetree()
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(tt, dict):
            continue

        if nt == "Material":
            sp = tt.get("m_SavedProperties") or {}
            cols = sp.get("m_Colors") or []
            if not cols:
                continue
            mats += 1
            nombre = str(tt.get("m_Name") or "material")
            for par in cols:
                try:
                    clave, val = par[0], par[1]
                except Exception:  # noqa: BLE001
                    continue
                if not isinstance(val, dict):
                    continue
                if solo_color and clave not in (
                        "_Color", "_TintColor", "_SpecularColor", "_DecalColor",
                        "_EmissionColor", "_MulColor", "_CharaSpectatorColor"):
                    continue
                salida.append({
                    "pid": str(o.path_id), "tipo": "Material", "nombre": nombre,
                    "campo": str(clave), "rgba": dict(val), "hex": hex_de(val),
                    "etiqueta": "%s · %s" % (nombre, clave),
                })

        if nt == "ParticleSystem":
            im = tt.get("InitialModule") or {}
            sc = im.get("startColor")
            if not isinstance(sc, dict):
                continue
            parts += 1
            nombre = _nombre_go(env, tt) or "partículas"
            for campo in ("minColor", "maxColor"):
                val = sc.get(campo)
                if not isinstance(val, dict):
                    continue
                salida.append({
                    "pid": str(o.path_id), "tipo": "ParticleSystem", "nombre": nombre,
                    "campo": "startColor." + campo, "rgba": dict(val),
                    "hex": hex_de(val),
                    "etiqueta": "%s · color inicial (%s)" % (nombre, campo),
                })

    return {"ok": True, "colores": salida, "materiales": mats, "particulas": parts,
            "objetos": info["objetos"], "bundle": {
                "unity": info["unity_revision"], "flags": "0x%02X" % info["flags"],
                "tabla": info["reparacion"] or "tal cual"}}


def aplicar(raw, cambios, solo_color=True):
    """Escribe los colores indicados.

    `cambios` = [{"pid": "...", "tipo": "Material"|"ParticleSystem",
                  "campo": "_Color" | "startColor.minColor", "hex": "#RRGGBB",
                  "a": 1.0 (opcional)}]
    Devuelve (bytes, log).
    """
    if not cambios:
        raise ColorError("No me has mandado ningún color que cambiar.")

    env, info = _env(raw)
    por_pid = {}
    for c in cambios:
        por_pid.setdefault(str(c.get("pid")), []).append(c)

    log, tocados = [], 0
    for o in env.objects:
        if str(o.path_id) not in por_pid:
            continue
        nt = o.type.name
        if nt not in ("Material", "ParticleSystem"):
            continue
        try:
            with an.silencio():
                tt = o.read_typetree()
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(tt, dict):
            continue
        hecho = False

        for c in por_pid[str(o.path_id)]:
            campo = str(c.get("campo") or "")
            rgba = rgba_de_hex(c.get("hex"), c.get("a", 1.0))
            if nt == "Material":
                sp = tt.get("m_SavedProperties") or {}
                for par in sp.get("m_Colors") or []:
                    if str(par[0]) != campo:
                        continue
                    for k in ("r", "g", "b", "a"):
                        if k in par[1]:
                            par[1][k] = rgba[k]
                    hecho = True
                    log.append("%s · %s → %s" % (tt.get("m_Name") or o.path_id, campo,
                                                 c.get("hex")))
            else:
                im = tt.get("InitialModule") or {}
                sc = im.get("startColor") or {}
                sub = campo.split(".")[-1]
                val = sc.get(sub)
                if isinstance(val, dict):
                    for k in ("r", "g", "b", "a"):
                        if k in val:
                            val[k] = rgba[k]
                    hecho = True
                    log.append("%s · color inicial %s → %s"
                               % (_nombre_go(env, tt) or o.path_id, sub, c.get("hex")))

        if hecho:
            try:
                with an.silencio():
                    o.save_typetree(tt)
                tocados += 1
            except Exception as e:  # noqa: BLE001
                log.append("✗ no pude guardar %s: %s" % (o.path_id, e))

    if not tocados:
        raise ColorError("No se pudo cambiar ningún color (¿cambiaste de archivo?).")

    with an.silencio():
        try:
            out = env.file.save(packer="original")
        except Exception:  # noqa: BLE001
            out = env.file.save()
    out = an._fix_size(bytes(out))
    # mismo tamaño que el original (si traía relleno de ceros)
    import tamano as tm
    out, nota = tm.aplicar(out, raw, True)
    if nota:
        log.append(nota)
    return out, log


def paleta(nombre):
    """Paletas listas para un clic."""
    P = {
        "rojo": "#FF2020", "sangre": "#8B0000", "naranja": "#FF7A00",
        "dorado": "#FFC400", "amarillo": "#FFE600", "lima": "#A6FF00",
        "verde": "#00FF66", "esmeralda": "#00C96B", "cyan": "#00E5FF",
        "celeste": "#3FA9FF", "azul": "#0044FF", "violeta": "#8A2BE2",
        "morado": "#C400FF", "rosa": "#FF2FA8", "blanco": "#FFFFFF",
        "hielo": "#BFE9FF", "plata": "#C9D3DD", "negro": "#000000",
    }
    return P.get((nombre or "").lower())
