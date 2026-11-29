"""Register the SDK tool only when the server profile advertises its capability."""

from collections.abc import Callable
from typing import Any

from mcp.server import MCPServer
from mcp_types import ToolAnnotations

from telegram_mcp.domain.outbound import WritePolicy


def tool_names(policy: WritePolicy) -> set[str]:
    names: set[str] = set()
    sends = policy.sending_enabled
    if policy.allow_drafts:
        names.update(("create_draft", "update_draft", "get_draft", "list_drafts"))
    if policy.allow_send_messages:
        names.add("send_message")
    if policy.allow_send_files:
        names.update(("send_file", "register_file", "list_files"))
    if policy.allow_bot_callbacks:
        names.add("invoke_button")
    if sends:
        names.add("resolve_recipient")
    if policy.can_verify_sends:
        names.add("verify_sent_message")
    actions = {action for rule in policy.message_actions.rules for action in rule.actions}
    if actions:
        names.add("preview_message_action")
        if "edit" in actions:
            names.add("edit_message")
        if actions.intersection(("delete_for_me", "delete_for_everyone")):
            names.add("delete_message")
    if policy.can_inspect_journal:
        names.update(("get_send_status", "list_operations"))
    return names


def enabled_tool(server: MCPServer[None], names: set[str], annotations: ToolAnnotations):
    def register[F: Callable[..., Any]](fn: F) -> F:
        if getattr(fn, "__name__", None) in names:
            server.tool(annotations=annotations)(fn)
        return fn

    return register
