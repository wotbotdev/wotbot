"""Shared constants for code execution."""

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
        "OPENBLAS_NUM_THREADS",
        "OMP_NUM_THREADS",
    }
)
# The maths libraries start one thread per host core otherwise, and each counts
# as a process.
SINGLE_THREAD_ENV = {"OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"}
SANDBOX_ENV_PREFIXES = ("LC_",)
