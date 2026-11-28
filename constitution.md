# Constitución del proyecto: Semantic Movie Recommender

Rige para el sistema nuevo en `services/`. Cada principio dice cómo se verifica.

1. **Postgres es la fuente de verdad.** Qdrant y Redis son derivados: todo lo que guardan se
   puede reconstruir desde Postgres sin volver a llamar a APIs externas.
   Verificable: existe un comando de reconstrucción por cada derivado, con su test.

2. **Ruta antes que código.** Ningún cambio de comportamiento sin su ruta clasificada y
   aprobada (`.claude/rules/rutas-de-cambio.md`): FTD en `changes/` o spec en `specs/`.
   Verificable: cada cambio de comportamiento tiene su FTD en `changes/` o su spec en
   `specs/`.

3. **La concurrencia es un requisito, no una optimización.** Toda E/S es asíncrona y
   concurrente con límites explícitos (semáforos, timeouts, tamaño de pool). Nada de
   esperas fijas (`sleep`) para controlar ritmo. Las escrituras que dependen del orden se
   serializan por clave (por ejemplo, por usuario), no globalmente.
   Verificable: tests de concurrencia en la suite y revisión del diff.

4. **Harness First.** Ningún código de producción sin su test escrito antes (rojo, verde,
   refactor). Lint y tests al 100 % en verde antes de confirmar un cambio.
   Verificable: `uv run pytest` y `uvx ruff check` en verde; CI cuando exista.

5. **Esquema versionado.** El esquema solo cambia mediante migraciones numeradas y
   reproducibles. Nunca un `ALTER` a mano sobre una base en uso.
   Herramienta: dbmate (D-07).
   Verificable: una base nueva levantada desde cero queda igual a la de desarrollo.

6. **Secretos fuera del código y de la conversación.** Claves y contraseñas solo en `.env`
   (ignorado por git). Nunca en código, logs, commits ni respuestas del agente.
   Verificable: `git check-ignore` cubre cada `.env`; revisión del diff.

7. **Las decisiones son de la usuaria.** El agente no toma decisiones de producto ni de
   arquitectura: las registra en `decisions.md` y sigue con lo que no dependa de ellas.
   Verificable: toda decisión vigente tiene entrada en `decisions.md` con estado.

8. **Idioma (D-01).** Código, comentarios, mensajes de error de la API y README en inglés.
   Specs, FTD y decisiones en español. Commits en inglés con Conventional Commits.
   Verificable: revisión del diff.
