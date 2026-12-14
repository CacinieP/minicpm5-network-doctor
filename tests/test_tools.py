from __future__ import annotations

import email.message
import io
import json
import math
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request

import pytest

from minicpm_network_doctor.tools import (
    _DOH_RESOLVERS,
    FAKE_IP_TCP_NOTE,
    TOOLS,
    _classify_address,
    _ScopedRedirectHandler,
    _validate_host,
    _validate_resolver,
    _validate_timeout,
    _validate_url,
    execute_tool,
    inspect_hosts_file,
    inspect_proxy_environment,
    inspect_tls,
    openai_tools,
    resolve_dns,
    system_network_context,
)
from minicpm_network_doctor.tools import (
    test_http as run_http_test,
)
from minicpm_network_doctor.tools import (
    test_tcp as run_tcp_test,
)


def test_tool_schemas_match_registry() -> None:
    schemas = openai_tools()
    assert [item["function"]["name"] for item in schemas] == list(TOOLS)
    assert all(item["function"]["parameters"]["additionalProperties"] is False for item in schemas)


def test_resolve_localhost(monkeypatch) -> None:
    records = [
        (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", 443)),
        (socket.AF_INET6, socket.SOCK_STREAM, 0, "", ("::1", 443, 0, 0)),
    ]
    monkeypatch.setattr(
        "minicpm_network_doctor.tools.socket.getaddrinfo", lambda *args, **kwargs: records
    )
    result = resolve_dns("localhost")
    assert result["ok"] is True
    assert result["addresses"]
    assert {item["family"] for item in result["addresses"]} <= {"IPv4", "IPv6"}


def test_invalid_host_is_rejected_without_network_access() -> None:
    result = execute_tool("resolve_dns", {"host": "https://example.com"})
    assert result["ok"] is False
    assert result["error_type"] == "ValueError"


@pytest.mark.parametrize(
    "host",
    [
        None,
        "",
        "a" * 254,
        "bad host",
        "example.com/path",
        "example.com:443",
        "-bad.example",
        "bad-.example",
        "127.0.0.1%en0",
        "fe80::1%bad zone",
    ],
)
def test_host_validation_rejects_invalid_values(host) -> None:
    with pytest.raises(ValueError):
        _validate_host(host)


def test_host_validation_accepts_idna_and_bracketed_ipv6() -> None:
    assert _validate_host("例子.测试") == "xn--fsqu00a.xn--0zwm56d"
    assert _validate_host("[::1]") == "::1"


def test_timeout_is_type_checked_and_clamped() -> None:
    with pytest.raises(ValueError):
        _validate_timeout(True)
    assert _validate_timeout(0.01) == 0.5
    assert _validate_timeout(99) == 10.0
    for value in (math.inf, -math.inf, math.nan):
        with pytest.raises(ValueError, match="finite"):
            _validate_timeout(value)


def test_invalid_port_is_rejected() -> None:
    result = execute_tool("test_tcp", {"host": "localhost", "port": 70000})
    assert result["ok"] is False
    assert result["error_type"] == "ValueError"


def test_http_rejects_credentials() -> None:
    result = execute_tool("test_http", {"url": "https://user:secret@example.com/"})
    assert result["ok"] is False
    assert "credentials" in result["error"]


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com\\@evil.test/",
        "https://example.com/line\nbreak",
        "https://example.com:99999/",
        "https://example.com/" + "x" * 2_048,
    ],
)
def test_http_rejects_unsafe_or_invalid_urls(url) -> None:
    with pytest.raises(ValueError):
        _validate_url(url)


def test_url_validation_normalizes_idna_and_strips_fragment() -> None:
    assert _validate_url("HTTPS://例子.测试:443/a?b=1#secret") == (
        "https://xn--fsqu00a.xn--0zwm56d:443/a?b=1"
    )


def test_http_redirect_handler_blocks_unreported_host() -> None:
    handler = _ScopedRedirectHandler("example.com")
    request = urllib.request.Request("https://example.com/start", method="HEAD")

    redirected = handler.redirect_request(
        request,
        None,
        302,
        "Found",
        {},
        "https://other.example/landing",
    )

    assert redirected is None
    assert handler.blocked_target_host == "other.example"


def test_http_redirect_handler_blocks_unreported_port() -> None:
    handler = _ScopedRedirectHandler("example.com", {80, 443})
    request = urllib.request.Request("https://example.com/start", method="HEAD")

    redirected = handler.redirect_request(
        request,
        None,
        302,
        "Found",
        {},
        "https://example.com:2375/landing",
    )

    assert redirected is None
    assert handler.blocked_target_host == "example.com"
    assert handler.blocked_target_port == 2375


def test_unknown_tool_is_rejected() -> None:
    assert execute_tool("run_shell", {}) == {
        "ok": False,
        "error": "unknown_tool",
        "tool": "run_shell",
    }


def test_execute_tool_rejects_non_object_arguments() -> None:
    assert execute_tool("resolve_dns", []) == {
        "ok": False,
        "error": "arguments_must_be_an_object",
        "tool": "resolve_dns",
    }


def test_execute_tool_enforces_reported_target_scope() -> None:
    result = execute_tool(
        "resolve_dns",
        {"host": "other.example"},
        allowed_hosts=frozenset({"example.com"}),
    )

    assert result["ok"] is False
    assert result["error"] == "target_out_of_scope"
    assert result["target"] == "other.example"


def test_proxy_credentials_are_redacted(monkeypatch) -> None:
    for key in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HTTPS_PROXY", "http://alice:secret@127.0.0.1:7890")
    monkeypatch.setenv("NO_PROXY", "localhost,127.0.0.1")
    monkeypatch.setattr(
        "minicpm_network_doctor.tools.urllib.request.getproxies",
        lambda: {
            "https": "http://system:secret@127.0.0.1:7892",
            "no": "localhost,127.0.0.1",
        },
    )

    result = inspect_proxy_environment()

    assert result["proxy_variables"]["HTTPS_PROXY"] == "http://***@127.0.0.1:7890"
    assert "secret" not in str(result)
    assert result["no_proxy_entries"] == ["localhost", "127.0.0.1"]
    assert result["effective_proxies"]["HTTPS"] == "http://***@127.0.0.1:7892"


def test_invalid_proxy_port_is_hidden(monkeypatch) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:not-a-port")

    result = inspect_proxy_environment()

    assert result["proxy_variables"]["HTTP_PROXY"] == "[set; invalid port hidden]"


@pytest.mark.parametrize(
    "proxy", ["http://user:secret@[broken", "http://user:secret@example.com：80"]
)
def test_malformed_proxy_urls_do_not_expose_credentials(monkeypatch, proxy) -> None:
    monkeypatch.setenv("HTTP_PROXY", proxy)
    monkeypatch.setattr(
        "minicpm_network_doctor.tools.urllib.request.getproxies", lambda: {"https": proxy}
    )

    result = execute_tool("inspect_proxy_environment", {})

    assert result["ok"] is True
    assert result["proxy_variables"]["HTTP_PROXY"] == "[set; invalid URL hidden]"
    assert result["effective_proxies"]["HTTPS"] == "[set; invalid URL hidden]"
    assert "secret" not in str(result)


@pytest.mark.parametrize(
    "address,expected",
    [
        # RFC 2544 benchmarking range reused by Clash/Mihomo fake-ip pools.
        ("198.18.0.190", "fake-ip"),
        ("198.19.5.5", "fake-ip"),
        # RFC 6598 carrier-grade NAT / Tailscale overlay.
        ("100.64.0.1", "cg nat"),
        # Private ranges.
        ("10.0.0.1", "private"),
        ("172.16.4.20", "private"),
        ("192.168.1.1", "private"),
        # Loopback and link-local.
        ("127.0.0.1", "loopback"),
        ("::1", "loopback"),
        ("169.254.169.254", "link-local"),
        # Documentation / test ranges.
        ("192.0.2.1", "documentation"),
        ("203.0.113.5", "documentation"),
        # A well-known public address.
        ("8.8.8.8", "public"),
        ("93.184.216.34", "public"),
    ],
)
def test_classify_address_labels_known_ranges(address: str, expected: str) -> None:
    assert _classify_address(address).startswith(expected)


def test_classify_address_rejects_garbage() -> None:
    assert _classify_address("not-an-ip") == "invalid"


def test_resolve_dns_flags_fake_ip_addresses(monkeypatch) -> None:
    """When DNS returns a fake-IP address, report the mapping without assigning blame."""
    fake_records = [
        (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("198.18.0.190", 443)),
    ]

    def fake_getaddrinfo(host, port, *, type):  # noqa: ARG001
        return fake_records

    monkeypatch.setattr("minicpm_network_doctor.tools.socket.getaddrinfo", fake_getaddrinfo)

    result = resolve_dns("registry.npmjs.org")

    assert result["ok"] is True
    assert result["addresses"][0]["classification"].startswith("fake-ip")
    assert any("fake-ip" in obs for obs in result["observations"])
    assert any("Clash" in obs or "Mihomo" in obs for obs in result["observations"])


def test_fake_ip_observation_does_not_claim_a_connectivity_failure(monkeypatch) -> None:
    fake_records = [
        (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("198.18.0.190", 443)),
    ]
    monkeypatch.setattr(
        "minicpm_network_doctor.tools.socket.getaddrinfo",
        lambda host, port, *, type: fake_records,  # noqa: ARG005
    )

    result = resolve_dns("registry.npmjs.org")
    observation = " ".join(result["observations"])
    lowered = observation.lower()

    assert "proxy-managed DNS path" in observation
    assert "does not establish a connectivity failure" in observation
    assert "hijack" not in lowered
    assert "blackhol" not in lowered
    assert "may be intercepting" not in lowered


def test_resolve_dns_confirms_public_addresses(monkeypatch) -> None:
    """When all addresses are public, observations should say so without warning."""
    public_records = [
        (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 443)),
    ]

    monkeypatch.setattr(
        "minicpm_network_doctor.tools.socket.getaddrinfo",
        lambda host, port, *, type: public_records,  # noqa: ARG005
    )

    result = resolve_dns("example.com")

    assert result["observations"] == ["All resolved addresses are public routable IPs."]


def test_inspect_hosts_file_returns_only_requested_entries(monkeypatch, tmp_path) -> None:
    hosts = tmp_path / "hosts"
    hosts.write_text(
        "127.0.0.1 localhost\n"
        "198.18.0.42 registry.example.org registry\n"
        "10.0.0.4 internal.example.org # private\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("minicpm_network_doctor.tools._hosts_file_path", lambda: hosts)

    result = inspect_hosts_file("registry.example.org")

    assert result["overridden"] is True
    assert result["entries"] == [
        {
            "address": "198.18.0.42",
            "classification": "fake-ip (198.18.0.0/15)",
            "aliases": ["registry.example.org"],
            "line": 2,
        }
    ]
    assert "internal.example.org" not in str(result)


def test_inspect_hosts_file_reports_no_override(monkeypatch, tmp_path) -> None:
    hosts = tmp_path / "hosts"
    hosts.write_text("127.0.0.1 localhost\n", encoding="utf-8")
    monkeypatch.setattr("minicpm_network_doctor.tools._hosts_file_path", lambda: hosts)

    result = inspect_hosts_file("example.com")

    assert result["ok"] is True
    assert result["overridden"] is False
    assert result["entries"] == []


def test_http_falls_back_to_ranged_get_when_head_is_rejected(monkeypatch) -> None:
    response_headers = email.message.Message()
    response_headers["Content-Type"] = "text/plain"
    head_error = urllib.error.HTTPError(
        "https://example.com/",
        405,
        "Method Not Allowed",
        response_headers,
        io.BytesIO(b""),
    )

    class Response:
        status = 206
        headers = response_headers

        def geturl(self):
            return "https://example.com/final"

        def close(self):
            return None

    class Opener:
        def __init__(self) -> None:
            self.requests = []

        def open(self, request, timeout):  # noqa: ARG002
            self.requests.append(request)
            if len(self.requests) == 1:
                raise head_error
            return Response()

    opener = Opener()
    monkeypatch.setattr(
        "minicpm_network_doctor.tools.urllib.request.build_opener", lambda *args: opener
    )

    result = run_http_test("https://example.com/")

    assert result["ok"] is True
    assert result["method"] == "GET"
    assert result["status"] == 206
    assert result["head_fallback_reason"] == "HEAD returned HTTP 405"
    assert opener.requests[1].get_header("Range") == "bytes=0-0"


def test_resolve_dns_deduplicates_and_explains_non_public_ranges(monkeypatch) -> None:
    records = [
        (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("100.64.0.1", 443)),
        (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("100.64.0.1", 443)),
        (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("10.0.0.1", 443)),
        (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("192.0.2.1", 443)),
        (socket.AF_INET6, socket.SOCK_STREAM, 0, "", ("2001:db8::1", 443, 0, 0)),
    ]
    monkeypatch.setattr(
        "minicpm_network_doctor.tools.socket.getaddrinfo",
        lambda *args, **kwargs: records,
    )

    result = resolve_dns("example.com")

    assert len(result["addresses"]) == 4
    observations = " ".join(result["observations"])
    assert "overlay" in observations
    assert "split-horizon" in observations
    assert "documentation/test" in observations


def test_tcp_reports_peer_and_clamped_timeout(monkeypatch) -> None:
    captured = {}

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def getpeername(self):
            return ("93.184.216.34", 443)

    def connect(address, timeout):
        captured["address"] = address
        captured["timeout"] = timeout
        return Connection()

    monkeypatch.setattr("minicpm_network_doctor.tools.socket.create_connection", connect)

    result = run_tcp_test("example.com", 443, timeout=99)

    assert captured == {"address": ("example.com", 443), "timeout": 10.0}
    assert result["peer_address"] == "93.184.216.34"


def test_http_reports_non_fallback_http_error(monkeypatch) -> None:
    response_headers = email.message.Message()
    response_headers["Server"] = "test"
    error = urllib.error.HTTPError(
        "https://example.com/missing", 404, "Not Found", response_headers, io.BytesIO(b"")
    )

    class Opener:
        def open(self, request, timeout):  # noqa: ARG002
            raise error

    monkeypatch.setattr(
        "minicpm_network_doctor.tools.urllib.request.build_opener", lambda *args: Opener()
    )

    result = run_http_test("https://example.com/missing", use_environment_proxy=False)

    assert result["ok"] is True
    assert result["status"] == 404
    assert result["method"] == "HEAD"
    assert result["used_environment_proxy"] is False


def test_inspect_tls_returns_bounded_certificate_details(monkeypatch) -> None:
    certificate = {
        "subject": ((("commonName", "example.com"),),),
        "issuer": ((("organizationName", "Test CA"),),),
        "subjectAltName": tuple(("DNS", f"host-{index}.example.com") for index in range(25)),
        "notAfter": "Jan  1 00:00:00 2030 GMT",
    }

    class Raw:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

    class Wrapped(Raw):
        def getpeercert(self):
            return certificate

        def version(self):
            return "TLSv1.3"

        def cipher(self):
            return ("TLS_AES_256_GCM_SHA384", "TLSv1.3", 256)

        def selected_alpn_protocol(self):
            return "h2"

    class Context:
        def set_alpn_protocols(self, protocols):
            assert protocols == ["h2", "http/1.1"]

        def wrap_socket(self, raw, server_hostname):  # noqa: ARG002
            assert server_hostname == "example.com"
            return Wrapped()

    monkeypatch.setattr(
        "minicpm_network_doctor.tools.socket.create_connection", lambda *args, **kwargs: Raw()
    )
    monkeypatch.setattr(
        "minicpm_network_doctor.tools.ssl.create_default_context", lambda: Context()
    )

    result = inspect_tls("example.com")

    assert result["protocol"] == "TLSv1.3"
    assert result["alpn_protocol"] == "h2"
    assert result["subject"] == "commonName=example.com"
    assert result["issuer"] == "organizationName=Test CA"
    assert len(result["subject_alt_names"]) == 20
    assert result["subject_alt_names_truncated"] is True
    assert result["days_remaining"] is not None


def test_system_context_includes_redacted_proxy(monkeypatch) -> None:
    monkeypatch.setattr("minicpm_network_doctor.tools.platform.system", lambda: "TestOS")
    monkeypatch.setattr("minicpm_network_doctor.tools.platform.release", lambda: "1.0")
    monkeypatch.setattr("minicpm_network_doctor.tools.platform.machine", lambda: "test64")
    monkeypatch.setenv("HTTP_PROXY", "http://user:pass@proxy.example:8080")

    result = system_network_context()

    assert result["operating_system"] == "TestOS"
    assert result["machine"] == "test64"
    assert result["proxy_environment"]["proxy_variables"]["HTTP_PROXY"] == (
        "http://***@proxy.example:8080"
    )
    assert "pass" not in str(result)


def test_hosts_file_size_limit_becomes_safe_tool_error(monkeypatch, tmp_path) -> None:
    hosts = tmp_path / "hosts"
    hosts.write_text("x" * 256_001, encoding="utf-8")
    monkeypatch.setattr("minicpm_network_doctor.tools._hosts_file_path", lambda: hosts)

    result = execute_tool("inspect_hosts_file", {"host": "example.com"})

    assert result["ok"] is False
    assert result["error_type"] == "ValueError"
    assert "unexpectedly large" in result["error"]


# --- Issue #1 follow-ups: fake-IP TCP semantics, deterministic caveats, DoH comparison ---


def _system_records(addresses):
    return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", (address, 443)) for address in addresses]


class _DohResponse:
    def __init__(self, payload: dict) -> None:
        self._body = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def read(self, limit):
        return self._body[:limit]


def _fake_doh(monkeypatch, payloads, calls=None):
    """Serve a queue of DoH JSON payloads and record every requested query."""

    def urlopen(request, timeout):  # noqa: ARG001
        if calls is not None:
            calls.append(request.full_url)
        return _DohResponse(payloads.pop(0))

    monkeypatch.setattr("minicpm_network_doctor.tools.urllib.request.urlopen", urlopen)


def test_resolver_validation_only_accepts_system_and_fixed_doh_endpoints() -> None:
    assert _validate_resolver("system") == "system"
    assert _validate_resolver(" DOH:Cloudflare ") == "doh:cloudflare"
    for value in ("doh:opendns", "doh:quad9", "udp:1.1.1.1", "", None):
        with pytest.raises(ValueError):
            _validate_resolver(value)


def test_every_advertised_resolver_is_queryable_over_http_1_1_json() -> None:
    """The DoH client can only send an HTTP/1.1 GET expecting a JSON body.

    Quad9 is the reason this test exists: its endpoint accepts RFC 8484 wire format over
    HTTP/2 only, so advertising it meant offering a resolver that always failed
    (see docs/evidence/2026-12-14-doh-quad9-http2.md).
    """

    for endpoint in _DOH_RESOLVERS.values():
        parts = urllib.parse.urlsplit(endpoint)
        assert parts.scheme == "https", endpoint
        assert parts.hostname and parts.port in {None, 443}, endpoint
        # Quad9 serves this JSON API only on :5053; an endpoint that needs another port is
        # unreachable on networks that allow 443 alone.
        assert parts.hostname != "dns.quad9.net", endpoint


def test_resolve_dns_rejects_unknown_resolver_without_network_access() -> None:
    result = execute_tool("resolve_dns", {"host": "example.com", "resolver": "doh:opendns"})

    assert result["ok"] is False
    assert result["error_type"] == "ValueError"


def test_resolve_dns_doh_returns_both_resolution_paths(monkeypatch) -> None:
    monkeypatch.setattr(
        "minicpm_network_doctor.tools.socket.getaddrinfo",
        lambda *args, **kwargs: _system_records(["198.18.0.190"]),
    )
    _fake_doh(
        monkeypatch,
        [
            {
                "Status": 0,
                "Answer": [{"name": "registry.npmjs.org.", "type": 1, "data": "104.16.1.1"}],
            },
            {"Status": 0, "Answer": []},
        ],
    )

    result = resolve_dns("registry.npmjs.org", resolver="doh:cloudflare")

    assert result["resolver"] == "doh:cloudflare"
    assert [item["address"] for item in result["addresses"]] == ["104.16.1.1"]
    assert result["addresses"][0]["classification"] == "public"
    assert [item["address"] for item in result["system_addresses"]] == ["198.18.0.190"]
    assert result["system_resolver_error"] is None
    observation = " ".join(result["observations"])
    assert "paths disagree" in observation
    assert "not the public DNS answer" in observation


def test_resolve_dns_doh_follows_cname_owner_names(monkeypatch) -> None:
    monkeypatch.setattr(
        "minicpm_network_doctor.tools.socket.getaddrinfo",
        lambda *args, **kwargs: _system_records(["93.184.216.34"]),
    )
    _fake_doh(
        monkeypatch,
        [
            {
                "Status": 0,
                "Answer": [
                    {"name": "registry.npmjs.org.", "type": 5, "data": "cdn.example.net."},
                    {"name": "cdn.example.net.", "type": 1, "data": "203.0.113.9"},
                    {"name": "unrelated.example.", "type": 1, "data": "198.51.100.7"},
                ],
            },
            {"Status": 0, "Answer": []},
        ],
    )

    result = resolve_dns("registry.npmjs.org", resolver="doh:google")

    assert [item["address"] for item in result["addresses"]] == ["203.0.113.9"]


def test_resolve_dns_doh_reports_agreement_when_paths_match(monkeypatch) -> None:
    monkeypatch.setattr(
        "minicpm_network_doctor.tools.socket.getaddrinfo",
        lambda *args, **kwargs: _system_records(["104.16.1.1"]),
    )
    _fake_doh(
        monkeypatch,
        [
            {"Status": 0, "Answer": [{"name": "example.com.", "type": 1, "data": "104.16.1.1"}]},
            {"Status": 0, "Answer": []},
        ],
    )

    result = resolve_dns("example.com", resolver="doh:google")

    observation = " ".join(result["observations"])
    assert "agree on the classification" in observation
    assert "paths disagree" not in observation


def test_resolve_dns_doh_survives_a_failing_system_resolver(monkeypatch) -> None:
    def failing_getaddrinfo(*args, **kwargs):
        raise OSError("temporary failure in name resolution")

    monkeypatch.setattr("minicpm_network_doctor.tools.socket.getaddrinfo", failing_getaddrinfo)
    _fake_doh(
        monkeypatch,
        [
            {"Status": 0, "Answer": [{"name": "example.com.", "type": 1, "data": "93.184.216.34"}]},
            {"Status": 0, "Answer": []},
        ],
    )

    result = resolve_dns("example.com", resolver="doh:cloudflare")

    assert result["ok"] is True
    assert result["system_addresses"] == []
    assert "temporary failure in name resolution" in result["system_resolver_error"]
    assert "system resolver failed" in " ".join(result["observations"])


def test_resolve_dns_still_fails_when_the_system_resolver_fails() -> None:
    def failing_getaddrinfo(*args, **kwargs):
        raise OSError("temporary failure in name resolution")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("minicpm_network_doctor.tools.socket.getaddrinfo", failing_getaddrinfo)
        result = execute_tool("resolve_dns", {"host": "example.com"})

    assert result["ok"] is False
    assert result["error_type"] == "OSError"


@pytest.mark.parametrize(
    "payload,expected_error",
    [
        ({"Status": 2, "Answer": []}, "status 2"),
        ({"Status": 0, "Answer": "not-a-list"}, "unexpected Answer section"),
        (
            {
                "Status": 0,
                "Answer": [{"name": "other.example.", "type": 1, "data": "93.184.216.34"}],
            },
            None,
        ),
        ({"Status": 0, "Answer": [{"name": "example.com.", "type": 1, "data": "not-an-ip"}]}, None),
    ],
)
def test_resolve_dns_doh_ignores_or_rejects_untrustworthy_answers(
    monkeypatch, payload, expected_error
) -> None:
    monkeypatch.setattr(
        "minicpm_network_doctor.tools.socket.getaddrinfo",
        lambda *args, **kwargs: _system_records(["93.184.216.34"]),
    )
    _fake_doh(monkeypatch, [payload, {"Status": 0, "Answer": []}])

    result = execute_tool("resolve_dns", {"host": "example.com", "resolver": "doh:cloudflare"})

    assert result["ok"] is False
    if expected_error is None:
        # An answer about another name, or unparsable data, is dropped rather than reported.
        assert result["addresses"] == []
    else:
        assert expected_error in result["error"]


def test_resolve_dns_doh_transport_failures_become_tool_errors(monkeypatch) -> None:
    monkeypatch.setattr(
        "minicpm_network_doctor.tools.socket.getaddrinfo",
        lambda *args, **kwargs: _system_records(["93.184.216.34"]),
    )

    def failing_urlopen(request, timeout):  # noqa: ARG001
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr("minicpm_network_doctor.tools.urllib.request.urlopen", failing_urlopen)

    result = execute_tool("resolve_dns", {"host": "example.com", "resolver": "doh:google"})

    assert result["ok"] is False
    assert "DNS-over-HTTPS request failed" in result["error"]


def test_fake_ip_observation_warns_that_tcp_says_nothing_about_upstream(monkeypatch) -> None:
    monkeypatch.setattr(
        "minicpm_network_doctor.tools.socket.getaddrinfo",
        lambda *args, **kwargs: _system_records(["198.18.0.190"]),
    )

    observation = " ".join(resolve_dns("registry.npmjs.org")["observations"])

    assert FAKE_IP_TCP_NOTE in observation
    assert "does not establish a connectivity failure" in observation


def test_cg_nat_observation_avoids_causal_wording(monkeypatch) -> None:
    monkeypatch.setattr(
        "minicpm_network_doctor.tools.socket.getaddrinfo",
        lambda *args, **kwargs: _system_records(["100.64.0.1"]),
    )

    observation = " ".join(resolve_dns("vpn.example")["observations"])
    lowered = observation.lower()

    assert "overlay" in observation
    assert "assigned by an overlay" in observation
    for banned in ("inject", "hijack", "blackhol", "may be intercepting"):
        assert banned not in lowered


def test_tcp_flags_fake_ip_peer_and_reports_classification(monkeypatch) -> None:
    captured = {}

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def getpeername(self):
            return ("198.18.0.190", 443)

    def connect(address, timeout):
        captured["address"] = address
        captured["timeout"] = timeout
        return Connection()

    monkeypatch.setattr("minicpm_network_doctor.tools.socket.create_connection", connect)

    result = run_tcp_test("registry.npmjs.org", 443)

    assert captured["address"] == ("registry.npmjs.org", 443)
    assert result["peer_classification"].startswith("fake-ip")
    assert result["observations"] == [FAKE_IP_TCP_NOTE]
    assert result["connect_address"] == "registry.npmjs.org"
    assert result["address"] is None


def test_tcp_with_explicit_address_connects_to_that_address(monkeypatch) -> None:
    captured = {}

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def getpeername(self):
            return ("104.16.1.1", 443)

    def connect(address, timeout):
        captured["address"] = address
        return Connection()

    monkeypatch.setattr("minicpm_network_doctor.tools.socket.create_connection", connect)

    result = run_tcp_test("registry.npmjs.org", 443, address="104.16.1.1")

    assert captured["address"] == ("104.16.1.1", 443)
    assert result["host"] == "registry.npmjs.org"
    assert result["address"] == "104.16.1.1"
    assert result["connect_address"] == "104.16.1.1"
    assert result["peer_classification"] == "public"
    assert result["observations"] == []


@pytest.mark.parametrize("address", ["other.example", "", "registry.npmjs.org/path", "not-an-ip"])
def test_explicit_address_must_be_an_ip_literal(address) -> None:
    result = execute_tool("test_tcp", {"host": "example.com", "port": 443, "address": address})

    assert result["ok"] is False
    assert result["error_type"] == "ValueError"


def test_inspect_tls_with_explicit_address_keeps_the_reported_host_sni(monkeypatch) -> None:
    certificate = {
        "subject": ((("commonName", "example.com"),),),
        "issuer": ((("organizationName", "Test CA"),),),
        "subjectAltName": (("DNS", "example.com"),),
        "notAfter": "Jan  1 00:00:00 2030 GMT",
    }
    captured = {}

    class Raw:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

    class Wrapped(Raw):
        def getpeercert(self):
            return certificate

        def version(self):
            return "TLSv1.3"

        def cipher(self):
            return ("TLS_AES_256_GCM_SHA384", "TLSv1.3", 256)

        def selected_alpn_protocol(self):
            return "h2"

    class Context:
        def set_alpn_protocols(self, protocols):
            return None

        def wrap_socket(self, raw, server_hostname):
            captured["server_hostname"] = server_hostname
            return Wrapped()

    def connect(address, timeout):
        captured["address"] = address
        return Raw()

    monkeypatch.setattr("minicpm_network_doctor.tools.socket.create_connection", connect)
    monkeypatch.setattr(
        "minicpm_network_doctor.tools.ssl.create_default_context", lambda: Context()
    )

    result = inspect_tls("example.com", address="93.184.216.34")

    assert captured["address"] == ("93.184.216.34", 443)
    assert captured["server_hostname"] == "example.com"
    assert result["connect_address"] == "93.184.216.34"
    assert result["subject_alt_names"] == ["example.com"]


def _slow_doh(monkeypatch, delays: dict[str, float], answers: dict[str, list[str]] | None = None):
    """Replace the network lookup with a per-record-type sleep, and record the order."""

    answers = answers or {"A": ["104.16.1.1"], "AAAA": []}
    started: list[str] = []

    def fake_lookup(host, record_type, endpoint, timeout):  # noqa: ARG001
        started.append(record_type)
        time.sleep(delays.get(record_type, 0.0))
        return list(answers.get(record_type, []))

    monkeypatch.setattr("minicpm_network_doctor.tools._doh_lookup", fake_lookup)
    monkeypatch.setattr(
        "minicpm_network_doctor.tools.socket.getaddrinfo",
        lambda *args, **kwargs: _system_records(["198.18.0.7"]),
    )
    return started


def test_doh_queries_run_in_parallel(monkeypatch) -> None:
    """A then AAAA doubled the worst case: the two answers are independent."""

    _slow_doh(monkeypatch, {"A": 0.2, "AAAA": 0.2})

    started = time.monotonic()
    result = resolve_dns("example.com", resolver="doh:cloudflare")
    elapsed = time.monotonic() - started

    assert [item["address"] for item in result["addresses"]] == ["104.16.1.1"]
    assert elapsed < 0.35, f"lookups took {elapsed:.2f}s, which means they ran sequentially"


def test_doh_phase_is_bounded_by_a_wall_clock_budget(monkeypatch) -> None:
    """urlopen(timeout=) does not cover name resolution, so the budget is enforced here."""

    _slow_doh(monkeypatch, {"A": 1.0, "AAAA": 1.0})
    monkeypatch.setattr("minicpm_network_doctor.tools._DOH_BUDGET_SECONDS", 0.1)

    started = time.monotonic()
    with pytest.raises(ValueError, match="exceeded its 0.1s budget"):
        resolve_dns("example.com", resolver="doh:google")
    elapsed = time.monotonic() - started

    assert elapsed < 0.6, f"the budget did not bound the call ({elapsed:.2f}s)"


def test_doh_budget_failure_surfaces_as_a_tool_error(monkeypatch) -> None:
    _slow_doh(monkeypatch, {"A": 1.0, "AAAA": 1.0})
    monkeypatch.setattr("minicpm_network_doctor.tools._DOH_BUDGET_SECONDS", 0.1)

    result = execute_tool("resolve_dns", {"host": "example.com", "resolver": "doh:cloudflare"})

    assert result["ok"] is False
    assert result["error_type"] == "ValueError"
    assert "budget" in result["error"]


def _http_opener_that_raises(monkeypatch, error: Exception) -> None:
    class Opener:
        def open(self, request, timeout):  # noqa: ARG002
            raise error

    monkeypatch.setattr(
        "minicpm_network_doctor.tools.urllib.request.build_opener", lambda *args: Opener()
    )


def test_local_trust_store_failure_is_classified_not_blamed_on_the_site(monkeypatch) -> None:
    """A missing CA bundle is a property of this machine, not of the destination."""

    _http_opener_that_raises(
        monkeypatch,
        ssl.SSLError(
            "certificate verify failed: unable to get local issuer certificate (_ssl.c:1032)"
        ),
    )

    result = execute_tool("test_http", {"url": "https://example.com"})

    assert result["ok"] is False
    assert result["error_classification"] == "local_trust_store"
    note = " ".join(result["observations"])
    assert "SSL_CERT_FILE" in note
    assert "not" in note and "certificate is wrong" in note


def test_urlerror_wrapped_trust_store_failure_is_also_classified(monkeypatch) -> None:
    """urllib wraps the SSL error, so the message - not the exception type - decides."""

    _http_opener_that_raises(
        monkeypatch,
        urllib.error.URLError(
            "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: unable to get local "
            "issuer certificate (_ssl.c:1032)"
        ),
    )

    result = execute_tool("test_http", {"url": "https://example.com"})

    assert result["error_classification"] == "local_trust_store"


def test_other_tls_failures_are_not_classified_as_a_trust_store_problem(monkeypatch) -> None:
    _http_opener_that_raises(monkeypatch, ssl.SSLError("certificate has expired"))

    result = execute_tool("test_http", {"url": "https://example.com"})

    assert result["ok"] is False
    assert "error_classification" not in result
    assert "observations" not in result
