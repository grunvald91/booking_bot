"""Генератор sitemap.xml из живого списка бизнесов (scripts/ops/servgo_sitemap.py)."""
import importlib.util
import json
import xml.etree.ElementTree as ET
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "ops" / "servgo_sitemap.py"
spec = importlib.util.spec_from_file_location("servgo_sitemap", SCRIPT)
sm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sm)
NS = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}


def test_build_sitemap_lists_home_and_every_business_including_demo():
    xml = sm.build_sitemap([11, 6, 8])
    locs = [e.text for e in ET.fromstring(xml).findall("s:url/s:loc", NS)]
    assert ET.fromstring(xml).findall("s:url/s:lastmod", NS) == []
    assert locs[0] == "https://servgo.ru/"
    assert set(locs[1:]) == {f"https://servgo.ru/business/{i}" for i in (6, 8, 11)}


def test_main_writes_file_from_api(tmp_path, monkeypatch):
    api = tmp_path / "businesses.json"
    api.write_text(json.dumps([{"id": 6, "name": "Студия"}, {"id": 8, "name": "Массаж (ПРИМЕР)"}]), encoding="utf-8")
    out = tmp_path / "sitemap.xml"
    assert sm.main(["--api-url", api.as_uri(), "--out", str(out)]) == 0
    assert "https://servgo.ru/business/8" in out.read_text(encoding="utf-8")


def test_main_keeps_previous_file_when_api_fails(tmp_path):
    out = tmp_path / "sitemap.xml"
    out.write_text("PREVIOUS", encoding="utf-8")
    assert sm.main(["--api-url", "http://127.0.0.1:9/none", "--out", str(out)]) == 1
    assert out.read_text(encoding="utf-8") == "PREVIOUS"


def test_main_rejects_non_list_payload(tmp_path):
    api = tmp_path / "bad.json"
    api.write_text('{"detail": "error"}', encoding="utf-8")
    out = tmp_path / "sitemap.xml"
    out.write_text("PREVIOUS", encoding="utf-8")
    assert sm.main(["--api-url", api.as_uri(), "--out", str(out)]) == 1
    assert out.read_text(encoding="utf-8") == "PREVIOUS"



def test_company_sitemap_index_written_with_primary_sitemap(tmp_path):
    businesses = tmp_path / "businesses.json"
    businesses.write_text('[{"id": 7}]', encoding="utf-8")
    index = tmp_path / "company-source.xml"
    xml = ('<?xml version="1.0" encoding="UTF-8"?>'
           '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
           '<sitemap><loc>https://servgo.ru/business/7/blog/sitemap.xml</loc></sitemap>'
           '</sitemapindex>')
    index.write_text(xml, encoding="utf-8")
    out = tmp_path / "sitemap.xml"
    assert sm.main(["--api-url", businesses.as_uri(), "--out", str(out),
                    "--with-company", "--company-api-url", index.as_uri()]) == 0
    assert "https://servgo.ru/business/7" in out.read_text(encoding="utf-8")
    assert (tmp_path / "business-blog-sitemap.xml").read_text(encoding="utf-8") == xml


def test_company_sitemap_rejects_html_and_foreign_hosts(tmp_path):
    index = tmp_path / "source.xml"
    for content in (
        "<!doctype html><html><body>SPA</body></html>",
        ('<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
         '<sitemap><loc>https://other.example/business/1/blog/sitemap.xml</loc></sitemap>'
         '</sitemapindex>'),
    ):
        index.write_text(content, encoding="utf-8")
        try:
            sm.fetch_company_blog_sitemap(index.as_uri())
        except (ValueError, ET.ParseError):
            pass
        else:
            raise AssertionError("HTML and foreign URL must not be accepted as company sitemap")
