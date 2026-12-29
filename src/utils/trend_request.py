"""Shared, side-effect-free validation for trend requests and report paths."""

from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime
from typing import Any


MAX_TREND_KEYWORDS = 32
MAX_TREND_KEYWORD_LENGTH = 500


class TrendRequestValidationError(ValueError):
    """A trend request is invalid before any source or model is contacted."""


def validate_trend_keywords(value: Any) -> list[str]:
    if not isinstance(value, list) or not value:
        raise TrendRequestValidationError("keywords must be a non-empty list")
    if len(value) > MAX_TREND_KEYWORDS:
        raise TrendRequestValidationError("keywords contains too many values")

    result = []
    for item in value:
        if not isinstance(item, str):
            raise TrendRequestValidationError("keywords entries must be strings")
        keyword = item.strip()
        if not keyword or not any(character.isalnum() for character in keyword):
            raise TrendRequestValidationError("keywords contains an invalid value")
        if len(keyword) > MAX_TREND_KEYWORD_LENGTH:
            raise TrendRequestValidationError(
                f"keywords entries must be at most {MAX_TREND_KEYWORD_LENGTH} characters"
            )
        if any(unicodedata.category(character) in {"Cc", "Cs"} for character in keyword):
            raise TrendRequestValidationError("keywords must not contain control characters")
        if keyword.startswith("-"):
            raise TrendRequestValidationError("keywords must not begin with a command option")
        # Slashes occur in legitimate terms such as spin/orbit coupling. Keep
        # those terms intact while rejecting absolute and parent-traversal
        # paths, including Windows and compatibility-character spellings.
        path_form = unicodedata.normalize("NFKC", keyword).replace("\\", "/")
        if (
            path_form.startswith("/")
            or ".." in path_form.split("/")
            or re.match(r"^[A-Za-z]:/", path_form)
        ):
            raise TrendRequestValidationError("keywords must not contain filesystem paths")
        result.append(keyword)
    return result


def validate_trend_dates(date_from: Any, date_to: Any) -> tuple[date, date]:
    if any(not isinstance(value, date) or isinstance(value, datetime) for value in (date_from, date_to)):
        raise TrendRequestValidationError("trend dates must be calendar dates")
    if date_from > date_to:
        raise TrendRequestValidationError("date_from must not be after date_to")
    return date_from, date_to
