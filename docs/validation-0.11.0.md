# 0.11.0 validation

## Scope and reproducibility

Compared with [0.10.0](https://github.com/egor-fedorov/telegram-mcp/releases/tag/v0.10.0), this release changes permission and profile validation, HTTP recovery, draft and receipt handling, search, storage, archiving, worker reporting and dependency resolution. See [#118](https://github.com/egor-fedorov/telegram-mcp/pull/118), [#119](https://github.com/egor-fedorov/telegram-mcp/pull/119), [#123](https://github.com/egor-fedorov/telegram-mcp/pull/123) and [#126](https://github.com/egor-fedorov/telegram-mcp/pull/126).

On 2026-12-26 the Linux integration of `c0aa76f` with `699b909` passed `make check` with 2,526 tests passing and seven skipped. A separate coverage run on the PR head measured 93% overall, 98% for the operation journal and 95% for outbound storage. The [release baseline](https://github.com/egor-fedorov/telegram-mcp/commit/15cdefe1b7652e72cdcb81275cc5e7602966abe2) has the same source tree. Offline checks exercise isolated profiles, token rotation, port ownership and restart, interrupted confirmations, mismatched source identities, quota rollback, older journals, protected checkpoints and worker failures. The transport suite covers STDIO, HTTP and the local proxy. The [PR check run](https://github.com/egor-fedorov/telegram-mcp/actions/runs/51936804182) includes Windows exclusive port binding and macOS startup template checks.

## Selected-source checks

Used one approved test channel and one private bot on Linux. A dedicated Python MCP client ran the checkout in legacy mode with temporary local stores. The operator relayed explicit human decisions from Codex to MCP forms. Native Codex and Claude Desktop confirmation widgets were outside this run. No global search, dialog catalog, real application or account-wide watch was used.

- Created a disposable text draft, changed its revision, rejected the stale revision with `DRAFT_CONFLICT` and cleared only the unchanged test draft.
- A timed-out relay and an explicit refusal both produced `CONFIRMATION_DECLINED` without dispatch. Separate approvals sent a synthetic text and a 38-byte file with a caption. Both were verified by rereading. A new service instance returned the identical text receipt for the original key without sending again.
- One confirmed private bot callback completed. The stored receipt matched the returned result. Interruption during observation and an uncertain RPC outcome were tested offline.
- A mixed message batch retained both copies and indexed the invalid entry. The retrieved file and archive matched the original SHA-256. Baseline creation, checkpoint continuation, a saved export, watch replay and final acknowledgement passed.
- A broadcast search initially returned `TELEGRAM_ERROR`. After local sender filtering, both traversal orders matched the control histories for `sender_id` plus `has_link`. The channel had one match in 12 messages and the bot had 25 in 25. Groups, Saved Messages and private human chats used synthetic fixtures.
- Intermittent connection failures were reported as unavailable authorization checks. Reconnecting and checking the shared service after restoring it confirmed both authorization and connectivity.

No new live phone login, QR scan or desktop installation was performed. Document parser checks used synthetic files and clean installations. No account data is included here.

## MCP sizes

UTF-8 bytes of minified SDK results with null optional fields omitted. The standard history fixture returned 10,260 characters in 32,328 bytes including both representations.

| Profile | Tools | Compact listing | Full listing |
| --- | ---: | ---: | ---: |
| Read | 23 | 27,035 | 125,392 |
| Drafts | 27 | 28,840 | 131,571 |
| Inspection | 26 | 29,248 | 135,049 |
| Message actions | 28 | 30,550 | 136,787 |
| All capabilities | 39 | 36,980 | 156,218 |

| Allowed chat IDs | Default status | Compact status |
| ---: | ---: | ---: |
| 0 | 2,368 | 2,784 |
| 1,000 | 38,366 | 3,146 |
| 10,000 | 362,366 | 3,148 |

## Local work per page

Each row used a fresh Linux process, a fake backend and 24 consecutive 30-chat pages. The status timer started before scheduling each page, yielded to it once and stopped when a concurrent default status call returned. RSS is the increase in the process high-water mark after fixture construction. Timings are illustrative single runs.

| Chats | Implementation | Cursor bytes charged | RSS increase (KiB) | Total seconds | Slowest status (ms) |
| ---: | --- | ---: | ---: | ---: | ---: |
| 3,000 | Before | 9,059,728 | 91,164 | 2.196 | 275.28 |
| 3,000 | Shared snapshot | 998,475 | 7,856 | 0.069 | 20.31 |
| 10,000 | Before | 30,231,424 | 294,796 | 7.166 | 631.13 |
| 10,000 | Shared snapshot | 3,329,790 | 22,912 | 0.137 | 43.95 |

The first poll after reopening an unchanged watch opened the checkpoint database three times for each of 1, 100 and 1,000 sources. It requested one, one and ten peer batches respectively. Concurrent summary and name reads for ten pending watches with a million characters each took 1.3 ms and peaked at 23,769 traced Python bytes after setup. SQLite native allocations are excluded.
