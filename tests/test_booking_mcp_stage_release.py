from types import SimpleNamespace
import io
import stat

import pytest

from scripts import release_booking_mcp_stage as stage


def test_apply_is_explicit_owner_dispatch_on_main():
    assert not stage.apply_requested({})
    valid = {"APPLY": "true", "GITHUB_REF": "refs/heads/main",
             "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_ACTOR": "owner",
             "GITHUB_REPOSITORY_OWNER": "owner"}
    assert stage.apply_requested(valid)
    for key, value in (("GITHUB_REF", "refs/heads/feature"),
                       ("GITHUB_EVENT_NAME", "push"),
                       ("GITHUB_ACTOR", "other"),
                       ("GITHUB_ACTOR", ""), ("APPLY", "TRUE")):
        with pytest.raises(RuntimeError):
            stage.apply_requested({**valid, key: value})


class FakeSftp:
    def __init__(self, desired):
        self.data = {stage.ROOT + "/" + p: desired[p] for p in stage.SHARED}
        self.writes = []

    def lstat(self, path):
        return SimpleNamespace(st_mode=stat.S_IFREG | 0o644)

    def open(self, path, mode):
        if mode == "rb":
            return io.BytesIO(self.data[path])
        assert mode == "wx" and path not in self.data
        outer = self

        class Writer(io.BytesIO):
            def close(self):
                outer.data[path] = self.getvalue()
                super().close()

        self.writes.append(path)
        return Writer()

    def chmod(self, path, mode):
        assert mode == 0o600


def test_default_preflight_never_writes_or_starts(monkeypatch):
    desired = {p: b"reviewed" for p in stage.BUNDLE}
    sftp = FakeSftp(desired)
    calls = []

    def run(client, cmd, timeout=45):
        calls.append(cmd)
        assert cmd.startswith("python3 -B -c ")
        return "booking_mcp_stage_host_preflight=ok"

    monkeypatch.setattr(stage, "run", run)
    stage.stage(None, sftp, desired, False)
    assert len(calls) == 1 and not sftp.writes


def test_drift_fails_before_remote_commands(monkeypatch):
    desired = {p: b"reviewed" for p in stage.BUNDLE}
    sftp = FakeSftp(desired)
    sftp.data[stage.ROOT + "/" + stage.SHARED[0]] = b"changed"
    monkeypatch.setattr(stage, "run", lambda *a, **k: pytest.fail("unexpected remote command"))
    with pytest.raises(RuntimeError, match="Backend drift"):
        stage.stage(None, sftp, desired, True)
    assert not sftp.writes


@pytest.mark.parametrize("fail", [False, True])
def test_apply_only_reviewed_bundle_and_always_cleanup(monkeypatch, fail):
    desired = {p: b"reviewed" for p in stage.BUNDLE}
    sftp = FakeSftp(desired)
    calls = []
    temp = stage.PREFIX + "Abc123DeFg"

    def run(client, cmd, timeout=45):
        calls.append(cmd)
        if cmd.startswith("python3 -B -c "):
            return "booking_mcp_stage_host_preflight=ok"
        if cmd.startswith("umask "):
            return temp
        if cmd.startswith("python3 -B "):
            assert cmd.endswith(" --apply")
            if fail:
                raise RuntimeError("stage failed")
            return "booking_mcp_stage=installed_not_started"
        assert cmd.startswith(("install -d ", "rm -rf -- "))
        return ""

    monkeypatch.setattr(stage, "run", run)
    if fail:
        with pytest.raises(RuntimeError, match="stage failed"):
            stage.stage(None, sftp, desired, True)
    else:
        stage.stage(None, sftp, desired, True)
    assert set(sftp.writes) == {temp + "/" + p for p in stage.BUNDLE}
    assert calls[-1] == "rm -rf -- " + temp
    assert not any(cmd.startswith(("systemctl start", "systemctl enable")) for cmd in calls)


def test_unexpected_temp_path_is_never_used(monkeypatch):
    desired = {p: b"reviewed" for p in stage.BUNDLE}
    sftp = FakeSftp(desired)
    calls = []

    def run(client, cmd, timeout=45):
        calls.append(cmd)
        return "booking_mcp_stage_host_preflight=ok" if len(calls) == 1 else "/etc"

    monkeypatch.setattr(stage, "run", run)
    with pytest.raises(RuntimeError, match="Unexpected staging directory"):
        stage.stage(None, sftp, desired, True)
    assert len(calls) == 2 and not sftp.writes
