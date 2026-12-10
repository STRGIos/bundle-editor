"""Chequeo de bundles: qué build es, qué mod lleva dentro y si es seguro.

Trabaja sobre cualquier bundle UnityFS (Free Fire y en general):
  · Reconoce de qué build viene un `assetindexer` por su nombre (los cuatro
    nombres que usa Free Fire) y, si no lo conoce, por lo que trae dentro.
  · Dice qué le hicieron al archivo: antena (bindPoses), aimbot (hueso cabeza
    duplicado y escalado), antena de mano (hueso spine gigante), pared gloo
    (colisionadores apagados / parche IceWall quitado) o si está limpio.
  · Compara con el original de otro build y dice si se puede trasladar tal cual
    (Path ID iguales) o hay que ir por nombre.
  · Aplica las reglas de siempre de las paredes: colliders en false y fuera el
    parche IceWall.
"""
from __future__ import annotations

import os

import bundlecore as bc

# --------------------------------------------------------------- builds
# Los cuatro assetindexer de avatar que usa Free Fire. El nombre es la huella:
# ese hash lo calcula el build y no cambia entre versiones.
BUILDS = [
    ("U0jVgfPVdG5YZ2HvIuO5tFkQcCM~3D", "FF Max · Android", "android", "max"),
    ("JmRaFcMzOTGGfaDFykNaobjaaSw~3D", "FF Normal (Play Store) · Android", "android", "normal"),
    ("YJ~2FW7EkU5pRkVg51NrKyx4LXid8~3D", "FF Max · iOS", "ios", "max"),
    ("U6Zffc4YIR3DslNj3cXvYGAqz58~3D", "FF Normal · iOS", "ios", "normal"),
]

TIPOS_COLISION = ("BoxCollider", "MeshCollider", "SphereCollider", "CapsuleCollider",
                  "TerrainCollider", "WheelCollider")

# ------------------------------------------------- parche IceWall (paredes gloo)
# El que hay que quitar para que la pared se vuelva traspasable, confirmado con
# AssetStudio: MonoScript «IceWall», Path ID 5532336164867722471, File ID 0.
PIDS_PARCHE_ICEWALL = ("5532336164867722471",)
NOMBRES_PARCHE_ICEWALL = ("IceWall",)

# Otros MonoScript de la misma familia que viven dentro del bundle. No hacen
# falta para que la pared deje de chocar: se quitan solo si se pide aparte.
PIDS_PARCHE_EXTRA = ("-4005339927852508472",)          # LevelIceWallExport
NOMBRES_PARCHE_EXTRA = ("LevelIceWallExport", "LevelIceWall")


def _fl(x, defecto=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return defecto


def _escala(b):
    s = b.get("scale") if isinstance(b, dict) else None
    if not isinstance(s, dict):
        return 1.0
    return max(abs(_fl(s.get(k), 1.0)) for k in ("x", "y", "z"))


# --------------------------------------------------------------- build
def detectar_build(nombre: str, info: dict | None = None, env=None) -> dict:
    """Devuelve {etiqueta, plataforma, version, confianza, pistas[]}."""
    base = os.path.basename(nombre or "")
    pistas = []
    for token, etiqueta, plat, ver in BUILDS:
        if token in base:
            return {"etiqueta": etiqueta, "plataforma": plat, "version": ver,
                    "confianza": "alta", "conocido": True,
                    "pistas": [f"el nombre trae el hash de {etiqueta}"]}

    # nombre desconocido: mirar dentro
    tipos, nombres = {}, []
    if env is not None:
        for o, tt in bc.iter_objects(env):
            tipos[o.type.name] = tipos.get(o.type.name, 0) + 1
            if len(nombres) < 400:
                nm = bc.obj_name(o, tt)
                if nm:
                    nombres.append(nm)

    if any("IceWall" in n for n in nombres) or tipos.get("BoxCollider"):
        pistas.append("tiene IceWall / colisionadores: es una pared gloo (optionalab_weapon)")
        return {"etiqueta": "Pared gloo (weapon)", "plataforma": "?", "version": "?",
                "confianza": "media", "conocido": False, "pistas": pistas}

    tiene_mesh = any(isinstance(tt, dict) and "meshData" in tt
                     for _, tt in bc.iter_objects(env)) if env is not None else False
    if tiene_mesh:
        pistas.append("trae meshData/bindPoses: es un avatar (cuerpo)")
        return {"etiqueta": "Avatar (cuerpo)", "plataforma": "?", "version": "?",
                "confianza": "media", "conocido": False, "pistas": pistas}

    if info:
        u = info.get("unity_revision") or ""
        pistas.append(f"Unity {u}" if u else "sin datos de Unity")
    if base.lower().startswith(("optionalab_avatar", "assetindexer")):
        pistas.append("el nombre no es de los cuatro conocidos: puede ser otro build o "
                      "un archivo ya renombrado")
    return {"etiqueta": "Desconocido", "plataforma": "?", "version": "?",
            "confianza": "baja", "conocido": False, "pistas": pistas}


# --------------------------------------------------------------- mod
def analizar_avatar(env) -> dict:
    """Busca las firmas de antena / aimbot / antena de mano dentro del avatar."""
    res = {"mallas": 0, "antena": None, "aimbot": [], "antena_mano": [],
           "huesos": 0, "matrices": 0}
    for o, tt in bc.iter_objects(env):
        if not isinstance(tt, dict):
            continue
        md = tt.get("meshData")
        if not isinstance(md, dict):
            continue
        res["mallas"] += 1
        nombre = tt.get("m_Name") or str(o.path_id)
        bones = md.get("umaBones") if isinstance(md.get("umaBones"), list) else []
        poses = md.get("bindPoses") if isinstance(md.get("bindPoses"), list) else []
        res["huesos"] += len(bones)
        res["matrices"] += len(poses)

        # --- antena: e33 (y las de al lado) fuera de 1
        valores = [_fl(m.get("e33"), 1.0) for m in poses if isinstance(m, dict)]
        raros = [v for v in valores if abs(v - 1.0) > 1e-4]
        if raros:
            alto = max(raros)
            if res["antena"] is None:
                res["antena"] = {"valor": round(alto, 3), "matrices": 0,
                                 "total": 0, "mallas": []}
            res["antena"]["valor"] = max(res["antena"]["valor"], round(alto, 3))
            res["antena"]["matrices"] += len(raros)
            res["antena"]["total"] += len(valores)
            res["antena"]["mallas"].append(nombre)

        # --- aimbot: hueso cabeza duplicado y escalado
        cabezas = [(i, b) for i, b in enumerate(bones)
                   if isinstance(b, dict) and b.get("name") == "bone_Head"]
        if len(cabezas) > 1:
            for i, b in cabezas:
                sc = _escala(b)
                if sc > 1.2:
                    res["aimbot"].append({"malla": nombre, "hueso": "bone_Head",
                                          "indice": i, "escala": round(sc, 3),
                                          "zona": "cabeza"})

        # --- antena de mano: bone_Spine gigante (o bones movidos a spine)
        for i, b in enumerate(bones):
            if not isinstance(b, dict) or b.get("name") not in ("bone_Spine", "bone_Neck",
                                                                "bone_Left_Weapon"):
                continue
            sc = _escala(b)
            if sc > 2.0:
                res["antena_mano"].append({"malla": nombre, "hueso": b.get("name"),
                                           "indice": i, "escala": round(sc, 3)})
    return res


def analizar_pared(env) -> dict:
    """Colisionadores y parche IceWall de una pared gloo.

    El parche que de verdad hay que quitar es el MonoScript «IceWall»
    (Path ID 5532336164867722471). Se busca primero por Path ID y, si el build
    trae otro número, por nombre exacto. Los demás scripts de la familia
    (LevelIceWallExport / LevelIceWall) se informan aparte, como opcionales.
    """
    res = {"colisionadores": 0, "encendidos": 0, "icewall_objetos": 0,
           "parche": [], "parche_extra": [], "pids_colision": []}
    for o, tt in bc.iter_objects(env):
        if not isinstance(tt, dict):
            continue
        nm = bc.obj_name(o, tt) or ""
        if o.type.name in TIPOS_COLISION:
            res["colisionadores"] += 1
            if tt.get("m_Enabled", True):
                res["encendidos"] += 1
            res["pids_colision"].append(str(o.path_id))
        if "IceWall" in nm or "Gloo" in nm:
            res["icewall_objetos"] += 1
        if o.type.name == "MonoScript":
            pid = str(o.path_id)
            ficha = {"pid": pid, "nombre": nm, "tipo": o.type.name}
            if pid in PIDS_PARCHE_ICEWALL:
                ficha["como"] = "Path ID"
                res["parche"].append(ficha)
            elif nm in NOMBRES_PARCHE_ICEWALL:
                ficha["como"] = "nombre"
                res["parche"].append(ficha)
            elif pid in PIDS_PARCHE_EXTRA or nm in NOMBRES_PARCHE_EXTRA:
                ficha["como"] = "Path ID" if pid in PIDS_PARCHE_EXTRA else "nombre"
                res["parche_extra"].append(ficha)
    return res


def aplicar_antena_segura(pa: str, valor: float = 20.0, key: str = "",
                          solo_mallas=None) -> tuple[bytes, list, dict]:
    """Antena en modo mínimo: solo las matrices reales de meshData.bindPoses.

    Nada de barrido de bytes ni de tocar colisionadores, animaciones o texturas:
    se abren los objetos del avatar, se pone e33 en sus bindPoses y se guarda el
    bundle otra vez. Es la versión que menos cosas cambia y la que menos canta.
    """
    solo_mallas = [m.lower() for m in (solo_mallas or [])]
    o = bc.open_bundle(pa, key)
    log, detalle = [], []
    tocadas = 0
    for ob, tt in bc.iter_objects(o.env):
        if not isinstance(tt, dict):
            continue
        md = tt.get("meshData")
        if not isinstance(md, dict):
            continue
        nombre = (tt.get("m_Name") or "").lower()
        if solo_mallas and not any(m in nombre for m in solo_mallas):
            continue
        poses = md.get("bindPoses")
        if not isinstance(poses, list) or not poses:
            continue
        n = 0
        for m in poses:
            if not isinstance(m, dict):
                continue
            m["e33"] = float(valor)
            n += 1
        try:
            with bc.silencio():
                ob.save_typetree(tt)
        except Exception as e:  # noqa: BLE001
            log.append(f"✗ {nombre or ob.path_id}: {e}")
            continue
        tocadas += n
        detalle.append({"malla": tt.get("m_Name") or str(ob.path_id),
                        "matrices": n, "valor": float(valor)})
        log.append(f"{tt.get('m_Name') or ob.path_id}: {n} matriz/matrices a e33 = {valor:g}")
    if not tocadas:
        raise ValueError(
            "este archivo no trae bindPoses que cambiar. Normalmente significa que el "
            "avatar va limpio (sin antena); si sabes que sí la lleva, usa el método "
            "«Barrido» en la pestaña Avatares antena")
    out = bc.save_bundle(o.env)
    return out, log, {"matrices": tocadas, "mallas": detalle, "bytes": len(out)}


def _etiqueta_corta(tipos):
    cortos = []
    for t in tipos:
        for k in ("AIMBOT", "ANTENA DE MANO/CUERPO", "ANTENA", "PARED GLOO", "LIMPIO"):
            if t.startswith(k) and k not in cortos:
                cortos.append(k)
                break
    return " + ".join(cortos) or "LIMPIO"


def _riesgo(ava: dict, pared: dict | None) -> dict:
    """Nivel de riesgo del mod (para que sepas qué se ve más en el juego)."""
    nivel, motivos = 0, []
    a = ava.get("antena")
    if a:
        v = a["valor"]
        if v > 500:
            nivel = max(nivel, 3)
            motivos.append(f"e33 = {v:g} es una barbaridad (las antenas viejas traían 3000): "
                           f"se mueve muchísimo y es lo primero que canta")
        elif v > 100:
            nivel = max(nivel, 2)
            motivos.append(f"e33 = {v:g}: por encima de 100 el movimiento ya se nota mucho")
        else:
            nivel = max(nivel, 1)
            motivos.append(f"e33 = {v:g}: dentro de lo normal (20–100 es lo habitual)")
    for x in ava.get("aimbot", []):
        if x["escala"] > 2.5:
            nivel = max(nivel, 3)
            motivos.append(f"hueso cabeza x{x['escala']:g}: un hitbox así de grande se ve raro")
        else:
            nivel = max(nivel, 2)
            motivos.append(f"hueso cabeza x{x['escala']:g} (disimulado)")
    for x in ava.get("antena_mano", []):
        nivel = max(nivel, 3 if x["escala"] > 5 else 2)
        motivos.append(f"{x['hueso']} x{x['escala']:g}: la mano/columna queda enorme")
    if pared and pared.get("encendidos") == 0 and pared.get("colisionadores"):
        nivel = max(nivel, 2)
        motivos.append("todos los colisionadores apagados")
    if pared and pared.get("parche"):
        nivel = max(nivel, 2)
        motivos.append("lleva el parche IceWall dentro (para poder quitarlo hace falta ese objeto)")
    etiqueta = {0: "limpio", 1: "bajo", 2: "medio", 3: "alto"}[nivel]
    return {"nivel": nivel, "etiqueta": etiqueta, "motivos": motivos}


def compatibilidad(env_mod, env_dst) -> dict:
    """¿Se puede pasar este mod al build destino tal cual?"""
    A = {str(o.path_id): (bc.obj_name(o, tt) or "") for o, tt in bc.iter_objects(env_mod)}
    B = {str(o.path_id): (bc.obj_name(o, tt) or "") for o, tt in bc.iter_objects(env_dst)}
    if not A or not B:
        return {"pid": 0.0, "nombre": 0.0, "veredicto": "no se pudo comparar",
                "modo": "name", "detalle": []}
    inter = set(A) & set(B)
    pid = 100.0 * len(inter) / len(A)
    na = {v.lower() for v in A.values() if v}
    nb = {v.lower() for v in B.values() if v}
    nom = 100.0 * len(na & nb) / len(na) if na else 0.0
    detalle = [f"Path ID en común: {len(inter)} de {len(A)} ({pid:.0f}%)",
               f"nombres de objeto en común: {len(na & nb)} de {len(na)} ({nom:.0f}%)"]
    if pid >= 95:
        modo = "pid"
        veredicto = ("Se puede pasar tal cual: los Path ID coinciden. Aplica los cambios "
                     "en el original de tu build.")
    elif nom >= 80:
        modo = "name"
        veredicto = ("Los Path ID cambiaron pero los nombres coinciden: pásalo buscando "
                     "los objetos por nombre.")
    else:
        modo = "name"
        veredicto = ("No se parecen lo suficiente: puede ser otro build/versión. "
                     "Revisa el informe antes de aplicarlo.")
    return {"pid": round(pid, 1), "nombre": round(nom, 1), "veredicto": veredicto,
            "modo": modo, "detalle": detalle,
            "solo_mod": len(set(A) - set(B)), "solo_dst": len(set(B) - set(A))}


# --------------------------------------------------------------- chequeo
def chequear(pa: str, na: str, pb: str = "", nb: str = "", key: str = "",
             info_a: dict | None = None) -> dict:
    """Analiza uno o dos archivos y devuelve la ficha completa."""
    oa = bc.open_bundle(pa, key, na)
    build = detectar_build(na, oa.info, oa.env)
    ava = analizar_avatar(oa.env)
    pared = analizar_pared(oa.env)
    if not pared["colisionadores"] and not pared["icewall_objetos"]:
        pared = None

    out = {"build": build, "avatar": ava, "pared": pared,
           "objetos": len({str(o.path_id) for o, tt in bc.iter_objects(oa.env)}),
           "info": {k: v for k, v in oa.info.items() if k != "diag"}}

    # tipo de mod
    tipos = []
    if ava.get("antena"):
        tipos.append(f"ANTENA (e33 = {ava['antena']['valor']:g} en "
                     f"{ava['antena']['matrices']} matrices)")
    if ava.get("aimbot"):
        z = ava["aimbot"][0]
        tipos.append(f"AIMBOT ({z['zona']}, hueso x{z['escala']:g})")
    if ava.get("antena_mano"):
        z = ava["antena_mano"][0]
        tipos.append(f"ANTENA DE MANO/CUERPO ({z['hueso']} x{z['escala']:g})")
    if pared:
        if pared["parche"]:
            tipos.append("PARED GLOO con parche IceWall dentro")
        elif pared["encendidos"] == 0:
            tipos.append("PARED GLOO ya limpia (sin colisiones)")
        else:
            tipos.append("PARED GLOO sin tocar (colisiones puestas)")
    if not tipos:
        tipos.append("LIMPIO (no lleva ninguna modificación conocida)")
    out["tipos"] = tipos
    out["tipo"] = _etiqueta_corta(tipos)
    out["riesgo"] = _riesgo(ava, pared)

    if build["confianza"] == "baja" and ava["mallas"]:
        build["etiqueta"] = "assetindexer de avatar (build no reconocido por el nombre)"
        build["pistas"].append("trae meshData/bindPoses, pero el nombre no es de los cuatro "
                               "conocidos")

    # avisos de lectura
    avisos = []
    if out["info"].get("fake_flag"):
        avisos.append("Traía la bandera de cifrado puesta sin estarlo (se limpia sola).")
    if out["info"].get("reparado"):
        avisos.append("Los datos venían desalineados: el contenedor se rehizo y ahora "
                      "abre bien. No es un archivo vacío.")
    if out["objetos"] == 0:
        avisos.append("El archivo abre pero no trae ningún objeto.")
    out["avisos"] = avisos

    # referencia / destino
    if pb:
        ob = bc.open_bundle(pb, key, nb)
        out["referencia"] = {
            "build": detectar_build(nb, ob.info, ob.env),
            "compat": compatibilidad(oa.env, ob.env),
            "avatar": analizar_avatar(ob.env),
            "pared": analizar_pared(ob.env) if pared else None,
        }
        out["referencia"]["info"] = {k: v for k, v in ob.info.items() if k != "diag"}
    return out


# --------------------------------------------------------------- reglas pared
def reglas_pared(env, colliders: bool = True, icewall: bool = True,
                 extra: bool = False, pids_extra=None, log: list | None = None) -> dict:
    """Aplica las reglas de siempre a una pared gloo. Devuelve lo que hizo.

    icewall=True quita el MonoScript «IceWall» (5532336164867722471), que es el
    que hace que la pared choque. extra=True quita además LevelIceWallExport /
    LevelIceWall, solo si tú lo pides.
    """
    log = [] if log is None else log
    tocados = 0
    if colliders:
        for o, tt in bc.iter_objects(env):
            if not isinstance(tt, dict) or o.type.name not in TIPOS_COLISION:
                continue
            if tt.get("m_Enabled") is False:
                continue
            tt["m_Enabled"] = False
            try:
                with bc.silencio():
                    o.save_typetree(tt)
                tocados += 1
            except Exception as e:  # noqa: BLE001
                log.append(f"✗ no pude apagar el colisionador {o.path_id}: {e}")
        log.append(f"colisionadores apagados: {tocados}")

    borrados = []
    if icewall:
        ficha = analizar_pared(env)
        lista = list(ficha.get("parche", []))
        if extra:
            lista += list(ficha.get("parche_extra", []))
        pids = [str(x["pid"]) for x in lista]
        pids += [str(p) for p in (pids_extra or [])]
        pids = list(dict.fromkeys(pids))
        if pids:
            n, _ = bc.delete_objects(env, pids, log)
            borrados = pids
            nombres = ", ".join(sorted({x["nombre"] for x in lista})) or "extra"
            log.append(f"parche IceWall quitado: {n} objeto(s) [{nombres}]")
            log.append("Path IDs: " + ", ".join(pids))
        else:
            log.append("no hay parche IceWall que quitar en este archivo")
    return {"colliders": tocados, "borrados": borrados, "log": log}


# --------------------------------------------------------------- firma del mod
def firma_mod(env) -> dict:
    """Huella de lo que el mod cambia, para comprobar que el traslado lo conserva.

    No mira el contenedor (eso cambia con la plataforma): mira el contenido que el
    mod mete dentro —antena (e33), huesos escalados / renombrados y recuentos—.
    Si la firma del resultado es igual a la del mod, el traslado no perdió nada.
    """
    ava = analizar_avatar(env)
    huesos = []
    for o, tt in bc.iter_objects(env):
        if not isinstance(tt, dict):
            continue
        md = tt.get("meshData")
        if not isinstance(md, dict):
            continue
        malla = tt.get("m_Name") or str(o.path_id)
        for i, b in enumerate(md.get("umaBones") or []):
            if not isinstance(b, dict):
                continue
            sc = _escala(b)
            if sc > 1.2:
                huesos.append(f"{malla}|{i}|{b.get('name')}|{sc:.3f}")
    antena = ava.get("antena") or {}
    objetos = len({str(o.path_id) for o, tt in bc.iter_objects(env) if tt is not None})
    return {"objetos": objetos,
            "mallas": ava.get("mallas", 0),
            "huesos": ava.get("huesos", 0),
            "matrices": ava.get("matrices", 0),
            "e33": round(_fl(antena.get("valor"), 1.0), 3),
            "e33_matrices": antena.get("matrices", 0),
            "huesos_escalados": sorted(huesos)}


def comparar_firmas(a: dict, b: dict) -> list:
    """Diferencias entre la firma del mod y la del resultado. [] = idéntica."""
    dif = []
    if a.get("objetos") != b.get("objetos"):
        dif.append(f"objetos: {a.get('objetos')} en el mod, {b.get('objetos')} en el resultado")
    ea, eb = _fl(a.get("e33"), 1.0), _fl(b.get("e33"), 1.0)
    if abs(ea - eb) > 1e-3:
        dif.append(f"antena e33: {ea:g} en el mod, {eb:g} en el resultado")
    elif a.get("e33_matrices") != b.get("e33_matrices"):
        dif.append(f"matrices con la antena puesta: {a.get('e33_matrices')} en el mod, "
                   f"{b.get('e33_matrices')} en el resultado")
    ha, hb = a.get("huesos_escalados") or [], b.get("huesos_escalados") or []
    if ha != hb:
        faltan = [x for x in ha if x not in hb][:4]
        sobran = [x for x in hb if x not in ha][:4]
        msg = "huesos escalados distintos"
        if faltan:
            msg += " · se perdió: " + ", ".join(faltan)
        if sobran:
            msg += " · apareció: " + ", ".join(sobran)
        dif.append(msg)
    return dif
