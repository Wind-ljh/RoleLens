"""Unified compliant source scrapers for RoleLens all-major expansion."""

from worker.scrapers.base import BaseScraper, RawJobPayload, ScrapeResult
from worker.scrapers.iguopin import IguopinScraper
from worker.scrapers.meituan_campus import MeituanCampusScraper
from worker.scrapers.ncss_national import NcssNationalScraper
from worker.scrapers.swu_campus import SwuCampusScraper
from worker.scrapers.swu_ncss_internships import SwuNcssInternshipsScraper
from worker.scrapers.v2ex_jobs import V2exJobsScraper
from worker.scrapers.yunjiuye_campus import (
    UniversitySchoolConfig,
    YunjiuyeCampusScraper,
    build_university_scrapers,
    load_university_configs,
)

__all__ = [
    "BaseScraper",
    "IguopinScraper",
    "MeituanCampusScraper",
    "NcssNationalScraper",
    "RawJobPayload",
    "ScrapeResult",
    "SwuCampusScraper",
    "SwuNcssInternshipsScraper",
    "UniversitySchoolConfig",
    "V2exJobsScraper",
    "YunjiuyeCampusScraper",
    "build_university_scrapers",
    "load_university_configs",
]
