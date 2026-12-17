"""Offline checks of the structured-output boundary and CLI session policy."""

import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from template_harness.codex import Codex, CodexError, _output_schema, _reset_time
from template_harness.schemas import CATEGORIES, Draft

from .fixtures import draft


def test_schema_matches_catalog_including_hidden_empty_categories():
    changes = Path(__file__).resolve().parents[2] / "src/main/resources/db/changelog/changes"
    rows = []
    for number in ("010", "088"):
        sql = next(changes.glob(f"{number}-*.yaml")).read_text(encoding="utf-8")
        rows.extend(re.findall(r"\('(cat_[a-z_]+)', '([^']+)', (\d+)\)", sql))
    expected = {key: name for key, name, _ in sorted(rows, key=lambda row: int(row[2]))}
    assert len(rows) == len(CATEGORIES) == 32
    assert CATEGORIES == expected
    schema = _output_schema(Draft)
    assert schema["properties"]["categoryId"]["enum"] == list(expected)
    for model in (schema, *schema["$defs"].values()):
        assert model["additionalProperties"] is False
        assert set(model["required"]) == set(model["properties"])
    for category in CATEGORIES:
        assert Draft.model_validate({**draft(), "categoryId": category}).categoryId == category


@pytest.mark.parametrize(
    "other",
    [
        {"categoryId": "cat_missing"},
        {"slug": "../../../x"},
        {"slug": "tpl_draft"},
        {"name": "Заголовок\nновая строка"},
        {"name": "Имя\u2028конец"},
        {"name": "Переменная " + "$" + "{placeholder}"},
        {"variants": []},
        {"sql": "unexpected"},
    ],
)
def test_invalid_fields_rejected(other):
    with pytest.raises(ValidationError):
        Draft.model_validate({**draft(), **other})


def test_rejects_missing_category_duplicate_tags_bad_recipe_and_scenarios():
    source = draft()
    del source["categoryId"]
    source["tags"]["colors"] = ["warm", "warm"]
    source["recipe"]["avoid"].append("no text")
    source["recipe"]["style"] = "x" * 161
    source["recipe"]["schemaVersion"] = True
    source["variants"][1]["defaultIdea"] = "English"
    source["variants"][2]["generationRecipe"]["conditions"] = []
    with pytest.raises(ValidationError) as invalid:
        Draft.model_validate(source)
    assert invalid.value.error_count() == 7


@pytest.fixture
def cli(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("PATH", str(tmp_path))
    # Run a real subprocess. The stand-in reads and writes only the private test directory.
    executable = tmp_path / "codex"
    executable.write_text(
        f"#!{sys.executable}\n"
        + """
import json, os, pathlib, sys, time
home = pathlib.Path(os.environ["CODEX_HOME"])
argv = sys.argv[1:]
assert set(os.environ).issubset({"PATH", "HOME", "CODEX_HOME", "TZ", "LANG", "LC_CTYPE"})
assert 'forced_login_method="chatgpt"' in argv
if "login" in argv:
    if "--device-auth" in argv:
        (home / "status").write_text("Logged in using ChatGPT")
    else:
        print((home / "status").read_text(), file=sys.stderr)
    sys.exit()
assert argv[0] == "exec" and argv[-1] == "-"
assert argv[argv.index('model_reasoning_effort="medium"')-1] == "-c"
assert "--ignore-user-config" in argv and "--ignore-rules" in argv
assert argv[argv.index("--sandbox")+1] == "read-only"
assert 'web_search="disabled"' in argv and 'mcp_servers={}' in argv
assert "--ephemeral" in argv and "--skip-git-repo-check" in argv
disabled = {argv[i+1] for i, flag in enumerate(argv) if flag == "--disable"}
assert {"apps","shell_tool","unified_exec","plugins","hooks"}.issubset(disabled)
schema = json.loads(pathlib.Path(argv[argv.index("--output-schema")+1]).read_text())
assert argv.count("--image") == (2 if schema["title"] == "Review" else 1)
(home / "request").write_text(sys.stdin.read())
print("CLI private output", file=sys.stderr)
if (home / "timeout").exists():
    time.sleep(10)
if (home / "error").exists():
    sys.exit((home / "error").read_text())
pathlib.Path(argv[argv.index("--output-last-message")+1]).write_text((home/"response").read_text())
""",
        encoding="utf-8",
    )
    executable.chmod(0o700)
    client = Codex(home)
    (home / "status").write_text("Logged in using ChatGPT")
    return client


def test_full_calls_and_corrections_use_isolated_structured_output(cli, tmp_path, capfd):
    response = cli.home / "response"
    request = cli.home / "request"
    response.write_text(json.dumps(draft()))
    image = tmp_path / "input.png"
    webp = tmp_path / "reference.webp"
    initial = cli.generate(tmp_path, image, [], None)
    assert initial == draft()
    assert all(id in request.read_text() for id in CATEGORIES)
    feedback = ["Уточнить композицию"]
    response.write_text(json.dumps({"feedback": feedback, "imageIssues": []}))
    assert cli.review(tmp_path, image, webp, initial) == feedback
    response.write_text(json.dumps(initial))
    cli.generate(tmp_path, image, feedback, initial)
    assert feedback[0] in request.read_text() and initial["slug"] in request.read_text()
    response.write_text(json.dumps({"feedback": [], "imageIssues": ["CTA"]}))
    with pytest.raises(CodexError, match="needs_review"):
        cli.review(tmp_path, image, webp, initial)
    assert not list(tmp_path.glob("codex-*"))
    assert capfd.readouterr() == ("", "")


def test_invalid_category_is_retryable_with_precise_field_feedback(cli, tmp_path):
    (cli.home / "response").write_text(json.dumps({**draft(), "categoryId": "bad"}))
    with pytest.raises(CodexError, match="invalid_response") as invalid:
        cli.generate(tmp_path, tmp_path / "input.png", [], None)
    assert invalid.value.feedback[0].startswith("categoryId:")


def test_auth_fails_closed_and_device_login_is_interactive(cli, tmp_path, monkeypatch):
    (cli.home / "status").write_text("Logged in using another provider")
    assert not cli.logged_in()
    with pytest.raises(CodexError, match="auth_required"):
        cli.generate(tmp_path, tmp_path / "input.png", [], None)
    assert not (cli.home / "request").exists()
    assert not cli.login()
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, "isatty", lambda: True)
    assert cli.login()


@pytest.mark.parametrize(
    ("message", "code", "retry"),
    [
        ("HTTP 401 Unauthorized", "auth_required", None),
        ("usage_limit_reached", "quota_wait", None),
        ('{"code":"usage_limit_reached", "resets_at":4102444800}', "quota_wait", 4102444800),
        ("Network unavailable", "codex_failed", None),
    ],
)
def test_cli_errors_keep_only_safe_information(cli, tmp_path, message, code, retry, capfd):
    (cli.home / "error").write_text(message)
    with pytest.raises(CodexError) as failure:
        cli.generate(tmp_path, tmp_path / "input.png", [], None)
    assert str(failure.value) == failure.value.code == code
    assert failure.value.retry_at == retry
    assert capfd.readouterr() == ("", "")


def test_wait_for_known_reset_time_only():
    expected = datetime(2099, 8, 5, 19, 39, tzinfo=UTC).timestamp()
    assert _reset_time("try again at Aug 5, 2099, 7:38 PM") == expected
    assert _reset_time("try again at Aug 5, 2000, 7:38 PM") is None


def test_cli_timeout(cli, tmp_path, monkeypatch):
    monkeypatch.setattr("template_harness.codex.TIMEOUT", 0.2)
    (cli.home / "timeout").touch()
    with pytest.raises(CodexError, match="codex_timeout"):
        cli.generate(tmp_path, tmp_path / "input.png", [], None)
