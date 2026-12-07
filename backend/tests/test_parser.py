import time
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from app.config import get_settings
from app.db import SessionLocal, utcnow
from app.deepseek_client import DeepSeekError, DeepSeekResult, parse_deepseek_json
from app.models import ParsedPost, ParseTopic
from app.parser_nlp import compute_similarity, evaluate_stage1, lemmatize_tokens, match_stop_word
from app.parser_service import is_in_quiet_hours, parse_due_topics, run_topic
from app.threads_client import ThreadsRateLimitError


class FakeThreadsClient:
    def __init__(self, responses=None, error=None):
        self.responses = responses or {}
        self.error = error
        self.calls = []

    def keyword_search(self, token, query, search_type="RECENT", limit=25, after=None):
        self.calls.append((query, search_type))
        if self.error:
            raise self.error
        return {"data": self.responses.get(query, []), "paging": {}}


class FakeDeepSeekClient:
    def __init__(self, results=None, error=None):
        self.results = results or {}
        self.error = error
        self.calls = []

    def classify_post(self, *, post_text, author_username, topic_name, topic_prompt, criteria):
        self.calls.append(post_text)
        if self.error:
            raise self.error
        for key, res in self.results.items():
            if key in post_text:
                return res
        return DeepSeekResult(
            is_relevant=True,
            score=85,
            criteria_scores={"relevance": 85},
            intent="вопрос",
            reasoning="Пост соответствует теме",
        )


def test_lemmatization_and_stop_word_inflections():
    tokens = lemmatize_tokens("Продаю криптой, покупаю биткоины и running fast")
    assert match_stop_word("Продаю криптой", tokens, ["крипта"]) == "крипта"
    assert match_stop_word("running fast", tokens, ["run"]) == "run"

    phrase_tokens = lemmatize_tokens("Предлагаем быстрого заработка без вложений")
    assert match_stop_word(
        "Предлагаем быстрого заработка без вложений",
        phrase_tokens,
        ["быстрый заработок"],
    ) == "быстрый заработок"

    assert match_stop_word("Бесплатно забирай!", [], [r"/бесплатн\w+/i"]) == r"/бесплатн\w+/i"


def test_stage1_filters():
    base_kwargs = dict(
        min_length=10,
        allow_quote_posts=False,
        stop_words=["казино"],
        reference_text="Ищу разработчика для создания сайта на Python",
        embedding_threshold=0.1,
        existing_hashes=set(),
    )

    # Reply rejected
    r1 = evaluate_stage1(text="Ищу разработчика на Python", is_reply=True, is_quote_post=False, **base_kwargs)
    assert not r1.passed and r1.reason == "is_reply"

    # Empty rejected
    r2 = evaluate_stage1(text="   ", is_reply=False, is_quote_post=False, **base_kwargs)
    assert not r2.passed and r2.reason == "empty_text"

    # Too short rejected
    r3 = evaluate_stage1(text="Привет", is_reply=False, is_quote_post=False, **base_kwargs)
    assert not r3.passed and r3.reason.startswith("too_short")

    # Quote post rejected when disabled
    r4 = evaluate_stage1(text="Ищу разработчика на Python", is_reply=False, is_quote_post=True, **base_kwargs)
    assert not r4.passed and r4.reason == "quote_post_disabled"

    # Stop word rejected with inflection
    r5 = evaluate_stage1(text="Лучшие игры в казино онлайн сегодня", is_reply=False, is_quote_post=False, **base_kwargs)
    assert not r5.passed and r5.reason == "stop_word:казино"

    # Relevant post passes
    r6 = evaluate_stage1(text="Нужен разработчик для создания сайта на Python", is_reply=False, is_quote_post=False, **base_kwargs)
    assert r6.passed
    assert r6.embedding_score is not None and r6.embedding_score >= 0.1

    # Duplicate text hash rejected
    r7 = evaluate_stage1(
        text="Нужен разработчик для создания сайта на Python",
        is_reply=False,
        is_quote_post=False,
        min_length=10,
        allow_quote_posts=False,
        stop_words=[],
        reference_text="",
        embedding_threshold=0.0,
        existing_hashes={r6.text_hash},
    )
    assert not r7.passed and r7.reason == "duplicate_text"

    # Low similarity rejected
    sim = compute_similarity("Рецепт вкусного борща со сметаной", "Ищу разработчика Python")
    assert sim < 0.2
    r8 = evaluate_stage1(
        text="Рецепт вкусного борща со сметаной на обед",
        is_reply=False,
        is_quote_post=False,
        min_length=10,
        allow_quote_posts=True,
        stop_words=[],
        reference_text="Ищу разработчика для создания сайта на Python",
        embedding_threshold=0.5,
        existing_hashes=set(),
    )
    assert not r8.passed and r8.reason.startswith("low_similarity")


def test_quiet_hours_wrap_and_normal():
    # Asia/Almaty is UTC+5. 18:30 UTC == 23:30 local
    utc_2330_almaty = datetime(2026, 12, 6, 18, 30, tzinfo=timezone.utc)
    utc_0300_almaty = datetime(2026, 12, 6, 22, 0, tzinfo=timezone.utc)
    utc_0800_almaty = datetime(2026, 12, 7, 3, 0, tzinfo=timezone.utc)
    utc_1500_almaty = datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc)

    assert is_in_quiet_hours(23, 8, utc_2330_almaty, "Asia/Almaty") is True
    assert is_in_quiet_hours(23, 8, utc_0300_almaty, "Asia/Almaty") is True
    assert is_in_quiet_hours(23, 8, utc_0800_almaty, "Asia/Almaty") is False
    assert is_in_quiet_hours(23, 8, utc_1500_almaty, "Asia/Almaty") is False

    assert is_in_quiet_hours(2, 6, utc_0300_almaty, "Asia/Almaty") is True
    assert is_in_quiet_hours(2, 6, utc_0800_almaty, "Asia/Almaty") is False
    assert is_in_quiet_hours(None, None, utc_0300_almaty, "Asia/Almaty") is False
    assert is_in_quiet_hours(5, 5, utc_0300_almaty, "Asia/Almaty") is False


def test_deepseek_json_parser():
    res = parse_deepseek_json(
        '```json\n{"is_relevant": true, "score": 120, "criteria_scores": {"pain": 90}, "intent": "покупка", "reasoning": "Ищет услугу"}\n```'
    )
    assert res.is_relevant is True
    assert res.score == 100
    assert res.criteria_scores == {"pain": 90}
    assert res.intent == "покупка"

    try:
        parse_deepseek_json("not json")
        assert False, "Expected DeepSeekError"
    except DeepSeekError:
        pass


def test_per_topic_deduplication_and_cascade(account):
    with SessionLocal() as db:
        t1 = ParseTopic(
            name="Topic 1",
            account_id=account.id,
            queries_json='["python"]',
            min_length=10,
            allow_quote_posts=False,
            stop_words_json='["казино"]',
            reference_text="Разработка на Python",
            embedding_threshold=0.0,
            ai_enabled=True,
            ai_prompt="Find leads",
            ai_criteria_json='[{"name":"lead","description":"is a lead"}]',
        )
        t2 = ParseTopic(
            name="Topic 2",
            account_id=account.id,
            queries_json='["python"]',
            min_length=10,
            allow_quote_posts=True,
            stop_words_json="[]",
            reference_text="",
            embedding_threshold=0.0,
            ai_enabled=False,
        )
        db.add_all([t1, t2])
        db.commit()
        t1_id, t2_id = t1.id, t2.id

    posts_payload = [
        {"id": "p1", "text": "Ищу разработчика Python для проекта", "username": "u1", "is_reply": False, "is_quote_post": False},
        {"id": "p2", "text": "Это ответ в ветке про Python", "username": "u2", "is_reply": True, "is_quote_post": False},
        {"id": "p3", "text": "Спам про казино и Python", "username": "u3", "is_reply": False, "is_quote_post": False},
        {"id": "p4", "text": "Просто новость про Python без запроса", "username": "u4", "is_reply": False, "is_quote_post": False},
    ]
    tc = FakeThreadsClient(responses={"python": posts_payload})
    dc = FakeDeepSeekClient(
        results={
            "новость": DeepSeekResult(
                is_relevant=False,
                score=20,
                criteria_scores={"lead": 10},
                intent="новости",
                reasoning="Не является лидом",
            )
        }
    )

    stats1 = run_topic(t1_id, force=True, threads_client=tc, deepseek_client=dc)
    assert stats1["fetched"] == 4
    assert stats1["new"] == 4
    assert stats1["accepted"] == 1
    assert stats1["rejected_stage1"] == 2  # p2 (is_reply), p3 (stop_word)
    assert stats1["rejected_ai"] == 1  # p4

    # Running topic 1 again must skip all 4 seen IDs
    stats1_again = run_topic(t1_id, force=True, threads_client=tc, deepseek_client=dc)
    assert stats1_again["skipped_seen"] == 4
    assert stats1_again["new"] == 0

    # Topic 2 can still evaluate the same threads_post_ids independently
    stats2 = run_topic(t2_id, force=True, threads_client=tc, deepseek_client=dc)
    assert stats2["new"] == 4
    assert stats2["accepted"] == 3  # p1, p3, p4 (p2 is_reply rejected)


def test_rate_limit_and_quiet_hours_scheduler(account):
    now = datetime(2026, 12, 6, 19, 0, tzinfo=timezone.utc)  # 00:00 in Asia/Almaty
    with SessionLocal() as db:
        t_quiet = ParseTopic(
            name="Quiet",
            account_id=account.id,
            queries_json='["q"]',
            is_active=True,
            quiet_start_hour=23,
            quiet_end_hour=8,
            next_run_at=now - timedelta(minutes=1),
        )
        t_due = ParseTopic(
            name="Due",
            account_id=account.id,
            queries_json='["q"]',
            is_active=True,
            quiet_start_hour=None,
            quiet_end_hour=None,
            next_run_at=now - timedelta(minutes=1),
        )
        db.add_all([t_quiet, t_due])
        db.commit()
        quiet_id, due_id = t_quiet.id, t_due.id

    tc_rl = FakeThreadsClient(error=ThreadsRateLimitError("Too many calls", 613))
    ran = parse_due_topics(now=now, threads_client=tc_rl, deepseek_client=FakeDeepSeekClient())
    assert ran == [due_id]

    with SessionLocal() as db:
        t = db.get(ParseTopic, due_id)
        assert t.last_status == "rate_limited"
        assert t.next_run_at >= now + timedelta(minutes=60)
        tq = db.get(ParseTopic, quiet_id)
        assert tq.last_run_at is None


def test_parser_api_crud_run_and_filters(client, authed, account):
    # Unauthenticated check
    client.cookies.clear()
    # Note: authed fixture shares client, so test 401 via fresh client or check after logout
    assert client.post("/api/logout").status_code == 200
    assert client.get("/api/parser/topics").status_code == 401

    assert client.post("/api/login", json={"password": "test-pass"}).status_code == 200

    # Validation errors
    bad = client.post(
        "/api/parser/topics",
        json={"name": "T", "queries": [], "interval_minutes": 60},
    )
    assert bad.status_code == 422

    bad_qh = client.post(
        "/api/parser/topics",
        json={"name": "T", "queries": ["hello"], "quiet_start_hour": 23, "quiet_end_hour": None},
    )
    assert bad_qh.status_code == 422

    # Create topic
    res = client.post(
        "/api/parser/topics",
        json={
            "name": "Leads",
            "account_id": account.id,
            "queries": ["нужен сайт"],
            "interval_minutes": 30,
            "quiet_start_hour": 23,
            "quiet_end_hour": 7,
            "min_length": 10,
            "allow_quote_posts": True,
            "stop_words": ["бесплатно"],
            "reference_text": "Ищу разработку сайта",
            "embedding_threshold": 0.0,
            "ai_enabled": True,
            "ai_prompt": "Find web dev leads",
            "ai_criteria": [{"name": "budget", "description": "has budget"}],
        },
    )
    assert res.status_code == 201
    topic_id = res.json()["id"]

    # Run now endpoint
    tc = FakeThreadsClient(
        responses={
            "нужен сайт": [
                {"id": "m1", "text": "Срочно нужен сайт для бизнеса, бюджет есть", "username": "client1", "is_reply": False},
                {"id": "m2", "text": "Сделаю бесплатно сайт", "username": "spammer", "is_reply": False},
            ]
        }
    )
    dc = FakeDeepSeekClient()
    with patch("app.parser_service.get_threads_client", return_value=tc), patch(
        "app.parser_service.get_deepseek_client", return_value=dc
    ):
        run_res = client.post(f"/api/parser/topics/{topic_id}/run")
    assert run_res.status_code == 202
    assert run_res.json()["started"] is True
    for _ in range(200):
        topic = client.get("/api/parser/topics").json()[0]
        if not topic["is_running"]:
            break
        time.sleep(0.02)
    assert topic["last_run_stats"]["accepted"] == 1
    assert topic["last_run_stats"]["rejected_stage1"] == 1

    # Filter posts: accepted
    p_acc = client.get("/api/parser/posts", params={"topic_id": topic_id, "status": "accepted"})
    assert p_acc.status_code == 200
    assert p_acc.json()["total"] == 1
    assert p_acc.json()["items"][0]["ai_score"] == 85
    assert p_acc.json()["intents"] == ["вопрос"]

    # Filter posts: rejected_stage1
    p_rej = client.get("/api/parser/posts", params={"topic_id": topic_id, "status": "rejected_stage1"})
    assert p_rej.status_code == 200
    assert p_rej.json()["total"] == 1
    assert p_rej.json()["items"][0]["stage1_reason"] == "stop_word:бесплатно"

    # Patch topic
    patch_res = client.patch(f"/api/parser/topics/{topic_id}", json={"is_active": False, "clear_quiet_hours": True})
    assert patch_res.status_code == 200
    assert patch_res.json()["is_active"] is False
    assert patch_res.json()["quiet_start_hour"] is None

    # Clear & delete
    clr_res = client.post(f"/api/parser/topics/{topic_id}/clear", params={"status": "rejected_stage1"})
    assert clr_res.status_code == 200
    assert clr_res.json()["deleted"] == 1

    del_res = client.delete(f"/api/parser/topics/{topic_id}")
    assert del_res.status_code == 200
    assert client.get("/api/parser/topics").json() == []


def test_concurrent_run_topic_and_ai_cap(account):
    import threading

    with SessionLocal() as db:
        t = ParseTopic(
            name="Concurrent & Cap",
            account_id=account.id,
            queries_json='["q1", "q2"]',
            min_length=5,
            embedding_threshold=0.0,
            ai_enabled=True,
            ai_prompt="test",
        )
        db.add(t)
        db.commit()
        tid = t.id

    class SlowThreadsClient(FakeThreadsClient):
        def keyword_search(self, token, query, search_type="RECENT", limit=25, after=None):
            time.sleep(0.05)
            return super().keyword_search(token, query, search_type, limit, after)

    tc = SlowThreadsClient(
        responses={
            "q1": [
                {"id": "c1", "text": "Первый длинный пост для теста", "username": "u1", "is_reply": False},
                {"id": "c2", "text": "Второй длинный пост для теста", "username": "u2", "is_reply": False},
            ],
            "q2": [
                {"id": "c3", "text": "Третий длинный пост для теста", "username": "u3", "is_reply": False},
            ],
        }
    )
    dc = FakeDeepSeekClient()

    results = []
    # Cap AI calls at 1: every query is still searched, the rest waits in the queue.
    with patch.object(get_settings(), "PARSER_MAX_AI_PER_RUN", 1):
        def worker():
            results.append(run_topic(tid, force=True, threads_client=tc, deepseek_client=dc))

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

    assert len(dc.calls) == len(set(dc.calls)) == 2  # one per run, no duplicates
    assert [q for q, _ in tc.calls].count("q2") == 2
    assert statuses(tid) == {"c1": "accepted", "c2": "accepted", "c3": "pending"}


def make_topic(account, **fields):
    values = dict(name="T", account_id=account.id, queries_json='["q"]', min_length=1)
    values.update(fields)
    with SessionLocal() as db:
        t = ParseTopic(**values)
        db.add(t)
        db.commit()
        return t.id


def statuses(topic_id):
    with SessionLocal() as db:
        rows = db.query(ParsedPost).filter(ParsedPost.topic_id == topic_id)
        return {p.threads_post_id: p.status for p in rows}


ONE_POST = {"q": [{"id": "p1", "text": "Нужен дизайнер для сайта", "username": "Айгерим"}]}


def test_service_outage_keeps_posts_pending_until_api_works(account):
    tid = make_topic(account)
    tc = FakeThreadsClient(responses=ONE_POST)
    down = FakeDeepSeekClient(error=DeepSeekError("DeepSeek HTTP 401", service_wide=True))
    for _ in range(5):
        run_topic(tid, force=True, threads_client=tc, deepseek_client=down)
    assert statuses(tid) == {"p1": "pending"}

    run_topic(tid, force=True, threads_client=tc, deepseek_client=FakeDeepSeekClient())
    assert statuses(tid) == {"p1": "accepted"}


def test_bad_answer_for_a_post_is_retried_a_limited_number_of_times(account):
    tid = make_topic(account)
    tc = FakeThreadsClient(responses=ONE_POST)
    broken = FakeDeepSeekClient(error=DeepSeekError("bad json"))
    for _ in range(5):
        run_topic(tid, force=True, threads_client=tc, deepseek_client=broken)
    assert len(broken.calls) == 3
    assert statuses(tid) == {"p1": "error"}


def test_crash_moves_next_run_forward(account):
    tid = make_topic(account)
    now = utcnow()
    run_topic(tid, force=True, now=now, threads_client=FakeThreadsClient(error=RuntimeError("boom")),
              deepseek_client=FakeDeepSeekClient())
    with SessionLocal() as db:
        t = db.get(ParseTopic, tid)
        assert t.last_status == "error"
        assert t.next_run_at > now


def test_search_follows_pages_while_everything_is_new(account):
    class Paged(FakeThreadsClient):
        def keyword_search(self, token, query, search_type="RECENT", limit=25, after=None):
            self.calls.append(after)
            n = int(after or 0)
            return {
                "data": [{"id": f"p{n}", "text": f"пост {n}"}],
                "paging": {"cursors": {"after": str(n + 1)}},
            }

    tid = make_topic(account, ai_enabled=False)
    tc = Paged()
    run_topic(tid, force=True, threads_client=tc, deepseek_client=FakeDeepSeekClient())
    assert tc.calls == [None, "1", "2"]
    run_topic(tid, force=True, threads_client=tc, deepseek_client=FakeDeepSeekClient())
    assert tc.calls[3:] == [None]  # first page already known


def test_deleted_posts_stay_deleted_and_search_ignores_case(authed, account):
    tid = make_topic(account, ai_enabled=False)
    tc = FakeThreadsClient(responses=ONE_POST)
    run_topic(tid, force=True, threads_client=tc, deepseek_client=FakeDeepSeekClient())

    for q in ("ДИЗАЙНЕР", "дизайнер", "айгерим"):
        assert authed.get("/api/parser/posts", params={"q": q}).json()["total"] == 1
    assert authed.get("/api/parser/posts", params={"q": "%"}).json()["total"] == 0

    post_id = authed.get("/api/parser/posts").json()["items"][0]["id"]
    assert authed.delete(f"/api/parser/posts/{post_id}").status_code == 200
    stats = run_topic(tid, force=True, threads_client=tc, deepseek_client=FakeDeepSeekClient())
    assert stats["new"] == 0
    assert authed.get("/api/parser/posts").json()["total"] == 0
    assert authed.get("/api/parser/topics").json()[0]["stats"]["accepted"] == 0


def test_kazakh_words_stay_whole():
    assert lemmatize_tokens("Қарыз сүт өтеу") == ["қарыз", "сүт", "өтеу"]
    assert match_stop_word("сүт", lemmatize_tokens("сүт"), ["сәт"]) is None


def test_invalid_stop_word_regex_is_rejected(authed):
    res = authed.post("/api/parser/topics", json={"name": "T", "queries": ["q"], "stop_words": ["/(/"]})
    assert res.status_code == 422


def test_deepseek_answer_edge_cases():
    assert parse_deepseek_json('{"is_relevant": true, "score": Infinity}').score == 0
    with pytest.raises(DeepSeekError):
        parse_deepseek_json('{"score": 90}')
