import os
import time

import pytest

from utils.task_log_retention import prune_task_logs


def test_prunes_expired_task_logs_and_skips_open_recent_and_unrelated_files(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    old = time.time() - 64 * 86_400
    nearly_expired = time.time() - 30 * 86_400 - 3_600

    def create_log(name, modified=old):
        path = logs / name
        path.write_text("Synthetic task log\n")
        os.utime(path, (modified, modified))
        return path

    manual = create_log("manual_20260101_120000.log")
    notifications = create_log("notifications_20260101.log")
    open_task_log = create_log("daily_20260101_120000.log")
    recent = create_log("notifications_recent.log", time.time() - 60)
    current_retention = create_log("update_recent.log", nearly_expired)
    unrelated = create_log("system.log")
    outside = tmp_path / "manual_outside.log"
    outside.touch()
    os.utime(outside, (old, old))
    symlink = logs / "manual_symbolic.log"
    symlink.symlink_to(outside)
    symlink_directory = logs / "linked_directory"
    symlink_directory.symlink_to(tmp_path, target_is_directory=True)

    with open_task_log.open("a"):
        assert prune_task_logs(logs, 30) == 2
        assert open_task_log.is_file()

    assert not manual.exists()
    assert not notifications.exists()
    assert recent.is_file()
    assert current_retention.is_file()
    assert unrelated.is_file()
    assert outside.is_file() and symlink.is_symlink() and symlink_directory.is_symlink()
    assert prune_task_logs(logs, 30) == 1
    assert not open_task_log.exists()


def test_invalid_retention_keeps_logs(tmp_path):
    log = tmp_path / "manual_fixture.log"
    log.touch()
    with pytest.raises(ValueError, match="LOG_KEEP_DAYS"):
        prune_task_logs(tmp_path, -1)
    assert log.exists()
