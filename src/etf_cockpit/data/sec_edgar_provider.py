"""Small, keyless SEC EDGAR acquisition adapter.

The provider deliberately owns only acquisition and immutable raw-cache
provenance.  Parsing and canonical mapping live in :mod:`sec_facts`; no
network response is allowed to bypass the identity and JSON checks here.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import threading
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
import zlib

from etf_cockpit.core.atomic_io import atomic_write_bytes, atomic_write_json
from etf_cockpit.core.values import string_dict_or_empty as _headers_dict
from etf_cockpit.core.workflow import PublicationScopeFactory, publication_scope
from etf_cockpit.data.contracts import ProviderCapability, SourceAuthority
from etf_cockpit.parsers.contracts import RawDocument


Transport = Callable[[str, dict[str, str]], Any]
_FILING_DOCUMENT_URL = re.compile(
    r"https://www\.sec\.gov/Archives/edgar/data/[0-9]{1,10}/(?P<accession>[0-9]{18})/(?P<name>[A-Za-z0-9_-]{1,80})\.(?P<ext>xml|xsd)"
)


def parse_reported_shares(payload: Mapping[str, Any], *, source_ref: str) -> list[dict[str, Any]]:
    """DEI instant counts, preserving each filing rather than collapsing revisions.

    Date-only availability is gated at end of day by the canonical store. Multiple
    counts for one instant/filing are ambiguous (e.g. share classes), never summed.
    """
    entries = payload.get("facts", {}).get("dei", {}).get("EntityCommonStockSharesOutstanding", {}).get("units", {}).get("shares", [])
    grouped: dict[tuple[str, str, str], list[float | None]] = {}
    for entry in entries:
        if entry.get("start") or entry.get("dimensions"):
            continue
        try:
            end = date.fromisoformat(entry["end"])
            filed = date.fromisoformat(entry["filed"])
        except (KeyError, TypeError, ValueError):
            continue
        if end > filed:
            continue
        try:
            value = float(entry["val"])
        except (KeyError, TypeError, ValueError):
            value = float("nan")
        valid = math.isfinite(value) and value > 0 and not isinstance(entry.get("val"), bool)
        key = (end.isoformat(), filed.isoformat(), str(entry.get("accn") or ""))
        grouped.setdefault(key, []).append(value if valid else None)
    rows = []
    for (end, filed, accession), values in sorted(grouped.items()):
        usable = None not in values and len(set(values)) == 1
        rows.append({
            "period_end": end, "period_type": "SHARES", "fiscal_year": date.fromisoformat(end).year,
            "currency": "", "source": "sec_dei", "source_ref": f"{source_ref}:{accession or filed}",
            "known_at": filed, "available_at": filed,
            "shares_outstanding": values[0] if usable else None,
            "value_status": json.dumps({"shares_outstanding": "observed" if usable else "conflicted"}),
        })
    return rows


def _merge_companyfacts(older: Mapping[str, Any], newer: Mapping[str, Any]) -> dict[str, Any]:
    """The facts of both payloads per taxonomy, concept and unit; the entity fields of the newer one. The parser
    keeps the earliest filing of each fact, so a fact both report keeps its first known date."""

    facts: dict[str, Any] = {}
    for payload in (older, newer):
        for taxonomy, concepts in (payload.get("facts") or {}).items():
            for concept, body in (concepts or {}).items():
                target = facts.setdefault(taxonomy, {}).setdefault(concept, {**body, "units": {}})
                for unit, items in (body.get("units") or {}).items():
                    target["units"].setdefault(unit, []).extend(items)
    return {**newer, "facts": facts}


def fetch_stock_fundamentals(
    cik: str, config: Mapping[str, Any], *, user_agent: str | None,
    fetch: Callable[..., Any] | None = None, sleep: Callable[[float], None] | None = None,
    provider: SecEdgarProvider | None = None,
) -> Any:
    """Keep the existing statement adapter and extract DEI from the same response.

    With ``provider`` the companyfacts come through it, so a later step of the same run can reuse its file."""
    from etf_cockpit.data import stock_sources as src

    reported: list[dict[str, Any]] = []
    number = str(cik).zfill(10)
    # a filer that moved to a new CIK (holding-company reorganisation) keeps its history on the predecessor CIK
    predecessors = [str(old).zfill(10) for old in
                    ((config.get("sources") or {}).get("sec_predecessor_ciks") or {}).get(number, [])]

    def companyfacts(which: str, url: str, agent: str) -> Any:
        if provider is not None:
            return json.loads(provider.fetch_companyfacts(which).path.read_bytes())
        return (fetch or src.http_get_json)(url.replace(f"CIK{number}", f"CIK{which}"), agent)

    def capture(url: str, agent: str) -> Any:
        payload = companyfacts(number, url, agent)
        for old in predecessors:
            payload = _merge_companyfacts(companyfacts(old, url, agent), payload)
        reported.extend(parse_reported_shares(payload, source_ref=url))
        return payload

    result = src.fetch_edgar(cik, config, user_agent=user_agent, fetch=capture, sleep=sleep or time.sleep)
    result.rows.extend(reported)
    if reported and result.status == "no_statements":
        result.status, result.reason = "ok", ""
    return result


class SecEdgarError(RuntimeError):
    """Base class for controlled SEC acquisition failures."""


class SecEdgarUnavailable(SecEdgarError):
    """The SEC endpoint could not be reached after bounded retries."""


class SecEdgarNotFound(SecEdgarError):
    """SEC has no document at this address (HTTP 404, e.g. a filer without XBRL facts): an answer, not retried."""


@dataclass(frozen=True)
class _Response:
    payload: bytes
    status: int
    headers: dict[str, str]


@dataclass(frozen=True)
class _SessionGeneration:
    """Immutable facts for one validated provider-session generation."""

    source_url: str
    sha256: str
    document_type: str
    path: Path
    retrieved_at: datetime
    provider_id: str
    media_type: str
    http_status: int
    revalidated: bool = False


_SEC_MIN_INTERVAL = 0.1  # SEC fair access: at most 10 requests per second on live requests
_MAX_DECODED_BYTES = 50_000_000  # the weekly transport's response cap, applied again to a decompressed gzip body
_RATE_LOCK = threading.RLock()
_SHARED_LAST_REQUEST: dict[Callable[[], float], float] = {}


class SecEdgarProvider:
    """Fetch SEC submissions/companyfacts using a deterministic local cache.

    ``transport`` is injectable for offline tests and may return bytes, a
    ``(bytes, status, headers)`` tuple, or an object exposing ``read``,
    ``status`` and ``headers`` like an ``urllib`` response.
    """

    BASE_URL = "https://data.sec.gov"
    MAX_AUTHORITY_LEDGER = 128

    def probe_capabilities(self) -> tuple[ProviderCapability, ...]:
        return (ProviderCapability(
            provider_id="sec_edgar",
            dataset_type="filings",
            status="unavailable",
            authority=SourceAuthority.OFFICIAL,
            configured=True,
            entitlement="keyless_public",
            rate_limit_note="probe only; no network request",
            last_success_at=None,
            error_fingerprint=None,
            secret_present=False,
            message="SEC EDGAR is keyless but optional; acquisition is explicit and no probe network call was made.",
        ),)

    def __init__(
        self,
        user_agent: str,
        *,
        cache_dir: Path,
        transport: Transport | None = None,
        timeout: float = 20.0,
        rate_limit_seconds: float = 0.1,
        max_retries: int = 1,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        reuse_companyfacts: bool = False,
    ) -> None:
        cleaned_agent = str(user_agent or "").strip()
        if not _valid_user_agent(cleaned_agent):
            raise ValueError("SEC provider requires an organisation name and a non-placeholder contact email")
        if timeout <= 0:
            raise ValueError("SEC provider timeout must be positive")
        if rate_limit_seconds < 0:
            raise ValueError("SEC provider rate limit cannot be negative")
        if max_retries < 0 or max_retries > 3:
            raise ValueError("SEC provider retries must be between 0 and 3")
        self.user_agent = cleaned_agent
        self.cache_dir = Path(cache_dir)
        self.transport = transport
        self.timeout = float(timeout)
        self.rate_limit_seconds = float(rate_limit_seconds)
        self.max_retries = int(max_retries)
        self._monotonic = monotonic
        self._sleep = sleep
        self._last_request_at: float | None = None
        self._authority_ledger: OrderedDict[tuple[str, str, str, str], _SessionGeneration] = OrderedDict()
        self._partial_sessions: OrderedDict[tuple[str, str, str], tuple[object, ...]] = OrderedDict()
        # One weekly run: a companyfacts document this provider fetched is returned again without a request.
        self._companyfacts: dict[str, RawDocument] | None = {} if reuse_companyfacts else None

    def fetch_companyfacts(
        self,
        cik: str,
        *,
        publish_guard: PublicationScopeFactory | None = None,
    ) -> RawDocument:
        cik_text = _normalise_cik(cik)
        if self._companyfacts is not None and cik_text in self._companyfacts:
            return self._companyfacts[cik_text]
        document = self._fetch(
            f"{self.BASE_URL}/api/xbrl/companyfacts/CIK{cik_text}.json",
            f"companyfacts_{cik_text}.json",
            "sec_companyfacts",
            cik_text,
            publish_guard=publish_guard,
        )
        if self._companyfacts is not None:
            self._companyfacts[cik_text] = document
        return document

    def fetch_submissions(
        self,
        cik: str,
        *,
        publish_guard: PublicationScopeFactory | None = None,
    ) -> RawDocument:
        cik_text = _normalise_cik(cik)
        document = self._fetch(
            f"{self.BASE_URL}/submissions/CIK{cik_text}.json",
            f"submissions_{cik_text}.json",
            "sec_submissions",
            cik_text,
            publish_guard=publish_guard,
        )
        return document

    def fetch_filing_document(
        self,
        url: str,
        *,
        publish_guard: PublicationScopeFactory | None = None,
    ) -> RawDocument:
        """Fetch one XML filing document (Form 3/4/5, 13F primary or information table) as raw bytes.

        Only ``https://www.sec.gov/Archives/edgar/data/<cik>/<accession>/<name>.xml`` (or ``.xsd``, a taxonomy schema
        that may embed the linkbases) is admitted. The
        payload is kept immutably under its sha256; acceptance time and identity come from the
        submissions record, never from this response, and parsing happens elsewhere.
        """
        match = _FILING_DOCUMENT_URL.fullmatch(str(url or ""))
        if match is None:
            raise ValueError("SEC filing document URL must be a www.sec.gov Archives XML document")
        response = self._get_document(url, "application/xml")
        payload = response.payload
        if not payload.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"<"):
            raise ValueError("SEC filing document is not XML")
        payload_sha = _sha256(payload)
        path = self.cache_dir / "filings" / f"{match.group('accession')}_{match.group('name')}_{payload_sha[:16]}.{match.group('ext')}"
        with publication_scope(publish_guard):
            if path.is_file():
                if _sha256(path.read_bytes()) != payload_sha:
                    raise ValueError("SEC immutable raw payload checksum mismatch")
            else:
                atomic_write_bytes(path, payload, lambda candidate: None)
        return RawDocument(
            path, url, datetime.now(timezone.utc), payload_sha, "sec_edgar", "sec_filing_document",
            "application/xml", response.status,
        )

    def fetch_filing_index(self, cik: str, accession: str) -> list[str]:
        """File names of one filing folder (its ``index.json``); not cached, a filing is read once (fix 5)."""
        cik_text = _normalise_cik(cik)
        if _ACCESSION.fullmatch(str(accession or "")) is None:
            raise ValueError("SEC accession must look like 0000000000-00-000000")
        url = f"https://www.sec.gov/Archives/edgar/data/{int(cik_text)}/{accession.replace('-', '')}/index.json"
        payload = _parse_json(self._get_document(url, "application/json").payload)
        return [str(item.get("name")) for item in (payload.get("directory") or {}).get("item") or () if isinstance(item, Mapping)]

    def _get_document(self, url: str, accept: str) -> _Response:
        """One rate-limited, retried GET under the declared User-Agent; any non-2xx is an error."""
        headers = {"User-Agent": self.user_agent, "Accept": accept}
        for attempt in range(self.max_retries + 1):
            self._respect_rate_limit()
            try:
                response = self._request(url, headers)
                if response.status == 429 or response.status >= 500:
                    raise SecEdgarUnavailable(f"SEC endpoint returned HTTP {response.status}")
            except (HTTPError, URLError, TimeoutError, OSError, SecEdgarUnavailable) as exc:
                if attempt >= self.max_retries:
                    raise SecEdgarUnavailable(f"SEC request unavailable after {attempt + 1} attempt(s)") from exc
                self._sleep(min(2.0, 0.25 * (2**attempt)))
                continue
            break
        if response.status < 200 or response.status >= 300:
            raise SecEdgarError(f"SEC endpoint returned HTTP {response.status}")
        return response

    def fetch_full_submission(
        self,
        cik: str,
        accession: str,
        *,
        publish_guard: PublicationScopeFactory | None = None,
    ) -> RawDocument:
        """Return the SEC full-submission ``.txt`` of one filing, from the local cache first.

        A stored submission is returned without any request, so it stays readable with the network
        denied; an uncached one is fetched once (declared User-Agent, shared rate limit) and kept
        immutably under its sha256. Identity is checked against the header's accession number.
        """
        url, accession_text, stored, payload, status = self._full_submission(cik, accession)
        if stored is not None:
            return stored
        payload_sha = _sha256(payload)
        path = self.cache_dir / "filings" / _submission_name(accession_text, payload_sha)
        with publication_scope(publish_guard):
            atomic_write_bytes(path, payload, lambda candidate: None)
        return RawDocument(path, url, datetime.fromtimestamp(path.stat().st_mtime, timezone.utc), payload_sha, "sec_edgar", "sec_full_submission",
                           "text/plain", status)

    def read_full_submission(self, cik: str, accession: str) -> bytes:
        """The bytes of ``fetch_full_submission`` (a stored one without a request), but an uncached one is never written."""
        return self._full_submission(cik, accession)[3]

    def _full_submission(self, cik: str, accession: str) -> tuple[str, str, RawDocument | None, bytes, int]:
        """(url, accession, stored document or None, payload, HTTP status): the cache first, else one checked request."""
        cik_text = _normalise_cik(cik)
        accession_text = str(accession or "")
        if not _ACCESSION.fullmatch(accession_text):
            raise ValueError("SEC accession must look like 0000000000-00-000000")
        url = f"https://www.sec.gov/Archives/edgar/data/{int(cik_text)}/{accession_text}.txt"
        stored = sorted((self.cache_dir / "filings").glob(f"{accession_text}_submission_*.txt"))
        for path in stored:
            payload = path.read_bytes()
            if path.name == _submission_name(accession_text, _sha256(payload)):
                return url, accession_text, RawDocument(path, url, datetime.fromtimestamp(path.stat().st_mtime, timezone.utc),
                                                        _sha256(payload), "sec_edgar", "sec_full_submission", "text/plain", 200), payload, 200
        response = self._get_document(url, "text/plain")
        payload = response.payload
        if re.search(rb"ACCESSION NUMBER:\s*" + accession_text.encode(), payload[:4096]) is None:
            raise ValueError("SEC full submission does not carry the requested accession number")
        return url, accession_text, None, payload, response.status

    def import_submissions(
        self,
        identity: Any,
        *,
        import_cache_dir: Path,
        **kwargs: Any,
    ) -> Any:
        """Acquire and import submissions through one provider-owned seam.

        The returned import may expose the live official document in memory,
        but the durable manifest is always local/manual.  A caller cannot
        reproduce the provider-owned session generation required by the importer.
        """

        from etf_cockpit.application.sec_submissions_import import _import_provider_submissions

        cik = _normalise_cik(getattr(identity, "cik", ""))
        document = self._fetch(
            f"{self.BASE_URL}/submissions/CIK{cik}.json",
            f"submissions_{cik}.json",
            "sec_submissions",
            cik,
            publish_guard=kwargs.get("publish_guard"),
        )
        return _import_provider_submissions(self, document, identity, cache_dir=import_cache_dir, **kwargs)

    fetch_and_import_submissions = import_submissions

    def import_submissions_bulk(
        self,
        identity: Any,
        *,
        import_cache_dir: Path,
        cache_only: bool = False,
        **kwargs: Any,
    ) -> Any:
        """Acquire the submissions archive and import its selected member."""

        from etf_cockpit.application.sec_submissions_import import _import_provider_submissions
        from etf_cockpit.data.sec_edgar_bulk import fetch_bulk

        document = fetch_bulk(self, "submissions", cache_only=cache_only, publish_guard=kwargs.get("publish_guard"))
        return _import_provider_submissions(self, document, identity, cache_dir=import_cache_dir, **kwargs)

    def import_companyfacts_bulk(
        self, identities: Any, *, import_cache_dir: Path,
        facts_destination: Path, inventory_destination: Path,
        cache_only: bool = False, publish_guard: PublicationScopeFactory | None = None,
    ) -> Any:
        """Acquire and import companyfacts through one provider-owned session."""
        from etf_cockpit.application.sec_bulk_import import _import_provider_companyfacts_bulk

        document = self.fetch_companyfacts_bulk(cache_only=cache_only, publish_guard=publish_guard)
        return _import_provider_companyfacts_bulk(
            self, document, identities, cache_dir=import_cache_dir,
            facts_destination=facts_destination, inventory_destination=inventory_destination,
            publish_guard=publish_guard,
        )

    def fetch_companyfacts_bulk(
        self,
        *,
        publish_guard: PublicationScopeFactory | None = None,
        cache_only: bool = False,
    ) -> RawDocument:
        """Explicitly acquire the SEC companyfacts bulk ZIP."""

        from etf_cockpit.data.sec_edgar_bulk import fetch_bulk

        return fetch_bulk(self, "companyfacts", publish_guard=publish_guard, cache_only=cache_only)

    def fetch_submissions_bulk(
        self,
        *,
        publish_guard: PublicationScopeFactory | None = None,
        cache_only: bool = False,
    ) -> RawDocument:
        """Explicitly acquire the SEC submissions bulk ZIP."""

        from etf_cockpit.data.sec_edgar_bulk import fetch_bulk

        return fetch_bulk(self, "submissions", publish_guard=publish_guard, cache_only=cache_only)

    def _ledger_key(self, document: RawDocument) -> tuple[str, str, str, str]:
        return (document.source_url, document.sha256, document.document_type, str(document.path.absolute()))

    def _session_generation_matches(self, document: RawDocument, *, allow_revalidated: bool = False) -> bool:
        key = self._ledger_key(document)
        generation = self._authority_ledger.get(key)
        if generation is None:
            return False
        if (
            generation.source_url != document.source_url
            or generation.sha256 != document.sha256
            or generation.document_type != document.document_type
            or generation.path != document.path.absolute()
            or generation.retrieved_at != document.retrieved_at
            or generation.provider_id != document.provider_id
            or generation.media_type != document.media_type
            or (
                document.http_status != generation.http_status
                and not ((allow_revalidated or generation.revalidated) and document.http_status == 304)
            )
        ):
            return False
        try:
            if not document.path.is_file():
                return False
            digest = hashlib.sha256()
            with document.path.open("rb") as source:
                for chunk in iter(lambda: source.read(1024 * 1024), b""):
                    digest.update(chunk)
            if digest.hexdigest() != document.sha256:
                return False
        except OSError:
            return False
        self._authority_ledger.move_to_end(key)
        return True

    def _remember_partial_session(self, dataset: str, source_url: str, generation: str, state: tuple[object, ...]) -> None:
        key = (str(dataset), str(source_url), str(generation))
        self._partial_sessions[key] = state
        self._partial_sessions.move_to_end(key)
        while len(self._partial_sessions) > self.MAX_AUTHORITY_LEDGER:
            self._partial_sessions.popitem(last=False)

    def _has_partial_session(self, dataset: str, source_url: str, generation: str, state: tuple[object, ...]) -> bool:
        key = (str(dataset), str(source_url), str(generation))
        if self._partial_sessions.get(key) != state:
            return False
        self._partial_sessions.move_to_end(key)
        return True

    def _forget_partial_session(self, dataset: str, source_url: str, generation: str) -> None:
        self._partial_sessions.pop((str(dataset), str(source_url), str(generation)), None)

    def _request_bulk_stream(self, url: str, headers: dict[str, str]) -> Any:
        """Return a response with bounded ``read(size)`` access for bulk ZIPs."""

        if self.transport is not None:
            return self.transport(url, headers)
        request = Request(url, headers=headers)
        try:
            return urlopen(request, timeout=self.timeout)
        except HTTPError as exc:
            if exc.code == 304:
                # Keep geturl(): redirects on error responses need the same
                # endpoint admission check as ordinary streamed responses.
                return exc
            raise

    def _fetch(
        self,
        url: str,
        filename: str,
        document_type: str,
        expected_cik: str,
        *,
        publish_guard: PublicationScopeFactory | None = None,
    ) -> RawDocument:
        cache_path = self.cache_dir / filename
        metadata_path = cache_path.with_name(f"{cache_path.name}.meta.json")
        metadata = _read_metadata(metadata_path)
        headers = {"User-Agent": self.user_agent, "Accept": "application/json"}
        same_session = False
        if cache_path.is_file():
            cached_sha = str(metadata.get("sha256") or "")
            cached_path = _immutable_cache_path(cache_path, cached_sha) if re.fullmatch(r"[0-9a-f]{64}", cached_sha) else cache_path
            try:
                cached_time = _retrieved_at(metadata)
                cached_status = int(metadata.get("status", 200))
            except (TypeError, ValueError):
                cached_time, cached_status = None, 200
            cached_document = RawDocument(cached_path, url, cached_time, cached_sha, "sec_edgar", document_type, "application/json", cached_status) if cached_path.is_file() and cached_time is not None else None
            same_session = cached_document is not None and self._session_generation_matches(cached_document)
            if same_session and metadata.get("etag"):
                headers["If-None-Match"] = str(metadata["etag"])
            if same_session and metadata.get("last_modified"):
                headers["If-Modified-Since"] = str(metadata["last_modified"])

        last_error: Exception | None = None
        attempt_limit = self.max_retries + 1
        attempt = 0
        cold_304_retried = False
        while attempt < attempt_limit:
            self._respect_rate_limit()
            try:
                response = self._request(url, headers)
                if response.status == 304:
                    if not same_session:
                        if not cold_304_retried:
                            cold_304_retried = True
                            attempt_limit = max(attempt_limit, 2)
                            headers.pop("If-None-Match", None)
                            headers.pop("If-Modified-Since", None)
                            attempt += 1
                            continue
                        raise ValueError("SEC returned 304 without a provider-owned session proof")
                    cached_payload = cache_path.read_bytes()
                    cached_sha = _sha256(cached_payload)
                    expected_sha = str(metadata.get("sha256") or "").strip().lower()
                    if expected_sha and cached_sha != expected_sha:
                        raise ValueError("SEC cached payload checksum mismatch")
                    _validate_identity(_parse_json(cached_payload), expected_cik)
                    retrieved_at = _retrieved_at(metadata)
                    immutable_path = _immutable_cache_path(cache_path, cached_sha)
                    with publication_scope(publish_guard):
                        _ensure_immutable_payload(immutable_path, cached_payload, expected_cik)
                    document = RawDocument(
                        immutable_path,
                        url,
                        retrieved_at,
                        cached_sha,
                        "sec_edgar",
                        document_type,
                        "application/json",
                        304,
                    )
                    if not self._session_generation_matches(document, allow_revalidated=True):
                        raise ValueError("SEC returned 304 without a provider-owned session proof")
                    revalidated = RawDocument(immutable_path, url, document.retrieved_at, cached_sha, "sec_edgar", document_type, "application/json", 304)
                    return revalidated
                if response.status == 429 or response.status >= 500:
                    raise SecEdgarUnavailable(f"SEC endpoint returned HTTP {response.status}")
                if response.status < 200 or response.status >= 300:
                    raise SecEdgarError(f"SEC endpoint returned HTTP {response.status}")
                payload = response.payload
                parsed = _parse_json(payload)
                _validate_identity(parsed, expected_cik)
                payload_sha = _sha256(payload)
                immutable_path = _immutable_cache_path(cache_path, payload_sha)
                with publication_scope(publish_guard):
                    _ensure_immutable_payload(immutable_path, payload, expected_cik)
                # Validation happens before replacement, so malformed/wrong-entity
                # responses cannot corrupt an already-good local cache.
                with publication_scope(publish_guard):
                    atomic_write_bytes(cache_path, payload, lambda candidate: _validate_json_file(candidate, expected_cik))
                retrieved_at = datetime.now(timezone.utc)
                next_metadata = {
                    "schema_version": 1,
                    "source_url": url,
                    "retrieved_at": retrieved_at.isoformat(),
                    "sha256": payload_sha,
                    "raw_path": str(immutable_path),
                    "status": response.status,
                    "etag": response.headers.get("ETag", ""),
                    "last_modified": response.headers.get("Last-Modified", ""),
                }
                with publication_scope(publish_guard):
                    atomic_write_json(metadata_path, next_metadata)
                document = RawDocument(
                    immutable_path,
                    url,
                    retrieved_at,
                    next_metadata["sha256"],
                    "sec_edgar",
                    document_type,
                    "application/json",
                    response.status,
                )
                key = self._ledger_key(document)
                self._authority_ledger[key] = _SessionGeneration(
                    document.source_url, document.sha256, document.document_type, document.path.absolute(),
                    document.retrieved_at, document.provider_id, document.media_type, document.http_status,
                )
                self._authority_ledger.move_to_end(key)
                while len(self._authority_ledger) > self.MAX_AUTHORITY_LEDGER:
                    self._authority_ledger.popitem(last=False)
                return document
            except (HTTPError, URLError, TimeoutError, OSError, SecEdgarUnavailable) as exc:
                if isinstance(exc, HTTPError) and exc.code == 404:
                    raise SecEdgarNotFound("SEC has no document at this address (HTTP 404)") from exc
                last_error = exc
                if attempt >= attempt_limit - 1:
                    raise SecEdgarUnavailable(f"SEC request unavailable after {attempt + 1} attempt(s)") from exc
                self._sleep(min(2.0, 0.25 * (2**attempt)))
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError, TypeError) as exc:
                # A bad payload is not retried and never replaces the cache.
                raise ValueError(f"SEC response JSON validation failed: {exc}") from exc
            attempt += 1
        raise SecEdgarUnavailable("SEC request unavailable") from last_error

    def _request(self, url: str, headers: dict[str, str]) -> _Response:
        headers = {**headers, "Accept-Encoding": "gzip"}  # a smaller download; every caller still gets the plain bytes
        if self.transport is not None:
            return _decoded(_normalise_response(self.transport(url, headers)))
        request = Request(url, headers=headers)
        try:
            with urlopen(request, timeout=self.timeout) as response:
                return _decoded(_Response(response.read(), int(response.status), _headers_dict(response.headers)))
        except HTTPError as exc:
            if exc.code == 304:
                return _Response(b"", 304, _headers_dict(exc.headers))
            raise

    def _respect_rate_limit(self) -> None:
        # SEC limits per client, not per provider object: every instance on the same clock shares
        # one last-request time, and the check-and-sleep is serialised across threads.
        interval = self.rate_limit_seconds if self.transport is not None else max(self.rate_limit_seconds, _SEC_MIN_INTERVAL)
        with _RATE_LOCK:
            now = self._monotonic()
            last = _SHARED_LAST_REQUEST.get(self._monotonic, self._last_request_at)
            if last is not None:
                remaining = interval - (now - last)
                if remaining > 0:
                    self._sleep(remaining)
                    now = self._monotonic()
            self._last_request_at = now
            _SHARED_LAST_REQUEST[self._monotonic] = now


_ACCESSION = re.compile(r"[0-9]{10}-[0-9]{2}-[0-9]{6}")


def _submission_name(accession: str, payload_sha: str) -> str:
    return f"{accession}_submission_{payload_sha[:16]}.txt"


def _normalise_cik(value: object) -> str:
    text = str(value or "").strip().upper().removeprefix("CIK")
    if not text.isdigit() or len(text) > 10:
        raise ValueError("SEC CIK must contain one to ten digits")
    number = int(text)
    if number <= 0:
        raise ValueError("SEC CIK must be positive")
    return text.zfill(10)


def _valid_user_agent(value: str) -> bool:
    match = re.search(r"(?P<email>[^\s@]+@[^\s@]+\.[^\s@]+)$", value)
    if match is None:
        return False
    organisation = value[: match.start()].strip()
    email = match.group("email")
    local, domain = email.rsplit("@", 1)
    domain = domain.lower()
    if len(organisation) < 3 or not re.search(r"[A-Za-z]", organisation):
        return False
    reserved_domains = {"example.com", "example.net", "example.org"}
    if domain in reserved_domains or domain.endswith((".invalid", ".example", ".test", ".localhost")):
        return False
    reserved_domains = ("example.com", "example.net", "example.org")
    if domain in reserved_domains or any(domain.endswith(f".{reserved}") for reserved in reserved_domains):
        return False
    if local.startswith(".") or local.endswith(".") or ".." in local:
        return False
    labels = domain.split(".")
    if len(labels) < 2 or not all(re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label) for label in labels):
        return False
    if not re.fullmatch(r"[A-Za-z]{2,63}", labels[-1]):
        return False
    return True


def _normalise_response(value: Any) -> _Response:
    if isinstance(value, (bytes, bytearray)):
        return _Response(bytes(value), 200, {})
    if isinstance(value, tuple) and len(value) == 3:
        payload, status, headers = value
        return _Response(bytes(payload or b""), int(status), _headers_dict(headers))
    if hasattr(value, "read"):
        payload = value.read()
        return _Response(bytes(payload), int(getattr(value, "status", 200)), _headers_dict(getattr(value, "headers", {})))
    raise TypeError("SEC transport must return bytes, response tuple or response object")


def _decoded(response: _Response) -> _Response:
    """A 2xx gzip body decompressed in a bounded stream, refused past the size cap or when cut short; others unchanged."""
    encoding = next((value for key, value in response.headers.items() if key.lower() == "content-encoding"), "")
    if encoding.strip().lower() != "gzip" or not 200 <= response.status < 300:
        return response
    decoder = zlib.decompressobj(zlib.MAX_WBITS | 16)
    try:
        payload = decoder.decompress(response.payload, _MAX_DECODED_BYTES + 1)
    except zlib.error as exc:
        raise ValueError("SEC gzip response is corrupt") from exc
    if len(payload) > _MAX_DECODED_BYTES:
        raise ValueError("SEC response is above the size cap after decompression")
    if not decoder.eof or decoder.unused_data:
        raise ValueError("SEC gzip response is truncated or has trailing data")
    return _Response(payload, response.status, response.headers)


def _parse_json(payload: bytes) -> dict[str, Any]:
    parsed = json.loads(payload.decode("utf-8"))
    if not isinstance(parsed, dict):
        raise ValueError("SEC response JSON must be an object")
    return parsed


def _validate_identity(payload: dict[str, Any], expected_cik: str) -> None:
    supplied = [payload[key] for key in ("cik", "cik_str") if key in payload and payload[key] is not None]
    if not supplied:
        raise ValueError("SEC response is missing CIK identity")
    try:
        normalised = {_normalise_cik(value) for value in supplied}
    except ValueError as exc:
        raise ValueError("SEC response contains an invalid CIK identity") from exc
    if len(normalised) > 1:
        raise ValueError("SEC response cik and cik_str disagree")
    actual_cik = next(iter(normalised))
    if actual_cik != expected_cik:
        raise ValueError(f"SEC response CIK {actual_cik} does not match requested CIK {expected_cik}")


def _validate_json_file(path: Path, expected_cik: str) -> None:
    _validate_identity(_parse_json(path.read_bytes()), expected_cik)


def _read_metadata(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _immutable_cache_path(cache_path: Path, payload_sha: str) -> Path:
    return cache_path.with_name(f"{cache_path.stem}_{payload_sha[:16]}{cache_path.suffix}")


def _ensure_immutable_payload(path: Path, payload: bytes, expected_cik: str) -> None:
    if path.is_file():
        existing = path.read_bytes()
        if _sha256(existing) != _sha256(payload):
            raise ValueError("SEC immutable raw payload checksum mismatch")
        _validate_identity(_parse_json(existing), expected_cik)
        return
    atomic_write_bytes(path, payload, lambda candidate: _validate_json_file(candidate, expected_cik))


def _retrieved_at(metadata: Mapping[str, Any]) -> datetime:
    value = metadata.get("retrieved_at")
    if not isinstance(value, str) or not value.strip():
        raise ValueError("SEC cached metadata retrieved_at is missing")
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise ValueError("SEC cached metadata retrieved_at is invalid") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("SEC cached metadata retrieved_at must be timezone-aware")
    # Preserve the persisted aware instant and its original offset; 304 is a
    # revalidation, not a new acquisition timestamp.
    return parsed


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()
