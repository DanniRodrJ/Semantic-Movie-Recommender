# Rutas de cambio: directa, FTD o SDD

Aplica a todo el repositorio. Antes de tocar código, clasifica el pedido y **propón la ruta
a la usuaria con su justificación**. Ella confirma o corrige. La clasificación es el punto
más delicado del proceso: ante la duda, propón la ruta mayor.

## 1. Directa: sin documento

Todas estas condiciones se cumplen:
- No cambia el comportamiento observable (respuestas, datos guardados, eventos, resultados).
- Ejemplos: typo, renombre interno, formato, comentario, test que solo agrega cobertura,
  actualización de dependencia sin cambio de API, corrección de un bug donde el
  comportamiento correcto ya está escrito en una spec.

Registro: solo el commit, de una línea (skill `git-commit-writer`).

## 2. FTD (Fast-Track Development): un documento

Cambia el comportamiento y se cumplen **todas** estas condiciones:
- Queda contenido en un solo servicio o módulo.
- No crea ni modifica un contrato público (endpoint, formato de evento, clave de Redis
  leída por otro servicio).
- No cambia el esquema de la base de datos.
- No agrega dependencias ni servicios.
- Se puede revertir con un solo `git revert`.

Registro: `changes/NNN-<slug>.md` con la skill `ftd`. Si el cambio modifica algo que una
spec describe, el documento lo indica y la spec se actualiza al cerrar.

## 3. SDD: spec, plan y tareas

Basta **una** de estas condiciones:
- Servicio o componente nuevo.
- Contrato público nuevo o modificado.
- Cambio de esquema.
- Dependencia o servicio externo nuevo.
- Afecta a más de un servicio.
- La usuaria lo pide.

Registro: `specs/NNN-<slug>/` con `spec.md`, `plan.md` y `tasks.md`. Si la spec ya existe y
está cerrada, se agrega una **enmienda** (`amendment-<slug>.md`) en vez de una spec nueva.

## Escalamiento

Si durante una ruta aparece una condición de una ruta mayor, **detente**: explica qué
condición apareció y propone cambiar de ruta. No sigas "porque ya casi está".

## Specs vigentes

Antes de tocar un módulo, identifica qué spec lo gobierna (índice en `specs/README.md`) y
léela. Los nombres, la lógica y los contratos del código deben coincidir con lo escrito.
