"""2GIS company search: reading its pages, stopping when refused, loading results into a campaign."""
import asyncio
import json
import os

os.environ.setdefault("BOT_TOKEN", "test-token")
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")

import httpx
import pytest

from web.api.routes import mail_company_search as search
from web.api.routes import owner_mail
from web.api.routes.mail_campaign_api import CampaignInput, create_campaign
from web.api.routes.mail_campaign_store import initialize as init_campaigns


def page(state):
    """A page shaped like the real one: the data sits in `initialState = JSON.parse('...')`."""
    raw = json.dumps(state, ensure_ascii=False).replace("\\", "\\\\").replace("'", "\\'")
    return "<html><script>var __x = 1; var initialState = JSON.parse('" + raw + "');</script></html>"


def profile(firm_id, name, rubrics=("Салоны красоты",), contacts=None, rating=4.8):
    data = {"id": firm_id, "name": name, "address_name": "улица Роз, 1", "reviews": {"general_rating": rating},
            "rubrics": [{"name": r, "kind": "primary"} for r in rubrics]}
    if contacts is not None:
        data["contact_groups"] = [{"contacts": contacts}]
    return {"data": data, "meta": {"code": 200}}


def search_page(ids, firms, current=1, pages=1, total=None):
    return page({"data": {
        "entity": {"profile": {i: profile(i, firms[i]) for i in ids}},
        "search": {"profile": {"q": {"data": {"pages": pages, "total": total or len(ids), "currentPage": current}}},
                   "pagination": {"q": {str(current): {"data": list(ids), "meta": {"code": 200}}}}}}})


def firm_page(firm_id, name, contacts, rubrics=("Салоны красоты",)):
    return page({"data": {"entity": {"profile": {firm_id: profile(firm_id, name, rubrics, contacts)}}}})


CONTACTS_FULL = [
    {"type": "phone", "value": "+78620000001", "text": "+7 (862) 000-00-01"},
    {"type": "website", "url": "http://www.mint-studio.ru/booking?utm_source=2gis&utm_medium=cpc&a=1",
     "value": "http://link.2gis.ru/1.2/x?http://www.mint-studio.ru/"},
    {"type": "email", "value": "Hello@Mint-Studio.ru", "text": "hello@mint-studio.ru"},
    {"type": "telegram", "value": "https://t.me/mint_studio"},
    {"type": "whatsapp", "value": "https://wa.me/78620000001"},
]


def test_search_page_gives_ids_names_and_page_count():
    html = search_page(["1", "2"], {"1": "Мята", "2": "Лотос"}, pages=24, total=285)
    found = search.parse_search_page(html, 1)
    assert found.ids == ["1", "2"] and found.pages == 24 and found.total == 285
    assert found.firms["1"] == {"name": "Мята", "address": "улица Роз, 1", "rubrics": ["Салоны красоты"], "rating": 4.8}


def test_firm_page_gives_contacts_with_a_clean_https_site():
    card = search.parse_firm_page(firm_page("1", "Мята", CONTACTS_FULL), "1")
    assert card["phones"] == ["+78620000001"]
    assert card["email"] == "hello@mint-studio.ru"
    assert card["website"] == "https://www.mint-studio.ru/booking?a=1"
    assert card["telegram"] == "https://t.me/mint_studio" and card["whatsapp"] == "https://wa.me/78620000001"
    assert search.parse_firm_page(firm_page("1", "Мята", []), "1")["email"] == ""
    assert search.parse_firm_page(firm_page("1", "Мята", []), "other") is None


def test_page_without_data_is_treated_as_a_refusal():
    with pytest.raises(search.Blocked):
        search.parse_search_page("<html>Проверка, что вы не робот</html>", 1)
    with pytest.raises(search.Blocked):
        search.parse_firm_page("<html></html>", "1")


def test_email_from_site_prefers_mailto_and_reads_the_whole_page():
    assert search.email_from_site({"mailto": ["Sales@Mint.ru"], "full_text": "x@y.ru"}) == "sales@mint.ru"
    assert search.email_from_site({"mailto": ["bad"], "full_text": "в подвале: Info@Mint.ru"}) == "info@mint.ru"
    assert search.email_from_site({"excerpt": "a@b.ru"}) == "a@b.ru"


def test_only_numeric_firm_ids_are_followed():
    html = search_page(["1", "../admin", "2"], {"1": "Мята", "../admin": "x", "2": "Лотос"})
    assert search.parse_search_page(html, 1).ids == ["1", "2"]


def test_email_found_in_site_text_and_city_names():
    assert search.email_from_site_text("Пишите: Info@Salon.ru, тел. 123") == "info@salon.ru"
    assert search.email_from_site_text("logo@2x.png и ничего больше") == ""
    assert search.city_slug("Сочи") == "sochi" and search.city_slug("moscow") == "moscow"
    with pytest.raises(search.HTTPException):
        search.city_slug("Неизвестный город")
    assert search.search_url("sochi", "салон красоты", 3) == "https://2gis.ru/sochi/search/%D1%81%D0%B0%D0%BB%D0%BE%D0%BD%20%D0%BA%D1%80%D0%B0%D1%81%D0%BE%D1%82%D1%8B/page/3"


class FakeClient:
    """Serves prepared pages by URL. An exception value is raised, like a dropped connection."""
    routes: dict = {}
    asked: list = []

    def __init__(self, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def get(self, url):
        FakeClient.asked.append(url)
        answer = FakeClient.routes.get(url, (404, ""))
        if isinstance(answer, Exception):
            raise answer
        return type("R", (), {"status_code": answer[0], "text": answer[1]})()


@pytest.fixture
def env(tmp_path, monkeypatch):
    data = tmp_path / "mail"
    data.mkdir(mode=0o700)
    monkeypatch.setenv("SERVGO_MAIL_DATA_DIR", str(data))
    monkeypatch.setenv("SERVGO_SEARCH_PAUSE_SECONDS", "0")
    monkeypatch.setattr(search.httpx, "AsyncClient", FakeClient)
    FakeClient.routes, FakeClient.asked = {}, []

    prompts = []

    async def fake_hub(prompt):
        prompts.append(prompt)
        found = prompt.split("Найденная организация:")[-1]
        return {"fit": "Мята" in found or "Лотос" in found, "reason": "запись на услугу"}

    monkeypatch.setattr(search, "hub", fake_hub)
    monkeypatch.setattr(search, "research_public_site",
                        lambda url, *args: {"excerpt": "", "full_text": "Пишите на booking@lotos.ru", "mailto": []})
    FakeClient.prompts = prompts
    return FakeClient


def new_job(want=None):
    with owner_mail.db_open() as db:
        search.initialize(db)
        db.execute("INSERT INTO search_job (id,niche,city,want,status,created_at,updated_at) VALUES "
                   "('j1','салон','sochi',?,'running','t','t')", (want,))


def serve_two_firms(client):
    client.routes[search.search_url("sochi", "салон", 1)] = (200, search_page(
        ["1", "2", "3"], {"1": "Мята", "2": "Лотос", "3": "Магазин шин"}))
    client.routes[search.firm_url("sochi", "1")] = (200, firm_page("1", "Мята", CONTACTS_FULL))
    client.routes[search.firm_url("sochi", "2")] = (200, firm_page(
        "2", "Лотос", [{"type": "website", "url": "https://lotos.ru/"}]))
    client.routes[search.firm_url("sochi", "3")] = (200, firm_page(
        "3", "Магазин шин", [{"type": "phone", "value": "+78620000009"}], rubrics=("Шины",)))


def test_search_collects_cards_finds_email_on_site_and_marks_fit(env):
    serve_two_firms(env)
    new_job()
    asyncio.run(search.run_job("j1", "салон", "sochi", None))
    with owner_mail.db_open() as db:
        view = search._view(db, "j1")
    assert view["job"]["status"] == "done"
    by_name = {h["name"]: h for h in view["hits"]}
    assert by_name["Мята"]["email"] == "hello@mint-studio.ru" and by_name["Мята"]["email_source"] == "2ГИС"
    assert by_name["Лотос"]["email"] == "booking@lotos.ru" and by_name["Лотос"]["email_source"] == "сайт"
    assert by_name["Магазин шин"]["email"] == "" and by_name["Магазин шин"]["fit"] is None
    assert view["counts"] == {"found": 3, "with_email": 2, "fit": 2, "ready": 2}


def test_search_stops_when_enough_companies_with_email_are_found(env):
    serve_two_firms(env)
    new_job(want=1)
    asyncio.run(search.run_job("j1", "салон", "sochi", 1))
    with owner_mail.db_open() as db:
        view = search._view(db, "j1")
    assert view["job"]["status"] == "done" and len(view["hits"]) == 1
    assert search.firm_url("sochi", "2") not in env.asked


def test_refusal_stops_the_search_keeps_results_and_does_not_retry(env):
    serve_two_firms(env)
    env.routes[search.firm_url("sochi", "2")] = httpx.ReadError("connection reset")
    new_job()
    asyncio.run(search.run_job("j1", "салон", "sochi", None))
    with owner_mail.db_open() as db:
        view = search._view(db, "j1")
    assert view["job"]["status"] == "blocked" and "оборвал" in view["job"]["message"]
    assert [h["name"] for h in view["hits"]] == ["Мята"]
    assert env.asked.count(search.firm_url("sochi", "2")) == 1
    assert search.firm_url("sochi", "3") not in env.asked


def test_http_429_is_a_refusal_too(env):
    env.routes[search.search_url("sochi", "салон", 1)] = (429, "")
    new_job()
    asyncio.run(search.run_job("j1", "салон", "sochi", None))
    with owner_mail.db_open() as db:
        assert search._view(db, "j1")["job"]["status"] == "blocked"


def test_second_page_is_read_when_there_are_more_pages(env):
    env.routes[search.search_url("sochi", "салон", 1)] = (200, search_page(["1"], {"1": "Мята"}, pages=2, total=2))
    env.routes[search.search_url("sochi", "салон", 2)] = (200, search_page(["2"], {"2": "Лотос"}, current=2, pages=2, total=2))
    env.routes[search.firm_url("sochi", "1")] = (200, firm_page("1", "Мята", CONTACTS_FULL))
    env.routes[search.firm_url("sochi", "2")] = (200, firm_page("2", "Лотос", [{"type": "email", "value": "a@lotos.ru"}]))
    new_job()
    asyncio.run(search.run_job("j1", "салон", "sochi", None))
    with owner_mail.db_open() as db:
        view = search._view(db, "j1")
    assert view["job"]["status"] == "done" and view["job"]["pages_total"] == 2
    assert {h["name"] for h in view["hits"]} == {"Мята", "Лотос"}


def test_fit_companies_with_email_go_into_a_campaign_once(env):
    serve_two_firms(env)
    new_job()
    asyncio.run(search.run_job("j1", "салон", "sochi", None))
    with owner_mail.db_open() as db:
        init_campaigns(db)
    campaign_id = create_campaign(CampaignInput(name="Салоны Сочи"), None)["id"]
    first = search.to_campaign("j1", search.ToCampaign(campaign_id=campaign_id), None)
    assert first["selected"] == 2 and first["added"] == 2
    again = search.to_campaign("j1", search.ToCampaign(campaign_id=campaign_id), None)
    assert again["selected"] == 0
    with owner_mail.db_open() as db:
        rows = db.execute("SELECT email,company,website,notes,status FROM campaign_recipient ORDER BY email").fetchall()
    assert [r["email"] for r in rows] == ["booking@lotos.ru", "hello@mint-studio.ru"]
    mint = next(r for r in rows if r["company"] == "Мята")
    assert mint["website"] == "https://www.mint-studio.ru/booking?a=1"
    assert "2ГИС" in mint["notes"] and "Салоны красоты" in mint["notes"] and "+78620000001" in mint["notes"]


def test_a_search_that_died_with_the_service_is_shown_as_interrupted(env):
    new_job()
    with owner_mail.db_open() as db:
        view = search._view(db, "j1")
    assert view["job"]["status"] == "interrupted"


BRIEF = {"id": "11111111-2222-3333-4444-555555555555", "name": "Мята", "about": "Студия маникюра в Сочи",
         "geography": ["Сочи"], "ideal_customer": "Отели рядом", "not_our_customers": ["Оптовики"],
         "booked_services": [{"service": "Маникюр", "bookings": 12}], "profile_source": "company-profile.json"}


def test_pause_between_requests_is_five_seconds_by_default(env, monkeypatch):
    monkeypatch.delenv("SERVGO_SEARCH_PAUSE_SECONDS", raising=False)
    pauses = []

    async def sleep(seconds):
        pauses.append(seconds)

    monkeypatch.setattr(search.asyncio, "sleep", sleep)
    serve_two_firms(env)
    new_job()
    asyncio.run(search.run_job("j1", "салон", "sochi", None))
    assert pauses and set(pauses) == {5.0}


def test_found_companies_are_judged_against_the_chosen_company(env):
    serve_two_firms(env)
    new_job()
    asyncio.run(search.run_job("j1", "салон", "sochi", None, BRIEF))
    judged = [p for p in env.prompts if "Найденная организация" in p]
    assert len(judged) == 2  # avoid paying for LLM calls for leads without email
    assert all("Студия маникюра в Сочи" in p and "Отели рядом" in p and "Маникюр" in p for p in judged)
    assert all("profile_source" not in p for p in judged)


def test_without_a_company_the_search_works_for_servgo(env):
    serve_two_firms(env)
    new_job()
    asyncio.run(search.run_job("j1", "салон", "sochi", None))
    assert all("ServGo" in p for p in env.prompts if "Найденная организация" in p)


def studio(monkeypatch, answers):
    async def fake(path):
        return answers.get(path)
    monkeypatch.setattr(search, "studio_get", fake)


def test_companies_come_from_the_studio(env, monkeypatch):
    studio(monkeypatch, {"/studio/internal/companies": [{"id": BRIEF["id"], "name": "Мята", "slug": "mint"}]})
    assert asyncio.run(search.companies(None)) == [{"id": BRIEF["id"], "name": "Мята"}]
    studio(monkeypatch, {})
    assert asyncio.run(search.companies(None)) == []


def test_suggestions_are_built_from_the_company_brief(env, monkeypatch):
    studio(monkeypatch, {f"/studio/internal/companies/{BRIEF['id']}/brief": BRIEF})
    asked = []

    async def fake_hub(prompt):
        asked.append(prompt)
        return {"city": "Сочи", "queries": [{"query": "гостиница", "why": "гости хотят маникюр"},
                                           {"query": "x"}, "мусор", {"query": "фитнес-клуб"}]}

    monkeypatch.setattr(search, "hub", fake_hub)
    answer = asyncio.run(search.suggest(search.SuggestInput(company_id=BRIEF["id"]), None))
    assert answer["company"] == "Мята" and answer["city"] == "Сочи"
    assert [q["query"] for q in answer["queries"]] == ["гостиница", "фитнес-клуб"]
    assert "Студия маникюра в Сочи" in asked[0] and "Оптовики" in asked[0]


def test_a_company_the_studio_cannot_describe_stops_the_start(env, monkeypatch):
    studio(monkeypatch, {})
    with pytest.raises(search.HTTPException) as caught:
        asyncio.run(search.company_brief(BRIEF["id"]))
    assert caught.value.status_code == 502
    with pytest.raises(search.HTTPException) as bad:
        asyncio.run(search.company_brief("../../etc"))
    assert bad.value.status_code == 422


def job_for(company_id, brief):
    with owner_mail.db_open() as db:
        search.initialize(db)
        db.execute("INSERT INTO search_job (id,niche,city,want,company_id,company_name,company_brief,status,"
                   "created_at,updated_at) VALUES ('j1','салон','sochi',NULL,?,?,?,'running','t','t')",
                   (company_id, brief.get("name", ""), json.dumps(brief, ensure_ascii=False)))


def test_campaign_takes_the_company_and_its_letters_speak_for_it(env):
    serve_two_firms(env)
    job_for(BRIEF["id"], BRIEF)
    asyncio.run(search.run_job("j1", "салон", "sochi", None, BRIEF))
    with owner_mail.db_open() as db:
        init_campaigns(db)
    campaign_id = create_campaign(CampaignInput(name="Для Мяты"), None)["id"]
    assert search.to_campaign("j1", search.ToCampaign(campaign_id=campaign_id), None)["added"] == 2
    from web.api.routes import mail_campaign_research as research
    with owner_mail.db_open() as db:
        stored = db.execute("SELECT company_id,company_brief FROM campaign WHERE id=?", (campaign_id,)).fetchone()
    assert stored["company_id"] == BRIEF["id"]
    sender = research.sender_company(stored["company_brief"])
    assert sender["name"] == "Мята" and "id" not in sender and "profile_source" not in sender


def test_campaign_of_another_company_is_refused(env):
    serve_two_firms(env)
    job_for(BRIEF["id"], BRIEF)
    asyncio.run(search.run_job("j1", "салон", "sochi", None, BRIEF))
    with owner_mail.db_open() as db:
        init_campaigns(db)
    campaign_id = create_campaign(CampaignInput(name="ServGo"), None)["id"]
    with owner_mail.db_open() as db:
        db.execute("UPDATE campaign SET company_id='',company_brief=? WHERE id=?",
                   (json.dumps({"name": "ServGo"}), campaign_id))
    with pytest.raises(search.HTTPException) as caught:
        search.to_campaign("j1", search.ToCampaign(campaign_id=campaign_id), None)
    assert caught.value.status_code == 409 and "ServGo" in caught.value.detail


def test_campaign_with_servgo_addressees_is_not_turned_into_another_companys(env):
    from web.api.routes.mail_campaign_api import RecipientInput, RecipientList, add_recipients
    serve_two_firms(env)
    job_for(BRIEF["id"], BRIEF)
    asyncio.run(search.run_job("j1", "салон", "sochi", None, BRIEF))
    with owner_mail.db_open() as db:
        init_campaigns(db)
    campaign_id = create_campaign(CampaignInput(name="Старая"), None)["id"]
    add_recipients(campaign_id, RecipientList(recipients=[RecipientInput(email="old@servgo-client.ru")]), None)
    with pytest.raises(search.HTTPException) as caught:
        search.to_campaign("j1", search.ToCampaign(campaign_id=campaign_id), None)
    assert caught.value.status_code == 409


def test_campaign_drafts_without_a_company_stay_servgo():
    from web.api.routes import mail_campaign_research as research
    assert research.sender_company("")["name"] == "ServGo"
    assert research.sender_company("not json")["website"] == "https://servgo.ru"


def test_background_draft_is_written_on_behalf_of_the_campaigns_company(env, monkeypatch):
    from web.api.routes import mail_campaign_research as research
    from web.api.routes.mail_campaign_api import RecipientInput, RecipientList, add_recipients
    with owner_mail.db_open() as db:
        init_campaigns(db)
    campaign_id = create_campaign(CampaignInput(name="Для Мяты"), None)["id"]
    with owner_mail.db_open() as db:
        db.execute("UPDATE campaign SET company_id=?,company_brief=? WHERE id=?",
                   (BRIEF["id"], json.dumps(BRIEF, ensure_ascii=False), campaign_id))
    add_recipients(campaign_id, RecipientList(recipients=[RecipientInput(email="hotel@sea.ru", company="Отель Море")]), None)
    with owner_mail.db_open() as db:
        db.execute("UPDATE campaign_recipient SET status='research_queued'")
    prompts = []

    async def fake_hub(prompt):
        prompts.append(prompt)
        if "критик" in prompt.lower():
            return {"critical": False, "reason": ""}
        return {"subject": "Маникюр для гостей", "body": "Здравствуйте! Предлагаем вашим гостям маникюр рядом."}

    monkeypatch.setattr(research, "hub", fake_hub)
    monkeypatch.setattr(research, "research_public_site", lambda url: {"excerpt": "", "status": "Сайт не указан"})
    assert asyncio.run(research.prepare_one()) is True
    assert "Студия маникюра в Сочи" in prompts[0] and "servgo_offer" not in prompts[0]
    with owner_mail.db_open() as db:
        assert db.execute("SELECT status FROM campaign_recipient").fetchone()["status"] == "review"


def test_requested_count_means_suitable_email_leads_not_any_email(env):
    serve_two_firms(env)
    # The first company has a public email but is not a potential customer.
    env.routes[search.firm_url("sochi", "1")] = (
        200, firm_page("1", "Магазин шин", CONTACTS_FULL, rubrics=("Шины",)))
    new_job(want=1)
    asyncio.run(search.run_job("j1", "салон", "sochi", 1))
    with owner_mail.db_open() as db:
        view = search._view(db, "j1")
    assert view["job"]["status"] == "done"
    assert len(view["hits"]) == 2
    assert view["counts"]["ready"] == 1
    assert search.firm_url("sochi", "3") not in env.asked


def test_manual_review_and_selected_import_preserve_unselected_companies(env):
    serve_two_firms(env)
    new_job()
    asyncio.run(search.run_job("j1", "салон", "sochi", None))
    with owner_mail.db_open() as db:
        init_campaigns(db)
    campaign_id = create_campaign(CampaignInput(name="Выбранные"), None)["id"]
    review = search.review_hit("j1", "1", search.HitReview(fit=False), None)
    assert next(x for x in review["hits"] if x["firm_id"] == "1")["fit"] == 0
    result = search.to_campaign("j1", search.ToCampaign(campaign_id=campaign_id, firm_ids=["2"]), None)
    assert result["added"] == 1 and result["selected"] == 1
    with owner_mail.db_open() as db:
        entries = db.execute("SELECT email FROM campaign_recipient").fetchall()
        untouched = db.execute("SELECT imported FROM search_hit WHERE firm_id='1'").fetchone()
        imported = db.execute("SELECT imported FROM search_hit WHERE firm_id='2'").fetchone()
    assert [r["email"] for r in entries] == ["booking@lotos.ru"]
    assert untouched["imported"] == 0 and imported["imported"] == 1


def test_exa_provider_enriches_bounded_websites_without_real_network(env, monkeypatch):
    monkeypatch.setenv("EXA_API_KEY", "test-exa-not-real")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    class ExaResponse:
        def raise_for_status(self):
            pass
        def json(self):
            return {"results": [
                {"url": "https://lotos.ru", "title": "Лотос"},
                {"url": "https://lotos.ru/about", "title": "Лотос — о нас"},
                {"url": "https://mint-studio.ru", "title": "Мята"}]}

    class ExaClient:
        def __init__(self, **_):
            self.calls = []
        async def __aenter__(self):
            return self
        async def __aexit__(self, *_):
            return None
        async def post(self, url, *, headers, json):
            assert url == "https://api.exa.ai/search"
            assert headers["x-api-key"] == "test-exa-not-real"
            assert json["numResults"] <= 50
            return ExaResponse()

    monkeypatch.setattr(search.httpx, "AsyncClient", ExaClient)
    new_job()
    with owner_mail.db_open() as db:
        db.execute("UPDATE search_job SET provider='exa' WHERE id='j1'")
    asyncio.run(search.run_exa_job("j1", "салон", "Сочи", None))
    with owner_mail.db_open() as db:
        view = search._view(db, "j1")
    assert view["job"]["status"] == "done"
    assert len(view["hits"]) == 2
    assert all(r["source"] == "Exa" for r in view["hits"])
    assert view["counts"]["ready"] == 2


def test_jev_typed_lead_decisions_and_conservative_uncertainty(env, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "mock-openrouter-key")
    monkeypatch.setenv("SERVGO_MAIL_USE_JEV", "true")
    monkeypatch.delenv("SERVGO_MAIL_JEV_FALLBACK_TO_HUB", raising=False)
    ratings = [0.94, 0.51, 0.12]
    requests = []

    class Reply:
        def __init__(self, value):
            self.value = value
        def raise_for_status(self):
            return None
        def json(self):
            return {"answers": {"fit": {"type": "noul", "noul": self.value}}}

    class JevClient:
        def __init__(self, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *_):
            return None
        async def post(self, url, **kwargs):
            assert url == "https://openrouter.ai/api/alpha/decisions"
            assert kwargs["headers"]["Authorization"] == "Bearer mock-openrouter-key"
            assert kwargs["json"]["questions"]["fit"]["type"] == "noul"
            requests.append(kwargs["json"])
            return Reply(ratings.pop(0))

    monkeypatch.setattr(search.httpx, "AsyncClient", JevClient)
    candidate = {"name": "Отель", "rubrics": ["Гостиницы"], "address": "Сочи",
                 "rating": None, "website": "https://example.org"}
    outcomes = [asyncio.run(search.judge(candidate, BRIEF)) for _ in range(3)]
    assert [value for value, _ in outcomes] == [1, None, 0]
    assert len(requests) == 3
    assert all("candidate" in x["state"] and "our_company" in x["state"] for x in requests)
    assert not env.prompts, "Jev results must not trigger a generative per-lead judge"


def test_jev_never_runs_by_default_even_if_openrouter_is_configured(env, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "configured-for-other-service")
    monkeypatch.delenv("SERVGO_MAIL_USE_JEV", raising=False)
    monkeypatch.setattr(search.httpx, "AsyncClient", FakeClient)
    value, reason = asyncio.run(search.judge({
        "name": "Мята", "rubrics": ["Салоны красоты"], "address": "Сочи",
        "rating": 4.9, "website": "https://example.org"
    }, BRIEF))
    assert value == 1 and reason
    assert env.prompts and not FakeClient.asked


def test_unrecognised_2gis_payload_is_not_reported_as_empty_success():
    payload = page({"data": {"search": {"profile": {"x": {"data": {"pages": 1, "total": 5}}}}}})
    with pytest.raises(search.Blocked):
        search.parse_search_page(payload, 1)
    payload = page({"data": {"search": {
        "profile": {"x": {"data": {"pages": 1, "total": 5}}},
        "pagination": {"x": {"1": {"data": []}}}
    }}})
    with pytest.raises(search.Blocked):
        search.parse_search_page(payload, 1)


def test_2gis_first_page_404_does_not_look_like_success(env):
    new_job()
    asyncio.run(search.run_job("j1", "салон", "sochi", None))
    with owner_mail.db_open() as db:
        view = search._view(db, "j1")
    assert view["job"]["status"] == "blocked"
    assert "404" in view["job"]["message"]


def test_missing_email_is_kept_without_paying_for_ai(env):
    serve_two_firms(env)
    new_job()
    asyncio.run(search.run_job("j1", "салон", "sochi", None))
    with owner_mail.db_open() as db:
        view = search._view(db, "j1")
    no_email = next(x for x in view["hits"] if x["name"] == "Магазин шин")
    assert no_email["fit"] is None
    assert "Email не найден" in no_email["fit_reason"]
    assert len(env.prompts) == 2


@pytest.mark.parametrize("verdicts,expected_status,expected_calls", [
    ([{"critical": False}], "review", 2),
    ([{"critical": True, "reason": "Ошибка"}, {"critical": False}], "review", 4),
    ([{"critical": True, "reason": "Ошибка"}, {"critical": True, "reason": "Осталась ошибка"}], "draft_error", 4),
    ([{"critical": "false"}], "draft_error", 2),
    ([{"critical": True, "reason": ""}], "draft_error", 2),
    ([{"critical": True, "reason": "Ошибка"}, {}], "draft_error", 4),
])
def test_campaign_critic_rechecks_and_fails_closed(env, monkeypatch, verdicts, expected_status, expected_calls):
    from web.api.routes import mail_campaign_research as research
    from web.api.routes.mail_campaign_api import RecipientInput, RecipientList, add_recipients
    from web.api.routes.mail_campaign_review import prepare

    cid = create_campaign(CampaignInput(name="Тест критика"), None)["id"]
    add_recipients(cid, RecipientList(recipients=[RecipientInput(email="test@example.org")]), None)
    assert prepare(cid, None)["queued"] == 1
    draft = {"subject": "Тестовое предложение", "body": "Это тестовый текст для проверки черновика без отправки."}
    sequence = [draft, verdicts[0]]
    if len(verdicts) == 2:
        sequence += [dict(draft, subject="Исправленное предложение"), verdicts[1]]
    calls = []
    async def fake_hub(prompt):
        calls.append(prompt)
        return sequence[len(calls)-1]
    monkeypatch.setattr(research, "hub", fake_hub)
    monkeypatch.setattr(research, "research_public_site", lambda url: {})
    assert asyncio.run(research.prepare_one())
    with owner_mail.db_open() as db:
        row = db.execute("SELECT status,subject FROM campaign_recipient WHERE campaign_id=?", (cid,)).fetchone()
        assert row["status"] == expected_status
        if expected_status == "review" and expected_calls == 4:
            assert row["subject"] == "Исправленное предложение"
            assert "Исправленное предложение" in calls[-1]
    assert len(calls) == expected_calls



def test_suggestions_deduplicate_and_bound_model_output(env, monkeypatch):
    async def fake_hub(prompt):
        assert "Явные исключения обязательны" in prompt
        assert "не выдумывай" in prompt
        return {"city": "", "queries": [{"query": "  Фитнес   клуб  ", "why": "партнёр"},
                                        {"query": "фитнес клуб"}, {"query": "x"}] +
                                       [{"query": f"Ниша {i}"} for i in range(20)]}
    monkeypatch.setattr(search, "hub", fake_hub)
    result = asyncio.run(search.suggest(search.SuggestInput(), None))
    assert result["city"] == ""
    assert len(result["queries"]) == 12
    assert result["queries"][0]["query"] == "Фитнес клуб"
    assert sum(q["query"].casefold() == "фитнес клуб" for q in result["queries"]) == 1


@pytest.mark.parametrize("answer", [{"fit": True}, {"fit": True, "reason": " "}, [], {"fit": None, "reason": "Нет данных"}])
def test_qualification_requires_reason_and_preserves_uncertainty(env, monkeypatch, answer):
    monkeypatch.delenv("SERVGO_MAIL_USE_JEV", raising=False)
    async def fake_hub(prompt):
        assert "Отличай покупателя от поставщика и конкурента" in prompt
        assert "fit=null" in prompt
        return answer
    monkeypatch.setattr(search, "hub", fake_hub)
    card = {"name": "Тест", "rubrics": [], "address": "", "rating": None, "website": ""}
    fit, reason = asyncio.run(search.judge(card, search.SERVGO))
    assert fit is None and reason



def test_auto_plan_uses_profile_and_bounded_sources_without_start(env, monkeypatch):
    studio(monkeypatch, {f"/studio/internal/companies/{BRIEF['id']}/brief": BRIEF,
                         "/studio/internal/yandex-organizations/capabilities": {"enabled": True}})
    monkeypatch.setenv("EXA_API_KEY", "offline-test")
    prompts = []
    async def fake_hub(prompt):
        prompts.append(prompt)
        return {"city": "Сочи", "queries": [{"query": q, "why": "гости"} for q in
                                           ["отели", "фитнес клубы", "турфирмы", "офисы"]]}
    monkeypatch.setattr(search, "hub", fake_hub)
    plan = asyncio.run(search._auto_search_plan(search.AutoSearchPlanInput(company_id=BRIEF["id"], want=8)))
    assert plan["status"] == "ready" and plan["city_source"] == "profile"
    assert [s["provider"] for s in plan["steps"]] == ["yandex", "exa", "2gis"]
    assert [s["want"] for s in plan["steps"]] == [3, 3, 2]
    assert plan["starts_search"] is False and len(prompts) == 1 and not env.asked
    with owner_mail.db_open() as db:
        search.initialize(db)
        assert db.execute("SELECT count(*) FROM search_job").fetchone()[0] == 0


def test_auto_plan_does_not_invent_city_and_respects_overrides(env, monkeypatch):
    studio(monkeypatch, {"/studio/internal/yandex-organizations/capabilities": {"enabled": False}})
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    async def fake_hub(prompt):
        return {"city": "Лондон", "queries": [{"query": "салоны", "why": "запись"}]}
    monkeypatch.setattr(search, "hub", fake_hub)
    missing = asyncio.run(search._auto_search_plan(search.AutoSearchPlanInput()))
    assert missing["needs"] == ["city"] and missing["steps"] == []
    plan = asyncio.run(search._auto_search_plan(search.AutoSearchPlanInput(city="Сочи", niche="барбершопы", want=2)))
    assert plan["city_source"] == "user"
    assert plan["steps"] == [{"niche": "барбершопы", "city": "Сочи", "provider": "2gis", "want": 2, "why": "Уточнение пользователя"}]
    unavailable = asyncio.run(search._auto_search_plan(search.AutoSearchPlanInput(city="Сочи", provider="exa")))
    assert unavailable["status"] == "provider_unavailable" and unavailable["steps"] == []
    assert not env.asked


def test_central_plan_reads_only_exact_servgo_profile(env, monkeypatch):
    profile = {**BRIEF, "name": "ServGo"}
    studio(monkeypatch, {"/studio/internal/companies": [
        {"id": "22222222-3333-4444-5555-666666666666", "slug": "other", "name": "ServGo"},
        {"id": BRIEF["id"], "slug": "servgo", "name": "ServGo"}],
        f"/studio/internal/companies/{BRIEF['id']}/brief": profile})
    async def fake_hub(prompt):
        assert "Сочи" in prompt
        return {"city":"Сочи", "queries":[{"query":"салоны","why":"запись"}]}
    monkeypatch.setattr(search, "hub", fake_hub)
    plan = asyncio.run(search._auto_search_plan(search.AutoSearchPlanInput()))
    assert plan["status"] == "ready" and plan["city_source"] == "profile"
    assert asyncio.run(search.company_brief("")) == profile


def test_auto_plan_explicit_target_survives_unavailable_model(env, monkeypatch):
    studio(monkeypatch, {})
    async def offline(prompt):
        raise search.HTTPException(503, "unavailable")
    monkeypatch.setattr(search, "hub", offline)
    plan = asyncio.run(search._auto_search_plan(search.AutoSearchPlanInput(city="Сочи", niche="салоны")))
    assert plan["status"] == "ready"
    missing = asyncio.run(search._auto_search_plan(search.AutoSearchPlanInput(city="Сочи")))
    assert missing["status"] == "model_unavailable" and not missing["steps"]


def test_geo_match_is_not_substring():
    assert search._grounded_plan_city("Сочи", {"geography":["Сочи"]})
    assert not search._grounded_plan_city("Москва", {"geography":["кроме Москва"]})


def test_sender_with_wrong_profile_cannot_generate_draft(env, monkeypatch):
    from web.api.routes import mail_campaign_research as research
    from web.api.routes.mail_campaign_api import RecipientInput, RecipientList, add_recipients
    cid = create_campaign(CampaignInput(name="Проверка компании"), None)["id"]
    with owner_mail.db_open() as db:
        db.execute("UPDATE campaign SET company_id=?,company_brief=? WHERE id=?",
                   (BRIEF["id"], "{}", cid))
    add_recipients(cid, RecipientList(recipients=[RecipientInput(email="test@example.org")]), None)
    with owner_mail.db_open() as db:
        db.execute("UPDATE campaign_recipient SET status='research_queued'")
    def forbidden(*args):
        pytest.fail("Invalid sender profile must not trigger network or model requests")
    monkeypatch.setattr(research, "research_public_site", forbidden)
    monkeypatch.setattr(research, "hub", forbidden)
    assert asyncio.run(research.prepare_one())
    with owner_mail.db_open() as db:
        assert db.execute("SELECT status FROM campaign_recipient WHERE campaign_id=?", (cid,)).fetchone()["status"] == "draft_error"


def test_plan_queue_idempotency_scope_and_restart(env, monkeypatch):
    plan_id = "a" * 32
    data = search.AutoSearchPlanInput(city="Сочи", provider="exa", want=1)
    first = search.enqueue_plan(data, 7, plan_id)
    assert first["status"] == "queued" and first["starts_search"] is False
    assert search.enqueue_plan(data, 7, plan_id) == first
    with pytest.raises(search.HTTPException) as exc:
        search.get_plan(plan_id, 8)
    assert exc.value.status_code == 404
    with pytest.raises(search.HTTPException) as exc:
        search.enqueue_plan(search.AutoSearchPlanInput(city="Москва"), 7, plan_id)
    assert exc.value.status_code == 409
    with owner_mail.db_open() as db:
        db.execute("UPDATE search_plan SET status='running' WHERE id=?", (plan_id,))
    search.recover_plan_jobs()
    assert search.get_plan(plan_id, 7)["status"] == "queued"

    async def allowed(uid):
        return uid == 7

    monkeypatch.setattr(search, "_plan_owner_allowed", allowed)
    async def unavailable(*args, **kwargs):
        raise search.PlanDeferred(search.time.time() + 300, "model_unavailable")
    monkeypatch.setattr(search, "_auto_search_plan", unavailable)
    assert asyncio.run(search.run_plan_one())
    waiting = search.get_plan(plan_id, 7)
    assert waiting["status"] == "waiting_model" and waiting["next_attempt"] > search.time.time()
    assert not asyncio.run(search.run_plan_one())
    search.recover_plan_jobs()
    assert search.get_plan(plan_id, 7)["status"] == "waiting_model"
    with owner_mail.db_open() as db:
        db.execute("UPDATE search_plan SET next_attempt=0 WHERE id=?", (plan_id,))
    async def ready(*args, **kwargs):
        return {"status": "ready", "starts_search": False, "steps": [], "want": 1}
    monkeypatch.setattr(search, "_auto_search_plan", ready)
    assert asyncio.run(search.run_plan_one())
    assert search.get_plan(plan_id, 7)["status"] == "ready"
    with owner_mail.db_open() as db:
        assert db.execute("SELECT COUNT(*) FROM search_job").fetchone()[0] == 0


def test_plan_model_retry_schedule_and_delayed_fallback(env, monkeypatch):
    instant = [1000.0]
    calls = []
    async def chain():
        return ["primary", "reserve"]
    async def model(prompt, name):
        calls.append(name)
        if name == "primary":
            raise httpx.ReadTimeout("offline")
        return {"ok": True}
    monkeypatch.setattr(search.mail_models, "team_models", chain)
    monkeypatch.setattr(search.mail_models, "call_mail_model", model)

    def deferred_at(value):
        instant[0] = value
        with pytest.raises(search.PlanDeferred) as exc:
            asyncio.run(search._plan_generate("test", clock=lambda: instant[0]))
        return exc.value.retry_at

    assert deferred_at(1000) == 1300
    assert deferred_at(1001) == 1300 and calls == ["primary"]
    assert deferred_at(1300) == 1600
    assert deferred_at(4600) == 5500
    assert deferred_at(87399) == 87400
    instant[0] = 87400
    assert asyncio.run(search._plan_generate("test", clock=lambda: instant[0])) == {"ok": True}
    assert calls[-2:] == ["primary", "reserve"]


def test_model_response_error_never_unlocks_fallback(env, monkeypatch):
    calls = []
    async def chain():
        return ["primary", "reserve"]
    async def malformed(prompt, name):
        calls.append(name)
        raise ValueError("invalid JSON")
    monkeypatch.setattr(search.mail_models, "team_models", chain)
    monkeypatch.setattr(search.mail_models, "call_mail_model", malformed)
    for now in (1000.0, 100000.0):
        with pytest.raises(search.PlanDeferred) as exc:
            asyncio.run(search._plan_generate("test", clock=lambda: now))
        assert exc.value.reason == "model_response_invalid"
    assert calls == ["primary", "primary"]


def test_pending_plan_aliases_and_studio_scope(env):
    data = search.AutoSearchPlanInput(city="Сочи", want=1)
    first = search.enqueue_plan(data, 7, "a"*32)
    alias = search.enqueue_plan(data, 7, "b"*32)
    assert first["plan_id"] == alias["plan_id"] == "a"*32
    assert alias["request_id"] == "b"*32
    assert search.get_plan("b"*32, 7)["plan_id"] == "a"*32
    assert search.enqueue_plan(data, 7, "b"*32) == alias
    with pytest.raises(search.HTTPException):
        search.enqueue_plan(data, 8, "b"*32)
    with pytest.raises(search.HTTPException):
        search.get_plan("b"*32, 8)
    with owner_mail.db_open() as db:
        assert db.execute("SELECT COUNT(*) FROM search_plan").fetchone()[0] == 1
        db.execute("UPDATE search_plan SET status='ready' WHERE id=?", ("a"*32,))
        db.execute("INSERT INTO search_job (id,niche,city,want,status,created_at,updated_at) VALUES "
                   "(?,'салон','Сочи',1,'done','t','t')", ("a"*32,))
    assert search.get_plan("b"*32, 7, studio=True)["search_job_id"] == "a"*32
    other = search.enqueue_plan(search.AutoSearchPlanInput(company_id=BRIEF["id"]), 7, "c"*32)
    assert other["plan_id"] == "c"*32
    with pytest.raises(search.HTTPException) as exc:
        search.get_plan("c"*32, 7, studio=True)
    assert exc.value.status_code == 404


def test_saved_plan_launch_requires_owner_ready_and_exact_first_step(env):
    plan_id = "a"*32
    search.enqueue_plan(search.AutoSearchPlanInput(city="Сочи", want=1), 7, plan_id)
    search.enqueue_plan(search.AutoSearchPlanInput(city="Сочи", want=1), 7, "b"*32)
    step = {"niche":"салоны","city":"Сочи","want":1,"provider":"exa"}
    launch = search.StudioSearchInput(**step, request_id=plan_id)
    with pytest.raises(search.HTTPException) as exc:
        search._check_plan_launch(launch, 7)
    assert exc.value.status_code == 409
    with owner_mail.db_open() as db:
        db.execute("UPDATE search_plan SET status='ready',result=? WHERE id=?",
                   (json.dumps({"steps":[step]}),plan_id))
    search._check_plan_launch(launch, 7)
    for candidate, uid, status in (
        (launch, 8, 403),
        (launch.model_copy(update={"want":2}), 7, 409),
        (launch.model_copy(update={"request_id":"b"*32}), 7, 409),
    ):
        with pytest.raises(search.HTTPException) as exc:
            search._check_plan_launch(candidate, uid)
        assert exc.value.status_code == status
    search._check_plan_launch(launch.model_copy(update={"request_id":"c"*32}), 7)


def test_plan_model_trace_reports_actual_chain_without_response_data(env, monkeypatch):
    async def chain():
        return ["grok-4.7", "deepseek-v4.1-flash"]
    async def failed(prompt, model):
        assert model == "grok-4.7"
        raise httpx.ReadTimeout("PRIVATE PROVIDER DETAIL")
    monkeypatch.setattr(search.mail_models, "team_models", chain)
    monkeypatch.setattr(search.mail_models, "call_mail_model", failed)
    trace = {}
    with pytest.raises(search.PlanDeferred):
        asyncio.run(search._plan_generate("PRIVATE PROMPT", clock=lambda: 1000.0, trace=trace))
    assert trace == {"chain":["grok-4.7","deepseek-v4.1-flash"],"source":"studio_router",
                     "model":"grok-4.7","outcome":"timeout","elapsed_seconds":0,"stage":"model_request"}
    assert "PRIVATE" not in json.dumps(trace)
    trace = {}
    with pytest.raises(search.PlanDeferred):
        asyncio.run(search._plan_generate("test", clock=lambda: 1001.0, trace=trace))
    assert trace["model"] == "grok-4.7" and trace["outcome"] == "waiting_next_probe"


@pytest.mark.parametrize("stage", ["owner_authorization_api", "company_profile", "model_configuration"])
def test_plan_dependency_trace_identifies_stage_without_private_details(env, monkeypatch, stage):
    plan_id = "d" * 32
    search.enqueue_plan(search.AutoSearchPlanInput(city="Сочи", provider="exa", want=1), 7, plan_id)

    async def allowed(uid):
        if stage == "owner_authorization_api":
            raise httpx.ConnectError("PRIVATE CONNECTION")
        return uid == 7

    async def profile(company_id):
        if stage == "company_profile":
            raise ValueError("PRIVATE PROFILE")
        return {"name": "ServGo"}

    async def chain():
        raise ConnectionError("PRIVATE CONFIGURATION")

    async def forbidden(*args, **kwargs):
        pytest.fail("No model request after dependency failure")

    monkeypatch.setattr(search, "_plan_owner_allowed", allowed)
    monkeypatch.setattr(search, "company_brief", profile)
    monkeypatch.setattr(search.mail_models, "team_models", chain)
    monkeypatch.setattr(search.mail_models, "call_mail_model", forbidden)
    assert asyncio.run(search.run_plan_one())
    plan = search.get_plan(plan_id, 7)
    assert plan["status"] == "waiting_model"
    assert plan["reason"] == "planning_dependency_error"
    assert plan["model_trace"]["stage"] == stage
    assert plan["model_trace"]["dependency_error"] == {
        "owner_authorization_api": "connection_error",
        "company_profile": "invalid_data",
        "model_configuration": "connection_error",
    }[stage]
    assert "PRIVATE" not in json.dumps(plan["model_trace"])
    assert plan["next_attempt"] > search.time.time()
    with owner_mail.db_open() as db:
        assert db.execute("SELECT COUNT(*) FROM search_job").fetchone()[0] == 0


@pytest.mark.parametrize("status,payload,expected", [
    (200, {"allowed": True}, True),
    (200, {"allowed": False}, False),
    (200, {"allowed": "true"}, ValueError),
    (200, {}, ValueError),
    (403, {"allowed": True}, httpx.HTTPStatusError),
    (503, {}, httpx.HTTPStatusError),
    (302, {}, httpx.HTTPStatusError),
])
def test_worker_owner_check_uses_only_authenticated_loopback(monkeypatch, status, payload, expected):
    key = "test-key-" + "x" * 32
    monkeypatch.setenv("STUDIO_INTERNAL_KEY", key)
    real_client = httpx.AsyncClient
    calls = []

    def respond(request):
        calls.append(request)
        assert request.url.scheme == "http" and request.url.host == "127.0.0.1"
        assert request.url.port == 8000
        assert request.url.path == "/owner-mail/internal/studio/status"
        assert request.url.params["user_id"] == "7"
        assert request.headers["X-Studio-Key"] == key
        return httpx.Response(status, json=payload, headers={"Location": "https://example.org/"})

    def client(**kwargs):
        assert kwargs["trust_env"] is False and kwargs["follow_redirects"] is False
        return real_client(transport=httpx.MockTransport(respond), **kwargs)

    monkeypatch.setattr(search.httpx, "AsyncClient", client)
    if isinstance(expected, bool):
        assert asyncio.run(search._plan_owner_allowed(7)) is expected
    else:
        with pytest.raises(expected):
            asyncio.run(search._plan_owner_allowed(7))
    assert len(calls) == 1


def test_worker_owner_revocation_never_runs_model(env, monkeypatch):
    plan_id = "e" * 32
    search.enqueue_plan(search.AutoSearchPlanInput(city="Сочи"), 7, plan_id)

    async def denied(uid):
        assert uid == 7
        return False

    async def forbidden(*args, **kwargs):
        pytest.fail("Revoked owner must not execute a plan")

    monkeypatch.setattr(search, "_plan_owner_allowed", denied)
    monkeypatch.setattr(search, "_auto_search_plan", forbidden)
    assert asyncio.run(search.run_plan_one())
    assert search.get_plan(plan_id, 7)["status"] == "access_revoked"


def test_worker_missing_internal_key_fails_closed(env, monkeypatch):
    monkeypatch.delenv("STUDIO_INTERNAL_KEY", raising=False)

    def forbidden(*args, **kwargs):
        pytest.fail("No network request without the configured key")

    monkeypatch.setattr(search.httpx, "AsyncClient", forbidden)
    with pytest.raises(search.HTTPException) as exc:
        asyncio.run(search._plan_owner_allowed(7))
    assert exc.value.status_code == 503


@pytest.mark.parametrize("local_failure", [True, False])
def test_worker_owner_configuration_error_is_distinct_from_api_503(env, monkeypatch, local_failure):
    plan_id = "f" * 32
    search.enqueue_plan(search.AutoSearchPlanInput(city="Сочи"), 7, plan_id)

    async def unavailable(uid):
        if local_failure:
            raise search.HTTPException(503, "PRIVATE WORKER CONFIG")
        request = httpx.Request("GET", "http://127.0.0.1:8000/owner-mail/internal/studio/status")
        response = httpx.Response(503, request=request)
        response.raise_for_status()

    async def forbidden(*args, **kwargs):
        pytest.fail("No planning until owner authorization is verified")

    monkeypatch.setattr(search, "_plan_owner_allowed", unavailable)
    monkeypatch.setattr(search, "_auto_search_plan", forbidden)
    assert asyncio.run(search.run_plan_one())
    plan = search.get_plan(plan_id, 7)
    assert plan["status"] == "waiting_model"
    assert plan["model_trace"]["dependency_error"] == ("worker_key_unconfigured" if local_failure else "http_503")
    assert "PRIVATE" not in json.dumps(plan["model_trace"])
    assert plan["next_attempt"] > search.time.time()


def test_provider_blocked_plan_reuses_saved_targeting_on_exact_retry(env, monkeypatch):
    identifier = "3" * 32
    data = search.AutoSearchPlanInput(city="Сочи", provider="exa", want=1)
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    calls = []
    flags = {"2gis": True, "exa": False, "yandex": True}

    async def allowed(uid):
        return uid == 7

    async def capabilities(uid):
        assert uid == 7
        return dict(flags)

    async def profile(company_id):
        return {"name": "ServGo"}

    async def generate(prompt, **kwargs):
        calls.append(prompt)
        kwargs["trace"].update(model="deepseek-test", outcome="valid_json")
        return {"city": "", "queries": [{"query": "салоны красоты", "why": "онлайн-запись"}]}

    monkeypatch.setattr(search, "_plan_owner_allowed", allowed)
    monkeypatch.setattr(search, "_plan_provider_capabilities", capabilities)
    monkeypatch.setattr(search, "company_brief", profile)
    monkeypatch.setattr(search, "_plan_generate", generate)

    search.enqueue_plan(data, 7, identifier)
    assert asyncio.run(search.run_plan_one())
    saved = search.get_plan(identifier, 7)
    assert saved["status"] == "provider_unavailable"
    assert saved["queries"] and len(calls) == 1
    # Reading is side-effect free. Another user cannot retry the owner\'s plan.
    assert search.get_plan(identifier, 7) == saved
    with pytest.raises(search.HTTPException):
        search.enqueue_plan(data, 8, identifier)
    assert search.get_plan(identifier, 7)["status"] == "provider_unavailable"

    flags["exa"] = True
    assert search.enqueue_plan(data, 7, identifier)["status"] == "queued"

    async def temporarily_unavailable(uid):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(search, "_plan_owner_allowed", temporarily_unavailable)
    assert asyncio.run(search.run_plan_one())
    waiting = search.get_plan(identifier, 7)
    assert waiting["status"] == "waiting_model" and waiting["queries"] == saved["queries"]
    assert len(calls) == 1
    with owner_mail.db_open() as db:
        db.execute("UPDATE search_plan SET next_attempt=0 WHERE id=?", (identifier,))
    monkeypatch.setattr(search, "_plan_owner_allowed", allowed)
    assert asyncio.run(search.run_plan_one())
    ready = search.get_plan(identifier, 7)
    assert ready["status"] == "ready" and ready["plan_id"] == identifier
    assert ready["queries"] == saved["queries"]
    assert ready["model_trace"]["model"] == "deepseek-test"
    assert ready["steps"] == [{"niche": "салоны красоты", "city": "Сочи", "provider": "exa",
                               "want": 1, "why": "онлайн-запись"}]
    assert len(calls) == 1
    assert search.enqueue_plan(data, 7, identifier)["status"] == "ready"
    with owner_mail.db_open() as db:
        assert db.execute("SELECT COUNT(*) FROM search_plan").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM search_job").fetchone()[0] == 0


@pytest.mark.parametrize("payload,status,ok", [
    ({"exa": True, "2gis": True, "yandex": False}, 200, True),
    ({"exa": "true", "2gis": True, "yandex": False}, 200, False),
    ({"exa": True}, 200, False),
    ({}, 403, False),
    ({}, 503, False),
    ({}, 302, False),
])
def test_worker_provider_capabilities_are_strict_authenticated_api_flags(monkeypatch, payload, status, ok):
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    key = "test-key-" + "x" * 32
    monkeypatch.setenv("STUDIO_INTERNAL_KEY", key)
    real = httpx.AsyncClient

    def respond(request):
        assert request.url.host == "127.0.0.1" and request.url.port == 8000
        assert request.url.path == "/owner-mail/api/company-search/internal/studio/providers"
        assert request.url.params["user_id"] == "7"
        assert request.headers["X-Studio-Key"] == key
        return httpx.Response(status, json=payload)

    def client(**kwargs):
        assert kwargs["trust_env"] is False and kwargs["follow_redirects"] is False
        return real(transport=httpx.MockTransport(respond), **kwargs)

    monkeypatch.setattr(search.httpx, "AsyncClient", client)
    if ok:
        assert asyncio.run(search._plan_provider_capabilities(7)) == payload
    else:
        with pytest.raises((ValueError, httpx.HTTPStatusError)):
            asyncio.run(search._plan_provider_capabilities(7))


def test_provider_route_revalidates_owner_and_only_returns_flags(env, monkeypatch):
    from types import SimpleNamespace
    key = "test-key-" + "x" * 32
    monkeypatch.setenv("STUDIO_INTERNAL_KEY", key)
    monkeypatch.setenv("EXA_API_KEY", "synthetic-exa-key")
    studio(monkeypatch, {"/studio/internal/yandex-organizations/capabilities": {"enabled": False}})
    monkeypatch.setattr(search, "owner", lambda user: user.id == 7)

    class DB:
        async def get(self, model, uid):
            return SimpleNamespace(id=uid)

    for uid, supplied in ((7, ""), (8, key), (0, key)):
        with pytest.raises(search.HTTPException) as exc:
            asyncio.run(search.studio_search_providers(uid, supplied, DB()))
        assert exc.value.status_code == 403
    result = asyncio.run(search.studio_search_providers(7, key, DB()))
    assert result["exa"] is True and result["yandex"] is False
    assert all(type(value) is bool for value in result.values())


def accumulated_job(steps, want=3, job_id="a"*32):
    with owner_mail.db_open() as db:
        search.initialize(db)
        init_campaigns(db)
        db.execute("INSERT INTO search_job (id,niche,city,want,provider,status,created_at,updated_at) "
                   "VALUES (?,?,?,?, 'multi','running','t','t')",
                   (job_id, steps[0]["niche"], steps[0]["city"], want))
        db.execute("INSERT INTO search_accumulation (job_id,user_id,steps) VALUES (?,?,?)",
                   (job_id, 7, json.dumps(steps)))
    return job_id


def step(niche, provider):
    return {"niche": niche, "city": "Сочи", "provider": provider}


def test_accumulation_uses_real_engines_fills_remaining_target_and_stops(env, monkeypatch):
    monkeypatch.setenv("EXA_API_KEY", "synthetic-exa")
    monkeypatch.setenv("SERVGO_EXA_MAX_RESULTS", "50")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    requests = []
    calls = []

    class ExaResponse:
        def raise_for_status(self):
            pass

        def json(self):
            return {"results": [
                {"url": "https://mint-studio.ru/about", "title": "Мята"},
                {"url": "https://second.example", "title": "Лотос"},
                {"url": "https://third.example", "title": "Лотос"},
                {"url": "https://fourth.example", "title": "Мята"},
            ]}

    class Client(FakeClient):
        async def post(self, url, *, headers, json):
            assert url == "https://api.exa.ai/search"
            requests.append(json)
            return ExaResponse()

    monkeypatch.setattr(search.httpx, "AsyncClient", Client)

    async def studio_get(path):
        calls.append(path)
        if path.endswith("/capabilities"):
            return {"enabled": True}
        assert "skip=0" in path
        return {"organizations": [{"id": "1", "name": "Мята", "website": "https://www.mint-studio.ru/"}]}

    monkeypatch.setattr(search, "studio_get", studio_get)
    emails = {"www.mint-studio.ru": "one@mint-studio.ru", "mint-studio.ru": "one@mint-studio.ru",
              "second.example": "two@second.example", "third.example": "three@third.example",
              "fourth.example": "four@fourth.example"}
    researched = []
    def research_site(url, *args):
        host = search.urlsplit(url).hostname
        researched.append(host)
        return {"mailto": [emails[host]], "excerpt": ""}
    monkeypatch.setattr(search, "research_public_site", research_site)
    identifier = accumulated_job([step("салоны", "yandex"), step("студии", "exa"), step("отели", "2gis")])
    asyncio.run(search.run_accumulated_job(identifier, "салоны", "Сочи", 3, dict(search.SERVGO)))
    with owner_mail.db_open() as db:
        view = search._view(db, identifier)
        assert view["job"]["status"] == "done"
        assert view["counts"]["ready"] == 3
        assert {h["email"] for h in view["hits"]} == {"one@mint-studio.ru", "two@second.example", "three@third.example"}
        assert view["job"]["accumulation"]["stages_completed"] == 2
        assert view["job"]["accumulation"]["outcomes"] == [
            {"provider": "yandex", "status": "done", "ready_total": 1},
            {"provider": "exa", "status": "done", "ready_total": 3},
        ]
        pages = [r[0] for r in db.execute("SELECT page FROM search_page_cache ORDER BY page")]
        assert pages == [1000, 2000]
        rows, _ = search._studio_import_snapshot(db, identifier, "Тест кампании", "Только черновики")
        assert len(rows) == 3
    assert len(requests) == 1 and requests[0]["numResults"] == 10
    assert "mint-studio.ru" not in researched and researched.count("www.mint-studio.ru") == 1
    assert not env.asked
    assert search._studio_search_progress(identifier)["job"]["ready"] == 3


def test_accumulation_blocked_source_is_not_retried_and_shortfall_is_explicit(env, monkeypatch):
    identifier = accumulated_job([step("салоны", "2gis"), step("студии", "2gis"), step("салоны", "exa")])
    env.routes[search.search_url("sochi", "салоны", 1)] = (429, "")
    calls = []

    async def exa(job_id, niche, city, want, brief, *, stage):
        calls.append(niche)
        stage.finish("done")

    monkeypatch.setattr(search, "run_exa_job", exa)
    asyncio.run(search.run_accumulated_job(identifier, "салоны", "Сочи", 3, dict(search.SERVGO)))
    with owner_mail.db_open() as db:
        view = search._view(db, identifier)
    assert view["job"]["status"] == "done"
    assert "0 из 3" in view["job"]["message"]
    assert [x["status"] for x in view["job"]["accumulation"]["outcomes"]] == ["blocked", "skipped", "done"]
    assert len(env.asked) == 1 and calls == ["салоны"]


def test_accumulation_resume_uses_cached_stage_and_keeps_previous_results(env, monkeypatch):
    identifier = accumulated_job([step("салоны", "2gis"), step("студии", "exa")], want=2)
    env.routes[search.search_url("sochi", "салоны", 1)] = (200, search_page(["1"], {"1": "Мята"}))
    env.routes[search.firm_url("sochi", "1")] = (200, firm_page("1", "Мята", CONTACTS_FULL))
    seen = []

    async def interrupted(job_id, niche, city, want, brief, *, stage):
        seen.append(stage.index)
        assert search._save_page(job_id, stage.page(0), [{"saved": True}])
        stage.finish("interrupted")

    monkeypatch.setattr(search, "run_exa_job", interrupted)
    asyncio.run(search.run_accumulated_job(identifier, "салоны", "Сочи", 2, dict(search.SERVGO)))
    with owner_mail.db_open() as db:
        view = search._view(db, identifier)
        assert view["job"]["status"] == "interrupted" and view["counts"]["ready"] == 1
        _, snapshot = search._resume_snapshot(db, identifier, studio=True)
    assert snapshot["accumulation"]["stages_completed"] == 1

    async def resume_stage(job_id, niche, city, want, brief, *, stage):
        seen.append(stage.index)
        assert search._saved_page(job_id, stage.page(0)) == [{"saved": True}]
        stage.finish("done")

    monkeypatch.setattr(search, "run_exa_job", resume_stage)

    async def resume():
        receipt = search.StudioResumeInput(request_id="b"*32, revision=snapshot["revision"])
        assert (await search._resume_search(identifier, data=receipt))["resumed"]
        task = search.RUNNING[identifier]
        assert (await search._resume_search(identifier, data=receipt))["resumed"]
        await task

    asyncio.run(resume())
    assert seen == [1, 1]
    assert env.asked.count(search.firm_url("sochi", "1")) == 1
    with owner_mail.db_open() as db:
        view = search._view(db, identifier)
        assert view["counts"]["ready"] == 1 and view["job"]["status"] == "done"
        assert view["job"]["accumulation"]["stages_completed"] == 2


def test_accumulation_plan_is_bounded_and_only_exact_owner_can_launch(env, monkeypatch):
    async def profile(_):
        return {"name": "ServGo"}

    async def caps():
        return {"exa": True, "2gis": True, "yandex": True}

    async def suggest(*args, **kwargs):
        return {"city": "", "queries": [{"query": x, "why": ""} for x in ("салоны", "студии", "отели")]}

    monkeypatch.setattr(search, "company_brief", profile)
    monkeypatch.setattr(search, "_suggest_for_brief", suggest)
    request = search.AutoSearchPlanInput(city="Сочи", want=25)
    plan = asyncio.run(search._auto_search_plan(request, capability_reader=caps))
    assert len(plan["accumulation"]["steps"]) == 6 and plan["accumulation"]["target"] == 25
    assert len({(x["niche"], x["provider"]) for x in plan["accumulation"]["steps"]}) == 6
    restricted = asyncio.run(search._auto_search_plan(request.model_copy(update={"provider": "exa"}),
                                                        capability_reader=caps))
    assert {x["provider"] for x in restricted["accumulation"]["steps"]} == {"exa"}
    identifier = "a"*32
    search.enqueue_plan(request, 7, identifier)
    with owner_mail.db_open() as db:
        db.execute("UPDATE search_plan SET status='ready',result=? WHERE id=?", (json.dumps(plan), identifier))
    launch = search.StudioSearchInput(**{k: plan["steps"][0][k] for k in ("niche", "city", "provider")},
                                       want=25, accumulate=True, request_id=identifier)
    schedule = search._check_plan_launch(launch, 7)
    assert schedule == plan["accumulation"]["steps"]
    for value, user in ((launch, 8), (launch.model_copy(update={"want": 24}), 7),
                        (launch.model_copy(update={"request_id": "c"*32}), 7),
                        (launch.model_copy(update={"provider": "exa"}), 7)):
        with pytest.raises(search.HTTPException):
            search._check_plan_launch(value, user)

    calls = []

    async def engine(*args):
        calls.append(args[0])
        search._finish(args[0], "done")

    monkeypatch.setattr(search, "run_accumulated_job", engine)

    async def launch_twice():
        first = await search._start_accumulated_search(launch, 7, schedule)
        task = search.RUNNING[identifier]
        assert await search._start_accumulated_search(launch, 7, schedule) == first
        await task
        search.RUNNING.pop(identifier, None)

    asyncio.run(launch_twice())
    assert calls == [identifier]
    with owner_mail.db_open() as db:
        assert db.execute("SELECT count(*) FROM search_job").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM search_accumulation").fetchone()[0] == 1


def test_accumulation_duplicate_contact_upgrade_and_exclusions(env):
    identifier = accumulated_job([step("салоны", "exa")], want=2)
    stage = search.SearchStage(0)
    with owner_mail.db_open() as db:
        db.execute("INSERT INTO search_hit(job_id,firm_id,name,website) VALUES (?,?,?,?)",
                   (identifier, "old", "Мята", "https://www.mint-studio.ru/about"))
        db.execute("INSERT INTO campaign_exclusions(email,reason,created_at) VALUES (?,?,?)",
                   ("excluded@example.org", "test", "t"))
        assert not search._stage_accept(db, identifier, "excluded", {"email": "excluded@example.org"}, 1, 2, stage)
        improved = {"email": "new@mint-studio.ru", "website": "https://mint-studio.ru"}
        assert search._stage_accept(db, identifier, "new", improved, 1, 2, stage)
        assert not db.execute("SELECT 1 FROM search_hit WHERE firm_id='old'").fetchone()
        db.execute("INSERT INTO search_hit(job_id,firm_id,name,email,website,fit) VALUES (?,?,?,?,?,1)",
                   (identifier, "new", "Мята", improved["email"], improved["website"]))
        assert not search._stage_accept(db, identifier, "duplicate",
                                        {"email": "NEW@mint-studio.ru", "website": "https://other.example"}, 1, 2, stage)


def test_accumulation_preserves_rejected_and_ambiguous_identity(env):
    identifier = accumulated_job([step("салоны", "exa")], want=4)
    stage = search.SearchStage(0)
    with owner_mail.db_open() as db:
        db.execute("INSERT INTO search_hit(job_id,firm_id,name,website,email,fit) VALUES (?,?,?,?,?,?)",
                   (identifier, "rejected", "Не подходит", "https://rejected.example", "old@rejected.example", 0))
        assert not search._stage_accept(db, identifier, "new",
                {"email": "new@rejected.example", "website": "https://rejected.example"}, 1, 4, stage)
        assert search._stage_known(db, identifier, "https://www.rejected.example")
        db.executemany("INSERT INTO search_hit(job_id,firm_id,name,website,email) VALUES (?,?,?,?,?)", [
            (identifier, "a", "A", "https://a.example", ""),
            (identifier, "b", "B", "", "other@b.example"),
        ])
        assert not search._stage_accept(db, identifier, "bridge",
                {"email": "other@b.example", "website": "https://a.example"}, 1, 4, stage)
        assert db.execute("SELECT count(*) FROM search_hit WHERE job_id=?", (identifier,)).fetchone()[0] == 3


def test_accumulation_manual_review_and_import_cannot_exceed_target(env):
    identifier = accumulated_job([step("салоны", "exa")], want=2)
    with owner_mail.db_open() as db:
        db.executemany("INSERT INTO search_hit(job_id,firm_id,name,email,fit) VALUES (?,?,?,?,?)", [
            (identifier, "a", "A", "a@example.org", 1),
            (identifier, "b", "B", "b@example.org", 1),
            (identifier, "c", "C", "c@example.org", None),
        ])
    campaign_id = create_campaign(CampaignInput(name="Тест"), None)["id"]
    with pytest.raises(search.HTTPException) as error:
        search.review_hit(identifier, "c", search.HitReview(fit=True), None)
    assert error.value.status_code == 409
    with pytest.raises(search.HTTPException) as error:
        search.to_campaign(identifier, search.ToCampaign(campaign_id=campaign_id, only_fit=False), None)
    assert error.value.status_code == 409
    search.review_hit(identifier, "a", search.HitReview(fit=False), None)
    search.review_hit(identifier, "c", search.HitReview(fit=True), None)
    search._finish(identifier, "done")
    result = search.to_campaign(identifier, search.ToCampaign(campaign_id=campaign_id, only_fit=False), None)
    assert result["added"] == 2
    with owner_mail.db_open() as db:
        assert {r[0] for r in db.execute("SELECT email FROM campaign_recipient WHERE campaign_id=?", (campaign_id,))} == {
            "b@example.org", "c@example.org"}



def test_accumulation_revisits_incomplete_same_provider_identity(env, monkeypatch):
    monkeypatch.setenv("EXA_API_KEY", "synthetic-exa")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    discovered = []
    researched = []

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"results": [{"url": "https://mint-studio.ru/", "title": "Мята"}]}

    class Client(FakeClient):
        async def post(self, url, *, headers, json):
            assert url == "https://api.exa.ai/search"
            discovered.append(json["query"])
            return Response()

    def research(url, *args):
        researched.append(url)
        return {} if len(researched) == 1 else {"mailto": ["hello@mint-studio.ru"]}

    monkeypatch.setattr(search.httpx, "AsyncClient", Client)
    monkeypatch.setattr(search, "research_public_site", research)
    identifier = accumulated_job([step("салоны", "exa"), step("студии", "exa")], want=2)
    asyncio.run(search.run_accumulated_job(identifier, "салоны", "Сочи", 2, dict(search.SERVGO)))

    with owner_mail.db_open() as db:
        view = search._view(db, identifier)
        assert view["job"]["status"] == "done"
        assert view["job"]["accumulation"]["stages_completed"] == 2
        assert view["counts"]["ready"] == 1
        assert len(view["hits"]) == 1
        assert view["hits"][0]["email"] == "hello@mint-studio.ru"
    assert len(discovered) == len(researched) == 2


def test_accumulation_known_ids_protect_settled_contacts_but_not_incomplete(env):
    identifier = accumulated_job([step("салоны", "exa")])
    with owner_mail.db_open() as db:
        db.executemany("INSERT INTO search_hit(job_id,firm_id,name,email,fit,fit_reason,imported) "
                       "VALUES (?,?,?,?,?,?,?)", [
            (identifier, "ready", "A", "a@example.org", 1, "", 0),
            (identifier, "rejected", "B", "", 0, "", 0),
            (identifier, "manual", "C", "", 1, "Проверено владельцем вручную", 0),
            (identifier, "imported", "D", "d@example.org", None, "", 1),
            (identifier, "no_email", "E", "", 1, "", 0),
            (identifier, "uncertain", "F", "f@example.org", None, "", 0),
        ])
        assert search._known_firm_ids(db, identifier, search.SearchStage(1)) == {
            "ready", "rejected", "manual", "imported"}
        assert search._known_firm_ids(db, identifier, None) == {
            "ready", "rejected", "manual", "imported", "no_email", "uncertain"}
