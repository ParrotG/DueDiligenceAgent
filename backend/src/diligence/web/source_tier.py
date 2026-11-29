"""Heuristic credibility tiers for web sources.

Tiers (most to least authoritative):
- ``official``    government, regulators, courts, stock exchanges, company registries
- ``major_media`` established international / regional news organisations
- ``reference``   encyclopaedic / aggregated reference sources
- ``other``       everything else (blogs, forums, unknown sites)

This is a deliberately simple, transparent heuristic; the critic and verifier
agents see the tier and can reason about it.
"""

from __future__ import annotations

from urllib.parse import urlparse

OFFICIAL_DOMAINS = {
    "sec.gov", "justice.gov", "ftc.gov", "treasury.gov", "ofac.treasury.gov", "federalreserve.gov",
    "finra.org", "fca.org.uk", "gov.uk", "companieshouse.gov.uk", "europa.eu", "esma.europa.eu",
    "mas.gov.sg", "acra.gov.sg", "sgx.com", "hkex.com.hk", "sfc.hk", "csrc.gov.cn", "sse.com.cn",
    "szse.cn", "cninfo.com.cn", "nyse.com", "nasdaq.com", "londonstockexchange.com", "asx.com.au",
    "asic.gov.au", "jpx.co.jp", "fsa.go.jp", "gleif.org", "opensanctions.org", "un.org",
    "worldbank.org", "courtlistener.com", "bafin.de", "amf-france.org", "osc.ca", "sedarplus.ca",
}
OFFICIAL_SUFFIXES = (".gov", ".mil", ".gov.uk", ".gov.sg", ".gov.cn", ".gov.au", ".gc.ca", ".europa.eu", ".go.jp", ".gov.hk", ".int")

MAJOR_MEDIA_DOMAINS = {
    "reuters.com", "bloomberg.com", "ft.com", "wsj.com", "nytimes.com", "washingtonpost.com",
    "bbc.com", "bbc.co.uk", "theguardian.com", "economist.com", "apnews.com", "cnbc.com",
    "forbes.com", "fortune.com", "businessinsider.com", "marketwatch.com", "barrons.com",
    "aljazeera.com", "scmp.com", "straitstimes.com", "businesstimes.com.sg", "channelnewsasia.com",
    "nikkei.com", "asia.nikkei.com", "caixinglobal.com", "caixin.com", "yicai.com", "thepaper.cn",
    "lemonde.fr", "spiegel.de", "handelsblatt.com", "theaustralian.com.au", "afr.com",
    "techcrunch.com", "theverge.com", "axios.com", "politico.com", "npr.org", "cnn.com",
}
REFERENCE_DOMAINS = {
    "wikipedia.org", "wikidata.org", "britannica.com", "crunchbase.com", "opencorporates.com",
    "craft.co", "zoominfo.com", "dnb.com", "macrotrends.net", "stockanalysis.com",
    "finance.yahoo.com", "marketscreener.com", "morningstar.com",
}


def registered_domain(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def _matches(host: str, domains: set[str]) -> bool:
    return any(host == d or host.endswith("." + d) for d in domains)


def classify_source(url: str) -> str:
    host = registered_domain(url)
    if not host:
        return "other"
    if _matches(host, OFFICIAL_DOMAINS) or host.endswith(OFFICIAL_SUFFIXES):
        return "official"
    if _matches(host, MAJOR_MEDIA_DOMAINS):
        return "major_media"
    if _matches(host, REFERENCE_DOMAINS):
        return "reference"
    return "other"
