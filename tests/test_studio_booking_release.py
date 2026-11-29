import pytest
from scripts.deploy_studio_booking_release import merge_file, git_file, BASE, TARGET, FILES, functions


def test_reviewed_delta_preserves_unrelated_live_code():
    base=b"alpha\n\nbeta\n\ngamma\n"
    target=b"ALPHA\n\nbeta\n\ngamma\n"
    live=b"alpha\n\nbeta\n\ngamma\n\nproduction_only = True\n"
    assert merge_file(live,base,target,"test.py")==b"ALPHA\n\nbeta\n\ngamma\n\nproduction_only = True\n"


def test_overlap_fails_closed():
    with pytest.raises(RuntimeError,match="Conflicting live changes"):
        merge_file(b"live\n",b"base\n",b"target\n","test.py")


@pytest.mark.parametrize("path",FILES)
def test_reviewed_snapshot_and_repeat(path):
    base=git_file(BASE,path)
    target=git_file(TARGET,path)
    assert merge_file(base,base,target,path)==target
    assert merge_file(target,base,target,path)==target
    assert functions(target)
