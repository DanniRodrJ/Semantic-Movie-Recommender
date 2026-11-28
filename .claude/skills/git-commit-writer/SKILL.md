---
name: git-commit-writer
description: Propone el mensaje de commit (una línea, Conventional Commits) y los comandos para que la usuaria los ejecute. Usar al terminar un cambio. El agente nunca ejecuta el commit.
---

# Git Commit Writer

## Proceso

1. **Lee el diff**: `git status` y `git diff` de lo que cambió. No asumas el estado del
   stage.
2. **Clasifica el cambio**:
   - `feat`: nueva funcionalidad.
   - `fix`: corrección de un error.
   - `docs`: documentación (specs, decisiones, README).
   - `refactor`: cambio de código que ni corrige un error ni agrega funcionalidad.
   - `test`: agregar o modificar pruebas.
   - `chore`: mantenimiento (dependencias, configuración, andamiaje).
   - `perf`: mejora de rendimiento.
   - `style`: formato o lint, sin efecto en la lógica.
3. **Agrupa**: si los cambios tocan varias partes, sugiere commits separados, cada uno con
   su lista de archivos.
4. **Redacta el mensaje**: `<tipo>(<scope>): <descripción corta>`
   - **Una sola línea**, de 72 caracteres como máximo. Sin cuerpo ni líneas extra.
   - En inglés (D-01), en minúsculas y en imperativo.
   - **Scope**: el módulo o la parte (`worker`, `ingest`, `db`, `specs`, `decisions`, ...).

   *Ejemplos*:
    `feat(worker): send grouped alerts for dead-lettered events`
    `fix(ingest): keep per-minute rate limits per movie`
    `docs(specs): approve the taste worker plan`

## Restricción

El agente **nunca** ejecuta `git add`, `git commit` ni `git push` (`.claude/rules/git-y-secretos.md`).
Muestra la propuesta en texto, con los comandos listos para copiar, y la usuaria los
ejecuta si está de acuerdo.
