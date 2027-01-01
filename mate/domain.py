from __future__ import annotations

import json
import re
from pathlib import PurePosixPath
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Problem(Exception):
    """An error safe to display to the local owner."""


class Quota(Problem):
    pass


class RateLimited(Problem):
    def __init__(self, message, until):
        super().__init__(message)
        self.until = until


class ConnectionFailed(Problem):
    pass


class BadOutput(Problem):
    pass


class Correctable(BadOutput):
    """A precise diagnostic the original local builder can act on once."""


def check_batch(results):
    """Settle parallel work first, then honor the last provider reset."""
    errors = [v for v in results if isinstance(v, BaseException)]
    if errors:
        raise max(
            errors,
            key=lambda error: error.until if isinstance(error, RateLimited) else -1,
        )


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Member(Strict):
    provider: Literal[
        "codex",
        "claude",
        "copilot",
        "agy",
        "ollama",
        "openai",
        "anthropic",
        "gemini",
        "zai",
        "deepseek",
        "claude_local",
        "copilot_local",
    ]
    model: str = Field(pattern=r"^[A-Za-z0-9][a-zA-Z0-9._:/+-]{0,119}$")
    effort: Literal["default", "minimal", "low", "medium", "high", "xhigh", "max"] = (
        "default"
    )
    specialty: Literal[
        "Auto", "Design", "Engineering", "Research", "Quality", "Strategy"
    ] = "Auto"


Roster = Annotated[list[Member], Field(min_length=1, max_length=9)]
CallLimit = Annotated[int, Field(ge=1, le=18)]


def _check_team(members: list[Member], limit: int, *, local_review=False):
    if any(m.provider.endswith("_local") and m.model == "auto" for m in members):
        raise ValueError("Local tools require an installed model")
    if len({(m.provider, m.model, m.effort) for m in members}) != len(members):
        raise ValueError("Duplicate team member")
    if limit < (len(members) + int(not local_review) if len(members) > 1 else 1):
        raise ValueError("Budget too small for this team")


class TeamSettings(Strict):
    """Persistent preferences only. File permissions always belong to a single run."""

    members: Roster
    limit: CallLimit

    @model_validator(mode="after")
    def valid(self):
        _check_team(self.members, self.limit)
        return self


class SkillNote(Strict):
    name: str = Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=64)
    slot: int = Field(ge=0, le=8, strict=True)
    text: str = Field(min_length=1, max_length=600)


class RequestPlan(Strict):
    id: UUID
    chat: UUID | None = None
    prompt: str = Field(min_length=1, max_length=12000)
    mode: Literal["ask", "build", "app", "custom", "code"] = "ask"
    members: Roster
    limit: CallLimit
    native: bool = False
    isolated_test: bool = False
    backups: bool = False
    protect_credits: bool = False
    local_review: bool = False
    skill_pack: bool = False
    skill_note: SkillNote | None = None
    brief: dict[
        Annotated[str, Field(min_length=1, max_length=150)],
        Annotated[str, Field(min_length=1, max_length=1200)],
    ] = Field(default_factory=dict, max_length=6)
    revise_from: UUID | None = None

    @model_validator(mode="after")
    def valid(self):
        if self.native and (self.skill_pack or self.skill_note):
            raise ValueError("Skills are only available when direct editing is off.")
        if self.skill_note and self.skill_note.slot >= len(self.members):
            raise ValueError("Choose a member of this team for the skill.")
        if self.local_review and not (
            self.protect_credits and self.mode == "custom" and len(self.members) == 7
        ):
            raise ValueError(
                "Local review requires a protected custom build with two local advisors."
            )
        if self.protect_credits and (
            self.mode not in {"custom", "code"}
            or self.members[0].provider != "codex"
            or (self.mode == "custom" and not self.isolated_test)
            or any(m.provider != "ollama" for m in self.members[1:])
        ):
            raise ValueError(
                "Protected runs require Codex, local specialists and Docker tests for custom apps."
            )
        if self.mode == "custom" and (
            self.members[0].provider != "codex" or not 5 <= len(self.members) <= 7
        ):
            raise ValueError("Choose Codex, four builders and up to two advisors.")
        if self.native and (
            self.members[0].provider not in {"claude", "agy", "copilot"}
            or self.mode == "ask"
        ):
            raise ValueError("Native tools require a command-line project lead")
        if self.revise_from and (not self.chat or self.mode == "ask"):
            raise ValueError("Revisions must reference a project in this chat.")
        if any(m.provider == "codex" for m in self.members[1:]):
            raise ValueError("Codex can only coordinate.")
        if self.members[0].provider == "codex" and len(self.members) < 2:
            raise ValueError("Choose at least one specialist for Codex to coordinate.")
        _check_team(self.members, self.limit, local_review=self.local_review)
        return self


RESERVED = {
    "con",
    "prn",
    "aux",
    "nul",
    "conin$",
    "conout$",
    *(f"{k}{i}" for k in ("com", "lpt") for i in range(10)),
}
BLOCKED = {
    ".git",
    ".env",
    ".ssh",
    ".idea",
    ".vscode",
    ".github",
    "node_modules",
    ".codex",
    ".claude",
    ".mcp.json",
    "agents.md",
    "claude.md",
    "desktop.ini",
    "autorun.inf",
    "start.cmd",
    "mate-readme.txt",
    "records.sqlite3",
}


def valid_path(name):
    if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9_.@/-]{1,140}", name):
        raise BadOutput("A file name contains unsupported characters.")
    parts = name.split("/")
    if len(parts) > 8 or any(
        not p
        or p.endswith(".")
        or p.startswith(".")
        or p.lower() in BLOCKED
        or p.lower().split(".")[0] in RESERVED
        for p in parts
    ):
        raise BadOutput("A reserved or unsafe file name was rejected.")
    if PurePosixPath(name).suffix.lower() in {
        ".exe",
        ".dll",
        ".com",
        ".lnk",
        ".msi",
        ".scr",
        ".reg",
        ".url",
        ".hta",
        ".pif",
        ".cpl",
    }:
        raise BadOutput("Binary launchers are not supported.")
    return name


def validate_files(files):
    if not isinstance(files, dict) or not 1 <= len(files) <= 48:
        raise BadOutput("Return between 1 and 48 text files.")
    names = set()
    total = 0
    for name, body in files.items():
        key = valid_path(name).lower()
        if key in names or not isinstance(body, str) or "\0" in body:
            raise BadOutput("Ambiguous file name or invalid file contents.")
        names.add(key)
        total += len(body.encode())
    if total > 320000:
        raise BadOutput("Project exceeds the 320 KB text limit.")
    if any(
        str(parent).lower() in names
        for n in names
        for parent in PurePosixPath(n).parents
    ):
        raise BadOutput("A file and folder share a name.")
    return files


def object_reply(text):
    text = text.strip()
    if text.startswith("```") and text.endswith("```"):
        text = text.partition("\n")[2][:-3]

    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise BadOutput("Ambiguous duplicate keys in model output.")
        return obj

    try:
        data = json.loads(text, object_pairs_hook=unique)
        if isinstance(data, dict):
            return data
    except (ValueError, RecursionError):
        pass
    raise BadOutput("The response was not a complete JSON object.")


def apply_changes(base, data):
    changes = data.get("files")
    removed = data.get("remove", [])
    if not isinstance(changes, dict) or not isinstance(removed, list):
        raise BadOutput("Missing files object or invalid removals.")
    files = dict(base)
    for name in removed:
        files.pop(valid_path(name), None)
    files.update(changes)
    return validate_files(files)
