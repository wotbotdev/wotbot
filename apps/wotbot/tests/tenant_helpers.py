"""Reset tenant rows on the dedicated test database, including every FK dependent."""


def reset_tenants(connection) -> None:
    connection.execute(
        "TRUNCATE platform_audit, tenants, thing_event_outbox, login_attempts CASCADE"
    )
    connection.execute("INSERT INTO tenants (id, title) VALUES ('default', 'Default')")


def make_thread(thread_id: str | None = None) -> str:
    """Add a conversation thread in the active tenant and return its ID."""
    from uuid import uuid4

    from wotbot.core.database import get_session_factory
    from wotbot.threads.models import Thread

    thread_id = thread_id or str(uuid4())
    with get_session_factory()() as session:
        session.add(
            Thread(
                id=thread_id,
                title="Agent conversation",
                created_at="2026-01-01T00:00:00Z",
                updated_at="2026-01-01T00:00:00Z",
            )
        )
        session.commit()
    return thread_id
