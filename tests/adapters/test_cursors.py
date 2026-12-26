import pytest

from telegram_mcp.adapters.cursors import CursorStore
from telegram_mcp.domain.models import ToolError
from tests.support.fakes import FakeClock


def test_cursor_snapshot_expiry_and_memory_limit() -> None:
    clock = FakeClock()
    store = CursorStore(clock, ttl=10, maximum=1, max_bytes=1000)
    value = ["initial"]
    token = store.put("test", "fp", value)
    value.append("changed")
    assert store.get(token, "test", "fp") == ["initial"]
    store.put("test", "fp", [])
    with pytest.raises(ToolError, match="CURSOR_EXPIRED"):
        store.get(token, "test", "fp")
    with pytest.raises(ToolError, match="QUERY_TOO_LARGE"):
        store.put("test", "fp", "x" * 2000)
    token = store.put("test", "fp", [])
    clock.time = float("inf")
    with pytest.raises(ToolError, match="CURSOR_EXPIRED"):
        store.get(token, "test", "fp")


@pytest.mark.parametrize("count", [3000, 10000])
def test_catalog_cursor_shares_frozen_rows_and_charges_snapshot_once(count):
    from telegram_mcp.application.catalog import ChatSnapshot, ChatState
    from tests.support.fakes import BASE

    clock = FakeClock()
    ids = tuple(str(n) for n in range(count))
    snapshot = ChatSnapshot(tuple(f'{{"id":"{cid}"}}' for cid in ids), ids, BASE)
    store = CursorStore(clock, ttl=10)
    first = store.put("chats", "query", ChatState(snapshot, 1))
    size = store.stored_bytes
    store.max_bytes = size + 1000
    for i in range(2, 26):
        branch = store.put("chats", "query", ChatState(snapshot, i))
        state = store.get(branch, "chats", "query")
        assert isinstance(state, ChatState) and state.snapshot is snapshot
    assert len(store.entries) == 25 and store.stored_bytes < size + 1000
    assert store.get(first, "chats", "query") == ChatState(snapshot, 1)
    clock.time += 11
    store.put("other", "query", [])
    assert store.stored_bytes < size and len(store.entries) == 1
