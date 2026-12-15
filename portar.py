"""Actualizar un mod de la versión vieja a la nueva del juego.

El problema: un aimbot (o una pared, o una ropa) está hecho sobre el assetindexer
de una temporada. Cuando el juego actualiza, los Path ID cambian y el mod deja de
valer.

La solución de aquí no copia objetos a lo bruto: mira QUÉ cambia tu mod respecto
al original viejo y escribe esos mismos valores en el original NUEVO, emparejando
los objetos por NOMBRE (los nombres de las mallas, huesos y materiales se
mantienen entre temporadas; los Path ID no).

Devuelve un informe que dice:
  · cuántos cambios se trasladaron,
  · cuáles no (porque ese objeto ya no existe en la versión nueva),
  · qué objetos son nuevos (por si el mod tendría que tocarlos también).
"""
from __future__ import annotations

import os
import uuid

import bundlecore as bc
import tamano as tm


def _mapa(env):
    """{nombre_normalizado: [(path_id, objeto, typetree)]}"""
    out = {}
    for o, tt in bc.iter_objects(env):
        if not isinstance(tt, dict):
            continue
        nm = str(tt.get("m_Name") or "").strip().lower()
        if not nm:
            continue
        out.setdefault(nm, []).append((str(o.path_id), o, tt))
    return out


def _firma(tt) -> str:
    """Nombre + tipo para emparejar sin Path ID."""
    return str(tt.get("m_Name") or "").strip().lower()


def analizar(mod_raw: bytes, viejo_raw: bytes, nuevo_raw: bytes,
             max_reglas: int = 30000) -> dict:
    """Qué habría que trasladar. No escribe nada todavía."""
    tmp = []
    try:
        envs = []
        for i, raw in enumerate((viejo_raw, mod_raw, nuevo_raw)):
            p = os.path.join("/tmp", "portar-%d-%s.bundle" % (i, uuid.uuid4().hex[:8]))
            open(p, "wb").write(raw)
            tmp.append(p)
            envs.append(bc.open_bundle(p).env)
        ev, em, en = envs
        mv, mm, mn = _mapa(ev), _mapa(em), _mapa(en)

        reglas, sin_objeto, avisos = [], [], []
        borrados = []
        for nombre, lista in mm.items():
            if nombre not in mv:
                avisos.append("'%s' está en tu mod pero no en el original viejo" % nombre)
                continue
            pid_mod, _o_mod, tt_mod = lista[0]
            pid_viejo, _o_v, tt_v = mv[nombre][0]
            if tt_v == tt_mod:
                continue
            if lista[0][1].type.name in bc.SIN_DIFF_INTERNO:
                avisos.append("'%s' es contenido compilado: no se puede trasladar" % nombre)
                continue
            for ch in bc.deep_diff(tt_v, tt_mod):
                if len(reglas) >= max_reglas:
                    break
                reglas.append({"name": nombre, "type": lista[0][1].type.name,
                               "path": ch["path"], "value": ch["b"], "a": ch["a"]})
            if nombre not in mn:
                sin_objeto.append(nombre)

        # objetos que el mod borra (p. ej. el IceWall de las paredes)
        for nombre in mv:
            if nombre in mm:
                continue
            if nombre in mn:
                borrados.append({"name": nombre, "type": mv[nombre][0][1].type.name})

        nuevos = [n for n in mn if n not in mv]
        return {"reglas": reglas, "aviso_objetos": avisos[:40],
                "sin_objeto_en_nuevo": sorted(set(sin_objeto))[:60],
                "borrados": borrados, "objetos_nuevos": nuevos[:60],
                "objetos": {"viejo": len(mv), "mod": len(mm), "nuevo": len(mn)},
                "aplicables": len({r["name"] for r in reglas if r["name"] in mn}),
                "perdidas": len({r["name"] for r in reglas if r["name"] not in mn})}
    finally:
        for p in tmp:
            try:
                os.remove(p)
            except OSError:
                pass


def portar(mod_raw: bytes, viejo_raw: bytes, nuevo_raw: bytes,
           borrar_tambien: bool = True, igualar: bool = True,
           max_reglas: int = 30000) -> dict:
    """Aplica los cambios del mod al original nuevo. Devuelve dict con data/log."""
    datos = analizar(mod_raw, viejo_raw, nuevo_raw, max_reglas=max_reglas)
    tmp = os.path.join("/tmp", "portar-nuevo-%s.bundle" % uuid.uuid4().hex[:8])
    open(tmp, "wb").write(nuevo_raw)
    try:
        ob = bc.open_bundle(tmp)
        log = []
        ok, log_apl = bc.apply_rules(ob.env, datos["reglas"], log=log, match="name")
        quita = 0
        if borrar_tambien and datos["borrados"]:
            mapa_n = _mapa(ob.env)
            pids = []
            for b in datos["borrados"]:
                for pid, o, _tt in mapa_n.get(b["name"], []):
                    if o.type.name == b["type"]:
                        pids.append(pid)
            if pids:
                r = bc.delete_objects(ob.env, pids, log=log)
                quita = r.get("borrados", 0) if isinstance(r, dict) else len(pids)
        out = bc.save_bundle(ob.env)
        out, nota = tm.aplicar(out, nuevo_raw, igualar)
        if nota:
            log.append(nota)
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass

    # verificación: se reabre lo entregado
    ver_ok, ver_error = True, ""
    vt = os.path.join("/tmp", "portar-ver-%s.bundle" % uuid.uuid4().hex[:8])
    open(vt, "wb").write(out)
    try:
        ov = bc.open_bundle(vt)
        objetos = len({str(o.path_id) for o, _ in bc.iter_objects(ov.env)})
    except Exception as e:  # noqa: BLE001
        ver_ok, ver_error, objetos = False, str(e)[:200], 0
    finally:
        try:
            os.remove(vt)
        except OSError:
            pass

    return {"ok": ver_ok, "error": ver_error, "data": out, "log": log,
            "reglas_ok": ok, "reglas_total": len(datos["reglas"]),
            "borrados": quita, "objetos_final": objetos,
            "sin_objeto_en_nuevo": datos["sin_objeto_en_nuevo"],
            "objetos_nuevos": datos["objetos_nuevos"],
            "aviso_objetos": datos["aviso_objetos"],
            "perdidas": datos["perdidas"], "aplicables": datos["aplicables"],
            "bytes_antes": len(nuevo_raw), "bytes_despues": len(out)}


def informe(r: dict, nombre: str = "") -> str:
    L = ["ACTUALIZAR UN MOD A LA VERSIÓN NUEVA", "=" * 60, ""]
    if nombre:
        L.append("mod: %s" % nombre)
    L.append("reglas trasladadas: %d de %d" % (r.get("reglas_ok", 0), r.get("reglas_total", 0)))
    L.append("objetos borrados que se respetan: %d" % r.get("borrados", 0))
    L.append("objetos del archivo final: %d" % r.get("objetos_final", 0))
    L.append("peso: %d → %d bytes" % (r.get("bytes_antes", 0), r.get("bytes_despues", 0)))
    L.append("")
    if r.get("sin_objeto_en_nuevo"):
        L.append("Objetos que ya NO existen en la versión nueva (esos cambios se pierden):")
        for x in r["sin_objeto_en_nuevo"]:
            L.append("  · " + x)
        L.append("")
    if r.get("objetos_nuevos"):
        L.append("Objetos nuevos de la temporada (el mod no los toca):")
        for x in r["objetos_nuevos"][:40]:
            L.append("  · " + x)
        L.append("")
    L.append("Qué se aplicó:")
    L += ["  " + x for x in (r.get("log") or [])[:400]]
    return "\n".join(L)
