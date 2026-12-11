"""L1/L2 tests for M4b Task 1: FetchPlan bounds, PDF magic, XHR store & AcquisitionDispatcher."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from faren.fetch.dispatcher import AcquisitionDispatcher, is_pdf_magic
from faren.fetch.http_fetcher import (
    FetchedDocument,
    FetchedXHR,
    FetchError,
    Tier1HttpFetcher,
)
from faren.fetch.snapshot_store import (
    MAX_CAPTURED_XHR_ITEM_BYTES,
    MAX_CAPTURED_XHR_PER_DOC,
    MAX_CAPTURED_XHR_TOTAL_BYTES,
    SnapshotStore,
)
from faren.fetch.ssrf import FetchPolicy
from faren.sandbox.run_dir import prepare_run_dir
from faren.sources.models import MAX_BROWSER_ACTIONS, BrowserAction, FetchPlan

T0 = datetime(2026, 12, 11, 10, 0, 0, tzinfo=UTC)


class _StaticResolver:
    def __init__(self, ip: str = "93.184.216.34") -> None:
        self._ip = ip

    async def resolve(self, host: str, port: int) -> list[str]:
        del host, port
        return [self._ip]


class _FakeBrowserFetcher:
    def __init__(self, docs: list[FetchedDocument]) -> None:
        self.calls: list[FetchPlan] = []
        self._docs = docs

    async def fetch_plan(self, plan: FetchPlan) -> list[FetchedDocument]:
        self.calls.append(plan)
        return list(self._docs)


def test_fetch_plan_rejects_excess_browser_actions_and_browser_secrets() -> None:
    assert MAX_BROWSER_ACTIONS == 12
    actions_ok = [BrowserAction(action="scroll") for _ in range(MAX_BROWSER_ACTIONS)]
    plan_ok = FetchPlan(
        seed_urls=["https://example.org/spa"],
        tier="browser",
        actions=actions_ok,
    )
    assert len(plan_ok.actions) == 12

    with pytest.raises(ValidationError, match="actions"):
        FetchPlan(
            seed_urls=["https://example.org/spa"],
            tier="browser",
            actions=[BrowserAction(action="scroll") for _ in range(MAX_BROWSER_ACTIONS + 1)],
        )

    with pytest.raises(ValidationError, match="secret_header_refs"):
        FetchPlan(
            seed_urls=["https://example.org/spa"],
            tier="browser",
            secret_header_refs={"Authorization": "my_token"},
        )


async def test_tier1_pdf_accepts_valid_magic_and_rejects_html_even_with_pdf_content_type() -> None:
    valid_pdf = b"%PDF-1.4\n1 0 obj <<>> endobj\n%%EOF\n"
    html_disguised = b"<!doctype html><html><body>Login required</body></html>"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/good.pdf":
            return httpx.Response(
                200,
                content=valid_pdf,
                headers={"content-type": "application/octet-stream"},
            )
        if request.url.path == "/bad.pdf":
            return httpx.Response(
                200,
                content=html_disguised,
                headers={"content-type": "application/pdf"},
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    fetcher = Tier1HttpFetcher(
        policy=FetchPolicy(),
        resolver=_StaticResolver(),
        transport=transport,
    )

    assert is_pdf_magic(valid_pdf) is True
    assert is_pdf_magic(b"\x00\x00" + valid_pdf) is True
    assert is_pdf_magic(html_disguised) is False

    good_plan = FetchPlan(seed_urls=["https://example.org/good.pdf"], tier="pdf")
    docs = await fetcher.fetch_plan(good_plan)
    assert len(docs) == 1
    assert docs[0].raw_bytes == valid_pdf

    bad_plan = FetchPlan(seed_urls=["https://example.org/bad.pdf"], tier="pdf")
    with pytest.raises(FetchError) as exc_info:
        await fetcher.fetch_plan(bad_plan)
    assert exc_info.value.code == "invalid_content_type"


def test_snapshot_store_persists_captured_xhr_and_enforces_count_and_byte_caps(
    tmp_path: Path,
) -> None:
    store = SnapshotStore(tmp_path / "snapshots")
    xhr_body = b'{"items":[{"id":"1","title":"Grant"}]}'
    xhr = FetchedXHR(
        url="https://example.org/api/items",
        method="GET",
        status_code=200,
        content_type="application/json",
        raw_bytes=xhr_body,
        body_sha256=hashlib.sha256(xhr_body).hexdigest(),
    )
    html_bytes = b"<html><body>rendered</body></html>"
    doc = FetchedDocument(
        url="https://example.org/spa",
        status_code=200,
        content_type="text/html; charset=utf-8",
        raw_bytes=html_bytes,
        sha256=hashlib.sha256(html_bytes).hexdigest(),
        captured_xhr=(xhr,),
    )

    bundle = store.stage_ephemeral_bundle("src_spa", [doc], fetched_at=T0)
    assert len(bundle.documents) == 1
    assert len(bundle.documents[0].captured_xhr) == 1
    saved_xhr = bundle.documents[0].captured_xhr[0]
    assert saved_xhr.raw_bytes_path == "doc_000_xhr_000.bin"
    assert saved_xhr.url == "https://example.org/api/items"

    reader = store.open_reader(bundle)
    assert reader.read_bytes(bundle.documents[0]) == html_bytes
    assert reader.read_bytes(saved_xhr) == xhr_body

    # Exceeding item count cap raises ValueError cleanly without leaving disk artifacts.
    too_many_xhrs = tuple(xhr for _ in range(MAX_CAPTURED_XHR_PER_DOC + 1))
    with pytest.raises(ValueError, match="captured_xhr"):
        store.save_bundle(
            "src_spa",
            [
                FetchedDocument(
                    url=doc.url,
                    status_code=200,
                    content_type=doc.content_type,
                    raw_bytes=html_bytes,
                    sha256=doc.sha256,
                    captured_xhr=too_many_xhrs,
                )
            ],
            fetched_at=T0,
        )

    # Exceeding single-item byte cap raises ValueError.
    huge_item = b"x" * (MAX_CAPTURED_XHR_ITEM_BYTES + 1)
    with pytest.raises(ValueError, match="byte"):
        store.save_bundle(
            "src_spa",
            [
                FetchedDocument(
                    url=doc.url,
                    status_code=200,
                    content_type=doc.content_type,
                    raw_bytes=html_bytes,
                    sha256=doc.sha256,
                    captured_xhr=(
                        FetchedXHR(
                            url="https://example.org/api/big",
                            method="GET",
                            status_code=200,
                            content_type="application/json",
                            raw_bytes=huge_item,
                            body_sha256=hashlib.sha256(huge_item).hexdigest(),
                        ),
                    ),
                )
            ],
            fetched_at=T0,
        )

    # Exceeding total XHR bytes cap across multiple items raises ValueError.
    chunk = b"y" * MAX_CAPTURED_XHR_ITEM_BYTES
    chunk_xhr = FetchedXHR(
        url="https://example.org/api/chunk",
        method="GET",
        status_code=200,
        content_type="application/json",
        raw_bytes=chunk,
        body_sha256=hashlib.sha256(chunk).hexdigest(),
    )
    over_total_count = (MAX_CAPTURED_XHR_TOTAL_BYTES // MAX_CAPTURED_XHR_ITEM_BYTES) + 1
    with pytest.raises(ValueError, match="total"):
        store.save_bundle(
            "src_spa",
            [
                FetchedDocument(
                    url=doc.url,
                    status_code=200,
                    content_type=doc.content_type,
                    raw_bytes=html_bytes,
                    sha256=doc.sha256,
                    captured_xhr=tuple(chunk_xhr for _ in range(over_total_count)),
                )
            ],
            fetched_at=T0,
        )


def test_snapshot_store_xhr_roundtrips_through_run_dir_staging(tmp_path: Path) -> None:
    store = SnapshotStore(tmp_path / "snapshots")
    xhr_body = b'[{"id":"A1"}]'
    html_bytes = b"<html>ok</html>"
    doc = FetchedDocument(
        url="https://example.org/spa",
        status_code=200,
        content_type="text/html",
        raw_bytes=html_bytes,
        sha256=hashlib.sha256(html_bytes).hexdigest(),
        captured_xhr=(
            FetchedXHR(
                url="https://example.org/api/a",
                method="GET",
                status_code=200,
                content_type="application/json",
                raw_bytes=xhr_body,
                body_sha256=hashlib.sha256(xhr_body).hexdigest(),
            ),
        ),
    )
    bundle = store.save_bundle("src_spa", [doc], fetched_at=T0)
    reader = store.open_reader(bundle)
    staged = prepare_run_dir(
        run_base_dir=tmp_path / "runs",
        run_id="run_xhr_01",
        bundle=bundle,
        reader=reader,
        extractor_source="def extract(reader, log):\n    return []\n",
        max_records=100,
    )
    assert (staged.files_dir / "doc_000.bin").read_bytes() == html_bytes
    assert (staged.files_dir / "doc_000_xhr_000.bin").read_bytes() == xhr_body
    assert "doc_000_xhr_000.bin" in staged.manifest_path.read_text(encoding="utf-8")


async def test_acquisition_dispatcher_routes_tiers_and_raises_browser_unavailable() -> None:
    pdf_bytes = b"%PDF-1.4\n%%EOF\n"
    html_bytes = b"<html>static</html>"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/doc.pdf":
            return httpx.Response(
                200, content=pdf_bytes, headers={"content-type": "application/pdf"}
            )
        return httpx.Response(200, content=html_bytes, headers={"content-type": "text/html"})

    http_fetcher = Tier1HttpFetcher(
        policy=FetchPolicy(),
        resolver=_StaticResolver(),
        transport=httpx.MockTransport(handler),
    )

    dispatcher_no_browser = AcquisitionDispatcher(http_fetcher=http_fetcher, browser_fetcher=None)
    static_docs = await dispatcher_no_browser.fetch_plan(
        FetchPlan(seed_urls=["https://example.org/index"], tier="static_http")
    )
    assert static_docs[0].raw_bytes == html_bytes

    pdf_docs = await dispatcher_no_browser.fetch_plan(
        FetchPlan(seed_urls=["https://example.org/doc.pdf"], tier="pdf")
    )
    assert pdf_docs[0].raw_bytes == pdf_bytes

    browser_plan = FetchPlan(seed_urls=["https://example.org/spa"], tier="browser")
    with pytest.raises(FetchError) as exc_info:
        await dispatcher_no_browser.fetch_plan(browser_plan)
    assert exc_info.value.code == "browser_unavailable"

    rendered_doc = FetchedDocument(
        url="https://example.org/spa",
        status_code=200,
        content_type="text/html",
        raw_bytes=b"<html>rendered</html>",
        sha256=hashlib.sha256(b"<html>rendered</html>").hexdigest(),
    )
    fake_browser = _FakeBrowserFetcher([rendered_doc])
    dispatcher = AcquisitionDispatcher(http_fetcher=http_fetcher, browser_fetcher=fake_browser)
    br_docs = await dispatcher.fetch_plan(browser_plan)
    assert br_docs == [rendered_doc]
    assert fake_browser.calls == [browser_plan]
