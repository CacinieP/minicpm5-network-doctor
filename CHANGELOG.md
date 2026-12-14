# Changelog

All notable changes are documented here. The project follows semantic versioning.

## 0.6.6 — 2026-12-14

### Fixed

- **A failure reported `model_turns: 0` even after real work.** Since 0.6.2 every `--json` payload has
  the same keys, but on `status: "error"` the turn count was hard-coded to zero, so a run that failed on
  its third turn looked identical to one that never reached the model. `NetworkDoctorError` now carries
  `model_turns`, set at each raise site inside the loop, and the CLI copies it into the payload. `0` now
  means exactly what it says: the run failed before the first turn (bad prompt, unreachable server,
  rejected flags).

## 0.6.5 — 2026-12-14

### Fixed

- **`Recommended action:` could name an internal tool too.** 0.6.1 taught the runtime to repair a
  `Verification:` section that named `test_http`/`inspect_proxy_environment`, but left the other
  actionable section alone. Observed in the wild: `Recommended action: ... check whether they are using
  a proxy (inspect_proxy_environment)` — advice the user cannot carry out, and the kind of instruction
  that ends in "command not found". Both sections are now checked against the same tool list, with one
  shared repair budget and one warning per offending section
  (`verification_names_internal_tool`, `recommended_action_names_internal_tool`). `Evidence:` stays
  exempt: it reports what already ran.
- The repair message now names every offending section and states what each must become, instead of
  assuming only `Verification:` was wrong.
- `system_prompt.md` gains an explicit "actionability" rule listing the seven tool names and saying why
  `Evidence` is the only section allowed to mention them.

## 0.6.4 — 2026-12-14

### Added

- **A local trust-store failure is now labelled, not blamed on the site.** Installing with
  `uv tool` (python-build-standalone) on macOS surfaced an incomplete OpenSSL root set: every HTTPS
  tool call failed with `CERTIFICATE_VERIFY_FAILED: unable to get local issuer certificate`, which for a
  *network diagnostician* is the worst possible output — a fabricated certificate finding about a
  healthy site (issue #19). Tool results now carry `error_classification: local_trust_store` plus an
  observation pointing at `SSL_CERT_FILE` when the verify failure names a missing issuer, so both the
  model and the user can tell "your machine cannot see the CA" from "the site's certificate is wrong".
  The detection is message-based, because `urllib` wraps the `ssl` error inside `URLError`.
- The system prompt explains that classification, so the model does not turn it into a certificate
  diagnosis.
- `README.md` / `README_CN.md`: a troubleshooting entry with the one-line check
  (`ssl.get_default_verify_paths()`) and the two fixes (a complete `SSL_CERT_FILE`, or a Homebrew
  Python for the install).

### Note

- Expired, hostname-mismatched and self-signed failures are deliberately **not** classified this way;
  only "cannot see a signing CA" is, and a test pins that distinction.

## 0.6.3 — 2026-12-14

### Fixed

- **The DoH "timeout" was not a bound.** `resolve_dns` passed `timeout=8` to `urlopen`, which only
  bounds socket operations after the connection is attempted — name resolution is not covered. On a
  proxy-managed stack, an 8 s lookup was measured at **16.4 s** (one record type) and **35.3 s** (the
  whole call), and the failure then looked like a network problem rather than a slow local resolver
  (issue #15). The whole phase, including resolving the resolver's own hostname, is now bounded by an
  8 s wall-clock budget enforced from the calling thread; over budget raises
  `DNS-over-HTTPS lookup for <host> exceeded its 8s budget`.
- **A and AAAA ran sequentially** for no reason — the two answers are independent — which doubled the
  worst case. They are now issued in parallel.
- A lookup that raised left its sibling thread running with the network call still in flight; the
  executor now waits for lookups that already finished (even by raising) and only abandons a thread
  that is stuck, which is the case the budget exists for. Caught by a socket leak in the test suite:
  the abandoned thread reached the real `socket.getaddrinfo` after the test had patched it out.

### Known trade-off

- On a genuinely slow egress (this machine measured 8-16 s TCP connects at the time), the comparison
  now fails fast at 8 s instead of eventually succeeding at 16-35 s. That is deliberate: a diagnostic
  step that can block for half a minute is worse than an honest "comparison unavailable", and the
  system prompt already tells the model to say causality is unconfirmed in that case. `_DOH_BUDGET_SECONDS`
  is a single module constant if the value needs raising.

## 0.6.2 — 2026-12-14

### Fixed

- **`--json` had two different shapes.** A successful diagnosis emitted `schema_version`, `status`,
  `text`, `model_turns`, `targets`, `warnings` and `tool_events`; every failure emitted only
  `schema_version`, `status` and `error` (`cli.py:_emit_error`). A consumer following the documented
  pattern — read `status`, then `targets` and `tool_events` — raised `KeyError: 'targets'` on any
  error, which is exactly when it should be handling a result cleanly (issue #13). The failure payload
  is now built from the same `DiagnosisResult.as_dict()` as a diagnosis, so the key set cannot drift
  again: `text` is empty, `model_turns` is `0`, the collections are empty, and `error` is added.
- A test now asserts the two payloads differ by exactly one key (`error`) and that the documented reads
  work on both, so the shapes cannot diverge silently.

## 0.6.1 — 2026-12-14

### Fixed

- **`Verification:` could name an internal tool instead of a command the user can run.** The system
  prompt asks for one shell command, and the runtime treated the section as satisfied as soon as the
  literal string `Verification:` appeared. A 2B model therefore shipped answers like
  `Verification: 运行 test_http https://example.com` — a tool only the agent can execute, so following
  the advice produced `command not found` (issue #18, reproduced on both llama-server and ollama).
  The runtime now reads that section only (naming tools inside `Evidence` stays fine, since it
  describes what ran), and:
  - asks for **one** rewrite, keeping the evidence, when the section names any of the seven runtime
    tools as a whole word — one extra turn, only when the turn budget allows it;
  - otherwise returns the answer with `verification_names_internal_tool`, so `--json` consumers and
    the human reader both learn that the last section is not runnable.

### Evidence

- `tests/test_agent.py` covers the repair, the single-attempt limit, the "no turn left" path, whole-word
  matching (`test_httpd`, `test-http`, `minicpm-network-doctor` do not fire), and that tool names in
  `Evidence` do not trigger a rewrite.

## 0.6.0 — 2026-12-14

### Added

- **`scripts/minicpm-server.command`** — the start/stop wrapper the README has been referring to.
  `start` backgrounds the reference `llama-server` invocation, refuses to start while something
  already answers on the port, and waits on `/health` (llama-server answers 503 while loading) with
  the log tail on timeout. `stop` signals only the PID recorded in its own pid file and only while
  that PID still looks like the `llama-server` it started, then escalates to `SIGKILL` after
  `MINICPM_STOP_TIMEOUT` seconds (default 30). `status`, `log`, `restart` and a menu (double-click)
  round it out. Port, host, alias, model file, binary, context and log path come from environment
  variables, and the defaults match the README's reference configuration and the CLI's default
  endpoint, so `start` leaves `minicpm-network-doctor --check-server` green with no extra flags. It
  installs no login item and never runs `sudo` — keeping a 2B model resident after a reboot stays the
  operator's decision.
- `tests/test_server_script.py` — offline checks for the wrapper: argument handling, a missing
  binary or model file failing before anything is spawned, a stale pid file never being signalled,
  an unmanaged listener being reported rather than killed or double-loaded, a start timeout that
  reports the log instead of hanging, and `SIGTERM` escalation to `SIGKILL` for a server that ignores
  the signal.
- The macOS/Linux setup in both READMEs now points at the wrapper with its environment variables
  instead of describing a `.command` file that did not exist.

### Changed

- The bundled skill tells an agent to use the wrapper to start and stop the model server rather than
  assembling a `llama-server` command line by hand.

### Fixed

- The sdist shipped `tests/` but not `scripts/`, so a source install would have carried a test for a
  file it did not contain — and the README's new setup step would have pointed at nothing. A
  `MANIFEST.in` now ships `scripts/`, `skills/` and `docs/`, i.e. everything the README links to or
  tells you to run.

## 0.5.2 — 2026-12-14

### Fixed

- **`doh:quad9` could never succeed.** `resolve_dns(..., resolver="doh:quad9")` failed every time
  with `DNS-over-HTTPS resolver replied HTTP 505`. Quad9's port-443 endpoint serves RFC 8484 wire
  format over HTTP/2 only: it rejects the `application/dns-json` media type and rejects HTTP/1.1,
  which is all this client can send. The option is **removed** instead of left advertised —
  `resolver="doh:cloudflare"` or `"doh:google"` is unchanged and still returns the public answer
  next to the system answer. Because the option never worked, this is shipped as a patch fix, but a
  caller that passed `doh:quad9` now gets a `ValueError` naming the supported resolvers instead of a
  failed lookup — bump to 0.6.0 at release time if you would rather signal it as a breaking change.
- A regression test now asserts that every advertised resolver stays queryable with a plain
  HTTP/1.1 GET expecting a JSON body, so a wire-format-only or HTTP/2-only endpoint cannot silently
  return to the table.

### Evidence

- `docs/evidence/2026-12-14-doh-quad9-http2.md` — the measured status codes and bodies behind the
  removal, plus what the measurements do not establish. Issue #12 tracks the alternative fixes
  (repoint at Quad9's port-5053 JSON API, or move the transport to HTTP/2).

## 0.5.1 — 2026-09-18

### Fixed

- **Non-thinking mode did not converge.** The model called tools on every turn (up to
  `max_steps=6`) without producing a final text answer. After 3 turns with evidence, a
  synthesis nudge message is now injected instructing the model to stop calling tools
  and write the diagnosis in the required four-section format. Verified against
  llama-server + MiniCPM5-2B Q4_K_M: converges in 4 turns (29.7s) with `status=complete`.
- **Thinking mode timeout discarded all evidence.** A slow turn exceeding the 600s
  timeout raised `NetworkDoctorError` as a fatal error, losing every tool result gathered
  in prior turns. Timeout errors are now caught when evidence exists, returning a partial
  diagnosis with `model_request_timed_out` warning and exit code 0.

### Evidence

- **Closed #4: Real-model tool-call evidence.** `docs/evidence/2026-09-17-llama-cpp-2b.md` now
  satisfies the acceptance criteria: non-thinking mode shows 4 tool calls with complete convergence;
  thinking mode shows 4 tool calls with subsequent truncation documented as a token-budget limitation
  (not a missing-tool-call issue). The record follows `docs/evidence/README.md` checklist with
  environment, exact commands, backend settings, and per-turn outcomes. `--max-tokens` is exposed
  as the user-controlled knob for thinking-mode budget.

## 0.5.0 — 2026-09-17

Closes the remaining review items of issue #1: what a successful TCP connection to a fake-IP
address does and does not prove, and a way to actually run the controlled comparison the prompt
already asks for.

### Added

- `resolve_dns` now accepts `resolver="doh:cloudflare"`, `"doh:google"`, or `"doh:quad9"`. In one
  call you get the public resolver's answer **next to** your system's answer for the same hostname,
  plus a plain sentence saying whether the two agree. If your local DNS is rewriting the
  destination, you can see it here. The resolver is queried over HTTPS because plain DNS to a
  public server is usually intercepted in TUN mode.
- `test_tcp` and `inspect_tls` now accept `address=<IP>`, so a connection or TLS handshake can be
  made to one specific IP. `inspect_tls` still checks the certificate against the hostname you
  reported, so it verifies the host, not just the address.
- An IP in `address` is not treated as a new target: the hostname still has to be the one you
  reported, and a hostname in `address` is refused. A comparison cannot become a scan of another
  host.

### Fixed

- `test_tcp` reports what it actually connected to (`peer_address`, `peer_classification`) and, when
  that peer is a fake-IP address, attaches the caveat itself: the local proxy accepted the
  connection, which says nothing about the real server. Previously this only lived in the prompt, so
  it could be missed.
- The prompt no longer calls a successful TCP connection evidence that "the mapped path is
  reachable", which was easy to read as "the target is reachable".
- The note about `100.64.0.0/10` addresses no longer says the address "is typically injected"; it now
  says it is typically assigned by an overlay such as Tailscale, or used as a proxy's address pool.

### Documentation

- New `docs/evidence/README.md`: what an evidence record must contain before it counts as evidence
  (version and commit, environment, whether the model was already loaded, the exact command line,
  and how long you waited before interrupting anything).
- The 2026-09-02 Ollama record now says which of those fields were never captured, so its
  "inconclusive" result is no longer quoted as if it could be reproduced.

### Verified

- On a real Clash/Mihomo TUN setup (`docs/evidence/2026-09-17-doh-comparison.md`): `example.com`
  resolved to `198.18.0.6` locally while the same call through Cloudflare returned real Cloudflare
  addresses; `test_tcp` accepted the fake IP in 6.5 ms with the caveat attached; connecting to the
  real IP took 8.1 ms; and the TLS check against that IP returned a valid certificate for
  `example.com`. One run per check, so nothing here is a stability or accuracy claim.
- Tests: 182 passed, 89.23% branch coverage, lint and format clean.

## 0.4.0 — 2026-09-17

### Changed

- Switch the reference backend from SGLang to `llama-server` (llama.cpp). `MINICPM_BASE_URL`
  now defaults to `http://127.0.0.1:8080/v1` and `MINICPM_MODEL` to `minicpm5-2b`, matching the
  verified launch configuration; `agent.py` no longer hardcodes the old `openbmb/MiniCPM5-1B` name.
- Move MiniCPM5 to the 2B weights. `Q4_K_M` on llama-server b10150 is now the verified reference
  quantization, replacing the previous "prefer F16" guidance.
- Raise the completion budget from 1024 to 2048, and to 8192 under `--thinking`.
- `--thinking` also raises the default request timeout from 180s to 600s, since a full-budget
  thinking turn routinely exceeds it.

### Added

- `--max-tokens` to set the completion budget directly (256-32768), overriding the
  thinking-dependent defaults. Thinking variance measured 1.1k-25.5k characters of chain-of-thought
  on the reference model, so no single fixed value is safe.
- A `model_response_truncated_by_budget` warning and a llama.cpp evidence record
  ([docs/evidence/2026-09-17-llama-cpp-2b.md](docs/evidence/2026-09-17-llama-cpp-2b.md)).

### Fixed

- A model turn cut off by `finish_reason=length` no longer aborts the diagnosis. llama.cpp reports
  the cut-off chain of thought in `reasoning_content`, leaving both `content` and `tool_calls`
  empty; the agent treated that as a fatal "neither text nor tool calls" error and discarded every
  tool result collected so far. It now reports `model_response_truncated_by_budget` and returns the
  structured partial diagnosis with the evidence intact. A truncated *first* turn still raises
  `StepLimitError`, because there is no evidence to preserve.

### Verified

- On llama-server b10150 with MiniCPM5-2B `Q4_K_M`: `tool_choice="required"`,
  `chat_template_kwargs.enable_thinking`, and `reasoning_effort` are all accepted (HTTP 200), so
  none of the compatibility fallbacks fire. `--check-server` reports model id `minicpm5-2b`.
- A non-thinking diagnosis of an npm registry timeout returned all four required sections with
  correct fake-IP classification.

### Known gaps

- `--thinking` truncated again at the 8192 default on a multi-turn run, so 2B thinking does not
  reliably converge. The evidence now survives as a partial diagnosis with
  `model_response_truncated_by_budget`, but no diagnosis is produced. `--max-tokens` is the knob;
  a larger fixed default would only lengthen every turn against the 600s timeout ceiling.
- One symptom per mode, one run each. No scenario suite and no repetitions, so no accuracy or
  run-to-run stability claim is made.

## 0.3.2 — 2026-09-06

### Fixed

- Keep domains embedded in URL credentials, paths, queries, and fragments outside the target
  allowlist; preserve the actual authority when extracting IPv6 URLs.
- Handle malformed model-list metadata without an uncaught exception during server preflight.
- Redact malformed proxy URLs without exposing credentials through parser errors.
- Share the versioned User-Agent between HTTP diagnostics and model-server preflight.

### Added

- Offline tests with DNS/socket guards and isolated proxy/model environment settings.
- CI for Python 3.10–3.14 on Ubuntu, with macOS and Windows coverage on Python 3.12.
- Wheel/sdist builds, strict package metadata validation, dependency advisory checks, and clean
  installs outside the checkout on Linux, macOS, and Windows.
- Version, changelog, prompt-resource, skill metadata, and release tag consistency checks.
- A required aggregate CI result, retained test reports, and release artifacts with SHA-256 sums.
- Commit-pinned GitHub Actions with monthly Dependabot updates.

### Validation scope

- Tests and installed-package smoke checks require no Ollama, model weights, or model server.
- These checks do not establish real-model diagnosis accuracy; the benchmark remains pending.
- Distribution remains GitHub Releases only. PyPI publication is still deferred.

## 0.3.1 — 2026-09-02

### Changed

- Treat fake-IP classification as evidence of a proxy-managed DNS path, not proof of DNS failure,
  traffic loss, or proxy causality.
- Require symptom-specific evidence and a controlled direct/bypass comparison before attributing
  a failure to the proxy.
- Rewrite the English and Chinese examples to preserve uncertainty when TCP succeeds.
- Identify HTTP and model-server requests as version 0.3.1.

### Added

- Regression tests that keep deterministic fake-IP observations and the system prompt non-causal.
- A versioned 20-scenario, five-runs-per-configuration real-model benchmark plan for v0.4.0.
- A bounded pre-release Ollama F16 smoke record with explicit non-benchmark evidence limits.

## 0.3.0 — 2026-09-02

### Added

- Runtime target extraction and enforcement for all host- and URL-based tools.
- `inspect_hosts_file`, limited to entries matching the reported hostname.
- HTTP `HEAD` fallback to a ranged `GET` for services returning 405 or 501.
- TLS ALPN and bounded subject-alternative-name evidence.
- `--check-server`, `--progress`, `--max-tool-calls`, and `--skip-server-check` CLI options.
- Versioned JSON output with `status`, `targets`, and `warnings`.
- Authenticated `/models` preflight with a 1 MB response limit.
- Automatic direct connections for loopback model endpoints, with explicit proxy override flags.
- Bounded model API retry policy and machine-readable JSON errors.
- OpenAI-compatible requests send `reasoning_effort` alongside the SGLang chat-template flag, so
  current Ollama releases can actually disable reasoning when `--thinking` is absent.
- Model timeouts are applied to the direct HTTP client as well as the SDK request layer, avoiding
  an unintended short default during first model load.
- Coverage enforcement and expanded tests for safety, CLI, tools, and agent convergence.

### Changed

- Ungrounded plain-text answers are discarded until usable tool evidence exists.
- The agent accepts at most four tool calls per turn and 12 executed calls by default.
- Partial fallback diagnoses match Chinese prompts with a Chinese response.
- HTTP and model-server requests identify version 0.3 in their user agent.
- Proxy inspection reports both environment variables and platform-effective settings.
- Host and URL validation now rejects malformed labels, non-finite timeouts, control characters,
  invalid ports, and oversized URLs before network access.

### Security

- Network targets outside the original user report return `target_out_of_scope` without executing.
- Model-server URLs reject embedded credentials and non-HTTP schemes.
- HTTP checks block cross-host redirects, and model preflight blocks cross-origin redirects so
  authorization headers cannot be forwarded outside the configured endpoint.
- Release preparation verifies that the Git tag, project metadata, and package version agree.
- Release artifact upload/download actions are updated to their current supported major versions.
- Hosts-file inspection never returns unrelated mappings and rejects unexpectedly large files.

### Removed

- Removed automatic PyPI publication from version-tag pushes. PyPI distribution is deferred;
  GitHub Releases are the only public release channel for v0.3.0.

## 0.2.0

- Added evidence-first tool choice, duplicate-call handling, graceful partial diagnoses, fake-IP
  classification, endpoint preflight, bilingual documentation, and PyPI publishing automation.
