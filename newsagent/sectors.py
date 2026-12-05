"""Fixed sector vocabulary used by extraction, with a price proxy for each.

The model must pick from these keys, so sector roll-ups group cleanly. The
Yahoo Finance symbol is the NSE sector index used for price context and
evaluation; None means no index with reliable daily history on Yahoo (checked
2026-12-05), and that sector's ideas carry no price data.
"""
from __future__ import annotations

SECTORS: dict[str, tuple[str, str | None]] = {
    # key: (display name, yfinance symbol)
    "banks": ("Banks", "^NSEBANK"),
    "psu_banks": ("PSU banks", "^CNXPSUBANK"),
    "financial_services": ("Financial services (NBFCs, insurers, AMCs, exchanges)", "NIFTY_FIN_SERVICE.NS"),
    "it_services": ("IT services", "^CNXIT"),
    "pharma_healthcare": ("Pharma and healthcare", "^CNXPHARMA"),
    "auto": ("Autos and auto components", "^CNXAUTO"),
    "fmcg": ("FMCG", "^CNXFMCG"),
    "metals_mining": ("Metals and mining", "^CNXMETAL"),
    "oil_gas": ("Oil and gas", "^CNXENERGY"),
    "power_utilities": ("Power and utilities", "^CNXENERGY"),
    "realty": ("Real estate", "^CNXREALTY"),
    "infra_construction": ("Infrastructure and construction", "^CNXINFRA"),
    "cement": ("Cement", None),
    "capital_goods_defence": ("Capital goods and defence", None),
    "telecom": ("Telecom", None),
    "chemicals": ("Chemicals", None),
    "consumer_discretionary": ("Consumer discretionary and retail", "^CNXCONSUM"),
    "media_entertainment": ("Media and entertainment", None),
    "aviation_logistics": ("Aviation and logistics", None),
    "agri_fertilisers": ("Agriculture and fertilisers", None),
    "textiles": ("Textiles", None),
}

SECTOR_KEYS = list(SECTORS)

# What belongs in each sector, shown to the model so it stops picking sectors
# by loose association (gold prices are not "metals_mining"; a Nifty forecast
# is not "financial_services").
SECTOR_NOTES: dict[str, str] = {
    "banks": "private and public sector banks: lending, deposits, NIMs, asset quality",
    "psu_banks": "state-owned banks only (SBI, PNB, Bank of Baroda, Canara...)",
    "financial_services": "NBFCs, housing finance, insurers, AMCs, brokers, exchanges, depositories, fintech lenders",
    "it_services": "IT services and software exporters (TCS, Infosys, Wipro...)",
    "pharma_healthcare": "drug makers, CDMOs, hospitals, diagnostics",
    "auto": "car, two-wheeler, truck and tractor makers, auto components, tyres",
    "fmcg": "packaged food, personal care, tobacco, beverages",
    "metals_mining": "steel, aluminium, zinc, copper, iron ore, coal miners (not gold or silver)",
    "oil_gas": "upstream oil and gas producers, refiners, oil marketing companies, gas distributors",
    "power_utilities": "power generation, transmission, distribution, renewables developers, power exchanges",
    "realty": "real estate developers",
    "infra_construction": "EPC contractors, roads, ports, airports, railways infrastructure",
    "cement": "cement makers",
    "capital_goods_defence": "industrial equipment, electricals, defence manufacturers, shipyards",
    "telecom": "telecom operators and tower companies",
    "chemicals": "specialty and commodity chemicals, agrochemicals",
    "consumer_discretionary": "retail, jewellery, durables, apparel, restaurants, quick commerce, travel and hotels",
    "media_entertainment": "broadcasters, film, music, gaming, digital media",
    "aviation_logistics": "airlines, shipping, logistics, warehousing",
    "agri_fertilisers": "fertilisers, sugar, seeds, agri commodities processors",
    "textiles": "textile and garment makers",
}


def display_name(key: str) -> str:
    return SECTORS.get(key, (key, None))[0]


def yf_symbol(key: str) -> str | None:
    return SECTORS.get(key, (key, None))[1]
