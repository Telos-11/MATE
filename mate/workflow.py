"""Declarative checks on disposable apps. The plan provides names, never test code."""

import json
import secrets
from typing import Annotated

from pydantic import Field, model_validator

from .domain import BadOutput, Strict
from .isolated import Runner, Unavailable

Id = Annotated[str, Field(pattern=r"^[A-Za-z][\w-]{0,63}$")]
Route = Annotated[str, Field(pattern=r"^/api/[A-Za-z0-9_/-]{1,100}$")]


class Probe(Strict):
    collection: Route
    create: Route
    fields: list[Id] = Field(min_length=1, max_length=6)
    form: Id
    rows: Id
    search: Id | None = None
    feedback: Id | None = None
    required_fields: list[Id] = Field(default_factory=list, max_length=6)
    transition: Route | None = None
    transition_button: str | None = Field(default=None, max_length=55)
    initial: str | None = Field(default=None, max_length=60)
    updated: str | None = Field(default=None, max_length=60)
    delete: Route | None = None
    delete_button: str | None = Field(default=None, max_length=55)

    @model_validator(mode="after")
    def consistent(self):
        controls = [
            v
            for v in (self.feedback, self.form, self.rows, self.search, *self.fields)
            if v
        ]
        actions = [v for v in (self.create, self.transition, self.delete) if v]
        if len(set(controls)) != len(controls) or len(set(actions)) != len(actions):
            raise ValueError("Use separate control IDs and POST paths.")
        if len(set(self.required_fields)) != len(self.required_fields) or not set(
            self.required_fields
        ) <= set(self.fields):
            raise ValueError("Required fields must be distinct form inputs.")
        if len(set(self.fields)) != len(self.fields) or bool(self.delete) != bool(
            self.delete_button
        ):
            raise ValueError(
                "Use distinct fields and specify the delete action completely."
            )
        if bool(self.transition) != bool(self.updated) or bool(self.transition) != bool(
            self.transition_button
        ):
            raise ValueError("Specify the status path, label and new value together.")
        return self


SPEC = """Also include the top-level JSON key "probe" for an app with a single
collection and text inputs. Use null for other types of apps. The probe is a JSON
object. Provide collection (GET list path), create (POST insert path), fields (list
of text input IDs identical to the database and JSON keys), form (form ID), rows
(list container ID), search (filter input ID or null), transition (POST status
change path or null), transition_button (exact short button text or null), initial
and updated (exact status strings or null), delete (POST delete path or null) and
delete_button (exact button text or null). Never include # in IDs. Every API path
starts with /api/. Use separate fixed POST routes with a JSON body containing only id
for changing status and deleting. Use integer id and the key status. GET returns a
bare list. All writes return JSON objects, including a 404 JSON error when an
update or delete targets an unknown id. Each record is one direct child
of the list containing its fields and buttons. Do not add actions beyond the user's
request. Include the exact same interaction rules in the interfaces for the builders."""


def sample(probe, index):
    return {
        k: f"Test{index}{n}{secrets.token_hex(3)}" for n, k in enumerate(probe.fields)
    }


async def records(r, probe):
    code, mime, body = await r.request("GET", probe.collection)
    if code != 200 or mime != "application/json":
        raise ValueError()
    values = json.loads(body)
    if not isinstance(values, list) or not all(isinstance(v, dict) for v in values):
        raise ValueError()
    return values


async def check_input_types(r, probe):
    """Exercise only declared text fields and numeric IDs in a disposable database."""

    async def rejected(path, payload):
        before = await records(r, probe)
        code, mime, body = await r.request("POST", path, json.dumps(payload).encode())
        return (
            code in (400, 422)
            and mime == "application/json"
            and isinstance(json.loads(body), dict)
            and await records(r, probe) == before
        )

    invalid = set()
    valid = sample(probe, 3)
    for field in probe.fields:
        for value in (None, 37):
            if not await rejected(probe.create, {**valid, field: value}):
                invalid.add("non-text values in text fields")
                break
    for path in (probe.transition, probe.delete):
        if path and not await rejected(path, {"id": True}):
            invalid.add("boolean values as record IDs")
    if invalid:
        raise BadOutput(
            "The isolated server could not reject "
            + " and ".join(sorted(invalid))
            + " with a JSON 400 or 422 and unchanged records."
        )


async def check_boundaries(r, probe, *, same_origin=False):
    """Every rejected input must leave the exact dataset unchanged."""
    baseline = await records(r, probe)
    evidence = []

    async def reject(path, data, label, *, context="default"):
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        options = {} if context == "default" else {"context": context}
        code, mime, raw = await r.request("POST", path, body, **options)
        statuses = (400, 403, 421) if context.startswith("foreign") else (400, 422)
        try:
            valid = (
                code in statuses
                and mime == "application/json"
                and isinstance(json.loads(raw), dict)
            )
        except (ValueError, RecursionError):
            valid = False
        if not valid or await records(r, probe) != baseline:
            raise BadOutput(
                "The isolated server could not reject "
                + label
                + " with a JSON error and leave all records unchanged."
            )

    values = sample(probe, 4)
    for field in probe.required_fields:
        await reject(
            probe.create, {**values, field: "   "}, "whitespace-only required text"
        )
        await reject(
            probe.create,
            {k: v for k, v in values.items() if k != field},
            "a missing required field",
        )
    if probe.required_fields:
        evidence.append(
            "Rejected missing and whitespace-only required fields without writing"
        )
    await reject(probe.create, b"{", "malformed JSON")
    await reject(probe.create, ["test"], "a JSON array instead of an object")
    evidence.append("Rejected malformed JSON and non-object bodies without writing")
    for path in (probe.transition, probe.delete):
        if path:
            for value in ("1", None, 1.5):
                await reject(path, {"id": value}, "an invalid ID type")
    if probe.transition or probe.delete:
        evidence.append("Rejected text, null and fractional IDs without changing data")
    if same_origin:
        for context, label in (
            ("foreign_host", "a foreign Host"),
            ("foreign_origin", "a foreign Origin"),
        ):
            await reject(probe.create, values, label, context=context)
        evidence.append("Rejected writes from a foreign Host and a foreign Origin")
    return evidence


async def check_literal_text(r, probe):
    """Check that legitimate names with punctuation survive a complete round trip."""
    before = await records(r, probe)
    values = {
        name: f"Café O'Neil <{i}> & {secrets.token_hex(2)}"
        for i, name in enumerate(probe.fields)
    }
    code, mime, body = await r.request(
        "POST", probe.create, json.dumps(values, ensure_ascii=False).encode()
    )

    def intact(rows):
        existing = {item["id"]: item for item in before}
        actual = {item["id"]: item for item in rows}
        fresh = [item for item in rows if item["id"] not in existing]
        return (
            len(rows) == len(before) + 1
            and len(fresh) == 1
            and type(fresh[0]["id"]) is int
            and all(actual.get(key) == value for key, value in existing.items())
            and all(fresh[0].get(key) == value for key, value in values.items())
        )

    saved = await records(r, probe)
    if not (
        200 <= code < 300
        and mime == "application/json"
        and isinstance(json.loads(body), dict)
        and intact(saved)
    ):
        raise BadOutput(
            "The isolated server could not save literal text with Unicode, punctuation and brackets while preserving existing records."
        )
    await r.restart()
    if await records(r, probe) != saved:
        raise BadOutput(
            "The isolated server could not preserve literal text and existing records on restart."
        )
    return "Preserved Unicode, quotes and brackets alongside earlier records through a second restart"


async def backend_check(
    files, probe, *, strict_types=False, extended=False, same_origin=False
):
    if probe is None:
        return
    evidence = []
    stage = "start on 127.0.0.1 port 8765 and load schema.sql"
    try:
        async with Runner({"index.html": "", "app.js": "", **files}) as r:
            stage = "return an empty JSON list on the collection GET"
            if await records(r, probe) != []:
                raise ValueError()

            async def post(path, payload, *, missing=False, local_origin=False):
                code, mime, raw = await r.request(
                    "POST",
                    path,
                    json.dumps(payload).encode(),
                    **({"context": "same_origin"} if local_origin else {}),
                )
                accepted = code == 404 if missing else 200 <= code < 300
                if (
                    not accepted
                    or mime != "application/json"
                    or not isinstance(json.loads(raw), dict)
                ):
                    raise ValueError()

            for i in (1, 2):
                stage = "save each record with a unique integer id and return it on GET"
                item = sample(probe, i)
                await post(probe.create, item, local_origin=same_origin and i == 2)
                values = await records(r, probe)
                match = [
                    v for v in values if all(v.get(k) == w for k, w in item.items())
                ]
                if (
                    len(values) != i
                    or len(match) != 1
                    or type(match[0].get("id")) is not int
                ):
                    raise ValueError()
                if probe.initial and match[0].get("status") != probe.initial:
                    raise ValueError()
                if i == 1:
                    first = match[0]["id"]
                    original = match[0]
                elif original not in values:
                    raise ValueError()
            last = match[0]["id"]
            if last == first:
                raise ValueError()
            for path in (probe.transition, probe.delete):
                if path:
                    stage = "return a JSON 404 for an unknown id without changing any records"
                    await post(path, {"id": max(first, last) + 1}, missing=True)
                    if await records(r, probe) != values:
                        raise ValueError()
            if probe.transition or probe.delete:
                evidence.append(
                    "Unknown IDs returned JSON 404 and left other records unchanged"
                )
            if strict_types:
                stage = "reject non-text values and boolean IDs with JSON errors without changing records"
                await check_input_types(r, probe)
                evidence.append(
                    "Rejected non-text inputs"
                    + (" and boolean IDs" if probe.transition or probe.delete else "")
                    + " without writing"
                )
            if extended:
                stage = "reject malformed input and preserve existing data"
                evidence.extend(
                    await check_boundaries(r, probe, same_origin=same_origin)
                )
                if same_origin:
                    evidence.append("Accepted a write with the matching local Origin")
            if probe.transition:
                stage = "change just the requested id using the agreed POST status path"
                await post(probe.transition, {"id": first})
                updated = await records(r, probe)
                items = {v["id"]: v for v in updated}
                if (
                    len(updated) != 2
                    or items[first]["status"] != probe.updated
                    or items[last] != match[0]
                    or any(items[first].get(k) != original[k] for k in probe.fields)
                ):
                    raise ValueError()
                original = items[first]
            if probe.delete:
                stage = "delete only the requested id on the agreed POST delete path"
                await post(probe.delete, {"id": last})
                if await records(r, probe) != [original]:
                    raise ValueError()
            stage = "keep saved rows after restarting the server"
            before = await records(r, probe)
            await r.restart()
            if await records(r, probe) != before:
                raise ValueError()
            if extended:
                stage = (
                    "round-trip text and keep other records intact on a second restart"
                )
                evidence.append(await check_literal_text(r, probe))
            return evidence
    except Unavailable:
        if extended:
            raise
        return
    except BadOutput:
        raise
    except Exception:  # noqa: BLE001 - only the failed stage may reach another model
        raise BadOutput("The isolated server could not " + stage + ".") from None


async def exercise(check, page, runner, probe):
    from playwright.async_api import expect

    check.step = "Verify the empty database"
    if await records(runner, probe) != []:
        raise ValueError()
    check.checks.append("Started the generated backend with an empty collection")
    rows = page.locator("#" + probe.rows + " > *")
    form = page.locator("#" + probe.form)
    feedback = page.locator("#" + probe.feedback) if probe.feedback else None
    initial_notice = (
        (await feedback.inner_text()).strip() if feedback is not None else ""
    )
    first, second = sample(probe, 1), sample(probe, 2)
    first_value = first[probe.fields[0]]
    second_value = second[probe.fields[0]]
    a, b = rows.filter(has_text=first_value), rows.filter(has_text=second_value)
    for i, item in enumerate((first, second), 1):
        check.step = f"Save record {i} through the form"
        for key, val in item.items():
            await page.locator("#" + key).fill(val)
        await form.get_by_role("button").first.click()
        row = a if i == 1 else b
        for v in item.values():
            await expect(row).to_contain_text(v, timeout=2800)
        if probe.initial:
            await expect(row).to_contain_text(probe.initial, timeout=2000)
        if i == 1 and feedback is not None:
            check.step = "Show visible feedback after saving the first record"
            if not await feedback.is_visible():
                check.step = "Reveal the hidden confirmation element after saving (remove hidden and override CSS display none)"
            await expect(feedback).to_be_visible(timeout=2200)
            check.step = "Replace the initial feedback with a nonempty confirmation"
            await expect(feedback).not_to_have_text(initial_notice, timeout=2200)
            if not (await feedback.inner_text()).strip():
                raise ValueError()
            check.checks.append("Displayed a visible message after a successful save")
        data = await records(runner, probe)
        if len(data) != i or not any(
            all(v.get(k) == x for k, x in item.items()) for v in data
        ):
            raise ValueError()
    check.checks.append(
        "Saved two distinct records and confirmed both through the generated API"
    )
    if probe.search:
        check.step = "Filter by each field and clear the search"
        field = page.locator("#" + probe.search)
        for val in first.values():
            await field.fill(val)
            await expect(b).to_be_hidden(timeout=2500)
            await expect(a).to_be_visible(timeout=2500)
            if probe.feedback:
                await field.fill(val[1:-2].swapcase())
                await expect(b).to_be_hidden(timeout=2500)
                await expect(a).to_be_visible(timeout=2500)
        await field.fill("")
        await expect(b).to_be_visible(timeout=2500)
        if probe.feedback:
            check.checks.append("Matched mixed-case partial searches across each field")
        check.checks.append("Filtered by each input and cleared the search")
    if probe.transition:
        check.step = "Change one status and check the other record"
        await a.get_by_role("button", name=probe.transition_button, exact=True).click()
        await expect(a).to_contain_text(probe.updated, timeout=3000)
        if probe.initial:
            await expect(b).to_contain_text(probe.initial, timeout=2000)
        if not any(
            v.get(probe.fields[0]) == first_value and v.get("status") == probe.updated
            for v in await records(runner, probe)
        ):
            raise ValueError()
        check.checks.append(
            "Verified the changed status on screen and in the API while the second row retained its status"
            if probe.initial
            else "Verified the changed status on screen and in the API"
        )
    if probe.delete:
        check.step = "Delete the second record"
        page.on("dialog", lambda dialog: dialog.accept())
        await b.get_by_role("button", name=probe.delete_button, exact=True).click()
        await expect(b).to_have_count(0, timeout=3000)
        check.checks.append("Removed the second record through its own button")
    check.step = "Restart the generated backend and verify saved data"
    await runner.restart()
    await page.reload(wait_until="networkidle")
    await expect(a).to_be_visible(timeout=3000)
    if probe.updated:
        await expect(a).to_contain_text(probe.updated, timeout=2500)
    await expect(b).to_have_count(0 if probe.delete else 1, timeout=2500)
    values = await records(runner, probe)
    expected = [first] if probe.delete else [first, second]
    if len(values) != len(expected):
        raise ValueError()
    for item, row in zip(expected, (a, b)):
        status = probe.updated if item is first and probe.transition else probe.initial
        for v in item.values():
            await expect(row).to_contain_text(v, timeout=2500)
        if status:
            await expect(row).to_contain_text(status, timeout=2500)
        if not any(
            all(v.get(k) == x for k, x in item.items())
            and (not status or v.get("status") == status)
            for v in values
        ):
            raise ValueError()
    check.checks.append(
        "Restarted the server and verified all remaining fields and expected statuses in the page and API"
        + (" and that the deleted row stayed absent" if probe.delete else "")
    )
