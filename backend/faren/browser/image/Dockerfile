# faren-browser: isolated Playwright/Chromium image (ADR-001 Amendment 2).
#
# Build context is the `backend/faren` package root so the shared, container-only
# `sandbox/image/license_audit.py` is reused verbatim:
#   docker build -f backend/faren/browser/image/Dockerfile backend/faren
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ENV HOME=/tmp \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Locked Python inputs: playwright==1.65.3 (Apache-2.0) and its only dependency
# greenlet==3.5.6 (MIT AND PSF-2.0); hashes cover linux x86_64 and aarch64 wheels.
RUN printf '%s\n' \
        'playwright==1.65.3 \' \
        '    --hash=sha256:e1615b0858acfc20ca2b81bfdb74a0792a5e614889f296300d222446a55a77bf \' \
        '    --hash=sha256:ab3661382c10e654ac9fb5623958d8d349d1971e078ee9ac58fe78f19395413f' \
        'greenlet==3.5.6 \' \
        '    --hash=sha256:975736b002ed080d124cf81a79cb7e05cb26d6b3f5c7a7b651c0fcce70353aa1 \' \
        '    --hash=sha256:e85880b538e59a59f55117b81f208a6660ad5ac328aad9305f812d9b8bc67a0f' \
        > /tmp/requirements.lock \
    && pip install --no-deps --only-binary=:all: --require-hashes -r /tmp/requirements.lock \
    && rm -f /tmp/requirements.lock

RUN apt-get update \
    && apt-get install -y --no-install-recommends libatomic1 \
    && playwright install chromium --with-deps \
    && chmod -R a+rX /ms-playwright \
    && rm -rf /var/lib/apt/lists/*

RUN mkdir -p /opt/faren-browser /run/faren \
    && chmod 0555 /run/faren

COPY browser/image/daemon.py browser/image/license_allowlist.json /opt/faren-browser/
COPY sandbox/image/license_audit.py /opt/faren-browser/license_audit.py
RUN chmod 0444 /opt/faren-browser/daemon.py \
        /opt/faren-browser/license_audit.py \
        /opt/faren-browser/license_allowlist.json \
    && chmod 0555 /opt/faren-browser \
    && python3 /opt/faren-browser/license_audit.py /opt/faren-browser/license_allowlist.json

RUN groupadd --gid 10001 faren \
    && useradd --uid 10001 --gid 10001 --no-create-home --home-dir /tmp --shell /usr/sbin/nologin faren

WORKDIR /tmp
USER 10001:10001
ENTRYPOINT ["python3", "/opt/faren-browser/daemon.py"]
