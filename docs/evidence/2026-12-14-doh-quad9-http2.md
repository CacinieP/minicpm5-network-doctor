# `doh:quad9` cannot work with an HTTP/1.1 JSON client — 2026-12-14

Deterministic-tool record: no model server was involved. It exists because `doh:quad9` was advertised
in `tools.py`, the `resolve_dns` schema, the system prompt and both READMEs, and every one of those
promises was impossible to keep with this client.

**In plain words:** Quad9's endpoint on port 443 speaks DNS-over-HTTPS in the binary RFC 8484 format
and only over HTTP/2. The client here can send a plain HTTP/1.1 GET and can only read a JSON body, so
it was asking for something Quad9 does not offer. Quad9 does run the JSON API, but on port 5053.

## Environment

- Timestamp: `2026-12-14T02:08:06Z` (all checks run within ~20 minutes of it)
- Host platform: macOS 27.2.1, arm64 (Mac mini, Apple Silicon)
- Python: `3.14.6` in the project venv
- Source state: `main` at `7fb4c81`, package version `0.5.1`
- Network: desktop proxy client (FlClash, TUN + fake-IP), no VPN split. Egress was measurably poor
  during this window (see the timing row below), so **no conclusion in this record depends on
  latency** — only on status codes and response bodies.
- Model server: none running for these checks (`doh:quad9` is a deterministic tool path)

## Observations

| Check | Outcome | What it can and cannot prove |
|---|---|---|
| `_doh_lookup("example.com", "A", "https://dns.quad9.net/dns-query", 8.0)` (what the package sends: HTTP/1.1 GET, `Accept: application/dns-json`) | `ValueError: DNS-over-HTTPS resolver replied HTTP 505` | The endpoint refuses this request shape. Proves the option fails; not that Quad9 is broken for everyone. |
| Same URL with `curl` over HTTP/2, `accept: application/dns-json` | `HTTP/2 400`, body `DoH unable to decode BASE64-URL` | Quad9 on 443 does not serve the JSON API at all: it parses the query string as a base64url wire payload. |
| RFC 8484 wire format (POST, `content-type: application/dns-message`) over HTTP/1.1 via `urllib` | `HTTPError 505`, body `This server implements RFC 8484 - DNS Queries over HTTPS ...` | The refusal is about the HTTP version, not only the media type. An `urllib` client cannot reach this endpoint in any encoding. |
| `https://dns.quad9.net:5053/dns-query?name=example.com&type=A` (Quad9's JSON API) | `curl` code `000` (connection failed) | That port is not reachable from this network, so repointing at it could not be verified here. It is also not 443, which matters on networks that only allow 443. |
| `https://dns.google/resolve` (JSON, HTTP/1.1, the same request shape) | `200`, `{"Status":0,...}` with 12 A records | The client shape itself is fine; the defect is specific to Quad9. |
| `https://cloudflare-dns.com/dns-query` (JSON, HTTP/1.1) | `200` when reachable; one attempt failed with `handshake operation timed out` in ~9 s | Endpoint is compatible; this lookup was flaky on this network at the time, which is recorded rather than smoothed over. |
| Timing note | individual DoH requests took 9-35 s in this window | Not a property of the resolver or the client: the same box saw 8-16 s TCP connects to 443. No timing claim is made in this record. |

Because `urllib.urlopen(timeout=...)` does not bound name resolution, a slow resolver lookup can also
exceed the documented 8 s budget. That was observed here, is independent of the Quad9 defect, and is
**not** addressed by this change.

## Follow-up probes (same day, 03:2x UTC, package 0.6.4)

The removal left one open question: could Quad9 come back, either through its JSON API on port 5053 or
through an HTTP/2 client that speaks RFC 8484 wire format on 443? Both were measured rather than assumed.

| Check | Outcome | What it proves |
|---|---|---|
| `curl` JSON GET to `https://dns.quad9.net:5053/dns-query?name=example.com&type=A`, bypassing the proxy | `000` (connection failed) in 8.5 s and 7.9 s | Port 5053 is not usable from this network at all, so it cannot be the default path. |
| Same URL through the local proxy (`--proxy http://127.0.0.1:7890`) | `000` in 13.4 s and 12.0 s | The proxy refuses/does not complete it either; two independent paths, four attempts, no success. |
| RFC 8484 wire format over **HTTP/2**: `curl --http2 -H 'content-type: application/dns-message' --data-binary @query.bin https://dns.quad9.net/dns-query` | `200`, 61 bytes, 3.96 s, body is a valid DNS response (`1234 8180 …` answer `172.66.147.243`) | Quad9 on 443 *can* work — but only with an HTTP/2 client sending wire format. |

**Decision:** Quad9 is not re-added. Option "5053" is dead on this network and is not on 443, which
restrictive networks allow; option "HTTP/2 + wire format" is verified to work but costs a new dependency
(the client is `urllib`, HTTP/1.1 only) plus a hand-written DNS message parser, to gain a third public
resolver where `doh:cloudflare` and `doh:google` already cover the comparison. If someone does want it,
the recipe above is the verification to reproduce first — a JSON endpoint on 443 will not do.

## The DoH budget on a link where DoH is unreliable (same day, 213 / 0.6.4)

`_DOH_BUDGET_SECONDS` was set to 8 s when the phase was bounded (0.6.3), with the trade-off noted: on a
slow link the comparison fails at 8 s instead of eventually succeeding at 16-35 s. To check whether
raising the budget would recover those lookups, the constant was varied and `resolve_dns` re-run three
times per setting against `registry.npmjs.org`:

| Budget | `doh:google` (3 runs) | `doh:cloudflare` (3 runs) |
|---|---|---|
| 8 s | budget, budget, budget | budget, budget, **ok 0.5 s / 8 addrs** |
| 12 s | budget, budget, budget | budget, budget, **ok 3.9 s / 8 addrs** |
| 16 s | budget ×3 | budget ×3 |
| 25 s | budget ×3 | budget ×3 |

**What this shows:** on this link DoH either answers within ~4 s or never answers — raising the budget
from 8 s to 25 s converted **zero** failures into successes while multiplying the worst-case wait by
three. The 8 s default therefore stays, and the honest framing in the README ("a longer cap would only
cost time") is the measured one, not a guess.

**What it does not show:** anything about a link where DoH is merely slow (e.g. 10 s consistently). There
the conclusion could differ, and `_DOH_BUDGET_SECONDS` is still a single constant to change. Two of the
26 attempts succeeded, so this is a small sample from a bad network, not a distribution.

## What this record does not establish

- Nothing about model behaviour, tool selection, or whether the model would have picked `doh:quad9`.
  No model turn was exercised.
- Nothing about Quad9's DoH service in general: only that its port-443 endpoint is incompatible with
  an HTTP/1.1 JSON client. An HTTP/2 client sending RFC 8484 wire format is expected to work, but
  that was not tested.
- Nothing about other networks. Port 5053 may be reachable elsewhere; it is simply not usable as the
  only path for a tool that must work behind restrictive egress.
- No claim about the reliability of `doh:cloudflare` or `doh:google`: one successful call each, on a
  network whose egress was demonstrably unstable.
