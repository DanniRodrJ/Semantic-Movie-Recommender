# Spec 002: Worker de gustos

Estado: COMPLETADA (2026-12-06) · aprobada el 2026-11-22 · spec-anchored (derivada del código existente en `services/recsys`)

## Contexto y objetivo

Las recomendaciones personalizadas dependen de un vector de gustos por usuario que
resume sus favoritos, sus dislikes y lo que vio hace poco. En el sistema original, ese
vector se recalculaba completo dentro de la petición HTTP en cada clic: recargaba todos
los vectores del usuario, hacía lenta la respuesta y, con dos clics casi simultáneos,
podía perder uno. El worker saca ese trabajo de la petición. La API publica cada
interacción como un evento, y el worker la guarda, actualiza el vector en tiempo
constante y lo deja listo para el servicio de lectura. Esta spec fija qué debe garantizar
el worker para que el vector de cada usuario esté al día, sea correcto aunque los eventos
se repitan o fallen, y no pierda interacciones.

## Actores

- **Usuario final**: produce las interacciones (a través de la API, spec 003).
- **API de cuentas e interacciones (spec 003)**: publica los eventos; no escribe gustos.
- **Servicio de lectura (spec 004)**: lee el vector de gustos para recomendar.
- **Ingesta (spec 001)**: pide recalcular usuarios cuando una película recibe vector (D-06).
- **Operadora**: recibe los avisos, reprocesa descartados y reconstruye los gustos.

## Historias de usuario

- H1: Como usuario final quiero que mis recomendaciones cambien en cuanto marco un
  favorito o un dislike, para ver el efecto de lo que hago.
- H2: Como usuario final quiero que dos clics seguidos se apliquen los dos y en orden,
  para que lo último que hice sea lo que cuente.
- H3: Como operadora quiero enterarme cuando se descartan eventos y poder reprocesarlos
  después de corregir la causa, para no perder interacciones.
- H4: Como operadora quiero reconstruir los gustos de todos desde Postgres, para
  recuperarme si Redis pierde sus datos.

## Requisitos funcionales (EARS)

### Procesamiento de eventos

- RF-1: CUANDO se publique un evento de interacción (marcar o quitar favorito, marcar o
  quitar dislike, película vista), EL SISTEMA lo aplicará a ese usuario.
- RF-2: EL SISTEMA aplicará los eventos de un mismo usuario en el orden en que se
  publicaron.
- RF-3: EL SISTEMA procesará en paralelo los eventos de usuarios distintos.
- RF-4: SI un evento se entrega más de una vez, ENTONCES EL SISTEMA lo aplicará una sola vez.
- RF-5: EL SISTEMA guardará cada interacción (favoritos, dislikes e historial de vistas) en
  Postgres en la misma transacción que actualiza el estado de gustos del usuario.
- RF-6: EL SISTEMA dará un evento por procesado solo después de que su efecto quede
  guardado en Postgres.
- RF-7: EL SISTEMA correrá como un servicio que arranca con el resto del sistema y se
  reinicia solo si se cae; si la operadora lo detiene, queda detenido (D-30).
- RF-8: CUANDO el servicio se reinicie, EL SISTEMA retomará los eventos que quedaron sin
  procesar antes de los nuevos.

### Modelo de gustos

- RF-9: CUANDO un usuario marque una película como favorita, EL SISTEMA le quitará el
  dislike a esa película, si lo tenía (D-03).
- RF-10: CUANDO un usuario marque dislike en una película, EL SISTEMA le quitará el
  favorito a esa película, si lo tenía (D-03).
- RF-11: EL SISTEMA calculará el vector de gustos con estos pesos: favorito +2.0, vista
  reciente +0.5 y dislike −0.5 (D-11).
- RF-12: EL SISTEMA contará una película que es favorita y vista reciente solo como
  favorita.
- RF-13: EL SISTEMA contará como vistas recientes las últimas 50 películas distintas que
  vio el usuario (D-11).
- RF-14: CUANDO un usuario vuelva a ver una película que ya está entre sus vistas
  recientes, EL SISTEMA la pondrá como la más reciente sin contarla dos veces.
- RF-15: MIENTRAS un usuario no tenga favoritos ni vistas recientes con vector, EL SISTEMA
  no le asignará vector de gustos, aunque tenga dislikes.
- RF-16: EL SISTEMA no contará en el vector de gustos las películas que todavía no tienen
  vector.
- RF-17: CUANDO la ingesta pida recalcular a los usuarios que marcaron una película que
  recibió vector nuevo, EL SISTEMA recalculará sus vectores de gustos (D-06).
- RF-18: CUANDO cambie el vector de gustos de un usuario, EL SISTEMA lo publicará para el
  servicio de lectura.
- RF-19: CUANDO un usuario se quede sin favoritos ni vistas recientes con vector, EL
  SISTEMA retirará su vector publicado.

### Fallos

- RF-20: SI un evento falla, ENTONCES EL SISTEMA lo reintentará con espera creciente, sin
  aplicar antes los eventos posteriores de ese usuario.
- RF-21: SI un evento falla, ENTONCES EL SISTEMA seguirá procesando los eventos de los
  demás usuarios.
- RF-22: SI un evento falla 5 veces, ENTONCES EL SISTEMA lo apartará en descartados y
  seguirá con los eventos posteriores de ese usuario (D-05).
- RF-23: EL SISTEMA contará los intentos de un evento aunque el servicio se reinicie
  entre un intento y otro.
- RF-24: SI un evento está mal formado, ENTONCES EL SISTEMA lo apartará en descartados sin
  reintentarlo.
- RF-25: SI un evento se refiere a una película o a un usuario que no existe, ENTONCES EL
  SISTEMA lo apartará en descartados sin reintentarlo (D-24).
- RF-26: EL SISTEMA guardará con cada evento descartado el motivo y el momento en que se
  descartó.

### Avisos

- RF-27: CUANDO se descarten eventos, EL SISTEMA enviará un aviso por Telegram con la
  cantidad de eventos descartados y el motivo más frecuente (D-22).
- RF-28: EL SISTEMA enviará como máximo un aviso de descartados cada 15 minutos y sumará
  en el siguiente aviso los descartados de ese intervalo (D-23).
- RF-29: SI el aviso no se puede enviar, ENTONCES EL SISTEMA lo registrará en el log y
  seguirá procesando.

### Reproceso y reconstrucción

- RF-30: CUANDO la operadora lo ordene, EL SISTEMA volverá a procesar los eventos
  descartados (D-22).
- RF-31: SI al reprocesar un evento descartado el usuario ya tiene un evento posterior
  aplicado sobre esa misma película, ENTONCES EL SISTEMA no lo aplicará, lo registrará
  como superado y lo sacará de descartados (D-25).
- RF-32: SI un evento reprocesado vuelve a fallar, ENTONCES EL SISTEMA lo dejará en
  descartados con el motivo nuevo.
- RF-33: CUANDO la operadora lo ordene, EL SISTEMA reconstruirá el vector de gustos de
  todos los usuarios desde Postgres, sin depender de lo que haya en Redis, y retirará los
  vectores publicados de usuarios que ya no existen (D-29).
- RF-34: MIENTRAS se reconstruyen los gustos, EL SISTEMA seguirá procesando eventos sin
  que una reconstrucción y un evento del mismo usuario se mezclen.

## Requisitos no funcionales

- RNF-1 (frescura): el 95 % de los eventos se refleja en el vector publicado en 2 segundos
  o menos desde que se publica (p95 ≤ 2 s), medido con una prueba de carga (D-21): en
  operación normal, sobre los eventos aplicados con éxito y hasta que el vector está en
  Redis, con 200 eventos por segundo durante 60 s entre 1 000 usuarios de prueba (D-31).
- RNF-2 (concurrencia): ningún reintento ni pausa usa una espera fija; los límites de
  conexiones y de eventos por lote son explícitos (constitución #3).
- RNF-3 (consistencia): el vector que resulta de aplicar los eventos uno a uno es igual,
  con tolerancia de 1e-9 por componente, al que resulta de recalcular desde cero.
- RNF-4 (seguridad): el token de Telegram nunca aparece en logs, en descartados ni en los
  avisos.

## Casos límite

- Mismo evento entregado dos veces (reinicio entre guardar y confirmar): se aplica una
  vez (RF-4).
- Dos eventos del mismo usuario en el mismo lote: se aplican en orden (RF-2).
- El servicio se cae después de guardar en Postgres y antes de publicar el vector: el
  evento se vuelve a entregar, no se aplica dos veces y el vector se publica (RF-4, RF-18).
- Quitar un favorito que no existía o marcar dos veces el mismo: no cambia nada.
- Usuario con solo dislikes: no tiene vector de gustos (RF-15).
- Película vista 51 películas distintas atrás: sale de las vistas recientes (RF-13).
- Eventos de una película sin vector: se guardan como interacción y cuentan cuando la
  película recibe su vector (RF-16, RF-17).
- Postgres caído: los eventos fallan, se reintentan y, tras 5 intentos, se descartan con
  un único aviso agrupado (RF-22, RF-28).
- Una vista reprocesada desde descartados cuenta como la vista más reciente.
- Redis pierde sus datos: la reconstrucción vuelve a publicar todos los vectores (RF-33).

## Fuera de alcance

- Publicar los eventos y validar las peticiones (spec 003), incluido guardar como
  favoritos las películas del onboarding (D-08).
- Leer el vector y recomendar (spec 004).
- Cambiar los pesos o la fórmula de Rocchio (D-11).
- Cambiar el número de particiones de eventos (D-04).
- Borrar historial o cuentas de usuario.
- Métricas y tableros de observabilidad (se tratan con CI y observabilidad).

## Criterios de finalización

- Todos los RF con al menos un test en verde; suite completa y lint en verde.
- El servicio del worker en el compose, verificado de punta a punta con eventos reales en
  la base de desarrollo.
- Prueba de carga que muestre p95 ≤ 2 s (RNF-1).
- Un aviso de Telegram recibido al forzar descartados.
- Un reproceso de descartados verificado, incluido un evento superado.

## Decisiones

Tomadas en la entrevista del 2026-11-22: D-21 a D-25 en `decisions.md`. D-26 y D-27
se ratificaron al aprobar la spec. Se aplican además
D-03, D-04, D-05, D-06 y D-11.

## Decisiones a ratificar / dudas abiertas

Comportamientos que el código ya tiene y que nadie decidió (→ `decisions.md`):

- D-26 (ratificada el 2026-11-22): la hora de una vista es el momento en que se publica el evento, no
  una hora enviada por el cliente.
- D-27 (ratificada el 2026-11-22): cada partición guarda como máximo un millón de eventos
  aproximadamente; si el worker estuviera detenido tanto tiempo que se supere, los más
  viejos se borrarían sin procesar.

## Estado de implementación al redactar

Tabla histórica: describe el código cuando se redactó la spec. El estado al cerrar está
en el apéndice.

| RF | Estado |
|---|---|
| RF-1 a RF-6, RF-9 a RF-16, RF-18, RF-19, RF-21, RF-24, RNF-3 | Implementado con test |
| RF-17, RF-33, RF-34 | Implementado; el recálculo tiene test (`test_rebuild_counts_a_movie_that_got_its_vector_later`), la reconstrucción completa y la exclusión con eventos no |
| RF-8 | Implementado sin test (lee primero los pendientes al arrancar) |
| RF-20 | Parcial: reintenta, pero con una pausa fija de 1 s (choca con la constitución #3) |
| RF-22 | Parcial: descarta a los 5 intentos, pero cuenta los intentos en memoria |
| RF-23 | Falta: un reinicio pone los intentos en cero |
| RF-25 | Falta: hoy se reintenta 5 veces |
| RF-26 | Parcial: guarda el motivo, no la hora |
| RF-7, RF-27 a RF-32, RNF-1, RNF-4 | Falta |

## Apéndice: trazabilidad RF → prueba

Estado al cerrar (2026-12-06): suite completa en verde (146 tests) y ruff sin errores. Tests en
`services/recsys/tests/`. Primera spec con el harness de tres capas: casos desde la spec
(capa 2) al empezar los bloques F y G, y mutación con mutmut (capas 1 y 3) al cerrarlos.

| Requisito | Test | Verificación real |
|---|---|---|
| RF-1 | `test_worker.py`: `test_events_update_tables_state_and_redis`, `test_worker_loop_consumes_published_events` | T16, T17: 12 000 eventos aplicados por el servicio |
| RF-2 | `test_worker.py`: `test_order_within_a_user_is_kept`, `test_later_events_of_a_failing_user_wait_behind_it_and_keep_their_order` | — |
| RF-3 | `test_worker.py`: `test_many_users_in_one_batch_are_processed_concurrently_and_correctly` | — |
| RF-4 | `test_worker.py`: `test_redelivered_events_are_not_counted_twice` | — |
| RF-5 | `test_worker.py`: `test_events_update_tables_state_and_redis`, `test_the_last_event_per_movie_is_recorded_with_the_interaction`, `test_a_failed_transaction_records_no_last_event` | — |
| RF-6 | `test_worker.py`: `test_a_failing_event_is_retried_then_dead_lettered_and_later_events_still_apply`, `test_a_failing_user_does_not_hold_back_others_in_its_partition` | — |
| RF-7 | Sin test automático | T16: arranca con el compose, vuelve solo tras una caída real (Redis detenido), se apaga limpio con SIGTERM y queda detenido con `docker compose stop` (D-30) |
| RF-8 | `test_worker.py`: `test_pending_events_are_applied_before_new_ones_after_a_restart` | T16: tras la caída procesó sin dejar pendientes |
| RF-9, RF-10 | `test_rocchio.py`: `test_favorite_and_dislike_are_mutually_exclusive` | — |
| RF-11 | `test_rocchio.py`: `test_favorites_and_recent_watches_use_original_weights`, `test_dislikes_apply_once_an_anchor_exists` | — |
| RF-12 | `test_rocchio.py`: `test_favorites_and_recent_watches_use_original_weights` | — |
| RF-13 | `test_rocchio.py`: `test_window_evicts_the_oldest_distinct_movie` | — |
| RF-14 | `test_rocchio.py`: `test_repeated_watches_count_once` | — |
| RF-15 | `test_rocchio.py`: `test_dislikes_are_ignored_without_positive_anchors` | — |
| RF-16 | `test_rocchio.py`: `test_movies_without_embedding_do_not_count` | — |
| RF-17 | `test_worker.py`: `test_rebuild_counts_a_movie_that_got_its_vector_later`, `test_a_movie_that_gets_its_vector_recounts_everyone_who_marked_it`, `test_a_movie_that_gets_its_vector_counts_with_its_weight_for_each_kind_of_mark` | — |
| RF-18 | `test_worker.py`: `test_events_update_tables_state_and_redis` | T18: `taste:*` publicado por el servicio |
| RF-19 | `test_worker.py`: `test_removing_the_last_favorite_clears_the_redis_vector` | T16: vector retirado tras quitar el favorito |
| RF-20 | `test_retry.py`: `test_the_delay_doubles_with_each_attempt`, `test_the_delay_has_a_ceiling`, `test_the_delay_varies_between_half_and_the_full_step`; `test_worker.py`: `test_later_events_of_a_failing_user_wait_behind_it_and_keep_their_order` | — |
| RF-21 | `test_worker.py`: `test_a_failing_user_does_not_hold_back_others_in_its_partition`, `test_the_running_loop_keeps_serving_other_users_while_one_waits` | — |
| RF-22 | `test_worker.py`: `test_a_failing_event_is_retried_then_dead_lettered_and_later_events_still_apply`, `test_a_user_with_nothing_left_pending_stops_waiting` | — |
| RF-23 | `test_retry.py`: `test_attempts_are_counted_in_redis_and_survive_a_new_log`; `test_worker.py`: `test_attempts_keep_counting_after_the_worker_restarts` | — |
| RF-24 | `test_worker.py`: `test_malformed_entries_go_to_the_dead_letter_stream`, `test_every_dead_letter_records_reason_attempts_and_time` | — |
| RF-25 | `test_worker.py`: `test_events_with_a_missing_user_or_movie_are_dead_lettered_at_once` | T18: dos películas inexistentes descartadas al primer intento |
| RF-26 | `test_dead_letters.py`: `test_the_entry_keeps_the_event_and_adds_reason_time_and_attempts`; `test_worker.py`: `test_every_dead_letter_records_reason_attempts_and_time` | — |
| RF-27 | `test_dead_letter_alerts.py`: `test_the_alert_text_has_the_total_and_the_most_frequent_reason`, `test_dead_letters_of_one_batch_produce_one_alert`; `test_worker.py`: `test_dead_letters_alert_once_and_a_failed_alert_never_stops_the_worker` | T18: aviso real recibido por la usuaria (12:45 UTC, 2 descartados) |
| RF-28 | `test_dead_letter_alerts.py`: `test_dead_letters_during_the_interval_arrive_in_the_next_alert`, `test_two_workers_sharing_redis_send_a_single_alert` | T18: los descartados del intervalo salieron juntos en el aviso de las 13:00 UTC (7 eventos) |
| RF-29 | `test_dead_letter_alerts.py`: `test_an_alert_that_cannot_be_sent_keeps_its_count_for_the_next_one`, `test_a_send_that_raises_does_not_escape`; `test_worker.py`: `test_dead_letters_alert_once_and_a_failed_alert_never_stops_the_worker` | — |
| RF-30 | `test_worker.py`: `test_replay_republishes_a_dead_letter_that_then_applies`, `test_replay_keeps_malformed_entries_and_dry_run_changes_nothing`, `test_replay_only_takes_the_dead_letters_that_existed_when_it_started` | T18: `--replay` y `--dry-run` en el servicio; el republicado se aplicó |
| RF-31 | `test_worker.py`: `test_replay_skips_an_event_superseded_by_a_later_one`, `test_the_last_event_per_movie_is_recorded_with_the_interaction`; `test_migrations.py`: `test_last_event_per_movie_table_is_keyed_by_user_and_movie` | T18: un descartado superado se saltó |
| RF-32 | `test_worker.py`: `test_a_replayed_event_that_fails_again_is_dead_lettered_with_the_new_reason` | T18: los republicados sin referencia volvieron a descartados |
| RF-33 | `test_worker.py`: `test_rebuild_republishes_every_vector_from_postgres_and_retires_stale_ones`, `test_rebuild_removes_vectors_of_users_that_no_longer_exist`, `test_rebuild_leaves_keys_that_are_not_taste_vectors_alone`, `test_rebuild_keeps_recent_watches_and_waits_for_the_users_lock` | — |
| RF-34 | `test_worker.py`: `test_events_and_a_rebuild_of_the_same_user_never_interleave`, `test_rebuild_keeps_recent_watches_and_waits_for_the_users_lock` | — |
| RNF-1 | `test_worker.py`: `test_every_applied_event_records_its_latency` | T17: p95 332 ms con 200 eventos/s durante 60 s entre 1 000 usuarios (D-31) |
| RNF-2 | `test_retry.py`: tests de la espera; `test_worker.py`: `test_rebuild_never_runs_more_users_at_once_than_its_limit` | `grep asyncio.sleep` sin resultados en `worker.py`, `retry.py` y `dead_letters.py` |
| RNF-3 | `test_rocchio.py`: `test_incremental_matches_full_recompute`; `test_worker.py`: `test_events_and_a_rebuild_of_the_same_user_never_interleave` | T17: 20 de 20 usuarios iguales al recálculo |
| RNF-4 | `test_dead_letters.py`: `test_the_error_is_cut_and_never_carries_secrets`; `test_worker.py`: `test_dead_letters_alert_once_and_a_failed_alert_never_stops_the_worker` | T19: ningún secreto de `.env` en el log del worker ni en `events:dead`; la URL de Telegram aparece como `/bot***` |

RF-7 no tiene test automático: el servicio se verificó en ejecución real (T16). Es una
excepción al criterio «todos los RF con al menos un test», como RF-6 y RF-7 en la spec 001.

Quedaron sin test, por decisión de la usuaria (T15), ocho casos menores de la capa 2:
evento duplicado o publicado durante una reconstrucción, otro usuario que no espera a la
reconstrucción, 1e-9 en RF-34, cero usuarios, la ventana de 50 recalculada en la
reconstrucción y el borde 50/51 con una vista repetida.
