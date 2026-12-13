"""Hologramas — cambiar el shader (y el color) de los materiales.

Cómo funciona de verdad en FF
-----------------------------
Dentro del arma / ropa / pared, cada material guarda a qué shader apunta
(`m_Shader` con `m_FileID = 1`, o sea: el shader vive FUERA, en el bundle
`shaders.*` del juego). Para poner un holograma basta escribir ahí el Path ID
del shader bueno. No hay que copiar nada dentro del bundle.

Lo que estaba mal antes
-----------------------
Los «códigos» que corrían por los tutoriales (8393175, -333333, 6276975…) son
Path ID reales, pero de shaders **genéricos**: `BRMobile/Special/PickupDiffuse`
es el shader OPACO de los objetos del mapa (`QUEUE Geometry+200`),
`BRMobile/Avatar/Glass` es el del cristal de las ventanas de avatar, etc.
Ponerlos en un arma cambia el shader pero no da aspecto de holograma: el arma
sigue opaca y en el juego no se nota nada. Eso es lo que te pasaba.

El shader que sí hace el efecto es `BRMobile/ArtVFX/Hologram` (tiene
`_TintColor`, `_RimColor`, `_ScanColor`, `_SourceAlpha`, `_DestAlpha`,
`_Cull`… y `QUEUE Transparent`). Con él se pone el color, el blend y la cola
de dibujo y el material se ve holográfico.

Recetas
-------
Cada receta dice: shader (por NOMBRE, para resolver el Path ID del build del
usuario), qué colores tocar, qué floats y qué cola de dibujo. Solo se escriben
las propiedades que existen (o que el shader declara), así no se rompe nada.
"""
from __future__ import annotations

import bundlecore as bc

# Atajos de blend de Unity (m_SrcBlend / m_DstBlend)
BLEND = {"Zero": 0, "One": 1, "DstColor": 2, "SrcColor": 3, "OneMinusDstColor": 4,
         "SrcAlpha": 5, "OneMinusSrcColor": 6, "DstAlpha": 7, "OneMinusDstAlpha": 8,
         "SrcAlphaSaturate": 9, "OneMinusSrcAlpha": 10}

RECETAS = [
    {
        "id": "holo",
        "etiqueta": "Holo real (Hologram)",
        "shader": "BRMobile/ArtVFX/Hologram",
        "codigo": "-8478029966577821520",
        "grupo": "holo",
        "para": "ropa, arma y cuerpo. Es el shader de holograma del propio juego: "
                "tinte + brillo de borde + barrido. El que hay que usar.",
        "colores": ["_TintColor", "_RimColor", "_ScanColor"],
        "floats": {"_SourceAlpha": BLEND["SrcAlpha"], "_DestAlpha": BLEND["One"],
                   "_Cull": 0, "_Scan": 1, "_Line": 1},
        "queue": 3001,
        "keywords": "",
    },
    {
        "id": "holo_glass",
        "etiqueta": "Holo cristal (Glass)",
        "shader": "BRMobile/Avatar/Glass",
        "codigo": "8393175",
        "grupo": "holo",
        "para": "ropa y armas con aspecto de vidrio/energía (el código clásico 8393175).",
        "colores": ["_MainColor"],
        "floats": {"_GlassValue": 0.35, "_ReflectIntensity": 1.5, "_CastShadow": 0},
        "queue": 3001,
        "keywords": "",
    },
    {
        "id": "holo_cloth",
        "etiqueta": "Holo tela (Cloth)",
        "shader": "BRMobile/Avatar/Cloth",
        "codigo": "6276975",
        "grupo": "holo",
        "para": "ropa: la tela se vuelve holográfica (código clásico 6276975).",
        "colores": ["_MainColor"],
        "floats": {},
        "queue": 3001,
        "keywords": "",
    },
    {
        "id": "holo_skin",
        "etiqueta": "Holo piel (Skin)",
        "shader": "BRMobile/Avatar/Skin",
        "codigo": "-723329",
        "grupo": "holo",
        "para": "el cuerpo del personaje.",
        "colores": ["_MainColor"],
        "floats": {},
        "queue": 3001,
        "keywords": "",
    },
    {
        "id": "holo_body",
        "etiqueta": "Holo cuerpo (DefaultAvatar)",
        "shader": "BRMobile/Avatar/DefaultAvatar",
        "codigo": "-675285",
        "grupo": "holo",
        "para": "cuerpo entero con el shader por defecto.",
        "colores": ["_MainColor"],
        "floats": {},
        "queue": 3001,
        "keywords": "",
    },
    {
        "id": "glass_wall",
        "etiqueta": "Pared transparente (UI/Glass)",
        "shader": "UI/Glass",
        "codigo": "-5267951441417683021",
        "grupo": "pared",
        "para": "paredes gloo: se ven a través (dos variantes, -526795… y 893500…).",
        "colores": ["_DimColor"],
        "floats": {},
        "queue": 3000,
        "keywords": "",
    },
    {
        "id": "transp",
        "etiqueta": "Transparente simple (Unlit/Transparent Colored)",
        "shader": "Unlit/Transparent Colored",
        "codigo": "-4814203374122363260",
        "grupo": "otro",
        "para": "deja el material transparente sin luz. Sirve para pruebas.",
        "colores": ["_Color"],
        "floats": {},
        "queue": 3000,
        "keywords": "",
    },
    {
        "id": "pickup",
        "etiqueta": "Arma pickup (NO es holograma)",
        "shader": "BRMobile/Special/PickupDiffuse",
        "codigo": "-333333",
        "grupo": "legacy",
        "para": "el código viejo de los tutoriales. Es OPACO (Geometry+200): cambia "
                "el shader pero no se ve ningún efecto de holograma. Se queda por "
                "compatibilidad, no lo uses para holo.",
        "colores": ["_MaskColor"],
        "floats": {},
        "queue": None,
        "keywords": None,
    },
]

POR_ID = {r["id"]: r for r in RECETAS}
POR_CODIGO = {r["codigo"]: r for r in RECETAS}
POR_SHADER = {}
for _r in RECETAS:
    POR_SHADER.setdefault(_r["shader"], _r)

# Compatibilidad con el código viejo (la pestaña mandaba "catalogo").
CATALOGO = [{"codigo": r["codigo"], "pid": r["codigo"], "shader": r["shader"],
             "etiqueta": r["etiqueta"], "grupo": r["grupo"], "para": r["para"],
             "id": r["id"]} for r in RECETAS]
POR_PID = {c["pid"]: c for c in CATALOGO}


def recetas_json(lista_shaders=None):
    """Las recetas con el Path ID resuelto para el build del usuario (si lo subió)."""
    out = []
    for r in RECETAS:
        d = {k: r[k] for k in ("id", "etiqueta", "shader", "codigo", "grupo", "para", "queue")}
        d["blend"] = {k: v for k, v in (r.get("floats") or {}).items()}
        pid = resolver_por_nombre(lista_shaders or [], r["shader"])
        d["pid_local"] = pid or ""
        d["en_tu_build"] = bool(pid)
        out.append(d)
    return out


def resolver_codigo(txt: str) -> str:
    """Acepta la etiqueta de una receta, el código (8393175) o el Path ID completo."""
    t = (txt or "").strip()
    if not t:
        raise ValueError("falta el código del shader")
    if t in POR_ID:
        return POR_ID[t]["codigo"]
    t = t.replace(" ", "")
    for r in RECETAS:
        if r["shader"].lower() == t.lower():
            return r["codigo"]
    neg = t.startswith("-")
    cuerpo = t.lstrip("-")
    if not cuerpo.isdigit():
        raise ValueError("el código tiene que ser un número (el Path ID del shader)")
    for c in CATALOGO:
        if c["codigo"].lstrip("-") == cuerpo and c["codigo"].startswith("-") == neg:
            return c["codigo"]
    for c in CATALOGO:
        if c["codigo"].lstrip("-").startswith(cuerpo) and c["codigo"].startswith("-") == neg:
            return c["codigo"]
    return ("-" + cuerpo) if neg else cuerpo


def _nombre_shader(env, pid, file_id, internos):
    if str(pid) in internos:
        return internos[str(pid)]
    c = POR_PID.get(str(pid))
    if c:
        return c["shader"]
    return "" if file_id else "(interno)"


def _uso_materiales(env) -> dict:
    """Cuántos renderers usan cada material y en qué objeto se ve."""
    uso, donde = {}, {}
    gos = {}
    for o, tt in bc.iter_objects(env):
        if o.type.name == "GameObject" and isinstance(tt, dict):
            gos[str(o.path_id)] = tt.get("m_Name") or ""
    for o, tt in bc.iter_objects(env):
        if o.type.name not in ("MeshRenderer", "SkinnedMeshRenderer", "SpriteRenderer"):
            continue
        if not isinstance(tt, dict):
            continue
        go = str((tt.get("m_GameObject") or {}).get("m_PathID"))
        nombre = gos.get(go) or ""
        for m in tt.get("m_Materials") or []:
            if isinstance(m, dict):
                pid = str(m.get("m_PathID"))
                uso[pid] = uso.get(pid, 0) + 1
                if nombre:
                    lista = donde.setdefault(pid, [])
                    if nombre not in lista and len(lista) < 3:
                        lista.append(nombre)
    return uso, donde


def _props_shader(tt):
    """Nombres de propiedades que declara un objeto Shader (si se puede leer)."""
    pf = tt.get("m_ParsedForm") or {}
    out = set()
    for x in (pf.get("m_PropInfo") or {}).get("m_Props") or []:
        try:
            out.add(x.get("m_Name"))
        except Exception:
            pass
    return out


def analizar(env) -> dict:
    internos, decl = {}, {}
    for o, tt in bc.iter_objects(env):
        if o.type.name != "Shader" or not isinstance(tt, dict):
            continue
        nombre = ""
        pf = tt.get("m_ParsedForm")
        if isinstance(pf, dict):
            nombre = pf.get("m_Name") or ""
        internos[str(o.path_id)] = nombre
        decl[str(o.path_id)] = _props_shader(tt)

    uso, donde = _uso_materiales(env)
    mats, props = [], {}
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
        sh_nombre = _nombre_shader(env, pid_sh, fid, internos)
        mats.append({
            "pid": str(o.path_id),
            "nombre": tt.get("m_Name") or "(sin nombre)",
            "shader_pid": str(pid_sh),
            "shader_file": fid,
            "shader_nombre": sh_nombre,
            "shader_existe": (str(pid_sh) in internos) if not fid else None,
            "holo": cat["etiqueta"] if cat else "",
            "colores": cols,
            "usado_por": uso.get(str(o.path_id), 0),
            "donde": donde.get(str(o.path_id), []),
            "cola": tt.get("m_CustomRenderQueue"),
        })
    mats.sort(key=lambda m: (-m["usado_por"], m["nombre"].lower()))
    shaders = [{"pid": k, "nombre": v} for k, v in internos.items()]
    return {"materiales": mats, "shaders": shaders,
            "propiedades_color": sorted(props.items(), key=lambda x: -x[1]),
            "catalogo": CATALOGO, "recetas": recetas_json(None),
            "objetos": len(list(env.objects)),
            "es_tabla_shaders": bc.es_tabla_shaders(env),
            "conteo": {"materiales": len(mats), "shaders": len(shaders)}}


def shaders_de(env):
    """Lista de shaders del bundle: [{pid, nombre}]. Sirve para resolver por nombre."""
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
        out.append({"pid": str(o.path_id), "nombre": str(nombre),
                    "props": sorted(_props_shader(tt))[:40]})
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


def _poner_color(props: dict, clave: str, color):
    """Pone (o añade) un color en m_SavedProperties.m_Colors."""
    cols = props.get("m_Colors")
    if cols is None:
        cols = []
        props["m_Colors"] = cols
    for par in cols:
        try:
            if par[0] == clave:
                d = par[1]
                d["r"], d["g"], d["b"], d["a"] = color
                return True
        except Exception:
            continue
    cols.append([clave, {"r": color[0], "g": color[1], "b": color[2], "a": color[3]}])
    return True


def _poner_float(props: dict, clave: str, valor: float):
    fl = props.get("m_Floats")
    if fl is None:
        fl = []
        props["m_Floats"] = fl
    for par in fl:
        try:
            if par[0] == clave:
                par[1] = valor
                return True
        except Exception:
            continue
    fl.append([clave, valor])
    return True


def aplicar(env, pids, shader_pid: str, color=None, prop: str = "",
            props_extra=None, transparente=True, receta=None) -> dict:
    """Cambia el shader de los materiales elegidos, con la receta que toque.

    `receta` es el dict de RECETAS (o su id). Si se pasa, se escriben sus colores,
    sus floats y su cola de dibujo; si no, se hace lo de antes (colores sueltos).
    Solo se escriben propiedades que el shader declara (si se conocen) o que ya
    tenga el material: así un material no se queda con basura de otro shader.
    """
    pids = [str(p) for p in (pids or [])]
    if not pids:
        raise ValueError("no has elegido ningún material")
    if isinstance(receta, str):
        receta = POR_ID.get(receta)
    objetivo = int(shader_pid)

    # propiedades que declara el shader destino, si está dentro de este bundle
    decl = set()
    for o, tt in bc.iter_objects(env):
        if o.type.name == "Shader" and str(o.path_id) == str(shader_pid) and isinstance(tt, dict):
            decl = _props_shader(tt)

    colores_receta = list((receta or {}).get("colores") or [])
    if prop and prop not in colores_receta:
        colores_receta.insert(0, prop)
    floats_receta = dict((receta or {}).get("floats") or {})
    queue = (receta or {}).get("queue") if receta else (3001 if transparente else None)
    keywords = (receta or {}).get("keywords") if receta else (
        "_TINTCOLOR_ON" if transparente else None)

    tocados, cambiados, sin, avisos = 0, [], 0, []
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
        sh["m_FileID"] = fid or 1
        props = tt.get("m_SavedProperties")
        if not isinstance(props, dict):
            props = {}
            tt["m_SavedProperties"] = props
        hechas = []
        if color:
            for clave in colores_receta:
                if decl and clave not in decl:
                    continue
                _poner_color(props, clave, color)
                hechas.append(clave)
            if not hechas:
                avisos.append(f"{tt.get('m_Name')}: el shader no declara "
                              f"{', '.join(colores_receta)}")
        for k, v in floats_receta.items():
            if decl and k not in decl:
                continue
            _poner_float(props, k, float(v))
            hechas.append(k)
        if queue:
            tt["m_CustomRenderQueue"] = int(queue)
        if keywords is not None:
            tt["m_ShaderKeywords"] = keywords
            tt["m_LightmapFlags"] = 4
        try:
            with bc.silencio():
                o.save_typetree(tt)
            tocados += 1
            cambiados.append({"pid": str(o.path_id), "nombre": tt.get("m_Name"),
                              "antes": viejo, "despues": str(objetivo),
                              "props": hechas[:12]})
        except Exception:
            sin += 1
    if not tocados:
        raise ValueError("no se pudo cambiar ningún material (mira que sigan existiendo)")
    return {"tocados": tocados, "fallidos": sin, "cambios": cambiados,
            "avisos": avisos[:20], "props_escritas": sorted(
                {p for c in cambiados for p in c["props"]})}
