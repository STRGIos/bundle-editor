# Estado del proyecto (para seguir en la próxima vuelta)

- Versión: 2026-12-10 · «secciones separadas» + paredes sin comparar + hologramas
- Entrega: `bundle-studio.zip` con dos pestañas nuevas y la comparación arreglada.

## Lo nuevo de esta vuelta
- **Paredes traspasables** (pestaña propia, la primera): subes una o varias paredes y aplica
  siempre colliders a false + fuera el script IceWall. No compara ni pide original.
  Probado con la pared real `optionalab_weapon_096` (2 855 141 B): 54 → 0 colisionadores,
  2523 → 2522 objetos (se va el MonoScript IceWall), el resultado vuelve a abrir tal cual.
- **Hologramas**: cambia el shader de los materiales marcados con los códigos del usuario
  (Path ID de shaders) y opcionalmente color/alfa. Probado con `optionalab_weapon_058`
  (213 materiales): 11 materiales cambiados, 11/11 verificados al reabrir, color en 6.
- **Comparar arreglado en paredes grandes**: fallaba con «Object of type bytes is not JSON
  serializable» (campos binarios en el typetree) y después con textos UTF-16 con surrogates
  al escribir `cambios.json`. Ahora compara `optionalab_weapon_096` vs `073` (8000 cambios)
  sin caerse.
- Se separaron las secciones: Chequear ya no vive dentro de Comparar, y todas las pestañas
  están agrupadas por tarea con su bloque «Qué hace / Qué necesitas / Qué sale».

## Pendiente
- Probar en el juego un archivo hecho hacia iOS (aquí no se puede).
- Confirmar con el zip de hologramas + vídeo del usuario el proceso exacto (qué materiales
  marca, si usa color y con qué propiedad) y ajustar la sección si hace falta.
