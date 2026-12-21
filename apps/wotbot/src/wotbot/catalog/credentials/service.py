from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from wotbot.catalog.credentials.store import (
    delete_credential,
    get_runtime_secrets,
    list_credentials,
    set_credential,
)
from wotbot.catalog.models import Thing


class CredentialService:
    def __init__(self, session: Session):
        self._session = session

    def upsert(
        self,
        *,
        thing_id: str,
        security_name: str,
        scheme: str,
        credentials: dict[str, Any],
    ) -> None:
        # Credentials belong to the tenant of their Thing. Without this check a
        # key could store credentials for another tenant's Thing ID, and the WoT
        # runtime, which reads every tenant's secrets, would use them.
        if self._session.scalar(select(Thing.id).where(Thing.id == thing_id)) is None:
            raise HTTPException(status_code=404, detail="Thing not found")
        try:
            set_credential(
                self._session,
                thing_id=thing_id,
                security_name=security_name,
                scheme=scheme,
                credentials=credentials,
            )
            self._session.commit()
        except Exception:
            self._session.rollback()
            raise

    def list_for_thing(self, thing_id: str) -> list[dict[str, Any]]:
        return list_credentials(self._session, thing_id)

    def delete(self, *, thing_id: str, security_name: str) -> None:
        try:
            deleted = delete_credential(self._session, thing_id, security_name)
            if not deleted:
                self._session.rollback()
                raise HTTPException(status_code=404, detail="Credential not found")
            self._session.commit()
        except HTTPException:
            raise
        except Exception:
            self._session.rollback()
            raise

    def get_runtime_secrets(self) -> dict[str, Any]:
        return get_runtime_secrets(self._session)
