# Tareas: Spec 002, worker de gustos

Estado: COMPLETADA · 20/20 · deriva de `spec.md` y `plan.md` de esta carpeta.

Orden: esquema → reintentos → descartes → avisos → reproceso → reconstrucción y tests de
lo ya implementado → servicio y medición → cierre. Dentro de cada tarea, el test va antes
que el código (skill `tdd-enforcer`). Ningún bloque se da por hecho sin su verificación en
verde.

Comandos: desde `services/recsys/`, `uv run pytest` y `uvx ruff check src tests`; desde
`services/`, `docker compose …`.

---

## Bloque A: esquema

- [x] **T1: Migración `user_movie_last_event`**
  `20261122000003_user_movie_last_event.sql` con la tabla del plan §3.2 y su `down`.
  RF: RF-31 (plan §3.2).
  Hecho cuando: `migrate up`, `migrate rollback` y `migrate up` terminan sin error sobre la
  base de desarrollo, la tabla existe al final y `test_migrations.py` sigue en verde.
  Evidencia (2026-11-22): test nuevo
  `test_last_event_per_movie_table_is_keyed_by_user_and_movie`, en rojo antes de la
  migración (`relation "user_movie_last_event" does not exist`) y en verde después. Sobre
  la base de desarrollo: up → tabla presente; rollback → ausente; up → presente;
  `migrate status` → Applied 3, Pending 0; `movies` sigue con 526 filas. Suite: 107
  passed (las 2 advertencias son de `google-genai`); ruff sin errores.

- [x] **T2: El worker registra el último evento por película**
  `apply_user_events` hace upsert en `user_movie_last_event` dentro de la misma transacción.
  RF: RF-5, RF-31.
  Hecho cuando: un test aplica dos eventos sobre la misma película y la fila guarda el
  identificador del segundo; un evento que hace fallar la transacción no deja fila.
  Evidencia (2026-11-22): `record_interaction` hace el upsert en la misma conexión y
  transacción. Tests nuevos en `tests/test_worker.py`:
  `test_the_last_event_per_movie_is_recorded_with_the_interaction` (en rojo antes del
  código, en verde después) y `test_a_failed_transaction_records_no_last_event` (ya pasaba
  antes porque no se escribía nada; queda como guarda de que la fila no sobrevive a un
  rollback).

- [x] **T3: Verificación del bloque A**
  Hecho cuando: suite completa y ruff en verde.
  Evidencia (2026-11-22): 109 passed; ruff sin errores.

## Bloque B: reintentos por usuario

- [x] **T4: Espera creciente e intentos persistentes (`retry.py`)**
  Función de espera (base 0.5 s, se duplica, tope 30 s, variación aleatoria inyectable) y
  registro de intentos en `worker:attempts:{partición}` (`HINCRBY`, borrar al confirmar).
  RF: RF-20, RF-23, RNF-2.
  Hecho cuando: tests de unidades muestran que la espera crece, respeta el tope y varía; un
  test de integración cuenta 2 intentos, crea otro objeto de registro y lee 2.
  Evidencia (2026-11-22): `src/recsys/retry.py` (`backoff_delay`, `AttemptLog`) y
  `tests/test_retry.py`, 4 tests, en rojo antes del módulo y en verde después.

- [x] **T5: Apartar solo al usuario que falló**
  `TasteWorker` deja de frenar la partición: aparta al usuario hasta `reintentar_en`, sigue
  leyendo eventos nuevos, deja pendientes los del usuario apartado y relee pendientes
  paginando cuando vence el plazo. Se quita `RETRY_DELAY_SECONDS` y el `asyncio.sleep`.
  RF: RF-2, RF-20, RF-21, RF-22, RF-23.
  Hecho cuando: tests nuevos en verde: (a) un usuario que falla no retrasa a otro de la
  misma partición; (b) los eventos posteriores del usuario que falla se aplican después del
  que falló y en orden; (c) al quinto intento el evento va a descartados y los posteriores
  se aplican; (d) los intentos siguen contando tras recrear el worker. El test actual
  `test_a_failing_event_is_retried_then_dead_lettered_and_later_events_still_apply` sigue
  en verde.
  Evidencia (2026-11-22): tests nuevos en `tests/test_worker.py`:
  (a) `test_a_failing_user_does_not_hold_back_others_in_its_partition` y
  `test_the_running_loop_keeps_serving_other_users_while_one_waits` (el bucle completo, con
  un usuario apartado 60 s);
  (b) `test_later_events_of_a_failing_user_wait_behind_it_and_keep_their_order`;
  (d) `test_attempts_keep_counting_after_the_worker_restarts`. Además,
  `test_a_user_with_nothing_left_pending_stops_waiting`: al repasar el código se vio que
  un usuario cuyo único evento se descartaba quedaba como «reintentar ya» sin pendientes,
  y el bucle releería los pendientes sin fin; el test falló y se corrigió.
  El test existente sigue en verde con un cambio: sus relecturas de pendientes pasan
  `retrying=True`, porque ahora una relectura es un reintento explícito. El fallo
  provocado es por evento, no por usuario, para que un evento posterior aplicado solo
  pudiera tener éxito y delatar un desorden.
  Verificado rompiendo el código a propósito (sobre una copia, restaurada después):
  aplicar a los usuarios apartados hace fallar (b); frenar la partición con una espera
  hace fallar el test del bucle; contar los intentos en memoria hace fallar (d).

- [x] **T6: Pendientes primero al arrancar**
  RF: RF-8.
  Hecho cuando: un test deja eventos entregados sin confirmar, publica eventos nuevos,
  arranca un worker nuevo y comprueba que los pendientes se aplicaron antes.
  Evidencia (2026-11-22): `test_pending_events_are_applied_before_new_ones_after_a_restart`.
  Comportamiento ya implementado: se verificó quitando la lectura de pendientes al
  arrancar, y el test falló.

- [x] **T7: Verificación del bloque B**
  Hecho cuando: suite y ruff en verde, y
  `grep -n "asyncio.sleep" src/recsys/worker.py src/recsys/retry.py` no devuelve nada.
  Evidencia (2026-11-22): 119 passed; ruff sin errores; el grep no devuelve nada y
  `RETRY_DELAY_SECONDS` ya no existe.

## Bloque C: descartes

- [x] **T8: Formato del descartado (`dead_letters.py`)**
  Campos `reason`, `error` (500 caracteres, pasado por `redact`), `attempts` y `dead_at`
  (plan §3.3) en los tres caminos: mal formado, referencia inexistente y agotado.
  RF: RF-24, RF-26, RNF-4.
  Hecho cuando: tests comprueban los campos en los tres caminos y que un error con un token
  de Telegram de ejemplo queda tapado.
  Evidencia (2026-11-22): `src/recsys/dead_letters.py` y `tests/test_dead_letters.py`
  (3 tests, en rojo antes del módulo); `test_every_dead_letter_records_reason_attempts_and_time`
  en `tests/test_worker.py` cubre mal formado y agotado, y el test de T9 cubre referencia
  inexistente. `redact` (en `logs.py`) suma un patrón para la contraseña de las URLs de
  conexión (`postgres://usuario:***@…`), que antes no tapaba; el texto se tapa antes de
  recortarlo, así que no queda ni un trozo de secreto.

- [x] **T9: Referencias inexistentes sin reintentos**
  Consulta por lote de usuarios y películas existentes antes de la transacción;
  `ForeignKeyViolationError` también cuenta como `missing_reference`.
  RF: RF-25.
  Hecho cuando: tests con usuario inexistente, película inexistente y un `favorite_off` de
  película inexistente: cada uno va a descartados al primer intento con `missing_reference`,
  y los demás eventos de ese usuario se aplican.
  Evidencia (2026-11-22): `test_events_with_a_missing_user_or_movie_are_dead_lettered_at_once`
  (en rojo antes del código). Dos tests que usaban una película inexistente para provocar
  fallos pasan a provocarlos con `fail_on`, porque ahora esa película se descarta de una vez.
  Cambio respecto del plan §4.3: un `ForeignKeyViolationError` (la referencia desaparece
  entre la consulta y la escritura) no se descarta de inmediato, se reintenta como
  cualquier fallo. En el reintento, la consulta previa encuentra la referencia faltante y
  descarta el evento correcto. Descartar al recibir el error podía apartar al primer
  evento del usuario aunque el culpable fuera otro del mismo lote.

- [x] **T10: Verificación del bloque C**
  Hecho cuando: suite y ruff en verde.
  Evidencia (2026-11-22): 124 passed; ruff sin errores.

## Bloque D: avisos

- [x] **T11: Avisos agrupados**
  Contadores en `worker:dead:pending`, `SET NX PX` sobre `worker:dead:cooldown`, tarea que
  espera el vencimiento con `wait_for` y devolución de contadores si Telegram falla. Texto
  del plan §3.6. Reloj y envío inyectables.
  RF: RF-27, RF-28, RF-29, RNF-4.
  Hecho cuando: tests en verde: (a) tres descartes en el intervalo producen un aviso con
  total 3 y el motivo más frecuente; (b) los descartes del intervalo llegan en el siguiente
  aviso; (c) con dos objetos de aviso compartiendo Redis se envía uno solo; (d) un envío
  fallido no corta el procesamiento, se registra sin el token y la cantidad pasa al
  siguiente aviso.
  Evidencia (2026-11-22): `DeadLetterAlerts` y `format_dead_letter_alert` en
  `src/recsys/dead_letters.py`; `tests/test_dead_letter_alerts.py` (6 tests, en rojo antes
  del código) cubre (a), (b) con un intervalo de 0.3 s y la tarea de espera, (c) y (d), más
  un envío que lanza una excepción. En `tests/test_worker.py`,
  `test_dead_letters_alert_once_and_a_failed_alert_never_stops_the_worker` usa el
  `send_alert` real con una red que siempre falla: el lote se procesa, la cantidad queda
  para el siguiente aviso y el log no contiene el token.
  Detalles de implementación: el worker suma los descartes de un lote y envía al terminar
  ese lote, así una caída de Postgres que descarta muchos eventos juntos da un solo aviso
  con todos. Sin token o chat de Telegram configurados, el worker no crea avisos y lo dice
  una vez en el log. El texto dice «since the last alert» en vez de «in the last 15 min»
  (plan §3.6 ajustado), porque el primer aviso sale enseguida y no cubre 15 minutos.

- [x] **T12: Verificación del bloque D**
  Hecho cuando: suite y ruff en verde.
  Evidencia (2026-11-22): 131 passed; ruff sin errores.

## Bloque E: reproceso

- [x] **T13: Comando `--replay` y `--dry-run`**
  Recorre `events:dead` por páginas; deja los mal formados; borra los superados
  (`user_movie_last_event` posterior a `source_id`) registrándolos en el log; republica y
  borra el resto en una transacción de Redis; imprime el resumen.
  RF: RF-30, RF-31, RF-32.
  Hecho cuando: tests en verde: (a) un descartado se republica, se aplica y sale de
  descartados; (b) uno superado no se aplica y sale de descartados; (c) uno mal formado se
  queda; (d) uno que vuelve a fallar queda en descartados con el motivo nuevo; (e)
  `--dry-run` no cambia nada.
  Evidencia (2026-11-29): `replay_dead_letters` en `src/recsys/dead_letters.py` y las
  opciones `--replay` y `--dry-run` en `worker.py`. Cuatro tests en `tests/test_worker.py`:
  (a) `test_replay_republishes_a_dead_letter_that_then_applies`, (b)
  `test_replay_skips_an_event_superseded_by_a_later_one`, (c) y (e)
  `test_replay_keeps_malformed_entries_and_dry_run_changes_nothing` y (d)
  `test_a_replayed_event_that_fails_again_is_dead_lettered_with_the_new_reason`. Fallan
  con la función desactivada (`ImportError`) y pasan con ella. El test (a) falló una vez
  por un error del propio test: no daba la vuelta del bucle que, tras descartar el último
  pendiente de un usuario, lo deja de apartar; se agregó esa vuelta.

- [x] **T14: Verificación del bloque E**
  Hecho cuando: suite y ruff en verde.
  Evidencia (2026-11-29): 135 passed, ninguno saltado (con Postgres, Redis y Qdrant
  levantados); ruff sin errores.

## Bloque F: reconstrucción

- [x] **T15: Reconstrucción completa con límite**
  `rebuild_users` con semáforo del tamaño del pool. Tests de lo ya implementado.
  RF: RF-17, RF-33, RF-34, RNF-3.
  Hecho cuando: tests en verde: (a) con las claves `taste:*` borradas, `--rebuild` las
  vuelve a publicar todas, iguales al recálculo; (b) un lote de eventos y una
  reconstrucción del mismo usuario lanzados a la vez dan el mismo vector que recalcular
  desde cero (tolerancia 1e-9); (c) nunca hay más tareas simultáneas que el límite;
  (d) el vector de un usuario que ya no existe se borra de Redis, y el de un usuario creado
  durante la reconstrucción no (D-29).
  Evidencia (2026-11-29): `rebuild_users` con semáforo (`REBUILD_CONCURRENCY = 20`) y
  `rebuild_all` (todos los usuarios, más el borrado de huérfanos, D-29), que usa
  `--rebuild`. Primer bloque con las capas 2 y 3 del harness (subagentes en Sonnet; esta
  sesión no tenía cargados los de `.claude/agents/`, así que se lanzaron como subagentes
  genéricos con el texto de esas definiciones).
  - Capa 2 (`casos-desde-spec`): 20 casos y 8 ambigüedades; una se decidió como D-29 y las
    demás ya las resolvía la spec. Leyó la spec completa, no solo esos RF.
  - Tests del bloque: (a) `test_rebuild_republishes_every_vector_from_postgres_and_retires_stale_ones`;
    (b) `test_events_and_a_rebuild_of_the_same_user_never_interleave`; (c)
    `test_rebuild_never_runs_more_users_at_once_than_its_limit`; (d)
    `test_rebuild_removes_vectors_of_users_that_no_longer_exist`; RF-17:
    `test_a_movie_that_gets_its_vector_recounts_everyone_who_marked_it`. (a), (c) y (d)
    fallaron antes del código.
  - Capa 3 (`rompe-tests`), 125 mutantes en 42 s: 103 detectados y 22 sobrevivientes. El
    hallazgo grave: si la reconstrucción leía el estado sin el usuario, perdía las vistas
    recientes y se saltaba el bloqueo, y ningún test lo notaba, porque el valor esperado
    se calculaba releyendo la misma ventana. La usuaria eligió corregir 4 huecos, con tres
    tests nuevos: `test_rebuild_keeps_recent_watches_and_waits_for_the_users_lock` (pesos
    fijos y bloqueo retenido desde otra conexión),
    `test_rebuild_leaves_keys_that_are_not_taste_vectors_alone` y
    `test_a_movie_that_gets_its_vector_counts_with_its_weight_for_each_kind_of_mark`.
    Repetida la mutación: 105 detectados y 20 sobrevivientes, todos equivalentes. El que
    la capa 3 dio como débil (recorrer Redis sin el filtro `taste:*`) también lo es, porque
    se borra la clave reconstruida `taste:<n>`, nunca la encontrada.
  - Quedan sin test, por decisión de la usuaria, 8 casos menores de la capa 2: evento
    duplicado o publicado durante una reconstrucción, otro usuario que no espera, 1e-9 en
    RF-34, cero usuarios, ventana de 50 recalculada y el borde 50/51 con una vista repetida.
  - Al probarla se corrigió `scripts/mutate.ps1`: con `powershell -File`, varias opciones
    de `-Only` llegaban como un solo texto con comas.
  Suite: 143 passed; ruff sin errores.

## Bloque G: servicio y medición

- [x] **T16: Servicio `worker` en el compose**
  Plan §5. Apagado limpio con `SIGTERM`.
  RF: RF-7.
  Hecho cuando: `docker compose up -d worker` lo deja corriendo; `docker compose kill -s
  SIGTERM worker` lo detiene sin errores en el log; tras `docker compose restart worker`
  vuelve a consumir.
  Evidencia (2026-12-06): servicio `worker` en `services/docker-compose.yml`
  (`restart: unless-stopped`, D-30). Capa 2: 15 casos y 6 ambigüedades; dos ya las
  resolvían la spec y la constitución, y la usuaria decidió D-30 y D-31. Verificado contra
  el compose con un usuario temporal `smoke-*`: procesa un evento real; con SIGTERM sale
  con código 0 y sin errores; al detener Redis se cae con `ConnectionError`, Docker lo
  reinicia y al volver Redis procesa dos eventos sin dejar pendientes; con
  `docker compose stop` queda detenido. `docker kill` no sirve para simular una caída:
  Docker lo cuenta como detención manual.
  Incidente: el primer script de verificación borró el usuario temporal con un evento
  todavía pendiente; el worker lo descartó (`missing_reference`) y envió un aviso real de
  Telegram a la usuaria (12:23 UTC). Confirmó de paso que el log guarda la URL como
  `/bot***`, sin el token (RNF-4). Esa entrada sigue en `events:dead` de desarrollo.

- [x] **T17: Latencia medida y prueba de carga**
  El worker guarda la latencia de cada evento aplicado en `worker:latency_ms`;
  `scripts/load_worker.py` crea usuarios `loadtest-*`, publica a ritmo fijado, muestra p50,
  p95 y p99 y borra sus usuarios.
  RF: RNF-1.
  Hecho cuando: un test comprueba que la latencia se registra; el script, contra el
  servicio del compose, muestra p95 ≤ 2 s a 200 eventos por segundo durante 60 s entre
  1 000 usuarios, con ráfagas del mismo usuario (D-31); una muestra de usuarios coincide
  con el recálculo desde cero (RNF-3); y al terminar no queda ningún usuario `loadtest-*`.
  Evidencia (2026-12-06): el worker guarda en `worker:latency_ms` la latencia de cada
  evento aplicado con éxito (`test_every_applied_event_records_its_latency`, en rojo antes
  del código). `scripts/load_worker.py` contra el servicio del compose: 12 000 eventos en
  60.0 s entre 1 000 usuarios, 12 000 aplicados; latencia p50 70 ms · **p95 332 ms** · p99
  510 ms · máx. 776 ms (RNF-1: OK); muestra RNF-3: 20 de 20 usuarios iguales al recálculo.
  Limpieza: 0 usuarios `loadtest-*`, 0 vectores de prueba en Redis, sin descartados ni
  avisos nuevos. Capa 3: mutación de `_record_latency`, 14 detectados y 4 sobrevivientes,
  todos equivalentes (si el pipeline es transaccional o no, y el tope de la lista ±1 o 2,
  que ningún requisito fija); no hizo falta el subagente. Suite: 144 passed; ruff sin
  errores.

## Bloque H: cierre

- [x] **T18: Verificación real de punta a punta**
  Con el servicio del compose y la base de desarrollo: eventos reales cambian `taste:*`; se
  fuerzan descartados (película inexistente) y llega un aviso de Telegram; un reproceso
  republica uno y salta uno superado.
  RF: criterios de finalización.
  Hecho cuando: las tres cosas quedan anotadas aquí con su evidencia y la usuaria confirma
  que recibió el aviso.
  Evidencia (2026-12-06), con el servicio del compose y un usuario temporal `e2e-*` ya
  borrado: un evento real publicó `taste:*`; dos descartados forzados (películas
  inexistentes, en un mismo lote) se descartaron al primer intento y salió un aviso a las
  12:45 UTC, que la usuaria recibió; el reproceso saltó un descartado superado y aplicó el
  otro (favoritos de `2` a `2,3`); `--dry-run` no cambió nada.
  Dos hallazgos, corregidos con TDD:
  - `--replay` podía volver a tomar los descartados que el worker generaba mientras él
    recorría la lista (dry-run 4, real 5). Ahora solo toma los que existían al empezar:
    `test_replay_only_takes_the_dead_letters_that_existed_when_it_started`, en rojo con 3
    en vez de 2. Repetido en el servicio: dry-run y real, 3 y 3.
  - La usuaria recibió los avisos y no entendía qué decían. Se reescribieron en español
    (D-32): qué pasó y a qué hora, motivo en palabras, un ejemplo de usuario y película,
    que no se perdió nada y el comando para reprocesar. Tests de
    `tests/test_dead_letter_alerts.py` actualizados y dos nuevos (singular, y ejemplo que
    se conserva si falla el envío). El aviso de las 13:00 UTC, con los 7 descartados que
    los reprocesos volvieron a generar (RF-28, RF-32), salió ya con el texto nuevo
    (Telegram respondió 200 OK).

- [x] **T19: Revisión de secretos**
  RF: RNF-4.
  Hecho cuando: `docker compose logs worker` y `XRANGE events:dead - +` no contienen el
  token de Telegram ni contraseñas (búsqueda sin imprimir los valores).
  Evidencia (2026-12-06): búsqueda literal, sin imprimirlos, de los valores de
  `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `POSTGRES_PASSWORD`, `GEMINI_API_KEY` y
  `TMDB_API_KEY` en el log del worker (con la petición real del aviso de las 13:00) y en
  las 57 líneas de `events:dead`: 0 coincidencias en todos. 0 URLs con contraseña visible;
  la URL de Telegram aparece como `/bot***/`. Nota: recrear el contenedor borra su log, así
  que la búsqueda se hizo después del último aviso.

- [x] **T20: Trazabilidad y estado**
  Hecho cuando: el apéndice de `spec.md` lista cada RF y RNF con su test o verificación
  real, y `spec.md`, este archivo y `specs/README.md` dicen COMPLETADA.
  Evidencia (2026-12-06): apéndice con los 34 RF y 4 RNF; los tests citados existen todos.
  RF-7 queda con verificación real, sin test automático. Suite: 146 passed; ruff sin
  errores.
