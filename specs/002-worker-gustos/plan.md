# Plan: Spec 002, worker de gustos

Estado: APROBADO (2026-11-22) · deriva de `spec.md` (APROBADA 2026-11-22)

## 1. Naturaleza del plan

El worker ya existe (`services/recsys/src/recsys/worker.py`) y cumple el núcleo de la spec:
orden por usuario, idempotencia, transacción por usuario y Rocchio incremental. Este plan
cubre tres cosas:

1. Cerrar las brechas de fallos: espera creciente en vez de la pausa fija de 1 s
   (constitución #3), intentos que sobreviven a un reinicio, descarte inmediato de
   referencias inexistentes y motivo y hora en cada descartado.
2. Implementar lo que falta: servicio en el compose, avisos agrupados, reproceso de
   descartados y prueba de carga.
3. Agregar los tests que faltan (RF-8, reconstrucción completa y su exclusión con eventos).

## 2. Módulos implicados

| Ruta | Cambio |
|---|---|
| `src/recsys/worker.py` | Reintentos por usuario con espera creciente; los demás usuarios de la partición siguen; validación de referencias; descartados con motivo y hora; latencia medida; reconstrucción con límite |
| `src/recsys/retry.py` | **Nuevo.** Cálculo de la espera creciente y registro de intentos en Redis |
| `src/recsys/dead_letters.py` | **Nuevo.** Formato de un descartado, avisos agrupados y reproceso |
| `src/recsys/events.py` | Sin cambios de contrato; se agrega `republish` usado por el reproceso |
| `src/recsys/alerts.py` | Se reutiliza `send_alert`; se agrega el texto del aviso de descartados |
| `src/recsys/config.py` | `worker_batch_size`, `worker_max_connections`, `alert_interval_seconds` (900) |
| `services/postgres/migrations/` | **Nueva** migración: tabla `user_movie_last_event` |
| `services/docker-compose.yml` | **Nuevo** servicio `worker` |
| `services/recsys/scripts/load_worker.py` | **Nuevo.** Prueba de carga (RNF-1) |
| `tests/test_worker.py`, `tests/test_retry.py`, `tests/test_dead_letters.py` | Tests nuevos |

## 3. Modelo de datos y contratos

### 3.1 Eventos (sin cambios)

`events:{user_id % 8}`, campos `user_id`, `movie_id` y `type`
(`favorite_on|favorite_off|dislike_on|dislike_off|watched`). La hora de una vista es la
del identificador del evento en el stream (D-26). Cada partición guarda como máximo
~1 millón de eventos (D-27).

### 3.2 Nueva tabla: último evento por usuario y película

Hace falta para saber, al reprocesar, si un descartado ya fue superado (D-25). Las tablas
actuales no alcanzan: quitar un favorito borra la fila, así que no deja rastro.

```sql
-- migrate:up
CREATE TABLE user_movie_last_event (
    user_id       BIGINT NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    movie_id      BIGINT NOT NULL REFERENCES movies (id) ON DELETE CASCADE,
    last_event_id TEXT   NOT NULL,
    PRIMARY KEY (user_id, movie_id)
);
-- migrate:down
DROP TABLE user_movie_last_event;
```

El worker la actualiza en la misma transacción que aplica el evento (RF-5). Los usuarios
que ya existen no tienen filas: para ellos, un descartado viejo no se considera superado.

### 3.3 Descartados (`events:dead`)

Cada entrada guarda los campos del evento original y además:

| Campo | Ejemplo | Uso |
|---|---|---|
| `source_stream` | `events:3` | De dónde salió |
| `source_id` | `1795000000000-0` | Identificador original, para decidir si fue superado |
| `reason` | `malformed`, `missing_reference`, `failed` | Motivo, para el aviso (RF-26, RF-27) |
| `error` | `ForeignKeyViolationError: ...` | Detalle, recortado a 500 caracteres y pasado por `redact` (RNF-4) |
| `attempts` | `5` | Intentos hechos |
| `dead_at` | `2026-11-22T18:04:11Z` | Momento del descarte (RF-26) |

### 3.4 Claves de Redis nuevas

| Clave | Tipo | Contenido |
|---|---|---|
| `worker:attempts:{partición}` | hash | Identificador del evento → intentos. Se borra el campo al confirmar o descartar el evento |
| `worker:dead:pending` | hash | Descartados aún sin avisar: `total` y un contador por motivo |
| `worker:dead:cooldown` | string con caducidad | Existe mientras no pasaron 15 minutos desde el último aviso |
| `worker:latency_ms` | lista acotada (10 000) | Latencia de cada evento aplicado, para la prueba de carga |

Redis guarda en disco con `appendonly yes` (ya configurado), así que los intentos y los
descartados pendientes de aviso sobreviven a un reinicio del worker y de Redis.

### 3.5 Comandos

```
uv run python -m recsys.worker                   # servicio (lo lanza el compose)
uv run python -m recsys.worker --rebuild         # reconstruye todos los usuarios (RF-33)
uv run python -m recsys.worker --replay          # reprocesa los descartados (RF-30)
uv run python -m recsys.worker --replay --dry-run   # solo informa qué haría
```

El reproceso imprime un resumen: cuántos se republicaron, cuántos fueron superados y
cuántos quedan (los mal formados no se pueden reprocesar).

### 3.6 Aviso por Telegram (texto en inglés, como el de la ingesta)

```
⚠️ Recomendador: 12 interacciones no se pudieron aplicar (12:45 UTC)
Motivo: falló 5 veces, por ejemplo con la base caída (9) · película o usuario inexistente (3)
Ejemplo: usuario 7, película 42
Quedaron guardadas; no se perdió nada.
Cuando corrijas la causa: docker compose exec worker python -m recsys.worker --replay
```

En español por D-32 (excepción a D-01): es un mensaje para la operadora. Cambiado en T18,
cuando la usuaria recibió los avisos en inglés y no se entendían.

## 4. Concurrencia y fallos (constitución #3)

### 4.1 Qué corre en paralelo y qué se serializa

- Una tarea por partición; dentro de un lote, los usuarios se procesan en paralelo.
- Los eventos de un usuario se serializan por dos vías: van siempre a la misma partición, y
  cada transacción toma `pg_advisory_xact_lock(user_id)`. El mismo bloqueo lo toman la
  reconstrucción y el recálculo de la ingesta, así que nunca se mezclan con un evento del
  mismo usuario (RF-34).
- Límites explícitos: pool de Postgres de 20 conexiones (`worker_max_connections`), lotes
  de 200 eventos (`worker_batch_size`) y espera de lectura de 2 s. La reconstrucción pasa
  a procesar los usuarios con un semáforo del tamaño del pool, en vez de lanzar todos a la
  vez como hoy.

### 4.2 Reintentos por usuario (RF-20, RF-21, RNF-2)

Hoy, cuando un usuario falla, la partición entera deja de leer eventos nuevos y espera 1 s
fijo. Así se frenan todos los usuarios de esa partición, no solo el que falló (choca con
RF-21), y la espera fija choca con la constitución #3.

El cambio:

1. Si la transacción de un usuario falla, sus eventos quedan sin confirmar y el usuario
   queda **apartado** hasta un momento `reintentar_en`, guardado en memoria.
2. La partición sigue leyendo eventos nuevos. Los eventos nuevos de un usuario apartado no
   se aplican ni se confirman: quedan pendientes detrás del que falló, así que el orden se
   respeta (RF-2, RF-20).
3. Cuando llega el `reintentar_en` más próximo, la partición relee sus pendientes (cursor
   `0`, paginando por identificador) y procesa solo los usuarios cuyo plazo ya pasó.
4. La espera es creciente con variación aleatoria: base de 0.5 s que se duplica en cada
   intento, con tope de 30 s (aprox. 0.5, 1, 2 y 4 s entre los 5 intentos). Se espera con
   `asyncio.wait_for(stop.wait(), timeout=...)`, así que un apagado no queda bloqueado.

El intento se cuenta en `worker:attempts:{partición}` con `HINCRBY` sobre el primer evento
pendiente del usuario (RF-23). Al quinto fallo, ese evento va a descartados, se confirma y
el usuario se reintenta enseguida con el resto de sus eventos (RF-22).

Al reiniciar, la memoria de usuarios apartados se pierde, pero no hace falta: el worker
relee primero sus pendientes (RF-8) y los intentos ya contados siguen en Redis.

### 4.3 Descarte sin reintentos (RF-24, RF-25)

- **Mal formado**: como hoy, va directo a descartados con motivo `malformed`.
- **Referencia inexistente**: antes de abrir la transacción, una consulta por lote busca
  qué usuarios y qué películas existen (`id = ANY($1)`). Un evento con un usuario o una
  película que no existe va directo a descartados (`missing_reference`) y se confirma; el
  resto de los eventos de ese usuario sigue. Si la referencia desaparece entre la consulta
  y la escritura, Postgres responde con `ForeignKeyViolationError`, que se reintenta como
  cualquier fallo: en el reintento, la consulta previa encuentra la referencia faltante y
  descarta el evento culpable. (Ajustado en T9: descartar al recibir el error podía apartar
  al primer evento del usuario aunque el culpable fuera otro del mismo lote.)

### 4.4 Avisos agrupados (RF-27, RF-28, RF-29)

- Cada descarte suma en `worker:dead:pending` (total y motivo).
- Después de sumar, el worker intenta `SET worker:dead:cooldown NX PX 900000`. Si lo
  consigue, toma y vacía los contadores en una transacción de Redis y envía el aviso. Si
  no, el aviso queda para cuando venza el plazo.
- Una tarea del worker espera, con `wait_for` sobre la señal de apagado, a que venza la
  caducidad de `cooldown` cuando hay pendientes, y entonces repite el intento. Funciona
  igual con uno o con varios procesos de worker, porque solo uno consigue el `NX`.
- Si Telegram falla, se registra en el log solo el tipo de error (como hace `alerts.py`),
  los contadores se devuelven a `pending` para el siguiente aviso y el worker sigue.

### 4.5 Reproceso (RF-30, RF-31, RF-32)

Recorre `events:dead` por páginas, del más viejo al más nuevo:

- `malformed`: se deja y se cuenta como no reprocesable.
- **Superado**: si `user_movie_last_event` tiene un identificador posterior a `source_id`
  para ese usuario y esa película, se borra de descartados y se registra en el log como
  superado (D-25).
- Si no: se republica en su partición y se borra de descartados en una sola transacción de
  Redis (`MULTI`/`EXEC`), así que un corte a mitad nunca lo duplica ni lo pierde. El evento
  republicado tiene un identificador nuevo y cuenta como el más reciente (D-26, caso límite
  de la spec). Si vuelve a fallar, el worker lo descarta otra vez con el motivo nuevo (RF-32).

### 4.6 Qué pasa si cae cada dependencia

| Cae | Efecto |
|---|---|
| Postgres | Las transacciones fallan; los usuarios se reintentan con espera creciente y, a los 5 intentos, se descartan con un único aviso agrupado. Se reprocesan cuando Postgres vuelve |
| Redis | El worker no puede leer ni confirmar; la lectura lanza error, el proceso termina y el compose lo reinicia (RF-7). No se pierde nada: lo aplicado está en Postgres y lo no confirmado sigue pendiente |
| Redis pierde sus datos | `--rebuild` vuelve a publicar todos los vectores desde Postgres (RF-33) |
| Telegram | Se registra y se sigue (RF-29) |
| El worker, entre guardar y confirmar | El evento se vuelve a entregar, se salta por `last_event_id` y el vector se publica igual (RF-4) |

## 5. Servicio en el compose (RF-7)

```yaml
  worker:
    image: movie-recommender/recsys:local
    command: ["python", "-m", "recsys.worker"]
    env_file: .env
    environment:
      DATABASE_URL: postgres://...@postgres:5432/...   # igual que el programador
      REDIS_URL: redis://redis:6379/0
    restart: unless-stopped
    stop_grace_period: 15s
    depends_on:
      migrate: { condition: service_completed_successfully }
      redis: { condition: service_healthy }
```

Con `SIGTERM`, el worker termina el lote en curso, confirma lo aplicado y sale.

## 6. Decisiones técnicas

| Decisión | Alternativas descartadas |
|---|---|
| Apartar solo al usuario que falló y seguir con el resto de la partición | Frenar la partición (hoy): retrasa a todos los usuarios de esa partición mientras dura la espera |
| Intentos en un hash de Redis | Contador de entregas de `XPENDING`: releer los pendientes también suma entregas a los eventos posteriores del usuario, así que al descartar el primero, el siguiente podría llegar ya con 5 entregas. En memoria (hoy): se pierde al reiniciar |
| Validar referencias con una consulta por lote antes de la transacción | Esperar solo el error de clave foránea: los eventos de quitar favorito o dislike no insertan nada, así que con una película inexistente no fallarían |
| Tabla `user_movie_last_event` para decidir qué está superado | Usar `created_at` de favoritos y dislikes: quitar uno borra la fila. Buscar en el stream: puede estar recortado (D-27) |
| Republicar el descartado en vez de aplicarlo directo | Aplicarlo directo saltaría el orden y el bloqueo de la partición; republicado pasa por el mismo camino que cualquier evento |
| Latencia medida por el propio worker (hora de publicación del evento → vector publicado) | Medir desde el script de carga consultando Redis en bucle: necesitaría esperas fijas o activar notificaciones de Redis |

Ninguna de estas es una decisión de producto, así que no van a `decisions.md`.

## 7. Estrategia de tests

- **Unidades** (sin servicios): cálculo de la espera (crece, tiene tope y variación), texto
  del aviso, decisión de superado, formato del descartado con `redact`.
- **Integración** contra Postgres y Redis reales, como los tests actuales del worker: base
  temporal migrada (`migrated_db`) y claves de Redis con prefijo propio por test.
  - Un usuario que falla no frena a otro de la misma partición (RF-21).
  - Los intentos siguen contando tras recrear el worker (RF-23).
  - Usuario o película inexistentes: descartado al primer intento (RF-25).
  - Pendientes primero al arrancar (RF-8).
  - Avisos: un solo aviso para varios descartes dentro de 15 min; el siguiente suma los del
    intervalo; un fallo de Telegram no corta (RF-27 a RF-29). El reloj y el envío se
    inyectan, así que el test no espera 15 minutos ni llama a Telegram.
  - Reproceso: republica, salta un superado y vuelve a descartar si falla (RF-30 a RF-32).
  - Reconstrucción completa con Redis vacío (RF-33) y un evento y una reconstrucción del
    mismo usuario a la vez, con resultado igual al recálculo (RF-34, RNF-3).
  - Ninguna salida contiene el token de Telegram (RNF-4).
- **Revisión de la constitución #3**: `grep` sobre `worker.py`, `retry.py` y
  `dead_letters.py` sin `asyncio.sleep` (RNF-2).
- **Verificación real**: el servicio `worker` del compose con eventos reales en la base de
  desarrollo, un aviso forzado, un reproceso con un evento superado y la prueba de carga.

### Prueba de carga (RNF-1)

`scripts/load_worker.py` crea usuarios sintéticos con prefijo `loadtest-`, publica eventos
a un ritmo fijado (por defecto 200 por segundo durante 60 s) directo a los streams, lee
`worker:latency_ms` y muestra p50, p95 y p99. Al terminar borra sus usuarios sintéticos y
todo lo que cuelga de ellos (en cascada). Se publica directo a Redis porque la API (spec
003) aún no existe; cuando exista, la prueba se repetirá con k6 contra la API.

**Necesita tu permiso**: crea y borra datos de prueba en la base de desarrollo. Solo toca
usuarios `loadtest-*`; tus datos no se tocan.

## 8. Mapa RF → parte del plan

| Requisito | Parte del plan |
|---|---|
| RF-1 a RF-6, RF-9 a RF-16, RF-18, RF-19 | Ya implementados; tests actuales (§7) |
| RF-5 (nueva tabla) | §3.2 |
| RF-7 | §5 |
| RF-8 | §4.2 (último párrafo); test nuevo |
| RF-17 | Ya implementado; reconstrucción con límite (§4.1) |
| RF-20, RF-21, RF-22, RF-23 | §4.2 |
| RF-24, RF-25 | §4.3 |
| RF-26 | §3.3 |
| RF-27, RF-28, RF-29 | §3.6, §4.4 |
| RF-30, RF-31, RF-32 | §3.5, §4.5 |
| RF-33, RF-34 | §4.1, §7 |
| RNF-1 | §3.4 (`worker:latency_ms`), §7 prueba de carga |
| RNF-2 | §4.1, §4.2, §7 |
| RNF-3 | Test actual de Rocchio y test nuevo de RF-34 |
| RNF-4 | §3.3 (`redact`), §4.4, §7 |
