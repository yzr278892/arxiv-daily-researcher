import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from utils.daily_research_store import DailyResearchStore  # noqa: E402


class AppStateTests(unittest.TestCase):
    def test_app_state_round_trip_and_overwrite(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = DailyResearchStore(Path(temp_dir) / "state.db")
            self.assertIsNone(store.get_app_state("update_notified_version"))
            store.set_app_state("update_notified_version", "4.1")
            self.assertEqual(store.get_app_state("update_notified_version"), "4.1")
            store.set_app_state("update_notified_version", "4.2")
            self.assertEqual(store.get_app_state("update_notified_version"), "4.2")

    def test_app_state_table_added_to_existing_database(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "state.db"
            store = DailyResearchStore(db_path)
            store.start_run(total_papers=0)
            # 模拟旧库：删表后重连，_init_db 应补建 app_state。
            import sqlite3

            with sqlite3.connect(db_path) as conn:
                conn.execute("DROP TABLE app_state")
            reopened = DailyResearchStore(db_path)
            reopened.set_app_state("k", "v")
            self.assertEqual(reopened.get_app_state("k"), "v")



    def test_store_close_and_maintenance_prefix_like_escaping(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmpdir:
            store = DailyResearchStore(Path(tmpdir) / "state.db")
            store.enqueue_maintenance_task("webdav_after_report:run1", {"ok": True})
            store.enqueue_maintenance_task("webdavXafter_report:run2", {"ok": True})
            claimed = store.claim_due_maintenance_tasks(prefix="webdav_after_report:", limit=10)
            self.assertEqual([item["task_key"] for item in claimed], ["webdav_after_report:run1"])
            store.close()
            self.assertEqual(len(store._connections), 0)

    def test_keyword_database_closes_connections_after_context(self):
        import tempfile
        from keyword_tracker.database import KeywordDatabase
        with tempfile.TemporaryDirectory() as tmpdir:
            db = KeywordDatabase(Path(tmpdir) / "kw.db")
            with db._get_connection() as conn:
                conn.execute("SELECT 1").fetchone()
            with self.assertRaises(Exception):
                conn.execute("SELECT 1")

if __name__ == "__main__":
    unittest.main()
