"""Modo fácil — «¿qué es este mod y qué le quiero cambiar?»

La idea: en vez de una tabla de 46 matrices con números, se elige una zona del
cuerpo (cabeza / cuello / pecho) y una fuerza, y la web hace el resto explicando
qué está tocando.

Qué hace cada cosa (esto es lo que se enseña en la pestaña):

  · ESCALA del hueso (1.5, 1.8…)
      Agranda la caja de ese hueso. El juego sigue apuntando al mismo sitio, pero
      acepta impactos en un área más grande. 1.5 = +50 %. Pasado de 2.2 el
      personaje se ve deformado y algunos builds lo detectan.

  · POSICIÓN del hueso (X / Y)
      Mueve el hueso. Sirve para subir la cabeza (más tiros a la cabeza) o bajar
      el punto de mira del autoapuntado del juego (defecto al pecho en vez de a
      la cabeza). Se mueve poco: 0.02 – 0.1.

  · e33 de la matriz (la antena)
      1 = normal. 20 = antena grande. 3000 = hueso falso «duro». Es lo que estira
      la malla; no es hitbox, es el efecto de la antena.
"""
from __future__ import annotations

import math
import os
import uuid

import antena as an
import bundlecore as bc
import tamano as tm


ZONAS = {
    "cabeza": {"huesos": ["bone_head"], "etiqueta": "Cabeza (headshot)",
               "texto": "Aquí es donde el juego cuenta los rojos a la cabeza. Es el que "
                        "más se nota en las kills."},
    "cuello": {"huesos": ["bone_neck"], "etiqueta": "Cuello",
               "texto": "Zona de en medio: los aimbots «disimulados» apuntan aquí y suben "
                        "solos a la cabeza al disparar."},
    "pecho": {"huesos": ["bone_spine2", "bone_spine1", "bone_clavicle"],
              "etiqueta": "Pecho / torso",
              "texto": "Cuenta como cuerpo. Con franco y balas mágicas es donde más daño "
                       "se acumula."},
    "mano": {"huesos": ["bone_lefthand", "bone_righthand"], "etiqueta": "Mano",
             "texto": "Aquí es donde engancha la antena de mano (matriz 4)."},
}

EXPLICACION = {
    "escala": "Agranda la caja del hueso: más área donde el juego cuenta el impacto. "
              "1.5 = +50 %, 1.8 = +80 %. Arriba de 2.2 se deforma.",
    "posicion": "Mueve el hueso. X = lado, Y = arriba/abajo. Para subir la cabeza, "
                "Y positivo pequeño (0.02–0.08).",
    "e33": "Estira la malla de ese hueso. 1 = normal, 20 = antena grande, "
           "3000 = hueso falso duro (el de los packs de aspectos).",
    "antena": "Solo se puede quitar: deja todas las matrices en 1 (menos los huesos "
              "que toque el aimbot).",
}


def _escalas(m: dict) -> tuple[float, float, float]:
    c0 = math.sqrt(m.get("e00", 0) ** 2 + m.get("e10", 0) ** 2 + m.get("e20", 0) ** 2)
    c1 = math.sqrt(m.get("e01", 0) ** 2 + m.get("e11", 0) ** 2 + m.get("e21", 0) ** 2)
    c2 = math.sqrt(m.get("e02", 0) ** 2 + m.get("e12", 0) ** 2 + m.get("e22", 0) ** 2)
    return c0, c1, c2


def _escalar(m: dict, factor: float):
    for col in (("e00", "e10", "e20"), ("e01", "e11", "e21"), ("e02", "e12", "e22")):
        for k in col:
            m[k] = float(m.get(k, 0.0)) * factor


def _mover(m: dict, dx: float, dy: float):
    m["e03"] = float(m.get("e03", 0.0)) + dx
    m["e13"] = float(m.get("e13", 0.0)) + dy


def _zonas_de(nombre: str) -> str:
    return an.zona_hueso(nombre) or ""


def _mallas(env):
    """[(objeto, tt, md, tabla, campo)] de los avatares del bundle."""
    out = []
    for o in env.objects:
        try:
            with an.silencio():
                tt = o.read_typetree()
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(tt, dict):
            continue
        md = tt.get("meshData")
        if not isinstance(md, dict):
            continue
        if isinstance(md.get("bindPoses"), list) and md["bindPoses"]:
            out.append((o, tt, md, an.tabla_huesos(md), "bindPoses"))
        elif isinstance(md.get("extraBindPoses"), list) and md["extraBindPoses"]:
            out.append((o, tt, md, an.tabla_huesos(md, extra=True), "extraBindPoses"))
    return out


def analizar(raw: bytes) -> dict:
    """Radiografía en palabras: qué mod es y qué lleva dentro."""
    tmp = os.path.join("/tmp", "facil-" + uuid.uuid4().hex[:10] + ".bundle")
    open(tmp, "wb").write(raw)
    try:
        env, info = an.abrir(raw)
        mallas = _mallas(env)
    except Exception as e:  # noqa: BLE001
        raise ValueError(str(e)[:200]) from e

    tocados, antenas = [], []
    for o, tt, md, tabla, campo in mallas:
        for i, m in enumerate(md.get(campo) or []):
            if not isinstance(m, dict):
                continue
            s = _escalas(m)
            nombre = tabla[i]["name"] if i < len(tabla) else ""
            zona = tabla[i]["zona"] if i < len(tabla) else ""
            e33 = float(m.get("e33", 1.0) or 1.0)
            grande = any(abs(x - 1.0) > 0.03 for x in s)
            if grande or abs(e33 - 1.0) > 0.001:
                item = {"i": i, "hueso": nombre, "zona": zona,
                        "escala": [round(x, 3) for x in s], "e33": round(e33, 3),
                        "pos": [round(float(m.get("e03", 0)), 3),
                                round(float(m.get("e13", 0)), 3),
                                round(float(m.get("e23", 0)), 3)],
                        "malla": tt.get("m_Name")}
                if abs(e33 - 1.0) > 0.001 and (not grande):
                    antenas.append(item)
                else:
                    tocados.append(item)

    zonas = sorted({t["zona"] for t in tocados if t["zona"]})
    frases = []
    if mallas:
        if tocados:
            frases.append("Aimbot/hitbox: toca %s."
                          % ", ".join(z for z in zonas) if zonas else "Aimbot/hitbox en huesos sin zona clara.")
            for z in zonas:
                hit = [t for t in tocados if t["zona"] == z]
                esc = max(max(t["escala"]) for t in hit)
                frases.append("· %s → escala %.2f en %s"
                              % (z, esc, ", ".join(sorted({t["hueso"] for t in hit if t["hueso"]}))))
        else:
            frases.append("No veo ningún hueso agrandado: de hitbox está limpio.")
        if antenas:
            frases.append("Antena / huesos falsos: %s."
                          % ", ".join("%s e33=%g" % (a["hueso"] or ("matriz %d" % a["i"]), a["e33"])
                                      for a in antenas))
        else:
            frases.append("Sin antena: todas las matrices están a 1.")
    else:
        frases.append("Este archivo no es un avatar (no trae matrices de huesos): "
                      "será un arma, una pared o un efecto.")

    return {"es_avatar": bool(mallas), "mallas": [t[1].get("m_Name") for t in mallas],
            "tocados": tocados, "antenas": antenas, "zonas": zonas,
            "frases": frases, "objetos": len(env.objects),
            "unity": info.get("unity_revision"), "bytes": len(raw)}


def aplicar(raw: bytes, zona: str, escala: float = 1.0, mover_x: float = 0.0,
            mover_y: float = 0.0, e33: float = 0.0, quitar_antena: bool = False,
            igualar: bool = True) -> dict:
    """Aplica los cambios a la zona elegida. Devuelve dict con data/log."""
    if zona not in ZONAS:
        raise ValueError("Elige una zona: cabeza, cuello, pecho o mano")
    objetivos = ZONAS[zona]["huesos"]
    if escala < 1.0:
        escala = 1.0
    if escala == 1.0 and e33 <= 0 and not mover_x and not mover_y and not quitar_antena:
        raise ValueError("No has cambiado nada: pon una escala, un movimiento o un e33")

    env, info = an.abrir(raw)
    mallas = _mallas(env)
    if not mallas:
        raise ValueError("Este archivo no es un avatar: no tiene matrices de huesos "
                         "(¿es un arma o una pared?)")

    log, cambios = [], []
    for o, tt, md, tabla, campo in mallas:
        lista = md.get(campo) or []
        hecho = False
        for i, m in enumerate(lista):
            if not isinstance(m, dict):
                continue
            nombre = (tabla[i]["name"] if i < len(tabla) else "").lower()
            if nombre not in objetivos:
                continue
            antes = {"escala": [round(x, 3) for x in _escalas(m)],
                     "e33": round(float(m.get("e33", 1.0) or 1.0), 3)}
            if quitar_antena:
                for k in ("e30", "e31", "e32", "e33"):
                    m[k] = 1.0
                hecho = True
            if escala != 1.0:
                s = _escalas(m)
                actual = sum(s) / 3.0 or 1.0
                _escalar(m, escala / actual)
                hecho = True
            if mover_x or mover_y:
                _mover(m, mover_x, mover_y)
                hecho = True
            if e33 > 0:
                for k in ("e30", "e31", "e32", "e33"):
                    m[k] = float(e33)
                hecho = True
            if hecho:
                cambios.append({"i": i, "hueso": tabla[i]["name"] if i < len(tabla) else "",
                                "zona": tabla[i]["zona"] if i < len(tabla) else "",
                                "antes": antes,
                                "despues": {"escala": [round(x, 3) for x in _escalas(m)],
                                            "e33": round(float(m.get("e33", 1.0) or 1.0), 3)}})
        if hecho:
            with an.silencio():
                o.save_typetree(tt)
            log.append("%s: %d hueso(s) de %s ajustados"
                       % (tt.get("m_Name") or o.path_id, len(cambios), zona))

    if not cambios:
        raise ValueError("No encontré el hueso de %s en este archivo. Prueba otra zona."
                         % ZONAS[zona]["etiqueta"])

    with an.silencio():
        try:
            out = bytes(env.file.save(packer="original"))
        except Exception:  # noqa: BLE001
            out = bytes(env.file.save())
    out = an._fix_size(bc.strip_encrypt_flag(out))
    out, nota = tm.aplicar(out, raw, igualar)
    if nota:
        log.append(nota)

    # verificación: reabrir lo entregado y mirar el hueso
    ver = analizar(out)
    ok = any(z == zona for z in ver["zonas"]) or (e33 > 0) or (mover_x or mover_y)
    return {"ok": True, "data": out, "log": log, "cambios": cambios,
            "bytes_antes": len(raw), "bytes_despues": len(out),
            "verificacion": {"zonas": ver["zonas"], "frases": ver["frases"],
                             "toques": len(ver["tocados"]) + len(ver["antenas"]),
                             "cumple": bool(ok)}}
