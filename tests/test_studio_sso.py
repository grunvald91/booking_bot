"""Sign-in bridge to the marketing studio: who gets a link, what the link says, and instant revocation."""
import os
os.environ.setdefault('BOT_TOKEN', 'test-token')
os.environ.setdefault('DATABASE_URL', 'sqlite+aiosqlite:///:memory:')

import base64
import hashlib
import hmac
import json
import time
import unittest
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from sqlalchemy.pool import StaticPool

from database.models import Base, User, Business, BusinessOwner, Employee, Service
from web.api.database import get_db
from web.api.deps import get_current_admin, get_current_user
from web.api.routes import admin, studio_sso, owner_mail

SSO = 's' * 40
KEY = 'k' * 40


def unb64(text):
    return base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))


def read_ticket(url, secret=SSO):
    token = url.split('?t=', 1)[1]
    payload, signature = token.split('.')
    expected = base64.urlsafe_b64encode(hmac.new(secret.encode(), payload.encode(), hashlib.sha256).digest()).decode().rstrip('=')
    assert hmac.compare_digest(signature, expected), 'bad signature'
    return json.loads(unb64(payload))


class StudioSsoTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.env = mock.patch.dict(os.environ, {'STUDIO_SSO_SECRET': SSO, 'STUDIO_INTERNAL_KEY': KEY})
        self.env.start()
        self.engine = create_async_engine('sqlite+aiosqlite:///:memory:', poolclass=StaticPool)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with self.sessions() as db:
            users = {name: User(telegram_id=1000 + i, full_name=name) for i, name in enumerate(
                ['owner', 'co', 'stranger', 'admin', 'inactive', 'master'])}
            db.add_all(users.values()); await db.flush()
            self.u = {name: user.id for name, user in users.items()}
            business = Business(owner_id=users['owner'].id, name='Салон', business_type='salon', is_active=True)
            db.add(business); await db.flush()
            self.business_id = business.id
            db.add(BusinessOwner(business_id=business.id, user_id=users['co'].id, role='co_owner'))
            db.add_all([
                Employee(business_id=business.id, name='A', role='administrator', is_active=True, telegram_id=users['admin'].telegram_id),
                Employee(business_id=business.id, name='I', role='administrator', is_active=False, telegram_id=users['inactive'].telegram_id),
                Employee(business_id=business.id, name='M', role='master', is_active=True, telegram_id=users['master'].telegram_id),
            ])
            await db.commit()
        self.current = 'owner'
        app = FastAPI()
        app.include_router(studio_sso.router)
        app.include_router(owner_mail.router)
        app.include_router(admin.router, prefix='/admin')

        async def user():
            async with self.sessions() as db:
                return await db.get(User, self.u[self.current])

        async def session():
            async with self.sessions() as db:
                yield db
        app.dependency_overrides[get_current_user] = user
        app.dependency_overrides[get_current_admin] = user
        app.dependency_overrides[get_db] = session
        self.client = TestClient(app)

    async def asyncTearDown(self):
        self.client.close(); await self.engine.dispose(); self.env.stop()

    def ticket(self, who):
        self.current = who
        return self.client.post('/studio/ticket', json={'business_id': self.business_id})

    async def set_flag(self, value):
        async with self.sessions() as db:
            (await db.get(Business, self.business_id)).studio_admin_access = value
            await db.commit()

    def access(self, who, key=KEY, business_id=None):
        return self.client.get('/internal/studio/access', headers={'X-Studio-Key': key},
                               params={'user_id': self.u[who], 'business_id': business_id or self.business_id})

    async def test_studio_push_selects_exact_account_and_no_private_payload(self):
        from database.models import PushSubscription
        from bot.services.push_binding import ACCOUNT_SCOPE
        from bot.services import webpush
        async with self.sessions() as db:
            for i, (name, scope, active) in enumerate([
                ("owner", ACCOUNT_SCOPE, True), ("owner", "legacy", True),
                ("owner", "booking:1", True), ("owner", ACCOUNT_SCOPE, False),
                ("co", ACCOUNT_SCOPE, True),
            ]):
                db.add(PushSubscription(user_id=self.u[name], endpoint="https://fcm.googleapis.com/fcm/send/"+str(i),
                                        binding_scope=scope, p256dh="test", auth="test", is_active=active))
            await db.commit()
        data={"user_id":self.u["owner"],"business_id":self.business_id,
              "task_id":"00000000-0000-0000-0000-000000000001","event_kind":"content_ready"}
        def post(data=data,key=KEY):
            return self.client.post("/internal/studio/pwa-notice",json=data,headers={"X-Studio-Key":key})
        with mock.patch.object(webpush,"webpush_configured",return_value=True), mock.patch.object(
                webpush,"send_webpush_to_subscriptions",new_callable=mock.AsyncMock,return_value=1) as send:
            self.assertEqual(post(key="wrong").status_code,403)
            self.assertEqual(post({**data,"user_id":self.u["stranger"]}).status_code,403)
            self.assertEqual(post({**data,"business_id":987654}).status_code,403)
            self.assertEqual(post({**data,"event_kind":"unreviewed"}).status_code,422)
            self.assertEqual(post({**data,"url":"https://evil.example"}).status_code,422)
            self.assertEqual(post({**data,"task_id":"unsafe"}).status_code,422)
            send.assert_not_awaited()
            self.assertEqual(post().json(),{"sent":1})
            subs,payload,db=send.await_args.args
            self.assertEqual(len(subs),1)
            self.assertEqual(subs[0].user_id,self.u["owner"])
            self.assertEqual(payload["url"],"/workspace/growth")
            self.assertEqual(set(payload),{"title","body","url","tag","event_kind"})
            self.assertNotIn("Салон",payload["body"])
            send.reset_mock()
            self.assertEqual(post({**data,"business_id":0}).json(),{"sent":1})
            send.assert_awaited_once()
            self.assertEqual(post({**data,"business_id":0,"user_id":987654}).status_code,403)

    async def test_mail_status_requires_platform_owner_and_internal_key(self):
        def get_status(user_id, key=KEY):
            return self.client.get('/owner-mail/internal/studio/status',
                                   headers={'X-Studio-Key': key}, params={'user_id': user_id})

        with mock.patch.dict(os.environ, {
            'SERVGO_MAIL_OWNER_USER_ID': str(self.u['stranger']),
            'SERVGO_MAIL_OWNER_TELEGRAM_ID': '',
            'SERVGO_MAIL_IMAP_PASSWORD': 'private-imap',
            'SERVGO_MAIL_FROM': 'private-sender',
            'CLAUDEHUB_API_KEY': 'private-key',
            'SERVGO_MAIL_DATA_DIR': '/nonexistent-test-mail-store',
        }):
            self.assertEqual(get_status(self.u['stranger'], 'wrong').status_code, 403)
            self.assertEqual(get_status(self.u['owner']).json(), {'allowed': False})
            self.assertEqual(get_status(self.u['co']).json(), {'allowed': False})
            self.assertEqual(get_status(0).json(), {'allowed': False})
            result = get_status(self.u['stranger'])
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json(), {'allowed': True, 'inbox_ready': True,
                                            'smtp_ready': True, 'ai_ready': True,
                                            'campaign_totals': None})
            self.assertNotIn('private-', result.text)
            with mock.patch.dict(os.environ, {'SERVGO_MAIL_OWNER_USER_ID': ''}):
                self.assertEqual(get_status(self.u['stranger']).json(), {'allowed': False})

    async def test_mail_campaign_totals_are_read_only_and_aggregated(self):
        import sqlite3
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from web.api.routes.mail_campaign_store import initialize
        with TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {'SERVGO_MAIL_DATA_DIR': tmp}):
            path = Path(tmp) / 'mail.sqlite'
            self.assertIsNone(owner_mail.mail_campaign_totals())
            self.assertFalse(path.exists())
            with sqlite3.connect(path) as db:
                initialize(db)
                db.execute("INSERT INTO campaign(id,name,created_at,updated_at) VALUES ('c','SECRET','a','a')")
                db.execute("INSERT INTO campaign_recipient(id,campaign_id,email,status,accepted_at,reply_at,reply_status,created_at) VALUES ('r','c','secret@example.org','unknown','a','a','interested','a')")
            before = path.read_bytes()
            self.assertEqual(owner_mail.mail_campaign_totals(), {'campaigns': 1, 'recipients': 1,
                'smtp_accepted': 1, 'replies': 1, 'interested': 1, 'delivery_unknown': 1})
            self.assertEqual(path.read_bytes(), before)
            connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
            with mock.patch.object(owner_mail.sqlite3, "connect", return_value=connection):
                self.assertEqual(owner_mail.mail_campaign_totals()["campaigns"], 1)
            with self.assertRaises(sqlite3.ProgrammingError):
                connection.execute("SELECT 1")


    async def test_owner_gets_a_signed_short_lived_link(self):
        response = self.ticket('owner')
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body['url'].startswith('https://servgo.ru/studio/sso?t='))
        claims = read_ticket(body['url'])
        self.assertEqual((claims['uid'], claims['biz'], claims['role'], claims['aud']),
                         (self.u['owner'], self.business_id, 'owner', 'growth-studio'))
        self.assertEqual(claims['origin'], 'https://servgo.ru')
        self.assertLessEqual(claims['exp'] - time.time(), 60)
        self.assertGreater(claims['exp'] - time.time(), 50)

    async def test_studio_ticket_binds_to_the_current_servgo_browser_identity(self):
        from web.api.studio_identity import read
        response = self.ticket("owner")
        self.assertEqual(response.status_code, 200)
        cookie = response.headers.get("set-cookie", "")
        self.assertIn("sg_identity=", cookie)
        self.assertIn("httponly", cookie.lower())
        self.assertIn("secure", cookie.lower())
        identity = cookie.split("sg_identity=", 1)[1].split(";", 1)[0]
        self.assertEqual(read(identity), self.u["owner"])

    async def test_ticket_always_uses_servgo_pwa_regardless_of_legacy_flag(self):
        with mock.patch.dict(os.environ, {'SERVGO_GROWTH_GATEWAY_ENABLED': 'true'}):
            response = self.ticket('owner')
        self.assertEqual(response.status_code, 200)
        url = response.json()['url']
        self.assertTrue(url.startswith('https://servgo.ru/studio/sso?t='))
        claims = read_ticket(url)
        self.assertEqual((claims['uid'], claims['biz'], claims['aud']),
                         (self.u['owner'], self.business_id, 'growth-studio'))

    async def test_unrecognized_gateway_flag_cannot_reenable_old_destination(self):
        with mock.patch.dict(os.environ, {'SERVGO_GROWTH_GATEWAY_ENABLED': 'not-configured'}):
            response = self.ticket('owner')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['url'].startswith('https://servgo.ru/studio/sso?t='))

    async def test_every_link_is_unique(self):
        first = read_ticket(self.ticket('owner').json()['url'])['jti']
        second = read_ticket(self.ticket('owner').json()['url'])['jti']
        self.assertNotEqual(first, second)

    async def test_link_signed_with_another_secret_does_not_verify(self):
        url = self.ticket('owner').json()['url']
        with self.assertRaises(AssertionError):
            read_ticket(url, secret='x' * 40)

    async def test_co_owner_is_allowed_stranger_is_not(self):
        self.assertEqual(read_ticket(self.ticket('co').json()['url'])['role'], 'co_owner')
        self.assertEqual(self.ticket('stranger').status_code, 403)

    async def test_unknown_owner_role_fails_closed_for_all_studio_endpoints(self):
        # The DB column allows arbitrary strings; never promote such rows.
        async with self.sessions() as db:
            link = await db.scalar(select(BusinessOwner).where(
                BusinessOwner.business_id == self.business_id,
                BusinessOwner.user_id == self.u['co']))
            link.role = 'viewer'
            await db.commit()
        self.assertEqual(self.ticket('co').status_code, 403)
        listing = self.client.get('/studio/businesses')
        self.assertEqual(listing.status_code, 200)
        self.assertNotIn(self.business_id, [item['id'] for item in listing.json()])
        denied = self.access('co')
        self.assertEqual(denied.status_code, 200)
        self.assertEqual(denied.json(), {'allowed': False, 'role': None})

    async def test_administrator_needs_the_owner_switch(self):
        self.assertEqual(self.ticket('admin').status_code, 403)
        await self.set_flag(True)
        response = self.ticket('admin')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(read_ticket(response.json()['url'])['role'], 'administrator')

    async def test_inactive_administrator_and_master_never_get_in(self):
        await self.set_flag(True)
        self.assertEqual(self.ticket('inactive').status_code, 403)
        self.assertEqual(self.ticket('master').status_code, 403)

    async def test_unknown_business_is_refused(self):
        self.current = 'owner'
        self.assertEqual(self.client.post('/studio/ticket', json={'business_id': 99999}).status_code, 403)

    async def test_without_secrets_nothing_works(self):
        with mock.patch.dict(os.environ, {'STUDIO_SSO_SECRET': '', 'STUDIO_INTERNAL_KEY': ''}):
            self.assertEqual(self.ticket('owner').status_code, 503)
            self.assertEqual(self.access('owner').status_code, 503)

    async def test_short_secrets_are_not_accepted(self):
        with mock.patch.dict(os.environ, {'STUDIO_SSO_SECRET': 'short'}):
            self.assertEqual(self.ticket('owner').status_code, 503)

    async def test_internal_check_requires_the_key(self):
        self.assertEqual(self.access('owner', key='wrong').status_code, 403)
        self.assertEqual(self.client.get('/internal/studio/access',
                                         params={'user_id': 1, 'business_id': 1}).status_code, 403)
        self.assertEqual(self.access('owner').json(), {'allowed': True, 'role': 'owner'})

    async def test_internal_check_follows_the_switch_immediately(self):
        await self.set_flag(True)
        self.assertEqual(self.access('admin').json(), {'allowed': True, 'role': 'administrator'})
        await self.set_flag(False)
        self.assertEqual(self.access('admin').json(), {'allowed': False, 'role': None})

    async def test_internal_check_follows_removal_of_the_employee(self):
        await self.set_flag(True)
        async with self.sessions() as db:
            employee = await db.scalar(__import__('sqlalchemy').select(Employee).where(Employee.name == 'A'))
            employee.is_active = False
            await db.commit()
        self.assertFalse(self.access('admin').json()['allowed'])

    async def test_internal_check_for_other_business_is_denied(self):
        self.assertFalse(self.access('owner', business_id=424242).json()['allowed'])
        self.assertFalse(self.access('stranger').json()['allowed'])

    async def test_only_owners_can_change_the_switch(self):
        self.current = 'owner'
        response = self.client.put(f'/admin/businesses/{self.business_id}', json={'studio_admin_access': True})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['studio_admin_access'])
        self.assertTrue(self.access('admin').json()['allowed'])
        detail = self.client.get(f'/admin/businesses/{self.business_id}/detail').json()
        self.assertTrue(detail['studio_admin_access'])

    async def test_the_entry_list_shows_only_what_the_person_can_open(self):
        self.current = 'admin'
        self.assertEqual(self.client.get('/studio/businesses').json(), [])
        await self.set_flag(True)
        self.assertEqual(self.client.get('/studio/businesses').json(),
                         [{'id': self.business_id, 'name': 'Салон', 'role': 'administrator'}])
        self.current = 'owner'
        self.assertEqual([b['role'] for b in self.client.get('/studio/businesses').json()], ['owner'])
        for who in ('stranger', 'master', 'inactive'):
            self.current = who
            self.assertEqual(self.client.get('/studio/businesses').json(), [])

    async def test_studio_account_ticket_does_not_require_booking_access(self):
        self.current = 'stranger'
        response = self.client.post('/studio/account-ticket')
        self.assertEqual(response.status_code, 200)
        claims = read_ticket(response.json()['url'])
        self.assertEqual((claims['uid'], claims['biz'], claims['role']),
                         (self.u['stranger'], 0, 'account'))
        self.assertIn('sg_identity=', response.headers.get('set-cookie', ''))
        endpoint = '/internal/studio/account'
        params = {'user_id': self.u['stranger']}
        self.assertEqual(self.client.get(endpoint, params=params).status_code, 403)
        headers = {'X-Studio-Key': KEY}
        self.assertEqual(self.client.get(endpoint, params=params, headers=headers).json(), {'allowed': True})
        self.assertEqual(self.client.get(endpoint, params={'user_id': 999999}, headers=headers).json(),
                         {'allowed': False})

    async def test_internal_business_list_is_server_only_and_rechecks_roles(self):
        endpoint = '/internal/studio/businesses'
        params = {'user_id': self.u['owner']}
        self.assertEqual(self.client.get(endpoint, params=params).status_code, 403)
        self.assertEqual(self.client.get(endpoint, params=params,
                                        headers={'X-Studio-Key': 'wrong'}).status_code, 403)
        headers = {'X-Studio-Key': KEY}
        first = self.client.get(endpoint, params=params, headers=headers)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json(), [{'id': self.business_id, 'name': 'Салон', 'role': 'owner'}])

        async with self.sessions() as db:
            second = Business(owner_id=self.u['owner'], name='Вторая компания',
                              business_type='salon', is_active=True)
            db.add(second)
            await db.commit()
            second_id = second.id
        listed = self.client.get(endpoint, params=params, headers=headers).json()
        self.assertEqual({item['id'] for item in listed}, {self.business_id, second_id})
        self.assertEqual(self.client.get(endpoint, params={'user_id': self.u['stranger']},
                                         headers=headers).json(), [])
        self.assertEqual(self.client.get(endpoint, params={'user_id': 999999},
                                         headers=headers).json(), [])

        await self.set_flag(True)
        admin_list = self.client.get(endpoint, params={'user_id': self.u['admin']},
                                     headers=headers).json()
        self.assertEqual([item['id'] for item in admin_list], [self.business_id])
        await self.set_flag(False)
        self.assertEqual(self.client.get(endpoint, params={'user_id': self.u['admin']},
                                         headers=headers).json(), [])

    async def test_the_entry_list_is_empty_while_sign_in_is_not_configured(self):
        with mock.patch.dict(os.environ, {'STUDIO_SSO_SECRET': '', 'STUDIO_INTERNAL_KEY': ''}):
            self.current = 'owner'
            self.assertEqual(self.client.get('/studio/businesses').json(), [])

    def profile(self, who, key=KEY, business_id=None):
        return self.client.get('/internal/studio/business', headers={'X-Studio-Key': key},
                               params={'user_id': self.u[who], 'business_id': business_id or self.business_id})

    async def test_company_data_goes_only_to_owners_and_only_what_is_public(self):
        async with self.sessions() as db:
            business = await db.get(Business, self.business_id)
            business.address = 'Сочи, Навагинская 1'
            business.payment_details = 'КАРТА 1111 2222 3333 4444'
            business.payment_phone = '+79990000000'
            db.add_all([Service(business_id=self.business_id, name='Стрижка', duration_minutes=60, price=2500, is_active=True),
                        Service(business_id=self.business_id, name='Скрытая', duration_minutes=30, price=1, is_active=False),
                        Service(business_id=self.business_id, name='Доп', duration_minutes=0, price=5, is_active=True, is_additional=True)])
            await db.commit()
        response = self.profile('owner')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['name'], 'Салон')
        self.assertEqual([s['name'] for s in data['services']], ['Стрижка'])
        self.assertNotIn('1111', response.text)
        self.assertNotIn('79990000000', response.text)
        self.assertEqual(self.profile('co').status_code, 200)

    async def test_rental_halls_are_sent_but_people_never_are(self):
        self.assertEqual(self.profile('owner').json()['resources'], [])  # a salon: employees are people
        async with self.sessions() as db:
            (await db.get(Business, self.business_id)).business_type = 'venue_rental'
            db.add(Employee(business_id=self.business_id, name='Зал Лофт', role='master', is_active=True, capacity=20))
            await db.commit()
        names = [r['name'] for r in self.profile('owner').json()['resources']]
        self.assertIn('Зал Лофт', names)
        self.assertNotIn('A', names)  # the administrator is a person, not a hall

    async def test_company_data_is_refused_to_administrators_strangers_and_wrong_key(self):
        await self.set_flag(True)
        self.assertEqual(self.profile('admin').status_code, 403)
        self.assertEqual(self.profile('stranger').status_code, 403)
        self.assertEqual(self.profile('owner', key='wrong').status_code, 403)
        with mock.patch.dict(os.environ, {'STUDIO_INTERNAL_KEY': ''}):
            self.assertEqual(self.profile('owner').status_code, 503)

    async def test_the_switch_is_off_by_default(self):
        detail = self.client.get(f'/admin/businesses/{self.business_id}/detail').json()
        self.assertFalse(detail['studio_admin_access'])


if __name__ == '__main__':
    unittest.main()
