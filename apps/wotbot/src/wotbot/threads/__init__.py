"""Thread metadata and title management.

The threads package owns persistent thread records for chats and agent API
conversations, and stores the metadata used to list them with readable,
suggested titles.
"""

from wotbot.threads.models import ThreadKind
from wotbot.threads.store import (
    create_thread,
    delete_thread,
    get_thread,
    list_threads,
    sync_thread_after_run,
    touch_thread,
    update_thread_title,
)
from wotbot.threads.titles import suggest_thread_title

__all__ = [
    "ThreadKind",
    "create_thread",
    "delete_thread",
    "get_thread",
    "list_threads",
    "suggest_thread_title",
    "sync_thread_after_run",
    "touch_thread",
    "update_thread_title",
]
