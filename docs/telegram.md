# Telegram account authorization

1. Sign in at [Telegram API development tools](https://my.telegram.org/apps) and create an application. Copy the API ID and hash directly into your private environment file.
2. Create a private state directory and set `STATE_DIR`, optionally `TELEGRAM_SESSION`, and `GRAMHARBOR_ENV`. Use mode 0700 for private directories and 0600 for credentials and session files.
3. With the service stopped, run `python -m gramharbor.main --login` using the deployment's Python. Enter the account phone number, Telegram's login code and the two-step verification password, if prompted. For Docker, run `docker compose run --rm gramharbor --login`.
4. To reuse a compatible Telethon 1.x SQLite session, set `TELEGRAM_SESSION` to its full path and run `python -m gramharbor.main --check` with the service stopped. This reads account authorization without sending a message. Keep the existing server session local to that server. One process may use it at a time.
5. Start the service. Send `.ping` and `.help` from Telegram Saved Messages.

A session file grants account access. Store its sidecar files and backups privately as well. If exposed, terminate the affected Telegram authorization through **Settings → Devices** and create a new session locally. [Telethon session documentation](https://docs.telethon.dev/en/stable/concepts/sessions.html) · [Telegram API ID guide](https://core.telegram.org/api/obtaining_api_id)
