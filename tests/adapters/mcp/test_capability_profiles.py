"""A client's listing is the set of tools it can actually dispatch on each transport."""

import json
import sys
from contextlib import AsyncExitStack

import pytest
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters
from mcp.shared.exceptions import MCPError

from telegram_mcp.adapters.config import Settings, save_settings
from telegram_mcp.adapters.mcp.registration import tool_names
from telegram_mcp.domain.message_actions import ActionPolicy, ActionRule
from tests.support.transport import connection, running_server

DRAFTS = {"create_draft", "get_draft", "list_drafts", "update_draft"}
JOURNAL = {"get_send_status", "list_operations"}
INSPECTION = JOURNAL | {"verify_sent_message"}
SEND = INSPECTION | {"resolve_recipient"}
ACTIONS = ActionPolicy(rules=(ActionRule(chat_ids=("1",), actions=("edit",), targets=("own",)),))
ALL_ACTIONS = ActionPolicy(
    rules=(ActionRule(chat_ids=("1",), actions=("edit", "delete_for_me"), targets=("own",)),)
)
PROFILES = [
    (Settings(), set()),
    (Settings(allow_drafts=True), DRAFTS),
    (Settings(message_actions=ACTIONS), JOURNAL | {"edit_message", "preview_message_action"}),
    (Settings(allow_outbound_inspection=True), INSPECTION),
    (
        Settings(
            allow_drafts=True,
            allow_send_messages=True,
            allow_send_files=True,
            allow_bot_callbacks=True,
            message_actions=ALL_ACTIONS,
        ),
        SEND
        | DRAFTS
        | {
            "send_message",
            "send_file",
            "register_file",
            "list_files",
            "invoke_button",
            "edit_message",
            "preview_message_action",
            "delete_message",
        },
    ),
]


@pytest.mark.parametrize("mode", ["auto", "legacy"])
@pytest.mark.parametrize("schema", ["compact", "full"])
@pytest.mark.parametrize("kind", ["stdio", "http", "connect"])
@pytest.mark.parametrize(
    "profile,extra", PROFILES, ids=["default", "drafts", "edit", "inspect", "all"]
)
async def test_capability_profile(tmp_path, kind, schema, mode, profile, extra):
    async with AsyncExitStack() as stack:
        if kind == "stdio":
            config = tmp_path / "config.toml"
            save_settings(
                profile.model_copy(
                    update={"mcp_schema_mode": schema, "session_path": tmp_path / "test.session"}
                ),
                config,
            )
            client = await stack.enter_async_context(
                Client(
                    StdioServerParameters(
                        command=sys.executable,
                        args=["-m", "telegram_mcp.cli", "--config", str(config), "serve"],
                    ),
                    mode=mode,
                    cache=None,
                )
            )
        else:
            settings, _ = await stack.enter_async_context(
                running_server(tmp_path, schema_mode=schema, profile=profile)
            )
            client = await stack.enter_async_context(
                connection(kind, tmp_path, mode, schema, settings)
            )
        listing = await client.list_tools()
        by_name = {tool.name: tool for tool in listing.tools}
        assert len(by_name) == 23 + len(extra)
        assert extra <= by_name.keys()
        if extra and len(extra) < 16:
            size = len(
                json.dumps(
                    {
                        "tools": [
                            t.model_dump(mode="json", by_alias=True, exclude_none=True)
                            for t in listing.tools
                        ]
                    },
                    separators=(",", ":"),
                    ensure_ascii=False,
                ).encode()
            )
            assert size <= (32 if schema == "compact" else 135) * 1024
        if "send_file" not in extra:
            try:
                error = await client.call_tool("send_file", {})
            except MCPError as exc:
                assert "send_file" in str(exc)
            else:
                assert error.is_error and "Unknown tool" in str(error.content)
        for draft in DRAFTS & by_name.keys():
            assert "file_id" not in by_name[draft].input_schema["properties"]


@pytest.mark.parametrize(
    "options,names",
    [
        ({"allow_send_messages": True}, SEND | {"send_message"}),
        ({"allow_send_files": True}, SEND | {"send_file", "register_file", "list_files"}),
        ({"allow_bot_callbacks": True}, JOURNAL | {"invoke_button"}),
    ],
)
def test_single_capability_tools(options, names):
    assert tool_names(Settings(**options).write_policy()) == names
