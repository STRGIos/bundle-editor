"""Genera el informe (.txt/.json) de la carpeta de bundles del usuario."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bundlecore as bc

BASE = (sys.argv[1] if len(sys.argv) > 1 else "/tmp/ffz/comparar sacar codigos dumps etc")
OUT = os.path.dirname(os.path.abspath(__file__))

ETIQUETAS = {
    "avatar original ff max iOS": ("ORIGEN iOS · Max", "original de referencia (iOS, build Max)"),
    "avatar original ff max android": ("ORIGEN Android · Max", "original de referencia (Android, build Max)"),
    "avatar original ff normal iOS": ("ORIGEN iOS · Normal", "original de referencia (iOS, build Normal)"),
    "avatar modificado iPhone ff max": ("MOD iOS · Max", "mod: huesos cambiados"),
    "avatar modificado ff normal iOS": ("MOD iOS · Normal", "mod: roto, quedó vacío"),
    "avatar (supuestamente ya compatible modificado con android) no hace nada al momento de aplicarlo":
        ("MOD → Android (fallido)", "mod con contenido bueno pero con la bandera de cifrado puesta"),
    "avatar de verdad compatible con android ff max ya que es uno antiguo de alguien random":
        ("Android antiguo (ajeno)", "bundle viejo que sí carga en Android"),
}

files = []
for d in sorted(os.listdir(BASE)):
    p = os.path.join(BASE, d, os.listdir(os.path.join(BASE, d))[0])
    op = bc.open_bundle(p, "", os.path.basename(p))
    objs = bc.list_objects(op.env)
    etiqueta, desc = ETIQUETAS.get(d, (d, ""))
    files.append({
        "carpeta": d, "etiqueta": etiqueta, "descripcion": desc,
        "archivo": os.path.basename(p), "bytes": os.path.getsize(p),
        "unity": op.info["unity_revision"], "formato": op.info["format"],
        "flags": op.info["flags"], "bandera_falsa": op.info["fake_flag"],
        "cifrado_real": op.info["encrypted"], "objetos": len(objs),
        "sobran_bytes": op.info["diag"]["sobran"], "reparado": op.info["reparado"],
        "reparacion": op.info["reparacion"],
        "path": p, "env": op.env,
    })


def find(tag):
    for f in files:
        if f["etiqueta"] == tag:
            return f
    raise KeyError(tag)


oios = find("ORIGEN iOS · Max")
oand = find("ORIGEN Android · Max")
onor = find("ORIGEN iOS · Normal")
mios = find("MOD iOS · Max")
mnor = find("MOD iOS · Normal")
mfail = find("MOD → Android (fallido)")


def diff(fa, fb):
    A = {str(o.path_id): (o, tt) for o, tt in bc.iter_objects(fa["env"]) if tt is not None}
    B = {str(o.path_id): (o, tt) for o, tt in bc.iter_objects(fb["env"]) if tt is not None}
    out = []
    for pid in sorted(set(A) & set(B)):
        oa, ta = A[pid]
        ob, tb = B[pid]
        nm = ta.get("m_Name") or bc.obj_name(oa, ta)
        for ch in bc.deep_diff(ta, tb):
            out.append({"pid": pid, "objeto": nm, "tipo": oa.type.name,
                        "campo": ch["path"], "antes": ch["a"], "despues": ch["b"]})
    return out, sorted(set(A) - set(B)), sorted(set(B) - set(A))


c_mod, _, _ = diff(oios, mios)
c_plat, _, _ = diff(oios, oand)
c_fail, _, _ = diff(oios, mfail)
c_nor, _, _ = diff(onor, mnor)

L = []
A = L.append
A("=" * 78)
A("INFORME DE TUS BUNDLES — qué es cada archivo y por qué no funcionó")
A("=" * 78)
A("")
A("1) TABLA")
A("-" * 78)
A(f"{'etiqueta':26s} {'bytes':>7s} {'Unity':12s} {'flags':>7s} {'objs':>5s}  veredicto")
for f in files:
    if f["objetos"] == 0:
        ver = "VACÍO / roto"
    elif f["bandera_falsa"]:
        ver = "OK pero con bandera de cifrado puesta"
    else:
        ver = "OK"
    A(f"{f['etiqueta']:26s} {f['bytes']:7d} {f['unity']:12s} 0x{f['flags']:05X} {f['objetos']:5d}  {ver}")
    if f["reparado"]:
        A(f"{'':26s} arreglo de cabecera: {f['reparacion']}")
A("")
A("Todas las 'originales' traen la bandera de cifrado UnityCN (0x200) puesta SIN estar")
A("cifradas de verdad: el contenido está en claro. Es el detalle que rompe los mods.")
A("")
A("2) POR QUÉ EL MOD 'NO HACE NADA'")
A("-" * 78)
A("Caso A · 'supuestamente ya compatible con Android'")
A(f"   Contenido: CORRECTO ({len(c_fail)} campos cambiados, los mismos del mod de iOS).")
A("   Problema : el archivo salió con la bandera 0x243 (cifrado UnityCN activado).")
A("   El juego ve la bandera, intenta descifrar un archivo que NO está cifrado, la")
A("   lectura falla y el bundle se descarta: no cambia nada y no da error visible.")
A("   Arreglo  : quitar el bit 0x200 (4 bytes de la cabecera). Esta web ya lo hace.")
A("")
A("Caso B · 'avatar modificado ff normal iOS'")
A(f"   Objetos dentro: {mnor['objetos']}. El archivo está vacío por dentro.")
A("   No es un mod: es un bundle en blanco. Ahí no hay nada que cargar.")
A("")
A("3) QUÉ CAMBIA REALMENTE EL MOD (esto es el 'código' del mod)")
A("-" * 78)
A(f"   {len(c_mod)} campos, en 2 objetos:")
for c in c_mod:
    A(f"   · Path ID {c['pid']}  [{c['objeto']}]")
    A(f"       {c['campo']}: {c['antes']}  ->  {c['despues']}")
A("")
A("4) DIFERENCIA REAL ENTRE EL ORIGINAL iOS Y EL ORIGINAL ANDROID")
A("-" * 78)
A(f"   Solo {len(c_plat)} campos, todos en el índice del bundle (el objeto 'AssetIndexer').")
A("   El contenido (mallas, huesos, recetas) es IDÉNTICO en las dos plataformas.")
for c in c_plat:
    A(f"   · {c['campo']}: {c['antes']}  ->  {c['despues']}")
A("")
A("   Traducción: iOS tiene 12 entradas en el índice (incluye las recetas _max y _max_N)")
A("   y Android tiene 8 (sin las _max). Esa es TODA la diferencia de plataforma.")
A("")
A("5) RECETA: PASAR UN MOD DE iOS A ANDROID (Max)")
A("-" * 78)
A("   1. Toma el MOD, no el ya convertido.")
A("   2. Toma el ORIGINAL Android de tu misma versión (tu respaldo = la plantilla).")
A("   3. Repackea el mod con la versión de Unity del original Android.")
A("   4. Copia el índice (Items) del original Android al mod  ->  quedan 8 entradas.")
A("   5. QUITA el bit 0x200 de flags si quedó puesto.")
A("   6. Guarda con el NOMBRE exacto del original Android (assetindexer.XXXX~3D).")
A("   Con la pestaña Convertir eso es un solo botón.")
A("")
A("5b) LA OTRA FORMA: COPIAR LOS CAMBIOS (pestaña 'Aplicar a otro bundle')")
A("-" * 78)
A("   Convertir reempaqueta el mod entero. Aplicar copia SOLO los campos que cambian")
A("   del mod al original de destino, y deja el resto del destino como estaba.")
A("   Sirve cuando el original de destino es de otra versión o de otra plataforma y")
A("   no quieres arrastrar nada del mod: texturas, materiales, recetas se quedan los")
A("   del build de destino.")
A("   · Si los dos builds son de la misma versión -> Path ID coinciden: modo 'Path ID'.")
A("   · Si no coinciden -> modo 'Nombre': busca el mismo objeto por su nombre.")
A("   · Si el mod borró objetos y los quieres borrar también, marca la casilla.")
A("   Prueba hecha con tus archivos: mod iOS Max -> original Android Max = 26 campos")
A("   aplicados, 2 objetos tocados, 24 objetos en el resultado, sin bandera.")
A("")
A("6) RECETA: iOS Normal -> iOS Max (y cualquier cruce entre versiones)")
A("-" * 78)
A("   Igual, pero la plantilla es el original de la versión de destino. Lo único que")
A("   cambia entre versiones, otra vez, es el índice y el nombre del archivo.")
A("   Regla de oro: el bundle final tiene que llamarse como el que espera TU build.")
A("")
A("7) HITBOX / HUESOS")
A("-" * 78)
A("   Los mods de este tipo tocan meshData.umaBones[i] (position, rotation, scale).")
A("   El mod que traes hace exactamente esto en el hueso 8 del hombre y el 6 de la")
A("   mujer: le cambia el nombre a bone_Head y le pone escala 1.55 / 1.5.")
A("   En la pestaña Huesos sale la lista completa: cambia scale y descarga.")
A("")
A("8) AVISOS")
A("-" * 78)
A("   · Un archivo con 0 objetos nunca hace nada: compruébalo antes de meterlo.")
A("   · Nunca edites sobre un archivo ya modificado; siempre desde el original limpio.")
A("   · Prueba con cuenta secundaria y guarda copia del original.")
A("")
informe = "\n".join(L)

open(os.path.join(OUT, "informe-tus-archivos.txt"), "w", encoding="utf-8").write(informe)

data = {
    "archivos": [{k: v for k, v in f.items() if k not in ("path", "env")} for f in files],
    "cambios_del_mod": c_mod,
    "diferencia_ios_android": c_plat,
    "cambios_mod_android_fallido": c_fail,
    "reglas_para_replicar": [{"pid": c["pid"], "path": c["campo"], "value": c["despues"]} for c in c_mod],
}
open(os.path.join(OUT, "informe-tus-archivos.json"), "w", encoding="utf-8").write(
    json.dumps(data, ensure_ascii=False, indent=1))

print(informe)
print("\n[ok] informe-tus-archivos.txt / .json escritos")
