from __future__ import annotations

import time
from email.utils import parsedate_to_datetime
from datetime import UTC, datetime
from typing import Protocol
from urllib.parse import quote, urlsplit, urlunsplit

import requests
from rq import get_current_job

from app.core.config import Settings
from app.core.ids import new_id
from app.db.session import SessionLocal
from app.models.operational_control import ProviderCallEvent
from app.schemas.discovery import (
    AccessClass,
    DiscoveryDownloadCandidate,
    DiscoveryPaper,
    DiscoverySearchResponse,
)
from app.services.trace import get_current_trace

OPENALEX_BASE_URL = "https://api.openalex.org"
UNPAYWALL_BASE_URL = "https://api.unpaywall.org/v2"


class DiscoveryError(RuntimeError):
    def __init__(
        self, code: str, message: str, status_code: int = 502, *, retryable: bool = False
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.retryable = retryable


class DiscoveryProvider(Protocol):
    source: str

    def search(self, query: str, **filters) -> DiscoverySearchResponse: ...

    def resolve(self, *, external_id: str | None = None, doi: str | None = None) -> DiscoveryPaper: ...

    def download_candidates(self, paper: DiscoveryPaper) -> list[DiscoveryDownloadCandidate]: ...


class OpenAlexProvider:
    source = "openalex"

    def __init__(self, discovery: DiscoveryService) -> None:
        self.discovery = discovery

    def search(self, query: str, **filters) -> DiscoverySearchResponse:
        return self.discovery._search_openalex(query, **filters)

    def resolve(self, *, external_id: str | None = None, doi: str | None = None) -> DiscoveryPaper:
        return self.discovery._resolve_openalex(external_id=external_id, doi=doi)

    def download_candidates(self, paper: DiscoveryPaper) -> list[DiscoveryDownloadCandidate]:
        return paper.download_candidates


class DiscoveryService:
    def __init__(self, settings: Settings, session=None) -> None:
        self.settings = settings
        self.session = session or requests.Session()
        self.providers: dict[str, DiscoveryProvider] = {"openalex": OpenAlexProvider(self)}

    def provider(self, source: str) -> DiscoveryProvider:
        try:
            return self.providers[source.lower()]
        except KeyError as exc:
            raise DiscoveryError("DISCOVERY_SOURCE_UNSUPPORTED", f"Unsupported discovery source: {source}.", 400) from exc

    def search(self, source: str, query: str, **filters) -> DiscoverySearchResponse:
        result = self.provider(source).search(query, **filters)
        return result.model_copy(update={"source": source.lower()})

    def search_openalex(
        self,
        query: str,
        *,
        page_size: int = 25,
        cursor: str = "*",
        year_from: int | None = None,
        year_to: int | None = None,
        open_access_only: bool = True,
        publication_types: list[str] | None = None,
        languages: list[str] | None = None,
    ) -> DiscoverySearchResponse:
        return self.search(
            "openalex", query, page_size=page_size, cursor=cursor, year_from=year_from,
            year_to=year_to, open_access_only=open_access_only,
            publication_types=publication_types, languages=languages,
        )

    def _search_openalex(
        self,
        query: str,
        *,
        page_size: int = 25,
        cursor: str = "*",
        year_from: int | None = None,
        year_to: int | None = None,
        open_access_only: bool = True,
        publication_types: list[str] | None = None,
        languages: list[str] | None = None,
    ) -> DiscoverySearchResponse:
        filters = []
        if open_access_only:
            filters.append("open_access.is_oa:true")
        if year_from or year_to:
            filters.append(
                f"publication_year:{year_from or '*'}-{year_to or '*'}"
            )
        if publication_types:
            filters.append("type:" + "|".join(publication_types))
        if languages:
            filters.append("language:" + "|".join(languages))
        params = {
            "search": query,
            "per-page": page_size,
            "cursor": cursor,
        }
        if filters:
            params["filter"] = ",".join(filters)
        params.update(self._openalex_identity())
        payload = self._get_json(
            f"{OPENALEX_BASE_URL}/works",
            params=params,
            source="OpenAlex",
            timeout_seconds=self.settings.discovery_search_timeout_seconds,
            max_attempts=2,
        )
        meta = payload.get("meta") or {}
        items = [self._paper(item) for item in payload.get("results") or []]
        return DiscoverySearchResponse(
            items=items,
            total=int(meta.get("count") or len(items)),
            next_cursor=meta.get("next_cursor"),
        )

    def resolve(
        self,
        *,
        source: str = "openalex",
        external_id: str | None = None,
        doi: str | None = None,
        openalex_id: str | None = None,
    ) -> DiscoveryPaper:
        if external_id and openalex_id:
            raise DiscoveryError("INVALID_IDENTIFIER", "Provide only one external identifier.", 400)
        paper = self.provider(source).resolve(external_id=external_id or openalex_id, doi=doi)
        candidates = self.provider(source).download_candidates(paper)
        return paper.model_copy(update={"source": source.lower(), "download_candidates": candidates})

    def _resolve_openalex(self, *, external_id: str | None = None, doi: str | None = None) -> DiscoveryPaper:
        identifier = external_id or f"doi:{self._normalize_doi(doi or '')}"
        encoded = quote(identifier, safe=":")
        payload = self._get_json(
            f"{OPENALEX_BASE_URL}/works/{encoded}",
            params=self._openalex_identity(),
            source="OpenAlex",
        )
        paper = self._paper(payload)
        if paper.doi and self.settings.unpaywall_email:
            try:
                unpaywall = self._get_json(
                    f"{UNPAYWALL_BASE_URL}/{quote(paper.doi, safe='')}",
                    params={"email": self.settings.unpaywall_email},
                    source="Unpaywall",
                )
                paper.download_candidates = self._deduplicate_candidates(
                    [*paper.download_candidates, *self._unpaywall_candidates(unpaywall)]
                )
            except DiscoveryError as exc:
                paper.warnings.append(f"Unpaywall enrichment unavailable: {exc.code}")
        return paper

    def choose_download_candidate(
        self, paper: DiscoveryPaper, *, allow_unknown_license: bool = False
    ) -> DiscoveryDownloadCandidate:
        allowed = {"commercial_allowed", "noncommercial_only", "open_license_other"}
        if allow_unknown_license:
            allowed.add("unknown")
        candidates = [item for item in paper.download_candidates if item.access in allowed]
        if not candidates:
            raise DiscoveryError(
                "NO_DOWNLOAD_CANDIDATE",
                "No downloadable open-access PDF candidate satisfies the license policy.",
                404,
            )
        access_rank = {
            "commercial_allowed": 0,
            "open_license_other": 1,
            "noncommercial_only": 2,
            "unknown": 3,
        }
        version_rank = {"publishedVersion": 0, "acceptedVersion": 1, "submittedVersion": 2}
        return min(
            candidates,
            key=lambda item: (
                access_rank.get(item.access, 9),
                version_rank.get(item.version or "", 9),
                0 if item.host_type == "publisher" else 1,
            ),
        )

    @staticmethod
    def license_policy(candidate: DiscoveryDownloadCandidate) -> str:
        """Classify product download policy; this is not a legal determination."""
        if candidate.access == "restricted":
            return "blocked"
        if candidate.access in {"unknown", "noncommercial_only", "open_license_other"}:
            return "confirmation_required"
        normalized = (candidate.license or "").lower().replace("_", "-")
        if "-nc" in normalized or "-nd" in normalized:
            return "confirmation_required"
        return "allowed"

    def choose_import_candidate(
        self, paper: DiscoveryPaper, *, license_acknowledged: bool = False
    ) -> DiscoveryDownloadCandidate:
        candidates = [
            item
            for item in paper.download_candidates
            if self.license_policy(item) == "allowed"
            or (license_acknowledged and self.license_policy(item) == "confirmation_required")
        ]
        if not candidates:
            raise DiscoveryError(
                "LICENSE_CONFIRMATION_REQUIRED"
                if any(
                    self.license_policy(item) == "confirmation_required"
                    for item in paper.download_candidates
                )
                else "NO_DOWNLOAD_CANDIDATE",
                "No downloadable PDF satisfies the configured license policy.",
                409,
            )
        allowed_paper = paper.model_copy(update={"download_candidates": candidates})
        return self.choose_download_candidate(allowed_paper, allow_unknown_license=True)

    def _paper(self, value: dict) -> DiscoveryPaper:
        ids = value.get("ids") or {}
        primary = value.get("primary_location") or value.get("best_oa_location") or {}
        source = primary.get("source") or {}
        candidates = self._openalex_candidates(value)
        return DiscoveryPaper(
            external_id=str(value.get("id") or "").rsplit("/", 1)[-1],
            doi=self._normalize_doi(value.get("doi")),
            arxiv_id=self._identifier_value(ids.get("arxiv"), "/abs/"),
            pmid=self._identifier_value(ids.get("pmid"), "/"),
            pmcid=self._identifier_value(ids.get("pmcid"), "/"),
            title=value.get("display_name") or value.get("title"),
            authors=[
                {
                    "name": (row.get("author") or {}).get("display_name"),
                    "orcid": self._identifier_value((row.get("author") or {}).get("orcid"), "/"),
                }
                for row in value.get("authorships") or []
                if (row.get("author") or {}).get("display_name")
            ],
            year=value.get("publication_year"),
            publication_date=value.get("publication_date"),
            publication_type=value.get("type"),
            language=value.get("language"),
            venue=source.get("display_name"),
            abstract=self._abstract(value.get("abstract_inverted_index")),
            cited_by_count=int(value.get("cited_by_count") or 0),
            open_access=(value.get("open_access") or {}).get("is_oa"),
            oa_status=(value.get("open_access") or {}).get("oa_status"),
            landing_page_url=primary.get("landing_page_url"),
            download_candidates=candidates,
        )

    def _openalex_candidates(self, work: dict) -> list[DiscoveryDownloadCandidate]:
        locations = []
        if work.get("best_oa_location"):
            locations.append(work["best_oa_location"])
        locations.extend(work.get("locations") or [])
        candidates = []
        for location in locations:
            url = location.get("pdf_url")
            if not url:
                continue
            source = location.get("source") or {}
            version = location.get("version")
            if not version:
                version = (
                    "publishedVersion"
                    if location.get("is_published")
                    else "acceptedVersion"
                    if location.get("is_accepted")
                    else None
                )
            candidates.append(
                DiscoveryDownloadCandidate(
                    provider="openalex",
                    url=url,
                    landing_page_url=location.get("landing_page_url"),
                    version=version,
                    license=location.get("license"),
                    access=self._access_class(location.get("license"), bool(location.get("is_oa"))),
                    is_oa=bool(location.get("is_oa")),
                    host_type=source.get("type"),
                    source_name=source.get("display_name"),
                )
            )
        return self._deduplicate_candidates(candidates)

    def _unpaywall_candidates(self, payload: dict) -> list[DiscoveryDownloadCandidate]:
        locations = []
        if payload.get("best_oa_location"):
            locations.append(payload["best_oa_location"])
        locations.extend(payload.get("oa_locations") or [])
        return [
            DiscoveryDownloadCandidate(
                provider="unpaywall",
                url=item["url_for_pdf"],
                landing_page_url=item.get("url_for_landing_page"),
                version=item.get("version"),
                license=item.get("license"),
                access=self._access_class(item.get("license"), True),
                is_oa=True,
                host_type=item.get("host_type"),
                source_name=(item.get("endpoint") or {}).get("id"),
            )
            for item in locations
            if item.get("url_for_pdf")
        ]

    def _get_json(
        self,
        url: str,
        *,
        params: dict,
        source: str,
        timeout_seconds: float | None = None,
        max_attempts: int = 1,
    ) -> dict:
        started = time.perf_counter()
        try:
            payload = self._request_json(
                url,
                params=params,
                source=source,
                timeout_seconds=timeout_seconds,
                max_attempts=max_attempts,
            )
        except DiscoveryError as exc:
            self._record_call(
                source,
                url,
                "failure",
                round((time.perf_counter() - started) * 1000),
                exc,
            )
            raise
        self._record_call(
            source,
            url,
            "success",
            round((time.perf_counter() - started) * 1000),
        )
        return payload

    def _request_json(
        self,
        url: str,
        *,
        params: dict,
        source: str,
        timeout_seconds: float | None = None,
        max_attempts: int = 1,
    ) -> dict:
        response = None
        deadline = (
            time.perf_counter() + timeout_seconds if timeout_seconds is not None else None
        )
        for attempt in range(max(1, max_attempts)):
            remaining = (
                max(0.05, deadline - time.perf_counter())
                if deadline is not None
                else self.settings.discovery_request_timeout_seconds
            )
            try:
                response = self.session.get(
                    url,
                    params=params,
                    headers={"User-Agent": self.settings.discovery_user_agent},
                    timeout=(min(1, remaining), remaining),
                )
            except requests.RequestException as exc:
                if attempt + 1 < max_attempts:
                    continue
                raise DiscoveryError(
                    "UPSTREAM_TIMEOUT"
                    if isinstance(exc, requests.Timeout)
                    else "UPSTREAM_UNAVAILABLE",
                    f"{source} request failed.",
                    retryable=True,
                ) from exc
            if response.status_code not in {408, 429, 500, 502, 503, 504} or attempt + 1 >= max_attempts:
                break
            retry_after = response.headers.get("Retry-After")
            delay = 0.1
            if retry_after:
                try:
                    delay = min(1.0, max(0.0, float(retry_after)))
                except ValueError:
                    try:
                        value = parsedate_to_datetime(retry_after)
                        if value.tzinfo is None:
                            value = value.replace(tzinfo=UTC)
                        delay = min(1.0, max(0.0, (value - datetime.now(UTC)).total_seconds()))
                    except (TypeError, ValueError):
                        pass
            if deadline is not None:
                delay = min(delay, max(0.0, deadline - time.perf_counter()))
            if delay:
                time.sleep(delay)
        assert response is not None
        if response.status_code == 404:
            raise DiscoveryError("EXTERNAL_WORK_NOT_FOUND", f"{source} work not found.", 404)
        if response.status_code == 429:
            raise DiscoveryError(
                "UPSTREAM_RATE_LIMITED",
                f"{source} rate limit exceeded.",
                503,
                retryable=True,
            )
        if response.status_code >= 400:
            raise DiscoveryError(
                "UPSTREAM_ERROR",
                f"{source} returned HTTP {response.status_code}.",
                400 if response.status_code == 400 else 502,
                retryable=response.status_code >= 500,
            )
        try:
            payload = response.json()
        except (TypeError, ValueError) as exc:
            raise DiscoveryError(
                "UPSTREAM_INVALID_RESPONSE",
                f"{source} returned invalid JSON.",
                retryable=True,
            ) from exc
        if not isinstance(payload, dict):
            raise DiscoveryError(
                "UPSTREAM_INVALID_RESPONSE",
                f"{source} returned invalid data.",
                retryable=True,
            )
        return payload

    def _record_call(
        self,
        source: str,
        url: str,
        status: str,
        latency_ms: int,
        error: DiscoveryError | None = None,
    ) -> None:
        if self.settings.app_env == "test":
            return
        trace = get_current_trace()
        job = get_current_job()
        error_code = error.code if error else None
        error_code = {
            "UPSTREAM_RATE_LIMITED": "PROVIDER_RATE_LIMITED",
            "UPSTREAM_TIMEOUT": "PROVIDER_TIMEOUT",
        }.get(error_code, error_code)
        db = SessionLocal()
        try:
            db.add(
                ProviderCallEvent(
                    event_id=new_id("pevent"),
                    role="discovery",
                    provider=source.lower(),
                    model=None,
                    credential_id=None,
                    operation="search" if url.rstrip("/").endswith("works") else "resolve",
                    status=status,
                    error_code=error_code,
                    http_status=error.status_code if error else 200,
                    latency_ms=latency_ms,
                    attempt=1,
                    request_id=trace.request_id if trace else None,
                    trace_id=trace.trace_id if trace else None,
                    task_id=str(job.args[0]) if job and job.args else None,
                )
            )
            db.commit()
        except Exception:
            db.rollback()
        finally:
            db.close()

    def _openalex_identity(self) -> dict[str, str]:
        values = {}
        if self.settings.openalex_api_key:
            values["api_key"] = self.settings.openalex_api_key
        if self.settings.discovery_contact_email:
            values["mailto"] = self.settings.discovery_contact_email
        return values

    @staticmethod
    def _normalize_doi(value: str | None) -> str | None:
        if not value:
            return None
        normalized = value.strip()
        for prefix in ("https://doi.org/", "http://doi.org/", "doi:"):
            if normalized.lower().startswith(prefix):
                normalized = normalized[len(prefix) :]
                break
        return normalized.lower()

    @staticmethod
    def _identifier_value(value: str | None, marker: str) -> str | None:
        if not value:
            return None
        return value.rsplit(marker, 1)[-1]

    @staticmethod
    def _abstract(index: dict | None) -> str | None:
        if not index:
            return None
        positions = [(position, word) for word, offsets in index.items() for position in offsets]
        return " ".join(word for _, word in sorted(positions)) or None

    @staticmethod
    def _access_class(license_value: str | None, is_oa: bool) -> AccessClass:
        if not is_oa:
            return "restricted"
        if not license_value:
            return "unknown"
        normalized = license_value.lower().replace("_", "-")
        if "cc-by-nc" in normalized:
            return "noncommercial_only"
        if normalized in {"cc0", "public-domain"} or normalized.startswith("cc-by"):
            return "commercial_allowed"
        return "open_license_other"

    @staticmethod
    def _deduplicate_candidates(
        values: list[DiscoveryDownloadCandidate],
    ) -> list[DiscoveryDownloadCandidate]:
        unique = {}
        for item in values:
            parsed = urlsplit(item.url)
            key = urlunsplit(
                (parsed.scheme.lower(), parsed.netloc.lower(), parsed.path, parsed.query, "")
            )
            unique.setdefault(key, item)
        return list(unique.values())
