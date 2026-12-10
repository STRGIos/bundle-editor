# Estado del proyecto (para seguir en la próxima vuelta)

- Versión: 2026-12-10 · «Android → iOS» (traslado al revés)
- Última entrega: `bundle-studio.zip` con la pestaña nueva `Android → iOS` (/api/reverse).
- Probado con archivos reales del usuario:
  - Android (body+antena) → original de iOS: 16 campos, 24 objetos, 46095 B, abre tal cual.
  - iOS → original Android limpio: 16 campos, 46095 B, abre tal cual.
  - FF Max Android → iOS: 16 campos, 46095 B, abre tal cual.
  - Pared gloo (2,8 MB) como mod: 2,4 s, sin errores.
- Comprobaciones que hace la pestaña: abre sin reparar, firma del mod (e33 + huesos escalados),
  0 objetos perdidos, tamaño igualado, cabecera cuadrada.
- Descartado a propósito: cambiar los archivos de sitio cuando vienen al revés (daría la vuelta
  al resultado). Ahora solo avisa de la dirección y de qué archivo va a salir.
- Pendiente si el usuario lo pide: probar en el juego un archivo hecho hacia iOS (aquí no se puede),
  y el traslado de paredes/otros bundles con un original de iOS limpio de verdad.
