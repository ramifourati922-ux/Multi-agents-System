"""How much a source can be trusted, judged by its domain."""

from urllib.parse import urlsplit

from core.models import Tier

OFFICIAL = (
    "ins.tn", "bct.gov.tn", "gov.tn", "worldbank.org", "imf.org", "oecd.org", "un.org",
    "unctad.org", "undp.org", "who.int", "europa.eu", "afdb.org", "itu.int", "iea.org",
    "irena.org", "ilo.org", "fao.org", "intt.tn", "steg.com.tn", "insee.fr", "insee.net",
    "census.gov", "bls.gov", "gov.uk", "gouv.fr", "destatis.de", "tunisieindustrie.nat.tn",
    "investintunisia.tn", "cbn.gov.ng", "gov",
)  # fmt: skip
MEDIA = (
    "reuters.com", "bloomberg.com", "ft.com", "economist.com", "apnews.com", "bbc.com", "bbc.co.uk",
    "lemonde.fr", "lesechos.fr", "jeuneafrique.com", "agenceecofin.com", "theafricareport.com",
    "tap.info.tn", "webmanagercenter.com", "leconomistemaghrebin.com", "ilboursa.com",
    "businessnews.com.tn", "kapitalis.com", "lapresse.tn", "africanmanager.com", "techcrunch.com",
    "wamda.com", "statista.com", "mckinsey.com", "bcg.com", "pwc.com", "deloitte.com", "kpmg.com",
    "ey.com", "gsma.com", "weforum.org", "oxfordbusinessgroup.com", "euromonitor.com", "nature.com",
    "leaders.com.tn", "tustex.com", "managers.tn", "entreprises-magazine.com", "cnbc.com",
    "forbes.com", "theguardian.com", "nytimes.com", "wsj.com", "techcabal.com",
)  # fmt: skip
RANK: dict[Tier, int] = {"official": 0, "media": 1, "other": 2}


def domain(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


def classify(url: str) -> Tier:
    host = domain(url)

    def listed(names: tuple[str, ...]) -> bool:
        return any(host == n or host.endswith(f".{n}") for n in names)

    if listed(OFFICIAL):
        return "official"
    return "media" if listed(MEDIA) else "other"
