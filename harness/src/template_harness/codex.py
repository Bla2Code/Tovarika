"""Isolated one-shot Codex CLI calls using the user's ChatGPT session."""

import json
import os
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic import ValidationError

from .schemas import CATEGORIES, Draft, Review

PROMPTS = Path(__file__).with_name("prompts")
AUTH = ["-c", 'forced_login_method="chatgpt"', "-c", 'cli_auth_credentials_store="file"']
REASONING = ["-c", 'model_reasoning_effort="medium"']
DISABLED = (
    "shell_tool",
    "unified_exec",
    "apps",
    "plugins",
    "hooks",
    "multi_agent",
    "image_generation",
    "browser_use",
    "computer_use",
    "code_mode",
)
TIMEOUT = 600


class CodexError(Exception):
    """Only the code is safe to log. Keep corrective feedback in the job's private state."""

    def __init__(self, code: str, feedback: list[str] | None = None, retry_at: float | None = None):
        super().__init__(code)
        self.code = code
        self.feedback = feedback or []
        self.retry_at = retry_at


def _reset_time(message: str) -> float | None:
    # The CLI runs in UTC. Never guess the reset time if the provider omits it.
    now = datetime.now(UTC)
    epoch = re.search(r'resets?_at["\s:]+(\d{10})\b', message)
    if epoch and int(epoch[1]) > now.timestamp():
        return float(epoch[1])
    match = re.search(
        r"try again at ((?:[A-Za-z]+ \d{1,2}, \d{4}, )?\d{1,2}:\d{2} [AP]M)", message, re.IGNORECASE
    )
    if match:
        for fmt in ("%b %d, %Y, %I:%M %p", "%B %d, %Y, %I:%M %p", "%I:%M %p"):
            try:
                target = datetime.strptime(match[1], fmt).replace(tzinfo=UTC)
            except ValueError:
                continue
            if "%Y" not in fmt:
                target = datetime.combine(now.date(), target.timetz())
            if target > now:
                # The CLI displays minutes without seconds.
                return target.timestamp() + 60
    return None


def _prompt(task: str, **context) -> str:
    parts = [(PROMPTS / f"{part}.md").read_text(encoding="utf-8") for part in ("rules", task)]
    parts.append(json.dumps({"categories": CATEGORIES, **context}, ensure_ascii=False))
    return "\n\n".join(parts)


def _output_schema(model: type[Draft | Review]) -> dict:
    # Keep lengths enforced locally, even with CLI models that support only
    # a subset of JSON Schema. Use an integer enum for schemaVersion.
    def simplified(value):
        if not isinstance(value, dict):
            return value
        if "const" in value:
            return {"type": value["type"], "enum": [value["const"]]}
        return {
            key: simplified(child)
            for key, child in value.items()
            if key not in ("minLength", "maxLength")
        }

    return simplified(model.model_json_schema())


class Codex:
    def __init__(self, home: Path):
        self.home = home.resolve()
        self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Deliberately do not inherit provider overrides or credentials from the host.
        self.env = {
            "PATH": os.environ.get("PATH", os.defpath),
            "HOME": str(self.home),
            "CODEX_HOME": str(self.home),
            "TZ": "UTC",
            "LANG": "C.UTF-8",
        }

    def logged_in(self) -> bool:
        try:
            result = subprocess.run(
                ["codex", *AUTH, "login", "status"],
                check=False,
                cwd=self.home,
                env=self.env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        lines = result.stderr.splitlines() + result.stdout.splitlines()
        return result.returncode == 0 and b"Logged in using ChatGPT" in lines

    def login(self) -> bool:
        # Only the interactive login command displays the device flow in the terminal.
        if not all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)):
            return False
        try:
            result = subprocess.run(
                ["codex", *AUTH, "login", "--device-auth"],
                check=False,
                cwd=self.home,
                env=self.env,
                timeout=TIMEOUT,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        return result.returncode == 0 and self.logged_in()

    def _failure(self, message: str) -> CodexError:
        if re.search(
            r"usage[_ ]limit|quota|rate[_ ]limit\b|rate_limit_reached|\b429\b|out of credits",
            message,
            re.IGNORECASE,
        ):
            return CodexError("quota_wait", retry_at=_reset_time(message))
        if not self.logged_in() or re.search(
            r"not logged in|unauthorized|\b401\b|expired.*token|token.*expired|login required",
            message,
            re.IGNORECASE,
        ):
            return CodexError("auth_required")
        return CodexError("codex_failed")

    def _exec(self, work: Path, images: list[Path], model: type[Draft | Review], prompt: str):
        if not self.logged_in():
            raise CodexError("auth_required")
        with TemporaryDirectory(dir=work, prefix="codex-") as tmp:
            folder = Path(tmp)
            schema = folder / "schema.json"
            output = folder / "result.json"
            schema.write_text(json.dumps(_output_schema(model)), encoding="utf-8")
            command = [
                "codex",
                "exec",
                *AUTH,
                *REASONING,
                "--ephemeral",
                "--skip-git-repo-check",
                "--ignore-user-config",
                "--ignore-rules",
                "--sandbox",
                "read-only",
                "-c",
                'web_search="disabled"',
                "-c",
                "mcp_servers={}",
                "-c",
                "features.view_image=false",
                "-c",
                "project_doc_max_bytes=0",
                "--color",
                "never",
                "--json",
            ]
            for feature in DISABLED:
                command.extend(["--disable", feature])
            for image in images:
                command.extend(["--image", str(image.resolve())])
            command.extend(
                ["--output-schema", str(schema), "--output-last-message", str(output), "-"]
            )
            try:
                result = subprocess.run(
                    command,
                    check=False,
                    cwd=folder,
                    env=self.env,
                    input=prompt.encode("utf-8"),
                    capture_output=True,
                    timeout=TIMEOUT,
                )
            except subprocess.TimeoutExpired:
                raise CodexError("codex_timeout") from None
            except OSError:
                raise CodexError("codex_unavailable") from None
            if result.returncode or not output.is_file():
                raise self._failure((result.stderr + result.stdout).decode("utf-8", "replace"))
            try:
                return model.model_validate_json(output.read_bytes())
            except ValidationError as error:
                feedback = []
                for item in error.errors(include_input=False, include_context=False)[:20]:
                    path = ".".join(map(str, item["loc"])) or "response"
                    feedback.append(f"{path}: {item['msg']}")
                raise CodexError("invalid_response", feedback) from None

    def generate(self, work: Path, image: Path, feedback: list[str], previous: dict | None) -> dict:
        prompt = _prompt("generate", feedback=feedback, previous=previous)
        return self._exec(work, [image], Draft, prompt).model_dump(mode="json")

    def review(self, work: Path, image: Path, webp: Path, draft: dict) -> list[str]:
        review = self._exec(work, [image, webp], Review, _prompt("review", draft=draft))
        if review.imageIssues:
            raise CodexError("needs_review", review.imageIssues)
        return review.feedback
