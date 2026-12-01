"""Regression coverage for the focused rehearsal landing (no network or real bookings)."""
import os
os.environ.setdefault("BOT_TOKEN", "123:test")
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")

import unittest
from aiohttp.test_utils import TestClient, TestServer

from webapp.niches import get_niche, list_niches
from webapp.server import create_webapp, validate_landing_request_payload


class RehearsalLandingTest(unittest.IsolatedAsyncioTestCase):
    async def test_focused_page_and_labelled_example(self):
        async with TestClient(TestServer(create_webapp())) as client:
            response = await client.get("/rehearsal")
            self.assertEqual(response.status, 200)
            html = await response.text()
            for value in (
                "Больше репетиций. Меньше переписки.",
                'href="#rehearsal-demo"',
                'id="rehearsal-demo"',
                'data-rehearsal-calc',
                'data-monthly-price="2990"',
                'name="consent" value="yes" required',
                "не реальная доступность или бронь",
                'name="niche" value="rehearsal"',
                'https://promo.servgo.ru/rehearsal',
            ):
                self.assertIn(value, html)
            self.assertNotIn("Другие ниши ServGo", html)
            self.assertNotIn("[[", html)
            sitemap = await (await client.get("/sitemap.xml")).text()
            self.assertIn("https://promo.servgo.ru/rehearsal", sitemap)
            other = await (await client.get("/beauty")).text()
            self.assertNotIn('id="rehearsal-demo"', other)
            self.assertIn("Другие ниши ServGo", other)
            self.assertNotIn('data-rehearsal-calc', other)
            self.assertIn('name="consent" value="yes" required', other)

    def test_existing_lead_contract(self):
        self.assertIn("rehearsal", list_niches())
        niche = get_niche("rehearsal")
        self.assertEqual(niche["offer"]["studio_price_month"], 2990)
        payload = validate_landing_request_payload({
            "name": "Test", "email": "test@example.invalid", "niche": "rehearsal",
            "utm_campaign": "rehearsal_pilot",
        })
        self.assertEqual(payload["niche"], "Репетиционные базы")
        self.assertEqual(payload["utm_campaign"], "rehearsal_pilot")
