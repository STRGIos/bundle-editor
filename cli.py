#!/usr/bin/env python3
"""CLI rápido, sin navegador.

    python3 cli.py info   archivo.bundle
    python3 cli.py dump   archivo.bundle  salida.json
    python3 cli.py diff   original.bundle  mod.bundle
    python3 cli.py convert mod.bundle  original_destino.bundle  salida.bundle  [--index]
    python3 cli.py set    archivo.bundle  salida.bundle  -9165109095992080675 meshData.umaBones[8].scale.x 1.55
    python3 cli.py bones  archivo.bundle
"""
import json
import os
import sys

import bundlecore as bc

KEY = os.environ.get("UNITYCN_KEY", "").strip()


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
    A = {str(o.path_id): (o, tt) for o, tt in bc.iter_objects(oa.env) if tt}
    B = {str(o.path_id): (o, tt) for o, tt in bc.iter_objects(ob.env) if tt}
    n = 0
    for pid in sorted(set(A) & set(B)):
        o, ta = A[pid]
        tb = B[pid][1]
        nm = ta.get("m_Name") or bc.obj_name(o, ta)
        ch = bc.deep_diff(ta, tb)
        if not ch:
            continue
        print(f"\nPath ID {pid}  [{o.type.name}]  {nm}")
        for c in ch:
            n += 1
            print(f"   {c['path']}: {c['a']}  ->  {c['b']}")
    print(f"\ntotal campos distintos: {n}")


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
    elif c == "bones":
        cmd_bones(a[1])
    else:
        print(__doc__)
