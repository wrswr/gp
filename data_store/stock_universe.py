"""Single source of truth for the currently supported research stock universe.

Current default collection scope: ordinary, non-ST stocks on the Shanghai and
Shenzhen main boards.  STAR, ChiNext, Beijing, B shares, indices, and ST/*ST
stocks are out of scope until the project owner expands this policy.
"""
from __future__ import annotations

import re


# Keep aligned with the project's main-board market-data and intraday adapters.
SH_SZ_MAINBOARD_PREFIXES = ("000", "001", "002", "003", "600", "601", "603", "605")
CURRENT_STOCK_UNIVERSE = "shenzhen_shanghai_mainboard_non_st"
CURRENT_STOCK_UNIVERSE_LABEL = "沪深主板 A 股（已识别 ST/*ST 排除）"
# Do not classify ordinary English names such as "Stock" or "Stellar" as ST.
# In A-share names the risk-warning prefix is followed by a separator or a
# non-ASCII company-name character (usually Chinese), while an ASCII letter or
# digit continues an ordinary token.
_ST_NAME_PREFIX = re.compile(r"^(?:S\*ST|\*?ST|SST)(?=$|[^A-Za-z0-9])", re.IGNORECASE)


def normalize_stock_code(value: object) -> str:
    digits = re.sub(r"\D", "", str(value or ""))
    return digits if len(digits) == 6 else ""


def normalize_sh_sz_mainboard_ts_code(value: object) -> str:
    """Return a canonical exchange-qualified main-board code.

    Bare six-digit codes are qualified from the project's explicit board
    prefixes. A supplied suffix must agree with that mapping; it is never
    silently discarded and guessed again.
    """
    text = str(value or "").strip().upper()
    match = re.fullmatch(r"([0-9]{6})(?:\.([A-Z]{2,3}))?", text)
    if not match:
        return ""
    digits, supplied_exchange = match.groups()
    if digits.startswith(("600", "601", "603", "605")):
        expected_exchange = "SH"
    elif digits.startswith(("000", "001", "002", "003")):
        expected_exchange = "SZ"
    else:
        return ""
    if supplied_exchange and supplied_exchange != expected_exchange:
        return ""
    return f"{digits}.{expected_exchange}"


def is_sh_sz_mainboard_code(value: object) -> bool:
    code = normalize_stock_code(value)
    return bool(code and code.startswith(SH_SZ_MAINBOARD_PREFIXES))


def is_st_security_name(value: object) -> bool:
    return bool(_ST_NAME_PREFIX.match(str(value or "").strip()))


def is_current_stock_universe_member(code: object, name: object = "") -> bool:
    """Current collection policy; broaden only by an explicit project decision."""
    return is_sh_sz_mainboard_code(code) and not is_st_security_name(name)


def current_stock_universe_rejection(code: object, name: object = "") -> str:
    """Return a stable rejection reason, or an empty string when in scope.

    A name is optional because several historical/manual APIs receive only a
    six-digit code. Board membership is always checked; known ST names are
    rejected whenever the current source or request provides the name.
    """
    normalized = normalize_stock_code(code)
    if not normalized:
        return "invalid_stock_code"
    if not is_sh_sz_mainboard_code(normalized):
        return "outside_sh_sz_mainboard"
    if is_st_security_name(name):
        return "st_security"
    return ""


def require_current_stock_universe(code: object, name: object = "") -> str:
    """Return normalized code or raise a user-safe ValueError outside scope."""
    normalized = normalize_stock_code(code)
    reason = current_stock_universe_rejection(normalized, name)
    if reason:
        raise ValueError(
            f"当前版本仅支持{CURRENT_STOCK_UNIVERSE_LABEL}；"
            f"代码 {normalized or str(code or '').strip()} 不在当前研判范围内（{reason}）。"
        )
    return normalized
