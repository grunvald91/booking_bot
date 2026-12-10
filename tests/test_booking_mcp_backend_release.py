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
