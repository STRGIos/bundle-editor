# Bundle Studio — estado

Versión: **3.3 (2026-12-11)** — antena de mano, aspectos de personaje e
hologramas por nombre (iOS).

## 3.3 (2026-12-11)

### Antenas: tres tipos de verdad
La pestaña «Avatares antena» ahora distingue y aplica los tres:

| Tipo | Archivo | Qué toca | Valor normal |
|---|---|---|---|
| **Antena grande (cuerpo)** | `assetindexer` (avatar) | matriz 0 de `meshData.bindPoses`, **fila entera** (e30..e33) | 20 |
| **Antena de mano** | `assetindexer` (avatar) | matriz 4 + hueso falso (`bone_Left_Weapon` → `bone_Spine1`, colgado del pecho, escala 3.0 ♀ / 3.5555 ♂) | 20 |
| **Aspecto de personaje** | `optionalab_avatar_…` | **todas** las `meshData.extraBindPoses` | 100 (duros: 3000) |

Lo que estaba mal antes:
- Solo se escribía `e33`. Los archivos que funcionan llevan la **fila completa**
  a 20: `(e30,e31,e32,e33) = (20,20,20,20)`. Ahora se escribe igual.
- Los aspectos de personaje guardan sus matrices en `extraBindPoses`, no en
  `bindPoses`: no se detectaban y la web decía «no es un avatar». Ya se leen.
- La antena de mano necesita, además de la matriz 4, reconvertir el hueso del
  arma. Sin eso no arrastra nada.

Comprobado contra los archivos buenos del usuario:
- `avatar original ff normal iOS` + grande 20 → **0 diferencias** con
  «antena grande cuerpo».
- El mismo original + mano 20 → **0 diferencias** con «antena mano iOS ff normal».
- `optionalab_avatar_07` + aspecto 3000 → `extraBindPoses` idénticas a las del
  pack de angxl (11 matrices).

### Hologramas en iOS
Los códigos (8393175, 6276975, -723329…) son **Path ID de shaders**, y en iOS no
tienen por qué coincidir con Android. Nuevo: si subes el `shaders.*` de **tu**
build, la app busca cada shader **por nombre** (`BRMobile/Avatar/Glass`,
`BRMobile/Avatar/Cloth`, `BRMobile/Special/PickupDiffuse`…) y escribe el Path ID
real de tu plataforma. Mismo código, sirve en las dos.

Además el holograma ahora deja el material como el archivo que funciona:
`m_CustomRenderQueue = 3001`, `m_LightmapFlags = 4`, `m_ShaderKeywords = _TINTCOLOR_ON`.

Probado: arma `optionalab_weapon_058` + `shaders.*` → 144 shaders leídos, los 9
códigos resueltos por nombre, 5 materiales cambiados y verificados al reabrir.

### Otras
- El barrido de bytes ya no mete ruido en objetos que traen `meshData` vacío.
- Los avisos distinguen «aspecto de personaje» de «esto no es un avatar».

## Qué pasó en la 3.0 y por qué pesaba menos
El rebuild del motor de antena se hizo sobre una copia antigua del proyecto y se
quedaron fuera cuatro pestañas que sí existían en la 2.x:

- **Paredes traspasables** (`paredes.py`)
- **Chequear** (`chequeo.py`)
- **Hologramas** (`holo.py`)
- **Android → iOS** (`/api/reverse`)

Además se habían perdido `_JSONSeguro` (los bundles grandes con bytes dentro
rompían `jsonify` y la petición se caía) y los manejadores de error que devuelven
JSON en vez de una página HTML.

La 3.1 las recupera todas y las deja conviviendo con lo nuevo (motor de antena
nuevo, colores, reglas desde la comparación, escáner con reparación).

## Pestañas ahora
1. Escanear · 2. Paredes traspasables · 3. Comparar · 4. Chequear · 5. Convertir ·
6. Android → iOS · 7. Huesos / hitbox · 8. Avatares antena · 9. Hologramas ·
10. Colores / efectos · 11. Editar valores · 12. Clave · 13. Guía

## Probado en esta versión (con los archivos del usuario)
- Escanear: `0x243` → bandera falsa detectada, 24 objetos.
- Chequear: reconoce «Aimbot de cabeza» en `assetindexer.YJ~2FW7…` (FF Max iOS), hueso `bone_Head`, escalas 1.556/1.5.
- Comparar: original iOS vs modificado → 26 cambios, 26 reglas.
- Aplicar reglas (Path ID) al original Android → 26 campos escritos, el archivo reabre.
- Android → iOS: mod Android + original iOS → sale `assetindexer.YJ~2FW7…`, 46.640 bytes, 24 objetos, sin bandera 0x200, firma del aimbot conservada.
- Paredes: «Solo revisar» sobre un avatar → dice que no trae `IceWall`.
- Hologramas: catálogo de shaders cargado; análisis de materiales responde.
- Colores y Avatares antena: siguen respondiendo igual que en la 3.0.
- Navegador real: las 13 pestañas abren, 0 errores de consola.

## 3.2 (2026-12-10) — pared gloo «kristina yt» rescatada

La pared `optionalab_weapon_096...` de la carpeta *gloo de kristina yt modificada*
**no estaba corrupta**: su contenido estaba entero, pero el contenedor estaba roto.

- Cabecera: dice versión 6 y compresión LZ4, pero detrás no hay índice ni bloques:
  hay un flujo **LZMA** (1.312.833 bytes) con los 2.897.592 bytes de contenido, que
  termina correctamente (`eof=True`), y después **1.542.253 bytes de ceros** hasta
  igualar el tamaño del original (2.855.141).
- Además el tamaño de diccionario que anuncia ese LZMA (32 KB) es falso.
- Por eso no la abría ningún lector: ni ExaGear ni UnityPy (`decompression failed`).

Nuevo en el motor:
- `bundlecore.desenvolver_lzma()`: detecta ese caso, descomprime el flujo probando
  tamaños de diccionario, y lo reempaqueta en un UnityFS limpio (bloques LZ4HC,
  índice sin comprimir, nombre `CAB-...` sacado del propio contenido).
- Enganchado en `open_bundle` (Escanear/Comparar/Convertir), en `reparar_bytes`
  (botón «Arreglar») y en `antena.abrir` (pestaña Avatares antena).
- El diagnóstico ya no dice «corrupto»: dice qué pasa y que se puede arreglar.
- Arreglado también `short()` (campos binarios reventaban Comparar: 500) y la
  escritura de informes con surrogates sueltos (UnicodeEncodeError).

Probado: la pared → 1.119 objetos; «Arreglar» devuelve 1.617.052 bytes que reabren
con 1.119 objetos. Regresión: los 21 bundles reales del usuario abren; comparar
iOS max (26 cambios), aplicar reglas a Android max (46.631 bytes, 24 objetos),
Antena, Paredes, Chequear, Colores, Hologramas y Convertir responden 200.

Nota: el contenido de dentro es de la época de Unity 2018.4.11 (igual que la otra
pared `073`), así que es un mod viejo; que el juego lo acepte ya depende del build.

## Pendiente / no comprobable aquí
- Que el juego acepte los archivos (eso lo confirma el usuario con cuenta secundaria).
- Que el juego acepte la pared reconstruida (cuenta secundaria del usuario).
