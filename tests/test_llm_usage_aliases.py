from types import SimpleNamespace

import pytest

from utils.llm_usage import extract_token_usage


@pytest.mark.parametrize("usage", [
    {"prompt_tokens": 1000, "prompt_cache_hit_tokens": 800, "prompt_cache_miss_tokens": 200, "completion_tokens": 20},
    SimpleNamespace(prompt_tokens=1000, prompt_cache_hit_tokens=800, prompt_cache_miss_tokens=200, completion_tokens=20),
    {"prompt_cache_hit_tokens": 800, "prompt_cache_miss_tokens": 200, "completion_tokens": 20},
    {"prompt_tokens": 1000, "prompt_tokens_details": {"cached_tokens": 800}, "prompt_cache_hit_tokens": 800, "completion_tokens": 20},
])
def test_deepseek_cache_fields_are_counted_once(usage):
    assert extract_token_usage(usage) == (200, 800, 20)


def test_authoritative_nested_field_and_reported_total_take_precedence():
    assert extract_token_usage({"input_tokens": 100, "input_tokens_details": {"cached_tokens": 0},
                                "prompt_cache_hit_tokens": 80}) == (100, 0, 0)
    assert extract_token_usage({"prompt_tokens": 100, "prompt_cache_hit_tokens": 800}) == (0, 100, 0)
    assert extract_token_usage({"prompt_cache_hit_tokens": float("inf")}, 25) == (25, 0, 0)
