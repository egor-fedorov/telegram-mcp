"""Authenticated shared serving and real MCP forwarding without Telegram credentials."""

import asyncio
import socket
import subprocess
import sys
import time
from contextlib import AsyncExitStack, closing
from http.client import HTTPConnection
from pathlib import Path

import httpx2
import pytest
import uvicorn
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters
from mcp.client.streamable_http import streamable_http_client
from mcp_types import ElicitResult, TextContent
from starlette.applications import Starlette

from telegram_mcp.adapters.bridge import connect, create_bridge, managed_bridge, shared_client
from telegram_mcp.adapters.config import Settings, save_settings
from telegram_mcp.adapters.http_token import load_token, rotate_token
from telegram_mcp.adapters.loopback import bind_loopback
from telegram_mcp.adapters.transport import (
    STATEFUL_CONCURRENCY,
    STATELESS_CONCURRENCY,
    _serve_http,
    create_http_app,
    endpoint,
    http_concurrency_limit,
)
from telegram_mcp.bootstrap import build_service
from telegram_mcp.domain.models import ToolError
from tests.support.fakes import FakeBackend
from tests.support.outbound import FakeOutbound
from tests.support.transport import authorized_http, running_server


async def test_http_requires_auth_for_every_method_and_rejects_foreign_origins(
    tmp_path: Path,
) -> None:
    async with running_server(tmp_path) as (settings, backend):
        token = load_token(settings.http_token_path)
        async with httpx2.AsyncClient(trust_env=False) as http:
            for method in ("POST", "GET", "DELETE", "OPTIONS"):
                response = await http.request(method, endpoint(settings))
                assert response.status_code == 401
                assert token not in response.text
            for authorization in ("Bearer wrong-secret", f"Basic {token}", "Bearer"):
                response = await http.post(
                    endpoint(settings), headers={"Authorization": authorization}
                )
                assert response.status_code == 401
                assert token not in response.text
                assert "wrong-secret" not in response.text
            for extra, expected in [
                ({"Origin": "https://untrusted.example"}, 403),
                ({"Host": "untrusted.example"}, 421),
            ]:
                response = await http.post(
                    endpoint(settings),
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Content-Type": "application/json",
                        **extra,
                    },
                    json={},
                )
                assert response.status_code == expected
            duplicate = await http.post(
                endpoint(settings),
                headers=[("Authorization", f"Bearer {token}")] * 2,
            )
            assert duplicate.status_code == 401
            assert backend.backend_calls == []
    assert backend.backend_calls == ["close"]


async def test_default_http_port_accepts_normalized_host_and_origin() -> None:
    backend = FakeBackend()
    token = "a" * 43
    app = create_http_app(build_service(backend, Settings()), token, 80)
    async with app.router.lifespan_context(app):
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="http://127.0.0.1:80",
            headers={"Authorization": f"Bearer {token}", "Origin": "http://127.0.0.1"},
        ) as client:
            response = await client.post("/mcp", json={})
            assert response.status_code not in (401, 403, 421)
            response = await client.post("/mcp", json={}, headers={"Host": "127.0.0.1:8080"})
            assert response.status_code == 421


@pytest.mark.parametrize("first_mode,second_mode", [("auto", "legacy"), ("legacy", "auto")])
async def test_two_http_clients_share_cursors_and_only_daemon_owns_shutdown(
    tmp_path: Path, first_mode: str, second_mode: str
) -> None:
    async with running_server(tmp_path) as (settings, backend):
        async with authorized_http(settings) as http:
            async with Client(
                streamable_http_client(endpoint(settings), http_client=http), mode=first_mode
            ) as first:
                async with Client(
                    streamable_http_client(endpoint(settings), http_client=http), mode=second_mode
                ) as second:
                    one, two = await asyncio.gather(first.list_tools(), second.list_tools())
                    assert len(one.tools) == 23 and one.tools == two.tools
                    page = await first.call_tool("get_history", {"chat_id": "1", "limit": 1})
                    assert page.structured_content is not None
                    cursor = page.structured_content["next_cursor"]
                    assert cursor
                    continued = await second.call_tool(
                        "get_history", {"chat_id": "1", "limit": 1, "cursor": cursor}
                    )
                    assert continued.structured_content is not None
                    assert continued.structured_content["messages"][0]["message_ref"] == "1:1"
                    settings.allowed_chat_ids.clear()
                    denied = await first.call_tool(
                        "get_history", {"chat_id": "1", "limit": 1, "cursor": cursor}
                    )
                    assert denied.is_error and isinstance(denied.content[0], TextContent)
                    assert "ACCESS_DENIED" in denied.content[0].text
                assert not backend.closed
                assert not (await first.call_tool("get_status", {})).is_error
            assert not backend.closed
    assert backend.backend_calls.count("close") == 1


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_bridge_forwards_schemas_instructions_and_error_results(
    tmp_path: Path, mode: str
) -> None:
    async with running_server(tmp_path) as (settings, backend):
        async with shared_client(settings) as upstream:
            direct_tools = await upstream.list_tools()
            proxy = create_bridge(upstream)
            async with Client(proxy, mode=mode) as client:
                assert client.instructions == upstream.instructions
                assert (await client.list_tools()).tools == direct_tools.tools
                for arguments in (
                    {"chat_id": "1"},
                    {"chat_id": "99"},
                    {"chat_id": "1", "limit": 101},
                ):
                    direct = await upstream.call_tool("get_history", arguments)
                    proxied = await client.call_tool("get_history", arguments)
                    assert proxied.is_error == direct.is_error
                    if direct.is_error:
                        assert proxied.content == direct.content
                    else:
                        assert proxied.structured_content is not None
                        assert direct.structured_content is not None
                        assert (
                            proxied.structured_content["messages"]
                            == direct.structured_content["messages"]
                        )
            assert not backend.closed
        assert not backend.closed


@pytest.mark.slow
async def test_two_stdio_bridge_subprocesses_keep_daemon_alive(tmp_path: Path) -> None:
    async with running_server(tmp_path) as (settings, backend):
        path = tmp_path / "config.toml"
        save_settings(settings, path)
        command = StdioServerParameters(
            command=sys.executable,
            args=["-m", "telegram_mcp.cli", "--config", str(path), "connect"],
        )
        async with Client(command, mode="legacy") as first:
            async with Client(command, mode="auto") as second:
                results = await asyncio.gather(first.list_tools(), second.list_tools())
                assert len(results[0].tools) == len(results[1].tools) == 23
                page = await first.call_tool("get_messages", {"refs": ["1:1"]})
                assert not page.is_error
                assert not (await second.call_tool("get_status", {})).is_error
            assert not backend.closed
            assert not (await first.call_tool("get_status", {})).is_error
        assert not backend.closed
    assert backend.backend_calls.count("close") == 1


async def test_missing_daemon_fails_without_creating_telegram_session(tmp_path: Path) -> None:
    with socket.socket() as unavailable:
        unavailable.bind(("127.0.0.1", 0))
        settings = Settings(
            http_port=unavailable.getsockname()[1],
            http_token_path=tmp_path / "token",
            session_path=tmp_path / "must-not-exist.session",
        )
        token = load_token(settings.http_token_path, create=True)
        with pytest.raises(ToolError, match="SHARED_SERVER_UNAVAILABLE") as caught:
            await connect(settings)
        assert token not in str(caught.value)
        assert not settings.session_path.exists()
        lock_path = Path(str(settings.session_path) + ".lock")
        assert not await asyncio.to_thread(lock_path.exists)


async def test_wrong_token_has_safe_actionable_error_and_cannot_reach_backend(
    tmp_path: Path,
) -> None:
    async with running_server(tmp_path) as (settings, backend):
        other = settings.model_copy(update={"http_token_path": tmp_path / "other-token"})
        wrong = load_token(other.http_token_path, create=True)
        with pytest.raises(ToolError, match="HTTP_TOKEN_ERROR") as caught:
            await connect(other)
        assert "same token file" in str(caught.value)
        assert wrong not in str(caught.value)
        assert not backend.backend_calls


async def test_restart_invalidates_old_cursor_without_reading_messages(tmp_path: Path) -> None:
    async with running_server(tmp_path) as (settings, _backend):
        async with shared_client(settings) as client:
            page = await client.call_tool("get_history", {"chat_id": "1", "limit": 1})
            assert page.structured_content is not None
            cursor = page.structured_content["next_cursor"]
    async with running_server(tmp_path) as (settings, backend):
        async with shared_client(settings) as client:
            page = await client.call_tool(
                "get_history", {"chat_id": "1", "limit": 1, "cursor": cursor}
            )
            assert page.is_error and isinstance(page.content[0], TextContent)
            assert "CURSOR_EXPIRED" in page.content[0].text
            assert not backend.fetches


async def test_bridge_exits_on_daemon_shutdown_without_replaying_a_call(tmp_path: Path) -> None:
    async with AsyncExitStack() as daemon:
        settings, backend = await daemon.enter_async_context(running_server(tmp_path))
        with pytest.raises(ToolError, match="SHARED_SERVER_UNAVAILABLE") as caught:
            async with shared_client(settings) as upstream:
                async with Client(create_bridge(upstream)) as client:
                    await daemon.aclose()
                    await client.call_tool("get_status", {})
        assert load_token(settings.http_token_path) not in str(caught.value)
        assert backend.backend_calls == ["close"]


async def test_http_overlapping_tools_do_not_block_tool_discovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with running_server(tmp_path) as (settings, backend):
        entered, both_entered, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        calls = 0
        original = backend.status

        async def blocked_status() -> dict[str, object]:
            nonlocal calls
            calls += 1
            entered.set()
            if calls == 2:
                both_entered.set()
            await release.wait()
            return await original()

        monkeypatch.setattr(backend, "status", blocked_status)
        async with shared_client(settings) as first, shared_client(settings) as second:
            active = asyncio.create_task(first.call_tool("get_status", {}))
            await entered.wait()
            queued = asyncio.create_task(second.call_tool("get_status", {}))
            assert len((await second.list_tools()).tools) == 23
            await asyncio.wait_for(both_entered.wait(), 5)
            assert calls == 2
            release.set()
            results = await asyncio.gather(active, queued)
            assert not any(result.is_error for result in results)
            assert calls == 2


async def test_occupied_http_port_has_actionable_error(tmp_path: Path) -> None:
    with socket.socket() as occupied:
        bind_loopback(occupied, 0)
        occupied.listen()
        settings = Settings(http_port=occupied.getsockname()[1], http_token_path=tmp_path / "token")
        backend = FakeBackend()
        with pytest.raises(ToolError, match="HTTP_BIND_FAILED"):
            await _serve_http(build_service(backend, settings), settings)
        with pytest.raises(ToolError, match="HTTP_IN_USE"):
            rotate_token(settings.http_token_path, settings.http_port)
        assert backend.backend_calls == ["close"]


@pytest.mark.slow
@pytest.mark.skipif(sys.platform == "win32", reason="POSIX SIGTERM and TCP address reuse")
def test_cli_can_rotate_and_restart_after_shutdown_with_open_keep_alive(
    tmp_path: Path, unused_tcp_port: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key in ("TELEGRAM_API_ID", "TELEGRAM_API_HASH", "TELEGRAM_SESSION_PATH"):
        monkeypatch.delenv(key, raising=False)
    config = tmp_path / "config.toml"
    settings = Settings(
        session_path=tmp_path / "test.session",
        http_token_path=tmp_path / "test.token",
        http_port=unused_tcp_port,
    )
    save_settings(settings, config)
    command = [
        sys.executable,
        "-m",
        "telegram_mcp.cli",
        "--config",
        str(config),
        "serve",
        "--transport",
        "http",
    ]
    for restart in (False, True):
        if restart:
            rotate_token(settings.http_token_path, settings.http_port)
        with subprocess.Popen(command) as server:
            try:
                with closing(HTTPConnection("127.0.0.1", unused_tcp_port, timeout=10)) as client:
                    deadline = time.monotonic() + 30
                    while server.poll() is None and time.monotonic() < deadline:
                        try:
                            client.connect()
                        except ConnectionRefusedError:
                            time.sleep(0.05)
                        else:
                            break
                    else:
                        pytest.fail(f"HTTP server failed to start (exit code {server.returncode})")
                    client.request("GET", "/mcp")
                    response = client.getresponse()
                    response.read()
                    assert response.status == 401 and not response.will_close
                    # The server closes first and leaves its connection in TIME_WAIT.
                    server.terminate()
                    server.wait(timeout=10)
            finally:
                if server.poll() is None:
                    server.kill()
    assert not settings.session_path.exists()


async def test_token_startup_failure_closes_the_service_once(tmp_path: Path) -> None:
    settings = Settings(http_token_path=tmp_path / "token")
    await asyncio.to_thread(settings.http_token_path.write_text, "malformed")
    backend = FakeBackend()
    with pytest.raises(ToolError, match="HTTP_TOKEN_ERROR"):
        await _serve_http(build_service(backend, settings), settings)
    assert backend.backend_calls == ["close"]


@pytest.mark.parametrize("fail", [False, True])
async def test_http_runner_owns_service_close_even_when_asgi_startup_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fail: bool
) -> None:
    async def serve(server: uvicorn.Server, sockets=None) -> None:
        if fail:
            raise RuntimeError("synthetic startup failure")
        assert isinstance(server.config.app, Starlette)
        async with server.config.app.router.lifespan_context(server.config.app):
            pass

    monkeypatch.setattr(uvicorn.Server, "serve", serve)
    settings = Settings(http_token_path=tmp_path / "token").model_copy(update={"http_port": 0})
    backend = FakeBackend()
    if fail:
        with pytest.raises(RuntimeError, match="synthetic startup failure"):
            await _serve_http(build_service(backend, settings), settings)
    else:
        await _serve_http(build_service(backend, settings), settings)
    assert backend.backend_calls == ["close"]


async def test_http_concurrency_limit_scales_with_stateful_mode(tmp_path: Path) -> None:
    readonly = build_service(FakeBackend(), Settings(session_path=tmp_path / "ro.session"))
    writable = build_service(
        FakeBackend(),
        Settings(session_path=tmp_path / "rw.session", allow_send_messages=True),
        outbound_backend=FakeOutbound(),
    )
    try:
        assert http_concurrency_limit(readonly) == STATELESS_CONCURRENCY == 32
        assert http_concurrency_limit(writable) == STATEFUL_CONCURRENCY == 64
    finally:
        await readonly.close()
        await writable.close()


async def test_managed_bridge_reuses_confirmation_session_across_calls(tmp_path: Path) -> None:
    telegram = FakeOutbound()
    forms: list[str] = []
    confirmation_opens = 0

    async def confirm(context, params):
        forms.append(params.message)
        return ElicitResult(action="accept", content={"approve": True})

    async with running_server(tmp_path, outbound_backend=telegram) as (settings, _):

        def open_confirmation(callback):
            nonlocal confirmation_opens
            confirmation_opens += 1
            return shared_client(settings, callback)

        async with managed_bridge(
            lambda: shared_client(settings), confirmation_factory=open_confirmation
        ) as proxy:
            async with Client(proxy, mode="legacy", elicitation_callback=confirm) as client:
                first_status = await client.call_tool("get_status", {})
                assert not first_status.is_error
                preview = await client.call_tool("resolve_recipient", {"chat_ref": "1"})
                assert not preview.is_error
                sent = await client.call_tool(
                    "send_message",
                    {"chat_ref": "1", "text": "Reused session", "idempotency_key": "reuse-1"},
                )
                assert not sent.is_error and sent.structured_content is not None
                assert sent.structured_content["status"] == "sent"
                second_status = await client.call_tool("get_status", {})
                assert not second_status.is_error
    assert confirmation_opens == 1
    assert len(forms) == 1
    assert len(telegram.send_calls) == 1


async def test_managed_bridge_reconnects_after_http_restart_without_replaying(
    tmp_path: Path,
) -> None:
    first_outbound = FakeOutbound()
    second_outbound = FakeOutbound()

    async def confirm(context, params):
        return ElicitResult(action="accept", content={"approve": True})

    async with AsyncExitStack() as stack:
        settings, _ = await stack.enter_async_context(
            running_server(tmp_path, outbound_backend=first_outbound)
        )
        port = settings.http_port
        async with managed_bridge(
            lambda: shared_client(settings),
            confirmation_factory=lambda callback: shared_client(settings, callback),
        ) as proxy:
            async with Client(proxy, mode="legacy", elicitation_callback=confirm) as client:
                initial = await client.call_tool("get_status", {})
                assert not initial.is_error
                await stack.aclose()
                # Rotate token and start a fresh server on the same port.
                await asyncio.to_thread(settings.http_token_path.unlink, missing_ok=True)
                async with running_server(tmp_path, outbound_backend=second_outbound, port=port):
                    interrupted = await client.call_tool(
                        "send_message",
                        {
                            "chat_ref": "1",
                            "text": "Do not replay",
                            "idempotency_key": "no-replay-after-restart",
                        },
                    )
                    assert interrupted.is_error
                    assert isinstance(interrupted.content[0], TextContent)
                    assert "HTTP_TOKEN_ERROR" in interrupted.content[0].text
                    assert second_outbound.send_calls == []

                    recovered_status = await client.call_tool("get_status", {})
                    assert not recovered_status.is_error
                    recovered_send = await client.call_tool(
                        "send_message",
                        {
                            "chat_ref": "1",
                            "text": "After reconnect",
                            "idempotency_key": "after-reconnect",
                        },
                    )
                    assert not recovered_send.is_error
                    assert recovered_send.structured_content is not None
                    assert recovered_send.structured_content["status"] == "sent"
    assert len(second_outbound.send_calls) == 1
    assert second_outbound.send_calls[0][1].text == "After reconnect"


async def test_token_lease_precedes_telegram_and_restarted_app_rejects_old_bearer(
    tmp_path, monkeypatch
):
    settings = Settings(http_token_path=tmp_path / "mcp.token", allow_outbound_inspection=True)
    with socket.socket() as port:
        port.bind(("127.0.0.1", 0))
        settings.http_port = port.getsockname()[1]
    old = load_token(settings.http_token_path, create=True)
    accepted = []

    async def serve(server, sockets=None):
        with pytest.raises(ToolError, match="SESSION_IN_USE"):
            rotate_token(settings.http_token_path, settings.http_port)
        app = server.config.app
        async with app.router.lifespan_context(app):
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url=endpoint(settings)
            ) as client:
                response = await client.post(
                    "", json={}, headers={"Authorization": f"Bearer {old}"}
                )
                accepted.append(response.status_code != 401)

    monkeypatch.setattr(uvicorn.Server, "serve", serve)
    for restart in (False, True):
        if restart:
            rotate_token(settings.http_token_path, settings.http_port)
        backend = FakeBackend()
        service = build_service(backend, settings)
        assert http_concurrency_limit(service) == STATELESS_CONCURRENCY
        await _serve_http(service, settings)
        assert backend.backend_calls == ["close"]
    assert accepted == [True, False]


@pytest.mark.parametrize("mode", ["legacy", "auto"])
@pytest.mark.parametrize("status,expected", [(401, "HTTP_TOKEN_ERROR"), (503, "SERVER_BUSY")])
async def test_http_failure_survives_sdk_without_replaying(
    tmp_path, monkeypatch, mode, status, expected
):
    import httpx2

    from telegram_mcp.adapters.bridge_errors import BridgeTransport

    original = httpx2.AsyncHTTPTransport.handle_async_request
    rejected = []

    async def respond(self, request):
        if (
            isinstance(self, BridgeTransport)
            and request.method == "POST"
            and b'"tools/call"' in request.content
        ):
            rejected.append(status)
            return httpx2.Response(status, headers={"Retry-After": "37"}, text="sensitive details")
        return await original(self, request)

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", respond)
    async with running_server(tmp_path) as (settings, backend):
        async with shared_client(settings) as upstream:
            async with Client(create_bridge(upstream), mode=mode, cache=None) as client:
                result = await client.call_tool("get_status", {})
                assert result.is_error and isinstance(result.content[0], TextContent)
                text = result.content[0].text
                assert expected in text and "sensitive details" not in text
                if status == 503:
                    assert '"retry_after_seconds":37' in text
                assert rejected == [status] and not backend.backend_calls


@pytest.mark.skipif(sys.platform != "win32", reason="Windows exclusive listener ownership")
def test_windows_listener_remains_exclusive_until_close_and_rebinds_afterwards():
    with socket.socket() as first:
        bind_loopback(first, 0)
        port = first.getsockname()[1]
        first.listen()
        with socket.socket() as second, pytest.raises(OSError):
            bind_loopback(second, port)
    with socket.socket() as restarted:
        bind_loopback(restarted, port)
        restarted.listen()
