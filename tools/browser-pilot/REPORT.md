# Receipt browser build fix and isolated Blood pilot

## Decision

Keep Chromium as the application renderer. Blood 0.1.1 passes this small
synthetic compatibility test, but is not approved for private receipts. Its
security boundary and TLS implementation were not audited or tested here.
`PILOT_ENGINE=chromium|blood` selects the engine **only in the offline harness**;
there is deliberately no application setting that sends private receipts to Blood.
A production switch/fallback remains gated on a separate security review and
broader site/receipt coverage.

No production container, database, Telegram attachment, OpenAI key, deployment,
or main-branch merge was used for this work.

## Reproduced defect and fix

The baseline is repository commit `53166fd`. A clean local Docker build succeeds,
but `chromium.launch(headless=True)` inside `docker run --network none` fails with
`Executable doesn't exist` for `chromium_headless_shell-1260`. The baseline
installed Playwright 1.66.1, but its Dockerfile installed no browser. The missing
revision differs from an older running image because the dependency was floating.

The new build pins Python's multiarch base manifest, Playwright 1.66.0, and the
matching Chromium headless shell revision 1259 (160.0.8195.19). It installs only
the shell, its required shared libraries, and Hebrew-capable fonts. Build tools,
pytest, Ruff, Xvfb, the full Chromium UI, Firefox and WebKit are absent. ARM64
also needs `libatomic1` before the Playwright driver can install the browser.

Docker image `.Size` on this ARM64 Docker Desktop host: baseline 277,658,057
bytes, fixed approximately 306,136,277 bytes; an intermediate `--with-deps`
build was 414,850,464 bytes. These are Docker's reported image sizes, not browser
binary sizes or a portable registry download estimate.

The process runs as UID 10001. Chromium sandbox is explicitly enabled and fails
closed if unavailable. Compose drops capabilities, enables no-new-privileges,
uses the included seccomp profile, and provides an init process. Production
compose additionally uses a read-only root filesystem and bounded temporary
storage. Browser children receive an allowlist of environment variables, not
the bot/API/database environment. This is Chromium's process sandbox inside
the application container, not a separate renderer service or a claim of a
complete security audit.

The seccomp file is Playwright v1.66.0's
[upstream profile](https://github.com/microsoft/playwright/blob/v1.66.0/utils/docker/seccomp_profile.json),
with `chroot` allowed for Chromium's namespace-local setup. With capabilities
dropped, the upstream capability-gated rule blocked that call. No SYS_ADMIN,
privileged mode, unconfined seccomp, host IPC, or disabled Chromium sandbox is
required in the tested configuration. Hosts that prohibit unprivileged user
namespaces need an appropriate host policy before deployment; this change does
not modify host sysctls or AppArmor policy.

## Network and resource restrictions

- Existing public-address checks remain on every document and resource request.
- aiohttp's actual resolver rejects mixed/private DNS results, and gives the
  validated numeric addresses directly to the connector (no second unchecked
  DNS lookup). Browser resources are fulfilled through that connector.
- Redirects are followed in the validated HTTP fetcher with the existing hop
  limit. This avoids relying on interception of every browser redirect hop.
- Chromium's direct traffic uses a closed loopback proxy, including loopback
  destinations; QUIC is disabled. Service workers, downloads and WebSockets are
  blocked. Missed browser interceptions cannot fall through to ordinary LAN
  requests. This is application/proxy enforcement, not a separate network namespace.
- Only GET/HEAD resources are currently supported. POST-driven SPAs, streaming
  resources, authenticated sites and complex redirected module-base semantics
  need further compatibility work. This is an explicit limitation.
- Limits include 30 seconds for rendering, 25 seconds for navigation, 10 MiB
  per resource/image, 30 MiB downloaded resources, 100 requests, and 20,000 CSS
  pixels of page height. Normal end-to-end time can also include the initial
  bounded HTTP acquisition and browser cleanup.
- Diagnostic logs contain fixed error categories instead of receipt URLs.

## Synthetic comparison

Both engines used the same final runtime libraries, fonts, 1280x900 viewport,
JPEG quality 80, and the application's `fetch_receipt_url` entry point. The
fixture is Hebrew/RTL, waits on a timer, fetches JSON using JavaScript, and then
creates four table rows. The only URL-policy test exception is the fixture's
own ephemeral loopback HTTP origin. All other destinations still use the
application guard.

Each benchmark container had only loopback networking (`--network none`,
asserted in the harness), read-only root, no capabilities, no-new-privileges,
768 MiB memory, two CPU quota, 128 PIDs, and no secrets or database. Runtime
inputs were synthetic source and a dedicated synthetic-results directory.
Blood was downloaded during image setup from release v0.1.1; the compressed
binary's SHA-256 is verified before unpacking. The browser is not executed
during the network-enabled build.

| Measurement, one final run | Chromium | Blood 0.1.1 |
| --- | ---: | ---: |
| Synthetic URL to JPEG, including launch | 3.980 s | 2.002 s |
| Entire smoke suite including intentional timeout/fixture cleanup | 41.833 s | 38.806 s |
| Suite CPU time, cgroup usage delta | 7.922 s | 2.667 s |
| Peak sampled CPU, 100% = one core | 379.7% | 185.4% |
| Peak sampled anonymous memory | 193,208,320 B | 143,552,512 B |
| Cgroup memory peak, including cache | 613,195,776 B | 318,738,432 B |
| JPEG dimensions | 1280x900 | 1280x900 |
| JPEG size | 18,524 B | 42,051 B |
| Correct DOM rows, including negative sign | 4/4 | 4/4 |
| Expected numeric magnitudes found by offline OCR | 4/4 | 4/4 |
| Negative discount sign recovered by offline OCR | yes | yes |
| Expected Hebrew words found by offline OCR | 3/4 | 3/4 |
| Private redirect / error / excessive height / timeout rejected | all | all |

Blood's executable is 24,301,840 bytes on ARM64. This is not a comparison with
the whole application image. CPU peaks are short sampling windows and can
exceed the quota's time-averaged two-core limit. Cgroup memory includes the
Python harness, browser/controller, fixture and file cache; anonymous memory
is reported separately and is sampled rather than an exact process RSS peak.
These single-run figures on a tiny local fixture are not broad performance
claims; startup and timing varied between runs.

Tesseract 5.3.0 (`heb+eng`, PSM 6) is an offline image-quality proxy. It is **not**
the application's OpenAI financial extractor. No claim is made that OCR from
real receipts or model-level item classification was validated. Both engines
misrecognized the word חלב in the local OCR output. Raw JSON and JPEG artifacts
are in `results/`; all of their content is synthetic.

## Reproduce (Linux shell, repository root)

```sh
docker build -t receipt-browser-fixed .
docker run --rm --network none --init --read-only \
  --tmpfs /tmp:rw,nosuid,nodev,size=256m --shm-size=256m \
  --cap-drop ALL --security-opt no-new-privileges \
  --security-opt seccomp=docker/chromium-seccomp.json \
  -v "$PWD/tools:/smoke:ro" -e PYTHONPATH=/app \
  receipt-browser-fixed python /smoke/browser_smoke.py

docker build -f tools/browser-pilot/Dockerfile -t receipt-browser-pilot .
mkdir -p tools/browser-pilot/results
# On a native Linux filesystem, make this synthetic output directory writable
# for UID 10001; do not mount your home, .env, SSH agent, or Docker socket.
for engine in chromium blood; do
  docker run --rm --network none --init --read-only \
    --tmpfs /tmp:rw,nosuid,nodev,size=256m --shm-size=256m \
    --memory=768m --cpus=2 --pids-limit=128 --cap-drop ALL \
    --security-opt no-new-privileges \
    --security-opt seccomp=docker/chromium-seccomp.json \
    -v "$PWD/tools:/pilot:ro" -v "$PWD/app:/app/app:ro" \
    -v "$PWD/tools/browser-pilot/results:/results" \
    -e PYTHONPATH=/app -e BROWSER_RESULTS=/results -e PILOT_ENGINE="$engine" \
    receipt-browser-pilot python /pilot/browser-pilot/benchmark.py
done
```

CI builds the normal image and runs the same offline URL smoke with sandbox
enabled; a missing executable/library or unusable sandbox fails the job.
Local validation also passed 127 pytest cases, Ruff, compose config parsing,
and `git diff --check`. Local browser execution was ARM64; AMD64 is checked by
the PR CI, not by a local emulated browser run.

## Remaining gates

No production sandbox/user-namespace compatibility check was run and no live
receipt was opened. Public-site TLS, real cross-origin CDNs, certificates,
authenticated receipts, POST-backed SPAs and real OpenAI extraction were not
validated. Blood's documented request-release behavior after roughly 500 ms
means CDP interception alone is unsuitable for its security boundary. This
pilot instead disabled networking at Docker level. A future networked Blood
pilot requires a separate network/proxy policy and must still exclude private
documents. See the upstream [security statement](https://github.com/context-dot-dev/blood-browser/blob/v0.1.1/SECURITY.md)
and [CDP interception limitations](https://github.com/context-dot-dev/blood-browser/blob/v0.1.1/docs/CDP.md).
