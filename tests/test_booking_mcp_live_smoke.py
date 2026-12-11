from types import SimpleNamespace
import io
import stat

import pytest

from scripts import check_booking_mcp_live as smoke


@pytest.mark.parametrize("env,expected", [
    ({}, (0, 0)),
    ({"SMOKE_USER_ID": "12", "SMOKE_BUSINESS_ID": "34"}, (12, 34)),
])
def test_scope(env, expected):
    assert smoke.scope(env) == expected


@pytest.mark.parametrize("uid,bid", [("1", ""), ("", "1"), ("0", "1"),
                                      ("1;echo", "1"), ("1", "-2"), ("1", "9"*19)])
def test_bad_scope(uid, bid):
    with pytest.raises(RuntimeError):
        smoke.scope({"SMOKE_USER_ID": uid, "SMOKE_BUSINESS_ID": bid})


@pytest.mark.parametrize("output", ["secret", "booking_mcp_smoke=host_ok\nsecret",
                                    "booking_mcp_smoke=secret"])
def test_probe_output_never_leaks(monkeypatch, capsys, output):
    monkeypatch.setattr(smoke, "run", lambda *a, **k: output)
    with pytest.raises(RuntimeError, match="unexpected probe output") as exc:
        smoke.check(None, "", smoke.HOST_CODES, {"host_ok"}, 65)
    assert "secret" not in str(exc.value)
    assert not capsys.readouterr().out


class FakeSftp:
    def __init__(self, desired):
        self.data = {target: desired[path] for path, target in smoke.FILES.items()}

    def lstat(self, path):
        return SimpleNamespace(st_mode=stat.S_IFREG | 0o644, st_uid=0)

    def open(self, path, mode):
        assert mode == "rb"
        return io.BytesIO(self.data[path])


@pytest.mark.parametrize("actor", [(0, 0), (12, 34)])
def test_smoke_uses_read_only_probes(monkeypatch, actor):
    desired = {path: b"reviewed" for path in smoke.FILES}
    sftp = FakeSftp(desired)
    monkeypatch.setattr(smoke, "verify_live", lambda sftp, desired: None)
    calls = []

    def run(client, command, timeout):
        calls.append(command)
        if command.startswith("python3 -B -c "):
            return smoke.PREFIX + "host_ok"
        assert command.startswith("docker exec ai-growth-os-api-1 python -B -c ")
        assert command.endswith(" %s %s" % actor)
        return smoke.PREFIX + ("growth_catalog_ok" if actor[0] else "growth_initialize_ok")

    monkeypatch.setattr(smoke, "run", run)
    smoke.smoke(None, sftp, desired, actor)
    assert len(calls) == 2


def test_installed_file_drift_blocks_network_probe(monkeypatch):
    desired = {path: b"reviewed" for path in smoke.FILES}
    sftp = FakeSftp(desired)
    sftp.data[next(iter(sftp.data))] = b"drift"
    monkeypatch.setattr(smoke, "verify_live", lambda *a: None)
    monkeypatch.setattr(smoke, "run", lambda *a, **k: pytest.fail("unexpected probe"))
    with pytest.raises(RuntimeError, match="installed file differs"):
        smoke.smoke(None, sftp, desired, (0, 0))


def test_host_failure_blocks_growth(monkeypatch):
    desired = {path: b"reviewed" for path in smoke.FILES}
    monkeypatch.setattr(smoke, "verify_live", lambda *a: None)
    calls = []
    def run(client, command, timeout):
        calls.append(command)
        return smoke.PREFIX + "host_auth_boundary_failed"
    monkeypatch.setattr(smoke, "run", run)
    with pytest.raises(RuntimeError, match="host_auth_boundary_failed"):
        smoke.smoke(None, FakeSftp(desired), desired, (0, 0))
    assert len(calls) == 1


def test_remote_probes_compile():
    compile(smoke.HOST_PROBE, "<host>", "exec")
    compile(smoke.GROWTH_PROBE, "<growth>", "exec")
