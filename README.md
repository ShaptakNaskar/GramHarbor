# GramHarbor

![GramHarbor — Your Telegram. Your cloud. Your rules.](GramHarbor_%20Your%20Cloud%20Harbor.png)

GramHarbor is a self-hosted Telegram userbot for cloud transfers, media downloads, file management, automation, and two-player games. It runs as a personal Telegram account through MTProto and works with an existing Aria2 or qBittorrent installation.

## Get started

1. Install Python 3.12 or newer, or use Docker Compose. The [deployment guide](docs/deployment.md) covers both paths and the setup prompts.
2. Create a private environment file from [.env.example](.env.example). Configure a Telegram API application and use the [account setup guide](docs/telegram.md) to authorize a session.
3. Configure download engine URLs and path mappings. Connect [Google Drive](docs/google-drive.md) if you want mirroring.
4. Start GramHarbor and send `.start` in Saved Messages. `.help` opens the command directory and `.services` checks the configured engine APIs.

```text
.help
.store https://example.com/example.zip
.leech https://example.com/example.zip --keep
.tgdl --local-only
.video https://example.com/authorized-video --quality 720p
.remind 30m Check the download
```

`.tgdl` replies to a Telegram attachment. Use `--keep` or `--local-only` to store it, or choose an approved onward destination with `--to`.

## Transfers and retention

`.dl`, `.torrent`, `.leech`, and media commands deliver to Saved Messages by default. GramHarbor removes its task-owned sources after verified successful delivery. Use `--keep` to retain a copy or `.store` to skip delivery. Existing files selected with `.upload` remain in place, and failed or ambiguous transfers retain their source. Review the [command reference](docs/commands.md) for destinations, multipart uploads and retention controls.

## Name and cover

Set `INSTANCE_NAME` and `INSTANCE_TAGLINE` in the environment or change them with `.brand name` and `.brand tagline`. An optional `COVER_IMAGE_PATH` points to a local JPEG, PNG or WebP. Alternatively reply to an image with `.brand cover`. Saved instance settings take precedence over environment defaults. See [deployment and branding](docs/deployment.md).

Use `.theme` to choose among `modern`, `minimal` and `terminal`. See [Telegram appearance and previews](docs/telegram-ui.md).

## Project documentation

- [Architecture and plugin development](docs/architecture.md)
- [Commands and game instructions](docs/commands.md)
- [Content providers, offline setup and data licenses](docs/content-providers.md)
- [Setup, upgrades and troubleshooting](docs/deployment.md)
- [Implementation plan](IMPLEMENTATION_PLAN.md) and [test matrix](TEST_MATRIX.md)
- [Security policy](SECURITY.md), [contributing](CONTRIBUTING.md), [license](LICENSE), and [third-party notices](THIRD_PARTY_NOTICES.md)
For Telegram documents above 10 MiB, TELEGRAM_UPLOAD_CONCURRENCY accepts 1–4. The default of 1 uses the standard Telethon uploader. Start with 2 for a low-memory two-core host. Each in-flight chunk carries up to 512 KiB before transport overhead. See [commands](docs/commands.md) for recovery and deployment drain controls.
