# Spec 001: Ingesta del catálogo y vectores de películas

Estado: COMPLETADA (2026-11-22) · aprobada el 2026-11-22 · spec-anchored (derivada del código existente en `services/recsys`)

## Contexto y objetivo

La búsqueda semántica y las recomendaciones necesitan un catálogo de películas con datos
completos y un vector por película que represente su contenido (texto y póster). La
ingesta trae ese catálogo de TMDB, genera los vectores con Gemini y deja todo listo para
buscar. El sistema original procesaba una película a la vez con esperas fijas, no podía
retomar cuando se agotaba la cuota y nunca actualizaba vectores viejos. Esta spec fija qué
debe garantizar la ingesta para que el catálogo esté completo, al día y con el menor gasto
de cuota posible.

## Actores

- **Usuaria (operadora)**: lanza ingestas a demanda y recibe los avisos.
- **Programador de tareas**: lanza la ingesta semanal.
- **TMDB**: fuente de los datos de películas.
- **Gemini**: genera los vectores.
- **Worker de gustos (spec 002)**: hace el recálculo de perfiles que pide la ingesta.

## Historias de usuario

- H1: Como operadora quiero que el catálogo se actualice solo cada semana para no depender
  de acordarme.
- H2: Como operadora quiero lanzar una ingesta cuando lo necesite para cargar el catálogo
  inicial o recuperar una corrida fallida.
- H3: Como operadora quiero que una corrida que se queda sin cuota se complete en la
  siguiente sin repetir trabajo, para no gastar cuota de más.
- H4: Como operadora quiero enterarme solo cuando algo requiere mi atención.
- H5: Como usuario final quiero que lo que encuentro al buscar coincida con lo que la
  película muestra hoy.

## Requisitos funcionales (EARS)

### Selección del catálogo

- RF-1: CUANDO se ejecute una ingesta, EL SISTEMA obtendrá de TMDB las N películas más
  populares, con N configurable y 500 por defecto.
- RF-2: EL SISTEMA excluirá el contenido para adultos.
- RF-3: EL SISTEMA guardará los datos del catálogo en inglés.
- RF-4: SI una película aparece más de una vez en el listado, ENTONCES EL SISTEMA la
  procesará una sola vez.
- RF-5: EL SISTEMA no eliminará ni ocultará las películas que dejen de estar entre las N
  más populares.

### Ejecución

- RF-6: EL SISTEMA ejecutará una ingesta automáticamente una vez por semana.
- RF-7: CUANDO la operadora lo ordene, EL SISTEMA ejecutará una ingesta a demanda.
- RF-8: SI se intenta iniciar una ingesta mientras otra está en curso, ENTONCES EL SISTEMA
  no iniciará la segunda y lo registrará.

### Datos de cada película

- RF-9: EL SISTEMA guardará de cada película: título, sinopsis, fecha de estreno, duración,
  director, géneros, nota media, popularidad, póster, imagen de fondo, tráiler y los 5
  actores principales.
- RF-10: EL SISTEMA elegirá como tráiler el tráiler oficial de YouTube.
- RF-11: SI no hay tráiler oficial de YouTube, ENTONCES EL SISTEMA elegirá el primer
  tráiler de YouTube disponible.
- RF-12: CUANDO una película ya exista en el catálogo, EL SISTEMA actualizará sus datos sin
  crear un duplicado.
- RF-13: EL SISTEMA asignará a cada película un identificador legible formado por título y
  año de estreno.
- RF-14: SI otra película ya usa ese identificador legible, ENTONCES EL SISTEMA le agregará
  el identificador de TMDB.

### Vectores

- RF-15: EL SISTEMA generará para cada película un vector que combine su texto descriptivo
  (título, año, géneros, actores, director y sinopsis) y su póster.
- RF-16: SI la película no tiene póster o el póster no se puede descargar, ENTONCES EL
  SISTEMA generará el vector solo con el texto.
- RF-17: CUANDO una película ya tenga vector y no hayan cambiado ni su texto descriptivo ni
  su póster, EL SISTEMA no volverá a pedir su vector.
- RF-18: CUANDO cambie el texto descriptivo o el póster de una película que ya tiene vector,
  EL SISTEMA regenerará su vector.
- RF-19: CUANDO una película reciba su primer vector o un vector nuevo, EL SISTEMA pedirá
  recalcular el perfil de gustos de cada usuario que la tenga en favoritos, en dislikes o en
  su historial reciente.

### Fallos

- RF-20: SI Gemini responde que se superó el límite de ritmo, ENTONCES EL SISTEMA reintentará
  esa película con espera creciente, hasta 5 veces, sin detener a las demás.
- RF-21: SI se agota la cuota diaria de Gemini, ENTONCES EL SISTEMA dejará de pedir vectores
  en esa corrida y guardará las películas restantes con sus datos y sin vector.
- RF-22: CUANDO una corrida encuentre películas del catálogo sin vector, EL SISTEMA les
  pedirá su vector.
- RF-23: SI la generación del vector falla por una causa distinta de la cuota, ENTONCES EL
  SISTEMA guardará la película con sus datos y sin vector.
- RF-24: SI TMDB responde que se superó el límite de ritmo, ENTONCES EL SISTEMA esperará el
  tiempo que TMDB indique antes de reintentar.
- RF-25: SI no se pueden obtener los datos de una película, ENTONCES EL SISTEMA la omitirá y
  seguirá con las demás.

### Índice de búsqueda

- RF-26: CUANDO termine una corrida, EL SISTEMA publicará en el índice de búsqueda cada
  película con vector cuyo vector o datos hayan cambiado en esa corrida.
- RF-27: EL SISTEMA publicará con cada película los datos necesarios para filtrar: géneros,
  nota media, popularidad, año de estreno y disponibilidad.
- RF-28: CUANDO la operadora lo ordene, EL SISTEMA reconstruirá el índice de búsqueda
  completo a partir del catálogo guardado, sin pedir ningún vector a Gemini.

### Registro y avisos

- RF-29: EL SISTEMA registrará cada corrida, incluso si falla, con: películas procesadas,
  con vector nuevo, sin vector, fallidas, tokens usados, costo estimado, duración y estado
  (éxito, parcial, cuota agotada o fallida).
- RF-30: SI una corrida termina fallida o con la cuota agotada, ENTONCES EL SISTEMA enviará
  un aviso por Telegram con el estado y el resumen de la corrida.
- RF-31: SI el aviso no se puede enviar, ENTONCES EL SISTEMA lo registrará sin cambiar el
  estado de la corrida.

## Requisitos no funcionales

- RNF-1 (costo): una corrida sin películas nuevas ni cambiadas no hace ninguna llamada a
  Gemini.
- RNF-2 (concurrencia): las películas se procesan en paralelo con límites explícitos de
  llamadas simultáneas a TMDB y a Gemini; ninguna espera es fija.
- RNF-3 (duración): una corrida de 500 películas sin vectores que generar termina en 3
  minutos o menos.
- RNF-4 (seguridad): las claves de TMDB, Gemini y Telegram nunca aparecen en logs, en el
  registro de corridas ni en los avisos.

## Casos límite

- Película sin fecha de estreno: identificador legible solo con el título; año
  "Unknown" en el texto descriptivo.
- Película sin director, reparto, géneros o sinopsis: se guarda igual; el texto
  descriptivo deja vacío lo que falte.
- Dos películas con el mismo título y año: la segunda recibe el identificador con el de
  TMDB (RF-14).
- Película retirada de TMDB: se omite (RF-25); si ya estaba guardada, no se toca (RF-5).
- Cuota agotada a mitad de corrida: las películas ya procesadas conservan su vector; el
  resto queda pendiente para la siguiente corrida (RF-21, RF-22).
- Corrida que se cae a mitad: lo guardado se conserva, la corrida queda registrada como
  fallida (RF-29) y la siguiente completa lo pendiente.
- Ingesta semanal y ingesta a demanda al mismo tiempo: solo corre una (RF-8).

## Fuera de alcance

- Catálogo en varios idiomas.
- Ocultar o borrar películas que salen del top.
- Disponibilidad por plataforma de streaming: el campo existe y queda siempre verdadero.
- Datos de actores más allá de nombre, foto de perfil y popularidad.
- Avisos de corridas exitosas.
- Búsqueda y recomendaciones (spec 004) y el cálculo de gustos en sí (spec 002).

## Criterios de finalización

- Todos los RF con al menos un test en verde; suite completa y lint en verde.
- Esquema del catálogo en migraciones dbmate (D-07): una base nueva queda igual a la de
  desarrollo.
- Una corrida real de 500 películas registrada, con permiso previo para el gasto de cuota.
- Una reconstrucción del índice verificada contra el catálogo.
- Un aviso de Telegram recibido al forzar una corrida fallida.

## Decisiones

Tomadas en la entrevista del 2026-11-22: D-14 a D-19 en `decisions.md`. Se aplican además
D-02 (modelo), D-06 (recálculo de gustos), D-07 (migraciones) y D-13 (base nueva).

## Estado de implementación al redactar

Tabla histórica: describe el código cuando se redactó la spec. El estado al cerrar
está en el apéndice. Al cerrar se vio que RF-12, RF-14, RF-15 y RF-16 no tenían test,
aunque esta tabla los daba por cubiertos; se agregaron en T24.

| RF | Estado |
|---|---|
| RF-2, RF-4, RF-7, RF-9 a RF-16, RF-20, RF-21, RF-23 a RF-25, RF-27 | Implementado con test |
| RF-3, RF-5, RF-17, RF-22, RF-26 | Implementado sin test (RF-26 publica todas las procesadas con vector, que incluye a las cambiadas) |
| RF-1 | Parcial: hoy se pide por páginas (3 por defecto), no por cantidad |
| RF-19 | Parcial: cubre el primer vector, no el vector regenerado |
| RF-29 | Parcial: faltan los conteos "sin vector" y "fallidas" en el registro |
| RF-6, RF-8, RF-18, RF-28, RF-30, RF-31, RNF-3 | Falta |

## Apéndice: trazabilidad RF → prueba

Estado al cerrar (2026-11-22): suite completa en verde (106 tests) y ruff sin errores.
Esquema: `tests/test_migrations.py::test_migrations_reproduce_the_development_schema`.

| Requisito | Test | Verificación real |
|---|---|---|
| RF-1 | `tests/test_ingest_pipeline.py`: `test_selection_by_size_dedupes_and_cuts_at_n`, `test_duplicates_across_pages_are_topped_up_with_more_pages`, `test_selection_stops_when_the_listing_runs_out`, `test_pages_for_a_catalog_size` | T23, corrida 6: 500 guardadas |
| RF-2, RF-3 | `tests/test_ingest_pipeline.py`: `test_tmdb_is_asked_for_english_without_adult_content` | — |
| RF-4 | `tests/test_ingest_pipeline.py`: `test_selection_by_size_dedupes_and_cuts_at_n`, `test_duplicates_across_pages_are_topped_up_with_more_pages` | — |
| RF-5 | `tests/test_ingest_runs.py`: `test_a_movie_that_leaves_the_top_stays_in_the_catalog_and_the_index` | T23: 26 películas fuera del top siguen en el catálogo |
| RF-6 | Sin test automático | T21: corrida de humo del programador (`pipeline_runs` id 4) |
| RF-7 | Sin test automático | T23: corridas 5 a 8 lanzadas a demanda con `python -m recsys.ingest` |
| RF-8 | `tests/test_ingest_runs.py`: `test_a_second_run_while_one_is_in_progress_does_nothing`; `tests/test_vector_index.py`: `test_reindex_waits_its_turn_behind_a_running_ingestion` | — |
| RF-9 | `tests/test_ingest.py`: `test_parse_details_matches_the_legacy_fields`, `test_parse_details_handles_missing_data` | — |
| RF-10, RF-11 | `tests/test_ingest.py`: `test_parse_details_matches_the_legacy_fields`, `test_trailer_falls_back_to_first_youtube_trailer` | — |
| RF-12 | `tests/test_ingest_pipeline.py`: `test_an_existing_movie_is_updated_without_a_duplicate` | — |
| RF-13 | `tests/test_ingest.py`: `test_parse_details_matches_the_legacy_fields`, `test_slugify_strips_accents_and_symbols` | — |
| RF-14 | `tests/test_ingest_pipeline.py`: `test_same_title_and_year_get_distinct_slugs` | — |
| RF-15, RF-16 | `tests/test_ingest_pipeline.py`: `test_the_vector_combines_text_and_poster_and_falls_back_to_text`; `tests/test_ingest.py`: `test_parse_details_matches_the_legacy_fields` (texto descriptivo) | — |
| RF-17 | `tests/test_ingest_pipeline.py`: `test_unchanged_movies_make_no_gemini_calls`, `test_needs_embedding_rules`, `test_vectors_from_before_fingerprints_are_kept`; `tests/test_fingerprint.py` | — |
| RF-18 | `tests/test_ingest_pipeline.py`: `test_a_changed_overview_regenerates_only_that_vector`, `test_a_new_poster_regenerates_the_vector`, `test_a_failed_regeneration_keeps_the_old_fingerprint_so_it_retries` | — |
| RF-19 | `tests/test_ingest_pipeline.py`: `test_users_are_recounted_when_a_vector_is_regenerated` | — |
| RF-20 | `tests/test_embeddings.py`: `test_rate_limits_are_retried`, `test_a_per_minute_limit_that_outlasts_the_retries_is_not_the_daily_quota`; `tests/test_ingest_pipeline.py`: `test_a_per_minute_limit_fails_one_movie_and_the_others_continue` | T23, corrida 6: 16 reintentos sin cortar la corrida |
| RF-21 | `tests/test_embeddings.py`: `test_daily_quota_stops_immediately`; `tests/test_ingest_pipeline.py`: `test_catalog_movies_without_vector_get_one_even_outside_the_top` | — |
| RF-22 | `tests/test_ingest_pipeline.py`: `test_catalog_movies_without_vector_get_one_even_outside_the_top` | T23, corrida 6: las 6 sin vector de la corrida 5 lo recibieron |
| RF-23 | `tests/test_ingest_runs.py`: `test_the_run_record_has_every_count`; `tests/test_ingest_pipeline.py`: `test_a_per_minute_limit_fails_one_movie_and_the_others_continue` | — |
| RF-24 | `tests/test_ingest.py`: `test_tmdb_client_retries_rate_limits` | — |
| RF-25 | `tests/test_ingest_runs.py`: `test_the_run_record_has_every_count`; `tests/test_ingest.py`: `test_tmdb_client_raises_other_errors` | — |
| RF-26 | `tests/test_vector_index.py`: `test_ingestion_publishes_through_an_alias_with_filter_indexes`; `tests/test_ingest_runs.py`: `test_a_clean_run_indexes_its_movies`, `test_changed_movie_data_is_republished_without_a_new_vector` | — |
| RF-27 | `tests/test_vector_index.py`: `test_ingestion_publishes_through_an_alias_with_filter_indexes` | — |
| RF-28 | `tests/test_vector_index.py`: `test_reindex_rebuilds_from_postgres_and_swaps_the_alias` | Bloque E: reconstrucción real verificada contra el catálogo |
| RF-29 | `tests/test_ingest_runs.py`: `test_the_run_record_has_every_count`, `test_a_run_that_crashes_is_still_recorded_as_failed` | T23: corridas 5 a 8 en `pipeline_runs` |
| RF-30 | `tests/test_ingest_runs.py`: `test_a_run_out_of_quota_sends_one_alert_with_its_summary`, `test_a_crashed_run_still_alerts`, `test_a_successful_run_sends_no_alert`; `tests/test_alerts.py`: `test_alert_text_summarizes_the_run`, `test_sends_the_message_to_the_chat` | T23: avisos de las corridas 5 y 8 recibidos |
| RF-31 | `tests/test_ingest_runs.py`: `test_an_alert_that_fails_does_not_change_the_run`; `tests/test_alerts.py`: `test_a_failed_alert_returns_false_and_never_logs_the_token`, `test_without_configuration_nothing_is_sent` | — |
| RNF-1 | `tests/test_ingest_pipeline.py`: `test_unchanged_movies_make_no_gemini_calls` | T23, corrida 7: 0 llamadas a Gemini |
| RNF-2 | `tests/test_ingest.py`: `test_tmdb_client_limits_concurrency`, `test_tmdb_client_retries_rate_limits`; `tests/test_embeddings.py`: `test_rate_limits_are_retried` | El límite de llamadas simultáneas a Gemini (`max_concurrency`) se verificó leyendo el código, sin test propio |
| RNF-3 | Sin test automático | T23, corrida 7: 500 películas en 15.5 s |
| RNF-4 | `tests/test_alerts.py`: `test_tmdb_key_is_redacted_from_request_logs_and_tracebacks`, `test_redact_hides_known_secret_shapes`, `test_a_failed_alert_returns_false_and_never_logs_the_token` | T23: 0 claves en los logs de las corridas 5 a 8 |

RF-6 y RF-7 no tienen test automático: el programador y la línea de comandos se
verificaron en ejecución real. Es una excepción al criterio de finalización «todos los
RF con al menos un test».
