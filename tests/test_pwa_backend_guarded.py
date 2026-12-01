from pathlib import Path
import pytest
from scripts.deploy_pwa_backend_guarded import MODEL, model_baseline, classify

def test_model_only_adds_reviewed_field():
    desired=Path(MODEL).read_bytes()
    field=b"    binding_scope: Mapped[str] = mapped_column(String(64), nullable=False, default='legacy', server_default='legacy')\n"
    assert desired.count(field)==1
    old=desired.replace(field,b"")
    assert model_baseline(old,desired)
    assert classify(MODEL,old,desired)=="update"
    assert classify(MODEL,desired,desired)=="already"
    assert classify(MODEL,desired+b"\n# server comment\n",desired)=="equivalent"
    with pytest.raises(RuntimeError,match="Unreviewed"):
        classify(MODEL,old+b"\nUNKNOWN=1\n",desired)
    assert not model_baseline(old,desired.replace(b"default='legacy'",b"default='account'"))

def test_refuse_arbitrary_route_source():
    with pytest.raises(RuntimeError,match="Unreviewed"):
        classify("web/api/routes/notifications.py",b"unknown",b"new")
