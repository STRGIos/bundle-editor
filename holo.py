"""Hologramas / shaders — cambiar el shader de los materiales.

Los «códigos» que usa la gente para los hologramas son Path ID de shaders del
bundle de shaders del juego. En el bundle de arma/ropa/pared los materiales
apuntan a esos shaders con m_FileID = 1 (archivo externo), así que basta con
cambiar el m_PathID del material: no hay que copiar nada dentro del bundle.

Catálogo confirmado sobre el bundle `shaders.*` de FF (build del usuario):

   8393175  BRMobile/Avatar/Glass                        holo cristal
   6276975  BRMobile/Avatar/Cloth                        holo tela
   6298710  BRMobile/Avatar/CutScene/Cloth_Clip_CutScene holo tela (cutscene)
   -723329  BRMobile/Avatar/Skin                         holo piel
   -675285  BRMobile/Avatar/DefaultAvatar                holo cuerpo
   -333333  BRMobile/Special/PickupDiffuse               holo arma A
   3504935  BRMobile/Special/PickupDiffuse               holo arma B
   -5267951441417683021  UI/Glass                        pared transparente A
   893500320385684910    UI/Glass                        pared transparente B

Los códigos se aceptan abreviados (8393175) o completos
(839317541599106419): se comparan por el principio del Path ID.
"""
from __future__ import annotations

import uuid

import bundlecore as bc

CATALOGO = [
    {"codigo": "8393175", "pid": "839317541599106419",
     "shader": "BRMobile/Avatar/Glass", "etiqueta": "Holo cristal", "grupo": "ropa",
     "para": "ropa y armas: efecto vidrio/energía"},
    {"codigo": "6276975", "pid": "6276975003217442154",
     "shader": "BRMobile/Avatar/Cloth", "etiqueta": "Holo tela", "grupo": "ropa",
     "para": "ropa: la tela se vuelve holográfica"},
    {"codigo": "6298710", "pid": "6298710103464477480",
     "shader": "BRMobile/Avatar/CutScene/Cloth_Clip_CutScene", "etiqueta": "Holo tela cutscene",
     "grupo": "ropa", "para": "ropa en cinemáticas"},
    {"codigo": "-723329", "pid": "-723329848025175956",
     "shader": "BRMobile/Avatar/Skin", "etiqueta": "Holo piel", "grupo": "ropa",
     "para": "cuerpo/piel del personaje"},
    {"codigo": "-675285", "pid": "-6752853195891321129",
     "shader": "BRMobile/Avatar/DefaultAvatar", "etiqueta": "Holo cuerpo", "grupo": "ropa",
     "para": "cuerpo entero con el shader por defecto"},
    {"codigo": "-333333", "pid": "-3333330928057165289",
     "shader": "BRMobile/Special/PickupDiffuse", "etiqueta": "Holo arma A", "grupo": "arma",
     "para": "armas y coches"},
    {"codigo": "3504935", "pid": "3504935391519681939",
     "shader": "BRMobile/Special/PickupDiffuse", "etiqueta": "Holo arma B", "grupo": "arma",
     "para": "armas y coches (la otra variante)"},
    {"codigo": "-5267951441417683021", "pid": "-5267951441417683021",
     "shader": "UI/Glass", "etiqueta": "Pared transparente A", "grupo": "pared",
     "para": "paredes gloo: se ven a través"},
    {"codigo": "893500320385684910", "pid": "893500320385684910",
     "shader": "UI/Glass", "etiqueta": "Pared transparente B", "grupo": "pared",
     "para": "paredes gloo: la otra variante"},
]

POR_CODIGO = {c["codigo"]: c for c in CATALOGO}
POR_PID = {c["pid"]: c for c in CATALOGO}


def resolver_codigo(txt: str) -> str:
    """Acepta 8393175, 839317541599106419 o -5267951441417683021.

    Devuelve el Path ID completo si el código coincide con el catálogo; si no,
    devuelve el número tal cual (el usuario puede pegar un código nuevo).
    """
    t = (txt or "").strip().replace(" ", "")
    if not t:
        raise ValueError("falta el código del shader")
    neg = t.startswith("-")
    cuerpo = t.lstrip("-")
    if not cuerpo.isdigit():
        raise ValueError("el código tiene que ser un número (el Path ID del shader)")
    for c in CATALOGO:
        if c["codigo"].lstrip("-") == cuerpo and c["codigo"].startswith("-") == neg:
            return c["pid"]
    # prefijo de un shader conocido (por si pegan el número recortado)
    for c in CATALOGO:
        if c["pid"].lstrip("-").startswith(cuerpo) and c["pid"].startswith("-") == neg:
            return c["pid"]
    return ("-" + cuerpo) if neg else cuerpo


def _nombre_shader(env, pid, file_id, internos):
    if str(pid) in internos:
        return internos[str(pid)]
    c = POR_PID.get(str(pid))
    if c:
        return c["shader"]
    return "" if file_id else "(interno)"


def _uso_materiales(env) -> dict:
    """Cuenta cuántos renderers usan cada material (para saber qué se va a tocar)."""
    uso = {}
    for o, tt in bc.iter_objects(env):
        if o.type.name not in ("MeshRenderer", "SkinnedMeshRenderer", "SpriteRenderer"):
            continue
        if not isinstance(tt, dict):
            continue
        for m in tt.get("m_Materials") or []:
            if isinstance(m, dict):
                pid = str(m.get("m_PathID"))
                if pid in uso:
                    uso[pid] += 1
                else:
                    uso[pid] = 1
    return uso


def analizar(env) -> dict:
    internos = {}
    for o, tt in bc.iter_objects(env):
        if o.type.name != "Shader" or not isinstance(tt, dict):
            continue
        nombre = ""
        pf = tt.get("m_ParsedForm")
        if isinstance(pf, dict):
            nombre = pf.get("m_Name") or ""
        internos[str(o.path_id)] = nombre

    uso = _uso_materiales(env)
    mats = []
    props = {}
    for o, tt in bc.iter_objects(env):
        if o.type.name != "Material" or not isinstance(tt, dict):
            continue
        sh = tt.get("m_Shader") or {}
        pid_sh = sh.get("m_PathID")
        fid = sh.get("m_FileID", 0)
        cols = []
        for par in (tt.get("m_SavedProperties") or {}).get("m_Colors") or []:
            try:
                cols.append(par[0])
            except Exception:
                pass
        for k in cols:
            props[k] = props.get(k, 0) + 1
        cat = POR_PID.get(str(pid_sh))
        mats.append({
            "pid": str(o.path_id),
            "nombre": tt.get("m_Name") or "(sin nombre)",
            "shader_pid": str(pid_sh),
            "shader_file": fid,
            "shader_nombre": _nombre_shader(env, pid_sh, fid, internos),
            "holo": cat["etiqueta"] if cat else "",
            "colores": cols,
            "usado_por": uso.get(str(o.path_id), 0),
        })
    mats.sort(key=lambda m: (-m["usado_por"], m["nombre"].lower()))
    shaders = [{"pid": k, "nombre": v} for k, v in internos.items()]
    return {"materiales": mats, "shaders": shaders,
            "propiedades_color": sorted(props.items(), key=lambda x: -x[1]),
            "catalogo": CATALOGO, "objetos": len(list(env.objects))}


def shaders_de(env):
    """Lista de shaders del bundle: [{pid, nombre}]. Sirve para iOS.

    En Android y en iOS los Path ID de los shaders NO tienen por qué coincidir.
    Si el usuario sube el bundle `shaders.*` de SU build, aquí sacamos el Path ID
    real de cada shader por nombre, y así el mismo código vale en las dos
    plataformas.
    """
    out = []
    for o, tt in bc.iter_objects(env):
        if o.type.name != "Shader" or not isinstance(tt, dict):
            continue
        nombre = ""
        pf = tt.get("m_ParsedForm")
        if isinstance(pf, dict):
            nombre = pf.get("m_Name") or ""
        if not nombre:
            nombre = tt.get("m_Name") or ""
        out.append({"pid": str(o.path_id), "nombre": str(nombre)})
    out.sort(key=lambda x: x["nombre"].lower())
    return out


def resolver_por_nombre(lista, nombre):
    """Path ID del shader `nombre` dentro de la lista del build del usuario."""
    n = (nombre or "").strip().lower()
    if not n:
        return None
    for x in lista:
        if (x.get("nombre") or "").lower() == n:
            return x["pid"]
    for x in lista:
        if (x.get("nombre") or "").lower().endswith("/" + n):
            return x["pid"]
    return None


def aplicar(env, pids, shader_pid: str, color=None, prop: str = "",
            props_extra=None, transparente=True) -> dict:
    """Cambia el shader de los materiales elegidos y, si se pide, su color.

    `transparente=True` deja el material como el holograma que funciona en el
    juego: cola de dibujo 3001 (transparente), lightmap flags 4 y la keyword
    _TINTCOLOR_ON. Sin eso el shader se queda opaco y no se ve el efecto.
    """
    pids = [str(p) for p in (pids or [])]
    if not pids:
        raise ValueError("no has elegido ningún material")
    objetivo = int(shader_pid)
    props = [prop] if prop else []
    props += [p for p in (props_extra or []) if p and p not in props]
    tocados, cambiados, sin = 0, [], 0
    for o, tt in bc.iter_objects(env):
        if o.type.name != "Material" or not isinstance(tt, dict):
            continue
        if str(o.path_id) not in pids:
            continue
        sh = tt.get("m_Shader")
        if not isinstance(sh, dict):
            continue
        viejo = str(sh.get("m_PathID"))
        fid = sh.get("m_FileID", 0)
        sh["m_PathID"] = objetivo
        # si el material no apuntaba a un shader externo y el nuevo no está dentro,
        # hay que marcarlo como externo (file 1) para que el juego lo resuelva.
        if not fid:
            fid = 1
        sh["m_FileID"] = fid
        if transparente:
            tt["m_ShaderKeywords"] = "_TINTCOLOR_ON"
            tt["m_LightmapFlags"] = 4
            tt["m_CustomRenderQueue"] = 3001
        if color:
            cols = (tt.get("m_SavedProperties") or {}).get("m_Colors") or []
            for i, par in enumerate(cols):
                try:
                    clave = par[0]
                except Exception:
                    continue
                if props and clave not in props:
                    continue
                d = par[1]
                d["r"], d["g"], d["b"], d["a"] = color
                cols[i] = (clave, d)
        try:
            with bc.silencio():
                o.save_typetree(tt)
            tocados += 1
            cambiados.append({"pid": str(o.path_id), "nombre": tt.get("m_Name"),
                              "antes": viejo, "despues": str(objetivo)})
        except Exception:
            sin += 1
    if not tocados:
        raise ValueError("no se pudo cambiar ningún material (mira que sigan existiendo)")
    return {"tocados": tocados, "fallidos": sin, "cambios": cambiados}
