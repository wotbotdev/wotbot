"""Shared constants for code execution sessions."""

RESULT_POLL_INTERVAL_SECONDS = 0.1
SESSION_WATCHDOG_GRACE_SECONDS = 5
MAX_STDOUT_CHARS = 2000

# The only environment variables executed code sees. Everything else the
# executor was started with, in particular INTERNAL_API_KEY, stays out.
SANDBOX_ENV_NAMES = frozenset(
    {
        "PATH",
        "HOME",
        "LANG",
        "LANGUAGE",
        "TZ",
        "TMPDIR",
        "PYTHONDONTWRITEBYTECODE",
        "PYTHONUNBUFFERED",
        "PYTHONIOENCODING",
        "MPLCONFIGDIR",
    }
)
SANDBOX_ENV_PREFIXES = ("LC_",)
