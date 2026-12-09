#!/usr/bin/env python3
"""CLI rápido, sin navegador.

    python3 cli.py info   archivo.bundle
    python3 cli.py dump   archivo.bundle  salida.json
    python3 cli.py diff   original.bundle  mod.bundle
    python3 cli.py replicar original_destino.bundle cambios.json salida.bundle [--name] [--borrar]
    python3 cli.py convert mod.bundle  original_destino.bundle  salida.bundle  [--index]
    python3 cli.py set    archivo.bundle  salida.bundle  -9165109095992080675 meshData.umaBones[8].scale.x 1.55
    python3 cli.py bones  archivo.bundle
    python3 cli.py antena carpeta_avatares/ salida/ --valor 100 --modo uno [--perfil reglas.json] [--zip antena.zip] [--profundo]
    python3 cli.py antenna-dump archivo_o_carpeta/ [salida/] [--profundo]
"""
import json
import os
import sys

import bundlecore as bc
import antena as an

KEY = os.environ.get("UNITYCN_KEY", "").strip()
an.poner_clave(KEY)


def cmd_info(p):
    op = bc.open_bundle(p, KEY)
    i = op.info
    objs = bc.list_objects(op.env)
    print(f"archivo     : {os.path.basename(p)}")
    print(f"bytes       : {i['size']}")
    print(f"Unity       : {i['unity_revision']} ({i['unity_version']})")
    print(f"formato     : v{i['format']}")
    print(f"flags       : 0x{i['flags']:X}")
    print(f"cifrado     : {'sí' if i['encrypted'] else 'no'}")
    print(f"bandera falsa: {'sí' if i['fake_flag'] else 'no'}")
    print(f"objetos     : {len(objs)}")
    if i["note"]:
        print(f"nota        : {i['note']}")
    for o in objs:
        print(f"   {o['id']:22s} {o['type']:14s} {o['name']}")


def cmd_dump(p, out):
    op = bc.open_bundle(p, KEY)
    data = {str(o.path_id): {"type": o.type.name, "name": bc.obj_name(o, tt), "typetree": tt}
            for o, tt in bc.iter_objects(op.env)}
    open(out, "w", encoding="utf-8").write(
        json.dumps({"archivo": os.path.basename(p), "info": op.info, "objetos": data},
                   ensure_ascii=False, indent=1, default=str))
    print(f"dump escrito en {out}")


def cmd_diff(pa, pb):
    oa = bc.open_bundle(pa, KEY)
    ob = bc.open_bundle(pb, KEY)
    r = bc.compare_envs(oa.env, ob.env)
    n = 0
    for c in r["cambios"]:
        print(f"{c['pid']}  {c['path']}: {c['a']}  ->  {c['b']}")
        n += 1
    print(f"\ntotal campos distintos: {n} en {len(r['objetos_cambiados'])} objetos")
    if r["borrados"]:
        print(f"\nobjetos que están en el original y NO en el mod: {len(r['borrados'])}")
        for b in r["borrados"]:
            print(f"  - {b['pid']} [{b['type']}] {b['name']}")
    if r["agregados"]:
        print(f"\nobjetos nuevos del mod: {len(r['agregados'])}")
        for b in r["agregados"]:
            print(f"  + {b['pid']} [{b['type']}] {b['name']}")


def cmd_replicar(pt, cj, out, modo="pid", borrar=False):
    import json as _j
    op = bc.open_bundle(pt, KEY)
    datos = _j.load(open(cj, encoding="utf-8"))
    reglas = datos.get("reglas") or datos
    tgt = open(pt, "rb").read()
    ok, log = bc.apply_rules(op.env, reglas, match=modo)
    for l in log:
        print(" ·", l)
    if borrar and datos.get("borrados"):
        nb, log2 = bc.delete_objects(op.env, [b["pid"] for b in datos["borrados"]])
        for l in log2:
            print(" ·", l)
    if not ok:
        sys.exit("no se aplicó ningún cambio (prueba --name)")
    data = bc.save_bundle(op.env, "original")
    data, note = bc.force_header_from(data, tgt)
    if note:
        print(" ·", note)
    open(out, "wb").write(data)
    chk = bc.open_bundle(out, KEY)
    print(f"escrito {out} ({len(data)} bytes) · "
          f"{len({str(o.path_id) for o, tt in bc.iter_objects(chk.env) if tt})} objetos")


def cmd_convert(pm, pt, out, usar_indice):
    om = bc.open_bundle(pm, KEY)
    tgt = open(pt, "rb").read()
    if usar_indice:
        ot = bc.open_bundle(pt, KEY)
        _, log = bc.copy_index_from(om.env, ot.env)
        for l in log:
            print(" ·", l)
    data = bc.save_bundle(om.env, "original")
    data, note = bc.force_header_from(data, tgt)
    if note:
        print(" ·", note)
    open(out, "wb").write(data)
    chk = bc.open_bundle(out, KEY)
    print(f"escrito {out} ({len(data)} bytes) · {len(list(chk.env.objects))} objetos")


def cmd_set(p, out, pid, path, value):
    op = bc.open_bundle(p, KEY)
    ok, log = bc.apply_rules(op.env, [{"pid": pid, "path": path, "value": value}])
    for l in log:
        print(l)
    if not ok:
        sys.exit(1)
    open(out, "wb").write(bc.save_bundle(op.env, "original"))
    print(f"escrito {out}")


def cmd_bones(p):
    op = bc.open_bundle(p, KEY)
    for m in bc.bone_list(op.env):
        print(f"\n{m['name']} (Path ID {m['pid']}) · {len(m['bones'])} huesos")
        for b in m["bones"]:
            print(f"  [{b['i']:3d}] {b['name']:24s} escala {b['scale']}  pos {b['pos']}")



def cmd_antena_dump(ruta, salida=None, profundo=False):
    """Escribe un .txt de volcado por cada bundle (cabecera, bloques, objetos, matrices)."""
    if os.path.isdir(ruta):
        rutas = sorted(os.path.join(ruta, n) for n in os.listdir(ruta)
                       if os.path.isfile(os.path.join(ruta, n)))
    else:
        rutas = [ruta]
    destino = salida or "."
    os.makedirs(destino, exist_ok=True) if os.path.isdir(destino) or salida else None
    for p in rutas:
        nombre = os.path.basename(p)
        base = os.path.splitext(nombre)[0] or "bundle"
        out = os.path.join(destino, base + "_dump.txt") if salida else base + "_dump.txt"
        with open(p, "rb") as fh:
            txt = an.dump(fh.read(), nombre, profundo=profundo)
        with open(out, "w", encoding="utf-8") as fh:
            fh.write(txt)
        print(f"OK   {nombre} -> {out} ({txt.count(chr(10))} líneas)")


def cmd_antena(ruta, salida=None, valor=100.0, modo="uno", perfil=None, zip_out=None,
               profundo=False):
    """Pone e33 = valor en las matrices bindPoses (efecto antena)."""
    aj = None
    if perfil:
        aj = json.load(open(perfil, encoding="utf-8"))
    res = an.lote(ruta, salida, aj, valor, modo, zip_out, profundo)
    hechos = 0
    for r in res:
        if r.get("ok"):
            hechos += 1
            v = r["verificacion"]
            print(f"OK   {r['archivo']}: {r['matrices']} matrices a e33 = {r['valor']:g} "
                  f"· {v['bytes_distintos']} bytes · verificado {v['e33_ok']}/{v['matrices']}")
        else:
            print(f"--   {r['archivo']}: {r['estado']}")
    print(f"\n{hechos}/{len(res)} archivo(s) modificados" +
          (f" · paquete en {zip_out}" if zip_out else ""))
    if not hechos:
        sys.exit(1)


if __name__ == "__main__":
    a = sys.argv[1:]
    if not a:
        print(__doc__)
        sys.exit(0)
    c = a[0]
    if c == "info":
        cmd_info(a[1])
    elif c == "dump":
        cmd_dump(a[1], a[2] if len(a) > 2 else "dump.json")
    elif c == "diff":
        cmd_diff(a[1], a[2])
    elif c == "convert":
        cmd_convert(a[1], a[2], a[3] if len(a) > 3 else "convertido.bundle", "--index" in a)
    elif c == "set":
        cmd_set(a[1], a[2], a[3], a[4], a[5])
    elif c == "replicar":
        cmd_replicar(a[1], a[2], a[3] if len(a) > 3 else "replicado.bundle",
                     "name" if "--name" in a else "pid", "--borrar" in a)
    elif c == "bones":
        cmd_bones(a[1])
    elif c in ("antenna-dump", "antena-dump"):
        resto = [x for x in a[1:] if not x.startswith("--")]
        cmd_antena_dump(resto[0],
                        resto[1] if len(resto) > 1 else None,
                        "--profundo" in a)
    elif c == "antena":
        resto = [x for x in a[1:] if not x.startswith("--")]
        opts = [x for x in a[1:] if x.startswith("--")]
        def opt(nombre, defecto=None):
            for i, o in enumerate(a):
                if o == nombre and i + 1 < len(a):
                    return a[i + 1]
            return defecto
        cmd_antena(resto[0],
                   resto[1] if len(resto) > 1 else None,
                   float(opt("--valor", "100").replace(",", ".")),
                   opt("--modo", "uno"),
                   opt("--perfil"),
                   opt("--zip"),
                   "--profundo" in a)
    else:
        print(__doc__)
