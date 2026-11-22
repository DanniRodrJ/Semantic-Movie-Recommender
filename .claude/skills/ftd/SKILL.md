---
name: ftd
description: Fast-Track Development para cambios de comportamiento acotados (un módulo, sin contrato ni esquema nuevos). Un solo documento en changes/ con intención, alcance, riesgo, checklist con evidencia y siguiente paso.
---

# FTD: cambio acotado con un solo documento

## Precondición

La usuaria confirmó la ruta FTD (`.claude/rules/rutas-de-cambio.md`).

## Proceso

1. **Numera**: siguiente libre de tres dígitos → `changes/NNN-<slug>.md`, con `ftd-template.md`.
2. **Intención y alcance**: escribe qué cambia, por qué vale la pena, qué entra y qué no.
   Si hay dudas de producto, pregúntalas antes de tocar código (una en una).
3. **Riesgo**: qué más podría romperse (llamadores, datos existentes, otros servicios) y
   cómo se va a comprobar que no se rompió. Si el riesgo toca una condición de SDD,
   **escala** y detente.
4. **Checklist**: cada ítem con la evidencia que lo demuestra (test, comando, salida).
5. **Bucle por ítem**: test primero, implementa, comprueba, corrige hasta que la evidencia
   sea real. No marques un ítem sin evidencia observada.
6. **Cierre**: qué funcionó, qué falló, qué sigue; decisiones pendientes a
   `decisions.md`; si el cambio afecta a una spec, actualiza la spec; índice
   `changes/README.md`.

## Reglas

- No hagas nada fuera del alcance escrito. Si algo más merece cambiarse, anótalo en
  "Siguiente paso".
- Un FTD que crece más allá de su alcance se escala a SDD; no se estira.
