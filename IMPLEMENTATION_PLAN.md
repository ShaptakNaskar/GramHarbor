# GramHarbor implementation plan

Use one descriptive, working commit per phase. Keep release history source-only and deployment configuration outside Git.

| Phase | Scope |
| --- | --- |
| 1 | Read-only environment checks, upstream review and architecture |
| 2 | Personal MTProto session, permissions, registry, branding defaults, SQLite and asynchronous task queue |
| 3 | qBittorrent and Aria2, path maps, retention options and recovery |
| 4 | Telegram receipts, multipart transfers, safe cleanup and task progress |
| 5 | Rclone/Drive and headless OAuth guide |
| 6 | yt-dlp/FFmpeg and resource controls |
| 7 | Files, administration and private cover management |
| 8 | AFK, reminders and utilities |
| 9 | Multiplayer games |
| 10 | Security review, automated and live acceptance, systemd deployment |
| 11 | Portability, operator/developer documentation, CI and release audit |
| 12 | Delivery report and remaining live validation |

## Design

- Use Telethon 1.x, Python asyncio and SQLite. Host the runtime alongside existing engines and translate their paths explicitly. Keep SQLite, the session and OAuth configuration outside all managed file roots.
- Restrict owner commands to authenticated outgoing messages in Saved Messages by default. Route AFK and participant messages independently.
- Use one application database for durable task state, configuration and receipts. Workers have bounded concurrency. Persist a backend submission identity before submitting. Reconcile on restart and retain data if an external operation is ambiguous.
- Archive or split within per-task staging. Verify destination receipts before deleting only known artifacts. Leave pre-existing engine jobs and local upload sources intact.
- Keep optional integrations individually configurable. Run noninteractive tools as argv subprocesses and publish configuration examples with generic values.

## Upstream review

Repository metadata and source trees reviewed on 2026-12-02. Independent implementation uses API documentation and general design ideas.

| Project | License | Maintenance signal and design reference |
| --- | --- | --- |
| [Userge](https://github.com/UsergeTeam/Userge) | GPL-3.0 | Source under userge, last push May 2024. Registry organization. |
| [Userge-X](https://github.com/sh-himanshu/userge-x) | GPL-3.0 | Archived in 2026. Plugin and test organization. |
| [Ultroid](https://github.com/TeamUltroid/Ultroid) | AGPL-3.0 | Recent source activity at review. Separate plugin categories. |
| [Mirror Leech Telegram Bot](https://github.com/anasty17/mirror-leech-telegram-bot) | GPL-3.0 | Recent activity. Download, status, and postprocessing stages. |
| [telegram-upload](https://github.com/Nekmo/telegram-upload) | MIT | Last push June 2024. Multipart delivery patterns. |
| [yt-dlp](https://github.com/yt-dlp/yt-dlp) | Unlicense | Recent activity. Supported extractor and format interface. |

API references include [Telethon](https://docs.telethon.dev/en/stable/modules/client.html), [Telegram](https://core.telegram.org/api/files), [qBittorrent](https://github.com/qbittorrent/qBittorrent/wiki/WebUI-API-%28qBittorrent-5.0%29), [Aria2](https://aria2.github.io/manual/en/html/aria2c.html#rpc-interface), [Rclone](https://rclone.org/drive/), [Google OAuth](https://developers.google.com/identity/protocols/oauth2/native-app) and [FFmpeg](https://ffmpeg.org/ffmpeg.html).
