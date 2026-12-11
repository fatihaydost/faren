"""Multi-tier acquisition dispatcher routing static HTTP, feed, PDF, and browser FetchPlans."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from faren.fetch.http_fetcher import (
    FetchedDocument,
    FetchError,
    is_pdf_magic,
)
from faren.sources.models import FetchPlan

_HTTP_TIERS: frozenset[str] = frozenset({"static_http", "feed", "pdf"})


@runtime_checkable
class PlanFetcherProtocol(Protocol):
    """Minimal async FetchPlan executor protocol shared by HTTP and Browser fetchers."""

    async def fetch_plan(self, plan: FetchPlan) -> list[FetchedDocument]:
        """Execute ``plan`` and return fetched documents."""
        ...


class AcquisitionDispatcher:
    """Routes ``FetchPlan`` execution to Tier 1/2 HTTP fetcher or Tier 3 isolated BrowserFetcher."""

    def __init__(
        self,
        *,
        http_fetcher: PlanFetcherProtocol,
        browser_fetcher: PlanFetcherProtocol | None = None,
    ) -> None:
        self._http_fetcher = http_fetcher
        self._browser_fetcher = browser_fetcher

    @property
    def http_fetcher(self) -> PlanFetcherProtocol:
        """Underlying Tier 1/2 SSRF-pinned HTTP/feed/PDF fetcher."""
        return self._http_fetcher

    @property
    def browser_fetcher(self) -> PlanFetcherProtocol | None:
        """Optional Tier 3 isolated BrowserFetcher (None when browser tier is unavailable)."""
        return self._browser_fetcher

    async def fetch_plan(self, plan: FetchPlan) -> list[FetchedDocument]:
        """Dispatch ``plan`` to the tier-appropriate fetcher."""
        if plan.tier in _HTTP_TIERS:
            return await self._http_fetcher.fetch_plan(plan)
        if plan.tier == "browser":
            if self._browser_fetcher is None:
                raise FetchError(
                    code="browser_unavailable",
                    url=plan.seed_urls[0],
                    message=(
                        "Isolated browser tier is not configured or unavailable "
                        "(build the faren-browser image and ensure Docker is running)"
                    ),
                )
            return await self._browser_fetcher.fetch_plan(plan)
        raise FetchError(
            code="unsupported_tier",
            url=plan.seed_urls[0],
            message=f"Unsupported acquisition tier {plan.tier!r}",
        )


__all__ = [
    "AcquisitionDispatcher",
    "PlanFetcherProtocol",
    "is_pdf_magic",
]
