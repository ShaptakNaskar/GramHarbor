# Architecture and plugin development

GramHarbor runs one asyncio process per MTProto session. The router accepts owner-authored outgoing commands in approved chats. Game commands have a narrower chat and participant context. AFK rules process eligible incoming messages independently.

- `core.py` owns routing, the registry and bounded task scheduling. `db.py` persists settings, tasks and replay claims in SQLite WAL mode. Task state records the engine ID, preparation manifest, accepted parts and cleanup intent.
- `engines.py` owns the HTTP and JSON-RPC API adapters. `downloads.py` maps engine paths to task folders and reconciles existing work.
- `transfer.py` stages multipart content, records destination receipts and cleans verified task files. If verification is ambiguous, the workflow retains its source. `progress.py` edits one Saved Messages report per job.
- Drive, media, AFK, games, files and utilities install their commands with their own handler modules.

To add a plugin, write an `install(app)` function and register each command with `app.registry.add(name, category, usage, description, handler)`. A handler accepts `event` and the unparsed command tail. Use `app.reply` for Telegram responses, and `UserError` for actionable messages safe to show the owner. Use `available=` for optional dependencies. Sensitive commands use the default owner permission. Persist durable work in `app.db`, put long operations into `app.workflows`, and check ownership before modifying an external resource. Register the plugin in `main.py` and cover normal and denied paths in tests.

`ui.py` supplies reusable Telegram message components. Pass a plain string to `app.reply` for a conversational reply or build a formatted message from `app.ui` and the span helpers. Format dynamic values through these helpers so Telethon receives escaped HTML and valid entity boundaries. The transport preserves the generated-message marker for both paths.

`providers/` fetches and validates content over a separate asynchronous HTTP session. Its private `content.sqlite` stores permitted payloads, cross-provider fingerprints, request pacing and Open Trivia DB token state. The command layer injects a prepared puzzle before an invitation is saved. Acceptance, turns, scoring and restored sessions use only the puzzle already recorded in the game.

Backend ownership requires an exact mount plus task folder and, for qBittorrent, a unique per-task tag. Cleanup records a durable exact path and file identity before unlinking, then removes empty task directories. Existing data lacks this ownership record.

GramHarbor's HTTP preflight uses DNS validation for each requested hop. Its yt-dlp proxy checks the actual destination for each tunneled connection. Download engine networking remains separate. See the [deployment guide](deployment.md) for egress controls and recovery.
