import logging

from sqlalchemy.orm import Session

from wotbot.api_keys import ensure_init_admin_key
from wotbot.core.config import Settings

logger = logging.getLogger(__name__)

INIT_ADMIN_USER_ID = "init-admin"


class BackendBootstrapService:
    def __init__(self, session: Session):
        self._session = session

    def bootstrap(self, settings: Settings) -> None:
        if not settings.init_admin_token:
            return

        created = ensure_init_admin_key(
            self._session,
            settings.init_admin_token,
            INIT_ADMIN_USER_ID,
        )
        if created:
            logger.info("Created init admin API key")
