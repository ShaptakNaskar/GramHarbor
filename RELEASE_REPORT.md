# GramHarbor v0.1 implementation report

GramHarbor runs through the existing personal Telegram session and download engines. The native systemd service is enabled. Its configuration, session and state are stored on the deployment host, separate from the source checkout.

## Verified workflows

- Actual Saved Messages command routing for `.help`, `.about`, `.branding`, `.sysinfo`, `.services`, and `.dl`.
- Aria2 downloaded a small public fixture. The Saved Messages transfer returned matching document metadata and recorded its receipt before cleanup. A separately retained fixture was accessible through the FileBrowser container's mounted storage.
- qBittorrent accepted, rechecked and identified a generated private fixture in an owned folder. Its pause, resume and removal operations were exercised. This verifies the engine API and path mapping using a pre-positioned payload.
- A two-part Telegram upload used a temporary 1 MiB split setting. Its sizes and receipts matched, and local reassembly produced the original SHA-256. 7-Zip separately passed a two-volume archive integrity check.
- An authorized public-domain media fixture ran through yt-dlp, FFprobe, FFmpeg and Telegram delivery.
- The service was stopped and started with the same persisted destination and session settings. Telegram image cover creation, presentation and removal were verified with a private test state.
- The deployed `.tgdl --local-only` command retained an attachment whose SHA-256 matched the Telegram source.
- All 31 automated tests passed on Windows/Python 3.12 and Linux ARM64/Python 3.14. Ruff and dependency auditing passed. Both Compose configurations validated, and the image built and ran its CLI as an unprivileged user on ARM64.

## Scope and remaining validation

Drive commands and CLI verification are covered by automated mocks. The running deployment needs a private Rclone OAuth configuration for Google Drive. See the [OAuth guide](docs/google-drive.md).

Live peer-to-peer swarm completion, an interrupted active job across a service restart, host reboot, files above 2 GiB, and real second-player or AFK conversations remain untested. qBittorrent v2-only metadata, torrent file selection, per-byte Telegram upload resume, and provider-specific media behavior remain limited. Chess and Battleship are deferred. Optional utilities such as translation, weather, voice transcription, polls and GIF conversion are outside this release. Existing-file uploads retain their source. File deletion is available through a separate reviewed command.

The [test matrix](TEST_MATRIX.md) records checks by area. The [command reference](docs/commands.md) documents supported features and deployment limits.

### Transfer reliability update

Adds explicit recovery for unconfirmed Telegram deliveries, opt-in parallel chunk staging, persistent queue drain, active processing time, multiline commands and paginated Drive results. Drive health uses a live quota probe cached for 60 seconds. Hash verification accepts both uppercase and lowercase MD5 keys. Existing SQLite schema version 1 is supported.

### Drive reliability update

Adds configurable 128 MiB upload chunks and HTTP transaction limits, one-at-a-time
Drive uploads, persistent shared rate-limit cooldown, bounded automatic retries
and immutable remote-object reconciliation. External process diagnostics use
fixed categories and exit codes, without retaining raw response bodies.
Upload progress uses active-object byte counters instead of cumulative retry
traffic. Retry paths preserve the original owned root. Existing database
schema version 1 remains supported. Live large-file validation is required on
the deployment host; the new retry paths are covered by automated tests.

### Rclone upload cutoff

Adds configurable `DRIVE_UPLOAD_CUTOFF` (default `1000T`) to select the non-chunked transfer path for ordinary known-size files. A manual 8.608 GiB upload succeeded on the Oracle host using this flag; application-level live verification remains outstanding. Existing retry, verification and cleanup controls are retained.
