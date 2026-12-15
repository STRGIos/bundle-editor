"""Tamaño del archivo: que el mod pese lo mismo que el original.

Por qué existe esto
-------------------
Muchos assetindexer / shaders / optionalab del juego vienen con relleno de ceros
al final (para que el archivo pese exactamente lo mismo que el de fábrica).
Cuando la web reescribe el bundle, UnityPy guarda solo los datos reales y el
archivo baja de golpe (46.640 → 11.007 bytes en el caso reportado).

En el juego eso se nota: el bundle se lee con el tamaño de la tabla de recursos
y un archivo más corto de lo esperado se descarta sin decir nada.

Solución: si la entrada traía relleno de ceros al final, la salida se rellena
igual hasta el mismo número de bytes. El contenido no cambia, solo el relleno.
"""
from __future__ import annotations

import bundlecore as bc


def relleno_final(raw: bytes, minimo: int = 64) -> int:
    """Cuántos bytes de ceros hay al final (0 si no hay relleno de verdad)."""
    n = 0
    for b in reversed(raw):
        if b:
            break
        n += 1
    return n if n >= minimo else 0


def igualar(out: bytes, entrada: bytes) -> tuple[bytes, str]:
    """Deja `out` con el mismo tamaño que `entrada` si la entrada traía relleno.

    Devuelve (bytes, nota). La nota va vacía si no hubo que hacer nada.
    """
    if not entrada or not out:
        return out, ""
    cola = relleno_final(entrada)
    if not cola:
        return out, ""
    if len(out) == len(entrada):
        return out, ""
    if len(out) > len(entrada):
        return out, ("el resultado pesa %d bytes más que el original (%d → %d): no se puede "
                     "igualar sin recortar contenido" % (len(out) - len(entrada), len(entrada),
                                                         len(out)))
    # OJO: el tamaño declarado en la cabecera NO se toca. El archivo original hace
    # justo eso: declara lo que ocupa el bundle de verdad (20172) y luego lleva
    # ceros hasta igualar el tamaño del de fábrica (46640). Si se declarara el
    # total, el lector buscaría la tabla al final y caería en los ceros.
    h = bc.read_header(out)
    declarado = len(out)
    relleno = b"\x00" * (len(entrada) - len(out))
    total = out + relleno
    if h:
        total = bc.set_size(total, h, declarado)
    return total, ("mismo tamaño que el original: %d bytes (se repuso el relleno de ceros "
                   "que traía el archivo; la cabecera sigue declarando %d, como el original)"
                   % (len(total), declarado))


def aplicar(out: bytes, entrada: bytes, activo: bool = True) -> tuple[bytes, str]:
    """Igual que `igualar`, pero respetando la casilla del usuario."""
    if not activo:
        return out, "tamaño no igualado (lo desmarcaste)"
    return igualar(out, entrada)


def ficha(raw: bytes) -> dict:
    """Datos para la interfaz: tamaño real, relleno y tamaño sin relleno."""
    cola = relleno_final(raw)
    return {"bytes": len(raw), "relleno": cola, "util": len(raw) - cola,
            "tiene_relleno": bool(cola)}
