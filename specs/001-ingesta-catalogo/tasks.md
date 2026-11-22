# Tareas: Spec 001, ingesta del catálogo y vectores de películas

Estado: COMPLETADA · 24/24 · deriva de `spec.md` y `plan.md` de esta carpeta.

Orden: esquema → selección y huella → exclusión y registro → índice → avisos → programación
→ tests de lo ya implementado → cierre. Dentro de cada tarea, el test va antes que el código
(skill `tdd-enforcer`). Ningún bloque se da por hecho sin su verificación en verde.

Comandos: desde `services/recsys/`, `uv run pytest` y `uvx ruff check src tests`; desde
`services/`, `docker compose …`.

---

## Bloque A: migraciones (D-07)

- [x] **T1: Servicio `migrate` y migración base**
  Servicio `migrate` en `docker-compose.yml` con la imagen de dbmate, apuntando a
  `postgres/migrations/`. Migración `20261122000001_baseline.sql` = `init/001_schema.sql`
  más `last_event_id`, con su sección `-- migrate:down`.
  RF: — (plan 3.1).
  Hecho cuando: `docker compose run --rm migrate up` aplica la base sobre la base de
  desarrollo sin error y `SELECT count(*) FROM movies` sigue devolviendo 20.
  Evidencia (2026-11-22): `Applied: 20261122000001_baseline.sql`; `migrate status` →
  Applied 1, Pending 0; `movies` → 20 filas, 20 con vector; `last_event_id` presente.

- [x] **T2: Migración de huella y conteos**
  `20261122000002_ingest_fingerprint_and_run_counts.sql`: `movies.embedding_fingerprint`
  y los tres conteos de `pipeline_runs`, con su `down`.
  RF: RF-17, RF-29.
  Hecho cuando: `migrate up`, `migrate rollback` y `migrate up` terminan sin error y las
  columnas existen al final.
  Evidencia (2026-11-22): up → 4 columnas nuevas presentes; rollback → solo queda
  `movies_processed`; up → las 4 de nuevo; `movies` sigue con 20 filas y 20 vectores.

- [x] **T3: Retirar `init/` del servicio `postgres`**
  Quitar el volumen `./postgres/init` y borrar la carpeta.
  Hecho cuando: `grep -rn "postgres/init" services/` no devuelve nada.
  Evidencia (2026-11-22): el grep no devuelve nada; `docker compose config` válido.

- [x] **T4: Test de esquema reproducible**
  Test de integración: crea una base temporal, aplica las migraciones con dbmate y compara
  `pg_dump --schema-only` con la base de desarrollo; borra la base temporal al final.
  Hecho cuando: el test pasa y falla si se agrega a mano una columna a la base de desarrollo.
  Evidencia (2026-11-22): `tests/test_migrations.py` pasa. Con una columna `zz_manual_probe`
  agregada a mano falla mostrándola, y vuelve a pasar al quitarla. En su primera corrida
  detectó una diferencia real: `last_event_id` quedaba en otra posición en una base nueva;
  se corrigió la migración base para agregarla con `ALTER`, como en desarrollo.

- [x] **T5: Verificación del bloque A**
  Hecho cuando: suite completa y lint en verde.
  Evidencia (2026-11-22): 97 passed; ruff sin errores. El test de T12 ahora libera la
  corrida bloqueada aunque falle una aserción (antes podía colgar la suite).
  Evidencia (2026-11-22): 86 passed sin el aviso de versiones de Qdrant; ruff sin errores;
  ninguna colección de prueba queda en Qdrant tras la suite.
  Evidencia (2026-11-22): 81 passed; ruff sin errores. Hallazgo: el cliente de Qdrant
  (1.20.0) avisa que es incompatible con el servidor (1.13.4); se trata en el bloque D.
  Evidencia (2026-11-22): 77 passed; ruff sin errores. Los tests de integración del bloque
  corren en una base temporal migrada con dbmate (`tests/conftest.py`), no en la de desarrollo.
  Evidencia (2026-11-22): 56 passed; ruff sin errores.

## Bloque B: selección y huella

- [x] **T6: Módulo `fingerprint`**
  `sha256(rich_text + "\0" + (poster_path or ""))`.
  RF: RF-17, RF-18.
  Hecho cuando: tests unitarios en verde (misma entrada → misma huella; cambia la sinopsis o
  la ruta del póster → cambia la huella; sin póster → huella estable).
  Evidencia (2026-11-22): `tests/test_fingerprint.py` rojo sin el módulo; 6 passed después.
  Separador NUL en vez de salto de línea: la sinopsis puede contener saltos de línea.

- [x] **T7: Selección por cantidad (`--size`)**
  Páginas `ceil(N/20)` en paralelo, sin duplicados y cortadas en N; `--size` reemplaza a
  `--pages`; `catalog_size=500` en la configuración.
  RF: RF-1, RF-4.
  Hecho cuando: test con TMDB simulado: N=45 pide 3 páginas y procesa 45 películas, aunque
  haya repetidas entre páginas.
  Evidencia (2026-11-22): `test_selection_by_size_dedupes_and_cuts_at_n` (3 páginas, 5 ids
  repetidos, 45 procesadas) y `test_pages_for_a_catalog_size` en verde. `--language` se
  retiró de la CLI: el idioma queda fijo en inglés (RF-3).

- [x] **T8: Películas del catálogo sin vector**
  Agregar a la corrida las películas guardadas sin vector que no estén en el listado.
  RF: RF-22.
  Hecho cuando: test de integración: una película guardada sin vector y fuera del top
  recibe su vector en la corrida siguiente.
  Evidencia (2026-11-22): `test_catalog_movies_without_vector_get_one_even_outside_the_top`
  en verde (cuota agotada en la 1.ª corrida; la 2.ª solo embebe la pendiente).

- [x] **T9: Decidir qué embeber con la huella**
  Embeber si no hay vector o si la huella cambió; huella nula con vector → guardar la huella
  sin regenerar (transición).
  RF: RF-17, RF-18, RNF-1.
  Hecho cuando: test de integración con un embebedor falso que cuenta llamadas: corrida sin
  cambios → 0 llamadas; sinopsis cambiada → 1 llamada y vector distinto; huella nula →
  0 llamadas y huella guardada.
  Evidencia (2026-11-22): 5 tests en verde: sin cambios (0 llamadas, 0 tokens), sinopsis
  cambiada, póster nuevo, huella nula conservando el vector, y regeneración fallida que se
  reintenta en la corrida siguiente.

- [x] **T10: Recálculo de gustos al regenerar**
  Las películas con vector regenerado entran en la lista de recálculo.
  RF: RF-19.
  Hecho cuando: test de integración: un usuario con esa película en favoritos queda con el
  mismo estado que un recálculo desde cero con el vector nuevo.
  Evidencia (2026-11-22): `test_users_are_recounted_when_a_vector_is_regenerated` en verde;
  el recálculo quedó en `refresh_tastes`, que también usa `main()`.

- [x] **T11: Verificación del bloque B**
  Hecho cuando: suite completa y lint en verde.

## Bloque C: exclusión y registro

- [x] **T12: Módulo `run_lock`**
  Advisory lock de sesión con clave fija en una conexión dedicada.
  RF: RF-8.
  Hecho cuando: test de integración: dos corridas simultáneas; la segunda termina sin
  procesar nada y registra `skipped_concurrent_run`; al cerrar la conexión de la primera,
  el lock queda libre.
  Evidencia (2026-11-22): `test_a_second_run_while_one_is_in_progress_does_nothing` en
  verde. El cuerpo de `main()` pasó a `run_ingestion(...)` con dependencias inyectables.

- [x] **T13: Conteos del registro**
  Escribir `movies_embedded`, `movies_without_vector` y `movies_failed`.
  RF: RF-29.
  Hecho cuando: test de integración: una corrida con una película sin vector y otra fallida
  deja los conteos correctos; una corrida que lanza una excepción queda registrada como
  `failed`.
  Evidencia (2026-11-22): `test_the_run_record_has_every_count`,
  `test_a_run_that_crashes_is_still_recorded_as_failed` y
  `test_a_clean_run_indexes_its_movies` en verde.

- [x] **T14: Verificación del bloque C**
  Hecho cuando: suite completa y lint en verde.

## Bloque D: índice de búsqueda

- [x] **T15: Alias en `vector_index`**
  Publicar a través del alias `movies` → `movies_<timestamp>`; si existe una colección
  real `movies`, migrarla al esquema con alias.
  RF: RF-26, RF-27.
  Hecho cuando: test de integración (alias de prueba): la ingesta publica a través del
  alias y los filtros de géneros, nota, popularidad, año y disponibilidad están indexados.
  Evidencia (2026-11-22): 3 tests en `tests/test_vector_index.py` en verde (publica por el
  alias, `ensure_collection` idempotente, colección real con el nombre del alias migrada).
  Hallazgos: faltaba el índice de `release_year` (RF-27), agregado; el cliente de Qdrant
  1.20.0 era incompatible con el servidor 1.13.4: servidor actualizado a v1.20.0 con el
  volumen vaciado (aprobado por la usuaria) y repoblado con T16.

- [x] **T16: Comando `recsys.reindex`**
  Llena una colección nueva desde Postgres, cambia el alias de forma atómica, borra la
  anterior y registra la corrida como `reindex`; usa el lock de T12.
  RF: RF-28.
  Hecho cuando: test de integración: tras reconstruir, el alias apunta a la colección
  nueva, los puntos coinciden con las películas con vector, la vieja no existe y el
  embebedor falso registra 0 llamadas.
  Evidencia (2026-11-22): `test_reindex_rebuilds_from_postgres_and_swaps_the_alias` y
  `test_reindex_waits_its_turn_behind_a_running_ingestion` en verde (la reconstrucción no
  usa embebedor: lee los vectores de Postgres). Corrida real sobre desarrollo:
  `reindex success: 20 movies in 0.8s`, alias `movies` → colección nueva, 5 índices de
  filtro, registro `reindex|success|20|0`. Ahí apareció un bug de `main()` no cubierto por
  los tests (pool con `max_size` menor que el mínimo por defecto), corregido.

- [x] **T17: Verificación del bloque D**
  Hecho cuando: suite completa y lint en verde.

## Bloque E: avisos

- [x] **T18: Módulo `alerts`**
  Envío a Telegram con el mensaje de plan 3.5; ante un error, registra solo el tipo y el
  código de estado; sin token, solo una advertencia.
  RF: RF-30, RF-31, RNF-4.
  Hecho cuando: tests con respx: envía el texto esperado; con Telegram respondiendo 500 o
  sin conexión, ningún log capturado contiene el token.
  Evidencia (2026-11-22): 7 tests en `tests/test_alerts.py` en verde. Hallazgo (RNF-4):
  httpx registraba cada petición con la URL completa y las trazas de error la repetían,
  así que la clave de TMDB llegaba a los logs (comprobado: 2 apariciones sin redacción).
  Nuevo `recsys/logs.py`: un formateador que redacta claves y tokens del texto final de
  cada registro, usado por ingest, reindex y worker.

- [x] **T19: Conectar los avisos a la ingesta**
  Avisar si el estado final es `failed` o `quota_reached`, después de registrar la corrida.
  RF: RF-30, RF-31.
  Hecho cuando: test de integración: `success` no envía nada; `quota_reached` envía uno;
  un aviso fallido deja la corrida con su estado original.
  Evidencia (2026-11-22): 4 tests en `tests/test_ingest_runs.py` en verde (éxito sin aviso,
  cuota agotada con un aviso que cita el id de la corrida, corrida caída que avisa, aviso
  fallido sin efecto). `TELEGRAM_BOT_TOKEN` y `TELEGRAM_CHAT_ID` en `.env.example`.

- [x] **T20: Verificación del bloque E**
  Hecho cuando: suite completa y lint en verde.

## Bloque F: corrida semanal (D-20)

- [x] **T21: Imagen `recsys` y servicio programador**
  `services/recsys/Dockerfile` (uv, sin dependencias de desarrollo) con supercronic;
  `crontab` versionado con `${INGEST_SCHEDULE:-0 3 * * 0}`; servicio `scheduler` en el
  compose que espera a `migrate`.
  RF: RF-6.
  Hecho cuando: `docker compose up -d scheduler` arranca, los logs de supercronic muestran el
  horario cargado y una prueba con un horario de cada minuto y `--size 20` lanza una corrida
  registrada en `pipeline_runs` (sin vectores nuevos: no gasta cuota).
  Evidencia (2026-11-22): imagen con Python 3.13, uv 0.9.5 y supercronic v0.2.51 (sha256
  verificado al construir), usuario sin privilegios. `migrate` corre antes en cada `up`
  (se le quitó el perfil `tools`). El horario se arma al arrancar desde `INGEST_SCHEDULE`
  (y `INGEST_ARGS` opcional), porque supercronic no expande variables. Con permiso de la
  usuaria, corrida de humo `* * * * *` y `--size 20`: `job succeeded` en el primer minuto;
  `pipeline_runs` id 4 → success, 20 guardadas, 3 vectores nuevos, 1034 tokens, 2.5 s.
  Corrección al "Hecho cuando": sí gastó cuota, porque el top 20 de TMDB cambió desde el
  15-11 (3 películas nuevas). Catálogo: 23 películas, 23 con vector, 23 puntos en Qdrant;
  20 con huella (las 3 que salieron del top la reciben cuando vuelvan a procesarse).
  Horario semanal restaurado (`0 3 * * 0 (UTC)`).

## Bloque G: tests de lo ya implementado

- [x] **T22: Tests de RF-2, RF-3, RF-5 y RF-26**
  RF-2 y RF-3: los parámetros enviados a TMDB (`include_adult=false`, `language=en-US`).
  RF-5: una película guardada que sale del listado sigue en el catálogo y en el índice.
  RF-26: una película con datos cambiados se vuelve a publicar.
  Hecho cuando: los cuatro tests en verde.
  Evidencia (2026-11-22): RF-2 y RF-3 ya los cubría
  `test_tmdb_is_asked_for_english_without_adult_content` (bloque B). Nuevos en
  `tests/test_ingest_runs.py`: `test_a_movie_that_leaves_the_top_stays_in_the_catalog_and_the_index`
  (RF-5) y `test_changed_movie_data_is_republished_without_a_new_vector` (RF-26). Como
  cubren comportamiento ya implementado, se verificó que protegen algo: con el
  comportamiento roto a propósito (borrar las que salen del top; publicar solo vectores
  nuevos) cada test falla, y pasa al restaurar el código. Suite: 99 passed; ruff sin errores.

## Cierre

- [x] **T23: Verificación real** (pedir permiso antes: gasta cuota de Gemini)
  Copiar `TELEGRAM_*` a `services/.env` sin mostrarlos. Corrida de 500 películas; segunda
  corrida inmediata; corrida forzada a fallar.
  RF: RNF-1, RNF-3, RF-30.
  Hecho cuando: la primera corrida queda en `pipeline_runs`; la segunda tiene 0 tokens y
  dura 3 minutos o menos; llega el aviso de Telegram de la corrida fallida.
  Evidencia (2026-11-22), con permiso de la usuaria:
  - Corrida 5 (`--size 500`): `quota_reached`, 434 guardadas, 405 vectores nuevos, 6 sin
    vector, 147,158 tokens ($0.0029), 264 s. Expuso dos bugs contra la spec, corregidos en
    T23a y T23b. La usuaria confirmó que le llegó el aviso de Telegram de esta corrida.
  - Corrida 6, con las correcciones: `success`, 500 guardadas, 101 vectores nuevos, 0 sin
    vector, 36,439 tokens ($0.0007), 95.7 s; 16 reintentos por límite de ritmo, ninguno
    cortó la corrida.
  - Corrida 7, inmediata (RNF-3): `success`, 500 guardadas, 0 vectores nuevos, 0 tokens,
    0 llamadas a Gemini, 15.5 s.
  - Corrida 8, forzada a fallar con una clave de TMDB inválida solo para ese proceso:
    `failed`, 0 guardadas, 0 llamadas a Gemini, 0.6 s. La usuaria confirmó que le llegó el
    aviso de Telegram.
  - Catálogo final: 526 películas (las 500 del top más 26 que salieron de él y se quedan,
    RF-5), 526 con vector y 526 puntos en Qdrant. Ninguna clave en los logs.

- [x] **T23a: Completar las N películas cuando las páginas se repiten** (RF-1, ruta directa)
  La primera corrida real guardó 434 de 500: el orden por popularidad cambia mientras se
  piden las 25 páginas en paralelo y 66 películas salieron repetidas.
  Hecho cuando: con páginas que repiten películas se piden más páginas hasta tener N
  distintas, y se para si el listado se acaba.
  Evidencia (2026-11-22): `test_duplicates_across_pages_are_topped_up_with_more_pages` y
  `test_selection_stops_when_the_listing_runs_out`, rojos antes del cambio (solo pedía 2
  páginas) y verdes después. Tope de 500 páginas y `total_pages` de TMDB respetados.

- [x] **T23b: Un límite por minuto no es la cuota diaria** (RF-20, RF-21, ruta directa)
  En la primera corrida real, una película que agotó sus 5 reintentos por límite de ritmo
  se trató como cuota diaria y cortó los vectores del resto (6 sin vector, `quota_reached`).
  Hecho cuando: agotar los reintentos deja solo esa película sin vector, las demás siguen y
  la corrida queda `partial`; solo un mensaje de cuota diaria (`per day`) corta la corrida.
  Evidencia (2026-11-22): `RateLimited` nuevo en `embeddings.py`;
  `test_a_per_minute_limit_that_outlasts_the_retries_is_not_the_daily_quota` y
  `test_a_per_minute_limit_fails_one_movie_and_the_others_continue`, rojos antes y verdes
  después. Suite: 103 passed; ruff sin errores.

- [x] **T24: Trazabilidad y estado**
  Completar el apéndice RF → prueba de `spec.md`, marcar la spec como COMPLETADA y
  actualizar `specs/README.md`.
  Hecho cuando: cada RF y RNF tiene al menos una prueba o verificación listada.
  Evidencia (2026-11-22): apéndice completo en `spec.md`. Al armarlo se vio que RF-12,
  RF-14, RF-15 y RF-16 no tenían test, aunque la tabla de la spec los daba por cubiertos.
  Se agregaron tres tests en `tests/test_ingest_pipeline.py`:
  `test_an_existing_movie_is_updated_without_a_duplicate`,
  `test_same_title_and_year_get_distinct_slugs` y
  `test_the_vector_combines_text_and_poster_and_falls_back_to_text`. Como cubren
  comportamiento ya implementado, se rompió el código a propósito (sin desempate de
  identificador, sin actualizar el título, vector sin póster) y los tres fallaron; con el
  código restaurado pasan. RF-6, RF-7 y RNF-3 quedan con verificación real, sin test.
  Suite: 106 passed; ruff sin errores.
