from __future__ import annotations

from urllib.parse import quote, urlsplit, urlunsplit

import requests

from app.core.config import Settings
from app.schemas.discovery import (
    AccessClass,
    DiscoveryDownloadCandidate,
    DiscoveryPaper,
    DiscoverySearchResponse,
)

OPENALEX_BASE_URL = "https://api.openalex.org"
UNPAYWALL_BASE_URL = "https://api.unpaywall.org/v2"


class DiscoveryError(RuntimeError):
    def __init__(self, code: str, message: str, status_code: int = 502) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code


class DiscoveryService:
    def __init__(self, settings: Settings, session=None) -> None:
        self.settings = settings
        self.session = session or requests.Session()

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
        params = {
            "search": query,
            "per-page": page_size,
            "cursor": cursor,
        }
        if filters:
            params["filter"] = ",".join(filters)
        params.update(self._openalex_identity())
        payload = self._get_json(f"{OPENALEX_BASE_URL}/works", params=params, source="OpenAlex")
        meta = payload.get("meta") or {}
        items = [self._paper(item) for item in payload.get("results") or []]
        return DiscoverySearchResponse(
            items=items,
            total=int(meta.get("count") or len(items)),
            next_cursor=meta.get("next_cursor"),
        )

    def resolve(self, *, openalex_id: str | None = None, doi: str | None = None) -> DiscoveryPaper:
        identifier = openalex_id or f"doi:{self._normalize_doi(doi or '')}"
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

    def _get_json(self, url: str, *, params: dict, source: str) -> dict:
        try:
            response = self.session.get(
                url,
                params=params,
                headers={"User-Agent": self.settings.discovery_user_agent},
                timeout=self.settings.discovery_request_timeout_seconds,
            )
        except requests.RequestException as exc:
            raise DiscoveryError("UPSTREAM_UNAVAILABLE", f"{source} request failed.") from exc
        if response.status_code == 404:
            raise DiscoveryError("EXTERNAL_WORK_NOT_FOUND", f"{source} work not found.", 404)
        if response.status_code == 429:
            raise DiscoveryError("UPSTREAM_RATE_LIMITED", f"{source} rate limit exceeded.", 503)
        if response.status_code >= 400:
            raise DiscoveryError(
                "UPSTREAM_ERROR", f"{source} returned HTTP {response.status_code}."
            )
        try:
            payload = response.json()
        except (TypeError, ValueError) as exc:
            raise DiscoveryError(
                "UPSTREAM_INVALID_RESPONSE", f"{source} returned invalid JSON."
            ) from exc
        if not isinstance(payload, dict):
            raise DiscoveryError("UPSTREAM_INVALID_RESPONSE", f"{source} returned invalid data.")
        return payload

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
