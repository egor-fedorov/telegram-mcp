"""Run inside a clean installation, outside the source checkout, without credentials."""

import argparse
import asyncio
import importlib.util
import io
import json
import os
import socket
import subprocess
import sys
from importlib.metadata import distribution
from pathlib import Path
from unittest.mock import patch

import httpx2
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters
from mcp.client.streamable_http import streamable_http_client

import telegram_mcp
from telegram_mcp.adapters.version import get_build_info, get_version

OUTBOUND_TOOLS = {
    "preview_message_action",
    "edit_message",
    "delete_message",
    "register_file",
    "list_files",
    "get_draft",
    "list_drafts",
    "create_draft",
    "update_draft",
    "send_message",
    "send_file",
    "get_send_status",
    "resolve_recipient",
    "verify_sent_message",
    "list_operations",
    "invoke_button",
}


def probe_qr_login(executable: Path) -> None:
    from telegram_mcp.adapters.qr_code import show_qr

    class Terminal(io.StringIO):
        encoding = "utf-8"

        def isatty(self):
            return True

    output = Terminal()
    with patch.object(sys, "stdin", Terminal()), patch.object(sys, "stdout", output):
        show_qr("tg://login?token=synthetic-package-token")
    assert "synthetic-package-token" not in output.getvalue()
    assert any(character in output.getvalue() for character in "\u2580\u2584\u2588")
    result = subprocess.run(
        [str(executable), "--config", str(Path.cwd() / "qr.toml"), "login", "--qr"],
        input="",
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 1 and "INTERACTIVE_LOGIN_REQUIRED" in result.stderr
    assert not result.stdout and not (Path.cwd() / "qr.toml").exists()


async def probe_client(
    client: Client,
    version: str,
    contract: dict[str, object],
    schema_mode: str,
    *,
    outbound: bool = False,
) -> None:
    assert client.server_info is not None
    assert client.server_info.version == version
    definitions = {}
    tools = {}
    for tool in (await client.list_tools()).tools:
        entry = {
            "input": dict(tool.input_schema),
            "output": dict(tool.output_schema or {}),
            "annotations": tool.annotations.model_dump(mode="json") if tool.annotations else None,
        }
        for schema in (entry["input"], entry["output"]):
            for name, value in schema.pop("$defs", {}).items():
                if name in definitions:
                    assert definitions[name] == value
                definitions[name] = value
        tools[tool.name] = entry
    expected_tools, expected_definitions = contract["tools"], contract["definitions"]
    assert isinstance(expected_tools, dict) and isinstance(expected_definitions, dict)
    if not outbound:
        expected_tools = {
            name: entry for name, entry in expected_tools.items() if name not in OUTBOUND_TOOLS
        }
    if schema_mode == "full":
        assert tools == expected_tools
        if outbound:
            assert definitions == expected_definitions
    else:
        assert tools == {name: {**entry, "output": {}} for name, entry in expected_tools.items()}
    # Disabled tools and compact output schemas intentionally omit some definitions.
    # The opted-in full-schema probe checks the complete fixture independently.
    for name, value in definitions.items():
        assert value == expected_definitions[name]
    response = await client.call_tool("get_status", {})
    assert not response.is_error
    status = response.structured_content
    assert status is not None
    assert status["authorized"] is False
    assert status["mode"] == ("read_write" if outbound else "read_only")
    assert status["allow_drafts"] is outbound
    assert status["server"]["version"] == version
    assert status["server"]["build_commit"] == get_build_info()["build_commit"]
    assert "started_at" in status["server"]
    if status["connect"] is not None:
        assert status["connect"] == get_build_info()
    assert status["error"]["code"] == "AUTH_REQUIRED"
    assert status["text_extraction_available"] is False
    assert status["text_extraction_formats"] == []
    missing = await client.call_tool("extract_attachment_text", {"attachment_id": "1:1:document"})
    assert missing.is_error and "EXTRACTION_UNAVAILABLE" in str(missing.content)


async def probe_stdio(
    executable: Path,
    config: Path,
    version: str,
    contract: dict[str, object],
    schema_mode: str,
    command: str = "serve",
    package_arguments: list[str] | None = None,
    *,
    outbound: bool = False,
) -> None:
    parameters = StdioServerParameters(
        command=str(executable),
        args=["--config", str(config), *(package_arguments or [command])],
        env={
            "TELEGRAM_API_ID": "",
            "TELEGRAM_API_HASH": "",
            "TELEGRAM_SESSION_PATH": str(config.parent / "unused.session"),
            "PYTHONUTF8": "1",
        },
    )
    for mode in ("auto", "legacy"):
        async with Client(parameters, mode=mode, read_timeout_seconds=15) as client:
            await probe_client(client, version, contract, schema_mode, outbound=outbound)


async def probe_http(
    executable: Path,
    config: Path,
    token_path: Path,
    port: int,
    version: str,
    contract: dict[str, object],
    schema_mode: str,
) -> None:
    url = f"http://127.0.0.1:{port}/mcp"
    async with httpx2.AsyncClient(timeout=1, trust_env=False) as anonymous:
        for attempt in range(100):
            try:
                response = await anonymous.get(url)
                assert response.status_code == 401
                break
            except httpx2.TransportError:
                if attempt == 99:
                    raise
                await asyncio.sleep(0.1)
    token = (await asyncio.to_thread(token_path.read_text, encoding="utf-8")).strip()
    async with httpx2.AsyncClient(
        headers={"Authorization": f"Bearer {token}"}, timeout=15, trust_env=False
    ) as http:
        for mode in ("auto", "legacy"):
            async with Client(
                streamable_http_client(url, http_client=http), mode=mode, cache=None
            ) as client:
                await probe_client(client, version, contract, schema_mode)
    await probe_stdio(executable, config, version, contract, schema_mode, command="connect")


def probe_shared_server(
    executable: Path, version: str, contract: dict[str, object], schema_mode: str
) -> None:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    config = Path.cwd() / "shared.toml"
    token = Path.cwd() / "mcp.token"
    config.write_text(
        f"http_port = {port}\nhttp_token_path = {json.dumps(str(token))}\n"
        f"session_path = {json.dumps(str(Path.cwd() / 'unused.session'))}\n"
        f"mcp_schema_mode = {json.dumps(schema_mode)}\n",
        encoding="utf-8",
    )
    process = subprocess.Popen(
        [str(executable), "--config", str(config), "serve", "--transport", "http"],
        stdout=subprocess.DEVNULL,
    )
    try:
        asyncio.run(probe_http(executable, config, token, port, version, contract, schema_mode))
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    args = parser.parse_args()
    assert importlib.util.find_spec("pypdf") is None
    assert importlib.util.find_spec("docx") is None
    assert telegram_mcp.__file__ is not None
    assert Path(telegram_mcp.__file__).resolve().is_relative_to(Path(sys.prefix).resolve())
    metadata = distribution("telegram-context-mcp")
    assert metadata.version == get_version() == args.version
    assert metadata.metadata["License-Expression"] == "MIT"
    server = json.loads(Path("server.json").read_text(encoding="utf-8"))
    package = server["packages"][0]
    assert server["version"] == package["version"] == args.version
    assert package["identifier"] == metadata.metadata["Name"]
    description = metadata.metadata["Description"]
    assert isinstance(description, str)
    assert f"mcp-name: {server['name']}" in description
    executable = Path(sys.executable).parent / (
        "telegram-mcp.exe" if os.name == "nt" else "telegram-mcp"
    )
    version = subprocess.check_output([str(executable), "--version"], text=True, timeout=15)
    assert version.strip() == f"telegram-mcp {args.version}"
    subprocess.run([str(executable), "--help"], check=True, capture_output=True, timeout=15)
    probe_qr_login(executable)
    contract = json.loads(Path(__file__).with_name("mcp_contract.json").read_text(encoding="utf-8"))
    registry_executable = executable.with_name(
        package["identifier"] + (".exe" if os.name == "nt" else "")
    )
    registry_version = subprocess.check_output(
        [str(registry_executable), "--version"], text=True, timeout=15
    )
    assert registry_version == version
    assert all(argument["type"] == "positional" for argument in package["packageArguments"])
    registry_config = Path.cwd() / "registry.toml"
    registry_config.touch()
    asyncio.run(
        probe_stdio(
            registry_executable,
            registry_config,
            args.version,
            contract,
            "compact",
            package_arguments=[argument["value"] for argument in package["packageArguments"]],
        )
    )
    for schema_mode in ("compact", "full"):
        config = Path.cwd() / f"{schema_mode}.toml"
        config.write_text(
            'mcp_schema_mode = "full"\n' if schema_mode == "full" else "", encoding="utf-8"
        )
        asyncio.run(probe_stdio(executable, config, args.version, contract, schema_mode))
        probe_shared_server(executable, args.version, contract, schema_mode)
    # Discover every optional tool from the installed wheel/sdist without credentials
    # or dispatching an outbound action. Default transport probes remain read-only.
    config = Path.cwd() / "outbound.toml"
    config.write_text(
        'mcp_schema_mode = "full"\nallow_drafts = true\n'
        "allow_send_messages = true\nallow_send_files = true\nallow_bot_callbacks = true\n"
        '[[message_actions.rules]]\nchat_ids = ["1"]\ntargets = ["own"]\n'
        'actions = ["edit", "delete_for_me"]\n',
        encoding="utf-8",
    )
    asyncio.run(probe_stdio(executable, config, args.version, contract, "full", outbound=True))
    assert not list(Path.cwd().glob("*.session*"))
    print(
        f"Installed package {args.version}: Registry launch, metadata, CLI, STDIO, HTTP, "
        "and bridge passed with compact and full schemas."
    )


if __name__ == "__main__":
    main()
