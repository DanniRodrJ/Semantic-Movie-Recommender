# Git, secretos y datos

## Prohibido

- **NUNCA ejecutes `git push`.** Bajo ninguna circunstancia.
- **NUNCA ejecutes `git commit`**, ni ninguna otra acción que escriba en el repositorio:
  `git add`, `git rm`, crear, borrar o cambiar ramas, `merge`, `rebase`, `reset`, `tag`.
  El agente propone el mensaje y los comandos (skill `git-commit-writer`) y la usuaria los
  ejecuta. Leer está permitido: `git status`, `git diff`, `git log`.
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
