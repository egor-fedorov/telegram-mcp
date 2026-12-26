# Configuration and access

[Quickstart](../README.md) · [Clients](clients.md) · [Troubleshooting](troubleshooting.md)

Configuration is local UTF-8 TOML. Start with [config.example.toml](../config.example.toml)
or let `telegram-mcp login` create it. Login prints the exact path. Default locations
come from `platformdirs` for the current operating-system user, outside the checkout.
The Telegram session defaults to `account.session` in the application's user-data
directory; the HTTP token defaults to `mcp.token` in the same directory.

## Select a configuration

Place `--config` before the command:

```sh
telegram-mcp --config /absolute/private/config.toml configure
telegram-mcp --config /absolute/private/config.toml serve --transport http
```

Each client proxy must use that same configuration:

```sh
telegram-mcp --config /absolute/private/config.toml connect
```

The path selection order is `--config`, then `TELEGRAM_MCP_CONFIG`, then the default
user configuration path. Use the complete option name once. If you select a file
explicitly, it must exist unless you are creating it with `login`. A missing default
profile still permits first-time setup. An empty TOML file uses the default settings.
For independent profiles, set distinct session paths, HTTP tokens and ports.

These environment variables override their TOML fields.

| Environment variable | TOML field |
| --- | --- |
| `TELEGRAM_API_ID` | `api_id` |
| `TELEGRAM_API_HASH` | `api_hash` |
| `TELEGRAM_SESSION_PATH` | `session_path` |

`session_path`, `http_token_path`, `archive_directory` and entries in
`allowed_upload_directories` must be nonempty. Omit `archive_directory` to disable the
archive and use `allowed_upload_directories = []` to clear upload access. Paths expand
`~` and resolve relative to the process working directory. A session
path without the `.session` suffix receives it automatically. Use absolute paths
when clients may start in different working directories. In TOML, Windows paths can
use literal strings, for example `session_path = 'C:\Users\you\private\account.session'`.

The server reads its configuration on startup. Restart it after editing permissions,
port, or paths. A proxy's settings select the endpoint and token; they do not override
the server's read policy or create per-client permissions.

### Check permission types when upgrading

Permission flags require unquoted TOML booleans. Folder IDs require integers.
Earlier versions accepted some strings and numbers as booleans and interpreted
`[true]` as folder ID `[1]`. Check which sources you intended to authorize
before correcting the file.

| Previously accepted | How to update |
| --- | --- |
| `allow_all_chats = "yes"` | Use `false` for restricted access. Use `true` only if you intend to grant account-wide reads. |
| `allow_drafts = 1` | Use `true` to enable drafts or `false` to disable them. |
| `allowed_folder_ids = [true]` or `["7"]` | Use verified numeric IDs such as `[7]`, or `[]` for no folder grants. |

Run `telegram-mcp --config /absolute/private/config.toml config check` before
restarting. Invalid settings stop startup and identify the key or list element.
The check leaves the file untouched. Interactive `configure` still accepts yes/no
answers and writes typed TOML values.

### Outbound permissions

The outbound stage adds `allow_drafts`, `allow_send_messages`,
`allow_send_files` and `allow_bot_callbacks` (all false), plus
`allowed_write_chat_ids` and `allowed_upload_directories` (both empty). Upload directories
also expand `~` and become absolute paths. A recipient needs both ordinary read access
and an explicit write ID by default. The 0.8.0 `allow_all_write_chats` and
`allow_one_off_sends` add broader recipient modes. Independent forms use
`require_send_message_confirmation`, `require_send_file_confirmation`,
`require_bot_callback_confirmation` and `require_draft_overwrite_confirmation`.
These policies have no environment or MCP overrides.
`configure --section outbound` edits them in the local file. See
[outbound workflows](outbound.md#recipient-modes-and-independent-forms) for precedence,
defaults and the read checks retained by drafts, callbacks and replies.

The local `[message_actions]` table enables previews when it contains a rule. Editing and deletion tools appear only for actions granted by a rule. Set the selector, target class, action and form
policy together. See the [configuration example and permissions](outbound.md#single-message-actions).

## QR login

Available in version 0.6 and later. Stop the session-owning server first:

```sh
telegram-mcp --config /absolute/private/config.toml login --qr
```

On your phone, open Telegram **Settings > Devices > Link Desktop Device**, select
the intended account, and scan the latest QR displayed in the terminal. No phone
number or login code is requested. The usual `api_id` and `api_hash` are still required;
login prompts for them if missing. If Telegram requires a 2FA password, enter it in
the local non-echoing prompt. A rejected password ends this attempt with
`AUTH_PASSWORD_INVALID`.

The command reuses the configured session and preserves access settings. An already
authorized session succeeds without generating a QR or changing accounts. Expired
QR codes refresh automatically, with at most three codes per invocation; `Ctrl+C`
cancels. A Telegram rate limit stops immediately and reports the required wait.
Restart the server after login, then check MCP `get_status`.

Run this yourself in a Unicode terminal with interactive input and output, such as
Windows Terminal. Rendering uses the bundled Python dependency; no `qrencode`, image
viewer or separate executable is required. Login does not write QR images or print
the underlying login URL. Do not share or redirect the QR, which authorizes account
access. Ordinary `login` keeps the phone/code flow; QR mode does not fall back to it.

## Choose the permitted sources

```toml
allowed_folder_ids = [2]
allowed_chat_ids = ["-1001234567890"]
allow_all_chats = false
allow_public_channel_reads = false
allow_public_channel_discovery = false
allow_attachment_downloads = false
```

Folder IDs are integers; chat IDs are strings containing Telethon marked peer IDs.
Run `telegram-mcp catalog` while the server is stopped to inspect your account's
folder/chat metadata. The local catalog does not output message text.

MCP folder listings and title lookups expose only the configured folders, or all
folders under `allow_all_chats`. Their explicit peer lists include only readable
chats. An allowed chat ID on its own makes no folder visible. Use the local catalog
to find folder IDs when setting up an empty allowlist.

| Setting | Effect |
| --- | --- |
| `allowed_folder_ids` | Permits chats selected by those Telegram folder rules |
| `allowed_chat_ids` | Adds explicitly permitted chats |
| `allow_all_chats` | Permits all account chats instead of restricting reads to the allowlist |
| `allow_public_channel_reads` | Additionally permits an explicitly selected public broadcast channel |
| `allow_public_channel_discovery` | Enables public-channel search and recommendations; grants no post-reading permission |
| `allow_attachment_downloads` | Enables selected downloads from already permitted sources; default `false` |

All four flags default to `false`; both allowlists default to empty. `configure`
prompts separately for each flag, including `allow_all_chats`. Enter keeps the existing
value. Enter also preserves existing folder/chat lists; to clear a list, set it to
`[]` in the TOML file. Choose `n` explicitly to turn off an enabled flag.

Public-channel access is checked against fresh metadata: the source must be a broadcast
channel with a primary or active additional username. It does not permit private dialogs,
groups, or linked discussion groups. It applies only to explicit references or `chat_ids`
within the request; it does not expand `list_chats` or searches without a selector.
Discovery remains independent even when `allow_all_chats` is enabled.

Telegram service notifications (`777000`) deliver login codes and are never readable:
all-chat and folder access exclude them, explicit reads return `ACCESS_DENIED`, and
listing them in `allowed_chat_ids` is a configuration error.
Verification Codes (`489000`) follows the normal access policy: it is not permitted
by default, but an allowlist, selected folder or `allow_all_chats` can permit it.
The unconditional exception applies only to `777000`.
Policy IDs use ASCII decimal digits with an optional minus sign and no leading zeros,
whitespace or plus sign. Noncanonical IDs in message references return `INVALID_REFERENCE`
before any read; noncanonical `allowed_chat_ids` entries are configuration errors.

Folders form a union; explicit `chat_ids` intersect with selected folders. Query filters
cannot expand server permissions. Comments and parent replies from another chat require
permission for that other chat. No operation automatically joins a source.

## M4 local state

Change tracking and text export use ordinary read permissions; they do not enable
attachment downloads or add source grants. Source builds store checkpoint metadata
under `platformdirs.user_data_path("telegram-mcp")/checkpoints/<session-path-hash>/`
and temporary exports under the corresponding user-cache `exports/<session-path-hash>/`
directory. These are outside the checkout and protected with private POSIX modes or
Windows ACLs. No new TOML setting is required.

Checkpoint state contains canonical IDs, positions, dates and fingerprints, not message
bodies. The authorization binding prevents reusing positions with a replacement login.
Keep the client token to resume; deleting its local database loses those positions.
Current checkpoint heads are protected from capacity eviction for 30 days; continuing
an unchanged head renews its expiry. Superseded tokens may be evicted under the 4096
snapshot / 64 MiB limit. If only protected positions remain, writes fail with
`CHECKPOINT_STORAGE_FULL` and preserve the input. Independent branches retain separate
heads. Expiration never silently creates a new baseline.

Named subscriptions use a separate `watches/<session-path-hash>/watches.sqlite3` in the
user-data directory. They store positions and one unacknowledged response per name,
including its message text. They have no TTL or automatic eviction; the shared limit
is 64 subscriptions / 64 MiB. A full store fails without discarding state. Names and
positions belong to the authorization, not a client; use different names for independent
consumers. See [monitoring usage](usage.md#monitor-a-folder-or-selected-sources).

Temporary exports expire after 15 minutes or shutdown, with a separate 100 MiB / 32-file
quota. These tools use the existing read budgets and never run background Telegram polling.

## Permanent copies and tool schemas

```toml
# Disabled unless a directory is configured AND the tool receives save=true.
archive_directory = "/absolute/private/telegram-archive"
mcp_schema_mode = "compact"
```

`save=true` on `download_attachment`, `export_history`, or file-output `get_changes`
creates a private, uniquely named copy under `archive_directory`. No caller-supplied
destination is accepted. The result's `saved_file` identifies its path, size, SHA-256
and save time. Copies survive expiry and shutdown and are never automatically removed.
The ordinary 20 MiB per-file limit remains; there is no total archive quota. Manage disk
space and delete unwanted copies yourself. Configuring the directory does not enable
downloads or expand source access. `get_status.archive_enabled` reports its availability.

`get_watch_changes(save=true)` uses the same directory for each pending
watch batch: one JSONL copy plus `metadata.json` naming the watch, batch and sources,
written before acknowledgement and reused on retries. See
[saving watch batches](usage.md#save-watch-batches-before-acknowledging).

`mcp_schema_mode="compact"` omits optional output schemas from `tools/list`; `"full"`
advertises them. Both preserve input schemas, typed server-side output validation,
and identical response JSON. Restart the server and refresh client tools after changing
this setting. `configure` preserves these TOML fields; use `configure --section storage` to edit the directory.

## Prompt time zone

```toml
timezone = "Europe/Moscow"  # IANA name; default "UTC"
```

The `period_digest` prompt interprets calendar dates (`YYYY-MM-DD`) as midnight in its
`timezone` argument, falling back to this setting, and shows rolling periods in that zone.
Only IANA zone names are accepted; unknown names are configuration errors. Skipped or
repeated local midnights are rejected instead of guessed. Aware timestamps keep their own
offsets. Windows installations include the `tzdata` package because Windows has no system
zone database. Restart the server after changing it; use `configure --section storage` to edit it.

## Transports and the shared session

| Command | Owner of the Telegram session | Lifetime |
| --- | --- | --- |
| `serve` or `serve --transport stdio` | This process | Managed by one MCP client |
| `serve --transport http` | This process | Foreground process, managed by a terminal or the optional Linux user service |
| `connect` | The existing HTTP server | Proxy managed by an MCP client |

HTTP binds to `127.0.0.1` only and serves Streamable HTTP at `/mcp`. Configure its port
and optional token-file location in TOML:

```toml
http_port = 8765
# http_token_path = "/absolute/private/mcp.token"
```

`http_port` accepts 1–65535. There is no public-bind or remote-server mode. Start the
server explicitly before connecting clients. `connect` reads the token from the local
file and sends it as bearer authentication; it does not create the token, start a daemon,
or fall back to standalone STDIO if the server is unavailable. The optional
[per-user autostart service](autostart.md) starts the same HTTP command at login.

Every connected client belongs to the same local user and trust boundary. They share
one account, one read policy, and in-memory cursor state. A cursor is not a per-client
authorization boundary. Stopping a proxy does not stop the server; restarting the
server invalidates all cursors. All transports admit up to four tool/resource calls at
once, with a FIFO queue of 16 additional calls and a 120-second queue wait. Queue
overflow or timeout returns `SERVER_BUSY` with a five-second retry delay. Queued work
does not run after cancellation. Downloads remain serialized. Named subscriptions
serialize calls only for the same name; independent watches, checkpoints and exports
can overlap within the common admission limit.

Only one process can hold the Telegram session lease. Stop the shared HTTP server or
standalone STDIO process before local `login`, `configure`, `catalog`, or `status`.
Use MCP `get_status` during normal operation. The lock works on Windows, macOS, and
Linux; removing its file while a process is running is not a way to release it safely.

## Files and credentials

The HTTP server creates a random bearer token when its token file does not exist.
It restricts that token to `0600` on POSIX and a current-user ACL on Windows. Failure
to protect or read the token prevents HTTP startup. Configuration and session files
also need a private user directory: their Windows access depends on profile or custom
directory ACLs. Unix permission bits do not replace Windows ACLs. Do not put these
files in shared folders, source control, or client JSON.

Use a dedicated token file separate from the configuration, session, databases, audit
log and their lock files. Preview the target with `telegram-mcp token rotate`. Stop
the server and proxies, then run `telegram-mcp token rotate --apply` with the same
profile. Restart the server and reconnect clients. This rotates local MCP access only.
Your Telegram account stays signed in. If the file contains unrelated data, select a
new dedicated path and leave the existing file intact.

The server creates private storage directories when needed. It preserves permissions
on existing directories. For archives, caches and SQLite state, use a dedicated directory
you control. On POSIX it must belong to you and have no group or other write bits.
On Windows the directory must be owned by your account, Local System or the built-in
Administrators group. Do not grant write access to other users. Each new archive copy
gets its own private subdirectory.

The Telegram session contains account access keys. The read-only tools and allowlists
constrain this application, not the account credentials themselves. Login codes and
2FA passwords are entered interactively and are not saved in the TOML file.

## Retrieval budgets

| Field | Default | Accepted values |
| --- | --- | --- |
| `rpc_timeout_seconds` | `20` | Greater than 0, at most 60 |
| `max_dialogs` | `10000` | 1–100000 |
| `catalog_cache_ttl_seconds` | `300` | 0–300 seconds; 0 disables completed-snapshot reuse |
| `catalog_cache_stale_seconds` | `300` | 0–300 seconds after the TTL; 0 disables serving an older snapshot during refresh |
| `rpc_pages_per_call` | `12` | 1–100 |
| `cursor_ttl_seconds` | `900` | Positive integer |
| `max_cursors` | `128` | Positive integer |

Cursors additionally share a fixed 64 MiB serialized-data budget. They are process-local
and may expire or be evicted. Increasing a timeout or page budget does not bypass
Telegram's FloodWait. See [usage](usage.md#retrieval-rules) for continuation and text budgets.

## Catalog freshness and recovery (0.4)

Each catalog-dependent call checks authorization and retrieves current folder definitions
with `GetDialogFilters`. Removing a folder, changing its categories, or explicitly
excluding a chat affects the next call, including cursor continuation. A failed check
does not release buffered messages; the original cursor remains reusable. Explicit
public-channel grants still use fresh channel metadata.

Dialog metadata has a separate cache. By default, a completed snapshot is reused for
five minutes. The first access after that starts one shared background refresh and may
serve the previous complete snapshot for up to another five minutes. Age is measured
from scan completion; Telegram pagination is not atomic. Unread, mute, archive and
contact state, and newly joined dialogs, can lag until the next completed scan. Current
folder rules are applied to that cached state. Lower the TTL/grace or set the TTL to
zero to require new scans. Existing explicit TTL settings retain their value.

A cold load or a snapshot beyond the hard age limit waits up to five seconds for the
shared worker, then returns `CATALOG_LOADING`. The worker scans in batches of up to five
RPC steps or five seconds of work before yielding; each RPC keeps its configured timeout.
It publishes only complete snapshots and stops on failure. Network errors preserve
committed progress and an age-valid snapshot. A later call can resume after any retry
deadline; there is no periodic polling or automatic delayed retry. Inactive unfinished
builds expire after 15 minutes, and shutdown cancels the worker. Local `catalog` waits up to five minutes. The access section of `configure` fetches folder names directly without scanning dialogs.

Explicit source reads skip the catalog when no configured folder grant or requested
folder selector is involved. An unknown numeric entity requires a username/link;
it does not silently start a complete dialog scan. A normal timeout or reconnection
with unchanged authorization preserves the snapshot. Authorization loss or replacement
invalidates both completed and unfinished state. See [migration guidance](migration-0.4.md).

## Selected download limits

`allow_attachment_downloads` is the only additional setting; `configure` preserves
its current value on Enter. Fixed limits are 20 MiB per attachment, 60 seconds per
operation, 100 MiB / 32 temporary files, and a 15-minute lifetime. `get_status` exposes
`attachment_max_bytes`, `download_max_bytes`, `download_max_files`, and
`download_ttl_seconds`. See [download usage](usage.md#download-a-selected-attachment)
for selection, storage cleanup and resource delivery. Proxy settings do not grant downloads.

## Local operator commands

`configure` edits the access section using folder IDs and names from Telegram. Enter keeps a value and `[]` clears a list. Use `configure --section` with `storage`, `outbound`, `message_actions` or `logging` to work offline. Review the changed fields and answer the save prompt. Unedited TOML values and comments survive both configuration and login.

```sh
telegram-mcp config check
telegram-mcp doctor
telegram-mcp watches list
telegram-mcp watches inspect jobs
telegram-mcp watches prune-inactive
telegram-mcp watches delete jobs
telegram-mcp watches delete jobs --apply
telegram-mcp token rotate
telegram-mcp token rotate --apply
```

`config check` validates local TOML and effective environment overrides. An explicitly selected missing file returns an error. `doctor` reports credential presence, session and HTTP lock state, and token readiness offline. Stop the session owner before watch maintenance. List, inspect and delete operate on the active authorization. Inspection shows subscription metadata. Deletion with `--apply` discards that watch and its pending batch.

After a new login, `watches prune-inactive` previews only aggregate binding, watch and byte counts from other logins. Review the counts and confirm that the current login is the one you want to keep. `watches prune-inactive --apply` irreversibly deletes those older watches and their pending deliveries under the session lease. It never transfers them to the current account.

The watch and outbound databases migrate to schema version 2 on first use. Stop all owners and back up the private state before upgrading. An older binary cannot open the migrated databases. Rolling back to a snapshot can lose newer receipts, so reconcile recent sends before retrying.

Use the full `--apply` flag. The CLI rejects abbreviated options. [Token rotation](#files-and-credentials) reports the target path, port and result without printing the secret.

Set `log_level` to `DEBUG`, `INFO`, `WARNING` (default) or `ERROR`. Enable `http_access_log` to write method, route and response status to stderr. Enable `outbound_audit` to retain UTC timestamps, action, outcome, known chat/operation IDs and issue codes in a private `*.outbound-audit.jsonl` beside the session. The log rotates at 5 MiB with three backups. Message bodies, file names, raw references, bearer tokens, idempotency keys and confirmation forms are excluded.
