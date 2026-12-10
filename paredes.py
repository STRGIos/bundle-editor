"""Paredes gloo traspasables — reglas fijas.

Aquí no se compara nada: subes la pared, se aplican siempre las mismas dos
reglas y sale el archivo listo.

  1) Todos los colisionadores (Box/Mesh/Sphere/Capsule/Terrain/Wheel) a false.
  2) Fuera el MonoScript «IceWall» (Path ID 5532336164867722471). Si el build
     trae otro número, se busca por nombre exacto.

Los otros scripts de la familia (LevelIceWallExport / LevelIceWall) NO hacen
falta para atravesar la pared: solo se quitan si el usuario lo marca aparte.

Igual que el resto de la app, el resultado se vuelve a abrir tal cual (sin
reparar nada) antes de entregarlo: si no abre, no se entrega.
"""
from __future__ import annotations

import os
import uuid

import bundlecore as bc
import chequeo as ch


class ParedError(ValueError):
    """El archivo no se pudo procesar."""


def _resumen(env) -> dict:
    ficha = ch.analizar_pared(env)
    return {
        "objetos": len({str(o.path_id) for o, tt in bc.iter_objects(env)}),
        "colisionadores": ficha["colisionadores"],
        "encendidos": ficha["encendidos"],
        "icewall_objetos": ficha["icewall_objetos"],
        "parche": [{"pid": x["pid"], "nombre": x["nombre"]} for x in ficha["parche"]],
        "parche_extra": [{"pid": x["pid"], "nombre": x["nombre"]}
                         for x in ficha["parche_extra"]],
    }


def aplicar(raw: bytes, nombre: str, key: str = "", extra: bool = False,
            tmpdir: str | None = None) -> dict:
    """Aplica las reglas de siempre a un archivo y devuelve el resultado.

    Devuelve un dict con: ok, nombre, antes, despues, bytes, data, log, aviso.
    """
    tmpdir = tmpdir or "/tmp"
    tmp = os.path.join(tmpdir, "pared-" + uuid.uuid4().hex[:10] + ".bundle")
    open(tmp, "wb").write(raw)
    log: list[str] = []
    try:
        ob = bc.open_bundle(tmp, key, nombre)
        antes = _resumen(ob.env)
        res = ch.reglas_pared(ob.env, colliders=True, icewall=True, extra=extra, log=log)
        out = bc.save_bundle(ob.env)
        # mismo tamaño en bytes que el original: el juego no tiene que adivinar nada
        out = bc.pad_to(out, len(raw))
    except Exception as e:  # noqa: BLE001
        raise ParedError(str(e)[:300]) from e
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass

    # verificación: se abre exactamente lo que se va a entregar
    vt = os.path.join(tmpdir, "pared-ver-" + uuid.uuid4().hex[:10] + ".bundle")
    open(vt, "wb").write(out)
    try:
        ov = bc.open_bundle(vt, key, nombre)
        despues = _resumen(ov.env)
    except Exception as e:  # noqa: BLE001
        raise ParedError("el archivo final no vuelve a abrir: " + str(e)[:200]) from e
    finally:
        try:
            os.remove(vt)
        except OSError:
            pass

    aviso = ""
    if not antes["colisionadores"] and not antes["parche"]:
        aviso = ("este archivo no trae colisionadores ni el script IceWall: puede que no sea "
                 "una pared gloo (las paredes son optionalab_weapon_…)")
    elif despues["encendidos"]:
        aviso = ("quedaron %d colisionador(es) encendido(s): vuelve a pasarlo o revisa que el "
                 "archivo no venga ya tocado" % despues["encendidos"])
    elif despues["parche"]:
        aviso = "el script IceWall sigue dentro: no se pudo quitar"

    return {"ok": True, "nombre": nombre, "antes": antes, "despues": despues,
            "bytes": len(out), "data": out, "log": log, "aviso": aviso,
            "borrados": res.get("borrados") or [],
            "colliders_apagados": res.get("colliders", 0)}


def informe(detalle: list) -> bytes:
    """Informe corto, en texto, para meterlo en el zip cuando van varios."""
    L = ["PAREDES GLOO — REGLAS APLICADAS", "=" * 60, "",
         "Reglas: colisionadores a false + fuera el script IceWall.", ""]
    for d in detalle:
        if not d.get("ok"):
            L.append(f"✗ {d.get('nombre','?')}: {d.get('motivo','no se pudo')}")
            continue
        a, b = d["antes"], d["despues"]
        L.append(f"✓ {d['nombre']}")
        L.append(f"   objetos: {a['objetos']} -> {b['objetos']}")
        L.append(f"   colisionadores encendidos: {a['encendidos']} -> {b['encendidos']}"
                 f" (de {b['colisionadores']})")
        L.append(f"   script IceWall dentro: {'sí' if a['parche'] else 'no'}"
                 f" -> {'sí' if b['parche'] else 'no'}")
        if d.get("aviso"):
            L.append(f"   aviso: {d['aviso']}")
        L.append("")
    return "\n".join(L).encode("utf-8")
