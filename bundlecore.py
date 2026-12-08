"""Núcleo de bundles UnityFS: abrir, leer, comparar, editar y reempaquetar.

No depende de ningún juego concreto: trabaja con archivos UnityFS (`.bundle`,
`assetindexer.*`, cualquier cosa con la firma "UnityFS").
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import re
import struct

import UnityPy

UNITYCN_FLAG = 0x200


# --------------------------------------------------------------------------
# utilidades
# --------------------------------------------------------------------------
@contextlib.contextmanager
def silencio():
    """UnityPy escupe avisos por stdout cuando un archivo falla: aquí se tapan."""
    buf_out, buf_err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
        yield


# --------------------------------------------------------------------------
# cabecera UnityFS
# --------------------------------------------------------------------------
def read_header(buf: bytes):
    """Lee la cabecera UnityFS (no cifrada). Devuelve dict o None."""
    try:
        if buf[:8] != b"UnityFS\x00":
            return None
        h = {"version": int.from_bytes(buf[8:12], "big")}
        i = 12
        for k in ("unity_version", "unity_revision"):
            j = buf.index(b"\x00", i)
            h[k] = buf[i:j].decode("utf-8", "replace")
            i = j + 1
        h["size_pos"] = i
        h["size"] = int.from_bytes(buf[i:i + 8], "big", signed=True)
        i += 8
        h["blocks_info_size"] = int.from_bytes(buf[i:i + 4], "big")
        i += 4
        h["blocks_info_uncompressed"] = int.from_bytes(buf[i:i + 4], "big")
        i += 4
        h["flags_pos"] = i
        h["flags"] = int.from_bytes(buf[i:i + 4], "big")
        i += 4
        h["header_end"] = i
        return h
    except Exception:
        return None


def set_flags(buf: bytes, h: dict, flags: int) -> bytes:
    p = h["flags_pos"]
    return buf[:p] + int(flags).to_bytes(4, "big") + buf[p + 4:]


def set_size(buf: bytes, h: dict, size: int) -> bytes:
    p = h["size_pos"]
    return buf[:p] + int(size).to_bytes(8, "big", signed=True) + buf[p + 8:]


def fix_size(buf: bytes) -> bytes:
    h = read_header(buf)
    if h and h["size"] != len(buf):
        return set_size(buf, h, len(buf))
    return buf


def strip_encrypt_flag(buf: bytes) -> bytes:
    h = read_header(buf)
    if h and (h["flags"] & UNITYCN_FLAG):
        return set_flags(buf, h, h["flags"] & ~UNITYCN_FLAG)
    return buf


def crypto_sigs(buf: bytes):
    """Saca (key_sig, data_sig) del bloque que precede a la info de bloques."""
    h = read_header(buf)
    if not h or not (h["flags"] & UNITYCN_FLAG):
        return None
    p = h["header_end"] + 4          # unknown_1
    p += 0x10 + 0x10 + 1             # data + key + pad
    data_sig = buf[p:p + 0x10]
    key_sig = buf[p + 0x10:p + 0x20]
    return key_sig, data_sig


# --------------------------------------------------------------------------
# abrir
# --------------------------------------------------------------------------
class Opened:
    def __init__(self, env, info, path, name):
        self.env = env
        self.info = info
        self.path = path
        self.name = name


def open_bundle(path: str, key: str = "", name: str = "") -> Opened:
    raw = open(path, "rb").read()
    h = read_header(raw)
    if not h:
        raise ValueError("No es un UnityFS (falta la firma 'UnityFS' al principio).")
    info = {
        "unity_version": h["unity_version"], "unity_revision": h["unity_revision"],
        "format": h["version"], "flags": h["flags"], "flags_out": h["flags"],
        "size": len(raw), "fake_flag": False, "encrypted": False,
        "header_size": h["header_end"], "note": "",
        "extra_bytes": max(0, len(raw) - h["size"]) if 0 < h["size"] < len(raw) else 0,
    }

    with silencio():
        try:
            return Opened(UnityPy.load(path), info, path, name)
        except Exception:
            pass

    if h["flags"] & UNITYCN_FLAG:
        tmp = path + ".noflag"
        with open(tmp, "wb") as fh:
            fh.write(set_flags(raw, h, h["flags"] & ~UNITYCN_FLAG))
        try:
            with silencio():
                env = UnityPy.load(tmp)
            info["fake_flag"] = True
            info["flags_out"] = h["flags"] & ~UNITYCN_FLAG
            info["note"] = (f"Traía la bandera de cifrado puesta sin estarlo "
                            f"(0x{h['flags']:X} → 0x{info['flags_out']:X}).")
            return Opened(env, info, path, name)
        except Exception:
            pass
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    if key:
        try:
            with silencio():
                UnityPy.set_assetbundle_decrypt_key(key)
                env = UnityPy.load(path)
            info["encrypted"] = True
            info["note"] = "Cifrado UnityCN de verdad, abierto con la clave."
            return Opened(env, info, path, name)
        except Exception as e:
            raise ValueError("La clave no abre este archivo: " + str(e)[-180:])

    raise ValueError("Este bundle está cifrado de verdad (UnityCN) y falta la clave. "
                     "Configúrala en la pestaña Clave (o sácala del global-metadata.dat).")


def brute_force_key(meta_path: str, key_sig: bytes, data_sig: bytes):
    from UnityPy.helpers.ArchiveStorageManager import brute_force_key as bf
    with silencio():
        return bf(meta_path, key_sig, data_sig)


# --------------------------------------------------------------------------
# objetos
# --------------------------------------------------------------------------
def iter_objects(env):
    for o in env.objects:
        try:
            with silencio():
                tt = o.read_typetree()
        except Exception:
            tt = None
        yield o, tt


def obj_name(o, tt) -> str:
    if isinstance(tt, dict):
        n = tt.get("m_Name")
        if n:
            return n
    try:
        return o.peek_name() or ""
    except Exception:
        return ""


def list_objects(env):
    rows = []
    for o, tt in iter_objects(env):
        rows.append({"id": str(o.path_id), "type": o.type.name,
                     "name": obj_name(o, tt), "readable": tt is not None})
    return rows


def flat(v, p="", out=None, max_list=600):
    out = {} if out is None else out
    if isinstance(v, dict):
        for k, x in v.items():
            flat(x, f"{p}.{k}" if p else k, out, max_list)
    elif isinstance(v, (list, tuple)):
        for i, x in enumerate(v[:max_list]):
            flat(x, f"{p}[{i}]", out, max_list)
        if len(v) > max_list:
            out[p + "._len"] = len(v)
    else:
        out[p] = v
    return out


def short(v, n=200):
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    return s if len(s) <= n else s[:n] + "…"


def deep_diff(a, b, path="", out=None, limit=40000):
    out = [] if out is None else out
    if len(out) >= limit:
        return out
    if isinstance(a, dict) and isinstance(b, dict):
        for k in a:
            if k not in b:
                out.append({"path": f"{path}.{k}" if path else k, "a": short(a[k]), "b": None})
            else:
                deep_diff(a[k], b[k], f"{path}.{k}" if path else k, out, limit)
        for k in b:
            if k not in a:
                out.append({"path": f"{path}.{k}" if path else k, "a": None, "b": short(b[k])})
        return out
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        for i in range(min(len(a), len(b))):
            deep_diff(a[i], b[i], f"{path}[{i}]", out, limit)
        if len(a) != len(b):
            out.append({"path": path + "._len", "a": len(a), "b": len(b)})
        return out
    if a != b:
        out.append({"path": path, "a": short(a), "b": short(b)})
    return out


_PART = re.compile(r"[^.\[\]]+|\[\d+\]")


def get_by_path(root, path):
    cur = root
    for part in _PART.findall(path):
        if part.startswith("["):
            cur = cur[int(part[1:-1])]
        else:
            cur = cur[part]
    return cur


def set_by_path(root, path, value):
    parts = _PART.findall(path)
    cur = root
    for i, part in enumerate(parts):
        last = i == len(parts) - 1
        if part.startswith("["):
            idx = int(part[1:-1])
            if not isinstance(cur, list) or idx >= len(cur):
                raise ValueError(f"no existe {part}")
            if last:
                cur[idx] = value
                return
            cur = cur[idx]
        else:
            if not isinstance(cur, dict) or part not in cur:
                raise ValueError(f"no existe el campo {part}")
            if last:
                cur[part] = value
                return
            cur = cur[part]


def coerce(old, raw):
    if isinstance(old, bool):
        return str(raw).lower() in ("1", "true", "si", "sí", "yes")
    if isinstance(old, int) and not isinstance(old, bool):
        return int(float(raw))
    if isinstance(old, float):
        return float(raw)
    if isinstance(old, str):
        return str(raw)
    if old is None:
        return raw
    raise ValueError(f"tipo no soportado ({type(old).__name__})")


def apply_rules(env, rules, log=None):
    log = [] if log is None else log
    cache = {str(o.path_id): (o, tt) for o, tt in iter_objects(env) if tt is not None}
    ok = 0
    for r in rules:
        pid = str(r.get("pid", ""))
        path = (r.get("path") or "").strip()
        if pid not in cache:
            log.append(f"✗ Path ID {pid}: no existe en este archivo")
            continue
        o, tt = cache[pid]
        try:
            old = get_by_path(tt, path)
            new = coerce(old, r.get("value"))
            set_by_path(tt, path, new)
            with silencio():
                o.save_typetree(tt)
            cache[pid] = (o, tt)
            ok += 1
            log.append(f"✓ {pid} · {path}: {old} → {new}")
        except Exception as e:
            log.append(f"✗ {pid} · {path}: {e}")
    return ok, log


# --------------------------------------------------------------------------
# huesos (hitbox)
# --------------------------------------------------------------------------
def bone_list(env):
    out = []
    for o, tt in iter_objects(env):
        if not isinstance(tt, dict):
            continue
        md = tt.get("meshData")
        if isinstance(md, dict) and isinstance(md.get("umaBones"), list):
            bones = []
            for i, b in enumerate(md["umaBones"]):
                if not isinstance(b, dict):
                    continue
                bones.append({
                    "i": i,
                    "name": b.get("name", ""),
                    "parent": b.get("parent", 0),
                    "pos": [round(float(b.get("position", {}).get(k, 0)), 5) for k in "xyz"],
                    "rot": [round(float(b.get("rotation", {}).get(k, 0)), 5) for k in "xyzw"],
                    "scale": [round(float(b.get("scale", {}).get(k, 0)), 5) for k in "xyz"],
                })
            out.append({"pid": str(o.path_id), "name": tt.get("m_Name", ""),
                        "mesh": tt.get("meshName", ""), "bones": bones})
    return out


# --------------------------------------------------------------------------
# guardar
# --------------------------------------------------------------------------
def save_bundle(env, packer="original"):
    with silencio():
        try:
            out = env.file.save(packer=packer)
        except Exception:
            out = env.file.save()
    return fix_size(strip_encrypt_flag(out))


def force_header_from(out: bytes, target_buf: bytes):
    """Iguala la versión de Unity declarada a la del bundle de destino (si cabe igual)."""
    ho, ht = read_header(out), read_header(target_buf)
    if not ho or not ht:
        return out, ""
    if (ho["unity_version"], ho["unity_revision"]) == (ht["unity_version"], ht["unity_revision"]):
        return out, ""
    if ho["header_end"] != ht["header_end"]:
        return out, "la versión de Unity del destino no se pudo copiar (cabecera distinta)"
    body = out[12:]
    out2 = out[:12] + target_buf[12:ht["header_end"]] + body[ht["header_end"] - 12:]
    return fix_size(out2), f"versión de Unity ajustada a {ht['unity_revision']}"


def pad_to(out: bytes, size: int) -> bytes:
    if len(out) >= size:
        return out
    return fix_size(out + b"\x00" * (size - len(out)))


def copy_index_from(env_src, env_tgt, log=None):
    """Iguala el índice (listas 'Items') al del bundle de destino."""
    log = [] if log is None else log
    src = {str(o.path_id): (o, tt) for o, tt in iter_objects(env_src) if tt is not None}
    n = 0
    for o, tt in iter_objects(env_tgt):
        if not isinstance(tt, dict) or "Items" not in tt:
            continue
        pid = str(o.path_id)
        if pid not in src:
            continue
        so, _ = src[pid]
        try:
            with silencio():
                so.save_typetree(tt)
            n += 1
            log.append(f"índice igualado al destino en Path ID {pid} ({tt.get('m_Name') or 'indexer'})")
        except Exception as e:
            log.append(f"✗ no pude copiar el índice {pid}: {e}")
    return n, log
