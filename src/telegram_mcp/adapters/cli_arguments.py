"""The command tree and each local operation's accepted options."""

import argparse
from pathlib import Path

from telegram_mcp.adapters.configure import SECTIONS
from telegram_mcp.adapters.version import get_version


class _Parser(argparse.ArgumentParser):
    """Require whole option names, including on every nested subparser."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, allow_abbrev=False, **kwargs)


def _legacy_order(arguments: list[str]) -> list[str]:
    # The original flat parser also accepted options before a command or its verb.
    # Let the selected subparser validate their types and reject unrelated options.
    groups = {"operations", "files", "drafts", "checkpoints"}
    if not arguments or "--" in arguments:
        return arguments
    needs_reorder = arguments[0].startswith("-") or (
        arguments[0] in groups and len(arguments) > 1 and arguments[1].startswith("-")
    )
    if not needs_reorder:
        return arguments
    options = _Parser(add_help=False, argument_default=argparse.SUPPRESS)
    for flag in ("--apply", "--all", "--include-protected", "--qr"):
        options.add_argument(flag, action="store_true")
    for option in ("--transport", "--chat-id", "--limit", "--file-id", "--status", "--kind"):
        options.add_argument(option)
    known, rest = options.parse_known_args(arguments)
    for key, value in vars(known).items():
        flag = "--" + key.replace("_", "-")
        rest.append(flag if value is True else f"{flag}={value}")
    return rest


def parse_arguments() -> argparse.Namespace:
    # Accept --config before or after any subcommand as in the original CLI.
    global_options = _Parser(add_help=False)
    global_options.add_argument("--config", action="append", help="Configuration TOML path")
    common, remaining = global_options.parse_known_args()
    parser = _Parser(
        prog="telegram-mcp",
        parents=[global_options],
        description="Local Telegram MCP server (read-only by default)",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {get_version()}")
    parser.set_defaults(
        chat_id=None,
        apply=False,
        kind=None,
        status=None,
        limit=None,
        include_protected=False,
        all=False,
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("serve").add_argument(
        "--transport", choices=("stdio", "http"), default="stdio"
    )
    commands.add_parser("login").add_argument("--qr", action="store_true")
    commands.add_parser("configure").add_argument("--section", choices=SECTIONS, default="access")
    for name in ("connect", "status", "catalog", "doctor"):
        commands.add_parser(name)

    def verbs(group: str):
        return commands.add_parser(group).add_subparsers(dest="action", required=True)

    verbs("config").add_parser("check")

    def apply_flag(command: argparse.ArgumentParser) -> None:
        command.add_argument("--apply", action="store_true", help="Apply the previewed operation")

    checkpoints = verbs("checkpoints")
    checkpoints.add_parser("status")
    prune = checkpoints.add_parser("prune")
    selector = prune.add_mutually_exclusive_group()
    selector.add_argument("--chat-id")
    selector.add_argument("--all", action="store_true")
    prune.add_argument("--include-protected", action="store_true")
    apply_flag(prune)
    files = verbs("files")
    files.add_parser("list")
    remove = files.add_parser("remove")
    remove.add_argument("--file-id", required=True)
    apply_flag(remove)
    operations = verbs("operations")
    listing = operations.add_parser("list")
    listing.add_argument("--chat-id")
    listing.add_argument("--status", choices=("pending", "sent", "completed", "failed", "unknown"))
    listing.add_argument("--kind", choices=("message", "file", "callback", "edit", "delete"))
    listing.add_argument("--limit", type=int)
    apply_flag(operations.add_parser("prune-payloads"))
    drafts = verbs("drafts")
    drafts.add_parser("list").add_argument("--chat-id")
    restore = drafts.add_parser("restore")
    restore.add_argument("--chat-id", required=True)
    restore.add_argument("--expected-revision")
    apply_flag(restore)
    watches = verbs("watches")
    watches.add_parser("list")
    apply_flag(watches.add_parser("prune-inactive", help="Preview watches from previous logins"))
    watches.add_parser("inspect").add_argument("name")
    delete = watches.add_parser("delete")
    delete.add_argument("name")
    apply_flag(delete)
    apply_flag(verbs("token").add_parser("rotate"))
    args = parser.parse_args(_legacy_order(remaining))
    if common.config and (len(common.config) != 1 or not common.config[0].strip()):
        parser.error("specify --config once with a nonempty path")
    args.config = Path(common.config[0]) if common.config else None
    if args.include_protected and not (args.chat_id or args.all):
        parser.error("--include-protected requires --chat-id or --all")
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be a positive integer")
    if (
        args.command == "drafts"
        and args.action == "restore"
        and args.apply != bool(args.expected_revision)
    ):
        parser.error("use --apply and --expected-revision together")
    return args
