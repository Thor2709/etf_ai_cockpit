"""Research report export with a grounding check (INT-26).

Every metric is rendered by ``format_metric``. A verified SEC excerpt needs a complete filing scope and
the exact text of a stored citation. Free-form claims and supplied metric values remain drafts.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
import html
from pathlib import Path
import re

from etf_cockpit.analysis.stock_metrics import Metric
from etf_cockpit.application.stock_views import format_metric
from etf_cockpit.core.atomic_io import atomic_write_bytes
from etf_cockpit.data import document_chunks


@dataclass(frozen=True)
class Claim:
    text: str
    chunk_id: str
    document_sha256: str


@dataclass(frozen=True)
class ResearchReport:
    title: str
    as_of: str  # UTC, the same text form as ``DocumentChunk.known_at``
    metrics: tuple[Metric, ...]
    claims: tuple[Claim, ...]
    commentary: str = ""
    currency: str | None = None
    filing_scope: document_chunks.FilingScope | None = None


def build_research_report(
    title: str,
    as_of: str,
    metrics: Sequence[Metric],
    claims: Sequence[Claim] = (),
    *,
    commentary: str = "",
    currency: str | None = None,
    filing_scope: document_chunks.FilingScope | None = None,
) -> ResearchReport:
    as_of = document_chunks._utc(as_of)
    keys = [metric.key for metric in metrics]
    if len(set(keys)) != len(keys):
        raise ValueError("metric keys must be unique")
    if not all(claim.chunk_id and claim.document_sha256 for claim in claims):
        raise ValueError("every claim needs a chunk_id and document_sha256")
    return ResearchReport(title, as_of, tuple(metrics), tuple(claims), commentary, currency, filing_scope)


def render_markdown(report: ResearchReport) -> str:
    lines = [f"# {_md(report.title)}", "", f"As of {report.as_of}", "", "## Supplied metrics (draft)", ""]
    for metric in report.metrics:
        lines.append(f"- {_md(metric.label)}: {_metric_token(report, metric, False)} {_md(_detail(metric))}".rstrip())
    lines += ["", f"## {_claim_heading(report)}", ""]
    lines += [f"- {_md(claim.text)} {_claim_token(claim, False)}" for claim in report.claims]
    if report.commentary:
        lines += ["", "## Commentary (model text, not numeric evidence)", "", f"> {_md(report.commentary)}"]
    return "\n".join(lines) + "\n"


def render_html(report: ResearchReport) -> str:
    esc = html.escape
    numbers = "".join(
        f"<li>{esc(metric.label)}: {_metric_token(report, metric, True)} <small>{esc(_detail(metric))}</small></li>"
        for metric in report.metrics
    )
    claims = "".join(f"<li>{esc(claim.text)} {_claim_token(claim, True)}</li>" for claim in report.claims)
    commentary = (
        f"<section class=\"commentary\"><h2>Commentary (model text, not numeric evidence)</h2><p>{esc(report.commentary)}</p></section>"
        if report.commentary else ""
    )
    return (
        f"<!doctype html><html><head><meta charset=\"utf-8\"><title>{esc(report.title)}</title></head><body>"
        f"<h1>{esc(report.title)}</h1><p>As of {esc(report.as_of)}</p>"
        f"<h2>Supplied metrics (draft)</h2><ul>{numbers}</ul>"
        f"<h2>{esc(_claim_heading(report))}</h2><ul>{claims}</ul>{commentary}</body></html>\n"
    )


def check_grounding(report: ResearchReport, rendered: str, chunk_store: Path, *, html: bool = False) -> dict[str, object]:
    """Check rendering, citation identity and time, and the exact text of any verified SEC excerpts."""

    reasons = []
    try:
        as_of = document_chunks._utc(report.as_of)
    except ValueError as exc:
        as_of = None
        reasons.append(f"report as_of is not a time with a time zone: {exc}")
    tokens = [_metric_token(report, metric, html) for metric in report.metrics] + [_claim_token(claim, html) for claim in report.claims]
    for token, expected in Counter(tokens).items():
        if rendered.count(token) != expected:
            reasons.append(f"rendered text does not contain {token!r} exactly {expected} time(s)")
    scope = report.filing_scope
    if scope is not None and (not all((scope.form, scope.accession, scope.period_end)) or not report.claims):
        reasons.append("verified excerpts require an issuer, form, accession, reporting period and citation")
    if scope is not None and rendered != (render_html(report) if html else render_markdown(report)):
        reasons.append("rendered SEC report does not match the checked excerpts")
    for claim in report.claims:
        chunk = document_chunks.resolve(chunk_store, claim.chunk_id, claim.document_sha256)
        if chunk is None:
            reasons.append(f"citation {claim.chunk_id} does not resolve")
        elif as_of is not None and max(chunk.published_at, chunk.known_at) > as_of:
            reasons.append(f"citation {claim.chunk_id} was known after the report date")
        elif scope is not None and not scope.matches(chunk.filing_scope):
            reasons.append(f"citation {claim.chunk_id} does not match the selected SEC filing")
        elif scope is not None and (as_of is None or chunk.available_at is None or chunk.available_at > as_of):
            reasons.append(f"citation {claim.chunk_id} was unavailable locally at the report date")
        elif scope is not None and claim.text != chunk.text:
            reasons.append(f"citation {claim.chunk_id} does not contain the exact claimed excerpt")
    return {"status": "failed" if reasons else "ok", "reasons": reasons}


def write_report(report: ResearchReport, destination: Path, chunk_store: Path) -> dict[str, object]:
    """Write Markdown, or HTML for a ``.html`` destination, only when the grounding check passes."""

    as_html = destination.suffix.lower() == ".html"
    rendered = render_html(report) if as_html else render_markdown(report)
    grounding = check_grounding(report, rendered, chunk_store, html=as_html)
    if grounding["status"] != "ok":
        return {"status": "unavailable", "reasons": grounding["reasons"]}
    result = atomic_write_bytes(destination, rendered.encode("utf-8"), lambda path: path.read_bytes().decode("utf-8"))
    return {"status": "written", "path": str(result.destination), "sha256": result.sha256}


def export_commentary_report(commentary: str, generated_at: str, *, root: Path) -> dict[str, object]:
    """INT-26: write local model commentary as a grounded Markdown report under ``root/data/reports``."""

    report = build_research_report("Local model audit commentary", generated_at, (), commentary=commentary)
    stamp = re.sub(r"[^0-9TZ]", "", report.as_of)
    data = Path(root) / "data"
    return write_report(report, data / "reports" / f"research_report_{stamp}.md", data / document_chunks.CHUNK_STORE_NAME)


def _metric_token(report: ResearchReport, metric: Metric, as_html: bool) -> str:
    value = format_metric(metric, report.currency)
    if as_html:
        return f"<span data-metric=\"{html.escape(metric.key)}\">{html.escape(value)}</span>"
    return f"**{value}** `metric:{metric.key}`"


def _claim_token(claim: Claim, as_html: bool) -> str:
    if as_html:
        return f"<cite data-chunk=\"{html.escape(claim.chunk_id)}\">{html.escape(claim.chunk_id)}</cite>"
    return f"`cite:{claim.chunk_id}`"


def _claim_heading(report: ResearchReport) -> str:
    scope = report.filing_scope
    if scope is None:
        return "Draft claims (citation links only)"
    return f"Verified SEC excerpts · CIK {scope.issuer_cik} · {scope.form} · {scope.accession} · {scope.period_end}"


def _detail(metric: Metric) -> str:
    parts = [metric.basis, metric.as_of, metric.source, None if metric.available else (metric.reason or metric.status)]
    return "(" + ", ".join(part for part in parts if part) + ")" if any(parts) else ""


def _md(text: str) -> str:
    """One line with Markdown and marker characters escaped, so untrusted text cannot forge a number or citation."""

    return re.sub(r"([\\`*_\[\]<>#|])", r"\\\1", " ".join(str(text).split()))
