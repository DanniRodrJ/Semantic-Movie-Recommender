---
name: sdd-plan
description: Deriva plan.md (CÓMO) y tasks.md (tareas verificables) de una spec SDD ya aprobada. Usar solo después de la aprobación explícita de spec.md.
---

# Plan y tareas de una spec aprobada

## Precondición

`spec.md` está en estado APROBADA. Si no, detente.

## plan.md

1. **Módulos implicados**: qué servicios y archivos se crean o cambian.
2. **Modelo de datos y contratos**: esquema (con su migración), endpoints, formato de
   eventos, claves de Redis. Ejemplos concretos de petición y respuesta.
3. **Concurrencia y fallos** (constitución #3): qué corre en paralelo, con qué límites,
   qué se serializa y por qué clave, timeouts, reintentos, idempotencia, qué pasa si cae
   cada dependencia.
4. **Decisiones técnicas justificadas**: cada una con alternativas descartadas y por qué.
   Las que son de la usuaria van a `decisions.md` como pendientes, no se toman aquí.
5. **Estrategia de tests**: qué se prueba con unidades, qué contra servicios reales y
   cómo se verifica el cierre.
6. **Mapa RF → parte del plan.**

Pide aprobación del plan antes de escribir `tasks.md`.

## tasks.md

- Tareas atómicas, ordenadas por dependencia, agrupadas en bloques.
- Cada tarea: casilla, título, RF que cubre y una línea **`Hecho cuando:`** con un
  criterio técnico verificable (un comando, un test, una consulta).
- El test de una tarea se escribe antes que su código (skill `tdd-enforcer`).
- Última tarea de cada bloque: verificación del bloque.
- Tamaño: lo que se verifica de una vez. No fragmentes por fragmentar.
