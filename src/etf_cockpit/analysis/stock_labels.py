"""One label per stock sector (GICS sector names) and per country, so peer cohorts do not split."""

from __future__ import annotations

import math
import unicodedata

GICS_SECTORS = (
    "Communication Services", "Consumer Discretionary", "Consumer Staples", "Energy", "Financials", "Health Care",
    "Industrials", "Information Technology", "Materials", "Real Estate", "Utilities",
)
_UNKNOWN_TOKENS = frozenset({"", "unknown", "unclassified", "n/a", "na", "none", "null", "nan", "-", "--"})

# Yahoo sector names and stray config spellings (keys casefolded). Other labels, such as the bank
# exclusion label "Banks", are kept as given.
_SECTORS = {name.casefold(): name for name in GICS_SECTORS} | {
    "financial services": "Financials",
    "financial exchanges": "Financials",
    "basic materials": "Materials",
    "technology": "Information Technology",
    "consumer cyclical": "Consumer Discretionary",
    "consumer defensive": "Consumer Staples",
    "healthcare": "Health Care",
    "communication": "Communication Services",
    "unknown": "",
}
_COUNTRY_ALIASES = {
    "us": "United States",
    "usa": "United States",
    "u.s.": "United States",
    "u.s.a.": "United States",
    "united states of america": "United States",
    "gb": "United Kingdom",
    "uk": "United Kingdom",
    "u.k.": "United Kingdom",
    "gbr": "United Kingdom",
    "great britain": "United Kingdom",
    "united kingdom of great britain and northern ireland": "United Kingdom",
    "korea (south)": "South Korea",
    "korea, republic of": "South Korea",
    "republic of korea": "South Korea",
    "kr": "South Korea",
    "kor": "South Korea",
    "tw": "Taiwan",
    "twn": "Taiwan",
    "taiwan region": "Taiwan",
    "taiwan, province of china": "Taiwan",
    "ky": "Cayman Islands",
    "cym": "Cayman Islands",
    "cayman island": "Cayman Islands",
    "hk": "Hong Kong",
    "hkg": "Hong Kong",
    "hong kong sar": "Hong Kong",
    "de": "Germany",
    "deu": "Germany",
    "nl": "Netherlands",
    "nld": "Netherlands",
    "the netherlands": "Netherlands",
    "no": "Norway",
    "nor": "Norway",
    "fr": "France",
    "fra": "France",
    "ch": "Switzerland",
    "che": "Switzerland",
    "se": "Sweden",
    "swe": "Sweden",
    "dk": "Denmark",
    "dnk": "Denmark",
    "fi": "Finland",
    "fin": "Finland",
    "ie": "Ireland",
    "irl": "Ireland",
    "it": "Italy",
    "ita": "Italy",
    "es": "Spain",
    "esp": "Spain",
    "be": "Belgium",
    "bel": "Belgium",
    "at": "Austria",
    "aut": "Austria",
    "pt": "Portugal",
    "prt": "Portugal",
    "lu": "Luxembourg",
    "lux": "Luxembourg",
    "jp": "Japan",
    "jpn": "Japan",
    "cn": "China",
    "chn": "China",
    "people's republic of china": "China",
    "ca": "Canada",
    "can": "Canada",
    "au": "Australia",
    "aus": "Australia",
    "nz": "New Zealand",
    "nzl": "New Zealand",
    "sg": "Singapore",
    "sgp": "Singapore",
    "in": "India",
    "ind": "India",
    "br": "Brazil",
    "bra": "Brazil",
    "mx": "Mexico",
    "mex": "Mexico",
    "za": "South Africa",
    "zaf": "South Africa",
    "il": "Israel",
    "isr": "Israel",
    "bm": "Bermuda",
    "bmu": "Bermuda",
    "je": "Jersey",
    "jey": "Jersey",
    "gg": "Guernsey",
    "ggy": "Guernsey",
    "pl": "Poland",
    "pol": "Poland",
}
# Each canonical name is a key too, so its other spellings ("south korea") give the same label.
_COUNTRIES = {name.casefold(): name for name in _COUNTRY_ALIASES.values()} | _COUNTRY_ALIASES


def _normalise_text(value: object) -> str:
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return ""
        return ""
    if not isinstance(value, str):
        # Handles pandas.NA, numpy.nan, numpy.floating, and other non-string sentinels safely.
        return ""
    normalised = " ".join(unicodedata.normalize("NFKC", value).split())
    return "" if normalised.casefold() in _UNKNOWN_TOKENS else normalised


def sector_label(value: object) -> str:
    text = _normalise_text(value)
    if not text:
        return ""
    return _SECTORS.get(text.casefold(), text)


def country_label(value: object) -> str:
    text = _normalise_text(value)
    if not text:
        return ""
    return _COUNTRIES.get(text.casefold(), text)
