"""Runtime environment for code executed inside an isolated worker."""

from __future__ import annotations

import ast
import io
import json
import os
import re
import sys
import traceback
import types
import uuid
from contextlib import redirect_stdout
from typing import Any

from pydantic import ValidationError

from code_executor.constants import MAX_STDOUT_CHARS
from code_executor.file_artifacts import FileArtifacts
from code_executor.models.schemas import StoredRecord
from code_executor.models.settings import Settings
from code_executor.processes import sandbox_environment
from code_executor.wot_client import SandboxWotClient

_LAST_EXPR_GLOBAL = "__code_executor_last_expr__"
_MACHINE_READABLE_STDOUT_PREFIXES = ("__VIRTUAL_THING_RESULT__",)


class ExecutionEnvironment:
    """Owns imports, globals, and captured artifacts for one live worker."""

    def __init__(
        self,
        artifacts_dir: str,
        wotbot_url: str,
        file_settings: dict[str, Any] | None = None,
    ) -> None:
        self.images: list[str] = []
        self.plotly: list[str] = []
        self.files: list[dict[str, Any]] = []
        self.wot_calls: list[dict[str, Any]] = []
        self.records: list[dict[str, Any]] = []
        self.reports: list[str] = []
        self.available_data: dict[str, str] = {}

        self._prepare_process_environment()
        self.file_store = FileArtifacts(
            Settings(
                _env_file=None, artifacts_dir=artifacts_dir, **(file_settings or {})
            )
        )
        self._load_runtime_modules()
        self._install_plotly_renderer()

        self.wot = SandboxWotClient(wotbot_url, self.wot_calls.append)
        self._register_wot_module()
        self.user_globals = self._build_user_globals()

    def execute_code(
        self, code: str, execution_id: str | None = None, wot_token: str | None = None
    ) -> dict[str, Any]:
        # Device calls act for whoever runs this execution, and only during it.
        self.wot.set_token(wot_token)
        try:
            return self._execute_code(code, execution_id)
        finally:
            self.wot.set_token(None)

    def _execute_code(
        self, code: str, execution_id: str | None = None
    ) -> dict[str, Any]:
        self.execution_id = execution_id or uuid.uuid4().hex
        self.files.clear()
        self.images.clear()
        self.plotly.clear()
        self.wot_calls.clear()
        self.records.clear()
        self.reports.clear()
        stdout_buffer = io.StringIO()

        original_plt_show = self.plt.show
        original_pio_show = self.pio.show
        original_renderer = self.pio.renderers.default

        # Matplotlib's lazy backend initialization sets attributes on plt.show;
        # plain functions accept those attributes, while bound methods do not.
        def capture_matplotlib(*args: Any, **kwargs: Any) -> None:
            self._capture_matplotlib_figure()

        def capture_plotly(*args: Any, **kwargs: Any) -> Any:
            return self._capture_plotly_figure(*args, **kwargs)

        self.plt.show = capture_matplotlib
        self.pio.show = capture_plotly
        self.pio.renderers.default = "capture"

        success = True
        error = None
        compiled_code = None
        try:
            with redirect_stdout(stdout_buffer):
                self.user_globals.pop(_LAST_EXPR_GLOBAL, None)
                compiled_code, captures_last_expr = self._compile_code(code)
                exec(compiled_code, self.user_globals)
                if captures_last_expr:
                    self._print_last_expression_value(stdout_buffer)
        except BaseException:
            # SystemExit/KeyboardInterrupt in user code are failed executions
            # too; retain stdout and run the same artifact cleanup.
            success = False
            error = self._print_short_traceback(stdout_buffer, code, compiled_code)
        finally:
            self.plt.show = original_plt_show
            self.pio.show = original_pio_show
            self.pio.renderers.default = original_renderer

        images = self.images.copy()
        plotly = self.plotly.copy()
        records = self.records.copy()
        reports = self.reports.copy()
        if not success:
            images = []
            plotly = []
            records = []
            reports = []
            self.files.clear()
        if execution_id is None:
            try:
                self.files = self.file_store.publish(self.execution_id, self.files)
                self.file_store.publish_previews(self.execution_id, images + plotly)
            finally:
                self.file_store.discard(self.execution_id)

        if success:
            # Inventory is optional. Even a broken pandas object must not undo
            # an otherwise successful execution or leave stale hints behind.
            try:
                self.available_data = self._available_data()
            except BaseException:
                self.available_data = {}

        return {
            "ok": success,
            "error": error,
            "stdout": self._trim_stdout(stdout_buffer.getvalue()),
            "images": images,
            "plotly": plotly,
            "files": self.files.copy(),
            "wot_calls": self.wot_calls.copy(),
            "records": records,
            "available_data": self.available_data if success else {},
            "reports": reports,
        }

    @staticmethod
    def _compile_code(code: str) -> tuple[Any, bool]:
        tree = ast.parse(code, mode="exec")
        captures_last_expr = bool(tree.body and isinstance(tree.body[-1], ast.Expr))
        if captures_last_expr:
            last_expr = tree.body[-1]
            if isinstance(last_expr, ast.Expr):
                tree.body[-1] = ast.copy_location(
                    ast.Assign(
                        targets=[ast.Name(id=_LAST_EXPR_GLOBAL, ctx=ast.Store())],
                        value=last_expr.value,
                    ),
                    last_expr,
                )
                ast.fix_missing_locations(tree)
        return compile(tree, "<string>", "exec"), captures_last_expr

    def _print_last_expression_value(self, stdout_buffer: io.StringIO) -> None:
        if (
            stdout_buffer.getvalue().strip()
            or self.reports
            or self.images
            or self.plotly
            or self.files
        ):
            return

        value = self.user_globals.get(_LAST_EXPR_GLOBAL)
        if value is None:
            return
        print(repr(value))

    @staticmethod
    def _prepare_process_environment() -> None:
        # Workers already start with only these; this keeps it so wherever
        # an environment is created.
        allowed = sandbox_environment(os.environ)
        for key in list(os.environ):
            if key not in allowed:
                del os.environ[key]

        os.environ["MPLBACKEND"] = "Agg"

    def _load_runtime_modules(self) -> None:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        import numpy as np
        import pandas as pd
        import plotly.io as pio
        import requests

        self.plt = plt
        self.np = np
        self.pd = pd
        self.pio = pio
        self.requests = requests

    def _install_plotly_renderer(self) -> None:
        from plotly.io._base_renderers import ExternalRenderer

        environment = self

        class _CaptureRenderer(ExternalRenderer):
            def render(self, fig_dict):
                import plotly.graph_objects as go

                fig = go.Figure(fig_dict)
                environment._save_plotly_figure(fig)

        self.pio.renderers["capture"] = _CaptureRenderer()

    def _register_wot_module(self) -> None:
        wot_module = types.ModuleType("wot")
        wot_module.read_property = self.wot.read_property
        wot_module.write_property = self.wot.write_property
        wot_module.invoke_action = self.wot.invoke_action
        sys.modules["wot"] = wot_module

    def _available_data(self) -> dict[str, str]:
        """List reusable session variables without printing records or object reprs."""
        inventory = {}
        pd = getattr(self, "pd", None)
        for name, obj in reversed(self.user_globals.items()):
            if (
                type(name) is not str
                or name.startswith("_")
                or len(name) > 48
                or not name.isidentifier()
            ):
                continue
            kind = type(obj)
            if kind is dict or kind is list or kind is tuple:
                inventory[name] = f"{kind.__name__}[{len(obj)}]"
            elif pd is not None and (kind is pd.DataFrame or kind is pd.Series):
                inventory[name] = f"{kind.__name__}{obj.shape}"
            if len(inventory) == 12:
                break
        return inventory

    def _build_user_globals(self) -> dict[str, Any]:
        return {
            "__builtins__": __builtins__,
            "pd": self.pd,
            "np": self.np,
            "plt": self.plt,
            "requests": self.requests,
            "print": print,
            "pio": self.pio,
            "save_image": self.save_image,
            "save_artifact": self.save_artifact,
            "store_record": self.store_record,
            "report": self.report,
            "wot": self.wot,
        }

    def save_artifact(
        self,
        data: Any,
        *,
        filename: str,
        mime_type: str | None = None,
    ) -> dict[str, Any]:
        """Save bytes, UTF-8 text or a binary stream; publish only after success."""
        artifact = self.file_store.save(
            self.execution_id,
            data,
            filename=filename,
            mime_type=mime_type,
        )
        self.files.append(artifact)
        return artifact

    def report(self, message: Any) -> None:
        """Set the human-facing headline for an analysis run.

        Lets deterministic analysis code emit a clean, human-readable summary
        (e.g. "Line 3 processed 124 units") without an LLM. wotbot prefers this
        over raw stdout when surfacing the run in toasts and notifications. May be
        called more than once; the messages are joined in order. Reports are
        discarded if the run fails, mirroring artifacts and records.
        """
        if not isinstance(message, str):
            raise TypeError(f"report expects a string. Got {type(message)}")
        self.reports.append(message)

    def store_record(
        self,
        data: Any,
        *,
        raw_input: Any = None,
        confidence: float | None = None,
    ) -> None:
        """Queue one structured record for a structured-record analysis job.

        The record is only validated against the job's schema and persisted by
        wotbot after the run succeeds (mirroring image/plotly artifacts, which
        are discarded on failure). raw_input may be text or a JSON-serializable
        value; non-text values are stored as JSON text. Validate the transport
        payload here so invalid records fail inside execution, before the worker
        commits its state or the HTTP response is built.
        """
        if not isinstance(data, dict):
            raise TypeError(f"store_record expects a dict for data. Got {type(data)}")
        if raw_input is not None and not isinstance(raw_input, str):
            raw_input = json.dumps(raw_input, allow_nan=False)
        try:
            record = StoredRecord(
                data=data, raw_input=raw_input, confidence=confidence
            ).model_dump()
        except ValidationError as exc:
            error = exc.errors()[0]
            raise ValueError(f"store_record {error['loc'][0]}: {error['msg']}") from exc
        # Reject non-JSON values/non-finite numbers and detach nested containers
        # so subsequent mutations cannot invalidate the queued record.
        self.records.append(json.loads(json.dumps(record, allow_nan=False)))

    def _capture_matplotlib_figure(self) -> None:
        filename = f"{uuid.uuid4()}.png"
        filepath = self._staged_path(filename)
        self.plt.savefig(filepath, format="png", bbox_inches="tight", dpi=150)
        self.images.append(filename)
        self.plt.close("all")

    def save_image(self, image: Any) -> None:
        filename = f"{uuid.uuid4()}.png"
        filepath = self._staged_path(filename)
        if hasattr(image, "save"):
            image.save(filepath, format="PNG")
        elif hasattr(image, "read"):
            with open(filepath, "wb") as f:
                f.write(image.read())
        elif isinstance(image, bytes):
            with open(filepath, "wb") as f:
                f.write(image)
        else:
            raise TypeError(
                f"save_image expects PIL Image, BytesIO, or bytes. Got {type(image)}"
            )
        self.images.append(filename)

    def _capture_plotly_figure(self, fig: Any, *args: Any, **kwargs: Any) -> None:
        self._save_plotly_figure(fig)

    def _save_plotly_figure(self, fig: Any) -> None:
        filename = f"{uuid.uuid4()}.json"
        filepath = self._staged_path(filename)
        if hasattr(fig, "write_json"):
            fig.write_json(filepath)
            self.plotly.append(filename)

    def _staged_path(self, filename: str) -> str:
        """Where to write a chart or image; published only after success."""
        stage = self.file_store.stage_dir(self.execution_id)
        stage.mkdir(exist_ok=True)
        return str(stage / filename)

    @staticmethod
    def _print_short_traceback(
        stdout_buffer: io.StringIO, code: str, compiled_code: types.CodeType | None
    ) -> str:
        exc = sys.exception()
        if exc is None:
            return "Unknown error"
        line = None
        columns = None
        table = None
        for frame, number in traceback.walk_tb(exc.__traceback__):
            if frame.f_code is compiled_code:
                # A function defined in a previous call can have unrelated line
                # numbers. Show the call site in the submitted block.
                line = number
            if not isinstance(exc, KeyError):
                continue
            if frame.f_globals.get("__name__") == "pandas.core.frame":
                candidate = frame.f_locals.get("self")
                if type(candidate) is frame.f_globals.get("DataFrame"):
                    table = candidate
            elif table is not None and frame.f_code.co_name in (
                "get_loc",
                "_raise_if_missing",
            ):
                # Both axes use Index lookups. Only diagnose the actual columns.
                if (
                    frame.f_locals.get("self") is table.columns
                    and table.columns is not table.index
                ):
                    columns = table.columns
        if isinstance(exc, ValidationError):
            # Keep validation input, raw data and documentation URLs private.
            errors = exc.errors(
                include_url=False, include_input=False, include_context=False
            )
            error_line = "ValidationError"
            if errors:
                issue = errors[0]
                field = ".".join(map(str, issue["loc"])) or exc.title
                error_line = f"ValidationError: {field}: {issue['msg']}"
        elif isinstance(exc, SyntaxError):
            if compiled_code is None:
                line = exc.lineno
            error_line = f"{type(exc).__name__}: {exc.msg}"
        else:
            # Plotly can end a long diagnostic with just a caret. Keep the
            # exception heading and first details, never the whole property list.
            lines = "".join(traceback.format_exception_only(exc)).splitlines()
            details = [part.strip() for part in lines if part.strip()]
            brief = details[:3]
            if len(brief) == 3 and brief[-1].endswith(":"):
                brief.pop()
            error_line = " ".join(brief)
        error_line = error_line[:MAX_STDOUT_CHARS]
        print(f"Error: {error_line}", file=stdout_buffer)
        if line is not None:
            print(f"At: run_code line {line}", file=stdout_buffer)
            if not isinstance(exc, ValidationError) and (
                source := _safe_source_line(code, line)
            ):
                print(f"Code: {source}", file=stdout_buffer)
        if columns is not None:
            labels = [
                str(c)[:40] for c in columns[:12] if type(c) is str or type(c) is int
            ]
            if labels:
                preview = json.dumps(labels, ensure_ascii=False)
                suffix = " …" if len(labels) < len(columns) else ""
                print(f"Available columns: {preview}{suffix}", file=stdout_buffer)
                print(
                    "Check which columns were selected before a join or rename. "
                    "A derived column must be carried into the result.",
                    file=stdout_buffer,
                )
        return error_line

    @staticmethod
    def _trim_stdout(stdout: str) -> str:
        if len(stdout) <= MAX_STDOUT_CHARS:
            return stdout

        trimmed = (
            stdout[:MAX_STDOUT_CHARS]
            + f"\n\n... truncated ({len(stdout)} chars total)."
            " Print only summaries, not raw data."
        )
        last_machine_line = _last_machine_readable_stdout_line(stdout)
        if last_machine_line is None:
            return trimmed

        if last_machine_line in trimmed.splitlines():
            return trimmed
        return f"{trimmed}\n{last_machine_line}"


def _safe_source_line(code: str, line: int) -> str | None:
    """Echo short expressions only when all quoted strings are field lookups."""
    lines = code.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if not 0 < line <= len(lines):
        return None
    raw = lines[line - 1]
    source = raw.strip()
    if len(source) > 180 or "#" in source:
        return None
    if not re.search(r"""["']""", source):
        return source
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError):
        return None
    # AST offsets count UTF-8 bytes. Mask only simple string subscripts,
    # leaving quotes in lists, arguments and assignments to veto the line.
    remaining = bytearray(raw, "utf-8")
    for node in ast.walk(tree):
        if not isinstance(node, ast.Subscript) or not isinstance(
            node.slice, ast.Constant
        ):
            continue
        key = node.slice
        if key.lineno == key.end_lineno == line and key.end_col_offset is not None:
            span = slice(key.col_offset, key.end_col_offset)
            literal = remaining[span].decode("utf-8")
            if re.fullmatch(r"""(["'])[\w .-]{1,60}\1""", literal):
                remaining[span] = b" " * len(remaining[span])
    return None if b'"' in remaining or b"'" in remaining else source


def _last_machine_readable_stdout_line(stdout: str) -> str | None:
    last_start = -1
    for prefix in _MACHINE_READABLE_STDOUT_PREFIXES:
        start = stdout.rfind(f"\n{prefix}")
        if start >= 0:
            start += 1
        elif stdout.startswith(prefix):
            start = 0
        else:
            continue
        last_start = max(last_start, start)

    if last_start < 0:
        return None

    end = stdout.find("\n", last_start)
    if end < 0:
        return stdout[last_start:]
    return stdout[last_start:end].rstrip("\r")
