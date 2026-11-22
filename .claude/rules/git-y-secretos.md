# Git, secretos y datos

## Prohibido

- `git push`, salvo pedido explícito de la usuaria para ese push.
- `git commit` sin la confirmación explícita de la usuaria para ese commit concreto.
- Asumir el estado del stage: revisa `git status` y pregunta qué entra.
- Mostrar o stagear `.env`, `notes.txt` o cualquier archivo con credenciales.
- Alterar destructivamente datos de la base local (borrados masivos, `TRUNCATE`,
  `docker compose down -v`) sin permiso explícito.
- Cambiar el esquema a mano (constitución #5).
- Ejecutar comandos que gasten cuota de APIs externas (Gemini, TMDB) sin permiso explícito.

## Nunca versionar

`**/.env`, `notes.txt`, `**/.venv/`, `**/__pycache__/`, `**/node_modules/`, volúmenes y
datos de Docker.

## Si encuentras un secreto versionado

Detente y avisa. No lo "arregles" por tu cuenta: rotarlo es decisión de la usuaria.
