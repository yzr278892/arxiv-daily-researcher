"""LLM directories, probes and workers share proxy routing without real services."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from socketserver import StreamRequestHandler, ThreadingTCPServer
from threading import Thread
from types import SimpleNamespace

import pytest

from modern_webui import backend
from utils import llm_resilience


@contextmanager
def synthetic_server(label):
    observed = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def respond(self, body):
            observed.append((self.command, self.path))
            payload = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self):
            self.respond({"data": [{"id": label}]})

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            self.respond({"id": "synthetic", "model": "synthetic-model", "choices": [
                {"message": {"role": "assistant", "content": "OK"}},
            ]})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", observed
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


@pytest.fixture(autouse=True)
def isolated_proxy_environment(monkeypatch):
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)


def configure(monkeypatch, proxy_url, *, enabled=True, scope=True, no_proxy=""):
    monkeypatch.setattr(backend, "read_env", lambda: {})
    monkeypatch.setattr(backend, "flat_config", lambda: {
        "proxy_enabled": enabled, "proxy_llm_api": scope,
        "proxy_url": proxy_url, "proxy_no_proxy": no_proxy,
    })
    monkeypatch.setattr(llm_resilience, "settings", SimpleNamespace(
        LLM_TIMEOUT_SECONDS=2, LLM_SDK_MAX_RETRIES=0, PROXY_NO_PROXY=no_proxy,
        get_proxy_dict=lambda service: {"http": proxy_url, "https": proxy_url}
        if enabled and scope and service == "llm_api" else None,
    ))


def invoke(kind, base_url):
    if kind == "catalog":
        result = backend.llm_provider_models({
            "provider_id": "synthetic", "base_url": base_url, "api_key": "synthetic-key",
        })
        assert result["models"]
    elif kind == "probe":
        result = backend.connection_test("cheap_llm", {
            "base_url": base_url, "api_key": "synthetic-key", "model": "synthetic-model",
        })
        assert result["ok"], result
    else:
        with llm_resilience.build_llm_client("synthetic-key", base_url) as client:
            result = client.chat.completions.create(model="synthetic-model", messages=[])
            assert result.choices[0].message.content == "OK"


@pytest.mark.parametrize("kind", ["catalog", "probe", "worker"])
@pytest.mark.parametrize("no_proxy,route", [("", "proxy"), ("127.0.0.1", "direct")])
@pytest.mark.parametrize("ambient", [False, True])
def test_saved_proxy_and_bypass_use_the_same_route_everywhere(monkeypatch, kind, no_proxy, route, ambient):
    with synthetic_server("direct") as (base, direct), synthetic_server("proxy") as (proxy_url, proxy):
        configure(monkeypatch, proxy_url, no_proxy=no_proxy)
        # Ambient proxies must not defeat an explicit saved bypass.
        if ambient:
            monkeypatch.setenv("HTTP_PROXY", proxy_url)
            monkeypatch.setenv("NO_PROXY", "")
        environment = dict(os.environ)
        invoke(kind, base + "/v1")
        assert dict(os.environ) == environment
        assert len(proxy) == (1 if route == "proxy" else 0)
        assert len(direct) == (1 if route == "direct" else 0)


@pytest.mark.parametrize("kind", ["catalog", "probe", "worker"])
@pytest.mark.parametrize("enabled,scope", [(False, True), (True, False)])
def test_disabled_saved_proxy_keeps_process_proxy_defaults(monkeypatch, kind, enabled, scope):
    with synthetic_server("direct") as (base, direct), synthetic_server("environment") as (proxy_url, proxy):
        configure(monkeypatch, "http://unused-proxy.test:9", enabled=enabled, scope=scope)
        monkeypatch.setenv("HTTP_PROXY", proxy_url)
        environment = dict(os.environ)
        invoke(kind, base + "/v1")
        assert dict(os.environ) == environment
        assert len(proxy) == 1 and not direct


@pytest.mark.parametrize("kind", ["catalog", "probe", "worker"])
def test_process_no_proxy_is_preserved_without_a_saved_override(monkeypatch, kind):
    with synthetic_server("direct") as (base, direct), synthetic_server("environment") as (proxy_url, proxy):
        configure(monkeypatch, "", enabled=False)
        monkeypatch.setenv("HTTP_PROXY", proxy_url)
        monkeypatch.setenv("NO_PROXY", "127.0.0.1")
        invoke(kind, base + "/v1")
        assert len(direct) == 1 and not proxy


@pytest.mark.parametrize("url,rules,expected", [
    ("http://localhost:12345/v1", "localhost,127.0.0.1", True),
    ("https://models.example.test/v1", ".example.test", True),
    ("https://example.test/v1", "*.example.test", True),
    ("https://notexample.test/v1", "example.test", False),
    ("https://models.example.test/v1", "example.test:443", True),
    ("http://models.example.test/v1", "example.test:443", False),
    ("http://127.0.0.1:8000/v1", "127.0.0.1:8001", False),
    ("http://127.0.0.1:8000/v1", "127.0.0.0/8", True),
    ("http://[::1]:8000/v1", "[::1]:8000", True),
    ("http://[::1]:8000/v1", "::1", True),
    ("http://[2001:db8::1]/v1", "2001:db8::/32", True),
    ("https://models.example.test/v1", "localhost\n*", True),
    ("https://models.example.test/v1", "http://models.example.test", False),
    ("https://models.example.test/v1", "models.example.test:invalid", False),
])
def test_saved_bypass_rules_cover_hosts_ports_and_networks(url, rules, expected):
    from utils.llm_proxy import bypass_proxy

    assert bypass_proxy(url, rules) is expected


@pytest.mark.parametrize("saved,bypass,route", [
    (False, False, "proxy"), (True, False, "proxy"), (True, True, "direct"),
])
def test_requests_helper_matches_httpx_routing_without_changing_environment(monkeypatch, saved, bypass, route):
    import requests
    from utils.llm_proxy import requests_proxy_kwargs

    with synthetic_server("direct") as (base, direct), synthetic_server("proxy") as (proxy_url, proxy):
        monkeypatch.setenv("HTTP_PROXY", proxy_url)
        monkeypatch.setenv("ALL_PROXY", proxy_url)
        environment = dict(os.environ)
        with requests.Session() as client:
            response = client.get(base + "/v1/models", timeout=2, **requests_proxy_kwargs(
                base, proxy_url=proxy_url if saved else "", no_proxy="127.0.0.1" if bypass else "",
            ))
            assert response.json()["data"][0]["id"] == route
        assert dict(os.environ) == environment
        assert len(proxy) == (1 if route == "proxy" else 0)
        assert len(direct) == (1 if route == "direct" else 0)


@contextmanager
def synthetic_socks_proxy():
    """Accept SOCKS5 handshakes and return synthetic HTTP without forwarding."""
    observed = []

    class Handler(StreamRequestHandler):
        def handle(self):
            self.request.settimeout(2)
            greeting = self.rfile.read(2)
            assert greeting[0] == 5 and 0 in self.rfile.read(greeting[1])
            self.wfile.write(b"\x05\x00")
            command = self.rfile.read(4)
            assert command[:3] == b"\x05\x01\x00"
            size = {1: 4, 4: 16}.get(command[3])
            if command[3] == 3:
                size = self.rfile.read(1)[0]
            assert size is not None
            destination = self.rfile.read(size)
            port = int.from_bytes(self.rfile.read(2), "big")
            self.wfile.write(b"\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00")
            method, path, _ = self.rfile.readline().decode("ascii").split()
            length = 0
            while (header := self.rfile.readline()) not in (b"\r\n", b"\n", b""):
                if header.lower().startswith(b"content-length:"):
                    length = int(header.split(b":", 1)[1])
            self.rfile.read(length)
            observed.append((method, path, destination, port))
            body = {"data": [{"id": "socks"}]} if method == "GET" else {
                "id": "synthetic", "model": "synthetic-model",
                "choices": [{"message": {"role": "assistant", "content": "OK"}}],
            }
            payload = json.dumps(body).encode()
            self.wfile.write(
                b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\n"
                + f"Content-Length: {len(payload)}\r\n\r\n".encode() + payload
            )

    with ThreadingTCPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
        thread.start()
        try:
            yield server.server_address[1], observed
        finally:
            server.shutdown()
            thread.join(timeout=2)


@pytest.mark.parametrize("kind", ["catalog", "probe", "worker", "requests"])
@pytest.mark.parametrize("scheme", ["socks5", "socks5h"])
def test_socks_routes_use_declared_httpx_and_requests_dependencies(monkeypatch, kind, scheme):
    from utils.llm_proxy import requests_proxy_kwargs
    import requests

    with synthetic_socks_proxy() as (port, observed):
        proxy_url = f"{scheme}://127.0.0.1:{port}"
        configure(monkeypatch, proxy_url)
        base = "http://127.0.0.1:8000/v1"
        if kind == "requests":
            with requests.Session() as client:
                response = client.get(base + "/models", timeout=2, **requests_proxy_kwargs(
                    base, proxy_url=proxy_url,
                ))
                assert response.json()["data"][0]["id"] == "socks"
        else:
            invoke(kind, base)
        assert len(observed) == 1 and observed[0][3] == 8000
