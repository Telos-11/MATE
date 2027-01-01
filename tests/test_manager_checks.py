import json

import pytest

from mate import isolated, workflow
from mate.domain import BadOutput

PROBE = {
    "collection": "/api/items",
    "create": "/api/add",
    "fields": ["name", "owner"],
    "rows": "items",
    "form": "entry",
    "delete": "/api/remove",
    "delete_button": "Delete",
    "feedback": "notice",
    "required_fields": ["name", "owner"],
}


def test_contract_excludes_missing_or_colliding_controls():
    with pytest.raises(ValueError):
        workflow.Probe(**(PROBE | {"required_fields": ["missing"]}))
    with pytest.raises(ValueError):
        workflow.Probe(**(PROBE | {"feedback": "items"}))
    with pytest.raises(ValueError):
        workflow.Probe(**(PROBE | {"create": "/api/remove"}))
    assert workflow.Probe(**PROBE).feedback == "notice"


@pytest.mark.asyncio
@pytest.mark.parametrize("corrupt", [False, True])
async def test_special_text_round_trip_does_not_modify_other_records(corrupt):
    class Guest:
        def __init__(self):
            self.rows = [{"id": 1, "name": "one", "owner": "owner"}]

        async def request(self, method, path, body=b""):
            if method == "GET":
                return 200, "application/json", json.dumps(self.rows).encode()
            item = json.loads(body)
            assert any("'" in v and "é" in v and "<" in v for v in item.values())
            self.rows.append({**item, "id": 2})
            return 201, "application/json", b"{}"

        async def restart(self):
            if corrupt:
                self.rows[0]["name"] = "overwritten"

    if corrupt:
        with pytest.raises(BadOutput):
            await workflow.check_literal_text(Guest(), workflow.Probe(**PROBE))
    else:
        assert "restart" in await workflow.check_literal_text(
            Guest(), workflow.Probe(**PROBE)
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fault", [None, "Host", "Origin", "empty", "ID", "write", "malformed"]
)
async def test_rejected_writes_have_no_side_effects(fault):
    class Guest:
        def __init__(self):
            self.values = [{"id": 1, "name": "A", "owner": "B"}]

        async def request(self, method, path, body=b"", *, context="default"):
            if method == "GET":
                return 200, "application/json", json.dumps(self.values).encode()

            def reply(code):
                return code, "application/json", b'{"result":"test"}'

            if context in {"foreign_host", "foreign_origin"}:
                if fault == "write":
                    self.values.clear()
                return reply(200 if fault and context.endswith(fault.lower()) else 403)
            if context == "same_origin":
                return reply(400)
            try:
                data = json.loads(body)
            except ValueError:
                return reply(200 if fault == "malformed" else 400)
            if path == "/api/remove":
                return reply(200 if fault == "ID" else 400)
            if (
                fault == "empty"
                and isinstance(data, dict)
                and data.get("owner") == "   "
            ):
                return reply(200)
            return reply(400)

    if fault:
        with pytest.raises(BadOutput):
            await workflow.check_boundaries(
                Guest(), workflow.Probe(**PROBE), same_origin=True
            )
    else:
        evidence = await workflow.check_boundaries(
            Guest(), workflow.Probe(**PROBE), same_origin=True
        )
        assert len(evidence) >= 3 and "Origin" in " ".join(evidence)


@pytest.mark.asyncio
async def test_header_probe_cannot_pass_user_controlled_headers():
    with pytest.raises(isolated.InvalidBackend):
        await isolated.Runner().request("GET", "/", context="any value")


@pytest.mark.asyncio
@pytest.mark.parametrize("corrupt", [None, "insert", "update", "delete", "duplicate"])
async def test_valid_writes_preserve_other_values(monkeypatch, corrupt):
    class Guest:
        def __init__(self, files):
            self.rows = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def restart(self):
            pass

        async def request(self, method, path, body=b""):
            if method == "GET":
                return 200, "application/json", json.dumps(self.rows).encode()
            data = json.loads(body)
            if path == "/api/add":
                self.rows.append(dict(data, id=len(self.rows) + 1, status="open"))
                if corrupt == "insert" and len(self.rows) == 2:
                    self.rows[0]["name"] = "lost"
            elif data["id"] not in {row["id"] for row in self.rows}:
                return 404, "application/json", b"{}"
            elif path == "/api/update":
                self.rows[0]["status"] = "closed"
                if corrupt == "update":
                    self.rows[0]["owner"] = "lost"
                if corrupt == "duplicate":
                    self.rows.append(self.rows[0].copy())
            else:
                self.rows = self.rows[:1]
                if corrupt == "delete":
                    self.rows[0]["status"] = "open"
            return 200, "application/json", b"{}"

    monkeypatch.setattr(workflow, "Runner", Guest)
    probe = workflow.Probe(
        **PROBE,
        transition="/api/update",
        transition_button="Close",
        initial="open",
        updated="closed",
    )
    if corrupt:
        with pytest.raises(BadOutput):
            await workflow.backend_check({}, probe)
    else:
        await workflow.backend_check({}, probe)


@pytest.mark.asyncio
async def test_mandatory_runtime_is_never_silently_skipped(monkeypatch):
    class Missing:
        def __init__(self, files):
            pass

        async def __aenter__(self):
            raise isolated.Unavailable()

        async def __aexit__(self, *args):
            pass

    monkeypatch.setattr(workflow, "Runner", Missing)
    with pytest.raises(isolated.Unavailable):
        await workflow.backend_check(
            {}, workflow.Probe(**PROBE), strict_types=True, extended=True
        )
