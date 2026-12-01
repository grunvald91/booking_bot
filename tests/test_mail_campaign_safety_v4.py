"""Mail campaign V4 safety: mocked storage, no SMTP and no external AI."""
import json
import os

import pytest

os.environ.setdefault("BOT_TOKEN", "test-token")
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")

from web.api.routes import owner_mail
from web.api.routes.mail_campaign_api import CampaignInput, create_campaign
from web.api.routes.mail_campaign_dispatch import sender_for_campaign
from web.api.routes.mail_campaign_review import CampaignLaunch, launch
from web.api.routes.mail_campaign_store import initialize


@pytest.fixture
def mailenv(tmp_path, monkeypatch):
    data = tmp_path / "mail"
    data.mkdir(mode=0o700)
    monkeypatch.setenv("SERVGO_MAIL_DATA_DIR", str(data))
    monkeypatch.setenv("SERVGO_MAIL_SESSION_SECRET", "a" * 48)
    monkeypatch.setenv("SERVGO_MAIL_FROM", "mail@servgo.ru")
    monkeypatch.delenv("SERVGO_MAIL_COMPANY_SENDERS", raising=False)
    with owner_mail.db_open() as db:
        initialize(db)
    return monkeypatch


def approved_campaign():
    cid = create_campaign(CampaignInput(name="Проверка письма"), None)["id"]
    with owner_mail.db_open() as db:
        db.execute(
            "INSERT INTO campaign_recipient (id,campaign_id,email,company,subject,body,status,created_at) "
            "VALUES ('r1',?,'one@example.org','Тест','Предложение',"
            "'Здравствуйте! Направляем деловое предложение для рассмотрения.','approved',?)",
            (cid, "2026-11-02T07:00:00+00:00"))
    return cid


def test_launch_requires_explicit_attestation(mailenv):
    cid = approved_campaign()
    with pytest.raises(Exception) as error:
        launch(cid, CampaignLaunch(), None)
    assert getattr(error.value, "status_code", None) == 422
    result = launch(cid, CampaignLaunch(legal_basis_confirmed=True), None)
    assert result["status"] == "running"
    with owner_mail.db_open() as db:
        events = [row["event"] for row in db.execute("SELECT event FROM campaign_event")]
    assert "legal_basis_confirmed_by_owner" in events


def test_other_company_needs_verified_sender(mailenv):
    cid = approved_campaign()
    company = "11111111-2222-3333-4444-555555555555"
    with owner_mail.db_open() as db:
        db.execute("UPDATE campaign SET company_id=?,company_brief=? WHERE id=?",
                   (company, '{"name":"Мята"}', cid))
    with pytest.raises(Exception) as error:
        launch(cid, CampaignLaunch(legal_basis_confirmed=True), None)
    assert getattr(error.value, "status_code", None) == 409
    assert sender_for_campaign(company) == ("", "")


def test_company_identity_requires_verified_configuration(mailenv):
    company = "11111111-2222-3333-4444-555555555555"
    mapping = {company: {"email": "hello@mint.example", "name": "Мята", "verified": True}}
    mailenv.setenv("SERVGO_MAIL_COMPANY_SENDERS", json.dumps(mapping))
    assert sender_for_campaign(company) == ("hello@mint.example", "Мята")
    mapping[company]["verified"] = False
    mailenv.setenv("SERVGO_MAIL_COMPANY_SENDERS", json.dumps(mapping))
    assert sender_for_campaign(company) == ("", "")


def test_send_reservation_rechecks_automation_and_pause(mailenv):
    from web.api.routes.mail_campaign_dispatch import reserve_send
    from web.api.routes.mail_campaign_review import pause
    from web.api.routes.mail_campaign_store import put_setting, AUTOMATION_KEY
    cid = approved_campaign()
    launch(cid, CampaignLaunch(legal_basis_confirmed=True), None)
    assert reserve_send() is None
    with owner_mail.db_open() as db:
        put_setting(db,AUTOMATION_KEY,"on")
    pause(cid,None)
    assert reserve_send() is None
    launch(cid, CampaignLaunch(legal_basis_confirmed=True), None)
    assert reserve_send() is not None
    assert reserve_send() is None
    with owner_mail.db_open() as db:
        assert db.execute("SELECT status FROM campaign_recipient WHERE id='r1'").fetchone()[0] == "sending"
        assert db.execute("SELECT count(*) FROM campaign_event WHERE event='send_attempt'").fetchone()[0] == 1


def test_worker_restart_recovers_even_recent_reservations_without_resending(mailenv):
    from web.api.routes.mail_campaign_dispatch import reserve_send
    from web.api.routes.mail_campaign_worker import recover_stalled
    from web.api.routes.mail_campaign_store import put_setting, AUTOMATION_KEY, utcnow
    cid = approved_campaign()
    launch(cid, CampaignLaunch(legal_basis_confirmed=True), None)
    with owner_mail.db_open() as db:
        put_setting(db,AUTOMATION_KEY,"on")
        db.execute("INSERT INTO campaign_recipient(id,campaign_id,email,status,created_at,reserved_at) VALUES (?,?,?,?,?,?)",
                   ("r2",cid,"two@example.org","researching",utcnow(),utcnow()))
    assert reserve_send() is not None
    assert recover_stalled() == 0
    assert recover_stalled(worker_restart=True) == 2
    assert recover_stalled(worker_restart=True) == 0
    assert reserve_send() is None
    with owner_mail.db_open() as db:
        assert {r["id"]:r["status"] for r in db.execute("SELECT id,status FROM campaign_recipient")} == {"r1":"unknown","r2":"draft_error"}


def test_not_interested_excludes_all_pending_copies_including_research(mailenv):
    from web.api.routes.mail_campaign_analytics import label_reply, ReplyLabel
    cid = approved_campaign()
    other = create_campaign(CampaignInput(name="Another campaign"), None)["id"]
    with owner_mail.db_open() as db:
        db.execute("INSERT INTO campaign_recipient(id,campaign_id,email,status,created_at) VALUES (?,?,?,?,?)",
                   ("r2",other,"one@example.org","researching","a"))
    label_reply(cid,"r1",ReplyLabel(status="not_interested"),None)
    with owner_mail.db_open() as db:
        assert {r["status"] for r in db.execute("SELECT status FROM campaign_recipient")} == {"excluded"}
        assert db.execute("SELECT count(*) FROM campaign_exclusions").fetchone()[0] == 1


def test_worker_owner_probe_retries_until_verified_without_executing_plan(monkeypatch, capsys):
    import asyncio
    from web.api.routes import mail_campaign_worker as worker

    attempts = []
    outcomes = iter([ConnectionError("PRIVATE"), True, False])
    pauses = []

    async def authorize(uid):
        assert uid == 0
        attempts.append(uid)
        outcome = next(outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    async def sleep(seconds):
        pauses.append(seconds)

    async def forbidden(*args, **kwargs):
        pytest.fail("A readiness probe must not execute a plan or send mail")

    monkeypatch.setattr(worker, "_plan_owner_allowed", authorize)
    monkeypatch.setattr(worker.asyncio, "sleep", sleep)
    monkeypatch.setattr(worker, "run_plan_one", forbidden)
    monkeypatch.setattr(worker, "dispatch_one", forbidden)
    asyncio.run(worker.verify_owner_api())
    assert attempts == [0, 0, 0]
    assert pauses == [15, 15]
    assert capsys.readouterr().out == "mail_worker_owner_api=verified\n"
