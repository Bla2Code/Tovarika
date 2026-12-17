"""Offline test of the installed image and Compose mounts in a disposable checkout."""

import json
import shutil
import subprocess
import time
from uuid import uuid4

from PIL import Image

from ..fixtures import draft
from ..test_publish import ROOT, create_repo


def test_container_restart_and_retry(tmp_path):
    repo = tmp_path / "repo"
    create_repo(repo, current=True)
    shutil.copyfile(ROOT / "compose.harness.yaml", repo / "compose.harness.yaml")
    for name in ("inbox", "failed", "processed"):
        (repo / f"assets/template-{name}").mkdir()
    (repo / "harness").mkdir()
    inbox = repo / "assets/template-inbox"
    Image.new("RGB", (600, 800), "teal").save(inbox / "sample.png")
    (repo / "draft.json").write_text(json.dumps(draft()))
    # Only the disposable service has these extra mounts. No actual login, no network.
    cli = repo / "codex"
    cli.write_text("""#!/app/.venv/bin/python
import json, sys
from pathlib import Path
if "login" in sys.argv:
    print("Logged in using ChatGPT", file=sys.stderr)
    sys.exit()
assert len(sys.stdin.read()) > 500
title = json.loads(Path(sys.argv[sys.argv.index("--output-schema")+1]).read_text())["title"]
with Path("/state/events").open("a") as log:
    log.write(title + "\\n")
if title == "Draft":
    result = Path("/draft.json").read_text()
else:
    assert title == "Review"
    flag = Path("/state/pause")
    if not flag.exists():
        flag.touch()
        sys.exit("usage_limit_reached")
    result = json.dumps({"imageIssues":[],"feedback":[]})
Path(sys.argv[sys.argv.index("--output-last-message")+1]).write_text(result)
""")
    cli.chmod(0o755)
    (repo / "test.yaml").write_text("""services:
  template-harness:
    image: tovarika-harness-template-harness
    network_mode: none
    environment:
      HARNESS_INTERVAL: "1"
    volumes:
      - ./codex:/usr/local/bin/codex:ro
      - ./draft.json:/draft.json:ro
""")
    project = f"test-harness-{uuid4().hex}"

    def compose(*args):
        return subprocess.run(
            [
                "docker",
                "compose",
                "--env-file",
                "/dev/null",
                "-p",
                project,
                "-f",
                "compose.harness.yaml",
                "-f",
                "test.yaml",
                *args,
            ],
            cwd=repo,
            text=True,
            stdout=subprocess.PIPE,
            check=True,
            timeout=60,
        ).stdout

    def wait_for(status):
        for _ in range(25):
            time.sleep(1)
            report = json.loads(compose("exec", "-T", "template-harness", "status"))
            if report["counts"].get(status):
                return report
        raise AssertionError(report)

    try:
        compose("up", "-d", "--no-build")
        paused = wait_for("quota_wait")
        job = paused["jobs"][0]
        assert job["stage"] == "review"
        compose("restart", "template-harness")
        compose("exec", "-T", "template-harness", "retry", str(job["id"]))
        report = wait_for("completed")
        result = report["last_completed"]
        for name in result["files"] + result["migrations"]:
            assert (repo / name).is_file()
        assert len(result["files"]) == 5 and len(result["migrations"]) == 2
        assert compose("exec", "-T", "template-harness", "cat", "/state/events").splitlines() == [
            "Draft",
            "Review",
            "Review",
        ]
        assert len(list((repo / "assets/template-processed").glob("*.png"))) == 1
    finally:
        compose("down", "--volumes")
