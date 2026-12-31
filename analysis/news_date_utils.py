"""Conservative publication-date extraction helpers for news sources."""
from __future__ import annotations

import re
from datetime import datetime
from zoneinfo import ZoneInfo as _ZoneInfo
_CN_TZ = _ZoneInfo("Asia/Shanghai")
def _cn_now():
    return datetime.now(_CN_TZ)



def extract_sina_article_date(href: str) -> str:
    """Extract an explicit calendar date from a Sina article URL.

    Sina ``/articles/view/<uid>/<article_id>`` URLs contain long numeric
    identifiers. Treating any eight consecutive digits as YYYYMMDD turns those
    identifiers into impossible publication dates and contaminates downstream
    point-in-time evidence checks. If the URL has no explicit separated date,
    leave it unknown and let the evidence gate fail closed.
    """
    match = re.search(r'(?<!\d)((?:19|20)\d{2})[-/](\d{1,2})[-/](\d{1,2})(?!\d)', str(href or ''))
    if not match:
        return ''
    try:
        parsed = datetime(*(int(part) for part in match.groups()))
    except ValueError:
        return ''
    if parsed.date() > _cn_now().date():
        return ''
    return parsed.strftime('%Y-%m-%d')
