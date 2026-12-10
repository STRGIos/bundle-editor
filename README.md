# Bundle Studio

Editor web (y CLI) para bundles **UnityFS**: `assetindexer.*`, `.bundle`, cualquier archivo
que empiece con la firma `UnityFS`.

No hace falta saber programar: subes el archivo, la web te dice qué es, qué cambia,
y te devuelve el bundle listo para poner en el juego.

---

## Qué resuelve

| Problema típico | Qué hace la web |
|---|---|
| "Convertí el mod y en el juego no pasa nada" | Detecta y quita la **bandera de cifrado UnityCN (0x200)** que casi todos los repacks dejan puesta. Con esa bandera el juego intenta descifrar un archivo que no está cifrado y lo descarta en silencio. |
| "¿Está roto el archivo?" | **Escáner**: dice versión de Unity, formato, flags, si el cifrado es de verdad o solo la bandera, cuántos objetos tiene, si sobran bytes al final y te deja **descargar el archivo ya arreglado**. |
| "No sé qué cambia este mod" | **Comparar**: diff campo por campo, con Path ID + ruta + valor antes/después, y lista de **objetos borrados/añadidos**. Descarga `.txt`, `.json` y `reglas.json` listo para aplicar. |
| "Quiero el mod en otro build, pero sin arrastrar nada más" | **Aplicar a otro bundle**: copia solo los campos que cambian del mod al original de destino (por Path ID o por nombre). El resto del destino (texturas, materiales, recetas) se queda como estaba. |
| "No quiero escribir las reglas a mano cada vez" | **Editar valores** arranca ya con las reglas de la última comparación: tabla editable (cambias un número, desmarcas lo que no quieras, filtras por `head`/`scale`…) y un botón para aplicarlas a uno o **varios** archivos. Se guardan en el navegador, así que siguen ahí al volver. |
| "El mod es de iOS y lo quiero en Android" | **Convertir**: usa el original de tu build como molde (nombre, versión de Unity, índice, tamaño) y devuelve el bundle adaptado. |
| "El mod es de Android y lo quiero en iPhone" | **Android → iOS**: la misma idea al revés, con lo propio de iOS (bandera de cifrado, contenedor desplazado) y comprobando que la antena y los huesos sobreviven al viaje. |
| "Quiero tocar la hitbox" | **Huesos**: lista los huesos (`meshData.umaBones`) con posición/rotación/escala editables y descarga el bundle ya parcheado. |
| "Este bundle no abre" | **Clave**: si el cifrado es real, se le puede poner la clave de 16 caracteres o buscarla dentro del `global-metadata.dat` del juego. |
| "Quiero el efecto antena en el avatar" | **Avatares antena**: pone `e33 = 100` en las matrices de `meshData.bindPoses` (Matrix4x4f). Analiza antes, aplica a uno o a **muchos** archivos a la vez, y deja reglas por nombre de archivo (`*keli*` → 60) guardadas en el navegador. Explicación técnica completa en `EXPLICACION-ANTENA.txt`. |
| "¿De qué build es este archivo y qué le hicieron?" | **Chequear**: dice el build por el nombre del `assetindexer`, qué mod lleva dentro (antena, aimbot, antena de mano, pared gloo o limpio), el valor de `e33` / la escala del hueso, y el riesgo. Con el original de tu build al lado dice si el traslado va directo (Path ID) o por nombre. |
| "Quiero la pared gloo traspasable sin comparar nada" | **Paredes traspasables** (pestaña propia): subes la pared (`optionalab_weapon_…`) y aplica siempre las dos reglas — **todos los colisionadores a false** y **fuera el script `IceWall`**. No hay que subir el original ni comparar: una pared grande ya no da error. Acepta varias de golpe y devuelve cada archivo con su nombre. |
| "Quiero hologramas en el arma / la ropa / la pared" | **Hologramas**: cambia el **shader** de los materiales que marques usando los códigos (`8393175`, `3504935`, …) y, si quieres, les pone color y transparencia. Los códigos son Path ID de shaders del bundle `shaders.*`. |
| "No sé si esta pared gloo está tocada" | **Chequear**: cuenta colisionadores encendidos y si lleva el parche `IceWall` dentro (te lo dice sin tocar nada). |

---

## Hologramas: de dónde salen los códigos

Los «códigos» de holograma (8393175, 3504935, -723329…) son **Path ID de shaders**
del bundle `shaders.*` del juego. En el bundle del arma/ropa/pared el material
apunta a ese shader con `m_FileID = 1` (archivo externo), así que para poner el
holograma **solo se cambia el `m_PathID` del material**: no hay que copiar nada
dentro del bundle.

Confirmados sobre el `shaders.*` que pasó el usuario:

| Código | Shader | Para |
|---|---|---|
| 8393175 | `BRMobile/Avatar/Glass` | holo cristal (ropa y armas) |
| 6276975 | `BRMobile/Avatar/Cloth` | holo tela |
| 6298710 | `BRMobile/Avatar/CutScene/Cloth_Clip_CutScene` | holo tela en cinemáticas |
| -723329 | `BRMobile/Avatar/Skin` | holo piel / cuerpo |
| -675285 | `BRMobile/Avatar/DefaultAvatar` | holo cuerpo (default) |
| -333333 | `BRMobile/Special/PickupDiffuse` | holo arma A |
| 3504935 | `BRMobile/Special/PickupDiffuse` | holo arma B |
| -5267951441417683021 | `UI/Glass` | pared transparente A |
| 893500320385684910 | `UI/Glass` | pared transparente B |

Los códigos se aceptan **recortados** (8393175) o completos
(839317541599106419): se comparan por el principio del Path ID. Si pegas un
código que no está en la lista (por ejemplo `220193`, de otro build), la web lo
usa igual: solo tiene que existir ese shader en el `shaders.*` de tu juego.

El color es opcional y se aplica a la propiedad que elijas (`_Color`,
`_TintColor`, `_Color_Tex`, `_EmissionColor`…). Si el material no tiene esa
propiedad, no se toca y la web te lo dice al final.

---

## Arrancar en local

```bash
python3 -m venv venv
. venv/bin/activate           # Windows: venv\Scripts\activate
pip install -r requirements.txt
python app.py                 # abre http://127.0.0.1:5000
```

En Termux / ExaGear es lo mismo (Termux: `pkg install python`, luego los mismos pasos).
Si no tienes navegador a mano, usa el CLI:

```bash
python3 cli.py info    archivo.bundle
python3 cli.py diff    original.bundle mod.bundle
python3 cli.py replicar original_destino.bundle cambios.json salida.bundle [--name] [--borrar]
python3 cli.py convert mod.bundle original_destino.bundle salida.bundle --index
python3 cli.py bones   archivo.bundle
python3 cli.py set     archivo.bundle salida.bundle -9165109095992080675 "meshData.umaBones[8].scale.x" 1.55
python3 cli.py antena  carpeta_avatares/ salida/ --valor 100 --modo uno [--perfil reglas.json] [--zip antena.zip]
```

---

## Desplegar gratis en Render (igual que antes)

1. Sube esta carpeta a un repositorio de GitHub (o usa "Deploy from a folder").
2. Render → **New → Web Service** → conecta el repo.
3. Build command: `pip install -r requirements.txt`
4. Start command:
   `gunicorn app:app --bind 0.0.0.0:$PORT --timeout 300 --workers 1`
5. Variables de entorno (opcional):

| Variable | Para qué |
|---|---|
| `ACCESS_KEYS` | contraseñas separadas por coma. Si la pones, la web pide clave al entrar. Vacío = abierta. |
| `SECRET_KEY` | opcional. Semilla de la cookie de sesión. Si no la pones, se deriva de `ACCESS_KEYS`. |
| `UNITYCN_KEY` | clave de 16 caracteres para bundles cifrados de verdad. |
| `MAX_MB` | tamaño máximo de subida en MB (por defecto 300). |

Con `render.yaml` incluido puedes desplegar directamente como Blueprint.

### Poner la clave de acceso (candado)

1. Render → tu servicio `bundle-studio` → pestaña **Environment**.
2. **Add Environment Variable** → Key: `ACCESS_KEYS` · Value: tu clave (sin espacios).
   - Varias claves: sepáralas con coma, `miaclave,otraclave`.
   - Solo letras, números y guiones. Largo recomendado: 12+ caracteres.
3. **Save Changes** → Render redespliega solo (1–2 min).
4. Al terminar, entra a la URL: te saldrá la pantalla **Acceso privado**. Escribes la clave y entras.
   La sesión queda guardada 30 días en ese navegador. Arriba a la derecha tienes **Salir 🔒**.

- Para cambiarla: editas el valor de `ACCESS_KEYS` y guardas. Los navegadores con la clave vieja
  guardada tendrán que volver a entrar (la cookie deja de valer automáticamente).
- Para quitar el candado: borras la variable `ACCESS_KEYS` o la dejas vacía.
- `cli.py` y `curl` siguen funcionando con la cabecera `X-Key: tuclave`.

> Plan gratis = 512 MB de RAM. Sirve de sobra para bundles de avatares (decenas de KB).
> Para bundles enormes (texturas/shaders de cientos de MB) hace falta más RAM: sube de plan
> o usa el CLI en tu PC.

---

## Cómo se usa (orden correcto)

1. **Escanear** el archivo que vas a tocar. Mira tres cosas: objetos > 0, versión de Unity,
   y si dice "bandera de cifrado puesta sin estarlo". Si sale el botón de arreglar, úsalo:
   quita la bandera falsa y recorta los bytes que sobran.
2. **Comparar** original vs mod → descarga el `.txt`. Ahí está la receta exacta.
   Al terminar, las reglas quedan cargadas en **Editar valores**.
3. Elige una de las tres formas:
   - **Editar valores** (la más rápida): revisas la tabla, retocas los valores que quieras,
     desmarcas lo que no, subes tu archivo limpio (o varios) y pulsas aplicar.
   - **Convertir**: reempaqueta el mod entero usando el original de tu build como molde.
   - **Android → iOS**: lo mismo pero hacia iPhone, con el original de iOS como molde y
     comprobando que la antena y los huesos llegan intactos.
   - **Aplicar a otro bundle** (dentro de Comparar): copia solo los cambios al original de destino.
4. **Verificar**: vuelve a Escanear el archivo descargado. Tiene que abrir y tener objetos.
5. Reemplaza en la carpeta del juego (guardando copia del original).

Regla de oro: **el nombre del archivo manda**. Si el bundle no se llama exactamente como el
que espera tu build (`assetindexer.XXXXXXXX~3D`), el juego no lo carga y "no pasa nada".

---

## Novedades de esta versión (2026-12-10)

### «Chequear» (dentro de la pestaña Comparar)

Sube un archivo y te dice, sin tocar nada:

- **De qué build es**: FF Max Android, FF Normal (Play Store) Android, FF Max iOS o
  FF Normal iOS. Se reconoce por el hash del nombre del `assetindexer` (ese nombre no se puede
  adivinar: lo calcula el build) y, si no lo conoce, por lo que trae dentro.
- **Qué mod lleva**: antena (`bindPoses.e33`), aimbot (hueso `bone_Head` duplicado y escalado),
  antena de mano/cuerpo (`bone_Spine` gigante), pared gloo (colisionadores + parche IceWall)
  o limpio.
- **Riesgo**: valora lo que más se nota en el juego. `e33 = 20–100` es lo normal; las antenas
  antiguas traían **3000**, y eso es lo primero que canta.
- **Traslado**: si le pones el original de tu build, dice si los Path ID coinciden
  (los cuatro assetindexer de Free Fire los comparten al 100 %: se pasa directo) o si hay que
  ir por nombre.

### Paredes gloo (`optionalab_weapon_…`)

- Detecta si está tocada o no: colisionadores encendidos/apagados y si lleva el parche dentro.
- El parche que se quita es el **MonoScript «IceWall», Path ID `5532336164867722471`**
  (File ID 0) — el mismo que quitas tú en AssetStudio para que la pared deje de chocar.
  Se busca primero por Path ID y, si el build cambia, por nombre.
- Botón para aplicar las reglas de siempre de una vez: **todos los colisionadores en false** y
  **fuera el parche IceWall**. El archivo sale con su mismo nombre y se vuelve a abrir para
  comprobar que quedó bien.
- Al quitar ese script, los 31 `MonoBehaviour` que lo usaban se quedan sin él: **eso es
  justamente lo que hace la pared traspasable**. No se borra nada más.
- Los otros dos scripts que aparecen dentro (`LevelIceWallExport`, `LevelIceWall`) **no** hacen
  falta para atravesarla: hay una casilla aparte si además los quieres fuera.

Ejemplo real medido sobre tu `optionalab_weapon_096` (2523 objetos): 54 colisionadores a
`false`, 1 objeto borrado (`IceWall`, `5532336164867722471`) → 2522 objetos, 0 colisionadores
encendidos, y el archivo descargado **vuelve a abrir tal cual** (sin reparar nada).

### «Android → iOS» (el traslado al revés)

Pestaña nueva, pensada para el camino de vuelta. Es el mismo trabajo que «Convertir», pero con las
cosas que solo pasan al ir hacia iPhone, y con comprobaciones de más:

- **Molde = el original de iOS de tu build**: de ahí salen el nombre (`assetindexer.…~3D`), la
  versión de Unity y el índice (`Items`). El contenido (antena, huesos, recetas) se copia del mod
  de Android sin tocar nada más.
- **Bandera de cifrado (0x200)**: muchos originales de iOS la traen puesta sin que el contenido esté
  cifrado. La salida sale **sin** esa bandera, porque con ella el juego intenta descifrar un archivo
  en claro, falla y lo descarta sin avisar. Si el original estuviera cifrado **de verdad**, la
  pestaña no entrega nada y lo dice (aquí no se puede volver a cifrar la salida).
- **Contenedor desplazado**: si el original de iOS venía con los datos 1 byte corridos (y por eso
  «abría vacío»), no se copia su cabecera tal cual —se arrastraría el fallo—; se usa su contenido y
  la cabecera buena.
- **Comprobación de la firma del mod**: antes de escribir se guarda la huella del mod (valor de
  `e33`, cuántas matrices lo llevan y qué huesos van escalados/renombrados) y se vuelve a medir en el
  resultado. Si algo no cuadra, sale en rojo en el informe **en vez de darte un archivo roto**.
- **Se abre tal cual, sin reparar**: el resultado se reabre como lo haría el juego. Si la primera
  salida necesitara reparación, se rehace y, si aun así no abre, no se entrega.
- **Casilla de la bandera (mejor sin marcar)**: si tu build de iPhone se empeña en no cargar el
  archivo, hay una casilla para devolverle la bandera `0x200` que traía el original. Si al marcarla
  el archivo deja de abrirse tal cual, la web te lo dice: eso significa que el juego tampoco lo va a
  leer y conviene dejarla sin marcar.
- **Avisos de dirección**: si pones los archivos al revés (mod de iOS + original de Android) no los
  cambia de sitio por su cuenta (eso daría la vuelta al resultado): te dice qué dirección está
  usando y qué archivo vas a obtener.

Comprobado con tus archivos: el mod «Body + antena» de Android pasado al original de iOS aplica
**16 campos** (los `e30…e33` de `bindPoses[4]` a `10` y los huesos a `bone_Head` con escala 1.556
/ 1.5), **0 objetos perdidos**, tamaño igual al original de iOS, cabecera cuadrada, **abre tal cual**
y con la firma del mod intacta. El camino contrario (iOS → Android) da el mismo resultado por la
misma pestaña.

### Traslado comprobado: «Body + antena» (FF Normal iOS) → Android

Prueba hecha de punta a punta con un avatar real (`assetindexer.U6Zffc4…`, FF Normal iOS) y
sus dos originales Android. El mod solo toca **2 objetos** y **34 campos**:

- `meshData.bindPoses[4]`: `e30`, `e31`, `e32`, `e33` pasan de `0/0/0/1` a **`10`** (antena).
- `meshData.umaBones[8]` (masculino) y `[6]` (femenino): el hueco `bone_Left_Weapon` pasa a
  llamarse **`bone_Head`** y se escala a **1.556** (hombre) y **1.5** (mujer) — el «body».
- `slotGroup` del objeto.

Resultado con «Aplicar a otro bundle» (modo pid): **FF Normal Android 46096 bytes** y
**FF Max Android 46640 bytes**, exactamente el tamaño del original de destino, **0 objetos
perdidos**, y los dos archivos **abren tal cual, sin reparar** (cabecera = tamaño real).
Con la pestaña **Convertir** (índice igualado al destino) sale el mismo contenido: también
34 campos, 0 borrados, mismo tamaño.

Los dos caminos coinciden, así que da igual cuál uses: si el archivo trae los datos
desplazados, los dos lo dejan limpio antes de escribir.

### Antena en modo seguro

La pestaña «Avatares antena» tiene ahora dos métodos:

- **Seguro** (por defecto): abre el avatar y cambia solo las matrices reales de
  `meshData.bindPoses` (46 del cuerpo masculino + 40 del femenino en un `assetindexer`).
  Nada de barrido, ni colisionadores, ni animaciones.
- **Barrido**: el de antes, busca matrices por todo el archivo. Cambia mucho más contenido.

Si pones un valor por encima de 100, el registro te avisa.

### Arreglos

- **El fallo gordo del guardado** (por esto el juego no abría algunos archivos): al guardar con
  el empaquetado «original», UnityPy reutiliza los bloques del archivo de entrada. Si ese archivo
  venía con los datos desplazados (como tu pared gloo), el resultado **se guardaba ilegible**:
  mi herramienta lo abría porque lo reparaba al leer, pero el juego no repara nada y lo
  rechazaba. Ahora, después de guardar, **se vuelve a abrir el resultado tal cual, sin reparar**;
  si no abre, se reempaqueta limpio (LZ4) y se comprueba otra vez. Si ninguna variante abre, no
  se entrega.
- **Se acabó el `SyntaxError: Unexpected token '<'`**: cualquier fallo del servidor ahora
  devuelve un mensaje en condiciones en vez de una página HTML que el navegador no sabía leer.
- **Comparar aguanta archivos grandes**: la lista de cambios se corta a 8000 campos y avisa
  cuando pasa, en vez de quedarse sin memoria con una pared de 2500 objetos.
- Los archivos de iOS que salían «vacíos por dentro»: se reintenta reconstruyendo el contenedor
  cuando los datos vienen desplazados, y el mensaje ya no los llama inútiles.

## Novedades de la versión anterior

- **Pestaña «Avatares antena»**: `e33 = 1 → 100` en las matrices de `meshData.bindPoses`
  (Matrix4x4f). Analiza uno o varios avatares, dice cuántas matrices trae cada uno y si ya está
  hecho, y devuelve el bundle con **el mismo nombre**. También hay `antena.py` y el comando
  `cli.py antena` para procesar una carpeta entera.
- **Reglas por archivo**: patrón de nombre → valor (ej. `*keli*` → 60). Se guardan en el navegador,
  se aplican solas al subir varios archivos y en el CLI con `--perfil reglas.json`.
- **Verificación después de escribir**: cada archivo que sale se vuelve a abrir y se comprueba que
  tenga los mismos objetos y todas las matrices con el valor puesto (el informe lo dice).
- Vale también para archivos reempaquetados con la tabla de bloques **al final** o con **LZMA**
  (el tamaño declarado en la cabecera manda, así que el relleno de otros programas no molesta).
- Arreglado un HTML roto en la pestaña «Clave» (el texto se salía del párrafo).

- **Las reglas de la comparación llegan solas a "Editar valores"**: tabla con Path ID, objeto,
  campo, valor anterior y valor nuevo editable. Filtras (`head`, `scale`, `m_Name`…), marcas o
  desmarcas reglas y aplicas.
- Se pueden aplicar a **varios bundles a la vez** con las mismas reglas.
- Se guardan en el navegador (localStorage), así que al recargar o volver otro día siguen ahí.
- También se puede cargar un `reglas.json` guardado antes.

---

## Notas técnicas

- La bandera `0x200` en `flags` = `UsesAssetBundleEncryption` (UnityCN, builds de Unity China).
  En muchísimos repacks está puesta sin que el contenido esté cifrado. Quitarla son 4 bytes de
  la cabecera y no toca el contenido.
- El nombre de archivo `assetindexer.XXXX~3D` es base64 con `~` en lugar de `%`
  (`~3D` = `=`, `~2F` = `/`) de un hash de 20 bytes que calcula el build. No se puede "adivinar":
  por eso la conversión usa el original de destino como molde y copia su nombre.
- El contenido del avatar (mallas, huesos, recetas) es igual en iOS y Android en la misma
  versión; lo que cambia es el índice (`Items`) que registra el bundle.
- Si el bundle de entrada venía cifrado de verdad (UnityCN) y tienes la clave puesta, la salida
  se vuelve a cifrar igual; si no venía cifrado, sale en claro. Se respetan siempre los flags del
  original salvo la compresión, que se deja como estaba.

## Estructura

```
app.py                 web (Flask) + interfaz (incluye «Android → iOS»)
bundlecore.py          abrir / leer / comparar / editar / reempaquetar
chequeo.py             identificar build, tipo de mod, riesgo, compatibilidad y
                       reglas de pared gloo (colliders + parche IceWall)
paredes.py             paredes traspasables de una pasada (sin comparar)
holo.py                catálogo de shaders de holograma y cambio de shader/color
antena.py              motor del efecto antena (leer/escribir UnityFS, detectar
                       bindPoses y cambiar e33, reglas por archivo y lote)
cli.py                 misma cosa sin navegador
gen_reporte.py         genera el informe de una carpeta de bundles
EXPLICACION-ANTENA.txt la explicación técnica del método, paso a paso
requirements.txt
render.yaml
```

## Cambios de esta versión (2026-12-09)

- **Lector blindado**: aguanta bloques con el tamaño mal declarado (`Decompression failed.
  Error code: 28712` / `insufficient space`), tabla al final con relleno detrás, bytes de más
  o basura delante del `UnityFS`, y tamaño declarado mentiroso. En vez de una interpretación
  prueba varias y se queda con la que descomprime y cuadra con el índice.
- **Clave UnityCN conectada a antena**: antes la clave de la pestaña «Clave» solo llegaba a las
  demás pestañas; «Avatares antena» decía «no pude descomprimir» aunque tuvieras la clave. Ahora
  se pasa al motor en escanear, dump y aplicar, y al guardar se re-cifra si el original venía así.
- **Dump descargable por archivo**: botón por fila y «Descargar dump (.txt / .zip)» con cabecera,
  bloques, rutas internas, Path ID de cada objeto, offsets de cada matriz y las reglas aplicadas.
- **Reglas por archivo con precedencia buena**: gana la regla más específica, no la última de la
  lista (un `*` general ya no pisa a `*keli*`).
- **Escaneo profundo seguro**: si el archivo ya se detecta bien, el barrido no se aplica (en Kelly
  añadía 25 matrices que no son bindPoses). Solo entra cuando no hay detección normal, que es el
  caso de los assetindexers raros. El análisis avisa de cuántas «de más» hay sin tocarlas.
- **ZIP sin nombres repetidos**: dos archivos con el mismo nombre entran como `nombre (2)`.

## Aviso

Herramienta de edición de archivos. Úsala con tus propios archivos, con cuenta secundaria y
guardando copia del original. Nada de esto está pensado para servidores en línea ni para
afectar a otras personas.
