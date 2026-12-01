"""Isolated Mail PWA contract: origin, SSO, role, cookie scope and URL routing.

No SMTP, IMAP, network, production DB, external AI, or campaign launches.
"""
import asyncio
from http.cookies import SimpleCookie
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit, parse_qs

os.environ.setdefault("BOT_TOKEN", "test-token")
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")

from fastapi import HTTPException, Response
from starlette.requests import Request

from web.api.routes import owner_mail, mail_pwa
from web.api.studio_identity import issue as issue_identity


OWNER = SimpleNamespace(id=7, telegram_id=777)
SECRET = "z" * 48


def request(host="servgo.ru", *, origin=None, cookie=None, method="GET", scheme="https", fetch_site=None):
    headers = [(b"host", host.encode())]
    if origin:
        headers.append((b"origin", origin.encode()))
    if cookie:
        headers.append((b"cookie", cookie.encode()))
    if fetch_site:
        headers.append((b"sec-fetch-site", fetch_site.encode()))
    return Request({
        "type": "http", "method": method, "scheme": scheme,
        "server": (host, 443), "path": "/owner-mail/workspace",
        "query_string": b"", "headers": headers, "client": ("127.0.0.1", 49152),
    })


class FakeQueryResult:
    def scalar_one_or_none(self):
        return OWNER


class FakeDB:
    async def execute(self, _query):
        return FakeQueryResult()


def central_request(*, cookie=None, user_id=OWNER.id):
    identity = 'sg_identity=' + issue_identity(user_id)
    return request(cookie=(cookie + '; ' if cookie else '') + identity)


def entry_url():
    return owner_mail.entry(request(), Response(), OWNER)['url']


def ticket(url):
    return parse_qs(urlsplit(url).query)["ticket"][0]


def check_exception(func, code):
    try:
        func()
    except HTTPException as error:
        assert error.status_code == code, error
    else:
        raise AssertionError("expected HTTPException " + str(code))


class MailPwaTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        env = {
            "SERVGO_MAIL_SESSION_SECRET": SECRET,
            "STUDIO_SSO_SECRET": "s" * 48,
            "SERVGO_MAIL_OWNER_USER_ID": "7",
            "SERVGO_MAIL_OWNER_TELEGRAM_ID": "",
            "SERVGO_MAIL_DATA_DIR": str(Path(self.temp.name) / "owner"),
        }
        self.env = patch.dict(os.environ, env)
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_default_entry_still_uses_old_domain_and_pwa_route_is_not_exposed(self):
        os.environ.pop("SERVGO_MAIL_GATEWAY_ENABLED", None)
        link = entry_url()
        self.assertTrue(link.startswith("https://mail.servgo.ru/claim?ticket="))
        self.assertEqual(owner_mail.verify(ticket(link), "mail-entry")["destination"], "legacy")
        check_exception(lambda: mail_pwa._require_pwa(request()), 404)

    def test_canonical_entry_is_opt_in_and_not_an_open_redirect(self):
        with patch.dict(os.environ, {"SERVGO_MAIL_GATEWAY_ENABLED": "true",
                                     "SERVGO_MAIL_URL": "https://attacker.example"}):
            link = entry_url()
        self.assertTrue(link.startswith("https://servgo.ru/api/owner-mail/claim?ticket="))
        self.assertNotIn("attacker.example", link)
        self.assertEqual(owner_mail.verify(ticket(link), "mail-entry")["destination"], "pwa")

    def test_writes_are_bound_to_the_actual_host_and_origin(self):
        with patch.dict(os.environ, {"SERVGO_MAIL_GATEWAY_ENABLED": "true"}):
            owner_mail.verify_mail_write_origin(request(origin="https://servgo.ru", method="POST"))
            owner_mail.verify_mail_write_origin(request(
                "mail.servgo.ru", origin="https://mail.servgo.ru", method="POST"))
            for host, origin in [
                ("servgo.ru", "https://mail.servgo.ru"),
                ("mail.servgo.ru", "https://servgo.ru"),
                ("evil.example", "https://servgo.ru"),
                ("servgo.ru", "https://evil.example"),
                ("servgo.ru", "http://servgo.ru"),
            ]:
                check_exception(lambda h=host, o=origin: owner_mail.verify_mail_write_origin(
                    request(h, origin=o, method="POST")), 403)
            check_exception(lambda: owner_mail.verify_mail_write_origin(
                request(origin="https://servgo.ru", method="POST", scheme="http")), 403)
            check_exception(lambda: owner_mail.verify_mail_write_origin(
                request(origin=None, method="POST")), 403)
            check_exception(lambda: owner_mail.verify_mail_write_origin(
                request(origin="https://servgo.ru", method="POST", fetch_site="cross-site")), 403)

    def test_one_time_ticket_scope_cookie_and_replay_denial(self):
        with patch.dict(os.environ, {"SERVGO_MAIL_GATEWAY_ENABLED": "true"}):
            link = entry_url()
            token = ticket(link)
            response = asyncio.run(owner_mail.claim(token, central_request(), FakeDB()))
            self.assertEqual(response.status_code, 303)
            self.assertEqual(response.headers["location"], "/api/owner-mail/workspace")
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertEqual(response.headers["referrer-policy"], "no-referrer")
            cookie = SimpleCookie()
            cookie.load(response.headers["set-cookie"])
            morsel = cookie[owner_mail.COOKIE]
            self.assertEqual(morsel["path"], "/api/owner-mail")
            self.assertTrue(morsel["secure"])
            self.assertTrue(morsel["httponly"])
            self.assertEqual(morsel["samesite"].casefold(), "lax")
            check_exception(lambda: asyncio.run(owner_mail.claim(
                token, central_request(), FakeDB())), 401)
            check_exception(lambda: asyncio.run(owner_mail.claim(
                ticket(entry_url()),
                request("mail.servgo.ru"), FakeDB())), 401)

    def test_legacy_ticket_never_works_at_canonical_host_without_flag(self):
        with patch.dict(os.environ, {"SERVGO_MAIL_GATEWAY_ENABLED": ""}):
            legacy = ticket(entry_url())
            check_exception(lambda: asyncio.run(owner_mail.claim(
                legacy, request(), FakeDB())), 403)
            old = asyncio.run(owner_mail.claim(
                legacy, request("mail.servgo.ru"), FakeDB()))
            self.assertEqual(old.headers["location"], "/")
            self.assertIn("Path=/", old.headers["set-cookie"])

    def test_mail_html_rewrites_only_trusted_source_to_protected_same_origin_urls(self):
        folder = Path(mail_pwa.__file__).parent
        campaigns = mail_pwa.adapt_mail_html((folder / "mail_campaign_dashboard.html").read_text())
        mailbox = mail_pwa.adapt_mail_html((folder / "owner_mail_ui.html").read_text(), mailbox=True)
        self.assertIn('fetch("/api/owner-mail/api/campaigns"+path', campaigns)
        self.assertIn('fetch("/api/owner-mail/api/company-search"+path', campaigns)
        self.assertIn('href="/api/owner-mail/workspace/mailbox#compose"', campaigns)
        self.assertIn('fetch("/api/owner-mail/api"+path', mailbox)
        # The three bottom tabs use explicit hashes, including campaigns.
        self.assertIn('href="/api/owner-mail/workspace#campaigns"', mailbox)
        for page in (campaigns, mailbox):
            self.assertIn('href="/api/owner-mail/workspace#search"', page)
            self.assertIn('href="/api/owner-mail/workspace#campaigns"', page)
            self.assertIn('href="/api/owner-mail/workspace/mailbox#inbox"', page)
            self.assertNotIn('href="/api/owner-mail/api/campaigns-dashboard#', page)
        self.assertIn('location.replace("/mail")', mailbox)
        self.assertNotIn('fetch("/api"+path', mailbox)
        self.assertNotIn('href="/api/mailbox-dashboard', campaigns)
        for page in (campaigns, mailbox):
            self.assertLess(page.index('<nav class="mail-workspace-links"'), page.index('<div class="mail-v3-popover-content">'))
            self.assertIn("Выйти из почты", page)
            self.assertEqual(page.count('class="mail-workspace-links"'), 1)
            self.assertIn('href="/workspace/growth"', page)
            self.assertIn('href="/admin"', page)
            self.assertIn('aria-label="Навигация ServGo"', page)
            self.assertIn('href="/api/owner-mail/workspace/logout"', page)
            self.assertIn('href="/workspace/growth"', page)
            self.assertNotIn('class="sg-pwa-workspace-nav"', page)
            self.assertNotIn('style="position:fixed;bottom:8px', page)
            self.assertNotIn("https://mail.servgo.ru/claim", page)
            self.assertEqual(page.count('rel="manifest"'), 1)
            self.assertIn('href="/manifest.webmanifest"', page)
            self.assertEqual(page.count('src="/pwa-core.js"'), 1)
            self.assertIn('href="/apple-touch-icon.png"', page)
            self.assertIn("viewport-fit=cover", page)
            self.assertLess(page.index('name="theme-color"'), page.index('src="/api/owner-mail/api/servgo-air-theme.js'))
        for name in ("owner_mail_ui.html", "mail_campaign_dashboard.html"):
            self.assertNotIn("/pwa-core.js", (folder / name).read_text())

    def test_workspace_protected_by_mail_owner_and_excludes_other_businesses(self):
        with patch.dict(os.environ, {"SERVGO_MAIL_GATEWAY_ENABLED": "true"}):
            valid = owner_mail.sign(OWNER.id, "mail-session", 300)
            client = central_request(cookie=owner_mail.COOKIE + '=' + valid)
            response = asyncio.run(mail_pwa._workspace(
                client, FakeDB(), "owner_mail_ui.html", mailbox=True))
            self.assertEqual(response.status_code, 200)
            self.assertIn("private, no-store", response.headers["cache-control"])
            self.assertIn("frame-ancestors 'none'", response.headers["content-security-policy"])
            self.assertIn(b"/api/owner-mail/api", response.body)
            self.assertIn(b'src="/pwa-core.js"', response.body)
            self.assertIn("worker-src 'self'", response.headers["content-security-policy"])
            with patch.dict(os.environ, {"SERVGO_MAIL_OWNER_USER_ID": "9"}):
                check_exception(lambda: asyncio.run(mail_pwa._workspace(
                    client, FakeDB(), "owner_mail_ui.html", mailbox=True)), 403)

    def test_canonical_mail_cookie_does_not_survive_central_logout_or_account_switch(self):
        with patch.dict(os.environ, {"SERVGO_MAIL_GATEWAY_ENABLED": "true"}):
            cookie = owner_mail.COOKIE + '=' + owner_mail.sign(OWNER.id, "mail-session", 300)
            for client in (request(cookie=cookie), central_request(cookie=cookie, user_id=8)):
                check_exception(lambda: asyncio.run(owner_mail.mail_owner(client, FakeDB())),401)
            self.assertEqual(asyncio.run(owner_mail.mail_owner(central_request(cookie=cookie),FakeDB())).id,OWNER.id)
            token = ticket(entry_url())
            check_exception(lambda: asyncio.run(owner_mail.claim(token,central_request(user_id=8),FakeDB())),401)
            self.assertEqual(asyncio.run(owner_mail.claim(token,central_request(),FakeDB())).status_code,303)
            # Old isolated legacy host is deliberately not changed.
            self.assertEqual(asyncio.run(owner_mail.mail_owner(request("mail.servgo.ru",cookie=cookie),FakeDB())).id,OWNER.id)

    def test_canonical_logout_only_revokes_mail_api_cookie(self):
        with patch.dict(os.environ, {"SERVGO_MAIL_GATEWAY_ENABLED": "true"}):
            response = mail_pwa.mail_workspace_logout(request())
        self.assertEqual(response.headers["location"], "/admin")
        self.assertIn("Path=/api/owner-mail", response.headers["set-cookie"])
        self.assertIn("Max-Age=0", response.headers["set-cookie"])


    def test_both_mail_logout_endpoints_clear_the_correct_cookie_scope(self):
        with patch.dict(os.environ, {"SERVGO_MAIL_GATEWAY_ENABLED": "true"}):
            pwa = owner_mail.logout(request())
            old = owner_mail.logout(request("mail.servgo.ru"))
        self.assertEqual(pwa.headers["location"], "/admin")
        self.assertEqual(old.headers["location"], "/")
        self.assertIn("Path=/api/owner-mail", pwa.headers["set-cookie"])
        self.assertIn("Path=/", old.headers["set-cookie"])
        self.assertIn("Max-Age=0", pwa.headers["set-cookie"])
        self.assertIn("Max-Age=0", old.headers["set-cookie"])


from unittest import mock
from tempfile import TemporaryDirectory
from web.api.routes import mail_company_search as search

class StudioMailSearchTests(unittest.IsolatedAsyncioTestCase):
    async def test_authorization_and_exact_replay(self):
        with TemporaryDirectory() as root, mock.patch.dict(os.environ, {
            "SERVGO_MAIL_DATA_DIR": root, "STUDIO_INTERNAL_KEY": "k"*40,
            "SERVGO_MAIL_OWNER_USER_ID": "7", "SERVGO_MAIL_OWNER_TELEGRAM_ID": "",
            "EXA_API_KEY": "test-only",
        }):
            data = search.StudioSearchInput(niche="салоны", city="Сочи", want=5,
                provider="exa", request_id="a"*32)
            db = mock.AsyncMock()
            db.get.return_value = mock.Mock(id=7, telegram_id=1)
            with self.assertRaises(HTTPException) as wrong:
                await search.studio_start_search(data, 7, "wrong", db)
            self.assertEqual(wrong.exception.status_code, 403)
            db.get.assert_not_called()
            db.get.return_value = mock.Mock(id=8, telegram_id=1)
            with self.assertRaises(HTTPException) as denied:
                await search.studio_start_search(data, 8, "k"*40, db)
            self.assertEqual(denied.exception.status_code, 403)
            db.get.return_value = mock.Mock(id=7, telegram_id=1)
            worker = mock.AsyncMock()
            with mock.patch.object(search, "run_exa_job", worker):
                try:
                    first = await search.studio_start_search(data, 7, "k"*40, db)
                    again = await search.studio_start_search(data, 7, "k"*40, db)
                    self.assertEqual(first, again)
                    self.assertEqual(first["id"], "a"*32)
                    await asyncio.gather(search.RUNNING[first["id"]])
                    worker.assert_awaited_once()
                    snapshot = await search.studio_search_progress(7, first["id"], "k"*40, db)
                    self.assertTrue(snapshot["available"])
                    self.assertEqual(snapshot["job"]["id"], first["id"])
                    self.assertEqual(snapshot["job"]["found"], 0)
                    with search.db_open() as conn:
                        conn.execute("UPDATE search_job SET company_id='other' WHERE id=?", (first["id"],))
                    self.assertIsNone((await search.studio_search_progress(7, first["id"], "k"*40, db))["job"])
                    with search.db_open() as conn:
                        conn.execute("UPDATE search_job SET company_id='' WHERE id=?", (first["id"],))
                    db.get.return_value = mock.Mock(id=8, telegram_id=1)
                    with self.assertRaises(HTTPException) as forbidden:
                        await search.studio_search_progress(8, first["id"], "k"*40, db)
                    self.assertEqual(forbidden.exception.status_code, 403)
                    db.get.return_value = mock.Mock(id=7, telegram_id=1)
                    with self.assertRaises(HTTPException) as mismatch:
                        await search.studio_start_search(data.model_copy(update={"want": 6}), 7, "k"*40, db)
                    self.assertEqual(mismatch.exception.status_code, 409)
                finally:
                    search.RUNNING.pop("a"*32, None)


class StudioMailPreparationTests(unittest.IsolatedAsyncioTestCase):
    async def test_preparation_is_scoped_stale_safe_and_idempotent(self):
        from web.api.routes import mail_campaign_review as review
        from web.api.routes.mail_campaign_store import initialize
        with TemporaryDirectory() as root, mock.patch.dict(os.environ, {
            "SERVGO_MAIL_DATA_DIR": root, "STUDIO_INTERNAL_KEY": "k"*40,
            "SERVGO_MAIL_OWNER_USER_ID": "7", "SERVGO_MAIL_OWNER_TELEGRAM_ID": "",
        }):
            campaign_id = "a"*32
            with owner_mail.db_open() as db:
                initialize(db)
                db.execute("INSERT INTO campaign(id,name,created_at,updated_at) VALUES (?,?,?,?)",
                           (campaign_id,"Campaign","a","a"))
                db.execute("INSERT INTO campaign_recipient(id,campaign_id,email,created_at) VALUES (?,?,?,?)",
                           ("r",campaign_id,"secret@example.org","a"))
            session = mock.AsyncMock()
            session.get.return_value = mock.Mock(id=7, telegram_id=1)
            preview = await review.studio_preparation_preview(campaign_id, 7, "k"*40, session)
            self.assertEqual(preview["eligible"], 1)
            self.assertNotIn("secret@example.org", str(preview))
            request = review.StudioPreparationInput(request_id="b"*32, fingerprint=preview["fingerprint"])
            with self.assertRaises(HTTPException) as denied:
                await review.studio_prepare(request, campaign_id, 7, "wrong", session)
            self.assertEqual(denied.exception.status_code, 403)
            with owner_mail.db_open() as db:
                db.execute("UPDATE campaign_recipient SET notes='changed' WHERE id='r'")
            with self.assertRaises(HTTPException) as stale:
                await review.studio_prepare(request, campaign_id, 7, "k"*40, session)
            self.assertEqual(stale.exception.status_code, 409)
            preview = await review.studio_preparation_preview(campaign_id, 7, "k"*40, session)
            request = request.model_copy(update={"fingerprint": preview["fingerprint"]})
            result = await review.studio_prepare(request, campaign_id, 7, "k"*40, session)
            self.assertEqual(result["queued"], 1)
            progress = await review.studio_preparation_progress(campaign_id, request.request_id, 7, "k"*40, session)
            self.assertEqual(progress["status_counts"], {"research_queued": 1})
            with owner_mail.db_open() as db:
                self.assertEqual(db.execute("SELECT status FROM campaign_recipient WHERE id='r'").fetchone()[0], "research_queued")
                db.execute("UPDATE campaign_recipient SET status='draft_error' WHERE id='r'")
            again = await review.studio_prepare(request, campaign_id, 7, "k"*40, session)
            self.assertTrue(again["replayed"])
            progress = await review.studio_preparation_progress(campaign_id, request.request_id, 7, "k"*40, session)
            self.assertEqual(progress["status_counts"], {"draft_error": 1})
            listing = await review.studio_preparation_campaigns(7, "k"*40, session)
            self.assertEqual(listing["campaigns"][0]["eligible"], 1)
            with owner_mail.db_open() as db:
                self.assertEqual(db.execute("SELECT status FROM campaign_recipient WHERE id='r'").fetchone()[0], "draft_error")
                self.assertEqual(db.execute("SELECT status FROM campaign WHERE id=?", (campaign_id,)).fetchone()[0], "draft")
                db.execute("UPDATE campaign SET company_id='other' WHERE id=?", (campaign_id,))
            with self.assertRaises(HTTPException) as foreign:
                await review.studio_preparation_preview(campaign_id, 7, "k"*40, session)
            self.assertEqual(foreign.exception.status_code, 404)


class StudioMailDraftEditTests(unittest.IsolatedAsyncioTestCase):
    async def test_draft_cohort_edit_rejects_stale_and_revokes_approval(self):
        import json
        from web.api.routes import mail_campaign_review as review
        from web.api.routes.mail_campaign_store import initialize, audit
        with TemporaryDirectory() as root, mock.patch.dict(os.environ, {
            "SERVGO_MAIL_DATA_DIR": root, "STUDIO_INTERNAL_KEY": "k"*40,
            "SERVGO_MAIL_OWNER_USER_ID": "7", "SERVGO_MAIL_OWNER_TELEGRAM_ID": "",
        }):
            cid, rid = "a"*32, "b"*32
            with owner_mail.db_open() as db:
                initialize(db)
                db.execute("INSERT INTO campaign(id,name,created_at,updated_at) VALUES (?,?,?,?)", (cid,"Test","a","a"))
                for item in ("r1","r2"):
                    db.execute("INSERT INTO campaign_recipient(id,campaign_id,email,company,status,subject,body,created_at) VALUES (?,?,?,?,?,?,?,?)",
                               (item,cid,item+"@example.org","Company","approved","Old subject","Original draft text long enough for validation","a"))
                audit(db,cid,"studio_prepare",rid,'{"queued":1}')
                audit(db,cid,"studio_prepare_recipient","r1",rid)
            session = mock.AsyncMock()
            session.get.return_value = mock.Mock(id=7, telegram_id=1)
            response = await review.studio_preparation_drafts(cid,rid,7,"k"*40,session)
            data = json.loads(response.body)
            self.assertEqual(response.headers["cache-control"], "private, no-store")
            self.assertEqual([r["id"] for r in data["drafts"]], ["r1"])
            self.assertNotIn("@example.org", str(data))
            edit = review.StudioDraftEdit(recipient_id="r1", revision=data["drafts"][0]["revision"],
                                         subject="New subject",body="Updated draft content long enough for validation")
            with self.assertRaises(HTTPException) as foreign:
                await review.studio_preparation_draft_edit(edit.model_copy(update={"recipient_id":"r2"}),cid,rid,7,"k"*40,session)
            self.assertEqual(foreign.exception.status_code,404)
            saved = await review.studio_preparation_draft_edit(edit,cid,rid,7,"k"*40,session)
            self.assertEqual(json.loads(saved.body)["status"],"review")
            with self.assertRaises(HTTPException) as stale:
                await review.studio_preparation_draft_edit(edit,cid,rid,7,"k"*40,session)
            self.assertEqual(stale.exception.status_code,409)
            with owner_mail.db_open() as db:
                self.assertEqual(db.execute("SELECT status FROM campaign_recipient WHERE id='r1'").fetchone()[0],"review")
                self.assertEqual(db.execute("SELECT status FROM campaign_recipient WHERE id='r2'").fetchone()[0],"approved")
                self.assertEqual(db.execute("SELECT status FROM campaign WHERE id=?", (cid,)).fetchone()[0],"draft")
            fresh = json.loads((await review.studio_preparation_drafts(cid,rid,7,"k"*40,session)).body)
            approval = review.StudioDraftApproval(recipient_id="r1",revision=fresh["drafts"][0]["revision"])
            with self.assertRaises(HTTPException) as stale_approval:
                await review.studio_preparation_draft_approve(
                    approval.model_copy(update={"revision":edit.revision}),cid,rid,7,"k"*40,session)
            self.assertEqual(stale_approval.exception.status_code,409)
            with self.assertRaises(HTTPException) as foreign_approval:
                await review.studio_preparation_draft_approve(
                    approval.model_copy(update={"recipient_id":"r2"}),cid,rid,7,"k"*40,session)
            self.assertEqual(foreign_approval.exception.status_code,404)
            result = await review.studio_preparation_draft_approve(approval,cid,rid,7,"k"*40,session)
            self.assertEqual(json.loads(result.body),{"approved":True,"status":"approved"})
            with self.assertRaises(HTTPException) as repeated:
                await review.studio_preparation_draft_approve(approval,cid,rid,7,"k"*40,session)
            self.assertEqual(repeated.exception.status_code,409)
            with owner_mail.db_open() as db:
                self.assertEqual(db.execute("SELECT status FROM campaign WHERE id=?", (cid,)).fetchone()[0],"draft")
                self.assertEqual(db.execute("SELECT status FROM campaign_recipient WHERE id='r1'").fetchone()[0],"approved")
                self.assertEqual(db.execute("SELECT count(*) FROM campaign_event WHERE event='approved' AND recipient_id='r1'").fetchone()[0],1)
            session.get.return_value = mock.Mock(id=8, telegram_id=1)
            with self.assertRaises(HTTPException) as forbidden_approval:
                await review.studio_preparation_draft_approve(approval,cid,rid,8,"k"*40,session)
            self.assertEqual(forbidden_approval.exception.status_code,403)
            with self.assertRaises(HTTPException) as denied:
                await review.studio_preparation_drafts(cid,rid,8,"k"*40,session)
            self.assertEqual(denied.exception.status_code,403)


    async def test_batch_approval_is_atomic_and_bound_to_cohort(self):
        import json
        from web.api.routes import mail_campaign_review as review
        from web.api.routes.mail_campaign_store import initialize, audit
        with TemporaryDirectory() as root, mock.patch.dict(os.environ, {
            "SERVGO_MAIL_DATA_DIR": root, "STUDIO_INTERNAL_KEY": "k"*40,
            "SERVGO_MAIL_OWNER_USER_ID": "7", "SERVGO_MAIL_OWNER_TELEGRAM_ID": "",
        }):
            cid, rid = "a"*32, "b"*32
            with owner_mail.db_open() as db:
                initialize(db)
                db.execute("INSERT INTO campaign(id,name,created_at,updated_at) VALUES (?,?,?,?)",
                           (cid,"Test","a","a"))
                for item in ("r1","r2","r3"):
                    db.execute("INSERT INTO campaign_recipient(id,campaign_id,email,company,status,subject,body,created_at) VALUES (?,?,?,?,?,?,?,?)",
                               (item,cid,item+"@example.org","Company","review","Subject","Original draft body","a"))
                audit(db,cid,"studio_prepare",rid,'{"queued":2}')
                for item in ("r1","r2"):
                    audit(db,cid,"studio_prepare_recipient",item,rid)
            session = mock.AsyncMock()
            session.get.return_value = mock.Mock(id=7, telegram_id=1)
            data = json.loads((await review.studio_preparation_drafts(cid,rid,7,"k"*40,session)).body)
            items = [review.StudioDraftApproval(recipient_id=r["id"],revision=r["revision"]) for r in data["drafts"]]
            async def submit(selections, user_id=7):
                return await review.studio_preparation_drafts_approve(
                    review.StudioDraftBatchApproval(selections=selections),cid,rid,user_id,"k"*40,session)
            for bad, code in (
                ([items[0],items[1].model_copy(update={"revision":"0"*64})],409),
                ([items[0],items[1].model_copy(update={"recipient_id":"r3"})],404),
                ([items[0],items[0]],422),
            ):
                with self.assertRaises(HTTPException) as error:
                    await submit(bad)
                self.assertEqual(error.exception.status_code,code)
                with owner_mail.db_open() as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM campaign_recipient WHERE status='approved'").fetchone()[0],0)
            session.get.return_value = mock.Mock(id=8, telegram_id=1)
            with self.assertRaises(HTTPException) as denied:
                await submit(items,8)
            self.assertEqual(denied.exception.status_code,403)
            session.get.return_value = mock.Mock(id=7, telegram_id=1)
            result = await submit(items)
            self.assertEqual(json.loads(result.body),{"approved":2,"status":"approved"})
            with self.assertRaises(HTTPException) as replay:
                await submit(items)
            self.assertEqual(replay.exception.status_code,409)
            with owner_mail.db_open() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM campaign_recipient WHERE status='approved'").fetchone()[0],2)
                self.assertEqual(db.execute("SELECT count(*) FROM campaign_event WHERE event='approved'").fetchone()[0],2)
                self.assertEqual(db.execute("SELECT status FROM campaign WHERE id=?", (cid,)).fetchone()[0],"draft")


    async def test_studio_launch_snapshot_and_receipt(self):
        import json
        from web.api.routes import mail_campaign_review as review
        from web.api.routes.mail_campaign_store import initialize, put_setting, AUTOMATION_KEY
        with TemporaryDirectory() as root, mock.patch.dict(os.environ, {
            "SERVGO_MAIL_DATA_DIR": root, "STUDIO_INTERNAL_KEY": "k"*40,
            "SERVGO_MAIL_OWNER_USER_ID": "7", "SERVGO_MAIL_OWNER_TELEGRAM_ID": "",
            "SERVGO_MAIL_FROM": "sender@example.org",
        }):
            cid, rid = "a"*32, "b"*32
            with owner_mail.db_open() as db:
                initialize(db)
                put_setting(db,AUTOMATION_KEY,"on")
                db.execute("INSERT INTO campaign(id,name,created_at,updated_at) VALUES (?,?,?,?)",(cid,"Test","a","a"))
                db.execute("INSERT INTO campaign_recipient(id,campaign_id,email,company,status,subject,body,created_at) VALUES (?,?,?,?,?,?,?,?)",
                           ("r1",cid,"client@example.org","Company","approved","Subject","Original body","a"))
            session = mock.AsyncMock()
            session.get.return_value = mock.Mock(id=7,telegram_id=1)
            async def preview():
                return json.loads((await review.studio_launch_preview(cid,7,"k"*40,session)).body)
            initial = await preview()
            self.assertTrue(initial["eligible"])
            self.assertEqual(initial["recipients"],[{"company":"Company","email":"client@example.org","subject":"Subject"}])
            self.assertNotIn("Original body",str(initial))
            data = review.StudioLaunchInput(request_id=rid,fingerprint=initial["fingerprint"],legal_basis_confirmed=True)
            with owner_mail.db_open() as db:
                db.execute("UPDATE campaign_recipient SET subject='Changed' WHERE id='r1'")
            with self.assertRaises(HTTPException) as stale:
                await review.studio_launch(data,cid,7,"k"*40,session)
            self.assertEqual(stale.exception.status_code,409)
            with owner_mail.db_open() as db:
                self.assertEqual(db.execute("SELECT status FROM campaign").fetchone()[0],"draft")
            fresh = await preview()
            data = data.model_copy(update={"fingerprint":fresh["fingerprint"]})
            session.get.return_value = mock.Mock(id=8,telegram_id=1)
            with self.assertRaises(HTTPException) as forbidden:
                await review.studio_launch(data,cid,8,"k"*40,session)
            self.assertEqual(forbidden.exception.status_code,403)
            session.get.return_value = mock.Mock(id=7,telegram_id=1)
            result = await review.studio_launch(data,cid,7,"k"*40,session)
            self.assertEqual(result,{"campaign_id":cid,"request_id":rid,"approved":1,"launched":True})
            self.assertEqual(await review.studio_launch(data,cid,7,"k"*40,session),result)
            self.assertEqual(await review.studio_launch_result(cid,rid,7,"k"*40,session),{"found":True,**result})
            with self.assertRaises(HTTPException) as duplicate:
                await review.studio_launch(data.model_copy(update={"request_id":"c"*32}),cid,7,"k"*40,session)
            self.assertEqual(duplicate.exception.status_code,409)
            with owner_mail.db_open() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM campaign_event WHERE event='launched'").fetchone()[0],1)
                self.assertEqual(db.execute("SELECT status FROM campaign_recipient").fetchone()[0],"approved")
                self.assertEqual(db.execute("SELECT count(*) FROM campaign_event WHERE event='send_attempt'").fetchone()[0],0)


    async def test_studio_pause_resume_and_status_keep_terminal_recipients(self):
        import json
        from web.api.routes import mail_campaign_review as review
        from web.api.routes.mail_campaign_store import initialize, put_setting, AUTOMATION_KEY, audit
        with TemporaryDirectory() as root, mock.patch.dict(os.environ, {
            "SERVGO_MAIL_DATA_DIR": root, "STUDIO_INTERNAL_KEY": "k"*40,
            "SERVGO_MAIL_OWNER_USER_ID": "7", "SERVGO_MAIL_OWNER_TELEGRAM_ID": "",
            "SERVGO_MAIL_FROM": "sender@example.org",
        }):
            cid = "a"*32
            schedule = "2027-01-01T10:00:00+00:00"
            with owner_mail.db_open() as db:
                initialize(db)
                put_setting(db,AUTOMATION_KEY,"on")
                db.execute("INSERT INTO campaign(id,name,status,created_at,updated_at,not_before) VALUES (?,?,?,?,?,?)",
                           (cid,"Test","running","a","a",schedule))
                audit(db,cid,"launched")
                for i,state in enumerate(("approved","accepted","unknown","rejected","sending")):
                    db.execute("INSERT INTO campaign_recipient(id,campaign_id,email,status,subject,body,created_at) VALUES (?,?,?,?,?,?,?)",
                               (str(i),cid,str(i)+"@example.org",state,"Subject","Body","a"))
                db.execute("UPDATE campaign_recipient SET accepted_at='a',reply_at='b',reply_status='interested' WHERE id='1'")
            session = mock.AsyncMock()
            session.get.return_value = mock.Mock(id=7,telegram_id=1)
            async def status():
                return json.loads((await review.studio_campaign_status(cid,7,"k"*40,session)).body)
            async def preview():
                return json.loads((await review.studio_launch_preview(cid,7,"k"*40,session)).body)
            initial = await status()
            self.assertEqual(initial["status_counts"],{"approved":1,"accepted":1,"unknown":1,"rejected":1,"sending":1})
            self.assertEqual((initial["smtp_accepted"],initial["replies"],initial["interested"]),(1,1,1))
            self.assertNotIn("@example.org",str(initial))
            pause = review.StudioPauseInput(revision=initial["revision"])
            session.get.return_value = mock.Mock(id=8,telegram_id=1)
            with self.assertRaises(HTTPException) as forbidden:
                await review.studio_campaign_pause(pause,cid,8,"k"*40,session)
            self.assertEqual(forbidden.exception.status_code,403)
            session.get.return_value = mock.Mock(id=7,telegram_id=1)
            self.assertEqual(await review.studio_campaign_pause(pause,cid,7,"k"*40,session),
                             {"campaign_id":cid,"status":"paused"})
            self.assertFalse((await preview())["eligible"])
            with owner_mail.db_open() as db:
                db.execute("UPDATE campaign_recipient SET status='unknown' WHERE id='4'")
            ready = await preview()
            self.assertTrue(ready["eligible"])
            self.assertEqual(ready["approved"],1)
            data = review.StudioLaunchInput(request_id="b"*32,fingerprint=ready["fingerprint"],legal_basis_confirmed=True)
            result = await review.studio_launch(data,cid,7,"k"*40,session)
            self.assertEqual(result["approved"],1)
            self.assertEqual(await review.studio_launch(data,cid,7,"k"*40,session),result)
            with self.assertRaises(HTTPException) as stale:
                await review.studio_campaign_pause(pause,cid,7,"k"*40,session)
            self.assertEqual(stale.exception.status_code,409)
            final = await status()
            self.assertEqual(final["status"],"running")
            self.assertEqual(final["not_before"],schedule)
            self.assertEqual(final["status_counts"],{"approved":1,"accepted":1,"unknown":2,"rejected":1})
            with owner_mail.db_open() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM campaign_event WHERE event='send_attempt'").fetchone()[0],0)


class StudioMailSearchCampaignTests(unittest.IsolatedAsyncioTestCase):
    async def test_atomic_import_stale_and_replay(self):
        from web.api.routes.mail_campaign_store import initialize
        with TemporaryDirectory() as root, mock.patch.dict(os.environ, {
            "SERVGO_MAIL_DATA_DIR": root, "STUDIO_INTERNAL_KEY": "k"*40,
            "SERVGO_MAIL_OWNER_USER_ID": "7", "SERVGO_MAIL_OWNER_TELEGRAM_ID": "",
        }):
            jid, cid = "a"*32, "b"*32
            with owner_mail.db_open() as db:
                search.initialize(db)
                initialize(db)
                db.execute("INSERT INTO search_job(id,niche,city,status,created_at,updated_at) VALUES (?,?,?,?,?,?)",
                           (jid,"salons","Sochi","done","a","a"))
                for firm, email, fit in [("f1","one@example.org",1),("f2","two@example.org",0),("f3","excluded@example.org",1)]:
                    db.execute("INSERT INTO search_hit(job_id,firm_id,name,email,fit) VALUES (?,?,?,?,?)",
                               (jid,firm,firm,email,fit))
                db.execute("INSERT INTO campaign_exclusions VALUES (?,?,?)", ("excluded@example.org","owner","a"))
            session = mock.AsyncMock()
            session.get.return_value = mock.Mock(id=7, telegram_id=1)
            preview = await search.studio_campaign_preview(jid,"Campaign","Offer",7,"k"*40,session)
            self.assertEqual(preview["selected"],1)
            self.assertNotIn("@example.org", str(preview))
            data = search.StudioCampaignCommit(name="Campaign",objective="Offer",request_id=cid,
                                                fingerprint=preview["fingerprint"])
            with self.assertRaises(HTTPException) as stale:
                await search.studio_campaign_create(data.model_copy(update={"objective":"Changed"}),jid,7,"k"*40,session)
            self.assertEqual(stale.exception.status_code,409)
            with owner_mail.db_open() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM campaign").fetchone()[0],0)
            result = await search.studio_campaign_create(data,jid,7,"k"*40,session)
            self.assertEqual(result["added"],1)
            self.assertEqual(await search.studio_campaign_create(data,jid,7,"k"*40,session),result)
            status = await search.studio_campaign_result(jid,cid,7,"k"*40,session)
            self.assertTrue(status["found"])
            self.assertEqual(status["added"],1)
            with owner_mail.db_open() as db:
                self.assertEqual(db.execute("SELECT status FROM campaign").fetchone()[0],"draft")
                self.assertEqual(db.execute("SELECT status FROM campaign_recipient").fetchone()[0],"new")
                self.assertEqual(db.execute("SELECT SUM(imported) FROM search_hit").fetchone()[0],1)
            session.get.return_value = mock.Mock(id=8, telegram_id=1)
            with self.assertRaises(HTTPException) as denied:
                await search.studio_campaign_result(jid,cid,8,"k"*40,session)
            self.assertEqual(denied.exception.status_code,403)


    async def test_full_studio_mail_chain_with_mocked_ai_and_smtp(self):
        import json
        from web.api.routes import mail_campaign_review as review
        from web.api.routes import mail_campaign_research as research
        from web.api.routes import mail_campaign_dispatch as dispatch
        from web.api.routes.mail_campaign_store import initialize, put_setting, AUTOMATION_KEY
        from web.api.routes.mail_campaign_analytics import label_reply, ReplyLabel
        with TemporaryDirectory() as root, mock.patch.dict(os.environ, {
            "SERVGO_MAIL_DATA_DIR": root, "STUDIO_INTERNAL_KEY": "k"*40,
            "SERVGO_MAIL_OWNER_USER_ID": "7", "SERVGO_MAIL_OWNER_TELEGRAM_ID": "",
            "SERVGO_MAIL_SESSION_SECRET": "s"*48, "SERVGO_MAIL_FROM": "sender@example.org",
        }):
            jid,cid,rid,lid = "a"*32,"b"*32,"c"*32,"d"*32
            with owner_mail.db_open() as db:
                search.initialize(db)
                initialize(db)
                put_setting(db,AUTOMATION_KEY,"on")
                db.execute("INSERT INTO search_job(id,niche,city,status,created_at,updated_at) VALUES (?,?,?,?,?,?)",
                           (jid,"salons","Sochi","done","a","a"))
                for i in range(2):
                    db.execute("INSERT INTO search_hit(job_id,firm_id,name,email,fit) VALUES (?,?,?,?,?)",
                               (jid,str(i),"Company "+str(i),str(i)+"@example.org",1))
            session = mock.AsyncMock()
            session.get.return_value = mock.Mock(id=7,telegram_id=1)
            imp = await search.studio_campaign_preview(jid,"Campaign","Offer",7,"k"*40,session)
            created = await search.studio_campaign_create(search.StudioCampaignCommit(
                name="Campaign",objective="Offer",request_id=cid,fingerprint=imp["fingerprint"]),jid,7,"k"*40,session)
            self.assertEqual(created["added"],2)
            pre = await review.studio_preparation_preview(cid,7,"k"*40,session)
            queued = await review.studio_prepare(review.StudioPreparationInput(request_id=rid,
                fingerprint=pre["fingerprint"]),cid,7,"k"*40,session)
            self.assertEqual(queued["queued"],2)
            draft = {"subject":"Subject","body":"A neutral and sufficiently long draft for this organization."}
            with mock.patch.object(research,"research_public_site",return_value=""), mock.patch.object(
                    research,"hub",new=mock.AsyncMock(side_effect=[draft,{"critical":False},draft,{"critical":False}])):
                self.assertTrue(await research.prepare_one())
                self.assertTrue(await research.prepare_one())
                self.assertFalse(await research.prepare_one())
            progress = await review.studio_preparation_progress(cid,rid,7,"k"*40,session)
            self.assertEqual(progress["status_counts"],{"review":2})
            drafts = json.loads((await review.studio_preparation_drafts(cid,rid,7,"k"*40,session)).body)["drafts"]
            approval = review.StudioDraftBatchApproval(selections=[
                review.StudioDraftApproval(recipient_id=r["id"],revision=r["revision"]) for r in drafts])
            self.assertEqual(json.loads((await review.studio_preparation_drafts_approve(
                approval,cid,rid,7,"k"*40,session)).body)["approved"],2)
            self.assertIsNone(dispatch.reserve_send())
            preview = json.loads((await review.studio_launch_preview(cid,7,"k"*40,session)).body)
            self.assertTrue(preview["eligible"])
            params = review.StudioLaunchInput(request_id=lid,fingerprint=preview["fingerprint"],legal_basis_confirmed=True)
            self.assertEqual((await review.studio_launch(params,cid,7,"k"*40,session))["approved"],2)
            with mock.patch.object(dispatch,"send_local_smtp") as smtp:
                self.assertTrue(await dispatch.dispatch_one())
                smtp.assert_called_once()
            async def current():
                return json.loads((await review.studio_campaign_status(cid,7,"k"*40,session)).body)
            state = await current()
            self.assertEqual(state["smtp_accepted"],1)
            await review.studio_campaign_pause(review.StudioPauseInput(revision=state["revision"]),cid,7,"k"*40,session)
            self.assertIsNone(dispatch.reserve_send())
            resume = json.loads((await review.studio_launch_preview(cid,7,"k"*40,session)).body)
            self.assertTrue(resume["eligible"])
            self.assertEqual(resume["approved"],1)
            await review.studio_launch(review.StudioLaunchInput(request_id="e"*32,
                fingerprint=resume["fingerprint"],legal_basis_confirmed=True),cid,7,"k"*40,session)
            with owner_mail.db_open() as db:
                sent = db.execute("SELECT id FROM campaign_recipient WHERE status='accepted'").fetchone()[0]
                # Simulate elapsed rate-limit interval without waiting or changing production configuration.
                db.execute("UPDATE campaign_event SET occurred_at='2000-01-01T00:00:00+00:00' WHERE event='send_attempt'")
            label_reply(cid,sent,ReplyLabel(status="interested"),None)
            with mock.patch.object(dispatch,"send_local_smtp",side_effect=TimeoutError) as smtp:
                self.assertTrue(await dispatch.dispatch_one())
                smtp.assert_called_once()
            self.assertIsNone(dispatch.reserve_send())
            final = await current()
            self.assertEqual(final["status_counts"],{"accepted":1,"unknown":1})
            self.assertEqual((final["smtp_accepted"],final["replies"],final["interested"],final["delivery_unknown"]),(1,1,1,1))
            with owner_mail.db_open() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM campaign_event WHERE event='send_attempt'").fetchone()[0],2)
                self.assertEqual(db.execute("SELECT count(DISTINCT recipient_id) FROM campaign_event WHERE event='send_attempt'").fetchone()[0],2)


    async def test_reopen_campaigns_without_chat_history(self):
        import json
        from web.api.routes import mail_campaign_review as review
        from web.api.routes.mail_campaign_store import initialize, audit
        with TemporaryDirectory() as root, mock.patch.dict(os.environ, {
            "SERVGO_MAIL_DATA_DIR": root, "STUDIO_INTERNAL_KEY": "k"*40,
            "SERVGO_MAIL_OWNER_USER_ID": "7", "SERVGO_MAIL_OWNER_TELEGRAM_ID": "",
        }):
            cid,foreign,rid = "a"*32,"b"*32,"c"*32
            with owner_mail.db_open() as db:
                initialize(db)
                db.execute("INSERT INTO campaign(id,name,status,created_at,updated_at) VALUES (?,?,?,?,?)",
                           (cid,"Кампания Сочи","running","a","z"))
                db.execute("INSERT INTO campaign(id,name,status,company_id,created_at,updated_at) VALUES (?,?,?,?,?,?)",
                           (foreign,"Кампания Сочи","running","other","a","z"))
                for i in range(11):
                    db.execute("INSERT INTO campaign(id,name,created_at,updated_at) VALUES (?,?,?,?)",
                               (f"{i:032x}","Straße "+str(i),"a","a"))
                db.execute("INSERT INTO campaign_recipient(id,campaign_id,email,status,created_at) VALUES (?,?,?,?,?)",
                           ("r1",cid,"private@example.org","approved","a"))
                audit(db,cid,"studio_prepare",rid,json.dumps({"queued":1,"fingerprint":"d"*64}))
            session = mock.AsyncMock()
            session.get.return_value = mock.Mock(id=7,telegram_id=1)
            async def listing(query="",page=1):
                return json.loads((await review.studio_campaigns(7,query,page,"k"*40,session)).body)
            first = await listing()
            self.assertTrue(first["has_more"])
            self.assertEqual(len(first["campaigns"]),10)
            second = await listing(page=2)
            self.assertFalse(second["has_more"])
            self.assertEqual(len(second["campaigns"]),2)
            self.assertTrue((await listing("STRASSE"))["has_more"])
            self.assertEqual(len((await listing("STRASSE", 2))["campaigns"]), 1)
            filtered = await listing("сочи")
            self.assertEqual([r["id"] for r in filtered["campaigns"]],[cid])
            self.assertEqual(filtered["campaigns"][0]["approved"],1)
            self.assertNotIn("private@example.org",str(filtered))
            response = await review.studio_campaign_context(cid,7,1,"k"*40,session)
            self.assertEqual(response.headers["cache-control"],"private, no-store")
            context = json.loads(response.body)
            self.assertEqual(context["preparations"][0]["request_id"],rid)
            self.assertEqual(context["status"],"running")
            self.assertNotIn("fingerprint",str(context))
            with owner_mail.db_open() as db:
                audit(db, cid, "studio_prepare", "e"*32, "not-json")
            with self.assertRaises(HTTPException) as bad_receipt:
                await review.studio_campaign_context(cid, 7, 1, "k"*40, session)
            self.assertEqual(bad_receipt.exception.status_code, 409)
            with self.assertRaises(HTTPException) as wrong_company:
                await review.studio_campaign_context(foreign,7,1,"k"*40,session)
            self.assertEqual(wrong_company.exception.status_code,404)
            session.get.return_value = mock.Mock(id=8,telegram_id=1)
            with self.assertRaises(HTTPException) as denied:
                await listing()
            self.assertEqual(denied.exception.status_code,403)


    async def test_resume_same_search_and_cached_exa_without_repeat(self):
        with TemporaryDirectory() as root, mock.patch.dict(os.environ, {
            "SERVGO_MAIL_DATA_DIR":root,"STUDIO_INTERNAL_KEY":"k"*40,
            "SERVGO_MAIL_OWNER_USER_ID":"7","SERVGO_MAIL_OWNER_TELEGRAM_ID":"",
            "EXA_API_KEY":"test-key",
        }):
            jid,rid = "a"*32,"b"*32
            with owner_mail.db_open() as db:
                search.initialize(db)
                db.execute("INSERT INTO search_job(id,niche,city,want,provider,status,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)",
                           (jid,"salons","Sochi",2,"exa","running","a","a"))
                db.execute("INSERT INTO search_hit(job_id,firm_id,name,email,fit,imported) VALUES (?,?,?,?,?,?)",
                           (jid,"exa-old","Old","old@example.org",1,1))
            self.assertTrue(search._save_page(jid,0,[{"id":"exa-old","name":"Old","website":"https://old.example.org","evidence":""},
                {"id":"exa-new","name":"New","website":"https://new.example.org","evidence":""}]))
            session = mock.AsyncMock()
            session.get.return_value = mock.Mock(id=7,telegram_id=1)
            preview = await search.studio_resume_preview(jid,7,"k"*40,session)
            self.assertEqual((preview["status"],preview["found"],preview["ready"]),("interrupted",1,1))
            self.assertEqual(search.detail(jid, None)["job"]["status"], "interrupted")
            self.assertEqual(search.recent(None)[0]["status"], "interrupted")
            with owner_mail.db_open() as db:
                self.assertEqual(db.execute("SELECT status FROM search_job").fetchone()[0], "running")
            data = search.StudioResumeInput(request_id=rid,revision=preview["revision"])
            with self.assertRaises(HTTPException) as stale:
                await search.studio_resume(data.model_copy(update={"revision":"0"*64}),jid,7,"k"*40,session)
            self.assertEqual(stale.exception.status_code,409)
            with mock.patch.object(search.httpx,"AsyncClient",side_effect=AssertionError("must use cached Exa page")), \
                 mock.patch.object(search,"research_public_site",return_value={}) as research, \
                 mock.patch.object(search,"email_from_site",return_value="new@example.org"), \
                 mock.patch.object(search,"judge",new=mock.AsyncMock(return_value=(1,"Fit"))) as judge:
                result = await search.studio_resume(data,jid,7,"k"*40,session)
                task = search.RUNNING[jid]
                self.assertEqual(await search.studio_resume(data,jid,7,"k"*40,session),result)
                await task
                self.assertEqual(await search.studio_resume(data,jid,7,"k"*40,session),result)
                research.assert_called_once()
                judge.assert_awaited_once()
            with owner_mail.db_open() as db:
                self.assertEqual(db.execute("SELECT status FROM search_job WHERE id=?",(jid,)).fetchone()[0],"done")
                self.assertEqual(db.execute("SELECT count(*) FROM search_job").fetchone()[0],1)
                self.assertEqual(db.execute("SELECT count(*) FROM search_hit WHERE job_id=?",(jid,)).fetchone()[0],2)
                self.assertEqual(db.execute("SELECT imported FROM search_hit WHERE firm_id='exa-old'").fetchone()[0],1)
                self.assertEqual(db.execute("SELECT count(*) FROM search_resume_receipt").fetchone()[0],1)
            session.get.return_value = mock.Mock(id=8,telegram_id=1)
            with self.assertRaises(HTTPException) as denied:
                await search.studio_resume(data,jid,8,"k"*40,session)
            self.assertEqual(denied.exception.status_code,403)



class MailReplyPushTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
        from sqlalchemy.pool import StaticPool
        from database.models import Base, User, PushSubscription
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with self.sessions() as db:
            a = User(telegram_id=101, full_name="Owner")
            b = User(telegram_id=102, full_name="Other")
            db.add_all([a,b])
            await db.flush()
            self.owner_id, self.other_id = a.id, b.id
            db.add_all([
                PushSubscription(user_id=a.id, endpoint="https://push.example/owner", p256dh="a", auth="b", is_active=True, binding_scope="account"),
                PushSubscription(user_id=a.id, endpoint="https://push.example/disabled", p256dh="a", auth="b", is_active=False, binding_scope="account"),
                PushSubscription(user_id=a.id, endpoint="https://push.example/guest", p256dh="a", auth="b", is_active=True, binding_scope="booking:42"),
                PushSubscription(user_id=a.id, endpoint="https://push.example/legacy", p256dh="a", auth="b", is_active=True, binding_scope="legacy"),
                PushSubscription(user_id=b.id, endpoint="https://push.example/other", p256dh="a", auth="b", is_active=True, binding_scope="account"),
            ])
            await db.commit()

    async def asyncTearDown(self):
        await self.engine.dispose()

    async def test_only_live_owner_subscriptions_receive_fixed_private_notice(self):
        from unittest.mock import AsyncMock
        from web.api.routes.mail_pwa_push import send_mail_reply_notice
        with patch.dict(os.environ, {"SERVGO_MAIL_OWNER_USER_ID":str(self.owner_id), "SERVGO_MAIL_OWNER_TELEGRAM_ID":""}), \
                patch("bot.services.webpush.send_webpush_to_subscriptions", new=AsyncMock(return_value=1)) as send:
            async with self.sessions() as db:
                self.assertEqual(await send_mail_reply_notice(db, 3),1)
                self.assertEqual(await send_mail_reply_notice(db, 0),0)
            send.assert_awaited_once()
            subscriptions, payload, _ = send.await_args.args
            self.assertEqual([s.endpoint for s in subscriptions],["https://push.example/owner"])
            self.assertEqual(payload["url"],"/mail")
            self.assertEqual(payload["event_kind"],"mail_replies_detected")
            self.assertNotIn("booking_id",payload)
            self.assertNotIn("email",payload)
            self.assertEqual(send.await_args.kwargs["ttl"],3600)

    async def test_ambiguous_or_missing_owner_never_sends(self):
        from unittest.mock import AsyncMock
        from web.api.routes.mail_pwa_push import send_mail_reply_notice
        with patch("bot.services.webpush.send_webpush_to_subscriptions", new=AsyncMock()) as send:
            async with self.sessions() as db:
                for config in [
                    {"SERVGO_MAIL_OWNER_USER_ID":str(self.owner_id),"SERVGO_MAIL_OWNER_TELEGRAM_ID":"102"},
                    {"SERVGO_MAIL_OWNER_USER_ID":str(self.owner_id),"SERVGO_MAIL_OWNER_TELEGRAM_ID":"999999"},
                    {"SERVGO_MAIL_OWNER_USER_ID":str(self.owner_id),"SERVGO_MAIL_OWNER_TELEGRAM_ID":"invalid"},
                    {"SERVGO_MAIL_OWNER_USER_ID":"","SERVGO_MAIL_OWNER_TELEGRAM_ID":""},
                    {"SERVGO_MAIL_OWNER_USER_ID":"not-an-id","SERVGO_MAIL_OWNER_TELEGRAM_ID":""},
                ]:
                    with patch.dict(os.environ,config):
                        self.assertEqual(await send_mail_reply_notice(db,1),0)
            send.assert_not_awaited()

    async def test_worker_uses_new_correlation_count_only_and_notification_failure_isolated(self):
        from unittest.mock import AsyncMock
        from web.api.routes import mail_campaign_worker
        with patch.object(mail_campaign_worker,"scan_replies",side_effect=[2,0,1]), \
                patch.object(mail_campaign_worker,"notify_mail_replies",new=AsyncMock(side_effect=[1,RuntimeError("test")])) as notify:
            self.assertEqual(await mail_campaign_worker.check_replies(),2)
            self.assertEqual(await mail_campaign_worker.check_replies(),0)
            self.assertEqual(await mail_campaign_worker.check_replies(),1)
            self.assertEqual([c.args for c in notify.await_args_list],[(2,),(1,)])

    async def test_missing_gateway_or_database_does_not_attempt_delivery(self):
        from web.api.routes.mail_pwa_push import notify_mail_replies
        with patch.dict(os.environ,{"SERVGO_MAIL_GATEWAY_ENABLED":"false"}):
            self.assertEqual(await notify_mail_replies(1),0)
        with patch.dict(os.environ,{"SERVGO_MAIL_GATEWAY_ENABLED":"true","DATABASE_URL":""}):
            self.assertEqual(await notify_mail_replies(1),0)


if __name__ == "__main__":
    unittest.main()
