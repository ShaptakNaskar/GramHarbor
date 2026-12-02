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

Enable drain and confirm zero running jobs before switching releases. On an older installation without drain, hold a SQLite write reservation while checking that all tasks are completed, cancelled, failed or paused and stopping the service. Back up the database using the SQLite backup API and check the backup with PRAGMA integrity_check. Record the previous current symlink. Leave runtime.env, OAuth, session, storage and staging in place. After switching releases, check service_ready, Telegram ping and a small Drive and Telegram transfer. On failure, stop the idle service and restore the previous symlink. Both versions use schema 1. Restoring an older database can lose delivery receipts, so preserve the latest database and reconcile any subsequent transfers before restoring a backup.

To investigate a memory peak, sample the service cgroup memory.stat (anon, file and kernel) during the transfer and compare process RSS via /proc/PID/smaps_rollup. MemoryPeak alone cannot attribute a historical peak to the uploader or filesystem cache.

## Phase 16 disk management

Use raw mode for Telegram transfers on small boot volumes. A single large file is represented by numbered byte ranges. Multiple inputs form a stored ZIP stream. SQLite stores the ZIP headers, source offsets, lengths, filenames and SHA-256 digests needed to reproduce each document. Payload bytes are read in bounded chunks. After a restart the next unaccepted document can be generated directly. A crash during message publication still requires receipt reconciliation. Keep the source files until delivery finishes. Legacy physical part records, explicit file-manager splits and 7-Zip volumes remain supported. Finish logical uploads before rolling back to an older application.

Use `.storage TASK` for allocated source and staging bytes, the estimate of extra upload staging and eligible cleanup. `.storage` includes filesystem reservations. Reservations coordinate known-size operations in one running service. Unknown-length streams and external processes can still change available space. Estimates exclude database growth, filesystem metadata and unrelated writers.

`.cleanup --dry-run TASK` reviews recognized preparation artifacts of a failed or cancelled task, including incomplete Telegram attachment downloads in disposable staging. Confirmation rechecks task state, path and file identity. Removing staged parts can invalidate retries that depend on those physical files. The general dry run lists task-shaped directories with missing records for manual inspection. Unidentified contents and HatchZip recovery files require manual review.

`.unzip ZIP NEW_DIR` preserves its source. Set `EXTRACT_MAX_MIB` to cap expanded bytes or use zero for available space above `MIN_FREE_MIB` and outstanding reservations. Existing configured caps still apply. Entry-count, expansion-ratio, link, path, duplicate and size checks apply before extraction.

Set `HATCHZIP_BIN` to a trusted absolute executable to enable `.unzip --in-place ZIP NEW_DIR`. Use this only for a single expendable ZIP on the destination filesystem. The command displays estimated extra bytes and a three-minute confirmation tied to that file and destination. HatchZip verifies checksums before consuming the ZIP. If interrupted, keep the remaining ZIP, journal and output together and rerun the same native command as the service user: `hatchzip extract /absolute/source.zip -o /absolute/output --verify-first --keep-free 2GB`. Use at least the configured disk reserve. HatchZip also provides `restore` for the remaining entries.

Validated on an Oracle ARM64 instance running Ubuntu on ext4 with the upstream HatchZip 0.1.12 aarch64 release. The CLI is MIT or Apache-2.0 licensed. Its bundled optional RAR decoder has a separate UnRAR licence. Upstream documents truncation on ext4, XFS and btrfs and filesystem-dependent hole punching. Only ext4 was exercised here. [HatchZip release and licence files](https://github.com/xevrion/hatchzip/releases/tag/v0.1.12)

On the Oracle ext4 boot volume, a 16 MiB raw source needed 16,777,216 allocated bytes of physical parts. A pair of 16 MiB sources needed 67,117,056 allocated bytes for the old ZIP plus 4 MiB parts. Both logical plans used zero temporary payload bytes. Their serialized recipes were 719 and 1,970 bytes in the test run. These measurements exclude retained originals and SQLite pages. A forced HatchZip process kill followed by native resume reproduced 128 files of 8 MiB each.
