# Telegram MCP roadmap

The project provides general-purpose Telegram access for agents: discover permitted
sources, retrieve original messages and files, and track changes. The calling agent
performs content analysis. Reading, downloading, writing and administration remain
separate capabilities with separate permissions.

This file tracks priorities and delivery status. Historical implementation contracts
are preserved in [docs/specs](docs/specs/README.md); current behavior is described in
[usage](docs/usage.md) and [configuration](docs/configuration.md). Future milestones
need a concrete contract before implementation; no delivery dates are assigned.

### Maintenance after 0.10.0

Reviewed the dependency updates together. The main and bundle locks are checked separately, and scheduled package tests compare fresh installations with the locked runtime.

Implemented stricter profile selection, exact CLI options, safer local storage and token rotation, and immediate POSIX HTTP restarts. Added regression tests for draft filtering before writes, cleanup after interrupted confirmations, empty file IDs and per-item message reference errors. See the [unreleased changes](CHANGELOG.md#unreleased) and [profile selection rules](docs/configuration.md#select-a-configuration).

Permission flags and folder IDs now require their documented TOML types. See the [upgrade examples](docs/configuration.md#check-permission-types-when-upgrading). [Draft verification](docs/outbound.md#native-drafts) distinguishes rejected writes from uncertain results and preserves the previous snapshot for inspection.

### 0.10.0 operator tooling

Capability-specific tool registration, local configuration editing, watch maintenance, draft recovery and optional outbound auditing are implemented. CI measures branch coverage, audits the distributed MCPB lock and checks platform-specific startup templates. See [operator commands](docs/configuration.md#local-operator-commands) and [autostart](docs/autostart.md).

The [0.10.0 validation record](docs/validation-0.10.0.md) includes tool counts for five permission profiles and live checks on a selected Telegram source.

### 0.8.1 maintenance and subsequent work

The patch scopes folder metadata to read permissions, rechecks the source before
attachment delivery, preserves rich drafts, reports file-listing failures and protects
server-owned files from import. Release builds audit the actual bundled lockfile.
The short setup and [privacy guide](docs/privacy.md) cover the local server and client.
The [0.8.1 validation record](docs/validation-0.8.1.md) covers the offline suite,
selected-source download and verified publication on PyPI, GitHub and the MCP Registry.

After 0.8.1, selected-source link search adds URL buttons for callers that opt in
and supply a bounded period in 0.9.0. Repeat registration of identical files remains a
future follow-up; batched draft retrieval is now implemented.

Single-message edits and deletions are part of 0.9.0. The tools use
local per-chat or folder rules, current Telegram rights, revision checks and the existing
operation journal. On 2026-11-25, a selected private two-person dialog verified editing,
sender-only deletion and revocation for both participants through MCP forms. The sender
reread the edited text and recovered the action receipts. The other participant confirmed
the edited text and both deletion visibility choices. Group moderation and channel deletion
have offline RPC coverage. See [single-message actions](docs/outbound.md#single-message-actions)
and the [0.9.0 validation record](docs/validation-0.9.0.md).

Outbound tests check server status while a confirmation form is open and inspect
the journal during dispatch. A simulated interruption before the receipt is saved
verifies that reopening the journal reports an unknown outcome.

Post-0.9.0 high-priority fixes tighten authentication-notice filtering to extracted
user-visible text and URLs with proximity rules and broader OTP/2FA patterns, keep
environment credential/session overrides out of saved `config.toml` files while
enforcing private ACLs and symlink rejection on `config.toml`, `account.session`,
and `mcp.token`, give file uploads a 120-second timeout ahead of the journal dispatch
marker, and reject malformed, out-of-range, non-ASCII, and `777000` references before
entity RPCs.

Subsequent medium-priority maintenance prevents `ToolCallGate.while_waiting` from
masking confirmation outcomes and keeps pre-dispatch `SERVER_BUSY`/`CATALOG_LOADING`
deferrals retryable under the same `idempotency_key`, deduplicates `get_status`
cooldowns over one policy snapshot, evaluates `get_chat` send capability in one peer
lookup without hiding transient failures, classifies `connect` bridge transport errors
and timeouts cleanly without `null` JSON fields, and improves offline local CLI
maintenance (`files remove` existence checks, real `operations prune-payloads`
previews, `operations list` filters, and `drafts list` access to preserved user draft
snapshots).

Security hardening closes remaining symlink/ACL gaps on runtime session opens
(including SQLite sidecars), `SessionLease` lock files, and `http_token` parent
directories, enables `secure_delete` and `auto_vacuum = FULL` in `OutboundStore`
(plus `secure_delete` in `CheckpointStore`), isolates the optional PDF/DOCX
extraction worker with an empty `cwd`, minimal `env`, POSIX resource limits,
best-effort Linux Landlock confinement, and a Windows Job Object, and expands
`private_upload_paths` plus consistent `O_NOFOLLOW | O_BINARY` file opens.

Performance, concurrency, and reliability work raises HTTP concurrency limits (`32`
stateless / `64` stateful SSE), reuses `connect` confirmation sessions with safe lazy
reconnection on the next request after daemon restarts (never replaying interrupted
calls), moves `OutboundStore` to a persistent single-thread SQLite connection with
`user_version` gating, `OUTBOUND_INCOMPATIBLE` validation mapping, and chunked
`prune_payloads`, offloads `DownloadStore`, `ExportStore`, `CheckpointStore`, and
`WatchStore` blocking I/O from the asyncio event loop (with in-memory session cooldown
caching), and removes N+1 RPCs and unbounded lock retention across `FileService.list`,
`DraftService.list` (20-peer batches, `WeakValueDictionary`, opaque `CursorStore`
cursors), and `MessageActionGateway` (`GetConfigRequest` TTL cache).

## Milestones

| ID | Status | Outcome |
| --- | --- | --- |
| M0 | Done | Reliable references, explicit public reads, batches, recovery and fresh authorization |
| M1 | Done | Opt-in public-channel search and recommendations without granting post access |
| M2 | Done | Topics, pins, counters, reactions, polls and bounded album retrieval |
| R1 | Done | Domain/application/adapter layers with explicit dependencies |
| R2 | Done (0.2) | Installable package, Windows support, shared local HTTP, client guides and release automation |
| R3 | Done (0.3) | Recoverable connections, bounded catalogs/search and compact typed responses |
| M3 | Complete for 0.4 | Selected attachment downloads with limits and resource delivery |
| M4 | Complete for 0.4 | Durable checkpoints, recent revisions and source-linked JSONL/Markdown exports |
| R4 | Complete for 0.4 | Bounded scope previews, early restricted search, reusable catalogs and concurrent calls |
| R5 | Complete for 0.4 | Named subscriptions, protected positions, permanent selected files and compact discovery |
| M5 | Complete for 0.5 | Bounded multi-source history, archived watch batches and usable monitoring prompts |
| R6 | Done | Feature-organized MCP and wire modules, bounded complexity, shared storage and faster tests |
| M6 | Released in 0.6.0 | Optional PDF/DOCX text extraction with bounded continuation and source/page provenance |
| M7 | Released in 0.7.0 | Buttons/direction/membership, auth-notice omission and opt-in drafts, reusable files, confirmed sends and bot callbacks |

The [0.8.0 changelog](CHANGELOG.md#080---2026-11-05) and
[validation record](docs/validation-0.8.md) cover recipient
policies, send inspection, build diagnostics and Windows storage repair. Selected-source
checks passed, and publication was verified on
[PyPI](https://pypi.org/project/telegram-context-mcp/0.8.0/),
[GitHub Releases](https://github.com/egor-fedorov/telegram-mcp/releases/tag/v0.8.0), and the
[MCP Registry](https://registry.modelcontextprotocol.io/v0.1/servers/io.github.egor-fedorov%2Ftelegram-mcp/versions/0.8.0).
The [0.7 validation record](docs/validation-0.7.md) preserves the initial outbound checks.
Post-release CLI guidance uses `--file-id=ID`, with a deterministic test for IDs starting
with `-`; this syntax already works in 0.8.0 and does not change the runtime.
0.8.1 includes the reviewed dependency and CI action updates. Routine dependency
changes now use one brief changelog entry per release, with details retained in PRs
and the lockfile. The test configuration explicitly selects function-scoped async
fixture loops to avoid an implicit default that the test plugin plans to change.
Branch protection still requires successful `checks`, including for owners, without
requiring every PR to be updated after each merge to `main`.
The [0.4 migration guide](docs/migration-0.4.md) applies to upgrades from 0.3;
[0.4](docs/validation-0.4.md) and [0.3](docs/validation-0.3.md) retain earlier validation.

## 0.5.1: security patch (released)

Telegram's service-notification chat `777000` delivers login codes. In 0.5.0,
all-chat access or a selected folder containing it made it readable. 0.5.1 excludes
it from all-chat and folder access, denies explicit, monitoring, export and download
requests with `ACCESS_DENIED`, and rejects allowlisting it. The fix was contributed in
[#34](https://github.com/egor-fedorov/telegram-mcp/pull/34) and ported onto R6 in
[#59](https://github.com/egor-fedorov/telegram-mcp/pull/59). The patch also ships R6;
tools, schemas and persisted state are unchanged. The
[0.5.1 validation record](docs/validation-0.5.1.md) tracks offline and selected-source
checks and publication verification under the [release procedure](docs/releasing.md).
The follow-up in [#62](https://github.com/egor-fedorov/telegram-mcp/pull/62)
checks canonical ASCII chat IDs before any grant,
closing a Unicode-digit alias bypass. Configuration rejects noncanonical allowlist
IDs. Regression tests exercise message and context reads through both MCP modes and
the real Telegram adapter with synthetic responses, asserting no entity or message
read occurs for a rejected ID. No live service-notification content is used.

Selected-source validation passed on 2026-10-28: history/search, messages/context,
album, photo and document/video downloads, checkpoints and exports, owned-client
reconnect, selected peer metadata, and saved-watch replay/acknowledgement after
reopening the service and stores. Offline `make check` passes 1478 tests with two
platform-specific skips. The release workflow passed, the published package and Registry
entry were verified, and fresh PyPI installations passed. The validation record lists
coverage limits and the initial CI transport timeout that passed on retry.

Verification Codes (`489000`) retains the normal configured access policy; the
unconditional exception remains limited to `777000`. The proposed blanket ban in
[#61](https://github.com/egor-fedorov/telegram-mcp/pull/61) was declined.

## R6: structural consolidation (done)

[R6](docs/specs/r6-structural-consolidation.md) reorganized the code after 0.5.0 without
changing public behavior: the MCP contract, persisted formats and existing test
assertions stayed fixed. The feature freeze has ended. Offline `make check` passes with
Ruff (`C901` at 15, no exceptions), ty and 1431 tests (two platform-specific skips) in
about 65 seconds on four cores; `make test-fast` takes about 40 seconds. MCP and wire
modules are at most 235 lines. No live Telegram validation was needed or performed.

Steps:

- Guardrails: Ruff `C901` at 15 with explicit markers on existing offenders, parallel
  pytest-xdist runs (`make check` from about 4.5 to 1.2 minutes on four cores), a `slow`
  marker with `make test-fast`, and fixtures pinning tool order and descriptions, wire/domain
  field parity and 0.5 persisted state.
- MCP tools by feature: `adapters.mcp` is a package whose server assembly registers seven
  feature modules in the advertised order; tool modules cannot import each other.
- Wire DTOs by feature: `adapters.wire` is a package with the same feature modules, shared
  `common` types and a split projection in `encoding`; schemas are unchanged.
- Query preparation: `QueryPreparation.prepare` runs named steps (source resolution, cursor
  resumption, topic check, first-page selection) and `history_spec` validates `get_history`
  arguments as a pure, separately tested function.
- Incremental pipeline: changes and history export share one forward reader and one
  publication transaction (export, permanent copy, checkpoint confirmation with rollback);
  protected-record omissions come from one domain helper.
- Watches: `WatchSweep` runs one bounded pass, `WatchDelivery` owns replay, archiving and
  acknowledgement of the pending batch, and its archive status is derived without changing
  stored state.
- Local storage: download and export stores share `TemporaryFiles` (lease, expiry, leftover
  cleanup, verified reads); checkpoint persistence is split into schema migrations and
  named write steps. Error codes and stored formats are unchanged.
- Telegram readers: topic history, album windows and global search pages are split into
  request, position and message steps with one shared page-issue collector. No function
  needs a `C901` exemption any more.

## 0.4 completion

Monitoring now batches selected peer metadata, supports acknowledgement with the next
poll, and bounds explicit watch creation. One unused baseline per source remains
protected; consumed chains retain independent protection. Conservative migration and
local preview/cleanup commands recover already full stores. Permanent copies include
source metadata and publish through bounded worker threads with cancellation cleanup.

Selected-source live checks exercised photo and video/document downloads, checkpoint
reopen/continuation, JSONL export integrity and owned-client reconnect. A manual test
through real STDIO MCP processes verified new-message delivery, exact replay after
restart, edits without a new post, duplicate acknowledgements and an empty final poll.
The validation record distinguishes agent-run checks from the maintainer-provided M4
report and records the limits of live coverage. Source content and credentials are not
part of the public record; disposable test state and files were removed.

Offline coverage includes 4200-poll and fresh-baseline retention regressions, large
catalog/scope fixtures, edit and retry behavior, access revocation, archive cancellation,
all transports and both schema modes. Tests are organized by layer, with focused
Telegram readers and shared explicit fixtures. Dependency and development-tool updates
receive manual review; CI checks supported Python/platform combinations and fresh
wheel/source installations.

## 0.5: monitoring workflows (released)

[M5](docs/specs/m5-monitoring-workflows.md) was released in 0.5.0 on 2026-10-27.

- `get_history` reads selected `chat_ids`/`folder_ids` over a fixed period in one
  traversal, with early `ordering="page"` results, `max_sources`/`max_messages` budgets
  (defaults 20/100), `SOURCE_LIMIT_EXCEEDED` before any read and resumable exhaustion.
- `get_watch_changes(save=true)` publishes each pending batch as a permanent JSONL copy
  before either acknowledgement path can commit it; retries, restarts and crashes reuse
  the same copy, and missing copies are rebuilt from the pending batch.
- `watch_digest` and `period_digest` prompts, with relative periods, calendar dates in a
  prompt or configured IANA `timezone`, exact folder titles and local watch-name
  completion, forwarded through STDIO, HTTP and `connect`. Templates treat Telegram
  content as data and bound each workflow. The vacancy digest is a documented preset.

Offline `make check` passes: Ruff, ty and 1403 tests (two platform-specific skips).
Selected-source live checks on 2026-10-27 verified bounded multi-source history,
prompt/completion discovery, archive replay across server restarts and recovery after
acknowledgement. The maintainer confirmed a bounded `watch_digest` workflow and
watch-name completion in Claude Code 2.1.310; archive integrity and persisted
acknowledgement were checked independently. The [0.5 validation record](docs/validation-0.5.md)
records environments, evidence and coverage limits. The release workflow passed its
full matrix, published both package artifacts and registered the matching MCP metadata.
Fresh PyPI installation and both CLI names were verified under the
[release procedure](docs/releasing.md).

## Distribution

The [MCP Registry integration (#39)](https://github.com/egor-fedorov/telegram-mcp/issues/39)
is complete with 0.5.0: the active entry points to the verified PyPI artifacts and
the package-named STDIO executable. The OIDC publication workflow remains independently
retryable; see the [release procedure](docs/releasing.md#mcp-registry-publication).

[Opt-in shared HTTP server autostart (#40)](https://github.com/egor-fedorov/telegram-mcp/issues/40)
is complete on Linux: the user unit and [lifecycle guide](docs/autostart.md) were
validated on Arch Linux with systemd 262.1. Two clients, failure recovery,
stop/restart, reinstall and removal passed. On 2026-10-28, the maintainer confirmed
automatic startup after reboot and login, followed by an authorized, connected
`get_status` response in Claude Code. The unit works with published 0.5.1; no
package release is needed to adopt it.

[Ship a validated MCPB bundle (#41)](https://github.com/egor-fedorov/telegram-mcp/issues/41)
is published in 0.6.0. One `uv` bundle uses the
release wheel and locked runtime dependencies, runs only the existing `connect`
proxy, and selects an external configuration file.
CI covers packaging, checksums, reproducibility and extracted launches on Linux,
Windows and macOS; release automation attaches the validated bundle separately from
the PyPI artifacts. The [installation and validation guide](docs/mcpb.md) records
the shared-server prerequisite. On 2026-10-29 the maintainer confirmed local QR login,
authorized connection and catalog/folder loading in Claude Desktop 4.29.0 on Windows
11 25H2, using the identified 0.5.1 preview artifact. The
[Windows report](docs/mcpb.md#windows-report-2026-10-29) records its checksum and limits:
bounded post reads, prompt/resource UI and lifecycle/recovery have not been manually
checked in Desktop. Initial acceptance covers installation, authorization and a
successful catalog call; the broader scenarios are optional follow-up coverage.
Manual macOS Desktop validation is unverified and does not block the first bundle.
The bundle and its checksum are attached to the 0.6.0 GitHub Release.

The optional [telegram-mcp Agent Skill](skills/telegram-mcp/SKILL.md) packages existing
reading and monitoring workflows for clients that support Agent Skills. It preserves
period budgets, recoverable acknowledgement and content trust rules, and detects the
optional extraction capability. [Installation](docs/clients.md#agent-skill) is separate
from the server and uses the same configured account and permissions. The skill is
MIT licensed and distributed in the repository; marketplace publication is separate.
Claude Code 2.1.312 on Linux passed synthetic client checks for discovery, bounded
continuation and acknowledgement conditions; see the installation guide for coverage.

## 0.6.0: selected document text extraction (released)

[M6: Selected document text extraction](docs/specs/m6-text-extraction.md) is released
in 0.6.0. The scope is optional local PDF/DOCX extraction, bounded inline
continuation, current source authorization and document/page provenance. Results expire
after 15 minutes; permanent extracted-text archives, OCR and voice transcription remain
outside this stage. Offline and selected-source live acceptance are required before release.

Implemented: `extract_attachment_text`, the optional `extraction` extra, isolated
parser processes, private expiring snapshots and access rechecks before every delivery.
The test suite covers real synthetic documents, limits, cancellation and all three
transports; clean wheel/source probes check installations both without and with the
extra. Local `make check` passes Ruff, ty and 1549 tests with two platform-specific
skips. The GitHub OS/Python matrix and clean-install checks pass. The live probe has
an explicit `--extract` mode. Selected-source live validation passed on 2026-10-29
for one DOCX and one single-page text PDF: initial extraction, continuation, replay,
source identity, PDF page provenance and the empty final slice. Temporary files were
removed and the shared server resumed authorized and connected. See the
[bounded validation record](docs/specs/m6-text-extraction.md#validation-record).
Release preparation, live validation and remote publication verification are complete.

Pre-release extraction fixes add bounded tolerant PDF recovery, OPC-based DOCX main
part resolution, a 32 MiB expanded-entry limit and a Linux-only 1 GiB worker address-space
cap. Recovery issues, source digests and pages survive continuation across all transports;
allocation failures and early worker exits are classified without exposing parser details.
Access revalidation remains before delivery, with one redundant post-download request
removed. Regression coverage includes malformed documents, native/Python memory errors,
worker cleanup, mid-call access changes and skill/API drift. The autostart guide preserves
the extraction extra during upgrades. Windows/macOS do not have an OS memory cap.
Local `make check` passes Ruff, ty and 1682 tests with two platform-specific skips.

The 0.6.0 release candidate repeated both selected live document checks successfully
on 2026-10-29 after the recovery/memory fixes. Continuation, replay, the empty final
slice, original digests and PDF page provenance passed. The normal shared service
resumed authorized and connected. The [release validation record](docs/validation-0.6.md)
records the successful artifact checks and remote publication verification.

The release also adds local `login --qr` for accounts whose login codes do
not arrive. It uses Telegram phone approval, terminal rendering, optional 2FA, bounded
expiry refresh and the existing session lease. Offline tests cover authorization,
expiry, rate limits, cancellation and secret-safe errors; clean installation probes
exercise rendering without an external executable. On 2026-10-29 the maintainer
reported successful QR login on Windows 11 25H2, followed by an authorized, connected
MCP response in Claude Desktop 4.29.0. The [Windows report](docs/mcpb.md#windows-report-2026-10-29)
records the confirmed scope; it does not establish live 2FA, expiry or failure coverage.

Dependency maintenance for 0.6 includes the reviewed
[HTTP/SSE and TLS refresh (#63)](https://github.com/egor-fedorov/telegram-mcp/pull/63)
and [pytest-asyncio update (#68)](https://github.com/egor-fedorov/telegram-mcp/pull/68).
Dependabot groups pytest's supporting packages with development tools.
Validation uses the current extraction and MCPB implementation, including transport,
clean-install and portable-bundle checks.

## M7: outbound workflows (released in 0.7.0)

The agreed stage is implemented in one focused PR: button metadata and revisions,
outgoing filters, channel membership, conservative authentication-notice omission,
immutable reusable files, native text drafts, durable idempotent
sends and confirmed private-bot callbacks. OCR is excluded. The
[outbound guide](docs/outbound.md) records permission, confirmation, storage and
recovery contracts, including limitations inherited from Telegram and MCP clients.
The documentation proposal in [PR #32](https://github.com/egor-fedorov/telegram-mcp/pull/32)
was used as design input, not merged as implementation.

Autonomous validation covers synthetic Telegram RPCs, restart recovery and actual
STDIO/HTTP/connect transports with test confirmation clients. Before release, validate
text drafts and revision conflicts, one text/file send, duplicate receipts and callbacks
on explicitly selected test recipients; check form acceptance/refusal in the intended client.
Selected-channel live validation in Codex on 2026-11-05 verified confirmation acceptance
and refusal, text drafts/conflicts, file integrity and duplicate receipts across a server
restart. It exposed a `get_send_status` union-envelope mismatch and a rejected native
file draft. The follow-up fixes receipt encoding and adds MCP/transport regression tests.
File drafts are deferred by maintainer decision: `file_id` now fails before any upload
or write, while reusable files and confirmed file sends remain available. See the
[0.7 validation record](docs/validation-0.7.md) for evidence and coverage limits. The follow-up passed
`make check` (1846 tests, two skips) and live receipt/refusal checks without new sends;
additional selected-channel checks verified outgoing/incoming search and synthetic
authentication-notice omission in direct reads, checkpoint output and saved JSONL exports.
The maintainer-selected private bot also passed button metadata, revision rejection,
confirmed callback, stored-receipt and duplicate-key checks. Selected-source live
validation is complete. The 0.7.0 release candidate updates package/Registry versions,
installation pins and release notes. Full local checks and isolated wheel/sdist installs,
extraction probes, MCPB validation/rebuild and bundle smoke checks passed. The release
workflow repeated checks on the tagged commit and published successfully on 2026-11-05.
PyPI/GitHub artifact hashes, the MCPB's embedded wheel and checksum, exact release notes,
the active Registry entry and a fresh PyPI invocation were verified. File drafts and
OCR remain deferred; other clients' outbound confirmation UIs remain unverified.

## 0.8.0: outbound policies and inspection (released)

### Outbound inspection and build diagnostics (released in 0.8.0)

Implemented recipient metadata previews without history, exact sent-message verification,
receipt lookup by idempotency key and bounded account-bound journal pages. Verification
separates the persisted receipt, fresh reread and text/attachment metadata comparisons;
it grants no surrounding-history or download access. Indexed journal migration preserves
legacy records and keys; unknown timestamps/digests remain unknown. Server/proxy versions
are reported separately with a frozen source-build commit when available.

Offline coverage includes lost-response recovery, restart and permission revocation,
account/peer isolation, changed or unavailable messages, legacy migration, pagination and
all three MCP transports in both protocol modes. Selected-recipient live validation passed
for metadata previews, exact sent-message verification, journal filters and receipt recovery
after restart and grant revocation; publication of 0.8.0 is verified.
Local `make check` passes Ruff, ty and 2003 tests with two platform-specific skips;
the updated Agent Skill also passes its standalone validator.

Follow-up Windows diagnosis traced malformed journal indexes to a text-mode `os.open`:
the CRT removed a trailing Ctrl+Z byte before SQLite opened the file. Private databases
now use binary mode; the affected derived date index is rebuilt from preserved table data.
Regression coverage verifies byte-for-byte preservation, native Windows truncation without
a write, and recovery of a deterministically truncated journal index. Production error
redaction and journal timestamp formats remain unchanged.
Local `make check` passes Ruff, ty and 2006 tests with three platform-specific skips.

### Outbound recipient and confirmation policies (released in 0.8.0)

Implemented local-only all-chat writes, one-off confirmed sends to people/private bots,
and independent confirmation settings for text, files, callbacks and user-draft overwrites.
The original defaults and action flags remain. Read access stays separate; draft listing
with all-chat writes is bounded to readable sources. New journal entries pin recipient
identity and permission basis across retries, retain old-record compatibility and distinguish
form approval from configuration authorization. A stricter confirmation policy applies
before another dispatch; uncertain callbacks never re-execute. See the
[outbound guide](docs/outbound.md#recipient-modes-and-independent-forms).

Offline checks cover permission modes, per-action forms, alias reassignment, revocation,
restart recovery and MCP transports. Local `make check` passes Ruff, ty and 1945 tests
with two platform-specific skips; skill metadata/API checks and its standalone validator
also pass. Selected-source live validation passed for all-chat text/file sends without forms
and one-off human refusal/acceptance through a dedicated MCP client. The production
configuration remained unchanged; publication of 0.8.0 is verified.
The Windows CI follow-up makes the existing archive responsiveness test wait for an
explicit worker signal with a filesystem-setup budget, retaining the short event-loop
responsiveness assertion and cancellation cleanup checks.

[Dependabot PR #84](https://github.com/egor-fedorov/telegram-mcp/pull/84) updates the
reviewed `pyasn1` lock entry to 0.6.5 for four decoder CPU-exhaustion advisories.
Source installs and the 0.8.0 MCPB use the patched lock. The published 0.7.0 artifact
remains immutable; replace it with the published 0.8.0 bundle. The
[0.7.0 validation record](docs/validation-0.7.md#dependency-follow-up-identified-after-publication)
retains the release-time dependency and bounded reachability review.
Validation passed: `make check` (1846 tests, two skips), PyPI artifact-hash comparison,
and a disposable MCPB's manifest/rebuild/proxy checks with 0.6.5 in its embedded lock.

## Later decisions

File drafts, OCR, voice transcription and broader chat
administration remain separate decisions with explicit permission contracts.

Broader change journals, multi-source exports, saved searches, local text/semantic
indexes, scheduled monitoring, administration and isolated account profiles also
remain later decisions. Prioritize concrete usage and bug reports from 0.5.

Preserve original content and links; summaries must not replace them. Basic retrieval
should require neither a built-in LLM nor a persistent message database. Features
should address demonstrated needs and retain explicit permissions and bounded work.

## Working process

Start a Conventional Branch from current `main` for one bounded change. Add appropriate
offline checks and documentation, open one focused PR, wait for the required GitHub
`checks` job and follow the [merge policy](CONTRIBUTING.md#merge-policy). Record
completed work here and public changes in [CHANGELOG.md](CHANGELOG.md). Archive detailed
completed contracts under [docs/specs](docs/specs/README.md). See the separate
[release procedure](docs/releasing.md).
