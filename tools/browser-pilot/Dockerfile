# Synthetic-only experiment image. Never use it for the bot or private pages.
FROM receipt-browser-fixed AS pilot
USER root
RUN apt-get update && apt-get install -y --no-install-recommends \
    tesseract-ocr tesseract-ocr-heb tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/*
ARG TARGETARCH
RUN TARGETARCH=${TARGETARCH} python - <<'PY'
import gzip
import hashlib
import os
import pathlib
import urllib.request
arches = {
    "arm64": ("arm64", "68735ad734c40b1f287fbab69e0e225f20948fc62ed1cedff243294e7f8d53a8"),
    "amd64": ("x64", "0456b8a9be60a4f03fc6be2628e568885d238a7a9d7c631fa8f5a024e8e0bf03"),
}
arch, digest = arches[os.environ["TARGETARCH"]]
url = f"https://github.com/context-dot-dev/blood-browser/releases/download/v0.1.1/blood-browser-linux-{arch}.gz"
data = urllib.request.urlopen(url, timeout=60).read()
assert hashlib.sha256(data).hexdigest() == digest, "Blood release checksum mismatch"
path = pathlib.Path("/usr/local/bin/blood-browser")
path.write_bytes(gzip.decompress(data))
path.chmod(0o755)
PY
COPY tools /pilot
USER app
