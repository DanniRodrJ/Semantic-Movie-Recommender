# Decisiones

Toda decisión de producto o de arquitectura vive aquí (constitución #7). El agente puede
proponer, pero solo la usuaria decide.

Estados: **PENDIENTE** (nadie decidió) · **A RATIFICAR** (el agente la aplicó sin consultar)
· **DECIDIDA** (fecha) · **POSPUESTA** (con el momento en que se retoma).

## Pendientes

Ninguna.

## Pospuestas

| ID | Decisión | Se retoma |
|---|---|---|
| D-09 | Frontend que reemplaza las plantillas de Django | Con su propia spec, cuando existan la API (003) y el servicio de lectura (004) |

## Decididas

| ID | Decisión | Fecha | Notas |
|---|---|---|---|
| D-01 | Código y README en inglés; specs, FTD y decisiones en español; commits en inglés (Conventional Commits) | 2026-11-22 | |
| D-02 | Modelo de embeddings `gemini-embedding-2` (multimodal: texto + póster) | 2026-11-22 | Ratificada. El preview fue retirado de la API |
| D-03 | Favorito y dislike son excluyentes: marcar uno quita el otro | 2026-11-22 | Ratificada. Igual que el sistema original |
| D-04 | 8 particiones de eventos (`events:0..7`), una por consumidor | 2026-11-22 | Ratificada. Cambiarla después obliga a vaciar los streams |
| D-05 | Un evento que falla 5 veces va a `events:dead`; los demás eventos del usuario siguen | 2026-11-22 | Ratificada |
| D-06 | Cuando una película recibe su vector tarde, se recalculan los usuarios que ya la habían marcado | 2026-11-22 | Ratificada |
| D-07 | Migraciones de esquema con dbmate (SQL puro, independiente del lenguaje) | 2026-11-22 | Reemplaza `postgres/init/001_schema.sql` y el `ALTER` manual de `last_event_id` |
| D-08 | Las películas elegidas en el onboarding se guardan como favoritos (+2.0) | 2026-11-22 | Corrige el bug del original que las perdía |
| D-10 | Búsqueda léxica con `pg_trgm` en Postgres, no BM25 disperso en Qdrant | 2026-11-22 | Go no puede generar vectores BM25 |
| D-11 | Pesos de Rocchio del original: favorito +2.0, visto reciente +0.5, dislike −0.5 (solo con anclas positivas), ventana de 50 películas distintas | 2026-11-22 | |
| D-12 | Metodología: rutas directa / FTD / SDD con aprobación de la usuaria | 2026-11-22 | |
| D-13 | Base de datos nueva desde cero | 2026-11-15 | La de Supabase se perdió por inactividad |
| D-14 | La ingesta corre sola una vez por semana y también a demanda | 2026-11-22 | Spec 001 |
| D-15 | El vector de una película se regenera solo si cambió su texto descriptivo o su póster | 2026-11-22 | Spec 001 |
| D-16 | El catálogo se guarda en inglés | 2026-11-22 | Spec 001 |
| D-17 | El catálogo cubre las 500 películas más populares, configurable | 2026-11-22 | Spec 001 |
| D-18 | Las películas que salen del top se quedan en el catálogo | 2026-11-22 | Spec 001 |
| D-19 | Aviso por Telegram solo si la corrida falla o se agota la cuota | 2026-11-22 | Spec 001 |
| D-20 | La ingesta semanal la lanza supercronic en un contenedor de la imagen `recsys` (domingo 03:00 UTC, configurable) | 2026-11-22 | Spec 001, plan §5 |
