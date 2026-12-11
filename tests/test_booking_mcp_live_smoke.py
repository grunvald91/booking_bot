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


def test_servgo_resolver_compiles():
    from scripts import resolve_booking_mcp_scope as resolver
    for source in (resolver.GROWTH_SCOPE, resolver.HOST_SCOPE):
        compile(source, "<scope>", "exec")


def test_resolve_linked_configured_owner(monkeypatch, capsys):
    from scripts import resolve_booking_mcp_scope as resolver
    calls = []
    def run(client, command, timeout):
        calls.append(command)
        return resolver.PREFIX + ("12:34,56" if len(calls) == 1 else "56")
    monkeypatch.setattr(resolver, "run", run)
    assert resolver.resolve_servgo_scope(None) == (12, 56)
    assert len(calls) == 2
    assert calls[0].startswith("python3 -B -c ")
    assert calls[1].startswith("docker exec ai-growth-os-api-1 ")
    assert calls[1].endswith(" 34 56")
    assert capsys.readouterr().out.strip() == "booking_mcp_scope=configured_owner_unique_link_verified"


@pytest.mark.parametrize("response", ["configured_smoke_owner_missing", "configured_smoke_business_not_owned",
                                      "owner_companies_missing", "owner_scope_unavailable"])
def test_owner_scope_fails_closed(monkeypatch, response):
    from scripts import resolve_booking_mcp_scope as resolver
    calls = []
    def run(*args, **kwargs):
        calls.append(args)
        return resolver.PREFIX + response
    monkeypatch.setattr(resolver, "run", run)
    with pytest.raises(RuntimeError, match=response):
        resolver.resolve_servgo_scope(None)
    assert len(calls) == 1


@pytest.mark.parametrize("response", ["0:1", "1:0", "1:2;echo secret", "12:34\nsecret",
                                       "unknown_secret", "1:" + ",".join(map(str, range(1, 102))), "12:34,34"])
def test_owner_scope_redacts_unexpected_output(monkeypatch, response):
    from scripts import resolve_booking_mcp_scope as resolver
    monkeypatch.setattr(resolver, "run", lambda *a, **k: resolver.PREFIX + response)
    with pytest.raises(RuntimeError, match="unexpected owner response|duplicate owner candidates") as exc:
        resolver.resolve_servgo_scope(None)
    assert "secret" not in str(exc.value)


@pytest.mark.parametrize("response,reason", [
    ("owner_links_absent", "owner_links_absent"),
    ("99", "unexpected linked company"),
    ("34\nsecret", "unexpected linked company"),
])
def test_growth_selection_must_remain_in_owner_scope(monkeypatch, response, reason):
    from scripts import resolve_booking_mcp_scope as resolver
    results = iter(["12:34,56", response])
    monkeypatch.setattr(resolver, "run", lambda *a, **k: resolver.PREFIX + next(results))
    with pytest.raises(RuntimeError, match=reason) as exc:
        resolver.resolve_servgo_scope(None)
    assert "secret" not in str(exc.value)


def test_servgo_smoke_requires_catalog_and_read(monkeypatch):
    desired = {path: b"reviewed" for path in smoke.FILES}
    monkeypatch.setattr(smoke, "verify_live", lambda *a: None)
    monkeypatch.setattr(smoke, "resolve_servgo_scope", lambda client, **kwargs: (12, 34, None))
    calls = []
    def run(client, command, timeout):
        calls.append(command)
        if len(calls) == 1:
            return smoke.PREFIX + "host_ok"
        assert command.endswith(" 12 34 servgo")
        return smoke.PREFIX + "growth_servgo_catalog_and_read_ok"
    monkeypatch.setattr(smoke, "run", run)
    smoke.smoke(None, FakeSftp(desired), desired, (0, 0), verify_servgo=True)
    assert len(calls) == 2


def test_servgo_smoke_rejects_catalog_without_read(monkeypatch):
    desired = {path: b"reviewed" for path in smoke.FILES}
    monkeypatch.setattr(smoke, "verify_live", lambda *a: None)
    monkeypatch.setattr(smoke, "resolve_servgo_scope", lambda client, **kwargs: (12, 34, None))
    monkeypatch.setattr(smoke, "run", lambda client, command, timeout:
                        smoke.PREFIX + ("host_ok" if command.startswith("python3 ") else "growth_catalog_ok"))
    with pytest.raises(RuntimeError, match="growth_catalog_ok"):
        smoke.smoke(None, FakeSftp(desired), desired, (0, 0), verify_servgo=True)


def test_servgo_scope_conflict_rejected_before_connection(monkeypatch):
    monkeypatch.setenv("SMOKE_VERIFY_SERVGO", "true")
    monkeypatch.setenv("SMOKE_USER_ID", "12")
    monkeypatch.setenv("SMOKE_BUSINESS_ID", "34")
    monkeypatch.setattr(smoke, "connect", lambda *a: pytest.fail("unexpected connection"))
    with pytest.raises(RuntimeError, match="not both"):
        smoke.main()


def test_owner_scope_does_not_truncate_to_five():
    from scripts import resolve_booking_mcp_scope as resolver
    assert resolver.parse_owner_candidates("12:1,2,3,4,5,6") == (12, (1,2,3,4,5,6))


@pytest.mark.parametrize("reason", ["owner_links_absent", "owner_links_ambiguous",
                                   "owner_links_dangling", "owner_links_mixed_invalid"])
def test_transport_only_uses_configured_owner_but_reports_link_blocker(monkeypatch, reason, capsys):
    from scripts import resolve_booking_mcp_scope as resolver
    results = iter(["12:34,56", reason])
    monkeypatch.setattr(resolver, "run", lambda *a, **k: resolver.PREFIX + next(results))
    assert resolver.resolve_servgo_scope(None, allow_transport_only=True) == (12,34,reason)
    assert capsys.readouterr().out.strip() == resolver.PREFIX + reason


def test_transport_success_does_not_pass_dispatcher_link_gate(monkeypatch):
    desired = {path: b"reviewed" for path in smoke.FILES}
    monkeypatch.setattr(smoke, "verify_live", lambda *a: None)
    monkeypatch.setattr(smoke, "resolve_servgo_scope",
                        lambda client, **kwargs: (12,34,"owner_links_absent"))
    calls = []
    def run(client, command, timeout):
        calls.append(command)
        return smoke.PREFIX + ("host_ok" if len(calls) == 1 else "growth_servgo_catalog_and_read_ok")
    monkeypatch.setattr(smoke, "run", run)
    with pytest.raises(RuntimeError, match="Authorized MCP read succeeded; dispatcher link blocked: owner_links_absent"):
        smoke.smoke(None, FakeSftp(desired), desired, (0,0), verify_servgo=True)
    assert len(calls) == 2


def test_growth_progress_markers_are_visible(monkeypatch, capsys):
    codes = ["growth_auth_boundary_ok", "growth_rest_catalog_ok",
             "growth_sdk_initialize_ok", "growth_raw_rpc_internal_error",
             "growth_sdk_list_failed"]
    output = "\n".join(smoke.PREFIX + code for code in codes)
    monkeypatch.setattr(smoke, "run", lambda *a, **k: output)
    with pytest.raises(RuntimeError, match="growth_sdk_list_failed"):
        smoke.check(None, "", smoke.GROWTH_CODES, {"growth_catalog_ok"}, 90)
    assert capsys.readouterr().out.strip() == output


@pytest.mark.parametrize("line", ["untrusted secret", "booking_mcp_smoke=secret",
                                 "booking_mcp_smoke=growth_catalog_ok"])
def test_growth_progress_redacts_entire_malformed_output(monkeypatch, capsys, line):
    output = "\n".join([smoke.PREFIX + "growth_sdk_initialize_ok", line,
                       smoke.PREFIX + "growth_sdk_list_failed"])
    monkeypatch.setattr(smoke, "run", lambda *a, **k: output)
    with pytest.raises(RuntimeError, match="unexpected probe output"):
        smoke.check(None, "", smoke.GROWTH_CODES, {"growth_catalog_ok"}, 90)
    assert not capsys.readouterr().out


def test_catalogue_accepts_exact_sdk_list_or_envelope():
    import ast
    tree = ast.parse(smoke.GROWTH_PROBE)
    selected = [node for node in tree.body if
                (isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
                 and node.targets[0].id == "EXPECTED")
                or (isinstance(node, ast.FunctionDef) and node.name == "catalogue_matches")]
    namespace = {}
    exec(compile(ast.Module(body=selected, type_ignores=[]), "<catalogue>", "exec"), namespace)
    names = namespace["EXPECTED"]
    matches = namespace["catalogue_matches"]
    tools = [SimpleNamespace(name=name) for name in sorted(names)]
    assert matches(tools)
    assert matches(SimpleNamespace(tools=tools))
    assert not matches(tools[:-1])
    assert not matches(tools[:-1] + [tools[0]])
    assert not matches(tools[:-1] + [SimpleNamespace(name="confirm_booking")])
    assert not matches(None)
