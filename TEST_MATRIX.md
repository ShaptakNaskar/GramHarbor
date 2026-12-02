# Feature and test matrix

| Area | Automated | Live |
| --- | --- | --- |
| Host architecture, paths and engine availability | Suite passed on Windows/Python 3.12 and Linux ARM64/Python 3.14 | SSH, free storage, mounts, private endpoints and existing personal session verified |
| Core registry, settings and permissions | Parsing, replay checks, owner gates, generated output and SQLite persistence passed | `.help`, `.about`, `.branding`, `.sysinfo`, `.services` replied from systemd |
| Engines, mapping and recovery | Adapter and ownership tests passed | Aria2 local retention and transfer passed. qBittorrent added and verified a generated payload, checked ownership, and accepted pause/resume. Public swarm download and active-job restart were untested |
| Telegram, multipart and cleanup | Split/reassembly, protected manual source and ambiguous-send reconciliation passed | End-to-end `.dl`, receipt and task cleanup verified. Two-part upload received matching document sizes. Large-file transfer untested |
| Drive | URL scope and upload size/hash verification passed with mocked CLI | OAuth required for live testing |
| Media | Option parsing and restricted SOCKS destination tests passed | Public-domain fixture downloaded with yt-dlp, encoded with FFmpeg and delivered |
| Files, admin and branding | ZIP traversal and cover normalization checks passed | Admin and text-only branding replies passed. Cover upload untested |
| AFK, reminders and utilities | AFK identity guards, timer parsing and bounded calculator passed | No live third-party messages or automation |
| Multiplayer rules and permissions | Board/move rules, chat scope, RPS commitments and guessing tested | Live second player untested |
| Systemd and restart recovery | SQLite persistence passed | Service enabled and verified across stop/start. Host reboot untested |
| Docker, CI and release gate | Workflow and source review in progress | Public CI requires publication |
