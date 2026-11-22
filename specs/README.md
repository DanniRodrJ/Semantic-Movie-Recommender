# Índice de specs

Cada spec vive en `specs/NNN-<slug>/`:

```
spec.md    QUÉ y POR QUÉ · requisitos en EARS (RF-1, RF-2…)       skill spec-generator
plan.md    CÓMO · contratos, esquema, concurrencia, decisiones    skill sdd-plan
tasks.md   tareas atómicas con RF y "Hecho cuando:"               skill sdd-plan
```

Los cambios a una spec cerrada van como `amendment-<slug>.md` en su carpeta. Los cambios
acotados que no necesitan spec van en `changes/` (FTD).

## Estado

| Spec | Módulo | Estado |
|---|---|---|
| 001 | Ingesta del catálogo y vectores de películas (`001-ingesta-catalogo`) | Spec y plan APROBADOS · tareas 22/24 · bloques A a G hechos · falta el cierre |
| 002 | Worker de gustos: eventos e índice de preferencias | Código hecho · **spec pendiente (spec-anchored)** |
| 003 | API de cuentas e interacciones | Pendiente |
| 004 | Servicio de lectura: búsqueda y recomendaciones | Pendiente |

## Mapa módulo → spec

| Módulo | Spec |
|---|---|
| `services/recsys/src/recsys/ingest.py`, `embeddings.py`, `vector_index.py` | 001 |
| `services/recsys/src/recsys/worker.py`, `events.py`, `rocchio.py`, `taste_store.py` | 002 |
| `services/postgres/` (esquema) | 001 y 002 · pendiente pasar a migraciones dbmate (D-07) |
