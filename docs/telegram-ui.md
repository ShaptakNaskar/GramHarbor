# Telegram appearance

Open `.start` in Saved Messages for quick access and checked service status. `.help` builds its directory from the commands available on your instance. Use `.help downloads` for a category or `.help dl` for individual usage.

![Light preview of the GramHarbor welcome dashboard and Downloads help](images/telegram-light.png)

## Choose a theme

| Command | Appearance |
| --- | --- |
| `.theme` | Show the current theme and available choices |
| `.theme modern` | Bold headings, restrained symbols and a short divider |
| `.theme minimal` | Quiet spacing and text status labels |
| `.theme terminal` | Monospace section headings and compact bracketed states |

Modern is the default. Your theme persists across restarts. Telegram clients apply their own message colors and typography in light and dark mode. Commands and task IDs use Telegram’s native monospace entities.

## Brand the welcome and help views

`.branding` shows the configured name, tagline, theme and cover state. Use `.brand name GramHarbor` or `.brand tagline Your personal cloud assistant` to change the text. Reply to a still image with `.brand cover` to set a cover. The welcome, help, about and branding views can use a photo caption. When a full view exceeds the caption budget, the cover uses a brief branded caption and the view follows as text.

## Follow a transfer

`.status` shows task activity. `.status ID` opens one task. Progress updates edit the same message, and that message becomes the receipt when delivery completes. An unknown total is shown as unknown. `.sysinfo`, `.disk` and `.services` show host usage and service checks. Drive configuration appears as a setup state until an actual Drive operation is requested.

![Dark preview of an active GramHarbor download and a finished delivery receipt](images/telegram-dark.png)

The previews use the Telegram renderer with generic branding and sample data. Exact spacing and glyphs depend on the Telegram client.
