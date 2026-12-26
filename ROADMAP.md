# Telegram MCP roadmap

Telegram Context MCP reads permitted sources, tracks changes and offers opt-in outbound actions. The calling client analyzes content. Keep access explicit and work bounded.

## Current maintenance

- Recover bot replies after interruption and surface journal capacity, cooldown freshness and optional compact status. See [receipt recovery](docs/outbound.md#confirm-and-recover-sends).
- Release completed export checkpoints, keep active branches protected and provide [offline watch maintenance](docs/configuration.md#local-operator-commands).
- Bound metadata preparation, share catalog snapshots, verify source identity and preserve HTTP overload delays. Keep [watch delivery](docs/usage.md#save-watch-batches-before-acknowledging) explicit.
- Validate profiles and drafts before writes. Bound login requests, manifest reads and document processing. Audit the main and packaged locks and compare clean installs with reviewed versions.

## Delivered

| Release | Scope |
| --- | --- |
| [0.11](docs/validation-0.11.0.md) | Recovery, source checks, bounded reads and operator diagnostics |
| [0.10](docs/validation-0.10.0.md) | Capability-specific tools, operator commands and autostart templates |
| [0.9](docs/validation-0.9.0.md) | Single-message actions and button URL search |
| [0.8](docs/validation-0.8.md) | Recipient policies, operation inspection and build identity |
| [0.7](docs/validation-0.7.md) | Drafts, registered files, sending and callbacks |
| [0.6](docs/specs/m6-text-extraction.md) | Optional PDF and DOCX text extraction |
| [0.5](docs/specs/m5-monitoring-workflows.md) | Folder history and monitoring workflows |
| [0.4](docs/migration-0.4.md) | Downloads, export, durable changes and watches |
| [Earlier milestones](docs/specs/README.md) | Discovery, navigation, shared HTTP, packaging and layered architecture |

[Detailed delivery history](docs/specs/delivery-history.md) · [Specifications](docs/specs/README.md) · [Changelog](CHANGELOG.md)

## Later decisions

File drafts, OCR, transcription, administration, local indexes and scheduled monitoring require concrete use cases and separate scope decisions. No delivery dates are assigned. Keep original content and source links available without requiring an embedded LLM or a persistent message database.

## Working process

Follow [contributor guidance](CONTRIBUTING.md#merge-policy) and the [release procedure](docs/releasing.md). Record completed work here and move detailed contracts into [docs/specs](docs/specs/README.md).
