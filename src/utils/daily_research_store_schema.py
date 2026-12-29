"""SQLite DDL bootstrap and idempotent schema migrations for DailyResearchStore."""

from __future__ import annotations

from datetime import datetime
import json
import sqlite3
from typing import Any


def initialize_daily_research_schema(self) -> None:
    from utils.daily_research_store import PAPER_ACTIVITY_SQL, PAPER_PUBLISHED_SQL, _HISTORY_MAINTENANCE_ORDER, _HISTORY_MAINTENANCE_PARENT, _SUPPLEMENT_BACKLOG_ORDER, _SUPPLEMENT_BACKLOG_READY
    with self._connect() as conn:
        # Records which one-time data migrations already completed.  It is
        # created first because the migrations below consult it before they
        # scan or rewrite completed rows.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                migration TEXT PRIMARY KEY,
                applied_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS daily_runs (
                run_id TEXT PRIMARY KEY,
                started_at TEXT NOT NULL,
                scan_started_at TEXT,
                scan_days INTEGER,
                scanned_sources_json TEXT,
                scan_window_options_json TEXT,
                scan_source_days_json TEXT,
                completed_at TEXT,
                status TEXT NOT NULL,
                total_papers INTEGER DEFAULT 0,
                error TEXT,
                report_paths_json TEXT,
                run_kind TEXT NOT NULL DEFAULT 'daily',
                run_owner TEXT
            )
            """
        )
        self._migrate_run_scan_state(conn)
        self._migrate_run_tracking(conn)
        self._run_migration(conn, "daily_run_retry", self._migrate_daily_run_retry)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_daily_runs_started "
            "ON daily_runs(started_at, run_id)"
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS daily_papers (
                source TEXT NOT NULL,
                paper_id TEXT NOT NULL,
                canonical_id TEXT NOT NULL DEFAULT '',
                version INTEGER NOT NULL DEFAULT 0,
                entity_id TEXT,
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                run_id TEXT,
                paper_json TEXT NOT NULL,
                score_json TEXT,
                score_audit_json TEXT,
                abstract_cn TEXT,
                analysis_json TEXT,
                scored_at TEXT,
                translated_at TEXT,
                analyzed_at TEXT,
                score_input_fingerprint TEXT,
                translation_input_fingerprint TEXT,
                analysis_input_fingerprint TEXT,
                completed_at TEXT,
                last_error TEXT,
                tldr_status TEXT NOT NULL DEFAULT 'pending',
                report_repair_status TEXT NOT NULL DEFAULT 'not_needed',
                report_repair_error TEXT,
                legacy_report_at TEXT,
                queue_scope TEXT NOT NULL DEFAULT 'daily',
                backfill_target_date TEXT,
                PRIMARY KEY (source, paper_id)
            )
            """
        )
        self._run_migration(conn, "paper_identity", self._migrate_paper_identity)
        # Quarantining pre-scope backfill leftovers is a one-time repair; the
        # modern write path already stores the correct queue scope, so the
        # unconditional UPDATE plus EXISTS subquery must not rescan
        # ``daily_papers`` on every process start.
        self._run_migration(
            conn, "paper_queue_scope", self._migrate_paper_queue_scope
        )
        self._run_migration(conn, "stage_state", self._migrate_stage_state)
        self._run_migration(conn, "tldr_state", self._migrate_tldr_state)
        self._migrate_report_repair_state(conn)
        self._migrate_legacy_report_timestamp(conn)
        self._migrate_stage_fingerprints(conn)
        self._migrate_score_audit_state(conn)
        self._migrate_paper_edits(conn)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_daily_papers_run ON daily_papers(run_id)")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_daily_papers_completed ON daily_papers(completed_at)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_daily_papers_scope_pending "
            "ON daily_papers(queue_scope, completed_at)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_daily_papers_identity "
            "ON daily_papers(source, canonical_id, version)"
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS paper_deliveries (
                delivery_id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL,
                source TEXT NOT NULL,
                paper_id TEXT NOT NULL,
                canonical_id TEXT NOT NULL,
                version INTEGER NOT NULL DEFAULT 0,
                report_path TEXT,
                report_at TEXT,
                delivered_at TEXT NOT NULL,
                UNIQUE(run_id, source, paper_id)
            )
            """
        )
        self._run_migration(
            conn, "delivery_identity", self._migrate_delivery_identity
        )
        self._migrate_delivery_report_timestamp(conn)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_paper_deliveries_identity "
            "ON paper_deliveries(source, canonical_id, version)"
        )
        self._migrate_delivery_exact_version_constraint(conn)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_paper_deliveries_paper "
            "ON paper_deliveries(source, paper_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_paper_deliveries_delivered "
            "ON paper_deliveries(delivered_at, run_id, source, paper_id)"
        )

        # An outbox makes notification delivery independent from paper completion.
        # A notification can be retried without allowing the paper back into a
        # later daily scan as a supposedly new result.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS notification_outbox (
                outbox_id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL,
                event_type TEXT NOT NULL,
                channel TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                attempt_count INTEGER NOT NULL DEFAULT 0,
                next_attempt_at TEXT NOT NULL,
                claimed_at TEXT,
                claim_token TEXT,
                last_error TEXT,
                created_at TEXT NOT NULL,
                sent_at TEXT,
                UNIQUE(run_id, event_type, channel)
            )
            """
        )
        self._run_migration(conn, "notification_claim_token", self._migrate_notification_claim_token)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_notification_outbox_pending "
            "ON notification_outbox(status, next_attempt_at)"
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS maintenance_outbox (
                task_key TEXT PRIMARY KEY,
                payload_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                attempt_count INTEGER NOT NULL DEFAULT 0,
                next_attempt_at TEXT NOT NULL,
                claimed_at TEXT,
                last_error TEXT,
                created_at TEXT NOT NULL,
                completed_at TEXT
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_maintenance_outbox_pending "
            "ON maintenance_outbox(status, next_attempt_at)"
        )

        # A per-source checkpoint is advanced only in the same
        # transaction that completes a successful daily scan/report.  If
        # any fetch, scoring, translation, analysis, report generation,
        # or final delivery commit fails, its old checkpoint remains in
        # place and the next run expands its lookback window instead of
        # letting those papers age out of the fixed daily scan window.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS daily_scan_watermarks (
                source TEXT PRIMARY KEY,
                successful_scan_started_at TEXT NOT NULL,
                run_id TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        self._run_migration(conn, "initial_scan_windows", self._migrate_initial_scan_windows)
        # Scan receipts complement the checkpoint; they never replace it.
        # A watermark answers "what interval is safe to recover from?",
        # while this table answers "what did this run actually query?".
        # Keep failed receipts too: they are exactly the evidence needed to
        # distinguish a genuinely quiet day from an incomplete scan.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS daily_scan_receipts (
                receipt_id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL,
                source TEXT NOT NULL,
                status TEXT NOT NULL,
                receipt_json TEXT NOT NULL,
                recorded_at TEXT NOT NULL,
                UNIQUE(run_id, source)
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_daily_scan_receipts_run "
            "ON daily_scan_receipts(run_id, receipt_id)"
        )
        # Append-only, cross-workflow source observations.  Daily scan
        # receipts remain the authoritative checkpoint evidence and keep
        # their one-row-per-run/source shape; this table additionally
        # records historical range scans, supplement metadata lookups and
        # optional enrichment requests for the health panel.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS source_health_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT,
                task_kind TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('succeeded', 'failed')),
                candidate_count INTEGER,
                error_summary TEXT,
                occurred_at TEXT NOT NULL,
                origin_key TEXT UNIQUE
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_source_health_events_source_time "
            "ON source_health_events(source, occurred_at DESC, event_id DESC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_source_health_events_status_time "
            "ON source_health_events(source, status, occurred_at DESC, event_id DESC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_source_health_events_time "
            "ON source_health_events(occurred_at DESC, source, status)"
        )
        self._backfill_source_health_events(conn)
        self._migrate_backfill_target_dates(conn)
        conn.execute("""CREATE TABLE IF NOT EXISTS openalex_work_aliases (
            source TEXT NOT NULL, work_id TEXT NOT NULL, paper_id TEXT NOT NULL,
            PRIMARY KEY (source, work_id)
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS daily_backfill_scanned_sources (
            target_date TEXT NOT NULL, source TEXT NOT NULL, PRIMARY KEY (target_date, source)
        )""")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_daily_papers_backfill_pending "
            "ON daily_papers(queue_scope, backfill_target_date, completed_at)"
        )
        # Small key/value scratch state for cross-run decisions such as
        # "this remote version was already announced". Values are opaque
        # strings owned by the caller; nothing here is ever deleted.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS app_state (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS history_maintenance_progress (
                request_id TEXT PRIMARY KEY,
                progress_json TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_history_maintenance_order "
            f"ON history_maintenance_progress (({_HISTORY_MAINTENANCE_ORDER}) DESC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_history_maintenance_parent "
            f"ON history_maintenance_progress (({_HISTORY_MAINTENANCE_PARENT}))"
        )
        # LLM token usage per run and model, persisted when a run ends.
        # Trend runs use a synthetic run id and mode='trend_research'.
        # Rows are append-only history; nothing is ever pruned.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS run_token_usage (
                run_id TEXT NOT NULL,
                mode TEXT NOT NULL DEFAULT 'daily_research',
                model TEXT NOT NULL,
                prompt_tokens INTEGER NOT NULL DEFAULT 0,
                cached_prompt_tokens INTEGER NOT NULL DEFAULT 0,
                completion_tokens INTEGER NOT NULL DEFAULT 0,
                total_tokens INTEGER NOT NULL DEFAULT 0,
                recorded_at TEXT NOT NULL,
                PRIMARY KEY (run_id, model)
            )
            """
        )
        self._migrate_token_usage_cached_input(conn)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_run_token_usage_recorded "
            "ON run_token_usage(recorded_at)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_run_token_usage_recorded_order "
            "ON run_token_usage(recorded_at, run_id, model)"
        )
        # Lightweight health observations from *real* LLM calls.  They
        # intentionally sit beside run/token history so the WebUI can
        # inspect one authoritative local database without making an
        # extra paid provider request.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS llm_health_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                role TEXT NOT NULL CHECK (role IN ('cheap', 'smart')),
                model TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('succeeded', 'failed')),
                error_summary TEXT,
                occurred_at TEXT NOT NULL,
                auth_mode TEXT NOT NULL DEFAULT '',
                provider_id TEXT NOT NULL DEFAULT '',
                connection_fingerprint TEXT NOT NULL DEFAULT ''
            )
            """
        )
        self._migrate_llm_health_identity(conn)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_llm_health_events_role_time "
            "ON llm_health_events(role, occurred_at DESC, event_id DESC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_llm_health_events_model_status_time "
            "ON llm_health_events(role, model, auth_mode, provider_id, connection_fingerprint, "
            "status, occurred_at DESC, event_id DESC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_llm_health_events_time "
            "ON llm_health_events(occurred_at DESC, role, model, auth_mode, "
            "provider_id, connection_fingerprint, status)"
        )
        # Reader-owned paper preferences (like/dislike). Rows are never
        # deleted: clearing a preference writes 'none' so the history of
        # what was marked stays intact. Snapshots of title/authors keep
        # each row self-contained even if the paper is later re-queued.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS paper_preferences (
                source TEXT NOT NULL,
                paper_id TEXT NOT NULL,
                canonical_id TEXT,
                version INTEGER,
                preference TEXT NOT NULL
                    CHECK (preference IN ('like', 'dislike', 'none')),
                title TEXT NOT NULL,
                authors_json TEXT NOT NULL DEFAULT '[]',
                categories_json TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (source, paper_id)
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_paper_preferences_updated "
            "ON paper_preferences(updated_at)"
        )

        # Learned-preference evidence. Rows are upserted in place (never
        # deleted), so a changed opinion updates its own contribution and
        # the aggregate weight evolves with every new signal.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS preference_learning_signals (
                source TEXT NOT NULL,
                paper_id TEXT NOT NULL,
                term TEXT NOT NULL,
                term_type TEXT NOT NULL
                    CHECK (term_type IN ('keyword', 'author')),
                signal_kind TEXT NOT NULL
                    CHECK (signal_kind IN ('preference', 'v1_pass')),
                signal REAL NOT NULL,
                recorded_at TEXT NOT NULL,
                PRIMARY KEY (source, paper_id, term, term_type, signal_kind)
            )
            """
        )
        # Retired Zotero preference-signal tables are kept in place so
        # opening an existing database preserves its schema and data.
        # Current Zotero ranking uses only keyword_library_* snapshots;
        # these tables are intentionally never read or written at runtime.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS zotero_preference_signals (
                item_identity TEXT NOT NULL,
                term TEXT NOT NULL,
                term_type TEXT NOT NULL
                    CHECK (term_type IN ('keyword', 'author')),
                signal REAL NOT NULL,
                synced_at TEXT NOT NULL,
                PRIMARY KEY (item_identity, term, term_type)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS zotero_sync_state (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                library_kind TEXT NOT NULL,
                library_id TEXT NOT NULL,
                collection_keys_json TEXT NOT NULL,
                papers INTEGER NOT NULL,
                synced_at TEXT NOT NULL
            )
            """
        )
        # Source-aware keyword library shared by manually configured,
        # reference-PDF and Zotero terms.  Item snapshots make an
        # incremental Zotero refresh possible: unchanged bibliographic
        # records keep their extracted terms without another LLM call.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS keyword_library_items (
                source TEXT NOT NULL
                    CHECK (source IN ('manual', 'reference', 'zotero')),
                scope_key TEXT NOT NULL,
                item_key TEXT NOT NULL,
                fingerprint TEXT NOT NULL DEFAULT '',
                observed_at TEXT,
                metadata_json TEXT NOT NULL DEFAULT '{}',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (source, scope_key, item_key)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS keyword_library_entries (
                source TEXT NOT NULL
                    CHECK (source IN ('manual', 'reference', 'zotero')),
                scope_key TEXT NOT NULL,
                item_key TEXT NOT NULL,
                term TEXT NOT NULL,
                term_key TEXT NOT NULL,
                term_type TEXT NOT NULL
                    CHECK (term_type IN ('keyword', 'author')),
                weight REAL NOT NULL,
                metadata_json TEXT NOT NULL DEFAULT '{}',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (
                    source, scope_key, item_key, term_key, term_type
                ),
                FOREIGN KEY (source, scope_key, item_key)
                    REFERENCES keyword_library_items(source, scope_key, item_key)
                    ON DELETE CASCADE
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_keyword_library_source_term "
            "ON keyword_library_entries(source, term_type, term_key)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_keyword_library_scope "
            "ON keyword_library_entries(source, scope_key, item_key)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_keyword_library_item_updated "
            "ON keyword_library_items(source, updated_at)"
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS keyword_library_sync_state (
                source TEXT NOT NULL,
                scope_key TEXT NOT NULL,
                items INTEGER NOT NULL,
                terms INTEGER NOT NULL,
                synced_at TEXT NOT NULL,
                PRIMARY KEY (source, scope_key)
            )
            """
        )
        # Completed LLM batches survive failed/changed collection syncs.
        # No collection key or active-snapshot foreign key belongs here.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS zotero_keyword_extraction_cache (
                library_kind TEXT NOT NULL CHECK (library_kind IN ('user', 'group')),
                library_id TEXT NOT NULL,
                item_key TEXT NOT NULL,
                content_fingerprint TEXT NOT NULL,
                extractor_fingerprint TEXT NOT NULL,
                terms_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                last_used_at TEXT NOT NULL,
                PRIMARY KEY (
                    library_kind, library_id, item_key,
                    content_fingerprint, extractor_fingerprint
                )
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_zotero_extraction_cache_last_used "
            "ON zotero_keyword_extraction_cache(last_used_at)"
        )

        # Papers that need a supplement run: legacy entries whose data is
        # incomplete (missing card / translation / analysis) and papers a
        # historical range scan found to be entirely missing.  Rows are
        # resolved by marking them delivered; failed fetch attempts stay
        # re-selectable so a later supplement run can retry them.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS supplement_backlog (
                backlog_id INTEGER PRIMARY KEY AUTOINCREMENT,
                source TEXT NOT NULL,
                canonical_id TEXT NOT NULL,
                version INTEGER NOT NULL DEFAULT 0,
                paper_id TEXT,
                reason TEXT NOT NULL
                    CHECK (reason IN (
                        'missing_data', 'missing_analysis',
                        'missing_translation', 'missed_scan'
                    )),
                detail TEXT,
                paper_json TEXT,
                published_day TEXT,
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'delivered', 'failed', 'skipped')),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                resolved_run_id TEXT,
                UNIQUE(source, canonical_id, version)
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_supplement_backlog_status "
            "ON supplement_backlog(status, reason, created_at)"
        )
        self._run_migration(
            conn, "supplement_backlog_published_day", self._migrate_supplement_backlog_day
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_supplement_backlog_day "
            "ON supplement_backlog(published_day, reason, status, created_at)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_supplement_backlog_ready_order "
            f"ON supplement_backlog({_SUPPLEMENT_BACKLOG_ORDER}) "
            f"WHERE {_SUPPLEMENT_BACKLOG_READY}"
        )

        # A requested historical date range is durable work, not merely a
        # transient WebUI click.  Each calendar day gets its own queue row
        # so the worker can process reports sequentially and retain the
        # remaining dates across a restart or a per-day failure.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS backfill_queue (
                backfill_id INTEGER PRIMARY KEY AUTOINCREMENT,
                batch_id TEXT NOT NULL,
                target_date TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'running', 'completed', 'failed')),
                requested_at TEXT NOT NULL,
                started_at TEXT,
                completed_at TEXT,
                run_id TEXT,
                error TEXT,
                retry_at REAL,
                UNIQUE(batch_id, target_date)
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_backfill_queue_pending "
            "ON backfill_queue(status, requested_at, target_date, backfill_id)"
        )
        self._run_migration(conn, "backfill_retry_at", self._migrate_backfill_retry_at)
        self._run_migration(conn, "paper_entities", self._migrate_paper_entities)
        activity = PAPER_ACTIVITY_SQL.format(table="")
        published = PAPER_PUBLISHED_SQL.format(table="")
        conn.execute(f"CREATE INDEX IF NOT EXISTS idx_daily_papers_activity "
                     f"ON daily_papers({activity} DESC, source, paper_id)")
        conn.execute(f"CREATE INDEX IF NOT EXISTS idx_daily_papers_entity_activity "
                     f"ON daily_papers(entity_id, {activity} DESC, source, paper_id)")
        conn.execute(f"CREATE INDEX IF NOT EXISTS idx_daily_papers_published ON daily_papers({published})")
        self._run_migration(conn, "paper_entity_link_state", self._migrate_paper_entity_link_state)
