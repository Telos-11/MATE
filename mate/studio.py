"""Validated specialist decisions compiled into MATE's single-collection app runtime."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from .domain import BadOutput, object_reply

PARTS = ("records", "theme", "content", "workflow")
RUNTIME = """MATE builds the browser code and bundles its own Python service as server.py.
The fixed service uses GET and POST /api/records and PATCH and DELETE /api/records/{id}.
It stores each record as JSON with a server-assigned integer id in records.sqlite3 beside
the service. The primary name is required in the UI and stored as title. Extra controls
are optional and stored as field_0, field_1 and so on. The service checks JSON, not field
semantics. Search covers all fields. The first choice field also gets a dropdown filter.
The browser uses these built-in controls and paths. Do not invent any API paths,
selectors or field keys. Describe visible behavior in user terms."""
PLANNING = (
    """Plan a working single-collection app with MATE's built-in responsive components,
browser controls, Python API and SQLite database. Do not assign code or filenames.
The four deliverables are exactly: records, theme, content, workflow. Assign each ONCE.
records defines the primary text field, extra fields and choices. theme selects the palette,
typography, density and layout. content writes product name, onboarding and empty-state copy.
workflow chooses list order, presentation, action labels, search and feedback.
In fields, list the exact user-facing field labels in order. The first value is the
required text identifying an individual record (e.g. "Item name" for equipment loans).
Never include an app title, form heading, database ID or redundant name. Use 1 to 6
distinct short labels, only fields needed for the brief. Preserve existing labels on
revision unless the user requested changes to them. Choice fields start at the first
option, so do not assume that one can be left blank.
For four specialists assign ONE different deliverable per specialist. For fewer specialists
group them, never omit any. MATE assigns any reviewers separately after browser tests.
Do not add other keys or slots. Prefer engineering for records, design for
theme, strategy for content and quality for workflow. Agree on terminology and exact fields
in contract. All apps have add, edit, cancel, delete, filter/search, and SQLite persistence.
The first field is always stored as title. Other fields can be text, notes, number, date,
choice or checkbox. Don't promise additional features or external services. Include the
user's explicit feature goals as criteria even when a goal may be unsupported.
Use only user-visible goals from the request and brief as grading criteria.
"""
    + RUNTIME
)
CAPABILITIES = {
    "records": "Drive form and SQLite record shape. title_label and title_hint describe the required primary name (stored as title). List ONLY additional fields in extra, [] for none. Use label, kind and options (comma-separated for choice and empty string otherwise). Do not repeat the title field. Up to 5 extras.",
    "theme": "Choose a consistent visual system for this specific audience. Pick the closest palette, type treatment, spacing and form layout offered by the schema.",
    "content": "Write short product-specific UI copy. Keep the supplied app name. Provide a benefit-oriented introduction, a plural collection heading and a helpful empty state. No sample data or markup.",
    "workflow": "Define interactions. Choose ordering and display, short button labels, search placeholder, and success/error messages. Follow the brief's exact labels if specified. Use simple verbs like Add, Rename, Save changes, Delete and Cancel.",
}
Text = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)
]
Label = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=58)
]


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Extra(Decision):
    label: Label
    kind: Literal["text", "notes", "number", "date", "choice", "checkbox"]
    options: str = Field(max_length=300)


class Records(Decision):
    title_label: Label
    title_hint: Text
    extra: list[Extra] = Field(max_length=5)


class Theme(Decision):
    palette: Literal[
        "pine", "cobalt", "aubergine", "ocean", "ochre", "clay", "graphite", "night"
    ]
    typography: Literal["editorial", "modern", "technical"]
    density: Literal["compact", "comfortable"]
    layout: Literal["side", "top"]


class Content(Decision):
    name: Label
    introduction: Text
    collection: Label
    empty_heading: Label
    empty_hint: Text


class Workflow(Decision):
    order: Literal["newest", "oldest", "alphabetical"]
    display: Literal["cards", "rows"]
    search_hint: Label
    add: Label
    edit: Label
    save: Label
    cancel: Label
    delete: Label
    saved_message: Text
    deleted_message: Text
    error_message: Text


TYPES = {"records": Records, "theme": Theme, "content": Content, "workflow": Workflow}
START = "const mateSpec = "
END = "; // end mateSpec"


def schema_for(keys, fields=None):
    # Inline field definitions so local schema engines don't have to resolve references.
    def inline(node, definitions):
        if isinstance(node, list):
            return [inline(n, definitions) for n in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            return inline(definitions[node["$ref"].split("/")[-1]], definitions)
        return {
            k: inline(v, definitions)
            for k, v in node.items()
            if k not in {"$defs", "title"}
        }

    props = {}
    for key in keys:
        schema = TYPES[key].model_json_schema()
        props[key] = inline(schema, schema.get("$defs", {}))
    if "records" in keys and fields:
        form = props["records"]["properties"]
        form["title_label"] = {"type": "string", "enum": [fields[0]]}
        extra = form["extra"]
        extra["minItems"] = extra["maxItems"] = len(fields) - 1
        if len(fields) > 1:
            extra["items"]["properties"]["label"] = {
                "type": "string",
                "enum": fields[1:],
            }
    return {
        "type": "object",
        "properties": props,
        "required": list(keys),
        "additionalProperties": False,
    }


def instructions(keys, fields=None):
    return (
        "Decide only your assigned parts of the app. MATE implements these decisions "
        "with its tested browser controls and database. Output exactly one JSON object "
        "following this schema. Do not include code, markdown or explanations. "
        + " ".join(CAPABILITIES[k] for k in keys)
        + " JSON schema "
        + json.dumps(schema_for(keys, fields), separators=(",", ":"))
    )


def parse_parts(raw, keys, fields=None):
    value = object_reply(raw)
    if set(value) != set(keys):
        raise BadOutput("Each specialist must supply only its own app decisions.")
    try:
        data = {k: TYPES[k].model_validate(value[k]).model_dump() for k in keys}
    except ValidationError as exc:
        raise BadOutput(
            "The specialist returned invalid app settings for "
            + ", ".join(keys)
            + ". No changes were made."
        ) from exc
    if "records" in data:
        record = data["records"]
        labels = [record["title_label"], *(f["label"] for f in record["extra"])]
        if fields and labels != fields:
            raise BadOutput(
                "The submitted form fields differ from the agreed names or order. No changes were made."
            )
        names = {record["title_label"].casefold()}
        for field in record["extra"]:
            name = field["label"].casefold()
            if name in names:
                raise BadOutput("Two record fields have the same name.")
            names.add(name)
            if field["kind"] == "choice" and not any(
                x.strip() for x in field["options"].split(",")
            ):
                raise BadOutput("A choice field needs at least one option.")
    return data


def render(parts):
    data = json.dumps(parts, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    for char in "<>&;":
        data = data.replace(char, f"\\u{ord(char):04x}")
    template = Path(__file__).with_name("app_shell.html").read_text(encoding="utf8")
    return {"index.html": template.replace("@@MATE_SPEC@@", data)}


def previous(files):
    source = files.get("index.html", "")
    if START not in source or END not in source:
        return None
    try:
        config = parse_parts(source.split(START, 1)[1].split(END, 1)[0], PARTS)
    except BadOutput:
        return None
    # An unrelated/legacy page must not be treated as an editable component document.
    if render(config) != files:
        return None
    return config
