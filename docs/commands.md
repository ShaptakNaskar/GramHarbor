# Commands

The default prefix is `.`. Send `.help` for the directory, `.help all` for every available command's syntax, or `.help media` for a category. Use `.help dl` for switch descriptions and aliases. If a category and command share a name, add the prefix to select the command, as in `.help .downloads`. Owner commands default to Saved Messages. Explicit owner-chat allowlists expand this. Upload destinations use the `saved` alias, optionally `drive` and named approved private channels configured as `DEST_NAME=-100…`. Verify Telegram privacy and membership for channels you approve.

## Transfers

| Commands | Behavior |
| --- | --- |
| `.dl`, `.leech`, `.torrent` | Send one or more URLs, magnets, a replied link, or a replied torrent attachment. Aria2 handles HTTP(S) and FTP. qBittorrent handles v1 magnets and v1 torrent metadata. |
| `.store` | Retain a download on disk without delivery. |
| `.upload PATH` | Upload an existing approved file or archive a folder. Quote paths containing spaces. |
| `.tgdl` | Reply to a Telegram attachment with `--keep`, `--local-only`, or an approved onward `--to DEST`. |
| `.status`, `.tasks`, `.history`, `.speed` | Paginated task history, details by ID, or reported queue throughput. |
| `.pause ID`, `.resume ID`, `.cancel ID`, `.retry ID` | Control GramHarbor jobs. Pausing an active engine keeps its progress. qBittorrent cancellation stops the job and Aria2 cancellation removes it from its active queue. Files are preserved. Retry reconciles the original engine identity and Telegram receipts. Lost engine jobs may require a new task. |
| `.downloads`, `.services` | Engine health and read-only external jobs. |

Use `--keep` to preserve task-owned originals after delivery. Use `--local-only` to preserve files without uploading. `--to DEST` cannot be combined with `--local-only`. Existing-path uploads always preserve their source. Use the separate `.rm` confirmation workflow for a deliberate file deletion. The per-workflow settings `cleanup.leech`, `cleanup.media`, and `cleanup.mirror` override environment retention defaults.

`SPLIT_SIZE_MB` is in MiB, each 1,048,576 bytes. The default is 1,900 MiB, including on Premium accounts. GramHarbor detects account status but uses the same conservative cap. `SPLIT_MODE=raw` uses ordered binary parts and reports SHA-256. For a directory, it first creates an uncompressed ZIP. Put all parts together and concatenate them in order. With `SPLIT_MODE=7z`, put the numbered volumes together and extract the first volume with 7-Zip. Telegram verification records returned document and message IDs and checks the document size.

Use `.settings telegram_upload_concurrency 2` to allow two chunks in flight for the next Telegram document above 10 MiB. It accepts 1–4. Use `.settings telegram_upload_concurrency --reset` to return to the `TELEGRAM_UPLOAD_CONCURRENCY` environment setting, which defaults to 1.

## Drive and media

- `.mirror URL_OR_MAGNET` transfers an engine job to Drive. `.gupload PATH` uploads existing files. `.gdownload LINK` and `.gleech LINK` download and deliver. `--local-only` keeps the result on disk. `.gls`, `.gsearch`, `.ginfo`, `.gquota`, `.gmkdir`, and `.gcopy` operate within the configured [Drive remote](google-drive.md).
- `.video` and `.ytdl` download video. Use `--quality 720p` or another supported height. `.audio`, `.music`, `.mp3`, and `.flac` convert audio. Set `--format mp3|opus|m4a|flac`. Lossless conversion preserves the decoded source quality. `.formats` lists available formats, `.thumbnail` retrieves the source thumbnail, and `.playlist` uses the configured entry cap. `--subs` requests English subtitles where available. `--embed-thumbnail` requests artwork for compatible formats. Use URLs and optional cookies for content you may access.

## Storage and administration

- `.ls [DIR] [PAGE]`, `.find NAME [PAGE]`, `.info PATH`, `.storage`, and `.disk` browse approved storage and capacity. `.mkdir`, `.mv`, `.cp`, `.rm`, `.zip`, `.unzip`, `.split`, and `.checksum` manage files within it. Extraction supports ZIP into a fresh destination. `.rm` shows the exact file and expires its confirmation after three minutes.
- `.cleanup --dry-run` lists delivered temporary artifacts that still qualify. Confirm the exact set using `.cleanup --confirm TOKEN`.
- `.plugins`, `.enable CATEGORY`, `.disable CATEGORY`, `.settings`, `.ping`, `.uptime`, `.sysinfo`, `.version`, `.about`, `.branding`, and `.brand` show or change runtime controls. Endpoints, chat IDs and credentials are configured in the private environment.
- `.start` shows the welcome dashboard. `.theme [modern | minimal | terminal]` shows or changes appearance. See [Telegram appearance](telegram-ui.md).

## Automation and utilities

`.afk [REASON]`, `.back`, `.afkstatus` and `.afksettings` control replies. Defaults allow private human senders while AFK, then apply a persistent per-sender cooldown and minimum interval across senders. Group replies require an allowlist, a mention, and `.settings afk.groups true`. `.afksettings clear` removes stored sender metadata. Use `.back` to end AFK.

`.remind 15m MESSAGE` schedules a Saved Messages reminder. `.reminders` lists pending or uncertain reminders and accepts `--cancel ID`. Utility commands include `.type`, `.reverse`, `.mock`, `.ascii`, `.coin`, `.dice`, `.choose A | B`, `.joke`, `.fact`, `.qr`, `.qrread`, `.sticker`, `.tts`, `.calc`, and `.template`. QR reading requires ZBar and text-to-speech requires eSpeak NG. Polls, GIF conversion, translation, weather and speech-to-text are outside this release.

`.joke programming` selects a category. `.define WORD`, `.synonym WORD`, `.antonym WORD` and `.rhyme WORD` look up English entries. Use `.providers` for source order and `.providerstatus` for diagnostics. See [content providers](content-providers.md) for offline availability and configuration.

## Multiplayer

The owner replies to the intended player's message with `.ttt`, `.connect4`, `.rps`, `.hangman`, `.wordguess`, `.numberguess`, or `.trivia`. Private chats work by default. Add group chat IDs to `GAME_GROUPS` for group play. The invitee sends `.gameaccept ID` in the same chat. Both players use `.move ID GUESS` and can `.resign ID`. `.scoreboard` summarizes recent wins in that chat. Invitations and inactive games time out.

`.trivia science hard` or `.trivia gaming` selects questions by category and optionally by difficulty. After acceptance, answer with `.move ID 2` for the second choice or `.move ID ANSWER` to type the answer. Use `.move ID text 3` if the literal answer is a number from 1 to 4. `.hangman medium`, `.hangman animals hard`, and `.wordguess food` choose from the word pool. Both word games accept `easy`, `medium` and `hard`, with `medium` as the default. Use `.gamecategories` to list the supported categories.

For new rock-paper-scissors games, the host first sends `.rpspick ID rock` in Saved Messages after the invitation is accepted. GramHarbor publishes a commitment in the game chat without revealing the choice. The opponent sends `.move ID paper` (or rock or scissors) in that chat. The result includes the host's reveal and salt.

The original manual commit/reveal protocol is also supported. Each player privately chooses `rock`, `paper`, or `scissors`, generates a random salt, and computes SHA-256 of `ID:choice:salt`. This Python example generates a commitment on your machine. Replace the example ID and choice first.

```sh
python -c "import hashlib,secrets; game='example1'; choice='rock'; salt=secrets.token_hex(16); print(salt); print(hashlib.sha256(f'{game}:{choice}:{salt}'.encode()).hexdigest())"
```

Send only `.move ID commit HASH` first. Once both commitments are recorded, send `.move ID reveal CHOICE SALT`. Board games render in text. Chess and Battleship are deferred.
### Transfer recovery and maintenance

Use `.retry ID` first. Check Saved Messages or the target chat for the exact part caption when a receipt is missing. Use `.retry ID --resend-unconfirmed` only if you accept a duplicate. Accepted parts are skipped.

Send `.drain on` to hold queued jobs. Use `.drain` until running jobs reaches zero, then perform maintenance. The setting survives restarts. Use `.drain off` to resume scheduling. Multiple prefixed commands can be sent on separate lines. Append `--page 2` to a Drive listing or search for the next 30 paths.
