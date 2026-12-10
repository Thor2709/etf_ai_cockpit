"""Small, fail-closed ESEF/iXBRL report-package parser.

The parser deliberately extracts only facts that are present in the retained
XHTML instance.  Taxonomy validation is optional (Arelle is imported lazily)
and never promotes an extension concept to an IFRS canonical metric.
"""

from __future__ import annotations

import importlib.util
import io
import json
import logging
import multiprocessing
import queue
import re
import time
import zipfile
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

try:  # The parser remains usable in the base install without parser extras.
    from defusedxml import ElementTree
except ImportError:  # pragma: no cover - exercised in the base test environment
    from xml.etree import ElementTree  # noqa: S405

from etf_cockpit.parsers.contracts import ParseResult, ParseWarning, _sha256_file


MAX_UNCOMPRESSED_BYTES = 250 * 1024 * 1024
MAX_MEMBER_BYTES = 100 * 1024 * 1024
PARSER_VERSION = "1.1"
_NON_XBRL_SUFFIXES = frozenset({".pdf", ".jpg", ".jpeg", ".png", ".gif", ".svg", ".ico", ".css", ".txt", ".js", ".woff", ".woff2", ".ttf", ".otf"})
_ALLOWED_MEMBER_SUFFIXES = frozenset({".json", ".xhtml", ".html", ".xml", ".xsd", ".css", ".jpg", ".jpeg", ".png", ".gif", ".svg", ".txt"})


DECODED = "decoded"
NOT_APPLICABLE = "not_applicable"  # a text fact has no number to decode
UNAVAILABLE = "unavailable"  # number not decodable with certainty, unit not verified, or a conflicting duplicate


@dataclass(frozen=True)
class XbrlFact:
    entity_lei: str
    concept: str
    value: str
    unit: str | None
    decimals: str | None
    context_id: str | None
    period_start: str | None
    period_end: str | None
    source_location: str
    mapping_status: str
    context_dimensions: tuple[tuple[str, str], ...] = ()
    namespace: str | None = None
    consolidation_scope: str | None = None
    is_numeric: bool = True
    unit_resolved: bool = False  # the fact's unitRef has a unit definition whose measures are all verified by QName and namespace
    decode_status: str = DECODED


# Diluted per-share items (INT-03): the statement-facts import marks a stored fact of these concepts as verified only when
# the parser decoded its number (format, scale, sign) and resolved its unit definition; the fundamentals reader needs the mark.
DILUTED_PER_SHARE_CONCEPTS = frozenset({"DilutedEarningsLossPerShare", "AdjustedWeightedAverageShares"})
PER_SHARE_VERIFIED = "numeric_decoded_unit_resolved"

_IFRS_MAPPING = {
    "Revenue": "revenue",
    "ProfitLoss": "profit_loss",
    "Assets": "assets",
    "Equity": "equity_including_nci",
    "EquityAttributableToOwnersOfParent": "equity",
    "NetIncomeLoss": "net_income",
    "CashAndCashEquivalents": "cash",
    "InterestIncome": "interest_income",
    "InterestExpense": "interest_expense",
    "InterestRevenueExpense": "net_interest_income",
    "FeeAndCommissionIncome": "fee_income",
    "FeeAndCommissionExpense": "fee_expense",
    "OperatingExpense": "operating_expenses",
    "OperatingExpenseExcludingCostOfSales": "operating_expenses",
    "ImpairmentLossOnFinancialAssets": "impairment_losses_on_loans",
    "LoansAndAdvancesToCustomers": "loans_to_customers",
    "DepositsFromCustomers": "deposits_from_customers",
    "ProfitLossAttributableToOwnersOfParent": "net_income_attributable_to_owners",
    "IssuedCapital": "issued_capital",
    "SharePremium": "share_premium",
    "OtherReserves": "other_reserves",
    "RetainedEarnings": "retained_earnings",
    "NumberOfSharesOutstanding": "shares_outstanding",
    "WeightedAverageShares": "weighted_average_shares",
    "WeightedAverageNumberOfOrdinarySharesOutstandingBasic": "weighted_average_shares",
    "TreasuryShares": "treasury_shares",
}
_IFRS_PREFIXES = frozenset({"ifrs-full", "ifrs"})
_IFRS_FULL_NAMESPACE = re.compile(r"https?://xbrl\.ifrs\.org/taxonomy/(?:\d{4}-\d{2}-\d{2}/)?ifrs-full/?")


def is_ifrs_full_namespace(namespace: str | None) -> bool:
    """Exact IFRS full-taxonomy namespace; an extension that merely contains "ifrs" is not IFRS."""

    return bool(namespace) and _IFRS_FULL_NAMESPACE.fullmatch(str(namespace).strip()) is not None


def parse_esef_package(path: Path) -> ParseResult[XbrlFact]:
    """Parse a local ESEF ``.xbri``/ZIP package without extracting it to disk."""

    source_sha = _safe_sha(path)
    warnings: list[ParseWarning] = []
    try:
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
            unsafe = [info.filename for info in infos if _unsafe_name(info.filename)]
            if unsafe:
                return _failure(source_sha, "unsafe_archive", "ESEF package contains traversal, absolute or backslash paths")
            # Non-XBRL members (PDF, images, fonts, scripts, stylesheets, HTML viewer pages) are never read, so they do not
            # count towards the size limits; the limits stay on every member that is or could be XBRL / iXBRL.
            sized = [info for info in infos if not _is_non_xbrl_member(info.filename)]
            total_size = sum(max(0, info.file_size) for info in sized)
            if total_size > MAX_UNCOMPRESSED_BYTES or any(info.file_size > MAX_MEMBER_BYTES for info in sized):
                return _failure(source_sha, "archive_too_large", "ESEF package exceeds the uncompressed size limit")
            names = [info.filename for info in infos]
            unsupported = [
                name
                for name in names
                if not name.endswith("/")
                and Path(name).suffix
                and Path(name).suffix.lower() not in _ALLOWED_MEMBER_SUFFIXES
                and not _is_non_xbrl_member(name)
            ]
            if unsupported:
                return _failure(source_sha, "unsupported_member", "ESEF package contains unsupported member types")
            report_package = _first_member(names, "reportpackage.json")
            if report_package is None:
                catalog_suffix = "meta-inf/catalog.xml"
                taxonomy_suffix = "meta-inf/taxonomypackage.xml"
                catalog_roots = {
                    name[:-len(catalog_suffix)].lower()
                    for name in names
                    if name.lower().endswith(catalog_suffix)
                }
                taxonomy_roots = {
                    name[:-len(taxonomy_suffix)].lower()
                    for name in names
                    if name.lower().endswith(taxonomy_suffix)
                }
                layout_roots = catalog_roots & taxonomy_roots
                xhtml_name = next(
                    (
                        name
                        for name in names
                        for root in layout_roots
                        if name.lower().startswith(f"{root}reports/")
                        and "/" not in name[len(root) + len("reports/"):]
                        and name.lower().endswith((".xhtml", ".html"))
                    ),
                    None,
                )
                if xhtml_name is None:
                    return _failure(
                        source_sha,
                        "unsupported_package",
                        "ESEF package lacks reportPackage.json or the catalog/taxonomy/report layout",
                    )
                metadata: dict[str, object] = {}
            else:
                # as before HDP2: the first .xhtml/.html member, now preferring one under reports/ (a viewer page can come first)
                candidates = [name for name in names if name.lower().endswith((".xhtml", ".html"))]
                xhtml_name = next((name for name in candidates if "reports/" in name.lower()), candidates[0] if candidates else None)
                if xhtml_name is None:
                    return _failure(source_sha, "unsupported_package", "ESEF package lacks an XHTML report")
                try:
                    metadata = json.loads(archive.read(report_package).decode("utf-8"))
                except (KeyError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                    return _failure(source_sha, "malformed_archive", f"Could not parse ESEF package metadata: {type(exc).__name__}")
                if not isinstance(metadata, dict):
                    return _failure(source_sha, "malformed_archive", "ESEF reportPackage.json must contain an object")
            if not any(name.lower().endswith("taxonomypackage.xml") for name in names):
                warnings.append(ParseWarning("missing_taxonomy_package", "ESEF taxonomyPackage.xml is missing; facts remain retained with bounded local parsing", "warning", report_package))
            report_info = archive.getinfo(xhtml_name)
            if _is_non_xbrl_member(xhtml_name) and (  # a report outside reports/ was left out of the sums above: count it now
                report_info.file_size > MAX_MEMBER_BYTES or total_size + max(0, report_info.file_size) > MAX_UNCOMPRESSED_BYTES
            ):
                return _failure(source_sha, "archive_too_large", "ESEF package exceeds the uncompressed size limit")
            xhtml_payload = archive.read(xhtml_name)
            if b"<!DOCTYPE" in xhtml_payload.upper() or b"<!ENTITY" in xhtml_payload.upper():
                return _failure(source_sha, "unsafe_xml", "ESEF XHTML contains a disallowed document type or entity declaration")
            root, scopes = _parse_with_scopes(xhtml_payload)
    except (OSError, zipfile.BadZipFile, KeyError, UnicodeDecodeError, ElementTree.ParseError) as exc:
        return _failure(source_sha, "malformed_archive", f"Could not parse ESEF package: {type(exc).__name__}")

    contexts = _contexts(root, scopes)
    units = _units(root, scopes)
    default_lei = _extract_lei(metadata, names) or next((item["entity_lei"] for item in contexts.values() if item["entity_lei"] != "unknown"), "unknown")
    period_hint = _extract_period(metadata, names)
    consolidation_scope = _extract_consolidation_scope(metadata)
    metadata_has_scope = _has_consolidation_scope(metadata)
    facts: list[XbrlFact] = []
    by_identity: dict[tuple[object, ...], list[int]] = {}
    seen: set[tuple[object, ...]] = set()
    warned_extensions: set[str] = set()
    for element in root.iter():
        local_name = _local_name(element.tag)
        if local_name not in {"nonFraction", "nonNumeric"}:
            continue
        raw_name = str(element.attrib.get("name") or "").strip()
        concept, prefix = _split_qname(raw_name)
        value = "".join(element.itertext()).strip()
        if not concept or not value:
            continue
        numeric_problem: str | None = None
        scope = scopes.get(element, {})  # the namespace bindings in scope on this element
        context_id = _optional_text(element.attrib.get("contextRef"))
        context = contexts.get(context_id or "", {})
        unit_ref = _optional_text(element.attrib.get("unitRef"))
        unit, unit_resolved = units.get(unit_ref or "", (unit_ref, False))
        if local_name == "nonFraction":
            numeric_problem = _transformation_problem(element.attrib, scope)
            if numeric_problem is None:
                value, numeric_problem = _decode_numeric_fact(value, element.attrib)
            if numeric_problem is None and not unit_resolved:
                numeric_problem = f"unit {unit_ref or '(none)'} is undefined or has a measure outside iso4217/xbrli"
        decimals = _optional_text(element.attrib.get("decimals"))
        expanded_name = _expand_qname(raw_name, scope)
        duplicate_key = (expanded_name, value, numeric_problem is None, unit, decimals, context_id, context.get("period_start"), context.get("period_end"))
        if duplicate_key in seen:
            warnings.append(ParseWarning("duplicate_fact", f"Duplicate ESEF fact ignored: {raw_name}", "warning", xhtml_name))
            continue
        seen.add(duplicate_key)
        namespace = scope.get(prefix or "") or _namespace_for_prefix(prefix)
        mapping = map_ifrs_fact(raw_name, namespace)
        is_extension = bool(prefix and (prefix.lower() not in _IFRS_PREFIXES or (namespace is not None and not is_ifrs_full_namespace(namespace))))
        if numeric_problem is not None:
            mapping_status = "unsupported_numeric"
            warnings.append(ParseWarning("unsupported_numeric_fact", f"Inline XBRL numeric fact retained for review without canonical mapping ({numeric_problem}): {raw_name}", "warning", xhtml_name))
        elif is_extension:
            mapping_status = "unmapped_extension"
            if raw_name not in warned_extensions:
                warnings.append(ParseWarning("unmapped_extension", f"Extension fact retained without canonical mapping: {raw_name}", "warning", xhtml_name))
                warned_extensions.add(raw_name)
        elif local_name == "nonNumeric":
            # Text/narrative facts are retained but never numeric nor mapped to a canonical metric.
            mapping_status = "non_numeric"
        else:
            mapping_status = "mapped" if mapping else "unmapped"
        fact = (
            XbrlFact(
                default_lei if context.get("entity_lei", "unknown") == "unknown" else str(context["entity_lei"]),
                concept,
                value,
                unit,
                decimals,
                context_id,
                context.get("period_start"),
                context.get("period_end") or period_hint,
                xhtml_name,
                mapping_status,
                tuple(context.get("dimensions", ())),
                namespace,
                consolidation_scope if metadata_has_scope else _context_consolidation_scope(context),
                local_name == "nonFraction",
                unit_resolved,
                UNAVAILABLE if numeric_problem is not None else DECODED if local_name == "nonFraction" else NOT_APPLICABLE,
            )
        )
        facts.append(fact)
        if fact.decode_status == DECODED and fact.is_numeric:
            # the same fact however it is written: expanded concept QName, unit, period, entity and expanded dimensions in any order
            identity = (expanded_name, unit, fact.period_start, fact.period_end, tuple(sorted(context.get("dimensions_expanded", ()))), fact.entity_lei)
            by_identity.setdefault(identity, []).append(len(facts) - 1)

    for indexes in by_identity.values():
        if len({Decimal(facts[index].value) for index in indexes}) > 1:  # one concept, context and unit, two numbers: nothing is guessed
            for index in indexes:
                facts[index] = replace(facts[index], mapping_status="unsupported_numeric", decode_status=UNAVAILABLE)
            warnings.append(ParseWarning("conflicting_duplicate_fact", f"Inconsistent duplicate ESEF facts are unavailable: {facts[indexes[0]].concept}", "warning", xhtml_name))

    arelle_ok = True
    if not _arelle_available():
        warnings.append(ParseWarning("arelle_unavailable", "Arelle validation adapter is unavailable; XML facts were parsed locally without invented authority", "warning"))
    else:
        try:
            validation_messages = _run_arelle_validation(path, _ARELLE_VALIDATION_TIMEOUT_SECONDS)
        except TimeoutError as exc:
            arelle_ok = False
            warnings.append(ParseWarning("arelle_timeout", str(exc), "error"))
            validation_messages = ()
        except Exception as exc:
            arelle_ok = False
            warnings.append(ParseWarning("arelle_validation", f"Arelle validation failed: {type(exc).__name__}: {exc}", "error"))
            validation_messages = ()
        loader_limitation = _has_arelle_loader_limitation(validation_messages)
        for message in validation_messages:
            severity = str(message.get("severity") or "warning")
            code = str(message.get("code") or "arelle_validation")
            text = str(message.get("message") or "Arelle validation message")
            if _is_nonfatal_arelle_diagnostic(code, text, loader_limitation=loader_limitation):
                severity = "warning"
            if severity.lower() in {"error", "fatal"}:
                code = "arelle_validation"
            warnings.append(ParseWarning(code, text, severity))
            if severity.lower() in {"error", "fatal"}:
                arelle_ok = False
    return ParseResult(tuple(facts), tuple(warnings), "esef_ixbrl", PARSER_VERSION, source_sha, bool(facts) and arelle_ok)


_NUMERIC_FORMATS = {
    "num-dot-decimal": "dot",
    "numdotdecimal": "dot",
    "num-comma-decimal": "comma",
    "numcommadecimal": "comma",
    "zerodash": "zero",
    "fixed-zero": "zero",
    "fixedzero": "zero",
}
_NUMERIC_SHAPE = re.compile(r"\d+(?:\.\d*)?|\.\d+")
# A dated inline XBRL transformation registry of XBRL International defines the format names above; a same-named transform elsewhere is not trusted.
_TRANSFORMATION_NAMESPACE = re.compile(r"http://www\.xbrl\.org/inlineXBRL/transformation/\d{4}-\d{2}-\d{2}")


def _transformation_problem(attributes: dict[str, str], namespace_map: dict[str, str]) -> str | None:
    """Reason a ``format`` is not a supported transformation: its prefix must resolve to a registry namespace."""

    fmt = _optional_text(attributes.get("format"))
    if fmt is None:
        return None
    prefix, separator, _name = fmt.partition(":")
    if not separator or _TRANSFORMATION_NAMESPACE.fullmatch(namespace_map.get(prefix, "").rstrip("/")) is None:
        return f"unsupported transformation namespace {fmt}"
    return None


def _decode_numeric_fact(text: str, attributes: dict[str, str]) -> tuple[str, str | None]:
    """Return the Inline XBRL ``nonFraction`` value after format, scale and sign.

    Facts displayed in thousands/millions carry ``scale``; negatives carry
    ``sign="-"``.  Anything this parser cannot decode with certainty (unknown
    transformation, malformed number, invalid scale or sign) is returned
    unchanged with a reason so the caller keeps it out of canonical mapping.
    """

    fmt = _optional_text(attributes.get("format"))
    scale_text = _optional_text(attributes.get("scale"))
    sign_text = _optional_text(attributes.get("sign"))
    cleaned = text.strip()
    if fmt is not None:
        kind = _NUMERIC_FORMATS.get(fmt.rsplit(":", 1)[-1].casefold())
        if kind is None:
            return text, f"unsupported format {fmt}"
        if kind == "zero":
            cleaned = "0"
        elif kind == "dot":
            cleaned = cleaned.translate(str.maketrans("", "", ", \u00a0\u202f\u2009"))
        else:
            cleaned = cleaned.translate(str.maketrans("", "", ". \u00a0\u202f\u2009")).replace(",", ".")
    if _NUMERIC_SHAPE.fullmatch(cleaned) is None:
        return text, "value is not a plain decimal number"
    try:
        scale = int(scale_text) if scale_text is not None else 0
    except ValueError:
        return text, f"invalid scale {scale_text}"
    if sign_text not in (None, "-"):
        return text, f"invalid sign {sign_text}"
    if fmt is None and scale == 0 and sign_text is None:
        return text, None
    try:
        number = Decimal(cleaned).scaleb(scale)
    except InvalidOperation:
        return text, "value is not a plain decimal number"
    if sign_text == "-":
        number = -number
    return format(number, "f"), None


def map_ifrs_fact(concept: str, namespace: str | None = None) -> str | None:
    """Return a canonical metric only for explicit IFRS concepts."""

    local, prefix = _split_qname(str(concept))
    if prefix and prefix.lower() not in _IFRS_PREFIXES:
        return None
    if namespace and not is_ifrs_full_namespace(namespace):
        return None
    return _IFRS_MAPPING.get(local)


def _failure(source_sha: str, code: str, message: str) -> ParseResult[XbrlFact]:
    return ParseResult((), (ParseWarning(code, message, "error"),), "esef_ixbrl", PARSER_VERSION, source_sha, False)


def _is_non_xbrl_member(name: str) -> bool:
    """True for members that can never hold facts: documents, images, fonts, scripts, styles and HTML viewer pages.

    An ``.html`` page is only a report candidate inside a ``reports/`` directory; anywhere else it is a viewer.
    """

    lower = name.lower()
    suffix = Path(lower).suffix
    if suffix in _NON_XBRL_SUFFIXES:
        return True
    return suffix in {".html", ".htm"} and "reports/" not in lower


def _unsafe_name(name: str) -> bool:
    if "\\" in name or "\x00" in name:
        return True
    normal = name.replace("\\", "/")
    return normal.startswith("/") or re.match(r"^[A-Za-z]:/", normal) is not None or ".." in Path(normal).parts


def _first_member(names: list[str], suffix: str) -> str | None:
    return next((name for name in names if name.lower().endswith(suffix)), None)


def _local_name(tag: str) -> str:
    return str(tag).rsplit("}", 1)[-1]


def _split_qname(value: str) -> tuple[str, str | None]:
    if ":" not in value:
        return value, None
    prefix, local = value.split(":", 1)
    return local, prefix


def _namespace_for_prefix(prefix: str | None) -> str | None:
    if prefix and prefix.lower() in _IFRS_PREFIXES:
        return "https://xbrl.ifrs.org/taxonomy/ifrs-full"
    return None


_SCOPED_TAGS = frozenset({"context", "nonFraction", "nonNumeric", "measure", "explicitMember", "typedMember"})


def _parse_with_scopes(payload: bytes) -> tuple[Any, dict[Any, dict[str, str]]]:
    """Parse the instance and record, per element that holds a QName, the prefix bindings in scope on that element."""

    scopes: dict[Any, dict[str, str]] = {}
    stack: list[dict[str, str]] = [{}]
    declared: list[tuple[str, str]] = []
    root = None
    for event, item in ElementTree.iterparse(io.BytesIO(payload), events=("start-ns", "start", "end")):
        if event == "start-ns":
            declared.append(item)
        elif event == "start":
            if declared:
                stack.append({**stack[-1], **dict(declared)})
                declared = []
            else:
                stack.append(stack[-1])
            root = item if root is None else root
            if _local_name(item.tag) in _SCOPED_TAGS:
                scopes[item] = stack[-1]
        else:
            stack.pop()
    return root, scopes


def _expand_qname(value: str, scope: dict[str, str]) -> str:
    """A QName as ``{namespace}local``: a prefix resolves to its binding in scope, no prefix to the default namespace.

    Text whose prefix is not bound stays unchanged (it never equals an expanded name).
    """

    prefix, separator, local_name = value.partition(":")
    if not separator:
        prefix, local_name = "", value
    namespace = scope.get(prefix)
    return f"{{{namespace}}}{local_name}" if namespace else value


def _canonical_xml(element: Any) -> str:
    """The content of a typed member with expanded names, sorted attributes and no layout whitespace."""

    text = (element.text or "").strip()
    return text + "".join(
        f"<{child.tag} {sorted(child.attrib.items())}>{_canonical_xml(child)}</>{(child.tail or '').strip()}" for child in element
    )


def _contexts(root: Any, scopes: dict[Any, dict[str, str]]) -> dict[str, dict[str, Any]]:
    contexts: dict[str, dict[str, Any]] = {}
    for element in root.iter():
        if _local_name(element.tag) != "context":
            continue
        context_id = _optional_text(element.attrib.get("id"))
        if not context_id:
            continue
        entity_lei = "unknown"
        period_start: str | None = None
        period_end: str | None = None
        dimensions: list[tuple[str, str]] = []
        expanded: list[tuple[str, str]] = []
        for child in element.iter():
            name = _local_name(child.tag)
            text = _optional_text("".join(child.itertext()))
            if name == "identifier" and text:
                entity_lei = text
            elif name == "startDate":
                period_start = text
            elif name in {"endDate", "instant"}:
                period_end = text
            elif name in {"explicitMember", "typedMember"} and text:
                axis = _optional_text(child.attrib.get("dimension")) or "unknown"
                dimensions.append((axis, text))
                member_scope = scopes.get(child, {})
                member = _expand_qname(text, member_scope) if name == "explicitMember" else _canonical_xml(child)
                expanded.append((_expand_qname(axis, member_scope), member))
        contexts[context_id] = {
            "entity_lei": entity_lei, "period_start": period_start, "period_end": period_end,
            "dimensions": tuple(dimensions), "dimensions_expanded": tuple(expanded),
        }
    return contexts


def _units(root: Any, scopes: dict[Any, dict[str, str]]) -> dict[str, tuple[str, bool]]:
    """unit id -> (display value, every measure verified by QName and namespace)."""

    units: dict[str, tuple[str, bool]] = {}
    for element in root.iter():
        if _local_name(element.tag) != "unit":
            continue
        unit_id = _optional_text(element.attrib.get("id"))
        if not unit_id:
            continue
        divide = next((child for child in element if _local_name(child.tag) == "divide"), None)
        if divide is None:
            measures = [_unit_measure_name(child, scopes) for child in element.iter() if _local_name(child.tag) == "measure"]
            value = "*".join(sorted(name for name, _ok in measures))
        else:
            numerator = next((child for child in divide if _local_name(child.tag) == "unitNumerator"), None)
            denominator = next((child for child in divide if _local_name(child.tag) == "unitDenominator"), None)
            numerator_measures = [_unit_measure_name(child, scopes) for child in numerator.iter() if _local_name(child.tag) == "measure"] if numerator is not None else []
            denominator_measures = [_unit_measure_name(child, scopes) for child in denominator.iter() if _local_name(child.tag) == "measure"] if denominator is not None else []
            value = (
                f"{'*'.join(sorted(name for name, _ok in numerator_measures))}/{'*'.join(sorted(name for name, _ok in denominator_measures))}"
                if numerator_measures and denominator_measures
                else ""
            )
            measures = [*numerator_measures, *denominator_measures]
        if value:
            units[unit_id] = (value, all(ok for _name, ok in measures))
    return units


def _unit_measure_name(element: Any, scopes: dict[Any, dict[str, str]]) -> tuple[str, bool]:
    """(measure name, verified): verified only for an ISO 4217 code or an xbrli shares/pure/item QName in its own namespace."""

    value = _optional_text("".join(element.itertext())) or ""
    expanded = _expand_qname(value, scopes.get(element, {}))
    namespace, _, local_name = expanded[1:].partition("}") if expanded.startswith("{") else ("", "", "")
    if namespace == "http://www.xbrl.org/2003/iso4217":
        return local_name, True
    if namespace == "http://www.xbrl.org/2003/instance" and local_name in {"shares", "pure", "item"}:
        return local_name, True
    return value, False


def _context_consolidation_scope(context: dict[str, Any]) -> str | None:
    scope_members = [
        member
        for axis, member in context.get("dimensions_expanded", ())
        if _is_ifrs_full_qname(axis, "ConsolidatedAndSeparateFinancialStatementsAxis")
    ]
    if not scope_members:
        return "consolidated"
    if len(scope_members) != 1:
        return None
    member = scope_members[0]
    if _is_ifrs_full_qname(member, "SeparateMember"):
        return "separate"
    if _is_ifrs_full_qname(member, "ConsolidatedMember"):
        return "consolidated"
    return None


def _is_ifrs_full_qname(expanded: str, local_name: str) -> bool:
    """``expanded`` is ``{namespace}local``, or ``prefix:local`` when the prefix was never bound (then only an IFRS prefix counts)."""

    if expanded.startswith("{"):
        namespace, _, actual_local_name = expanded[1:].partition("}")
        return actual_local_name == local_name and is_ifrs_full_namespace(namespace)
    prefix, separator, actual_local_name = expanded.partition(":")
    return bool(separator) and actual_local_name == local_name and prefix.lower() in _IFRS_PREFIXES


def _has_consolidation_scope(metadata: Any) -> bool:
    return isinstance(metadata, dict) and any(key in metadata for key in ("consolidationScope", "consolidation_scope"))


def _extract_lei(metadata: Any, names: list[str]) -> str | None:
    text = json.dumps(metadata) + " " + " ".join(names)
    match = re.search(r"\b[A-Z0-9]{20}\b", text)
    return match.group(0) if match else None


def _extract_period(metadata: Any, names: list[str]) -> str | None:
    text = json.dumps(metadata) + " " + " ".join(names)
    match = re.search(r"\b20\d{2}-\d{2}-\d{2}\b", text)
    return match.group(0) if match else None


def _extract_consolidation_scope(metadata: Any) -> str | None:
    if not isinstance(metadata, dict):
        return None
    value = metadata.get("consolidationScope") or metadata.get("consolidation_scope")
    text = str(value or "").strip().casefold()
    return text if text in {"consolidated", "separate", "company"} else None


def _optional_text(value: object) -> str | None:
    text = str(value or "").strip()
    return text or None


def _safe_sha(path: Path) -> str:
    try:
        return _sha256_file(path)
    except OSError:
        return ""


def _has_arelle_loader_limitation(messages: tuple[dict[str, str], ...]) -> bool:
    """Return whether this validation run recorded a bounded loader limitation."""

    for message in messages:
        code = str(message.get("code") or "").strip().lower()
        text = str(message.get("message") or "")
        if code in {"ioerror", "filenotloadable", "webcache:retrievalerror", "arelle:notvalidated"}:
            return True
        if code == "exception:attributeerror" and "formulaoptions" in text.lower():
            return True
    return False


def _is_nonfatal_arelle_diagnostic(code: str, message: str, *, loader_limitation: bool = False) -> bool:
    """Classify validator limitations that do not invalidate local facts.

    Arelle is optional and its report-package/XHTML loader can emit errors for
    missing remote taxonomy references or package formats it cannot validate as
    a standalone instance.  The bounded local parser has already validated the
    archive and extracted facts, so these diagnostics remain visible as
    warnings rather than discarding otherwise usable offline evidence.  Other
    validation errors remain blocking.
    """

    normalised_code = code.strip().lower()
    if normalised_code in {
        "ioerror",
        "filenotloadable",
        "webcache:retrievalerror",
        "arelle:notvalidated",
    }:
        return True
    if normalised_code == "ix11.12.1.2:missingreferences":
        # A report package can be parsed locally while Arelle cannot retrieve
        # an external taxonomy in offline mode.  Only a correlated loader
        # diagnostic permits this rule to become a warning; a standalone
        # conformance error remains blocking.
        lowered_message = message.lower()
        explicit_conformance = any(
            marker in lowered_message
            for marker in ("required reference", "submitted report", "local reference", "schema definition")
        )
        return loader_limitation and not explicit_conformance
    return normalised_code == "exception:attributeerror" and "formulaoptions" in message.lower()


def _arelle_available() -> bool:
    return importlib.util.find_spec("arelle") is not None


# Validation bound: applies only once the child has imported Arelle and is ready to validate.
_ARELLE_VALIDATION_TIMEOUT_SECONDS = 8.0
# Start-up bound: spawn start-up plus the Arelle import (about 4 s on an idle machine, far more on a loaded
# runner).  Deliberately generous; a child that exceeds it is terminated and the package is still rejected.
_ARELLE_STARTUP_TIMEOUT_SECONDS = 60.0


def _run_arelle_validation(
    path: Path,
    timeout_seconds: float = _ARELLE_VALIDATION_TIMEOUT_SECONDS,
    *,
    startup_timeout_seconds: float = _ARELLE_STARTUP_TIMEOUT_SECONDS,
) -> tuple[dict[str, str], ...]:
    """Run optional Arelle validation in a bounded child process.

    The child start-up (interpreter, Arelle import) and the validation itself have separate bounds; both fail closed.
    """

    context = multiprocessing.get_context("spawn")
    messages: multiprocessing.Queue[dict[str, object]] = context.Queue()
    ready = context.Event()
    process = context.Process(target=_arelle_worker, args=(str(path), messages, ready))
    process.start()
    startup_deadline = time.monotonic() + startup_timeout_seconds
    # A child that dies before signalling ready falls through to the "exited without a validation result" path.
    while not ready.is_set() and process.is_alive() and time.monotonic() < startup_deadline:
        ready.wait(0.05)
    if not ready.is_set() and process.is_alive():
        process.terminate()
        process.join(1.0)
        raise TimeoutError("Arelle start-up exceeded the bounded timeout")
    # Wait for the RESULT (not for process exit): interpreter teardown is outside the bound and the queue is
    # drained before the child is joined.
    validation_deadline = time.monotonic() + timeout_seconds
    while True:
        remaining = validation_deadline - time.monotonic()
        try:
            result = messages.get(timeout=max(0.0, min(0.1, remaining)))
            break
        except queue.Empty:
            if not process.is_alive():
                try:
                    result = messages.get(timeout=1.0)
                    break
                except queue.Empty:
                    return ({"code": "arelle_validation", "severity": "error", "message": "Arelle exited without a validation result"},)
            if remaining <= 0:
                process.terminate()
                process.join(1.0)
                raise TimeoutError("Arelle validation exceeded the bounded timeout")
    process.join(1.0)
    if process.is_alive():
        process.terminate()
        process.join(1.0)
    status = str(result.get("status", "error"))
    if status in {"ok", "validation_error"}:
        normalised: list[dict[str, str]] = []
        for message in result.get("messages", ()) or ():
            if isinstance(message, dict):
                normalised.append(
                    {
                        "code": str(message.get("code") or "arelle_validation"),
                        "severity": str(message.get("severity") or ("error" if status == "validation_error" else "warning")),
                        "message": str(message.get("message") or "Arelle validation message"),
                    }
                )
            else:
                normalised.append({"code": "arelle_message", "severity": "warning", "message": str(message)})
        return tuple(normalised)
    return (
        {
            "code": str(result.get("code") or "arelle_validation"),
            "severity": "error",
            "message": str(result.get("message", "Arelle validation failed")),
        },
    )


# ESEF permits PNG, JPEG, GIF and SVG images only (SVG is not decoded by Pillow).
_ESEF_IMAGE_FORMATS = frozenset({"PNG", "JPEG", "MPO", "GIF"})


def _restrict_image_decoders() -> None:
    """Drop every Pillow decoder ESEF does not permit, in the validation child only.

    Arelle opens images embedded in untrusted report packages; this keeps them away from the TIFF, EPS,
    PPM and other parsers (Pillow 12.3 advisories of 2026-10).
    """

    try:
        from PIL import Image
    except ImportError:
        return
    Image.init()
    for name in tuple(Image.OPEN):
        if name not in _ESEF_IMAGE_FORMATS:
            Image.OPEN.pop(name, None)
    Image.ID[:] = [name for name in Image.ID if name in _ESEF_IMAGE_FORMATS]


def _arelle_worker(path: str, messages: multiprocessing.Queue[dict[str, object]], ready: Any = None) -> None:
    try:
        _restrict_image_decoders()
        from arelle import Cntlr

        controller = Cntlr.Cntlr(logFileName="logToPrint")
        if ready is not None:
            ready.set()
        logger = getattr(controller, "logger", None)
        logger = logger if isinstance(logger, logging.Logger) else logging.getLogger("arelle")
        capture = _ArelleLogHandler()
        logger.addHandler(capture)
        logger.setLevel(min(logger.level or logging.WARNING, logging.INFO))
        try:
            model = controller.modelManager.load(path)
            if model is None:
                raise RuntimeError("Arelle did not load the report package")
            validator = getattr(controller.modelManager, "validate", None)
            if callable(validator):
                validator()
            else:
                validator = getattr(model, "validate", None)
                if callable(validator):
                    validator()
        finally:
            logger.removeHandler(capture)
        captured = tuple(capture.messages)
        if not captured:
            fallback_errors = getattr(model, "errors", ())
            captured = tuple({"code": "arelle_validation", "severity": "error", "message": str(error)} for error in fallback_errors or ())
        if any(message["severity"] in {"error", "fatal"} for message in captured):
            messages.put(
                {
                    "status": "validation_error",
                    "messages": captured,
                }
            )
        else:
            messages.put({"status": "ok", "messages": captured})
    except Exception as exc:
        messages.put(
            {
                "status": "error",
                "code": f"exception:{type(exc).__name__}",
                "message": f"{type(exc).__name__}: {exc}",
            }
        )


class _ArelleLogHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.messages: list[dict[str, str]] = []

    def emit(self, record: logging.LogRecord) -> None:
        severity = "error" if record.levelno >= logging.ERROR else "warning"
        self.messages.append(
            {
                "code": str(getattr(record, "messageCode", None) or getattr(record, "code", None) or "arelle_validation"),
                "severity": severity,
                "message": record.getMessage(),
            }
        )
