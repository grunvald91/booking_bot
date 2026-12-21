"""Блог на servgo.ru: статьи платформы, FAQ-разметка, llms.txt, карта сайта, редирект."""
import os
os.environ.setdefault('BOT_TOKEN', '123:test')
os.environ.setdefault('DATABASE_URL', 'sqlite+aiosqlite:///:memory:')

import json
import re
import unittest
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer

from webapp import blog_feed
from webapp.server import create_webapp

RAW = {
    "slug": "kak-vybrat-crm", "title": "Как выбрать CRM для салона",
    "description": "Короткий разбор выбора CRM.", "category": "Сравнение и выбор",
    "lead": "Выбор CRM начинается с процессов салона.",
    "direct_answer": "Выбирайте CRM по тому, как у вас устроена запись.",
    "sections": [{"title": "С чего начать", "paragraphs": ["Опишите процесс."], "bullets": ["Запись", "Напоминания"]}],
    "closing": "Начните с малого.",
    "faq": [{"question": "Нужна ли CRM салону?", "answer": "Нужна, если записей больше десятка в день и есть повторные клиенты."}],
    "cta": "Подключить запись", "published_at": "2026-10-28T09:00:00+00:00", "updated_at": "2026-10-28T10:00:00+00:00",
}


async def fake_feed(*a, **k):
    article = blog_feed.normalize(RAW)
    return [article]


class NormalizeTest(unittest.TestCase):
    def test_valid_item(self):
        a = blog_feed.normalize(RAW)
        self.assertEqual(a["updated"], "2026-10-28")
        self.assertEqual(a["date_label"], "28 октября 2026")
        self.assertTrue(a["from_feed"])
        self.assertEqual(a["published_timestamp"], RAW["published_at"])
        self.assertEqual(a["updated_timestamp"], RAW["updated_at"])
        self.assertTrue(a["modified_since_published"])
        self.assertEqual(a["published_label"], "28 октября 2026")

    def test_unchanged_publication_keeps_original_date(self):
        raw = {**RAW, "updated_at": RAW["published_at"]}
        result = blog_feed.normalize(raw)
        self.assertFalse(result["modified_since_published"])
        self.assertEqual(result["updated_timestamp"], result["published_timestamp"])

    def test_cover_is_versioned_and_same_service_only(self):
        digest = "f" * 64
        result = blog_feed.normalize({**RAW, "cover_version": digest, "cover_url": "https://untrusted.invalid"})
        self.assertEqual(result["cover_url"],
            f"https://growth.servgo.ru/public/blog/servgo/articles/{RAW['slug']}/cover/{digest}.webp")
        self.assertIsNone(blog_feed.normalize({**RAW, "cover_version": "../bad"})["cover_url"])

    def test_display_dates_follow_moscow_without_changing_source(self):
        stamp = "2026-12-05T21:00:00+00:00"
        result = blog_feed.normalize({**RAW, "published_at": stamp, "updated_at": stamp})
        self.assertEqual(result["published_label"], "6 декабря 2026")
        self.assertEqual(result["published_timestamp"], stamp)

    def test_verified_company_facts_pass_through_without_html(self):
        raw = {**RAW, "company_facts": [
            "Собственная база клиентов.", "<script>alert(1)</script>", "", 17]}
        article = blog_feed.normalize(raw)
        self.assertEqual(article["company_facts"], [
            "Собственная база клиентов.", "<script>alert(1)</script>"])

    def test_ordered_source_blocks_keep_interleaved_paragraphs(self):
        raw = {**RAW, "sections": [{
            "title": "Как выбрать",
            "paragraphs": ["Начало", "Конец"],
            "bullets": ["Шаг один", "Шаг два"],
            "blocks": [
                {"type": "paragraph", "text": "Начало"},
                {"type": "list", "ordered": True, "items": ["Шаг один", "Шаг два"]},
                {"type": "paragraph", "text": "Конец"},
            ],
        }]}
        article = blog_feed.normalize(raw)
        self.assertEqual(article["sections"][0]["blocks"][1]["items"], ["Шаг один", "Шаг два"])
        self.assertTrue(article["sections"][0]["blocks"][1]["ordered"])

    def test_safe_rich_blocks_normalized(self):
        raw = {**RAW, "sections": [{
            "title": "Правила",
            "blocks": [
                {"type": "subheading", "text": "Уточните длительность"},
                {"type": "paragraph", "text": "**Важное** условие",
                 "spans": [{"text": "Важное", "style": "strong"},
                           {"text": " условие", "style": "text"}]},
                {"type": "quote", "text": "*Рекомендация*",
                 "spans": [{"text": "Рекомендация", "style": "em"}]},
                {"type": "list", "ordered": False,
                 "items": ["**Расписание**", "Клиентская база"],
                 "item_spans": [[{"text": "Расписание", "style": "strong"}],
                                [{"text": "Клиентская база", "style": "text"}]]},
            ],
        }]}
        blocks = blog_feed.normalize(raw)["sections"][0]["blocks"]
        self.assertEqual([b["type"] for b in blocks],
                         ["subheading", "paragraph", "quote", "list"])
        self.assertEqual(blocks[1]["spans"][0]["style"], "strong")
        self.assertEqual(blocks[-1]["item_spans"][0][0]["text"], "Расписание")

    def test_external_html_style_is_not_accepted(self):
        raw = {**RAW, "sections": [{
            "title": "Проверка",
            "blocks": [{"type": "paragraph", "text": "Простой текст",
                        "spans": [{"text": "Простой текст", "style": "raw_html"}]}],
        }]}
        block = blog_feed.normalize(raw)["sections"][0]["blocks"][0]
        self.assertNotIn("spans", block)

    def test_broken_items_dropped(self):
        self.assertIsNone(blog_feed.normalize({**RAW, "slug": "../x"}))
        self.assertIsNone(blog_feed.normalize({**RAW, "sections": []}))
        self.assertIsNone(blog_feed.normalize({"slug": "a"}))


class BlogFeedPagesTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.patch = patch('webapp.blog_feed.feed_articles', fake_feed)
        self.patch.start()

    async def asyncTearDown(self):
        self.patch.stop()

    async def test_blog_actions_keep_destinations_without_decorative_arrows(self):
        async with TestClient(TestServer(create_webapp())) as c:
            index = await (await c.get('/blog')).text()
            article = await (await c.get('/blog/kak-vybrat-crm')).text()
        self.assertIn('href="#articles" style="margin-left:0">Читать статьи</a>', index)
        self.assertIn('href="/blog/kak-vybrat-crm"', index)
        self.assertIn('class="blog-text-link">Читать статью</span>', index)
        self.assertIn('href="/#launch">Посмотреть платформу</a>', index)
        self.assertIn('>Обсудить подключение ServGo</a>', article)
        self.assertIn('href="/blog">Вернуться ко всем статьям</a>', article)
        for html in (index, article):
            self.assertNotIn('<span aria-hidden="true">→</span>', html)
            self.assertNotIn('<span aria-hidden="true">↗</span>', html)
            self.assertNotRegex(html, r'[←↓↑↗]\s*</a>|>\s*[←↓↑]')

    async def test_article_has_answer_faq_and_jsonld(self):
        async with TestClient(TestServer(create_webapp())) as c:
            res = await c.get('/blog/kak-vybrat-crm')
            html = await res.text()
        self.assertEqual(res.status, 200)
        self.assertIn('Выбирайте CRM по тому', html)
        self.assertIn('Частые вопросы', html)
        types = [json.loads(m)["@type"] for m in re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)]
        self.assertEqual(types, ["BlogPosting", "FAQPage"])
        self.assertIn('rel="canonical" href="https://servgo.ru/blog/kak-vybrat-crm"', html)

    async def test_schema_dates_match_source_and_visible_date_labels(self):
        async with TestClient(TestServer(create_webapp())) as c:
            response = await c.get('/blog/kak-vybrat-crm')
            body = await response.text()
        self.assertEqual(response.status, 200)
        ld = [json.loads(x) for x in re.findall(
            r'<script type="application/ld\+json">(.*?)</script>', body, re.S)]
        article = next(x for x in ld if x["@type"] == "BlogPosting")
        self.assertEqual(article["datePublished"], RAW["published_at"])
        self.assertEqual(article["dateModified"], RAW["updated_at"])
        self.assertIn('Опубликовано 28 октября 2026', body)
        self.assertNotIn('Обновлено 28 октября 2026', body)

    async def test_fallback_cover_mobile_toc_and_safe_lead(self):
        raw = {**RAW, "lead": "Сначала **проверьте <script>** в одном месте.",
               "sections": RAW["sections"] * 2}
        async def sample(*a, **kw):
            return [blog_feed.normalize(raw)]
        with patch("webapp.blog_feed.feed_articles", sample):
            async with TestClient(TestServer(create_webapp())) as c:
                body = await (await c.get("/blog/kak-vybrat-crm")).text()
        self.assertIn("blog-article-cover--fallback", body)
        self.assertIn('<details class="blog-mobile-toc">', body)
        self.assertIn('<strong>проверьте &lt;script&gt;</strong>', body)
        self.assertLess(body.index('aria-label="О платформе ServGo"'), body.index('class="blog-related"')
                        if 'class="blog-related"' in body else len(body))

    async def test_raster_cover_present_in_hero_and_search_metadata(self):
        digest = "b" * 64
        async def sample(*a, **kw):
            return [blog_feed.normalize({**RAW, "cover_version": digest})]
        with patch("webapp.blog_feed.feed_articles", sample):
            async with TestClient(TestServer(create_webapp())) as c:
                article = await (await c.get("/blog/kak-vybrat-crm")).text()
                index = await (await c.get("/blog")).text()
        ref = f"https://growth.servgo.ru/public/blog/servgo/articles/{RAW['slug']}/cover/{digest}.webp"
        self.assertIn(f'<img src="{ref}" width="1200" height="675" alt=""', article)
        self.assertIn(f'<meta property="og:image" content="{ref}">', article)
        self.assertIn(f'"image": "{ref}"', article)
        self.assertIn(f'<img src="{ref}"', index)
        self.assertNotIn("blog-article-cover--fallback", article)

    async def test_live_article_renders_verified_facts_as_escaped_text(self):
        raw = {**RAW, "company_facts": [
            "Подтверждённая возможность", "<script>alert(1)</script>"]}
        async def with_facts(*a, **kw):
            return [blog_feed.normalize(raw)]
        with patch("webapp.blog_feed.feed_articles", with_facts):
            async with TestClient(TestServer(create_webapp())) as c:
                html = await (await c.get("/blog/kak-vybrat-crm")).text()
        self.assertIn("Подтверждённая возможность", html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)
        self.assertNotIn("<script>alert(1)</script>", html)

    async def test_rendered_seo_list_stays_between_paragraphs(self):
        raw = {**RAW, "sections": [{
            "title": "Проверка",
            "paragraphs": ["До списка", "После списка"],
            "bullets": ["Первый шаг", "Второй шаг"],
            "blocks": [
                {"type": "paragraph", "text": "До списка"},
                {"type": "list", "ordered": True, "items": ["Первый шаг", "Второй шаг"]},
                {"type": "paragraph", "text": "После списка"},
            ],
        }]}
        async def blocked_feed(*a, **kw):
            return [blog_feed.normalize(raw)]
        with patch('webapp.blog_feed.feed_articles', blocked_feed):
            async with TestClient(TestServer(create_webapp())) as c:
                html = await (await c.get('/blog/kak-vybrat-crm')).text()
        self.assertIn('<ol class="blog-ordered-list">', html)
        self.assertLess(html.index('До списка'), html.index('Первый шаг'))
        self.assertLess(html.index('Первый шаг'), html.index('После списка'))
        self.assertEqual(html.count('Первый шаг'), 1)

    async def test_rich_emphasis_and_heading_render_with_html_escaped(self):
        raw = {**RAW, "sections": [{
            "title": "Структура записи",
            "blocks": [
                {"type": "subheading", "text": "Сначала правила"},
                {"type": "paragraph", "text": "**<script>alert(1)</script>** и *проверка*",
                 "spans": [{"text": "<script>alert(1)</script>", "style": "strong"},
                           {"text": " и ", "style": "text"},
                           {"text": "проверка", "style": "em"}]},
                {"type": "quote", "text": "Сохраняйте историю",
                 "spans": [{"text": "Сохраняйте историю", "style": "strong"}]},
            ],
        }]}
        async def formatted_feed(*a, **kw):
            return [blog_feed.normalize(raw)]
        with patch("webapp.blog_feed.feed_articles", formatted_feed):
            async with TestClient(TestServer(create_webapp())) as c:
                html = await (await c.get("/blog/kak-vybrat-crm")).text()
        self.assertIn('<h3 class="blog-subheading">Сначала правила</h3>', html)
        self.assertIn("<strong>&lt;script&gt;alert(1)&lt;/script&gt;</strong>", html)
        self.assertIn("<em>проверка</em>", html)
        self.assertIn('<blockquote class="blog-editorial-note">', html)
        self.assertNotIn("<script>alert(1)</script>", html)

    async def test_list_sitemap_and_llms(self):
        async with TestClient(TestServer(create_webapp())) as c:
            self.assertIn('kak-vybrat-crm', await (await c.get('/blog')).text())
            self.assertIn('https://servgo.ru/blog/kak-vybrat-crm', await (await c.get('/blog/sitemap.xml')).text())
            llms = await (await c.get('/llms.txt')).text()
            robots = await (await c.get('/robots.txt')).text()
        self.assertIn('[Как выбрать CRM для салона](https://servgo.ru/blog/kak-vybrat-crm)', llms)
        self.assertIn('https://servgo.ru/blog/sitemap.xml', robots)

    async def test_builtin_articles_keep_working_when_feed_down(self):
        self.patch.stop()
        blog_feed.reset_cache()
        with patch('webapp.blog_feed.GROWTH_FEED_BASE', 'https://feed.test/articles'), \
                patch('webapp.blog_feed._download', side_effect=OSError) as download:
            async with TestClient(TestServer(create_webapp())) as c:
                res = await c.get('/blog')
        self.patch.start()
        self.assertEqual(res.status, 200)
        self.assertEqual(download.call_count, 1)

    async def test_editorial_pilot_renders_html_and_honest_sitemap_dates(self):
        from webapp.blog_indexing_pilot import EDIT_DATE, EDIT_LABEL

        async def sample(*args, **kwargs):
            return [
                blog_feed.normalize({**RAW, "slug": slug})
                for slug in ("vedenie-zapisey", "programma-dlya-zapisi-klientov-po-vremeni", "salon-krasoty")
            ]

        with patch("webapp.blog_feed.feed_articles", side_effect=sample):
            async with TestClient(TestServer(create_webapp())) as client:
                response = await client.get("/blog/vedenie-zapisey")
                self.assertEqual(response.status, 200)
                html = await response.text()
                self.assertIn('href="/blog/programma-dlya-zapisi-klientov-po-vremeni"', html)
                self.assertIn('href="/blog/fill-empty-slots-in-beauty-salon"', html)
                for slug, heading in (
                    ("salon-krasoty", "если клиенты пишут в мессенджер"),
                    ("programma-dlya-zapisi-klientov-po-vremeni", "Пять проверок календаря"),
                    ("fill-empty-slots-in-beauty-salon", "расчёт на двух окнах"),
                ):
                    target = await client.get("/blog/" + slug)
                    self.assertEqual(target.status, 200)
                    page = await target.text()
                    self.assertIn(heading, page)
                    self.assertIn(EDIT_LABEL, page)
                    self.assertIn('rel="canonical" href="https://servgo.ru/blog/' + slug + '"', page)
                sitemap = await (await client.get("/blog/sitemap.xml")).text()
                self.assertIn(
                    "<loc>https://servgo.ru/blog/salon-krasoty</loc><lastmod>" + EDIT_DATE + "</lastmod>",
                    sitemap,
                )

    async def test_editorial_pilot_omits_links_to_missing_target(self):
        from webapp.blog_indexing_pilot import apply_editorial_pilot

        article = blog_feed.normalize({**RAW, "slug": "vedenie-zapisey"})
        result, = apply_editorial_pilot([article])
        self.assertNotIn("editorial_links", result)
        self.assertEqual(result["updated"], article["updated"])

    async def test_old_consumer_url_redirects_after_owner_guide_goes_live(self):
        raw = {**RAW,
               "slug": "kak-psihologu-organizovat-zapis-klientov",
               "title": "Как психологу организовать запись клиентов"}
        async def owner_feed(*a, **kw):
            return [blog_feed.normalize(raw)]
        with patch("webapp.blog_feed.feed_articles", owner_feed):
            async with TestClient(TestServer(create_webapp())) as c:
                res = await c.get("/blog/zapis-k-psihologu", allow_redirects=False)
                new = await c.get("/blog/kak-psihologu-organizovat-zapis-klientov")
        self.assertEqual(res.status, 301)
        self.assertEqual(res.headers["Location"],
                         "https://servgo.ru/blog/kak-psihologu-organizovat-zapis-klientov")
        self.assertEqual(new.status, 200)

    async def test_no_redirect_before_new_page_exists(self):
        raw = {**RAW, "slug": "zapis-k-psihologu"}
        async def still_old_feed(*a, **kw):
            return [blog_feed.normalize(raw)]
        with patch("webapp.blog_feed.feed_articles", still_old_feed):
            async with TestClient(TestServer(create_webapp())) as c:
                res = await c.get("/blog/zapis-k-psihologu", allow_redirects=False)
        self.assertEqual(res.status, 200)

    async def test_unknown_slug_404(self):
        async with TestClient(TestServer(create_webapp())) as c:
            self.assertEqual((await c.get('/blog/net-takoj')).status, 404)

    async def test_old_promo_host_redirects(self):
        async with TestClient(TestServer(create_webapp())) as c:
            res = await c.get('/blog/kak-vybrat-crm', headers={'Host': 'promo.servgo.ru'}, allow_redirects=False)
        self.assertEqual(res.status, 301)
        self.assertEqual(res.headers['Location'], 'https://servgo.ru/blog/kak-vybrat-crm')


class IncrementalFeedTest(unittest.IsolatedAsyncioTestCase):
    """Полный текст скачивается только для новых или изменённых статей."""

    async def test_unchanged_articles_are_not_downloaded_again(self):
        calls = []

        class Resp:
            def __init__(self, body):
                self.body, self.status = body, 200
            async def __aenter__(self):
                return self
            async def __aexit__(self, *a):
                return False
            def raise_for_status(self):
                pass
            async def json(self):
                return self.body

        class Session:
            def get(self, url):
                calls.append(url)
                if url.endswith('/articles'):
                    return Resp({"articles": [{"slug": RAW["slug"], "updated_at": RAW["updated_at"]}]})
                return Resp(RAW)

        class UpdateCover(Session):
            def get(self, url):
                calls.append(url)
                update = {**RAW, "cover_version": "a" * 64}
                return Resp({"articles": [update]} if url.endswith("/articles") else update)

        blog_feed.reset_cache()
        with patch('webapp.blog_feed.GROWTH_FEED_BASE', 'https://feed.test/articles'):
            first = await blog_feed._download(Session())
            second = await blog_feed._download(Session())
            updated = await blog_feed._download(UpdateCover())
            await blog_feed._download(UpdateCover())
        blog_feed.reset_cache()
        self.assertEqual([a["slug"] for a in second], [RAW["slug"]])
        self.assertEqual(len(first), 1)
        self.assertEqual(sum(1 for u in calls if u.endswith(RAW["slug"])), 2)
        self.assertEqual(updated[0]["published_timestamp"], first[0]["published_timestamp"])
        self.assertTrue(updated[0]["cover_url"].endswith(".webp"))


if __name__ == '__main__':
    unittest.main()
