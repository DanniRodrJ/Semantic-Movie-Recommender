# Plan: Spec 001, ingesta del catálogo y vectores de películas

Estado: APROBADO (2026-11-22) · deriva de `spec.md` (APROBADA 2026-11-22)

## 1. Naturaleza del plan

La mayor parte de la spec ya está implementada (ver "Estado de implementación" en
`spec.md`). Este plan cubre tres cosas:

1. Pasar el esquema a migraciones dbmate (D-07) sin perder la base de desarrollo.
2. Implementar lo que falta: corrida semanal, exclusión entre corridas, huella del vector,
   reconstrucción del índice, conteos del registro y avisos.
3. Agregar los tests que faltan a lo ya implementado, para cerrar la trazabilidad.

## 2. Módulos implicados

| Ruta | Cambio |
|---|---|
| `services/postgres/migrations/` | **Nuevo.** Migraciones dbmate |
| `services/postgres/init/` | **Se elimina** al pasar a migraciones |
| `services/docker-compose.yml` | Servicio `migrate` (dbmate, una sola ejecución); servicio programador (D-20) |
| `services/recsys/Dockerfile` | **Nuevo.** Imagen del paquete `recsys`, necesaria para la corrida programada |
| `src/recsys/ingest.py` | Selección por cantidad, huella, películas sin vector del catálogo, exclusión entre corridas, conteos, aviso |
| `src/recsys/fingerprint.py` | **Nuevo.** Huella de lo que se embebe |
| `src/recsys/run_lock.py` | **Nuevo.** Exclusión entre corridas (ingesta y reconstrucción) |
| `src/recsys/reindex.py` | **Nuevo.** Reconstrucción del índice con cambio atómico de alias |
| `src/recsys/vector_index.py` | Trabajar sobre un alias en vez de una colección fija |
| `src/recsys/alerts.py` | **Nuevo.** Aviso por Telegram con el token fuera de cualquier log |
| `src/recsys/config.py` | `catalog_size`, `telegram_bot_token`, `telegram_chat_id` |

## 3. Modelo de datos y contratos

### 3.1 Migraciones (D-07)

- `20261122000001_baseline.sql`: el contenido actual de `init/001_schema.sql` más la
  columna `user_taste_state.last_event_id`. Como todas las sentencias usan
  `IF NOT EXISTS`, la misma migración sirve para una base nueva y para la base de
  desarrollo actual (que ya tiene esas tablas): dbmate la ejecuta, no cambia nada y la
  marca como aplicada. Así la base de desarrollo y sus 20 vectores se conservan.
- `20261122000002_ingest_fingerprint_and_run_counts.sql`:
  - `movies.embedding_fingerprint TEXT` (nulo para las películas actuales: la primera
    corrida calcula su huella sin regenerar el vector; ver 3.2).
  - `pipeline_runs.movies_embedded`, `movies_without_vector`, `movies_failed`
    (`INTEGER NOT NULL DEFAULT 0`) para RF-29.
- Cada migración tiene su sección `-- migrate:down`.
- `docker compose run --rm migrate` aplica las pendientes. El volumen de `init/` se quita
  del servicio `postgres`.

### 3.2 Huella del vector (RF-17, RF-18)

`embedding_fingerprint = sha256(rich_text + "\0" + (poster_path or ""))`. El separador
es NUL porque la sinopsis puede contener saltos de línea.

- Se usa la **ruta** del póster y no el contenido de la imagen. En TMDB una imagen nueva
  siempre tiene una ruta nueva, así que la ruta detecta el cambio sin descargar 500 pósters
  en cada corrida (RNF-1, RNF-3).
- Una película se embebe si no tiene vector o si su huella cambió.
- **Transición:** si una película tiene vector y la huella es nula (las 20 actuales), se
  guarda la huella calculada sin regenerar el vector. Esos vectores se generaron con el
  mismo texto, así que no hay cambio real que justifique gastar cuota.

### 3.3 Selección (RF-1, RF-22)

- Páginas = `ceil(N / 20)`, se piden en paralelo y se cortan los IDs en N tras quitar
  duplicados (RF-4).
- Además se agregan las películas del catálogo **sin vector** que no estén en ese listado
  (por ejemplo, las que quedaron pendientes por cuota y salieron del top): RF-22.

### 3.4 Registro de corridas (RF-29)

`pipeline_runs`: `task_name` (`ingest` o `reindex`), los conteos de 3.1 y los existentes. El
registro se escribe en un `finally` (ya existe), así que una corrida que se cae también queda.

### 3.5 Aviso (RF-30, RF-31)

`POST https://api.telegram.org/bot<token>/sendMessage` con `chat_id` y un texto en inglés:

```
Ingest run 42: quota_reached
stored 500 · new vectors 180 · without vector 320 · failed 0
tokens 64,800 · cost $0.0013 · 41.2s
```

El token va en la ruta de la URL, y las excepciones de httpx incluyen la URL completa. Por
eso `alerts.py` nunca registra la excepción tal cual: registra solo el tipo de error y el
código de estado (RNF-4). Si el aviso falla, se registra y la corrida conserva su estado.
Si no hay token configurado, no se envía nada y se registra una advertencia.

### 3.6 Comandos

| Comando | Qué hace |
|---|---|
| `python -m recsys.ingest [--size N]` | Ingesta a demanda (RF-7). `--size` reemplaza a `--pages` |
| `python -m recsys.reindex` | Reconstrucción del índice (RF-28) |

## 4. Concurrencia y fallos

- **Exclusión entre corridas (RF-8).** Al empezar, la ingesta toma un advisory lock de
  Postgres de sesión (`pg_try_advisory_lock` con una clave fija), en una conexión dedicada
  que mantiene toda la corrida. Si no lo obtiene, registra `skipped_concurrent_run` y
  termina sin hacer nada. Si el proceso muere, Postgres cierra la conexión y libera el lock
  solo: no hay locks huérfanos. La reconstrucción del índice usa **el mismo lock**, porque
  si una ingesta escribiera en la colección vieja durante una reconstrucción, esas
  escrituras se perderían al cambiar el alias.
- **Paralelismo (RNF-2).** Se mantiene lo actual: hasta 10 llamadas simultáneas a TMDB y 4
  a Gemini, con semáforos; reintentos con espera creciente para Gemini y `Retry-After` para
  TMDB. El pool de Postgres es de 10 conexiones; cada película usa una sola transacción corta.
- **Recálculo de gustos (RF-19).** Las películas con vector nuevo o regenerado entran en la
  misma lista que hoy usan `users_referencing` y `rebuild_users`. El recálculo toma el
  advisory lock por usuario del worker (spec 002), así que no se cruza con eventos en curso.
- **Reconstrucción sin huecos (RF-28).** El índice se publica con un alias `movies` que
  apunta a una colección `movies_<timestamp>`. La reconstrucción llena una colección nueva
  desde Postgres y cambia el alias en una sola operación; los lectores nunca ven un índice a
  medio llenar. Después borra la colección anterior. Primera vez: si existe una colección
  real llamada `movies` (la actual), se borra antes de crear el alias. En desarrollo no hay
  lectores todavía, así que ese hueco único no afecta a nadie.

## 5. Corrida semanal (RF-6): supercronic (D-20)

Hace falta algo que lance `python -m recsys.ingest` una vez por semana. Es una pieza nueva
de la arquitectura; se eligió supercronic (D-20). Opciones evaluadas:

| Opción | A favor | En contra |
|---|---|---|
| **supercronic** en un contenedor de la imagen `recsys` (recomendada) | Cron estándar pensado para contenedores, registra cada ejecución, cero código propio, el horario queda en un `crontab` versionado | Agrega un binario a la imagen |
| APScheduler en un proceso Python | Todo en Python | Un proceso más que mantener vivo y código propio de programación |
| Cron del sistema operativo del servidor | Nada nuevo en el repo | El horario queda fuera del repositorio y no se ve en el portafolio |

Horario propuesto: domingo 03:00 UTC (`0 3 * * 0`), configurable por variable de entorno.
La exclusión entre corridas (RF-8) ya cubre que la semanal coincida con una a demanda.

## 6. Decisiones técnicas justificadas

| Decisión | Alternativas descartadas |
|---|---|
| Huella por ruta del póster (3.2) | Hash del contenido de la imagen: obliga a descargar todos los pósters en cada corrida |
| Advisory lock de sesión para RF-8 | Fila "corrida en curso" en una tabla: queda bloqueada si el proceso muere. Lock en Redis: Postgres ya es la fuente de verdad y libera el lock solo |
| Alias de Qdrant para reconstruir | Borrar y volver a crear `movies`: deja el índice vacío durante la reconstrucción |
| Una migración base idempotente | Recrear la base de desarrollo: obligaría a volver a generar los 20 vectores |
| Servidor Qdrant v1.20.0 (antes v1.13.4), con el índice reconstruido desde Postgres | Fijar el cliente a 1.13: deja el servidor varias versiones atrás. Actualizar el volumen en el lugar: saltar tantas versiones no es seguro |

## 7. Estrategia de tests

- **Unitarios (sin servicios):** huella; cálculo de páginas y corte en N; selección de qué
  películas embeber (sin vector, huella distinta, huella nula); formato del aviso; que el
  token no aparezca en ningún log cuando Telegram falla (respx).
- **Integración (Postgres y Qdrant de `services/`, datos temporales):**
  - Exclusión: dos corridas a la vez, la segunda no hace nada y queda registrada.
  - Ingesta de punta a punta con TMDB y Gemini simulados (respx y un embebedor falso):
    películas nuevas, sin cambios (cero llamadas a Gemini, RNF-1), con sinopsis cambiada
    (regenera y recalcula a sus usuarios), con cuota agotada (pendientes completadas en la
    siguiente corrida).
  - Registro con todos los conteos, incluso si la corrida se cae.
  - Reconstrucción: el alias cambia, el número de puntos coincide con las películas con
    vector y no se llama a Gemini.
  - Migraciones: una base vacía migrada con dbmate tiene el mismo esquema que la de
    desarrollo (comparación de `pg_dump --schema-only`).
- **Verificación real (con tu permiso, al cerrar):**
  - Corrida de 500 películas: gasta cuota de Gemini por las ~480 nuevas.
  - Segunda corrida inmediata: mide RNF-3 y confirma cero llamadas a Gemini.
  - Aviso real de Telegram forzando una corrida fallida.

## 8. Mapa RF → parte del plan

| RF | Plan |
|---|---|
| RF-1, RF-4, RF-22 | 3.3 |
| RF-2, RF-3, RF-9 a RF-16, RF-20, RF-21, RF-23 a RF-25 | Implementados; solo tests (7) |
| RF-5 | Sin cambio: nada borra películas; test (7) |
| RF-6 | 5 (D-20) |
| RF-7 | 3.6 |
| RF-8 | 4, exclusión |
| RF-17, RF-18 | 3.1, 3.2 |
| RF-19 | 4, recálculo |
| RF-26, RF-27 | Implementados; 4 (alias) |
| RF-28 | 3.6, 4 (alias) |
| RF-29 | 3.1, 3.4 |
| RF-30, RF-31 | 3.5 |
| RNF-1 | 3.2, test de corrida sin cambios |
| RNF-2 | 4, paralelismo |
| RNF-3 | 7, verificación real |
| RNF-4 | 3.5 |
