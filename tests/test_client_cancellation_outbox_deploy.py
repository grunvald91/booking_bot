"""Release guards for client cancellation; no production connection."""
from unittest.mock import Mock, patch

import pytest

from scripts import deploy_client_cancellation_outbox as deploy


def fixture_files():
    old = {path: b"old" for path in deploy.EXISTING}
    target = {path: b"new" for path in deploy.FILES}
    remote = dict(old)
    remote.update({
        "database/booking_changes.py": b"dependency",
        "bot/services/notification_events.py": b"dependency",
        "bot/services/webpush.py": b"dependency",
        "bot/services/push_binding.py": b"dependency",
        "bot/services/push_routes.py": b"dependency",
        "database/database.py": b"dependency",
    })
    return old, target, remote


def test_classification_refuses_drift_and_missing_existing():
    for path in deploy.EXISTING:
        assert deploy.classify_file(path, b"old", b"old", b"new") == "deploy"
        assert deploy.classify_file(path, b"new", b"old", b"new") == "skip"
        for value in (None, b"unexpected"):
            with pytest.raises(RuntimeError, match="Production drift"):
                deploy.classify_file(path, value, b"old", b"new")
    for path in deploy.NEW:
        assert deploy.classify_file(path, None, None, b"new") == "create"
        assert deploy.classify_file(path, b"new", None, b"new") == "skip"
        with pytest.raises(RuntimeError, match="Production drift"):
            deploy.classify_file(path, b"unexpected", None, b"new")


def test_preflight_has_no_writes():
    old, target, remote = fixture_files()
    with patch.object(deploy, "read_remote", side_effect=lambda _, p: remote.get(p)), \
         patch.object(deploy, "assert_services"), patch.object(deploy, "verify_routes"), patch.object(deploy, "verify_public_routes"), \
         patch.object(deploy, "put") as put, patch.object(deploy, "run") as run:
        deploy.release(Mock(), Mock(), target, old, apply=False)
        put.assert_not_called()
        run.assert_not_called()


def test_drift_stops_before_writes():
    old, target, remote = fixture_files()
    remote[deploy.EXISTING[0]] = b"unexpected"
    with patch.object(deploy, "read_remote", side_effect=lambda _, p: remote.get(p)), \
         patch.object(deploy, "assert_services"), patch.object(deploy, "verify_routes"), patch.object(deploy, "verify_public_routes"), \
         patch.object(deploy, "put") as put, patch.object(deploy, "run") as run:
        with pytest.raises(RuntimeError, match="Production drift"):
            deploy.release(Mock(), Mock(), target, old, apply=True)
        put.assert_not_called()
        run.assert_not_called()


def test_failed_health_check_restores_all_files_before_restart():
    old, target, remote = fixture_files()
    commands = []
    backups = {}

    def run(_, cmd, timeout=45):
        commands.append(cmd)
        parts = cmd.split()
        if parts[:2] == ["cp", "-p"]:
            source, dest = parts[2:]
            if ".bak.clientcancel." in dest:
                backups[dest] = remote[source.removeprefix(deploy.ROOT + "/")]
            else:
                remote[dest.removeprefix(deploy.ROOT + "/")] = backups[source]
        elif parts[:2] == ["rm", "-f"]:
            remote.pop(parts[2].removeprefix(deploy.ROOT + "/"), None)
        return ""

    def put(_, path, data, mode):
        remote[path.removeprefix(deploy.ROOT + "/")] = data

    sftp = Mock()
    sftp.stat.return_value.st_mode = 0o644
    with patch.object(deploy, "read_remote", side_effect=lambda _, p: remote.get(p)), \
         patch.object(deploy, "assert_services"), patch.object(deploy, "verify_routes"), patch.object(deploy, "verify_public_routes"), \
         patch.object(deploy, "put", side_effect=put), patch.object(deploy, "run", side_effect=run), \
         patch.object(deploy, "server_now", return_value="now"), \
         patch.object(deploy, "verify_backend", side_effect=[RuntimeError("health failure"), None]):
        with pytest.raises(RuntimeError, match="health failure"):
            deploy.release(Mock(), sftp, target, old, apply=True)
    assert all(remote[path] == old[path] for path in deploy.EXISTING)
    assert all(path not in remote for path in deploy.NEW)
    assert sum(cmd.startswith("systemctl stop") for cmd in commands) == 2
    assert sum(cmd.startswith("systemctl start") for cmd in commands) == 2

def test_migration_additive_and_only_outbox_tables():
    assert "create_outbox_tables" in deploy.MIGRATION
    assert "DROP" not in deploy.MIGRATION.upper()
    assert "DELETE" not in deploy.MIGRATION.upper()
    assert "UPDATE" not in deploy.MIGRATION.upper()

def test_worker_readiness_requires_success_after_last_failure():
    with patch.object(deploy, "run", side_effect=[
        "Cancellation outbox worker ready\nCancellation outbox worker failed: OperationalError",
        "Cancellation outbox worker ready\nCancellation outbox worker failed: OperationalError\nCancellation outbox worker ready",
    ]) as run, patch.object(deploy.time, "sleep"):
        deploy.verify_worker(Mock(), "now")
        assert run.call_count == 2


def test_worker_readiness_refuses_failed_worker():
    with patch.object(deploy, "run", return_value="Cancellation outbox worker failed: OperationalError"), \
         patch.object(deploy.time, "sleep"):
        with pytest.raises(RuntimeError, match="did not report readiness"):
            deploy.verify_worker(Mock(), "now")

def test_subsequent_release_recognizes_previous_main_version():
    for path in deploy.NEW:
        assert deploy.classify_file(path, b"previous-release", b"previous-release", b"next") == "deploy"
        with pytest.raises(RuntimeError, match="Production drift"):
            deploy.classify_file(path, None, b"previous-release", b"next")
        with pytest.raises(RuntimeError, match="Production drift"):
            deploy.classify_file(path, b"unknown", b"previous-release", b"next")

def test_legacy_http_boundary_checked_after_deploy():
    with patch.object(deploy, "run", side_effect=["410"] * 4 + [
        "302 https://servgo.ru/admin/schedule", "302 https://servgo.ru/admin/analytics",
        "302 https://servgo.ru/book/1?business_id=1",
    ]) as run:
        deploy.verify_legacy_retired(Mock())
        assert run.call_count == 7
    with patch.object(deploy, "run", return_value="401"):
        with pytest.raises(RuntimeError, match="expected 410"):
            deploy.verify_legacy_retired(Mock())

def test_idempotent_release_checks_live_worker_and_legacy_routes():
    old, targets, remote = fixture_files()
    remote.update(targets)
    with patch.object(deploy, "read_remote", side_effect=lambda _, p: remote.get(p)), \
         patch.object(deploy, "assert_services"), patch.object(deploy, "verify_routes"), \
         patch.object(deploy, "verify_public_routes"), patch.object(deploy, "verify_legacy_retired") as retired, \
         patch.object(deploy, "verify_worker") as worker, patch.object(deploy, "run", side_effect=["schema", "now"]):
        deploy.release(Mock(), Mock(), targets, old, apply=True)
        retired.assert_called_once()
        worker.assert_called_once()

def test_shutdown_ordering_refuses_preexisting_drift():
    from unittest.mock import MagicMock
    sftp = MagicMock()
    sftp.open.return_value.__enter__.return_value.read.return_value = b"unexpected"
    with patch.object(deploy, "run", return_value="loaded"):
        with pytest.raises(RuntimeError, match="Unexpected existing"):
            deploy.ordering_preflight(Mock(), sftp)


def test_shutdown_ordering_installs_exact_dropin_and_checks_live_unit():
    from unittest.mock import MagicMock
    sftp = MagicMock()
    sftp.open.return_value.__enter__.return_value.read.return_value = deploy.ORDERING
    with patch.object(deploy, "ordering_preflight", return_value=None), \
         patch.object(deploy, "put") as put, \
         patch.object(deploy, "run", side_effect=["", " ".join(deploy.ORDERING_DEPENDENCIES)]) as run:
        client = Mock()
        deploy.install_ordering(client, sftp, None)
        put.assert_called_once_with(sftp, deploy.ORDERING_PATH, deploy.ORDERING, 0o644)
        assert "systemctl daemon-reload" in run.call_args_list[0].args[1]
        assert "After" in run.call_args_list[1].args[1]
        assert "[Unit]\nAfter=postgresql@16-main.service redis-server.service" in deploy.ORDERING.decode()


def test_shutdown_ordering_rolls_back_only_new_dropin_on_failed_verification():
    with patch.object(deploy, "ordering_preflight", return_value=None), \
         patch.object(deploy, "put"), \
         patch.object(deploy, "run", side_effect=["", "network.target", "", ""]) as run:
        with pytest.raises(RuntimeError, match="ordering not loaded"):
            deploy.install_ordering(Mock(), Mock(), None)
        assert run.call_args_list[2].args[1] == "rm -f " + deploy.ORDERING_PATH
