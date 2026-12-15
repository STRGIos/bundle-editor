# Bundle Studio — estado

Versión: **4.0 (2026-12-16)** — ANGXL CREATOR: tamaño del archivo igualado al
original, modo fácil de aimbots, holo por shader dump, actualizar mods entre
temporadas y modo ExaGear.

## 4.0 (2026-12-16)

### El bug del peso (46.640 → 11.007)
`tamano.py`. Los bundles del juego declaran el tamaño real del bundle y llevan
ceros de relleno hasta igualar el del de fábrica. `tm.aplicar(out, entrada)` repone
ese relleno y **no** toca el tamaño declarado (si se declara el total, el lector
busca la tabla al final, cae en los ceros y falla). Enchufado en antena, colores,
paredes, holo, códigos, editar valores, huesos y modo fácil; `bc.pad_to` también.

### Modo fácil (`facil.py`) — pestaña nueva
`analizar()` dice en palabras qué mod es (aimbot de qué zona, antena, huesos
falsos) listando hueso + zona + escala + e33. `aplicar()` cambia escala, posición
y e33 por zona (cabeza/cuello/pecho/mano) con verificación al reabrir.

### Holo por shader dump (`dump_shader.py`) — pestaña nueva
Edita el .txt del dump del Shader sin cambiar la estructura: `_MaskColor` con alfa
0 (arma), `_DimColor` con alfa 0.55 (pared), `zTest` 97 / 4, `zWrite` 1 / 0, en
todos los passes. Respeta CRLF y el número de decimales del original: con el mismo
color el .txt sale idéntico byte a byte.

### Actualizar mod (`portar.py`) — pestaña nueva
Traslada los cambios de un mod de la temporada vieja al original de la nueva,
emparejando por nombre (no por Path ID), respeta los objetos borrados y avisa de
lo que ya no existe en la versión nueva.

### Modo ExaGear (`exagear.py`) — pestaña nueva
Quita la bandera 0x200, cuadra el tamaño declarado, recorta lo que sobra y
reempaqueta (LZ4 / LZ4HC / LZMA / sin comprimir) con verificación al reabrir.

### Nombre
Bundle Studio → **ANGXL CREATOR** (título, cabecera, degradado violeta/cian).

## 3.4 (2026-12-14) — hologramas con el shader real, Comparar con tablas
de shaders y pestaña nueva «Códigos / tras update».

## 3.4 (2026-12-14)

### Por qué los hologramas no se veían (causa real)
Los «códigos» de los tutoriales (8393175, -333333, 6276975…) son Path ID reales,
pero de shaders **genéricos**:

- `BRMobile/Special/PickupDiffuse` (el «holo arma» viejo) es **OPACO**:
  `QUEUE Geometry+200`, `RenderType Opaque`. Cambia el shader y el arma sigue
  opaca → en el juego no se nota nada.
- `BRMobile/Avatar/Glass` es el cristal del avatar (ventana de la ficha), no un holo.

El shader del efecto es **`BRMobile/ArtVFX/Hologram`** (en el build del usuario:
`-8478029966577821520`), con `_TintColor`, `_RimColor`, `_ScanColor`,
`_SourceAlpha`, `_DestAlpha`, `_Cull` y `QUEUE Transparent`. Ese sí da el aspecto.

Ahora la pestaña Hologramas trabaja con **recetas**:

| Receta | Shader | Ajustes que escribe |
|---|---|---|
| Holo real (Hologram) | BRMobile/ArtVFX/Hologram | `_TintColor/_RimColor/_ScanColor` + `_SourceAlpha=5`, `_DestAlpha=1`, `_Cull=0`, `_Scan=1`, `_Line=1`, cola 3001 |
| Holo cristal (Glass) | BRMobile/Avatar/Glass | `_MainColor`, `_GlassValue`, cola 3001 |
| Holo tela / piel / cuerpo | Avatar/Cloth, Skin, DefaultAvatar | `_MainColor`, cola 3001 |
| Pared transparente | UI/Glass | `_DimColor`, cola 3000 |
| Arma pickup (NO es holo) | Special/PickupDiffuse | se queda para compatibilidad, avisado como opaco |

Solo se escriben las propiedades que el shader declara (se leen de su
`m_ParsedForm.m_PropInfo`), así que no se le mete basura de otro shader.

### El otro fallo: subir el `shaders.*` como si fuera el arma
En la captura del usuario el `shaders.*` estaba en la casilla del «Bundle». La web
lo analizaba (14 materiales, 159 objetos) y no hacía nada útil. Ahora
`es_tabla_shaders()` lo detecta (≥20 Shader y pocos materiales) y responde con un
mensaje que dice qué subir dónde.

### Comparar: JSON de 394 MB → tabla de 20 KB
Comparar dos `shaders.*` generaba **394.820.625 bytes** de JSON (cada shader lleva
su programa compilado y se comparaba campo por campo). En el móvil eso es
«Unexpected end of JSON input» / la página muere. Ahora:

- `SIN_DIFF_INTERNO = {Shader, TextAsset, AudioClip, Mesh}`: de esos solo se apunta
  que el contenido cambió, no campo por campo.
- Tope de 4000 cambios (`truncado`), con aviso en el resumen.
- Si los dos archivos son tablas de shaders, se devuelve la **lista**
  nombre → Path ID original → Path ID modificado → estado (.txt y .json).

### Pestaña nueva: «Códigos / tras update»
Para cuando el juego se actualiza (lo que pedía el usuario en leer2.txt):

1. Sube el `shaders.*` viejo y el nuevo (los dos del juego original).
2. `codigos.mapa()` → tabla por **nombre** con Path ID viejo, nuevo y estado
   (igual / cambia / ya no existe / nuevo).
3. Opcional: sube el mod y `codigos.reescribir()` cambia sus materiales a los
   Path ID nuevos. Avisa de los materiales cuyo shader ya no existe.

### Android → iOS con `shaders.*`
Se rechaza con explicación: los shaders van compilados por plataforma, no se
trasladan. Lo que se traslada es arma/ropa/pared; los Path ID se re-apuntan por
nombre en la pestaña nueva.

### Probado con los archivos del usuario (2026-12-14)
- `shaders.*` iOS (147 shaders) vs `shaders.*` Android modificado (141, con 447.432
  bytes de más): Comparar → 20 KB de respuesta, 9 shaders distintos, sin error.
- `optionalab_weapon_058` (iOS) + su `shaders.*`: 213 materiales, cada uno con su
  shader resuelto por nombre y columna «Dónde se ve» (`ST_Grenade`, `Model`…).
  0 materiales apuntando a shaders inexistentes.
- Receta «Holo real» sobre 2 materiales: sale de 2.267.885 bytes, reabre, 2/2 con
  `-8478029966577821520`, `_TintColor/_RimColor/_ScanColor` = cian, `_SourceAlpha=5`,
  `_DestAlpha=1`, `_Cull=0`, cola 3001.
- `codigos.map` iOS→Android: 150 filas, 140 iguales, 1 cambia, 6 desaparecen, 3 nuevos.
- `codigos.apply` sobre el arma: 0 cambios (los Path ID coinciden) y aviso de los
  materiales que usan shaders que en esa tabla nueva no están.
- Navegador real (Chromium 420x900): 14 pestañas abren, 0 errores de consola; flujo
  completo de Hologramas por la UI (subir, analizar, filtrar, marcar, aplicar) OK.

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
