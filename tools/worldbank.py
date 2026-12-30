"""World Bank open data: official figures that need neither a search nor an LLM."""

import httpx
from pydantic import BaseModel

from settings import Settings
from tools.cache import DiskCache
from tools.search import ToolError

INDICATORS = {
    "population": ("SP.POP.TOTL", "Total population", "people"),
    "urban_share": ("SP.URB.TOTL.IN.ZS", "Urban population", "% of population"),
    "gdp": ("NY.GDP.MKTP.CD", "GDP", "current US$"),
    "gdp_per_capita": ("NY.GDP.PCAP.CD", "GDP per capita", "current US$"),
    "gdp_growth": ("NY.GDP.MKTP.KD.ZG", "GDP growth", "% per year"),
    "inflation": ("FP.CPI.TOTL.ZG", "Consumer price inflation", "% per year"),
    "unemployment": ("SL.UEM.TOTL.ZS", "Unemployment", "% of labour force"),
    "internet_users": ("IT.NET.USER.ZS", "Internet users", "% of population"),
    "mobile_subscriptions": ("IT.CEL.SETS.P2", "Mobile subscriptions", "per 100 people"),
    "household_consumption": ("NE.CON.PRVT.CD", "Household consumption", "current US$"),
    "electricity_access": ("EG.ELC.ACCS.ZS", "Access to electricity", "% of population"),
    "tourist_arrivals": ("ST.INT.ARVL", "International tourist arrivals", "arrivals"),
}


class DataPoint(BaseModel):
    indicator: str
    label: str
    unit: str
    country: str
    year: int
    value: float
    url: str

    @property
    def rounded(self) -> str:
        """The API gives up to 14 digits, which say nothing and end up in the report."""
        if abs(self.value) >= 1e6 or self.value == int(self.value):
            return f"{self.value:.0f}"
        return f"{self.value:.1f}"

    @property
    def quote(self) -> str:
        return f"{self.country}, {self.label} ({self.unit}), {self.year}: {self.rounded}"


class WorldBank:
    def __init__(
        self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self.cache = DiskCache(settings.cache_dir / "worldbank")
        self.transport = transport

    async def series(self, country: str, name: str) -> list[DataPoint]:
        """The last ten years, most recent first."""
        if name not in INDICATORS or not (len(country) == 3 and country.isalpha()):
            raise ToolError(f"Unknown indicator or country: {name}, {country}")
        code, label, unit = INDICATORS[name]
        key = f"{country.upper()}|{code}"
        rows = self.cache.get(key, max_age_s=30 * 24 * 3600)
        if rows is None:
            url = f"https://api.worldbank.org/v2/country/{country}/indicator/{code}"
            for attempt in range(3):  # this API often answers only the second time
                try:
                    async with httpx.AsyncClient(timeout=20, transport=self.transport) as client:
                        response = await client.get(url, params={"format": "json", "per_page": 12})
                        response.raise_for_status()
                        body = response.json()
                    break
                except (httpx.HTTPError, ValueError) as exc:
                    if attempt == 2:
                        raise ToolError(f"World Bank failed: {type(exc).__name__}") from exc
            rows = body[1] if isinstance(body, list) and len(body) > 1 and body[1] else []
            self.cache.set(key, rows)
        page = f"https://data.worldbank.org/indicator/{code}?locations="
        return [
            DataPoint(
                indicator=name,
                label=label,
                unit=unit,
                country=r["country"]["value"],
                year=int(r["date"]),
                value=r["value"],
                url=page + r["country"]["id"],
            )
            for r in rows
            if r.get("value") is not None
        ]
