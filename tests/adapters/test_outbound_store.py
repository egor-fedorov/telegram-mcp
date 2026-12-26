"""Account isolation, durable quotas and non-redirected local uploads."""

import os

import pytest

from telegram_mcp.adapters.config import load_settings
from telegram_mcp.adapters.local_uploads import read_allowed_file
from telegram_mcp.adapters.outbound_store import OutboundStore
from telegram_mcp.domain.models import ToolError
from telegram_mcp.domain.outbound import Draft, OutboundOperation, SendReceipt
from tests.support.fakes import BASE


async def test_files_are_private_account_bound_and_integrity_checked(tmp_path):
    store = OutboundStore(tmp_path / "account.session")
    try:
        file = await store.register("one", "../cv.pdf", "application/pdf", b"CV", BASE)
        assert file.name == "cv.pdf" and (await store.file("one", file.file_id))[1] == b"CV"
        assert not await store.files("two")
        with pytest.raises(ToolError, match="FILE_UNAVAILABLE"):
            await store.file("two", file.file_id)
        if os.name == "posix":
            assert store.path.stat().st_mode & 0o777 == 0o600
        import sqlite3

        with sqlite3.connect(store.path) as db:
            db.execute("UPDATE files SET data=?", (b"Changed",))
        with pytest.raises(ToolError, match="FILE_UNAVAILABLE"):
            await store.file("one", file.file_id)
    finally:
        await store.close()


async def test_wide_upload_directory_excludes_server_credentials_and_state(tmp_path):
    config = tmp_path / "custom.toml"
    config.write_text("", encoding="utf-8")
    settings = load_settings(config)
    session = tmp_path / "selected.session"
    settings.http_token_path = tmp_path / "custom-token"
    settings.archive_directory = tmp_path / "saved"
    settings.archive_directory.mkdir()
    store = OutboundStore(session, (tmp_path,), private_paths=settings.private_upload_paths())
    try:
        paths = [
            config,
            session,
            tmp_path / "selected.session-wal",
            settings.http_token_path,
            store.path,
            settings.archive_directory / "copy",
        ]
        for path in paths:
            path.write_bytes(b"synthetic")
            with pytest.raises(ToolError, match="FILE_ACCESS_DENIED"):
                await store.import_local("one", str(path), BASE)
        assert not store.path.with_name(store.path.name + "-journal").exists()
    finally:
        await store.close()


def test_local_upload_rejects_hard_link_alias(tmp_path):
    original = tmp_path / "original"
    original.write_bytes(b"synthetic")
    alias = tmp_path / "alias"
    try:
        alias.hardlink_to(original)
    except OSError:
        pytest.skip("Hard links are unavailable on this filesystem")
    with pytest.raises(ToolError, match="FILE_ACCESS_DENIED"):
        read_allowed_file(alias, (tmp_path,), 100, (original,))


async def test_quota_never_evicts_registered_files(tmp_path, monkeypatch):
    monkeypatch.setattr("telegram_mcp.adapters.outbound_store.MAX_FILES", 1)
    store = OutboundStore(tmp_path / "account.session")
    try:
        first = await store.register("one", "first", "text/plain", b"First", BASE)
        with pytest.raises(ToolError, match="FILE_STORAGE_FULL"):
            await store.register("one", "second", "text/plain", b"Second", BASE)
        assert len(await store.files("one")) == 1
        assert (await store.file("one", first.file_id))[1] == b"First"
    finally:
        await store.close()


async def test_operation_quota_preserves_old_keys_and_payload_cleanup(tmp_path, monkeypatch):
    monkeypatch.setattr("telegram_mcp.adapters.outbound_store.MAX_OPERATIONS", 1)
    store = OutboundStore(tmp_path / "account.session")
    op = OutboundOperation(
        operation_id="one",
        account_id="one",
        idempotency_key="one",
        kind="message",
        request_hash="hash",
        payload={"text": "secret body"},
        chat_id="1",
        random_id=123,
        receipt=SendReceipt(operation_id="one", status="sent", chat_id="1"),
    )
    try:
        await store.create_operation(op)
        with pytest.raises(ToolError, match="OPERATION_STORAGE_FULL"):
            await store.create_operation(
                op.model_copy(update={"operation_id": "two", "idempotency_key": "two"})
            )
        assert (await store.create_operation(op)).operation_id == "one"
        assert await store.prune_payloads() == 1
        retained = await store.operation("one", "one")
        assert retained is not None
        assert (
            retained.random_id == 123
            and retained.payload == {}
            and retained.receipt.status == "sent"
        )
        assert await store.operation("another-account", "one") is None
    finally:
        await store.close()


def test_local_file_cannot_escape_configured_directory(tmp_path):
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    path = allowed / "cv.txt"
    path.write_bytes(b"CV")
    assert read_allowed_file(path, (allowed,), 20) == b"CV"
    with pytest.raises(ToolError, match="FILE_ACCESS_DENIED"):
        read_allowed_file(tmp_path / "outside", (allowed,), 20)
    with pytest.raises(ToolError, match="FILE_ACCESS_DENIED"):
        read_allowed_file(allowed / ".." / "outside", (allowed,), 20)
    with pytest.raises(ToolError, match="FILE_TOO_LARGE"):
        read_allowed_file(path, (allowed,), 1)


@pytest.mark.skipif(os.name != "posix", reason="POSIX no-follow path checks")
@pytest.mark.parametrize("redirect_parent", [False, True])
def test_upload_refuses_symlinks_in_any_component(tmp_path, redirect_parent):
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    target = tmp_path / "outside"
    target.mkdir()
    (target / "cv").write_bytes(b"CV")
    if redirect_parent:
        (allowed / "redirect").symlink_to(target, target_is_directory=True)
        path = allowed / "redirect" / "cv"
    else:
        path = allowed / "cv"
        path.symlink_to(target / "cv")
    with pytest.raises(ToolError, match="FILE_ACCESS_DENIED"):
        read_allowed_file(path, (allowed,), 20)


async def test_prune_payloads_preview_and_file_existence_checks(tmp_path):
    store = OutboundStore(tmp_path / "account.session")
    try:
        assert await store.file_metadata("missing") is None
        assert await store.remove_file("missing") is False
        registered = await store.register("one", "cv.pdf", "application/pdf", b"CV", BASE)
        assert (await store.file_metadata(registered.file_id)) == registered
        assert await store.remove_file(registered.file_id) is True
        assert await store.remove_file(registered.file_id) is False

        for name, status, dispatched in (
            ("sent-op", "sent", True),
            ("failed-op", "failed", False),
            ("pending-op", "pending", False),
            ("unknown-op", "unknown", True),
        ):
            await store.create_operation(
                OutboundOperation(
                    operation_id=name,
                    account_id="one",
                    idempotency_key=name,
                    kind="message",
                    request_hash=f"hash-{name}",
                    payload={"text": f"body-{name}"},
                    chat_id="1",
                    random_id=10,
                    dispatched=dispatched,
                    receipt=SendReceipt(operation_id=name, status=status, chat_id="1"),
                )
            )
        assert await store.prune_payloads(apply=False) == 2
        sent_before = await store.operation("one", "sent-op")
        assert sent_before is not None and sent_before.payload == {"text": "body-sent-op"}
        assert await store.prune_payloads(apply=True) == 2
        for key, expected in (
            ("sent-op", {}),
            ("failed-op", {}),
            ("pending-op", {"text": "body-pending-op"}),
            ("unknown-op", {"text": "body-unknown-op"}),
        ):
            op = await store.operation("one", key)
            assert op is not None and op.payload == expected
        assert await store.prune_payloads(apply=False) == 0

        await store.save_draft(
            "one",
            Draft(chat_id="1", text="Current", revision="cur", exists=True, owned=True),
            Draft(chat_id="1", text="User backup", revision="prev", exists=True, owned=False),
        )
        await store.save_draft(
            "one",
            Draft(chat_id="2", text="Other", revision="cur2", exists=True, owned=True),
            Draft(chat_id="2", text="Other prev", revision="prev2", exists=True, owned=False),
        )
        assert len(await store.saved_drafts()) == 2
        filtered = await store.saved_drafts(chat_id="1")
        assert len(filtered) == 1
        previous = filtered[0]["previous"]
        assert isinstance(previous, dict) and previous["text"] == "User backup"
    finally:
        await store.close()


async def test_outbound_store_secure_delete_wipes_bytes_and_auto_vacuums(tmp_path):
    import sqlite3

    store = OutboundStore(tmp_path / "account.session")
    try:
        file_canary = b"SECRET-FILE-CANARY-" * 4096
        registered = await store.register(
            "one", "secret.bin", "application/octet-stream", file_canary, BASE
        )
        await store.create_operation(
            OutboundOperation(
                operation_id="op-wipe",
                account_id="one",
                idempotency_key="op-wipe",
                kind="message",
                request_hash="hash-wipe",
                payload={"text": "SECRET-OP-CANARY-9999"},
                chat_id="1",
                random_id=77,
                dispatched=True,
                receipt=SendReceipt(operation_id="op-wipe", status="sent", chat_id="1"),
            )
        )
        with sqlite3.connect(store.path) as db:
            assert db.execute("PRAGMA auto_vacuum").fetchone()[0] == 1
        raw_before = store.path.read_bytes()
        assert b"SECRET-FILE-CANARY-" in raw_before
        assert b"SECRET-OP-CANARY-9999" in raw_before
        size_before = store.path.stat().st_size

        assert await store.remove_file(registered.file_id) is True
        assert await store.prune_payloads(apply=True) == 1
        raw_after = store.path.read_bytes()
        assert b"SECRET-FILE-CANARY-" not in raw_after
        assert b"SECRET-OP-CANARY-9999" not in raw_after
        assert store.path.stat().st_size < size_before
    finally:
        await store.close()


async def test_private_upload_paths_blocks_user_data_dir_and_both_configs(tmp_path, monkeypatch):
    data_dir = tmp_path / "user_data"
    data_dir.mkdir()
    monkeypatch.setattr("telegram_mcp.adapters.config.user_data_path", lambda _app: data_dir)
    default_config = tmp_path / "default.toml"
    default_config.write_text("", encoding="utf-8")
    monkeypatch.setenv("TELEGRAM_MCP_CONFIG", str(default_config))
    custom_config = tmp_path / "custom.toml"
    custom_config.write_text("", encoding="utf-8")
    settings = load_settings(custom_config)
    store = OutboundStore(
        tmp_path / "active.session", (tmp_path,), private_paths=settings.private_upload_paths()
    )
    try:
        for secret in (
            data_dir / "other-profile.session",
            data_dir / "other-profile.outbound.sqlite3",
            default_config,
            custom_config,
            settings.session_path,
        ):
            secret.parent.mkdir(parents=True, exist_ok=True)
            secret.write_bytes(b"synthetic-secret")
            with pytest.raises(ToolError, match="FILE_ACCESS_DENIED"):
                await store.import_local("one", str(secret), BASE)
    finally:
        await store.close()


async def test_outbound_store_persists_connection_and_sets_user_version(tmp_path, monkeypatch):
    import sqlite3
    from contextlib import closing

    from telegram_mcp.adapters import outbound_store

    opens = 0
    original_open = outbound_store.open_private_database

    def counting_open(path):
        nonlocal opens
        opens += 1
        return original_open(path)

    monkeypatch.setattr(outbound_store, "open_private_database", counting_open)
    store = OutboundStore(tmp_path / "account.session")
    try:
        assert opens == 0
        await store.register("one", "a.txt", "text/plain", b"alpha", BASE)
        assert len(await store.files("one")) == 1
        first_draft = Draft(chat_id="1", text="D1", revision="r1", exists=True, owned=True)
        second_draft = Draft(chat_id="2", text="D2", revision="r2", exists=True, owned=True)
        await store.save_draft("one", first_draft, first_draft)
        await store.save_draft("one", second_draft, second_draft)
        batch = await store.owned_drafts("one", ["1", "2", "3"])
        assert set(batch) == {"1", "2"} and batch["1"].text == "D1" and batch["2"].text == "D2"
        assert opens == 1
        with closing(sqlite3.connect(store.path)) as db:
            assert db.execute("PRAGMA user_version").fetchone()[0] == 2
    finally:
        await store.close()


async def test_outbound_store_rejects_unknown_version_and_corrupt_records(tmp_path):
    import sqlite3
    from contextlib import closing

    def write_unknown_version(path):
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("PRAGMA user_version = 99")

    future_store = OutboundStore(tmp_path / "future.session")
    write_unknown_version(future_store.path)
    try:
        with pytest.raises(ToolError, match="OUTBOUND_INCOMPATIBLE"):
            await future_store.files("one")
    finally:
        await future_store.close()

    corrupt_store = OutboundStore(tmp_path / "corrupt.session")
    try:
        await corrupt_store.register("one", "ok.txt", "text/plain", b"ok", BASE)

        def corrupt_rows(path):
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("UPDATE files SET metadata = '{not-valid'")
                db.execute(
                    "INSERT INTO operations (id, account, key, value, status) "
                    "VALUES ('bad', 'one', 'bad', '{not-valid', 'sent')"
                )

        corrupt_rows(corrupt_store.path)
        with pytest.raises(ToolError, match="OUTBOUND_INCOMPATIBLE"):
            await corrupt_store.files("one")
        with pytest.raises(ToolError, match="OUTBOUND_INCOMPATIBLE"):
            await corrupt_store.prune_payloads(apply=False)
    finally:
        await corrupt_store.close()


async def test_prune_payloads_batches_beyond_chunk_size_and_skips_empty_payloads(tmp_path):
    store = OutboundStore(tmp_path / "account.session")
    try:
        for index in range(270):
            await store.create_operation(
                OutboundOperation(
                    operation_id=f"sent-{index}",
                    account_id="one",
                    idempotency_key=f"sent-{index}",
                    kind="message",
                    request_hash=f"hash-{index}",
                    payload={"text": f"secret-{index}"},
                    chat_id="1",
                    random_id=index + 1,
                    dispatched=True,
                    receipt=SendReceipt(operation_id=f"sent-{index}", status="sent", chat_id="1"),
                )
            )
        for index in range(30):
            await store.create_operation(
                OutboundOperation(
                    operation_id=f"empty-{index}",
                    account_id="one",
                    idempotency_key=f"empty-{index}",
                    kind="message",
                    request_hash=f"empty-hash-{index}",
                    payload={},
                    chat_id="1",
                    random_id=index + 1000,
                    dispatched=True,
                    receipt=SendReceipt(operation_id=f"empty-{index}", status="sent", chat_id="1"),
                )
            )
        await store.create_operation(
            OutboundOperation(
                operation_id="pending-1",
                account_id="one",
                idempotency_key="pending-1",
                kind="message",
                request_hash="pending-hash",
                payload={"text": "keep-me"},
                chat_id="1",
                random_id=9999,
                dispatched=False,
                receipt=SendReceipt(operation_id="pending-1", status="pending", chat_id="1"),
            )
        )
        assert await store.prune_payloads(apply=False) == 270
        assert await store.prune_payloads(apply=True) == 270
        assert await store.prune_payloads(apply=True) == 0
        pending = await store.operation("one", "pending-1")
        assert pending is not None and pending.payload == {"text": "keep-me"}
        pruned = await store.operation("one", "sent-269")
        assert pruned is not None and pruned.payload == {}
    finally:
        await store.close()


async def test_byte_quota_rolls_back_and_migrates_existing_unicode_keys(tmp_path, monkeypatch):
    from telegram_mcp.adapters.journal_quota import RECEIPT_RESERVE

    store = OutboundStore(tmp_path / "account.session")
    op = OutboundOperation(
        operation_id="one",
        account_id="one",
        idempotency_key="one",
        kind="message",
        request_hash="hash",
        payload={"text": "é😃"},
        chat_id="1",
        random_id=123,
        receipt=SendReceipt(operation_id="one", status="pending", chat_id="1"),
    )
    size = len(op.model_dump_json().encode())
    target = "telegram_mcp.adapters.outbound_store.MAX_OPERATION_BYTES"
    try:
        monkeypatch.setattr(target, size + RECEIPT_RESERVE - 1)
        with pytest.raises(ToolError, match="OPERATION_STORAGE_FULL"):
            await store.create_operation(op)
        assert (await store.journal_health())["entries"] == 0
        monkeypatch.setattr(target, size + RECEIPT_RESERVE)
        await store.create_operation(op)
        initial = await store.journal_health()
        assert initial["bytes_used"] == size and initial["reserved_bytes"] == RECEIPT_RESERVE
        with pytest.raises(ToolError, match="OPERATION_STORAGE_FULL"):
            await store.save_operation(op.model_copy(update={"payload": {"text": "a" * 100}}))
        assert await store.journal_health() == initial
        assert isinstance(op.receipt, SendReceipt)
        op.receipt.status = "sent"
        op.payload = {}
        await store.save_operation(op)
        assert (await store.journal_health())["reserved_bytes"] == 0
        await store._run(
            lambda db: db.executescript(
                "DROP TRIGGER journal_update; DROP TRIGGER journal_insert;"
                "DROP TRIGGER journal_delete;"
                "DROP TABLE journal_usage; PRAGMA user_version=1;"
            )
        )
    finally:
        await store.close()
    store = OutboundStore(tmp_path / "account.session")
    try:
        monkeypatch.setattr(target, 0)
        assert await store.create_operation(op) == op
        assert (await store.journal_health())["bytes_used"] == len(op.model_dump_json().encode())
    finally:
        await store.close()


@pytest.mark.parametrize("data", [b"", b"1234", b"12345"])
def test_upload_byte_boundary_closes_the_file_handle(tmp_path, data):
    path = tmp_path / "upload"
    path.write_bytes(data)
    if len(data) == 4:
        assert read_allowed_file(path, (tmp_path,), 4) == data
    else:
        with pytest.raises(ToolError, match="FILE_TOO_LARGE"):
            read_allowed_file(path, (tmp_path,), 4)
    path.rename(tmp_path / "after")


@pytest.mark.skipif(os.name != "nt", reason="Native Windows CRT handles")
def test_windows_redirected_upload_closes_crt_handle(tmp_path, monkeypatch):
    win32file = pytest.importorskip("win32file")

    path = tmp_path / "upload"
    path.write_bytes(b"synthetic")
    monkeypatch.setattr(
        win32file, "GetFinalPathNameByHandle", lambda *args: str(tmp_path / "other")
    )
    with pytest.raises(ToolError, match="FILE_ACCESS_DENIED"):
        read_allowed_file(path, (tmp_path,), 20)
    path.rename(tmp_path / "after")
