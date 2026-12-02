# Deployment

## Native Python and systemd

Install Python 3.12+ with venv support. Install FFmpeg and FFprobe for media, 7-Zip for optional volume archives, and Rclone for Drive. eSpeak NG and ZBar add local speech synthesis and QR reading. On Debian-family hosts package names typically include `python3-venv ffmpeg 7zip rclone espeak-ng zbar-tools`.

1. Select an unprivileged service account and installation root. As that account, run `sh scripts/install-native.sh /opt/gramharbor` from a source checkout with write access to the installation root. The script installs the committed revision into its own virtual environment and advances the `current` symlink after a successful install.
2. Copy `.env.example` to a private runtime environment file and set mode 0600. Set `STATE_DIR`, the Telegram application credentials, and a private session path. Run the [authorization steps](telegram.md).
3. Enter private engine URLs, credentials and mount mappings. If an engine sees `/downloads` while the GramHarbor process sees the same data as `/data/torrents`, use those respective paths for `QBIT_CONTAINER` and `QBIT_ROOT`. Give Aria2 its own path mapping. The downloader and service accounts need access to their shared files and newly created job directories.
4. Select the optional instance name, tagline and cover. Choose absolute approved roots in `FILE_ROOTS`, separated by colons on Linux. Keep state, credentials and sessions outside these roots. `TEMP_ROOT` holds task processing files. `STORAGE_ROOT` holds explicitly retained Telegram, Drive and media downloads.
5. Copy and adapt [the unit](../deploy/gramharbor.service) for the selected account, installation root, runtime environment and writable paths. Include the state, session parent, temp and approved storage paths in `ReadWritePaths`. If engine APIs depend on other units, include them in `After`. Install the unit with mode 0644 in `/etc/systemd/system`, run `sudo systemctl daemon-reload`, then `sudo systemctl enable --now gramharbor`.

Use `systemctl status gramharbor` and `journalctl -u gramharbor -n 60` for diagnostics. `sudo systemctl stop gramharbor` releases the Telegram session. After restarting, check for `service_ready` and send `.ping` and `.services` in Saved Messages.

Run `python -m gramharbor.main --prepare-content` with the same virtual environment, service account and private runtime environment to seed the offline games and entertainment cache. This can run while the service is active. See [content setup](content-providers.md).

## Docker Compose

1. Create private state and public-to-your-local-services data directories. Set `GRAMHARBOR_UID` and `GRAMHARBOR_GID` to a dedicated UID/GID with write access. Use mode 0700 for state and 0600 for its runtime environment file. Set `STATE_DIR=/private`, `TELEGRAM_SESSION=/private/telegram.session`, and configure approved paths as viewed inside the container.
2. If the engine already runs on the host, set an endpoint reachable from the container. `host.docker.internal` refers to the host gateway. A service listening only on the host loopback may require a private bridge or a shared Compose network. Configure volume mappings to refer to the same files as the engines.
3. Run `docker compose build`, then `docker compose run --rm gramharbor --login`. Start with `docker compose up -d` and check `docker compose logs gramharbor`.

For a fresh system without engines, an optional override is provided at `deploy/compose.engines.yaml`. Set a private `ENGINE_ARIA_SECRET` in Compose's environment and the same value as `ARIA_SECRET` in the GramHarbor runtime file. Use `http://aria2:6800/jsonrpc` and `http://qbittorrent:8080` as service URLs, map the respective roots to `/data/direct` and `/data/torrents`, and set both engine container mappings to `/downloads`. Follow the qBittorrent image's first-start authentication instructions. Start with `docker compose -f compose.yaml -f deploy/compose.engines.yaml up -d`. Engine management ports bind to loopback and GramHarbor publishes no port. [LinuxServer qBittorrent](https://docs.linuxserver.io/images/docker-qbittorrent/) · [Aria2 Pro image](https://github.com/P3TERX/Aria2-Pro-Docker)

## Branding and cover

Environment values supply defaults. Persistent `.brand` changes take precedence. Set a local image with `COVER_IMAGE_PATH`, or reply to a picture with `.brand cover`. Accepted images are still JPEG, PNG or WebP, up to 8 MiB and 24 megapixels. GramHarbor downsizes the private stored cover and removes its original metadata by re-encoding it. Use `.brand cover --disable`, `--enable`, or `--remove`. `.brand reset --confirm` restores environment branding defaults. `COVER_CONTEXTS` controls where the cover appears and defaults to `help,start,about,branding`. Long views use a short cover caption and a separate formatted reply. A missing or invalid image falls back to text. `.theme` stores your appearance choice in SQLite.

## Upgrades and rollback

1. Read the release notes. Stop GramHarbor before backing up its database and session. Keep those backups private.
2. Install the new committed source as a new release and restart. Check service logs, `.ping`, and an engine read. On Docker, use `docker compose build --pull` and `docker compose up -d`.
3. If necessary, stop the service and repoint `current` to the previous release, or restore the previous container image. Restore the matching database backup if the old schema is incompatible. Restart and recheck. Trust only authenticated source and package registries.

Python application dependencies are exact-pinned where client compatibility matters and constrained by major version elsewhere. Review pinned updates against [Telethon](https://docs.telethon.dev/) and [yt-dlp](https://github.com/yt-dlp/yt-dlp) release notes, rerun the tests and audit, then validate a small transfer before upgrading a running instance.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Command has no response | Use a new message in Saved Messages, the configured prefix, and `.ping`. Inspect service logs for startup errors. |
| Session locked | Stop the running service before checking or authorizing the session. Check for other processes using it. |
| Engine healthy, downloaded files missing | Verify both paths map to the same filesystem and the expected account can read the result. |
| Torrent already exists | Manage that existing entry in its WebUI. GramHarbor preserves ownership of external jobs. |
| Job disappeared after engine restarts | Check whether the engine persists active jobs. GramHarbor preserves local files when the remote identity cannot be reconciled. |
| Disk reserve pause | Free space on the job filesystem and resume. Use `.storage` to inspect capacity. |
| Telegram wait or ambiguous upload | Check `.status ID`, then retry after the requested wait. A recent accepted document can be recovered from the chat. |
| Media extraction fails | Check site support, access, cookies and current yt-dlp. YouTube may require a trusted JavaScript runtime. [yt-dlp runtime setup](https://github.com/yt-dlp/yt-dlp/wiki/EJS) |
| Drive unavailable | Complete [private Rclone OAuth setup](google-drive.md) and restart. |

Aria2 and qBittorrent maintain their own outbound networking. Preflight validates public addresses and HTTP redirects, and torrent metadata is restricted. An independent backend can resolve a name again or contact peers, web services or redirects outside the application's checks. Use an engine egress policy that blocks private, loopback, link-local and metadata ranges where your infrastructure permits it. Keep API access private and preserve the network paths your engines already need.
