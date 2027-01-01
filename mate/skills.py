"""Compact role instructions. Pack files never confer tools or execution rights."""

import hashlib
import io
import json
import zipfile
from functools import lru_cache
from pathlib import Path

from .domain import Problem

ROOT = Path(__file__).resolve().parent.parent / "skills"
ROLES = {
    1: ("http-service",),
    2: ("responsive-design", "accessible-forms"),
    3: ("client-state",),
    4: ("sqlite-schema",),
    5: ("integration-review",),
    6: ("interaction-review",),
}

LIBRARY = ROOT.parent / "library"
FIELDS = {
    "Frontend": (
        "responsive-design",
        "accessible-forms",
        "visual-direction",
        "web-performance",
        "client-state",
        "interaction-review",
    ),
    "Backend": ("http-service",),
    "Database": ("sqlite-schema",),
    "Testing": ("browser-verification", "integration-review", "release-review"),
    "Planning": ("task-planning",),
}
GUIDE = """# MATE skills

Each folder contains a SKILL.md. MATE's own skills provide short instructions for specific jobs.
During approval, open Skills to select a guide or import a file. Review the excerpt and its recipient.
MATE passes that text as guidance with an existing assignment. It never installs tool permissions or runs scripts from a skill.

For other compatible assistants, copy individual folders into the assistant's skills directory after review.
Avoid overwriting existing skills. Reopen the assistant to refresh its library.
The sources file records publishers, pinned revisions and checksums for external skills.
These are text editions with original SKILL.md, licenses and Markdown references.
Optional scripts, compiled guides, assets and other tools are omitted. Some external workflows require additional tools.
"""


def _read(*slugs):
    return {
        "mate-" + slug: (ROOT / ("mate-" + slug) / "SKILL.md")
        .read_text(encoding="utf8")
        .split("\n---\n", 1)[1]
        .strip()
        for slug in slugs
    }


def for_slot(slot):
    return _read(*ROLES[slot])


def planning():
    return _read("task-planning")


def guidance(mode, owns):
    names = " ".join(owns).lower()
    if mode == "code":
        return _read("release-review")
    if "js" in names and "html" not in names:
        return _read("client-state")
    if "css" in names and "html" not in names:
        return _read("visual-direction", "responsive-design")
    return _read(
        "visual-direction" if mode == "build" else "responsive-design",
        "accessible-forms",
    )


@lru_cache(maxsize=1)
def catalog():
    entries = []
    for field, slugs in FIELDS.items():
        for slug in slugs:
            name = "mate-" + slug
            entries.append(
                {
                    "name": name,
                    "category": field,
                    "source": "MATE",
                    "text": (ROOT / name / "SKILL.md").read_text(encoding="utf8"),
                }
            )
    for item in json.loads((LIBRARY / "index.json").read_text(encoding="utf8")):
        content = (LIBRARY / item["name"] / "SKILL.md").read_bytes()
        if hashlib.sha256(content).hexdigest() != item["sha256"]:
            raise Problem("The installed skill library needs to be repaired.")
        entries.append({**item, "text": content.decode("utf8")})
    return entries


@lru_cache(maxsize=3)
def archive(group):
    if group not in {"all", "frontend", "engineering"}:
        raise Problem("Choose an available skills pack.")
    data = io.BytesIO()
    sources = []

    def add(z, path, body):
        info = zipfile.ZipInfo(path)
        info.compress_type = zipfile.ZIP_DEFLATED
        z.writestr(info, body)

    with zipfile.ZipFile(data, "w") as z:
        add(z, "README.md", GUIDE)
        for row in catalog():
            frontend = row["category"] == "Frontend"
            if group != "all" and (group == "frontend") != frontend:
                continue
            name = row["name"]
            sources.append({k: v for k, v in row.items() if k != "text"})
            if row["source"] == "MATE":
                add(z, name + "/SKILL.md", row["text"])
                continue
            folder = LIBRARY / name
            for file in sorted(folder.rglob("*")):
                if (
                    file.is_file()
                    and file.suffix.lower() in {".txt", ".md"}
                    and file.resolve().is_relative_to(folder.resolve())
                ):
                    add(z, file.relative_to(LIBRARY).as_posix(), file.read_bytes())
        add(z, "sources.json", json.dumps(sources, indent=2))
    return data.getvalue()
