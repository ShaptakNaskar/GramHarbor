# Connect Google Drive

GramHarbor uses one private Rclone Drive remote per instance. The Telegram account and the Google Drive account can be different. The Drive commands become available when Rclone and a private config file are present. Use content your Google account is allowed to access.

1. Select or create a Google Cloud project. In its API Library, enable **Google Drive API**. [Google API setup](https://developers.google.com/workspace/guides/enable-apis)
2. Open **Google Auth Platform** for that project. Complete **Branding** with the app name and support/developer contacts. Under **Audience**, select **Internal** if an eligible Google Workspace organization owns the project and only its members will use it. Otherwise select **External** and add the account you will authorize as a test user while testing. Under **Data Access**, configure the Drive scope you choose. [Google consent setup](https://developers.google.com/workspace/guides/configure-oauth-consent)
3. Under **Clients**, create a **Desktop app** OAuth client and keep its client ID and client secret in private storage. Use the Rclone browser flow on a trusted machine. [Google desktop OAuth](https://developers.google.com/identity/protocols/oauth2/native-app)
4. Choose the smallest scope that supports your workflow. Rclone's `drive.file` limits it to eligible app-accessible files, so it may omit existing Drive files you expect to list or download. `drive.readonly` supports browsing and downloading. Use the broader `drive` scope only when you need access to existing Drive files and the full bidirectional command set. Consult any Workspace policy or Google verification requirements for your audience and scope. [Google Drive scopes](https://developers.google.com/workspace/drive/api/guides/api-specific-auth) · [Rclone Drive](https://rclone.org/drive/)
5. On the headless host, run `rclone --config /private/path/rclone.conf config` and create a remote of type `drive`. Enter the client values and choose the scope. When asked whether to use a browser on the host, answer no. Run the exact authorization command Rclone displays on your trusted workstation, preferably with the same Rclone version. Sign in, review the requested scope and paste the returned authorization into the SSH terminal prompt. Keep the token out of chat, shared storage, screenshots and command logs. Alternatively, authorize on the workstation and transfer the config over SSH directly into private storage. [Rclone headless setup](https://rclone.org/remote_setup/)
6. For Shared Drives, select the authorized Shared Drive in Rclone's configuration prompt. Use a separate remote for My Drive if desired. Keep the config directory at 0700 and the file at 0600. Set `RCLONE_CONFIG`, `DRIVE_REMOTE` and `DRIVE_DESTINATION` in GramHarbor's private environment and restart.
7. Verify with `rclone --config /private/path/rclone.conf lsd example:`, then `.gls` and `.gquota` in Saved Messages. Upload a generated small file with `.gupload PATH`. Compare the received file's size and checksum on download. `.gdownload LINK --keep` delivers to Saved Messages and retains the local copy. Add `--local-only` to retain without delivery.

Rclone refreshes authorization and may update its config file. External applications in **Testing** generally receive refresh tokens that expire after seven days when requesting Drive scopes. Publishing your OAuth app and satisfying any applicable verification or Workspace restrictions are Google Cloud account decisions. If you see `invalid_grant`, confirm the audience and test-user setup and reconnect with Rclone. Revoke access in Google Account settings when retiring the integration. [Google token expiration](https://developers.google.com/identity/protocols/oauth2#expiration) · [Google Account connections](https://myaccount.google.com/connections)

A service account is a separate principal. It needs the appropriate infrastructure, permissions and Shared Drive membership. It ordinarily cannot stand in for personal OAuth or own My Drive files. [Google Drive service-account limitations](https://developers.google.com/workspace/drive/api/guides/handle-errors#storagequotaexceeded)

GramHarbor verifies Drive uploads by object ID, size and MD5 when provided. Single-file downloads by ID rely on Rclone's transfer result and preserve the original filename where the backend provides it. Folder downloads use the folder ID and compare downloaded paths, sizes and available hashes. Links that require a separate resource key are unavailable through the link command. File visibility and quota depend on the selected remote and account.

## Large transfers and rate limits

Uploads run one at a time. The default Rclone upload chunk is 128 MiB, with
two HTTP transactions per second and a burst of two. Chunk buffers use RAM,
not extra disk copies. These settings reduce request frequency; they do not
override Google's quotas or automated-traffic protections.

| Setting | Default | Purpose |
| --- | --- | --- |
| `DRIVE_CHUNK_MIB` | 128 | Power of two, 1–512 MiB when chunked uploads are used |
| `DRIVE_UPLOAD_CUTOFF` | 1000T | Rclone threshold for switching to chunked uploads; use 8M for its normal default |
| `DRIVE_TPS_LIMIT` | 2 | HTTP transactions per second, 1–10 |
| `DRIVE_TPS_BURST` | 2 | HTTP burst, 1–10 |
| `DRIVE_RETRY_LIMIT` | 4 | Automatic retries after initial upload failure, 0–12 |
| `DRIVE_RETRY_BASE_SECONDS` | 120 | Initial retry delay, 30–3600 seconds |
| `DRIVE_RETRY_MAX_SECONDS` | 1800 | Maximum retry delay, up to 86400 seconds |
| `DRIVE_TRANSFER_TIMEOUT_SECONDS` | 86400 | Timeout for one transfer, 60–604800 seconds |

The default cutoff of 1000T selects Rclone's non-chunked upload path for ordinary known-size files. This resolved repeated HTTP 429 failures in one Oracle Cloud deployment. It is not a guaranteed remedy for Google rate limits, and does not provide persistent byte-level resumption. Set `DRIVE_UPLOAD_CUTOFF=8M` to restore normal Rclone chunked upload behavior. The chunk buffer setting applies only when the chunked path is used. Non-chunked uploads may need to restart from zero after interruption.

Rclone handles a small number of low-level retries; GramHarbor schedules
bounded exponential backoff with jitter for failed upload attempts. A
rate-limit response sets a shared, persistent Drive cooldown. The queue can
process unrelated work during that cooldown. Check `.status ID` for the next
retry countdown. Authentication, quota, integrity and permission failures
require operator attention instead of automatic repeated attempts.

The application checks the existing destination before retrying. It only
reconciles an existing object when the ID, size and MD5 match; conflicting or
unverifiable objects are left alone. An incomplete resumable upload may
restart from byte zero after the Rclone process exits. Local sources remain
until delivery is verified. Do not run manual Rclone uploads alongside
GramHarbor uploads to the same destination.

Task reports and journal logs provide fixed, sanitized error categories and
exit codes rather than raw remote response bodies. If you receive persistent
HTTP 429 responses, stop additional manual attempts, allow Google's limits
to subside and review Google Cloud API quotas. See
[Rclone's Drive options](https://rclone.org/drive/) and
[Google Drive API limits](https://developers.google.com/drive/api/guides/limits).
