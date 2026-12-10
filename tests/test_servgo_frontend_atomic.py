"""Pure tests for the versioned frontend release guard."""
import pytest

from scripts.deploy_servgo_frontend_atomic import release_name


def test_versioned_release_name_cannot_target_arbitrary_directory():
    assert release_name('a' * 40, '1761912000') == 'servgo-' + 'a' * 16 + '-1761912000'
    for commit,stamp in [
        ('main', '1761912000'),
        ('a'*40, '../root'),
        ('a'*40, '1; rm -rf /'),
        ('a'*39, '42'),
        ('a'*40, '2026-10-31'),
    ]:
        with pytest.raises(ValueError):
            release_name(commit, stamp)


def test_frontend_requires_every_mcp_backend_file_and_strict_sso_contract():
    from scripts.deploy_servgo_frontend_atomic import required_backend_files, frontend_backend_equivalent
    from scripts.release_booking_mcp_backend import FILES, UNCHANGED
    required = required_backend_files()
    assert set(FILES + UNCHANGED) <= set(required)
    assert len(required) == len(set(required))
    for path in FILES + UNCHANGED:
        assert not frontend_backend_equivalent(path, None, b"expected")
    path = "web/api/routes/studio_sso.py"
    assert frontend_backend_equivalent(path, b"# format\ndef role(): return 'owner'\n", b"def role():\n    return 'owner'\n")
    assert not frontend_backend_equivalent(path, b"def role(): return 'admin'\n", b"def role(): return 'owner'\n")
