from scripts.release_booking_mcp_backend import FILES, NEW, UNCHANGED, plan


def test_backend_release_accepts_only_reviewed_baseline_or_candidate():
    before = {p: None if p in NEW else b"old" for p in FILES}
    desired = {p: b"candidate" for p in FILES + UNCHANGED}
    current = {**before, **{p: desired[p] for p in UNCHANGED}}
    actions = plan(current, before, desired)
    assert all(actions[p] == "create" for p in NEW)
    assert all(actions[p] == "update" for p in FILES if p not in NEW)
    assert all(actions[p] == "already" for p in UNCHANGED)
    assert all(a == "already" for a in plan(desired, before, desired).values())
    current[UNCHANGED[0]] = b"live only"
    current[FILES[-1]] = b"live only"
    assert plan(current, before, desired)[UNCHANGED[0]] == "conflict"
    assert plan(current, before, desired)[FILES[-1]] == "conflict"


def test_sso_drift_summary_never_prints_live_literals_or_unknown_names():
    from scripts.release_booking_mcp_backend import sso_drift_summary
    old = b"SECRET = 'private'\ndef role(): return 'old-private'\ndef hidden_name(): pass\n"
    new = b"SECRET = 'public'\ndef role(): return 'new'\ndef route(): pass\n"
    assert sso_drift_summary(old, new) == {
        "module_context_equal": False,
        "complete_ordered_ast_equal": False,
        "ordered_ast_without_type_comments_equal": False,
        "live_order": ["context:0", "role", "<unrecognized>"],
        "reviewed_order": ["context:0", "role", "route"],
        "changed_known_definitions": ["role"],
        "missing_known_definitions": ["route"],
        "extra_definition_count": 1,
    }


def test_only_sso_formatting_drift_with_identical_ordered_ast_is_accepted():
    from scripts.stage_booking_mcp import reviewed_source_equal
    path = "web/api/routes/studio_sso.py"
    desired = b"def role():\n    return 'owner'\ndef check():\n    return role()\n"
    equivalent = b"# live formatting\ndef role(): return 'owner'\n\ndef check(): return role()\n"
    assert reviewed_source_equal(path, equivalent, desired)
    assert not reviewed_source_equal("web/api/routes/admin.py", equivalent, desired)
    assert not reviewed_source_equal(path, equivalent.replace(b"owner", b"admin"), desired)
    assert not reviewed_source_equal(path, b"def check(): return role()\ndef role(): return 'owner'\n", desired)
    assert not reviewed_source_equal(path, None, desired)
    before = {p: None if p in NEW else b"old" for p in FILES}
    candidate = {p: b"candidate" for p in FILES + UNCHANGED}
    candidate[path] = desired
    live = {**before, **{p: candidate[p] for p in UNCHANGED}, path: equivalent}
    assert plan(live, before, candidate)[path] == "equivalent"


def test_release_requires_authentication_not_only_validation(monkeypatch):
    import pytest
    from scripts import release_booking_mcp_backend as release
    for status in ("404", "422", "200", "503"):
        monkeypatch.setattr(release, "run", lambda *_: status)
        with pytest.raises(RuntimeError):
            release.verify_growth_receipt(None)
        with pytest.raises(RuntimeError):
            release.verify_booking_routes(None)
    calls = []
    def protected(client, command):
        calls.append(command)
        return "401"
    monkeypatch.setattr(release, "run", protected)
    release.verify_growth_receipt(None)
    release.verify_booking_routes(None)
    assert len(calls) == 6 and "/dispatch/contact" in calls[-1]
