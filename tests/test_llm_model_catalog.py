"""Model discovery uses a bounded authenticated GET, never inference."""
from unittest.mock import patch

import httpx
import pytest

from utils.llm_model_catalog import ModelCatalogError, fetch_model_catalog, parse_model_catalog


def catalog_response(status, body, *, headers=None):
    observed = []
    real_client = httpx.Client

    def respond(request):
        observed.append(request)
        return httpx.Response(status, json=body, headers=headers)

    def client(**options):
        return real_client(**options, transport=httpx.MockTransport(respond))

    return observed, client


def test_discovery_keeps_aliases_and_only_reads_the_chosen_provider():
    observed, client = catalog_response(200, {"data": [
        {"id": "org/DeepSeek-Flash-custom", "display_name": "Flash"},
        {"id": "gpt6luna"}, {"id": "org/DeepSeek-Flash-custom"},
    ]})
    with patch("utils.llm_model_catalog.httpx.Client", side_effect=client):
        result = fetch_model_catalog("https://models.example.test/gateway/v1/", "fixture-catalog-key")
    assert [row["id"] for row in result["models"]] == ["gpt6luna", "org/DeepSeek-Flash-custom"]
    assert not result["truncated"]
    assert len(observed) == 1
    assert observed[0].method == "GET" and observed[0].url.path == "/gateway/v1/models"
    assert observed[0].headers["Authorization"] == "Bearer fixture-catalog-key"
    assert observed[0].content == b""


@pytest.mark.parametrize("status", [301, 401, 403, 404, 429, 500])
def test_failure_does_not_retry_redirect_or_expose_the_response(status):
    observed, client = catalog_response(status, {"error": "fixture-catalog-key; private upstream details"},
                                       headers={"Location": "https://elsewhere.example.test/models"})
    with patch("utils.llm_model_catalog.httpx.Client", side_effect=client), pytest.raises(ModelCatalogError) as error:
        fetch_model_catalog("https://models.example.test/v1", "fixture-catalog-key")
    assert len(observed) == 1
    assert "fixture-catalog-key" not in str(error.value) and "private" not in str(error.value)


def test_directory_is_bounded_and_malformed_rows_cannot_be_selected():
    result = parse_model_catalog({"models": ["model", "model", {"id": "model\ninvalid"}, {}, 1]})
    assert result == {"models": [{"id": "model", "display_name": "model"}], "truncated": False}
    with patch("utils.llm_model_catalog.MAX_CATALOG_MODELS", 2):
        result = parse_model_catalog(["first", "second", "third"])
    assert len(result["models"]) == 2 and result["truncated"]
    with pytest.raises(ModelCatalogError):
        parse_model_catalog({"error": "not a directory"})


def test_oversized_response_is_stopped_without_parsing_it():
    observed, client = catalog_response(200, {"data": [{"id": "long-model"}]})
    with patch("utils.llm_model_catalog.httpx.Client", side_effect=client), patch(
        "utils.llm_model_catalog.MAX_CATALOG_BYTES", 8,
    ), pytest.raises(ModelCatalogError, match="响应过大"):
        fetch_model_catalog("https://models.example.test/v1", "fixture-catalog-key")
    assert len(observed) == 1


def test_keyless_local_directory_sends_no_auth_header():
    observed, client = catalog_response(200, {"data": []})
    with patch("utils.llm_model_catalog.httpx.Client", side_effect=client):
        assert fetch_model_catalog("http://localhost:12345/v1", "")["models"] == []
    assert "Authorization" not in observed[0].headers
