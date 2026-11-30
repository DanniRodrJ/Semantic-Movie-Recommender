---
name: tdd-enforcer
description: Implementación test primero (rojo, verde, refactor) de una tarea de tasks.md o un ítem de FTD, con verificación de suite y lint antes de cerrar.
---

# TDD Enforcer

## Suites

- `services/recsys/`: `uv run pytest` y `uvx ruff check src tests`.
- Los tests que necesitan Postgres o Redis usan los contenedores de `services/` con datos
  temporales (Redis db 15, usuarios de prueba que se borran). Si no están levantados, se
  saltan: eso **no** cuenta como verde para cerrar.
- Servicios futuros (FastAPI, Go) agregan aquí su comando al crearse.

## Flujo

0. **Casos (capa 2)**, una vez al empezar cada bloque o FTD: el subagente
   `casos-desde-spec` lista los casos desde la spec sin ver el plan ni el código. Sus
   ambigüedades van a la usuaria antes de implementar. Los tests del bloque cubren esa
   lista.
1. **Rojo**: escribe el test del requisito (RF o ítem del FTD) y verifica que falla por la
   razón correcta.
2. **Verde**: el código mínimo para que pase.
3. **Refactor**: limpia con la suite en verde.
4. **Regresión**: corre la suite completa del servicio y el lint.
5. **Evidencia**: anota en `tasks.md` o en el FTD el comando y el resultado observado.
6. **Romper (capa 3)**, al cerrar el bloque y antes de proponer el commit: el subagente
   `rompe-tests` corre la mutación y contrasta los tests con los casos de la capa 2. Los
   tests débiles y los casos sin test se le presentan a la usuaria; ella decide cuáles se
   corrigen. El resultado se anota en la evidencia del bloque.

Los requisitos de concurrencia (constitución #3) llevan su propio test: carreras, orden,
reintentos, idempotencia.
