# AGENTS.md: Semantic Movie Recommender

## Proyecto

Recomendador de películas con búsqueda semántica e híbrida y recomendaciones
personalizadas que se actualizan con cada interacción del usuario.

**Estado actual:** reingeniería. La aplicación original en Django (`streaming_service/`,
`docker-compose.yml` de la raíz) queda congelada como referencia y **no se modifica**. El
sistema nuevo vive en `services/` y la reemplazará por completo. Cuando eso ocurra, se
retiran `streaming_service/` y el compose de la raíz.

## Arquitectura objetivo (`services/`)

| Componente | Estado | Responsabilidad |
|---|---|---|
| Postgres + pgvector | Hecho | Fuente de verdad: catálogo, embeddings, interacciones, estado de gustos |
| Qdrant | Hecho | Índice vectorial derivado para búsqueda semántica |
| Redis | Hecho | Streams de eventos por usuario y copia caliente del vector de gustos |
| `recsys` ingesta (Python) | Hecho, sin spec | TMDB → Gemini → Postgres → Qdrant, concurrente |
| `recsys` worker (Python) | Hecho, sin spec | Eventos → Rocchio incremental → Redis |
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
- Reconstruir el índice de búsqueda: `uv run python -m recsys.reindex` (desde `services/recsys/`)
- Estado: `docker compose ps`

Desde `services/recsys/`:
- Tests: `uv run pytest` (los del worker necesitan Postgres y Redis levantados; si no, se saltan)
- Lint: `uvx ruff check src tests`
- Ingesta: `uv run python -m recsys.ingest --pages N` (**gasta cuota de Gemini: pedir permiso**)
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
   evidencia antes de pasar a la siguiente.
4. **Registrar decisiones** que aparezcan en `decisions.md` como pendientes. Si bloquean,
   detenerse; si no, seguir con lo demás y presentarlas al cierre.
5. **Cerrar**: suite y lint en verde, documento actualizado (qué funcionó, qué falló, qué
   sigue), índice actualizado, y commit solo con confirmación explícita.

## Convenciones

- Python 3.12+ con `uv`; `asyncio` para toda E/S; tipado en firmas públicas.
- Commits en inglés con Conventional Commits; el cuerpo indica la ruta y el documento.
- Una rama por spec o FTD; nunca trabajar directo sobre `main`.
