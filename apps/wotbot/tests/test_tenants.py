from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import ForeignKey, Integer, Text, create_engine, delete, func, select, update
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    Session,
    aliased,
    mapped_column,
    relationship,
    sessionmaker,
)

from wotbot.tenants import (
    DEFAULT_TENANT_ID,
    InvalidTenantIdError,
    TenantScoped,
    all_tenants_active,
    all_tenants_scope,
    bind_all_tenants,
    bind_tenant,
    current_tenant_id,
    install_tenant_filter,
    tenant_filter_installed,
    tenant_scope,
)


class _Base(DeclarativeBase):
    pass


class _Tenant(_Base):
    __tablename__ = "tenants"
    id: Mapped[str] = mapped_column(Text, primary_key=True)


class _Note(TenantScoped, _Base):
    __tablename__ = "tenant_test_notes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    text: Mapped[str] = mapped_column(Text)
    comments: Mapped[list[_Comment]] = relationship(back_populates="note")


class _Comment(TenantScoped, _Base):
    __tablename__ = "tenant_test_comments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    note_id: Mapped[int] = mapped_column(ForeignKey("tenant_test_notes.id"))
    text: Mapped[str] = mapped_column(Text)
    note: Mapped[_Note] = relationship(back_populates="comments")


class _Setting(_Base):
    """A table without the mixin: never filtered."""

    __tablename__ = "tenant_test_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    value: Mapped[str] = mapped_column(Text)


def _factory(*, filtered: bool) -> sessionmaker[Session]:
    engine = create_engine("sqlite://")
    _Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    if filtered:
        install_tenant_filter(factory)
    return factory


def _add_note(factory: sessionmaker[Session], tenant_id: str, text: str) -> int:
    with tenant_scope(tenant_id), factory() as session:
        note = _Note(text=text)
        session.add(note)
        session.commit()
        return note.id


def _texts(factory: sessionmaker[Session]) -> list[str]:
    with factory() as session:
        rows = session.scalars(select(_Note).order_by(_Note.id))
        return [note.text for note in rows]


def _all_texts(factory: sessionmaker[Session]) -> list[str]:
    with all_tenants_scope():
        return _texts(factory)


@pytest.fixture
def factory() -> sessionmaker[Session]:
    factory = _factory(filtered=True)
    _add_note(factory, "alpha", "a1")
    _add_note(factory, "alpha", "a2")
    _add_note(factory, "beta", "b1")
    return factory


def test_outside_any_scope_the_default_tenant_is_active() -> None:
    assert current_tenant_id() == DEFAULT_TENANT_ID


def test_scopes_nest_and_restore() -> None:
    with tenant_scope("alpha"):
        with tenant_scope("beta"):
            assert current_tenant_id() == "beta"
        assert current_tenant_id() == "alpha"
    assert current_tenant_id() == DEFAULT_TENANT_ID


@pytest.mark.parametrize("value", ["", "Alpha", "-alpha", "a b", "a/b", "x" * 64])
def test_invalid_tenant_ids_are_rejected(value: str) -> None:
    with pytest.raises(InvalidTenantIdError), tenant_scope(value):
        pass


def test_new_rows_take_the_active_tenant(factory: sessionmaker[Session]) -> None:
    default_id = _add_note(factory, DEFAULT_TENANT_ID, "d1")
    with factory() as session:
        note = session.get(_Note, default_id)
        assert note is not None
        assert note.tenant_id == DEFAULT_TENANT_ID


def test_select_only_sees_the_active_tenant(factory: sessionmaker[Session]) -> None:
    with tenant_scope("alpha"):
        assert _texts(factory) == ["a1", "a2"]
    with tenant_scope("beta"):
        assert _texts(factory) == ["b1"]
    assert _texts(factory) == []


def test_get_by_primary_key_does_not_cross_tenants(factory: sessionmaker[Session]) -> None:
    beta_id = _add_note(factory, "beta", "b2")
    with tenant_scope("alpha"), factory() as session:
        assert session.get(_Note, beta_id) is None


def test_aliased_and_joined_queries_are_filtered(factory: sessionmaker[Session]) -> None:
    with tenant_scope("alpha"), factory() as session:
        note_alias = aliased(_Note)
        texts = session.scalars(select(note_alias.text).order_by(note_alias.id)).all()
        assert texts == ["a1", "a2"]


def test_counts_via_select_from_are_filtered(factory: sessionmaker[Session]) -> None:
    with tenant_scope("alpha"), factory() as session:
        assert session.scalar(select(func.count()).select_from(_Note)) == 2


def test_counts_over_an_orm_subquery_are_filtered(factory: sessionmaker[Session]) -> None:
    with tenant_scope("beta"), factory() as session:
        subquery = select(_Note).where(_Note.text.like("%")).subquery()
        assert session.scalar(select(func.count()).select_from(subquery)) == 1


def test_relationship_loads_are_filtered(factory: sessionmaker[Session]) -> None:
    alpha_id = _add_note(factory, "alpha", "a3")
    with tenant_scope("alpha"), factory() as session:
        session.add(_Comment(note_id=alpha_id, text="mine"))
        session.commit()
    # A row in another tenant pointing at the same parent must stay invisible.
    with tenant_scope("beta"), factory() as session:
        session.add(_Comment(note_id=alpha_id, text="foreign"))
        session.commit()

    with tenant_scope("alpha"), factory() as session:
        note = session.get(_Note, alpha_id)
        assert note is not None
        assert [comment.text for comment in note.comments] == ["mine"]


def test_update_is_limited_to_the_active_tenant(factory: sessionmaker[Session]) -> None:
    with tenant_scope("alpha"), factory() as session:
        session.execute(update(_Note).values(text="changed"))
        session.commit()

    assert _all_texts(factory) == ["changed", "changed", "b1"]


def test_delete_is_limited_to_the_active_tenant(factory: sessionmaker[Session]) -> None:
    with tenant_scope("beta"), factory() as session:
        session.execute(delete(_Note))
        session.commit()

    assert _all_texts(factory) == ["a1", "a2"]


def test_all_tenants_scope_bypasses_the_filter_and_restores(
    factory: sessionmaker[Session],
) -> None:
    with tenant_scope("alpha"):
        with all_tenants_scope():
            assert all_tenants_active()
            assert _texts(factory) == ["a1", "a2", "b1"]
            with tenant_scope("beta"):
                assert not all_tenants_active()
                assert _texts(factory) == ["b1"]
        assert not all_tenants_active()
        assert _texts(factory) == ["a1", "a2"]


def test_bindings_stay_inside_their_task() -> None:
    async def run_in(tenant_id: str | None) -> tuple[str, bool]:
        if tenant_id is None:
            bind_all_tenants()
        else:
            bind_tenant(tenant_id)
        await asyncio.sleep(0)
        thread_view = await asyncio.to_thread(current_tenant_id)
        assert thread_view == current_tenant_id()
        return current_tenant_id(), all_tenants_active()

    async def main() -> list[tuple[str, bool]]:
        results = await asyncio.gather(
            asyncio.create_task(run_in("alpha")),
            asyncio.create_task(run_in("beta")),
            asyncio.create_task(run_in(None)),
        )
        assert (current_tenant_id(), all_tenants_active()) == (DEFAULT_TENANT_ID, False)
        return list(results)

    assert asyncio.run(main()) == [
        ("alpha", False),
        ("beta", False),
        (DEFAULT_TENANT_ID, True),
    ]


@pytest.mark.parametrize(
    ("auth_type", "tenant_id", "expected"),
    [
        ("api_key", "alpha", ("alpha", False)),
        ("api_key", None, ("", False)),
        ("service", None, (DEFAULT_TENANT_ID, True)),
    ],
)
def test_principal_binding_follows_key(
    auth_type: str,
    tenant_id: str | None,
    expected: tuple[str, bool],
) -> None:
    from wotbot.auth.models import User
    from wotbot.tenants.binding import bind_principal_tenant

    user = User(user_id="u", auth_type=auth_type, tenant_id=tenant_id)

    async def bound() -> tuple[str, bool]:
        bind_principal_tenant(user)
        return current_tenant_id(), all_tenants_active()

    assert asyncio.run(bound()) == expected


def test_tables_without_the_mixin_are_not_filtered(factory: sessionmaker[Session]) -> None:
    with factory() as session:
        session.add(_Setting(value="shared"))
        session.commit()
    with tenant_scope("alpha"), factory() as session:
        assert session.scalars(select(_Setting.value)).all() == ["shared"]


def test_without_the_filter_every_row_is_visible() -> None:
    factory = _factory(filtered=False)
    _add_note(factory, "alpha", "a1")
    _add_note(factory, "beta", "b1")
    with tenant_scope("alpha"):
        assert _texts(factory) == ["a1", "b1"]


def test_installing_twice_registers_one_listener() -> None:
    factory = _factory(filtered=True)
    install_tenant_filter(factory)
    _add_note(factory, "alpha", "a1")
    with tenant_scope("alpha"):
        assert _texts(factory) == ["a1"]


def test_session_factory_always_installs_filter() -> None:
    from wotbot.core.config import get_settings
    from wotbot.core.database import get_session_factory, get_sqlalchemy_engine

    get_settings.cache_clear()
    get_session_factory.cache_clear()
    get_sqlalchemy_engine.cache_clear()
    try:
        assert tenant_filter_installed(get_session_factory()) is True
    finally:
        get_settings.cache_clear()
        get_session_factory.cache_clear()
        get_sqlalchemy_engine.cache_clear()


# -- search indexing ----------------------------------------------------------


def _lamp_td() -> dict:
    return {
        "@context": "https://www.w3.org/2022/wot/td/v1.1",
        "id": "urn:test:lamp",
        "title": "Lamp",
        "securityDefinitions": {"nosec_sc": {"scheme": "nosec"}},
        "security": "nosec_sc",
    }


def test_change_events_carry_the_tenant_without_changing_the_td_hash() -> None:
    from wotbot.catalog.events.payloads import build_change_event
    from wotbot.catalog.models import ThingRecord
    from wotbot.catalog.store import hash_document
    from wotbot.thing_indexer.summary_utils import compute_td_hash, normalize_thing_td_payload

    td = _lamp_td()
    record = ThingRecord(
        id=td["id"],
        title="Lamp",
        description="",
        tags=[],
        origin_kind="manual",
        origin_provider=None,
        origin_external_id=None,
        origin_source_id=None,
        document=td,
        document_hash=hash_document(td),
        tenant_id="alpha",
    )
    event = build_change_event("create", record)

    assert event["tenantId"] == "alpha"
    assert "tenantId" not in normalize_thing_td_payload(event)
    assert compute_td_hash(event) == record.document_hash


def test_remove_events_carry_the_active_tenant() -> None:
    from wotbot.catalog.events.payloads import build_remove_event

    with tenant_scope("beta"):
        assert build_remove_event("urn:test:lamp")["tenantId"] == "beta"


@pytest.mark.parametrize(
    ("event_type", "tenant_id", "expected"),
    [
        ("create", "alpha", ("upsert", "alpha")),
        ("update", "beta", ("upsert", "beta")),
        ("remove", "beta", ("remove", "beta")),
        ("create", None, ("upsert", DEFAULT_TENANT_ID)),
    ],
)
def test_indexer_writes_into_the_event_tenant(
    event_type: str, tenant_id: str | None, expected: tuple[str, str]
) -> None:
    from types import SimpleNamespace

    from wotbot.thing_indexer.service import ThingIndexerService

    seen: list[tuple[str, str]] = []

    async def prepare(event, *, thing_id, event_type):
        return thing_id

    async def upsert(prepared):
        await asyncio.sleep(0)
        seen.append(("upsert", await asyncio.to_thread(current_tenant_id)))

    async def remove(thing_id):
        seen.append(("remove", current_tenant_id()))

    indexer = SimpleNamespace(
        _prepare_index_entry=prepare, _upsert_index_entry=upsert, _remove_index_entry=remove
    )
    event = {**_lamp_td(), "eventType": event_type}
    if tenant_id is not None:
        event["tenantId"] = tenant_id

    asyncio.run(ThingIndexerService.process_event(indexer, event))

    assert seen == [expected]
    assert current_tenant_id() == DEFAULT_TENANT_ID


# -- tenant guidance ------------------------------------------------------------

_GUIDANCE = "## Tenant guidance: Energie\nNenne Verbräuche in kWh."


@pytest.fixture
def prompting_module():
    from wotbot.tenants import prompting

    prompting.invalidate_tenant_guidance()
    yield prompting
    prompting.invalidate_tenant_guidance()


def test_guidance_is_cached_until_invalidated(prompting_module, monkeypatch) -> None:
    loads: list[str] = []

    def load(tenant_id: str) -> tuple[str, str]:
        loads.append(tenant_id)
        return "Energie", "  Nenne Verbräuche in kWh.  "

    monkeypatch.setattr(prompting_module, "_load", load)
    with tenant_scope("energie"):
        first = prompting_module.tenant_guidance()
        second = prompting_module.tenant_guidance()
        prompting_module.invalidate_tenant_guidance("energie")
        prompting_module.tenant_guidance()

    assert first == second == _GUIDANCE
    assert loads == ["energie", "energie"]


def test_blank_guidance_adds_nothing(prompting_module, monkeypatch) -> None:
    monkeypatch.setattr(prompting_module, "_load", lambda tenant_id: ("Energie", "   "))
    with tenant_scope("energie"):
        assert prompting_module.tenant_guidance() == ""


class _RecordingLLM:
    def __init__(self) -> None:
        self.calls: list[list] = []

    def bind_tools(self, tools, **kwargs):
        return self

    def bind(self, **kwargs):
        return self

    async def ainvoke(self, messages):
        from langchain_core.messages import AIMessage

        self.calls.append(list(messages))
        return AIMessage(content="ok")


def _send_through_node(monkeypatch, guidance: str, config=None) -> list:
    from langchain_core.messages import HumanMessage

    from wotbot.agent import nodes

    monkeypatch.setattr(nodes, "tenant_guidance", lambda: guidance)
    llm = _RecordingLLM()
    node = nodes._make_llm_node(llm, tools=[], system_text="static", max_tokens=4000)
    asyncio.run(node({"messages": [HumanMessage(content="Wie hoch ist der Verbrauch?")]}, config))
    return llm.calls[0]


@pytest.mark.parametrize("guidance", [_GUIDANCE, ""])
def test_agent_nodes_append_guidance_to_the_static_prompt(
    prompting_module, monkeypatch, guidance: str
) -> None:
    sent = _send_through_node(monkeypatch, guidance)

    expected_system = f"static\n\n{guidance}" if guidance else "static"
    assert [message.content for message in sent] == [
        expected_system,
        "Wie hoch ist der Verbrauch?",
    ]


def test_external_agent_requests_send_exactly_one_leading_system_message(
    prompting_module, monkeypatch
) -> None:
    # Qwen-style chat templates reject a system message that is not the first.
    from langchain_core.messages import SystemMessage

    sent = _send_through_node(monkeypatch, _GUIDANCE, {"configurable": {"external_agent": True}})

    assert [isinstance(message, SystemMessage) for message in sent] == [True, False]
    system = sent[0].content
    assert system.startswith("static\n\n")
    assert "external agent through the agent API" in system
    assert _GUIDANCE in system


def test_merging_keeps_prompts_with_a_single_system_message_unchanged() -> None:
    from langchain_core.messages import HumanMessage, SystemMessage

    from wotbot.agent.nodes import _merge_leading_system_messages

    messages = [SystemMessage(content="static"), HumanMessage(content="hi")]
    assert _merge_leading_system_messages(messages) is messages


# -- branding -------------------------------------------------------------------


def test_branding_is_stored_without_unset_fields() -> None:
    from wotbot.tenants.router import TenantBranding, _branding

    branding = TenantBranding(app_name="Wohnen", logo_url="https://example.org/logo.svg")

    assert _branding(branding) == {
        "app_name": "Wohnen",
        "logo_url": "https://example.org/logo.svg",
    }
    assert _branding(TenantBranding()) == {}
    assert _branding(None) is None


@pytest.mark.parametrize(
    "fields",
    [
        {"logo_url": "http://example.org/logo.svg"},
        {"logo_url": "javascript:alert(1)"},
        {"logo_url": "data:image/svg+xml,<svg/>"},
        {"primary_color": "red"},
        {"primary_color": "#12345"},
        {"primary_color": "#123456; background: url(x)"},
        {"app_name": ""},
        {"favicon": "https://example.org/favicon.ico"},
    ],
)
def test_branding_rejects_values_the_ui_should_not_render(fields: dict) -> None:
    from pydantic import ValidationError

    from wotbot.tenants.router import TenantBranding

    with pytest.raises(ValidationError):
        TenantBranding(**fields)


# -- row-level security ---------------------------------------------------------


def test_row_security_covers_every_tenant_scoped_table() -> None:
    # init_db (run by every Postgres test) checks that each of these tables has
    # a policy in the migrated database; this keeps the list itself complete.
    import wotbot.catalog.credentials.models
    import wotbot.catalog.models
    import wotbot.catalog.sharing
    import wotbot.discovery.source_models
    import wotbot.search.models
    import wotbot.jobs.db
    import wotbot.jobs.records.db
    import wotbot.panels.models
    import wotbot.users.models
    import wotbot.virtual_things.db  # noqa: F401
    from wotbot.core.orm import Base
    from wotbot.tenants import TenantScoped
    from wotbot.tenants.rls import TENANT_TABLES

    scoped = {
        model.__table__.name
        for model in TenantScoped.__subclasses__()
        if model.__table__.metadata is Base.metadata  # not this module's test models
    }
    assert set(TENANT_TABLES) == scoped
