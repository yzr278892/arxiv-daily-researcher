"""Verify DailyResearchStore closes connections on context exit and cache eviction."""

from __future__ import annotations

from modern_webui import backend
from utils.daily_research_store import DailyResearchStore
from utils.llm_health import make_database_llm_health_recorder


def test_store_context_manager_closes_tracked_connections(tmp_path):
    db_path = tmp_path / "daily.db"
    with DailyResearchStore(db_path) as store:
        store.set_app_state("probe", "ok")
        assert len(store._connections) == 1
    assert len(store._connections) == 0


def test_backend_cache_invalidation_closes_evicted_stores(tmp_path):
    db_path = tmp_path / "cached.db"
    store = DailyResearchStore(db_path)
    store.set_app_state("probe", "1")
    assert len(store._connections) == 1
    with backend._RUNTIME_CACHE_LOCK:
        backend._STORE_CACHE[db_path] = store
    backend._invalidate_runtime_caches(clear_config=False, clear_store=True)
    assert len(store._connections) == 0


def test_database_llm_health_recorder_closes_owned_store(tmp_path):
    db_path = tmp_path / "health.db"
    recorder = make_database_llm_health_recorder(db_path)
    recorder("cheap", "test-model", True)
    assert recorder._store is not None
    owned = recorder._store
    assert len(owned._connections) == 1
    recorder.close()
    assert recorder._store is None
    assert len(owned._connections) == 0
