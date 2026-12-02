# Feature and test matrix

| Area | Automated | Live |
| --- | --- | --- |
| Host architecture, paths and engine availability | Suite passed on Windows/Python 3.12 and Linux ARM64/Python 3.14 | SSH, free storage, mounts, private endpoints and existing personal session verified |
| Core registry, settings and permissions | Parsing, replay checks, owner gates, generated output and SQLite persistence passed | `.help`, `.about`, `.branding`, `.sysinfo`, `.services` replied from systemd |
| Engines, mapping and recovery | Adapter and ownership tests passed | Aria2 local retention and transfer passed. qBittorrent added and verified a generated payload, checked ownership, and accepted pause/resume. Public swarm download and active-job restart were untested |
| Telegram, multipart and cleanup | Split/reassembly, protected manual source, ambiguous-send reconciliation and attachment staging passed | End-to-end `.dl` verified matching size, receipt and task cleanup. Two-part upload and 7-Zip integrity passed. `.tgdl --local-only` retained a checksum-matched file. Large-file transfer untested |
| Drive | URL scope and upload size/hash verification passed with mocked CLI | OAuth required for live testing |
| Media | Option parsing and restricted SOCKS destination tests passed | Public-domain fixture downloaded with yt-dlp, encoded with FFmpeg and delivered |
| Files, admin and branding | ZIP traversal and cover normalization checks passed | Admin and text-only branding replies, plus image cover creation, presentation and removal, passed |
| AFK, reminders and utilities | AFK identity guards, timer parsing and bounded calculator passed | No live third-party messages or automation |
| Multiplayer rules and permissions | Board/move rules, chat scope, RPS commitments and guessing tested | Live second player untested |
| Systemd and restart recovery | SQLite persistence passed | Service enabled and verified across stop/start. Host reboot untested |
| Docker, CI and release gate | Compose config, shell syntax and ARM64 image build and CLI startup passed. Ruff and dependency audit passed | Hosted CI requires publication. Optional companion containers were kept out of the live deployment |
