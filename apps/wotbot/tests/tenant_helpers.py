"""Reset tenant rows on the dedicated test database, including every FK dependent."""


def reset_tenants(connection) -> None:
    connection.execute(
        "TRUNCATE platform_audit, tenants, thing_event_outbox, login_attempts CASCADE"
    )
    connection.execute("INSERT INTO tenants (id, title) VALUES ('default', 'Default')")
