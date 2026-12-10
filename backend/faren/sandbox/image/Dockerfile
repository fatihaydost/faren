FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ENV HOME=/tmp \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

COPY requirements.lock /tmp/requirements.lock
RUN pip install --no-cache-dir --no-deps --require-hashes -r /tmp/requirements.lock \
    && rm -f /tmp/requirements.lock

RUN mkdir -p /opt/faren /in /out \
    && touch /out/output.json /out/logs.jsonl \
    && chmod 0444 /out/output.json /out/logs.jsonl \
    && chmod 0555 /in \
    && chmod 0555 /out

COPY harness.py license_audit.py license_allowlist.json /opt/faren/
RUN chmod 0555 /opt/faren \
    && chmod 0444 /opt/faren/harness.py /opt/faren/license_audit.py /opt/faren/license_allowlist.json \
    && python3 /opt/faren/license_audit.py /opt/faren/license_allowlist.json

RUN groupadd --gid 10001 faren \
    && useradd --uid 10001 --gid 10001 --no-create-home --home-dir /tmp --shell /usr/sbin/nologin faren

WORKDIR /tmp
USER 10001:10001
ENTRYPOINT ["python3", "/opt/faren/harness.py"]
