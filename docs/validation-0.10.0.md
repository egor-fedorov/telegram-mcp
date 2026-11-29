# 0.10.0 validation

On 2026-11-29 the release candidate passed `make check` on Linux with 2,279 tests passing and three platform-specific skips. The suite covers tool listing and dispatch over STDIO, HTTP and the `connect` proxy, plus operator commands against disposable local profiles. [Implementation and CI](https://github.com/egor-fedorov/telegram-mcp/pull/111)

## Selected-source checks

The live probe read two history pages from one maintainer-selected test channel, fetched a selected message and its context, and verified a 140,229-byte photo through both the MCP resource and its archived copy. It reopened a checkpoint, continued polling, read an export resource, reconnected to Telegram and read history again. Two batched peer checks and watch creation succeeded in temporary local storage.

The extraction worker read a selected PDF and DOCX. For each document, the probe verified that reading from a text offset reproduced the same excerpt and retained the source hash and message reference. The shared service resumed after the probes. Outbound actions were tested with synthetic data. The macOS and Windows CI jobs validate the startup templates.

## MCP response sizes

The 30-message history fixture returned all 10,260 text characters in a 32,328-byte MCP result, including its text and structured representations. The table gives UTF-8 byte counts for minified `tools/list` results with absent fields omitted.

| Enabled capabilities | Tools | Compact bytes | Full bytes |
| --- | ---: | ---: | ---: |
| Default | 23 | 28,943 | 126,100 |
| Drafts only | 27 | 30,945 | 132,476 |
| Message editing only | 27 | 32,200 | 136,225 |
| Outbound inspection only | 26 | 31,458 | 136,108 |
| All outbound capabilities | 39 | 40,322 | 158,409 |
