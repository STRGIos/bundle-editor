"""Códigos de shaders: actualizar un mod a una versión nueva del juego.

Para qué sirve
--------------
Cada mod (arma, ropa, pared, avatar) no lleva el shader dentro: guarda el
**Path ID** del shader, que vive en el bundle `shaders.*` del juego. Cuando el
juego se actualiza, esos números pueden cambiar → el mod deja de verse (el
material apunta a un shader que ya no existe y el juego lo pinta mal o lo
ignora). Los Path ID son distintos en cada versión, pero el **nombre** del
shader (`BRMobile/ArtVFX/Hologram`, `BRMobile/Avatar/Glass`…) se mantiene.

Aquí:
1. se suben las dos tablas de shaders (la vieja y la nueva del juego original),
2. se saca el mapa `nombre → Path ID viejo → Path ID nuevo`,
3. se sube el mod y se reescriben sus materiales con los Path ID nuevos.
"""
from __future__ import annotations

import bundlecore as bc


def _por_nombre(lista):
    """{nombre: [pid, ...]} manteniendo el orden, para las variantes repetidas."""
    out = {}
    for x in lista:
        out.setdefault((x.get("nombre") or "").strip(), []).append(str(x.get("pid")))
    return out


def mapa(viejo_env, nuevo_env):
    """Compara dos tablas de shaders y devuelve la tabla de equivalencias."""
    a = _por_nombre(_shaders(viejo_env))
    b = _por_nombre(_shaders(nuevo_env))
    filas = []
    for nombre in sorted(set(a) | set(b)):
        viejos, nuevos = a.get(nombre, []), b.get(nombre, [])
        for i, pid in enumerate(viejos):
            nuevo = nuevos[i] if i < len(nuevos) else ""
            if not nuevos:
                estado = "ya no existe en la versión nueva"
            elif not nuevo:
                estado = "sobran variantes viejas"
            elif nuevo == pid:
                estado = "igual"
            else:
                estado = "cambia"
            filas.append({"shader": nombre or "(sin nombre)", "variante": i + 1,
                          "viejo": pid, "nuevo": nuevo, "estado": estado})
        for j in range(len(viejos), len(nuevos)):
            filas.append({"shader": nombre or "(sin nombre)", "variante": j + 1,
                          "viejo": "", "nuevo": nuevos[j], "estado": "nuevo en esta versión"})
    resumen = {
        "shaders_viejos": sum(len(v) for v in a.values()),
        "shaders_nuevos": sum(len(v) for v in b.values()),
        "cambian": sum(1 for f in filas if f["estado"] == "cambia"),
        "iguales": sum(1 for f in filas if f["estado"] == "igual"),
        "borrados": sum(1 for f in filas if f["estado"] == "ya no existe en la versión nueva"),
        "nuevos": sum(1 for f in filas if f["estado"] == "nuevo en esta versión"),
    }
    return {"filas": filas, "resumen": resumen}


def _shaders(env):
    out = []
    for o, tt in bc.iter_objects(env):
        if o.type.name != "Shader" or not isinstance(tt, dict):
            continue
        nm = ""
        pf = tt.get("m_ParsedForm")
        if isinstance(pf, dict):
            nm = pf.get("m_Name") or ""
        if not nm:
            nm = tt.get("m_Name") or ""
        out.append({"pid": str(o.path_id), "nombre": nm})
    return out


def reescribir(env_mod, filas):
    """Cambia en el mod los Path ID de shader viejos por los nuevos (por nombre)."""
    directo = {f["viejo"]: f["nuevo"] for f in filas if f["viejo"] and f["nuevo"]}
    perdidos = {f["viejo"]: f["shader"] for f in filas if f["viejo"] and not f["nuevo"]}
    # Si el shader tiene varias variantes y sólo hay un Path ID nuevo con ese nombre,
    # las viejas que se quedaron sin pareja van a ese (es el mismo shader).
    nuevos_por_nombre = {}
    for f in filas:
        if f["nuevo"]:
            nuevos_por_nombre.setdefault(f["shader"], set()).add(f["nuevo"])
    nombre_de = {f["viejo"]: f["shader"] for f in filas if f["viejo"]}
    for pid in list(perdidos):
        cands = nuevos_por_nombre.get(nombre_de.get(pid, "")) or set()
        if len(cands) == 1:
            directo[pid] = next(iter(cands))
            perdidos.pop(pid, None)
    tocados, cambiados, perdido_mats = 0, [], []
    for o, tt in bc.iter_objects(env_mod):
        if o.type.name != "Material" or not isinstance(tt, dict):
            continue
        sh = tt.get("m_Shader")
        if not isinstance(sh, dict):
            continue
        viejo = str(sh.get("m_PathID"))
        if viejo in perdidos:
            perdido_mats.append({"material": tt.get("m_Name"), "shader": perdidos[viejo]})
            continue
        nuevo = directo.get(viejo)
        if not nuevo or nuevo == viejo:
            continue
        sh["m_PathID"] = int(nuevo)
        sh["m_FileID"] = sh.get("m_FileID") or 1
        try:
            with bc.silencio():
                o.save_typetree(tt)
            tocados += 1
            cambiados.append({"material": tt.get("m_Name"), "antes": viejo, "despues": nuevo})
        except Exception:
            pass
    return {"tocados": tocados, "cambios": cambiados,
            "materiales_sin_shader": perdido_mats[:40]}


def revisar(env_mod, nuevo_env):
    """¿Cuántos materiales del mod apuntan a shaders que YA NO existen en el build?"""
    vivos = {str(x["pid"]) for x in _shaders(nuevo_env)}
    total = faltan = 0
    ejemplos = []
    for o, tt in bc.iter_objects(env_mod):
        if o.type.name != "Material" or not isinstance(tt, dict):
            continue
        total += 1
        pid = str((tt.get("m_Shader") or {}).get("m_PathID"))
        if pid not in vivos:
            faltan += 1
            if len(ejemplos) < 12:
                ejemplos.append(str(tt.get("m_Name")))
    return {"materiales": total, "sin_shader": faltan, "ejemplos": ejemplos}
