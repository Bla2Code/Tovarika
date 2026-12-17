"""Read the local Liquibase catalog and reserve identifiers under the writer lock."""

import hashlib
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from .schemas import CATEGORIES

CHANGELOG = Path("src/main/resources/db/changelog")
CHANGES = CHANGELOG / "changes"
MASTER = CHANGELOG / "db.changelog-master.yaml"
TEMPLATES = Path("assets/templates")


class PublishConflict(Exception):
    """The working tree needs attention before this job can be published."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        check=False,
        cwd=root,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=30,
        text=True,
    )
    if result.returncode:
        raise PublishConflict("git_unavailable")
    return result.stdout.strip()


def published(root: Path, relative: str) -> bool:
    return (
        subprocess.run(
            ["git", "cat-file", "-e", "HEAD:" + relative],
            check=False,
            cwd=root,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=30,
        ).returncode
        == 0
    )


def local_path(root: Path, relative: str | Path) -> Path:
    path = root / relative
    if not path.is_relative_to(root) or path.resolve() != path or path.is_symlink():
        raise PublishConflict("unsafe_path")
    return path


@dataclass(frozen=True)
class Catalog:
    revision: str
    fingerprint: str
    sql: str
    last_number: int
    directories: set[str]

    def allocate(self, draft: dict) -> dict:
        slug, category = draft["slug"], draft["categoryId"]
        if not re.fullmatch("[a-z][a-z0-9]*(?:_[a-z0-9]+)*", slug) or category not in CATEGORIES:
            raise PublishConflict("invalid_identity")
        if not re.search(
            rf"\(\s*'{category}'\s*,\s*'{re.escape(CATEGORIES[category])}'\s*,\s*\d+\s*\)",
            self.sql,
        ):
            raise PublishConflict("missing_category")
        if self.last_number > 997:  # seed-card-variants.py accepts three digits
            raise PublishConflict("migration_numbers_exhausted")

        occupied = self.directories | set(re.findall(r"\b(?:asset_)?tpl_\w+", self.sql))
        number = 1
        while True:
            suffix = "" if number == 1 else f"_{number}"
            template = "tpl_" + slug[: 28 - len(suffix)].rstrip("_") + suffix
            asset = "asset_" + template
            if (
                template not in occupied
                and asset not in occupied
                and not any(f"{template}_v{i:02}" in occupied for i in range(1, 11))
            ):
                break
            number += 1

        base = template[4:].replace("_", "-")
        migrations = [
            str(CHANGES / f"{self.last_number + i:03}-{base}-{kind}.yaml")
            for i, kind in enumerate(("template", "variants"), 1)
        ]
        filename = f"{uuid4()}.webp"
        folder = TEMPLATES / template
        return {
            "template_id": template,
            "asset_id": asset,
            "category_id": category,
            "sort_order": self.next_order(category),
            "storage_key": f"templates/{template}/{filename}",
            "migrations": migrations,
            "files": [
                str(folder / name)
                for name in (
                    filename,
                    "recipe.json",
                    "card-variants.json",
                    "metadata.json",
                    "README.md",
                )
            ],
        }

    def next_order(self, category: str) -> int:
        # Catalog seeds use (id, name, category_id, sort_order, ...). Reserve
        # prior orders as well as those assigned by subsequent UPDATEs.
        orders = [0]
        assignments = {}
        for template, cat, order in re.findall(
            r"'(tpl_\w+)'\s*,\s*'(?:[^']|'')*'\s*,\s*'(cat_\w+)'\s*,\s*(\d+)", self.sql
        ):
            assignments[template] = (cat, int(order))
            if cat == category:
                orders.append(int(order))
        for fields, template in re.findall(
            r"UPDATE\s+templates\s+SET\s+(.*?)\s+WHERE\s+id\s*=\s*'(tpl_\w+)'",
            self.sql,
            re.IGNORECASE | re.DOTALL,
        ):
            cat, order = assignments.get(template, ("", 0))
            if match := re.search(r"category_id\s*=\s*'(cat_\w+)'", fields, re.IGNORECASE):
                cat = match[1]
            if match := re.search(r"sort_order\s*=\s*(\d+)", fields, re.IGNORECASE):
                order = int(match[1])
            assignments[template] = (cat, order)
            if cat == category:
                orders.append(order)
        return max(orders) + 10


def catalog(root: Path, ignore: tuple[str, ...] = ()) -> Catalog:
    """Include uncommitted files. Ignore only the current journal's own outputs."""
    revision = git(root, "rev-parse", "HEAD", "--abbrev-ref", "HEAD")
    digest = hashlib.sha256()
    sql, last = [], 0
    for path in sorted(local_path(root, CHANGES).iterdir()):
        if str(path.relative_to(root)) in ignore:
            continue
        if not (match := re.fullmatch(r"(\d+)-.+\.(?:ya?ml|sql)", path.name)):
            continue
        last = max(last, int(match[1]))
        data = local_path(root, path).read_bytes()
        digest.update(path.name.encode() + b"\0" + data)
        sql.append(data.decode())
    directories = {
        path.name
        for path in local_path(root, TEMPLATES).glob("tpl_*")
        if str(path.relative_to(root)) not in ignore
    }
    digest.update("\0".join(sorted(directories)).encode())
    return Catalog(revision, digest.hexdigest(), "\n".join(sql), last, directories)
