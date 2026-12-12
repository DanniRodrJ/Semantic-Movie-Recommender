# AGENTS.md: Semantic Movie Recommender

## Proyecto

Recomendador de películas con búsqueda semántica e híbrida y recomendaciones
personalizadas que se actualizan con cada interacción del usuario.

**Estado actual:** reingeniería desde cero. El sistema vive en `services/`. La aplicación
original en Django está en `reference/` solo como referencia local: no se versiona ni se
modifica (D-28).

## Arquitectura objetivo (`services/`)

| Componente | Estado | Responsabilidad |
|---|---|---|
| Postgres + pgvector | Hecho | Fuente de verdad: catálogo, embeddings, interacciones, estado de gustos |
| Qdrant | Hecho | Índice vectorial derivado para búsqueda semántica |
| Redis | Hecho | Streams de eventos por usuario y copia caliente del vector de gustos |
| `recsys` ingesta (Python) | Hecho · spec 001 | TMDB → Gemini → Postgres → Qdrant, concurrente |
| `recsys` worker (Python) | Hecho · spec 002 | Eventos → Rocchio incremental → Redis |
| API de cuentas e interacciones (FastAPI) | Pendiente | Auth con JWT, publica eventos |
| Servicio de lectura (Go) | Pendiente | Búsqueda híbrida (RRF), recomendaciones, filas cacheadas |
| Frontend | Pendiente (D-09) | — |
| Pruebas de carga (k6), CI, observabilidad | Pendiente | — |

## Comandos

Desde `services/`:
- Levantar infraestructura: `docker compose up -d`
- Aplicar migraciones: `docker compose run --rm migrate` (revertir la última: `… migrate rollback`)
- Corrida semanal: `docker compose up -d scheduler` (horario en `INGEST_SCHEDULE`, cron UTC;
  por defecto domingo 03:00; `INGEST_ARGS` opcional, por ejemplo `--size 20`)
- Reconstruir el índice de búsqueda: `uv run python -m recsys.reindex` (desde `services/recsys/`;
  no acepta opciones: hasta `--help` lo ejecuta)
- Estado: `docker compose ps`

Desde `services/recsys/`:
- Tests: `uv run pytest` (los del worker necesitan Postgres y Redis levantados; si no, se saltan)
- Lint: `uvx ruff check src tests`
- Mutación: `.\scripts\mutate.ps1 -Mutate src/recsys/retry.py -Tests tests/test_retry.py`
  (mutmut en un contenedor desechable y en serie; muestra los mutantes que sobreviven.
  Necesita el stack levantado. Un sobreviviente puede ser equivalente: no cambia lo que
  hace el código)
- Ingesta: `uv run python -m recsys.ingest --size N` (**gasta cuota de Gemini: pedir permiso**)
- Worker: `uv run python -m recsys.worker [--partitions 0-3]`
- Recalcular gustos de todos: `uv run python -m recsys.worker --rebuild`

## Flujo de trabajo

1. **Clasificar** el pedido: directa, FTD o SDD (`.claude/rules/rutas-de-cambio.md`).
   Proponer la ruta y esperar la confirmación.
2. **Documentar** según la ruta:
   - FTD: skill `ftd` → `changes/NNN-<slug>.md`.
   - SDD: skill `spec-generator` → aprobación de la spec → skill `sdd-plan` → aprobación
     del plan → `tasks.md`.
3. **Implementar** con la skill `tdd-enforcer`: test primero, cada tarea verificada con su
   evidencia antes de pasar a la siguiente. Cada bloque empieza con los casos del
   subagente `casos-desde-spec` y cierra con el subagente `rompe-tests`, ambos en Sonnet
   (`.claude/agents/`).
4. **Registrar decisiones** que aparezcan en `decisions.md` como pendientes. Si bloquean,
   detenerse; si no, seguir con lo demás y presentarlas al cierre.
5. **Cerrar**: suite y lint en verde, documento actualizado (qué funcionó, qué falló, qué
   sigue), índice actualizado, y propuesta de commit con la skill `git-commit-writer`. El
   commit lo hace la usuaria.

## Convenciones

- Python 3.12+ con `uv`; `asyncio` para toda E/S; tipado en firmas públicas.
- Commits de una línea en inglés con Conventional Commits (skill `git-commit-writer`).
- Una rama por spec o FTD, que crea la usuaria; nunca trabajar directo sobre `main`.
