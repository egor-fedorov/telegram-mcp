"""Expose the shared loopback server to clients that launch STDIO subprocesses."""

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager, suppress
from typing import Any

import anyio
import httpx2
from mcp.client import Client
from mcp.client.session import ElicitationFnT
from mcp.client.streamable_http import streamable_http_client
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
from mcp.shared.exceptions import MCPError
from mcp_types import (
    CONNECTION_CLOSED,
    INTERNAL_ERROR,
    INVALID_REQUEST,
    CallToolRequestParams,
    CallToolResult,
    CompleteRequestParams,
    ElicitRequestFormParams,
    ErrorData,
    GetPromptRequestParams,
    InputRequiredResult,
    PaginatedRequestParams,
    ReadResourceRequestParams,
    TextContent,
)

from telegram_mcp.adapters.bridge_status import status_result, status_tool
from telegram_mcp.adapters.config import Settings
from telegram_mcp.adapters.http_token import load_token
from telegram_mcp.adapters.transport import endpoint
from telegram_mcp.adapters.version import get_build_info
from telegram_mcp.domain.models import ToolError

_CONFIRMATION_TOOLS = frozenset(
    {
        "update_draft",
        "send_message",
        "send_file",
        "invoke_button",
        "edit_message",
        "delete_message",
        "get_status",
        "resolve_recipient",
    }
)
_ELICIT_TOOLS = frozenset(
    {
        "update_draft",
        "send_message",
        "send_file",
        "invoke_button",
        "edit_message",
        "delete_message",
    }
)


def unavailable() -> ToolError:
    return ToolError(
        "SHARED_SERVER_UNAVAILABLE",
        "Cannot connect to the shared Telegram server. Start 'serve --transport http' "
        "and use the same http_port and http_token_path for connect. If it is already running, "
        "check that both commands use the same token file.",
    )


def timed_out() -> ToolError:
    return ToolError(
        "SHARED_SERVER_TIMEOUT",
        "The shared Telegram server did not respond in time. Retry or check the running server.",
    )


def server_busy() -> ToolError:
    return ToolError(
        "SERVER_BUSY",
        "The shared Telegram server is overloaded. Retry shortly.",
        5,
    )


def _classify_group(
    group: BaseExceptionGroup[BaseException], *, include_mcp_errors: bool
) -> ToolError | None:
    items: list[ToolError] = []
    for sub in group.exceptions:
        classified = _classify_transport_error(sub, include_mcp_errors=include_mcp_errors)
        if classified is None:
            return None
        items.append(classified)
    if not items:
        return None
    for code in ("HTTP_TOKEN_ERROR", "SHARED_SERVER_TIMEOUT", "SERVER_BUSY"):
        for item in items:
            if item.code == code:
                return item
    return items[0]


def _is_lost_mcp_session(exc: MCPError) -> bool:
    code = exc.error.code
    message = exc.error.message or ""
    if code == CONNECTION_CLOSED:
        return True
    if code == INVALID_REQUEST and "session" in message.lower():
        return True
    return code == INTERNAL_ERROR and message == "Server returned an error response"


def _classify_transport_error(
    exc: BaseException, *, include_mcp_errors: bool = False
) -> ToolError | None:
    if isinstance(exc, ToolError):
        return exc
    if isinstance(exc, BaseExceptionGroup):
        return _classify_group(exc, include_mcp_errors=include_mcp_errors)
    if isinstance(exc, (TimeoutError, httpx2.TimeoutException)):
        return timed_out()
    if isinstance(exc, httpx2.HTTPStatusError) and exc.response.status_code == 503:
        return server_busy()
    if isinstance(
        exc,
        (
            httpx2.HTTPError,
            OSError,
            anyio.BrokenResourceError,
            anyio.ClosedResourceError,
            anyio.EndOfStream,
        ),
    ):
        return unavailable()
    if isinstance(exc, MCPError) and (include_mcp_errors or _is_lost_mcp_session(exc)):
        return unavailable()
    return None


def _is_session_lost(exc: BaseException) -> bool:
    classified = _classify_transport_error(exc)
    return classified is not None and classified.code == "SHARED_SERVER_UNAVAILABLE"


def _bridge_mcp_error(exc: Exception) -> MCPError:
    classified = _classify_transport_error(exc)
    if classified is None:
        raise exc
    issue = classified.issue()
    return MCPError(
        INTERNAL_ERROR,
        issue.model_dump_json(exclude_none=True),
        data=issue.model_dump(mode="json", exclude_none=True),
    )


def _bridge_tool_error(exc: Exception) -> CallToolResult:
    classified = _classify_transport_error(exc)
    if classified is None:
        raise exc
    return CallToolResult(
        content=[
            TextContent(type="text", text=classified.issue().model_dump_json(exclude_none=True))
        ],
        is_error=True,
    )


def _supports_elicitation(downstream: Any) -> bool:
    capabilities = downstream.session.client_capabilities
    form = capabilities.elicitation if capabilities is not None else None
    return form is not None and (form.form is not None or not form.model_fields_set)


def confirmation_callback(downstream: Any) -> ElicitationFnT | None:
    if not _supports_elicitation(downstream):
        return None

    async def elicit(context, params):
        if not isinstance(params, ElicitRequestFormParams):
            return ErrorData(code=INVALID_REQUEST, message="Only form confirmation is supported")
        return await downstream.session.elicit_form(
            params.message,
            params.requested_schema,
            related_request_id=downstream.request_id,
        )

    return elicit


class _ManagedClient:
    """Own one anyio-backed Client context inside a single task."""

    def __init__(self, factory: Callable[[], AbstractAsyncContextManager[Client]]):
        self._factory = factory
        self._ready: asyncio.Future[Client] = asyncio.get_running_loop().create_future()
        self._stop = asyncio.Event()
        self._task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        try:
            async with self._factory() as client:
                if not self._ready.done():
                    self._ready.set_result(client)
                await self._stop.wait()
        except BaseException as exc:
            if not self._ready.done():
                self._ready.set_exception(exc)

    async def start(self) -> Client:
        try:
            return await self._ready
        except asyncio.CancelledError:
            await self.close(cancel=True)
            raise
        except BaseException:
            await self.close()
            raise

    async def close(self, *, cancel: bool = False) -> None:
        self._stop.set()
        if cancel and not self._task.done():
            self._task.cancel()
        if not self._task.done():
            try:
                await asyncio.wait_for(asyncio.shield(self._task), timeout=2.0)
            except TimeoutError:
                self._task.cancel()
                with suppress(BaseException):
                    await self._task
            except BaseException:  # noqa: S110 - preserve the active exception during cleanup
                pass


class _ConfirmationSlot:
    """Reusable confirmation client bound to one downstream session."""

    def __init__(
        self,
        managed: _ManagedClient,
        client: Client,
        supports_elicitation: bool,
        active_downstream: list[Any],
    ):
        self.managed = managed
        self.client = client
        self.supports_elicitation = supports_elicitation
        self.active_downstream = active_downstream
        self.busy = False
        self.tools_listed = False
        self.list_lock = asyncio.Lock()

    async def ensure_tools_listed(self) -> None:
        if self.tools_listed:
            return
        async with self.list_lock:
            if not self.tools_listed:
                await self.client.list_tools()
                self.tools_listed = True


async def confirmed_call(
    client: Client,
    context: Any,
    params: CallToolRequestParams,
    *,
    slot: _ConfirmationSlot | None = None,
) -> CallToolResult | InputRequiredResult:
    if context.protocol_version >= "2026-07-28":
        if slot is not None:
            await slot.ensure_tools_listed()
        else:
            await client.list_tools()
        return await client.session.call_tool(
            params.name,
            params.arguments,
            meta=params.meta,
            input_responses=params.input_responses,
            request_state=params.request_state,
            allow_input_required=True,
        )
    return await client.call_tool(params.name, params.arguments, meta=params.meta)


async def routed_call(
    upstream: Client,
    context: Any,
    params: CallToolRequestParams,
    confirmation_client: Callable[[ElicitationFnT | None], AbstractAsyncContextManager[Client]]
    | None,
) -> CallToolResult | InputRequiredResult:
    if confirmation_client is not None and params.name in _CONFIRMATION_TOOLS:
        # Bind confirmation and capability reporting to the originating downstream client.
        async with confirmation_client(confirmation_callback(context)) as isolated:
            return await confirmed_call(isolated, context, params)
    return await upstream.call_tool(params.name, params.arguments, meta=params.meta)


class _StaticClients:
    """Fixed upstream client used when create_bridge() wraps an externally owned Client."""

    def __init__(
        self,
        upstream: Client,
        confirmation_client: Callable[[ElicitationFnT | None], AbstractAsyncContextManager[Client]]
        | None = None,
    ):
        self._upstream = upstream
        self._confirmation_client = confirmation_client

    @property
    def initial_client(self) -> Client:
        return self._upstream

    @property
    def upstream_version(self) -> str | None:
        return getattr(self._upstream.server_info, "version", None)

    async def request[R](self, call: Callable[[Client], Awaitable[R]]) -> R:
        return await call(self._upstream)

    async def call_tool(
        self, context: Any, params: CallToolRequestParams
    ) -> CallToolResult | InputRequiredResult:
        return await routed_call(self._upstream, context, params, self._confirmation_client)


class _BridgeClients:
    """Reconnectable primary session and cached confirmation clients for one bridge."""

    def __init__(
        self,
        primary_factory: Callable[[], AbstractAsyncContextManager[Client]],
        confirmation_factory: Callable[[ElicitationFnT | None], AbstractAsyncContextManager[Client]]
        | None = None,
    ):
        self._primary_factory = primary_factory
        self._confirmation_factory = confirmation_factory
        self._lock = asyncio.Lock()
        self._primary_managed: _ManagedClient | None = None
        self._primary_client: Client | None = None
        self._initial_client: Client | None = None
        self._upstream_version: str | None = None
        self._generation = 0
        self._slots: dict[bool, _ConfirmationSlot] = {}
        self._closed = False

    @property
    def initial_client(self) -> Client:
        assert self._initial_client is not None  # noqa: S101
        return self._initial_client

    @property
    def upstream_version(self) -> str | None:
        return self._upstream_version

    async def __aenter__(self) -> "_BridgeClients":
        client, _ = await self._ensure_primary()
        self._initial_client = client
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.close()

    async def close(self) -> None:
        async with self._lock:
            self._closed = True
            to_close = self._detach_all_locked()
        for managed in to_close:
            await managed.close()

    def _detach_all_locked(self) -> list[_ManagedClient]:
        detached: list[_ManagedClient] = []
        if self._primary_managed is not None:
            detached.append(self._primary_managed)
            self._primary_managed = None
            self._primary_client = None
        detached.extend(slot.managed for slot in self._slots.values())
        self._slots.clear()
        self._generation += 1
        return detached

    async def _ensure_primary(self) -> tuple[Client, int]:
        async with self._lock:
            if self._closed:
                raise unavailable()
            if self._primary_client is not None:
                return self._primary_client, self._generation
            managed = _ManagedClient(self._primary_factory)
            client = await managed.start()
            self._primary_managed = managed
            self._primary_client = client
            self._upstream_version = getattr(client.server_info, "version", self._upstream_version)
            return client, self._generation

    async def _invalidate(self, generation: int) -> None:
        async with self._lock:
            if generation != self._generation:
                return
            to_close = self._detach_all_locked()
        for managed in to_close:
            await managed.close()

    async def _get_slot(self, supports: bool) -> tuple[_ConfirmationSlot, int]:
        assert self._confirmation_factory is not None  # noqa: S101
        async with self._lock:
            if self._closed:
                raise unavailable()
            if supports in self._slots:
                return self._slots[supports], self._generation
            holder: list[Any] = [None]
            callback = self._slot_callback(holder) if supports else None
            factory = self._confirmation_factory
            managed = _ManagedClient(lambda: factory(callback))
            client = await managed.start()
            self._upstream_version = getattr(client.server_info, "version", self._upstream_version)
            slot = _ConfirmationSlot(managed, client, supports, holder)
            self._slots[supports] = slot
            return slot, self._generation

    @staticmethod
    def _slot_callback(holder: list[Any]) -> ElicitationFnT:
        async def elicit(context, params):
            if not isinstance(params, ElicitRequestFormParams):
                return ErrorData(
                    code=INVALID_REQUEST, message="Only form confirmation is supported"
                )
            active = holder[0]
            if active is None:
                return ErrorData(code=INVALID_REQUEST, message="No active confirmation request")
            return await active.session.elicit_form(
                params.message,
                params.requested_schema,
                related_request_id=active.request_id,
            )

        return elicit

    async def request[R](self, call: Callable[[Client], Awaitable[R]]) -> R:
        client, generation = await self._ensure_primary()
        try:
            return await call(client)
        except Exception as exc:
            if _is_session_lost(exc):
                # Never replay an interrupted call; reconnect cleanly on the next request.
                await self._invalidate(generation)
            raise

    async def call_tool(
        self, context: Any, params: CallToolRequestParams
    ) -> CallToolResult | InputRequiredResult:
        if self._confirmation_factory is None or params.name not in _CONFIRMATION_TOOLS:
            return await self.request(
                lambda client: client.call_tool(params.name, params.arguments, meta=params.meta)
            )
        return await self._call_confirmed(context, params)

    async def _call_confirmed(
        self, context: Any, params: CallToolRequestParams
    ) -> CallToolResult | InputRequiredResult:
        assert self._confirmation_factory is not None  # noqa: S101
        supports = _supports_elicitation(context)
        slot, generation = await self._get_slot(supports)
        needs_borrow = supports and params.name in _ELICIT_TOOLS
        if needs_borrow and slot.busy:
            # Concurrent interactive writes on the same client keep exact request correlation.
            try:
                async with self._confirmation_factory(confirmation_callback(context)) as isolated:
                    return await confirmed_call(isolated, context, params)
            except Exception as exc:
                if _is_session_lost(exc):
                    await self._invalidate(generation)
                raise
        if needs_borrow:
            slot.busy = True
            slot.active_downstream[0] = context
        try:
            return await confirmed_call(slot.client, context, params, slot=slot)
        except Exception as exc:
            if _is_session_lost(exc):
                await self._invalidate(generation)
            raise
        finally:
            if needs_borrow:
                slot.active_downstream[0] = None
                slot.busy = False


class _BridgeHandlers:
    def __init__(self, clients: _StaticClients | _BridgeClients):
        self._clients = clients
        self._connect_info = get_build_info()

    async def _forward[R](self, call: Callable[[Client], Awaitable[R]]) -> R:
        try:
            return await self._clients.request(call)
        except MCPError as exc:
            if _is_lost_mcp_session(exc):
                raise _bridge_mcp_error(exc) from None
            raise
        except Exception as exc:
            raise _bridge_mcp_error(exc) from None

    async def list_tools(self, _context, params: PaginatedRequestParams | None):
        cursor = params.cursor if params is not None else None
        result = await self._forward(lambda client: client.list_tools(cursor=cursor))
        return result.model_copy(update={"tools": [status_tool(tool) for tool in result.tools]})

    async def list_resources(self, _context, params: PaginatedRequestParams | None):
        cursor = params.cursor if params is not None else None
        return await self._forward(lambda client: client.list_resources(cursor=cursor))

    async def list_resource_templates(self, _context, params: PaginatedRequestParams | None):
        cursor = params.cursor if params is not None else None
        return await self._forward(lambda client: client.list_resource_templates(cursor=cursor))

    async def read_resource(self, _context, params: ReadResourceRequestParams):
        return await self._forward(lambda client: client.read_resource(params.uri))

    async def call_tool(
        self, context, params: CallToolRequestParams
    ) -> CallToolResult | InputRequiredResult:
        try:
            result = await self._clients.call_tool(context, params)
            if params.name == "get_status" and isinstance(result, CallToolResult):
                return status_result(result, self._connect_info, self._clients.upstream_version)
            return result
        except MCPError as exc:
            if _is_lost_mcp_session(exc):
                return _bridge_tool_error(exc)
            raise
        except Exception as exc:
            return _bridge_tool_error(exc)

    async def list_prompts(self, _context, params: PaginatedRequestParams | None):
        cursor = params.cursor if params is not None else None
        return await self._forward(lambda client: client.list_prompts(cursor=cursor))

    async def get_prompt(self, _context, params: GetPromptRequestParams):
        return await self._forward(lambda client: client.get_prompt(params.name, params.arguments))

    async def complete(self, _context, params: CompleteRequestParams):
        ctx_args = params.context.arguments if params.context is not None else None
        return await self._forward(
            lambda client: client.complete(
                params.ref,
                {"name": params.argument.name, "value": params.argument.value},
                ctx_args,
            )
        )


def _build_bridge(clients: _StaticClients | _BridgeClients) -> Server:
    handlers = _BridgeHandlers(clients)
    # Advertise only what the shared server itself supports.
    initial = clients.initial_client
    capabilities = initial.server_capabilities
    prompts = capabilities.prompts is not None
    completions = capabilities.completions is not None
    info = initial.server_info
    return Server(
        info.name if info is not None else "Telegram Context",
        version=info.version if info is not None else "",
        instructions=initial.instructions,
        on_list_tools=handlers.list_tools,
        on_call_tool=handlers.call_tool,
        on_list_resources=handlers.list_resources,
        on_list_resource_templates=handlers.list_resource_templates,
        on_read_resource=handlers.read_resource,
        on_list_prompts=handlers.list_prompts if prompts else None,
        on_get_prompt=handlers.get_prompt if prompts else None,
        on_completion=handlers.complete if completions else None,
    )


def create_bridge(
    upstream: Client,
    *,
    confirmation_client: Callable[[ElicitationFnT | None], AbstractAsyncContextManager[Client]]
    | None = None,
) -> Server:
    return _build_bridge(_StaticClients(upstream, confirmation_client))


@asynccontextmanager
async def managed_bridge(
    primary_factory: Callable[[], AbstractAsyncContextManager[Client]],
    *,
    confirmation_factory: Callable[[ElicitationFnT | None], AbstractAsyncContextManager[Client]]
    | None = None,
) -> AsyncGenerator[Server]:
    async with _BridgeClients(primary_factory, confirmation_factory) as clients:
        yield _build_bridge(clients)


@asynccontextmanager
async def shared_client(
    settings: Settings, elicitation_callback: ElicitationFnT | None = None
) -> AsyncGenerator[Client]:
    token = load_token(settings.http_token_path)
    try:
        async with httpx2.AsyncClient(
            headers={"Authorization": f"Bearer {token}"},
            timeout=httpx2.Timeout(30, read=300),
            trust_env=False,
        ) as http:
            async with Client(
                streamable_http_client(endpoint(settings), http_client=http),
                cache=None,
                elicitation_callback=elicitation_callback,
                read_timeout_seconds=300,
            ) as upstream:
                yield upstream
    except ToolError:
        raise
    except Exception as exc:
        classified = _classify_transport_error(exc, include_mcp_errors=True)
        if classified is not None:
            raise classified from None
        raise


async def connect(settings: Settings) -> None:
    async with managed_bridge(
        lambda: shared_client(settings),
        confirmation_factory=lambda callback: shared_client(settings, callback),
    ) as proxy:
        async with stdio_server() as (read_stream, write_stream):
            await proxy.run(read_stream, write_stream, proxy.create_initialization_options())
