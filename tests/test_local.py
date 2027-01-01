import threading
from http.server import ThreadingHTTPServer

import httpx

import launch
from mate import records
from mate.server import Access


def test_port_collision():
    with launch.listener(0) as owner:
        port = owner.getsockname()[1]
        owner.listen(1)
        with launch.listener(port) as other:
            assert other.getsockname()[1] != port
            assert other.getsockname()[0] == "127.0.0.1"


def test_launch_fragment(monkeypatch):
    opened = []
    monkeypatch.setattr(launch, "SILENT", False)
    monkeypatch.setattr(
        launch.webbrowser, "open", lambda url: opened.append(url) or True
    )
    monkeypatch.setattr(launch.sys, "argv", ["MATE.exe"])
    access = Access()
    code = access.issue()
    launch.show(7420, code)
    assert opened == ["http://127.0.0.1:7420/#pair=" + code]
    assert access.exchange(code) in access.sessions


def test_exported_server(tmp_path, monkeypatch):
    monkeypatch.setattr(records, "ROOT", tmp_path)
    (tmp_path / "index.html").write_text("Example")
    for version in range(2):
        with ThreadingHTTPServer(("127.0.0.1", 0), records.Handler) as server:
            thread = threading.Thread(
                target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
            )
            thread.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}"
                with httpx.Client(
                    base_url=url, trust_env=False, headers={"Origin": url}
                ) as client:
                    path = "/api/records"
                    assert client.get("/").text == "Example"
                    assert client.get("/records.sqlite3").status_code == 404
                    assert (
                        client.post(
                            path, json={}, headers={"Origin": "null"}
                        ).status_code
                        == 403
                    )
                    if not version:
                        assert client.get(path).json() == []
                        row = client.post(
                            path, json={"id": 999, "title": "first"}
                        ).json()
                        assert row == {"id": 1, "title": "first"}
                        assert (
                            client.patch(
                                path + "/1", json={"title": "second"}
                            ).status_code
                            == 200
                        )
                    else:
                        assert client.get(path).json() == [{"title": "second", "id": 1}]
                        assert client.delete(path + "/1").status_code == 200
                        assert client.get(path).json() == []
            finally:
                server.shutdown()
                thread.join(timeout=3)


def test_rejected_write_consumes_only_small_body_and_never_opens_db():
    from io import BytesIO
    from types import SimpleNamespace

    class Rejection:
        server = SimpleNamespace(server_port=8900)
        command = "POST"
        path = "/api/records"
        connection = SimpleNamespace(settimeout=lambda t: None)

        def reply(self, code, value):
            assert code == 403 and value == {}
            self.sent = True

    for length, remaining in (
        ("2", b"tail"),
        ("99999999", b"{}tail"),
        ("abc", b"{}tail"),
        ("-2", b"{}tail"),
    ):
        target = Rejection()
        target.headers = {
            "Host": "127.0.0.1:8900",
            "Origin": "null",
            "Content-Length": length,
        }
        target.rfile = BytesIO(b"{}tail")
        records.Handler.handle_app(target)
        assert target.sent and target.rfile.read() == remaining
