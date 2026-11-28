"""Studio search uses the existing Mail worker and one durable request ID."""
import os
os.environ.setdefault("BOT_TOKEN", "test-token")
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
import asyncio
import unittest
from tempfile import TemporaryDirectory
from unittest import mock

from fastapi import HTTPException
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
                    with self.assertRaises(HTTPException) as mismatch:
                        await search.studio_start_search(data.model_copy(update={"want": 6}), 7, "k"*40, db)
                    self.assertEqual(mismatch.exception.status_code, 409)
                finally:
                    search.RUNNING.pop("a"*32, None)


if __name__ == "__main__":
    unittest.main()
