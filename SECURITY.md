# Security policy

For a release with GitHub private vulnerability reporting enabled, use its **Security → Report a vulnerability** flow. Otherwise contact the repository maintainer privately. Include the version, affected component, conditions and minimal reproduction details. Omit credentials, Telegram sessions, OAuth tokens, logs containing personal information and real deployment addresses.

Run GramHarbor as a dedicated unprivileged process, keep engine APIs private, and protect configuration and SQLite state. Use scoped storage roots and protect outgoing network access at the engine boundary. Refer to the [deployment guide](docs/deployment.md) and [Telegram session recovery](docs/telegram.md) if a session or runtime environment was exposed.
