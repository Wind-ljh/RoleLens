"""Southwest University (SWU) campus scraper wrapper (backward-compatible).

Delegates directly to the generic config-driven `YunjiuyeCampusScraper` while
preserving `SwuCampusScraper` and `decode_cqbys_inline_fragments` imports.
"""

from __future__ import annotations

from worker.scrapers.yunjiuye_campus import (
    DETAIL_HREF_RE,
    GENERIC_UNZIP_RE,
    UniversitySchoolConfig,
    YunjiuyeCampusScraper,
    decode_cqbys_inline_fragments,
)

SWU_DEFAULT_CONFIG = UniversitySchoolConfig(
    source_platform="swu_cqbys",
    school_name="西南大学",
    channel="swu_campus",
    endpoint_url="https://swu.cqbys.com/campus",
    template="cqbys",
    default_limit=20,
)


class SwuCampusScraper(YunjiuyeCampusScraper):
    """Backward-compatible scraper class for https://swu.cqbys.com/campus."""

    source_platform = "swu_cqbys"
    source_channel = "swu_campus"
    endpoint_url = "https://swu.cqbys.com/campus"

    def __init__(self, detail_delay_seconds: float = 0.12, max_pages: int = 2) -> None:
        super().__init__(
            school=SWU_DEFAULT_CONFIG,
            detail_delay_seconds=detail_delay_seconds,
            max_pages=max_pages,
        )


__all__ = [
    "DETAIL_HREF_RE",
    "GENERIC_UNZIP_RE",
    "SwuCampusScraper",
    "decode_cqbys_inline_fragments",
]
