"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Banner } from "@/components/Banner";
import { Modal } from "@/components/Modal";
import {
  type Account,
  type ParsedPost,
  type ParsedPostList,
  type ParsedPostStatus,
  type ParseTopic,
  type TopicCriterion,
  api,
} from "@/lib/api";
import { formatDateTime } from "@/lib/format";

type Tab = "feed" | "topics";

const STATUS_BADGE: Record<ParsedPostStatus, { label: string; cls: string }> = {
  pending: { label: "Ждёт AI", cls: "border-accent/40 bg-accent/10 text-accent" },
  accepted: { label: "Принят", cls: "border-ok/40 bg-ok/10 text-ok" },
  rejected_ai: { label: "Отклонён AI", cls: "border-warn/40 bg-warn/10 text-warn" },
  rejected_stage1: { label: "Отклонён Stage 1", cls: "border-border bg-subtle text-muted" },
  error: { label: "Ошибка", cls: "border-danger/40 bg-danger/10 text-danger" },
};

export default function ParserPage() {
  const [tab, setTab] = useState<Tab>("feed");
  const [topics, setTopics] = useState<ParseTopic[]>([]);
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [postsData, setPostsData] = useState<ParsedPostList | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  // Topics started from this page whose result has not been reported yet.
  const [watched, setWatched] = useState<number[]>([]);

  // Filters for feed
  const [filterTopicId, setFilterTopicId] = useState<string>("");
  const [filterStatus, setFilterStatus] = useState<string>("accepted");
  const [filterMinScore, setFilterMinScore] = useState<string>("");
  const [filterIntent, setFilterIntent] = useState<string>("");
  const [filterQuery, setFilterQuery] = useState<string>("");
  const [searchText, setSearchText] = useState("");
  const [offset, setOffset] = useState(0);
  const postsRequest = useRef(0);
  const limit = 50;

  // Topic modal state
  const [editingTopic, setEditingTopic] = useState<ParseTopic | null | "new">(null);

  const loadMeta = useCallback(async () => {
    try {
      const [t, a] = await Promise.all([
        api<ParseTopic[]>("/api/parser/topics"),
        api<Account[]>("/api/accounts"),
      ]);
      setTopics(t);
      setAccounts(a);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, []);

  const loadPosts = useCallback(async () => {
    const request = ++postsRequest.current;
    try {
      const params = new URLSearchParams();
      if (filterTopicId) params.set("topic_id", filterTopicId);
      if (filterStatus) params.set("status", filterStatus);
      if (filterMinScore !== "") params.set("min_score", filterMinScore);
      if (filterIntent) params.set("intent", filterIntent);
      if (filterQuery.trim()) params.set("q", filterQuery.trim());
      params.set("limit", String(limit));
      params.set("offset", String(offset));
      const res = await api<ParsedPostList>(`/api/parser/posts?${params.toString()}`);
      if (request !== postsRequest.current) return; // a newer request is in flight
      setPostsData(res);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, [filterTopicId, filterStatus, filterMinScore, filterIntent, filterQuery, offset]);

  useEffect(() => {
    void loadMeta();
  }, [loadMeta]);

  useEffect(() => {
    void loadPosts();
  }, [loadPosts]);

  useEffect(() => {
    const timer = setTimeout(() => setFilterQuery(searchText), 300);
    return () => clearTimeout(timer);
  }, [searchText]);

  const anyRunning = watched.length > 0 || topics.some((t) => t.is_running);
  useEffect(() => {
    if (!anyRunning) return;
    const timer = setInterval(() => void loadMeta(), 2000);
    return () => clearInterval(timer);
  }, [anyRunning, loadMeta]);

  // Report each watched run once the server says it is over.
  useEffect(() => {
    const done = topics.filter((t) => watched.includes(t.id) && !t.is_running);
    if (done.length === 0) return;
    setWatched((ids) => ids.filter((id) => !done.some((t) => t.id === id)));
    for (const t of done) {
      const s = t.last_run_stats ?? {};
      const summary = `получено ${s.fetched ?? 0}, новых ${s.new ?? 0}, принято ${s.accepted ?? 0}, отклонено Stage 1 ${s.rejected_stage1 ?? 0}, отклонено AI ${s.rejected_ai ?? 0}, ждут AI ${s.pending ?? 0}, ошибок ${s.errors ?? 0}`;
      if (t.last_status === "ok") setNotice(`Тема «${t.name}»: ${summary}.`);
      else setError(`Тема «${t.name}»: ${t.last_error ?? "запуск не удался"} (${summary}).`);
    }
    void loadPosts();
  }, [topics, watched, loadPosts]);

  async function runNow(topic: ParseTopic) {
    setError(null);
    setNotice(null);
    try {
      const res = await api<{ started: boolean; topic: ParseTopic }>(
        `/api/parser/topics/${topic.id}/run`,
        { method: "POST" },
      );
      setTopics((all) => all.map((t) => (t.id === topic.id ? res.topic : t)));
      setWatched((ids) => (ids.includes(topic.id) ? ids : [...ids, topic.id]));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  async function toggleActive(topic: ParseTopic) {
    try {
      await api(`/api/parser/topics/${topic.id}`, {
        method: "PATCH",
        json: { is_active: !topic.is_active },
      });
      await loadMeta();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  async function deleteTopic(topic: ParseTopic) {
    if (!confirm(`Удалить тему «${topic.name}» и все её найденные посты?`)) return;
    try {
      await api(`/api/parser/topics/${topic.id}`, { method: "DELETE" });
      if (filterTopicId === String(topic.id)) setFilterTopicId("");
      await Promise.all([loadMeta(), loadPosts()]);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  async function clearPosts(topic: ParseTopic) {
    if (!confirm(`Очистить все сохранённые посты темы «${topic.name}»?`)) return;
    try {
      await api(`/api/parser/topics/${topic.id}/clear`, { method: "POST" });
      await Promise.all([loadMeta(), loadPosts()]);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  async function deletePost(id: number) {
    try {
      await api(`/api/parser/posts/${id}`, { method: "DELETE" });
      await Promise.all([loadMeta(), loadPosts()]);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  return (
    <div>
      <div className="mb-5 flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-xl font-semibold">Парсер</h1>
        <div className="flex items-center gap-2">
          <div className="inline-flex rounded-lg border border-border bg-card p-0.5">
            <button
              onClick={() => setTab("feed")}
              className={`rounded-md px-3 py-1 text-sm transition-colors ${
                tab === "feed" ? "bg-subtle font-medium text-fg" : "text-muted hover:text-fg"
              }`}
            >
              Лента постов
            </button>
            <button
              onClick={() => setTab("topics")}
              className={`rounded-md px-3 py-1 text-sm transition-colors ${
                tab === "topics" ? "bg-subtle font-medium text-fg" : "text-muted hover:text-fg"
              }`}
            >
              Темы ({topics.length})
            </button>
          </div>
          <button onClick={() => setEditingTopic("new")} className="btn btn-primary">
            + Новая тема
          </button>
        </div>
      </div>

      {notice && (
        <Banner kind="ok" onClose={() => setNotice(null)}>
          {notice}
        </Banner>
      )}
      {error && (
        <Banner kind="error" onClose={() => setError(null)}>
          {error}
        </Banner>
      )}

      {tab === "feed" ? (
        <div>
          {/* Filters */}
          <div className="card mb-4 grid gap-3 p-3 sm:grid-cols-5">
            <div>
              <label className="label">Тема</label>
              <select
                className="input"
                value={filterTopicId}
                onChange={(e) => {
                  setOffset(0);
                  setFilterTopicId(e.target.value);
                  setFilterIntent("");
                }}
              >
                <option value="">Все темы</option>
                {topics.map((t) => (
                  <option key={t.id} value={String(t.id)}>
                    {t.name}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="label">Статус</label>
              <select
                className="input"
                value={filterStatus}
                onChange={(e) => {
                  setOffset(0);
                  setFilterStatus(e.target.value);
                }}
              >
                <option value="accepted">Принятые</option>
                <option value="pending">Ждут AI</option>
                <option value="rejected_ai">Отклонено AI</option>
                <option value="rejected_stage1">Отклонено Stage 1</option>
                <option value="error">Ошибки</option>
                <option value="all">Все статусы</option>
              </select>
            </div>
            <div>
              <label className="label">Мин. AI Score</label>
              <input
                type="number"
                min={0}
                max={100}
                placeholder="0–100"
                className="input"
                value={filterMinScore}
                onChange={(e) => {
                  setOffset(0);
                  setFilterMinScore(e.target.value);
                }}
              />
            </div>
            <div>
              <label className="label">Интент</label>
              <select
                className="input"
                value={filterIntent}
                onChange={(e) => {
                  setOffset(0);
                  setFilterIntent(e.target.value);
                }}
              >
                <option value="">Любой</option>
                {(postsData?.intents ?? []).map((intent) => (
                  <option key={intent} value={intent}>
                    {intent}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="label">Поиск по тексту / автору</label>
              <input
                type="text"
                placeholder="ключевое слово..."
                className="input"
                value={searchText}
                onChange={(e) => {
                  setOffset(0);
                  setSearchText(e.target.value);
                }}
              />
            </div>
          </div>

          {postsData === null && !error && <p className="text-sm text-muted">Загрузка…</p>}
          {postsData && postsData.items.length === 0 && (
            <div className="card p-8 text-center text-sm text-muted">
              Постов по выбранным фильтрам пока нет.
            </div>
          )}

          <div className="flex flex-col gap-3">
            {postsData?.items.map((p) => (
              <ParsedPostCard key={p.id} post={p} onDelete={() => deletePost(p.id)} />
            ))}
          </div>

          {postsData && postsData.total > limit && (
            <div className="mt-4 flex items-center justify-between text-sm text-muted">
              <span>
                Показано {offset + 1}–{Math.min(offset + limit, postsData.total)} из {postsData.total}
              </span>
              <div className="flex gap-2">
                <button
                  className="btn btn-sm"
                  disabled={offset === 0}
                  onClick={() => setOffset((o) => Math.max(0, o - limit))}
                >
                  ← Назад
                </button>
                <button
                  className="btn btn-sm"
                  disabled={offset + limit >= postsData.total}
                  onClick={() => setOffset((o) => o + limit)}
                >
                  Вперёд →
                </button>
              </div>
            </div>
          )}
        </div>
      ) : (
        <div className="flex flex-col gap-3">
          <p className="text-xs text-muted">
            Пока Meta не одобрила приложению право <code>threads_keyword_search</code>, поиск идёт только по постам
            самого подключённого аккаунта.
          </p>
          {topics.length === 0 && (
            <div className="card p-8 text-center text-sm text-muted">
              Тем парсинга пока нет. Нажмите «+ Новая тема», чтобы создать первую.
            </div>
          )}
          {topics.map((t) => {
            const acc = accounts.find((a) => a.id === t.account_id);
            const hasSearchScope =
              !acc?.scopes || acc.scopes.split(",").map((s) => s.trim()).includes("threads_keyword_search");

            return (
              <div key={t.id} className="card flex flex-col gap-3 p-4">
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div>
                    <div className="flex flex-wrap items-center gap-2">
                      <h2 className="text-base font-semibold">{t.name}</h2>
                      <span
                        className={`rounded-full border px-2 py-0.5 text-xs ${
                          t.is_active
                            ? "border-ok/40 bg-ok/10 text-ok"
                            : "border-border bg-subtle text-muted"
                        }`}
                      >
                        {t.is_active ? "Активна" : "На паузе"}
                      </span>
                      <span className="rounded-full border border-border bg-subtle px-2 py-0.5 text-xs text-muted">
                        {t.search_type}
                      </span>
                    </div>
                    <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted">
                      <span>
                        Аккаунт:{" "}
                        {t.account_username ? (
                          <b className="text-fg">@{t.account_username}</b>
                        ) : (
                          <span className="text-danger">не выбран</span>
                        )}
                      </span>
                      <span>Интервал: каждые {t.interval_minutes} мин</span>
                      {t.quiet_start_hour !== null && t.quiet_end_hour !== null && (
                        <span>
                          Окно тишины: {String(t.quiet_start_hour).padStart(2, "0")}:00–
                          {String(t.quiet_end_hour).padStart(2, "0")}:00
                        </span>
                      )}
                      <span>Мин. длина: {t.min_length}</span>
                      <span>Цитаты: {t.allow_quote_posts ? "да" : "нет"}</span>
                      <span>
                        AI: {t.ai_enabled ? "DeepSeek вкл." : "выкл."}
                      </span>
                    </div>
                  </div>

                  <div className="flex flex-wrap items-center gap-2">
                    <button
                      onClick={() => runNow(t)}
                      disabled={t.is_running}
                      className="btn btn-primary btn-sm"
                    >
                      {t.is_running ? "Парсинг…" : "Запустить сейчас"}
                    </button>
                    <button onClick={() => toggleActive(t)} className="btn btn-sm">
                      {t.is_active ? "Пауза" : "Включить"}
                    </button>
                    <button onClick={() => setEditingTopic(t)} className="btn btn-sm">
                      Изменить
                    </button>
                    <button onClick={() => clearPosts(t)} className="btn btn-sm">
                      Очистить посты
                    </button>
                    <button onClick={() => deleteTopic(t)} className="btn btn-danger btn-sm">
                      Удалить
                    </button>
                  </div>
                </div>

                {acc && !hasSearchScope && (
                  <p className="rounded-lg border border-warn/40 bg-warn/10 px-3 py-1.5 text-xs text-warn">
                    У аккаунта @{acc.username} отсутствует scope <code>threads_keyword_search</code>. Переподключите
                    аккаунт на вкладке «Аккаунты».
                  </p>
                )}

                <div className="flex flex-wrap gap-1.5">
                  {t.queries.map((q) => (
                    <span
                      key={q}
                      className="rounded-md border border-border bg-subtle px-2 py-0.5 text-xs text-fg"
                    >
                      {q}
                    </span>
                  ))}
                </div>

                <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border pt-2 text-xs text-muted">
                  <div className="flex flex-wrap gap-3">
                    <span className="text-ok">Принято: {t.stats.accepted}</span>
                    {t.stats.pending > 0 && <span>Ждут AI: {t.stats.pending}</span>}
                    <span className="text-warn">Отклонено AI: {t.stats.rejected_ai}</span>
                    <span>Отклонено Stage 1: {t.stats.rejected_stage1}</span>
                    {t.stats.error > 0 && <span className="text-danger">Ошибки: {t.stats.error}</span>}
                  </div>
                  <div>
                    {t.last_run_at ? (
                      <span>Последний запуск: {formatDateTime(t.last_run_at)}</span>
                    ) : (
                      <span>Ещё не запускалась</span>
                    )}
                  </div>
                </div>

                {t.last_error && (
                  <p className="rounded-lg bg-danger/10 px-2.5 py-1.5 text-xs text-danger">{t.last_error}</p>
                )}
              </div>
            );
          })}
        </div>
      )}

      {editingTopic !== null && (
        <TopicModal
          topic={editingTopic === "new" ? null : editingTopic}
          accounts={accounts}
          onClose={() => setEditingTopic(null)}
          onSaved={async () => {
            setEditingTopic(null);
            await Promise.all([loadMeta(), loadPosts()]);
          }}
        />
      )}
    </div>
  );
}

function ParsedPostCard({ post: p, onDelete }: { post: ParsedPost; onDelete: () => void }) {
  const badge = STATUS_BADGE[p.status] ?? STATUS_BADGE.accepted;
  return (
    <div className="card flex flex-col gap-2.5 p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <span className="font-semibold text-fg">@{p.author_username || "unknown"}</span>
          {p.topic_name && (
            <span className="rounded-md bg-subtle px-2 py-0.5 text-muted">{p.topic_name}</span>
          )}
          {p.matched_query && (
            <span className="rounded-md border border-border px-2 py-0.5 text-muted">
              запрос: {p.matched_query}
            </span>
          )}
          <span className={`rounded-full border px-2 py-0.5 ${badge.cls}`}>{badge.label}</span>
          {p.is_quote_post && (
            <span className="rounded-md border border-border px-1.5 py-0.5 text-muted">цитата</span>
          )}
        </div>
        <div className="flex items-center gap-3 text-xs text-muted">
          <span>{formatDateTime(p.post_timestamp || p.created_at)}</span>
          {p.permalink && (
            <a
              href={p.permalink}
              target="_blank"
              rel="noreferrer"
              className="text-accent hover:underline"
            >
              Threads ↗
            </a>
          )}
          <button onClick={onDelete} className="text-danger hover:underline">
            Удалить
          </button>
        </div>
      </div>

      <p className="whitespace-pre-wrap break-words text-sm text-fg">{p.text}</p>

      <div className="flex flex-wrap items-center gap-2 border-t border-border pt-2 text-xs">
        {p.ai_score !== null && (
          <span className="rounded-md bg-accent/10 px-2 py-0.5 font-medium text-accent">
            AI Score: {p.ai_score}/100
          </span>
        )}
        {p.ai_intent && (
          <span className="rounded-md border border-border bg-subtle px-2 py-0.5 text-fg">
            Интент: {p.ai_intent}
          </span>
        )}
        {p.embedding_score !== null && (
          <span className="rounded-md border border-border px-2 py-0.5 text-muted">
            Similarity: {p.embedding_score.toFixed(2)}
          </span>
        )}
        {p.ai_criteria_scores &&
          Object.entries(p.ai_criteria_scores).map(([k, v]) => (
            <span key={k} className="rounded-md border border-border px-2 py-0.5 text-muted">
              {k}: {v}
            </span>
          ))}
      </div>

      {p.stage1_reason && (
        <p className="text-xs text-muted">
          <b>Причина Stage 1:</b> {p.stage1_reason}
        </p>
      )}
      {p.ai_reasoning && (
        <p className="text-xs text-muted">
          <b>AI-обоснование:</b> {p.ai_reasoning}
        </p>
      )}
    </div>
  );
}

function TopicModal({
  topic,
  accounts,
  onClose,
  onSaved,
}: {
  topic: ParseTopic | null;
  accounts: Account[];
  onClose: () => void;
  onSaved: () => Promise<void>;
}) {
  const [name, setName] = useState(topic?.name ?? "");
  const [accountId, setAccountId] = useState<string>(
    topic ? (topic.account_id ? String(topic.account_id) : "") : (accounts[0] ? String(accounts[0].id) : ""),
  );
  const [queriesText, setQueriesText] = useState(topic?.queries.join("\n") ?? "");
  const [searchType, setSearchType] = useState<"RECENT" | "TOP">(topic?.search_type ?? "RECENT");
  const [isActive, setIsActive] = useState(topic?.is_active ?? true);
  const [intervalMinutes, setIntervalMinutes] = useState(topic?.interval_minutes ?? 60);
  const [quietStart, setQuietStart] = useState<string>(
    topic?.quiet_start_hour !== null && topic?.quiet_start_hour !== undefined
      ? String(topic.quiet_start_hour)
      : "",
  );
  const [quietEnd, setQuietEnd] = useState<string>(
    topic?.quiet_end_hour !== null && topic?.quiet_end_hour !== undefined
      ? String(topic.quiet_end_hour)
      : "",
  );
  const [minLength, setMinLength] = useState(topic?.min_length ?? 20);
  const [allowQuotes, setAllowQuotes] = useState(topic?.allow_quote_posts ?? true);
  const [stopWordsText, setStopWordsText] = useState(topic?.stop_words.join("\n") ?? "");
  const [referenceText, setReferenceText] = useState(topic?.reference_text ?? "");
  const [embeddingThreshold, setEmbeddingThreshold] = useState(topic?.embedding_threshold ?? 0);
  const [aiEnabled, setAiEnabled] = useState(topic?.ai_enabled ?? true);
  const [aiPrompt, setAiPrompt] = useState(topic?.ai_prompt ?? "");
  const [criteria, setCriteria] = useState<TopicCriterion[]>(
    topic?.ai_criteria.length
      ? topic.ai_criteria
      : [{ name: "relevance", description: "Соответствие теме и наличию запроса/болей" }],
  );
  const [saving, setSaving] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  async function save(e: React.FormEvent) {
    e.preventDefault();
    setSaving(true);
    setErr(null);

    const queries = queriesText
      .split("\n")
      .map((s) => s.trim())
      .filter(Boolean);
    const stopWords = stopWordsText
      .split("\n")
      .map((s) => s.trim())
      .filter(Boolean);

    const qStartVal = quietStart.trim() === "" ? null : Number(quietStart);
    const qEndVal = quietEnd.trim() === "" ? null : Number(quietEnd);

    const payload = {
      name: name.trim(),
      account_id: accountId ? Number(accountId) : null,
      queries,
      search_type: searchType,
      is_active: isActive,
      interval_minutes: Number(intervalMinutes),
      quiet_start_hour: qStartVal,
      quiet_end_hour: qEndVal,
      clear_quiet_hours: qStartVal === null && qEndVal === null,
      min_length: Number(minLength),
      allow_quote_posts: allowQuotes,
      stop_words: stopWords,
      reference_text: referenceText.trim(),
      embedding_threshold: Number(embeddingThreshold),
      ai_enabled: aiEnabled,
      ai_prompt: aiPrompt.trim(),
      ai_criteria: criteria.filter((c) => c.name.trim()),
    };

    try {
      if (topic) {
        await api(`/api/parser/topics/${topic.id}`, { method: "PATCH", json: payload });
      } else {
        await api("/api/parser/topics", { method: "POST", json: payload });
      }
      await onSaved();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Modal title={topic ? "Редактировать тему" : "Новая тема парсинга"} onClose={onClose}>
      <form onSubmit={save} className="flex flex-col gap-3">
        {err && <Banner kind="error">{err}</Banner>}

        <div>
          <label className="label">Название темы</label>
          <input
            className="input"
            required
            placeholder="Например: Поиск клиентов на ремонт"
            value={name}
            onChange={(e) => setName(e.target.value)}
          />
        </div>

        <div className="grid gap-3 sm:grid-cols-2">
          <div>
            <label className="label">Аккаунт Threads</label>
            <select
              className="input"
              value={accountId}
              onChange={(e) => setAccountId(e.target.value)}
            >
              <option value="">Не выбран</option>
              {accounts.map((a) => (
                <option key={a.id} value={String(a.id)}>
                  @{a.username} {!a.is_active ? "(откл.)" : ""}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label className="label">Тип поиска</label>
            <select
              className="input"
              value={searchType}
              onChange={(e) => setSearchType(e.target.value as "RECENT" | "TOP")}
            >
              <option value="RECENT">RECENT (свежие)</option>
              <option value="TOP">TOP (популярные)</option>
            </select>
          </div>
        </div>

        <div>
          <label className="label">Поисковые запросы (по одному на строку)</label>
          <textarea
            className="input min-h-20"
            required
            placeholder={"ищу дизайнера\nпосоветуйте специалиста"}
            value={queriesText}
            onChange={(e) => setQueriesText(e.target.value)}
          />
        </div>

        <div className="grid gap-3 sm:grid-cols-3">
          <div>
            <label className="label">Интервал (мин)</label>
            <input
              type="number"
              min={5}
              max={10080}
              className="input"
              value={intervalMinutes}
              onChange={(e) => setIntervalMinutes(Number(e.target.value))}
            />
          </div>
          <div>
            <label className="label">Тишина с (час 0–23)</label>
            <input
              type="number"
              min={0}
              max={23}
              placeholder="23"
              className="input"
              value={quietStart}
              onChange={(e) => setQuietStart(e.target.value)}
            />
          </div>
          <div>
            <label className="label">Тишина до (час 0–23)</label>
            <input
              type="number"
              min={0}
              max={23}
              placeholder="8"
              className="input"
              value={quietEnd}
              onChange={(e) => setQuietEnd(e.target.value)}
            />
          </div>
        </div>

        <div className="flex flex-wrap gap-4 pt-1 text-sm">
          <label className="flex items-center gap-2">
            <input type="checkbox" checked={isActive} onChange={(e) => setIsActive(e.target.checked)} />
            Активна
          </label>
          <label className="flex items-center gap-2">
            <input
              type="checkbox"
              checked={allowQuotes}
              onChange={(e) => setAllowQuotes(e.target.checked)}
            />
            Разрешить quote-посты
          </label>
          <label className="flex items-center gap-2">
            <input type="checkbox" checked={aiEnabled} onChange={(e) => setAiEnabled(e.target.checked)} />
            Включить DeepSeek AI (Stage 2)
          </label>
        </div>

        <hr className="border-border" />
        <p className="text-xs font-semibold uppercase tracking-wide text-muted">Stage 1: Фильтрация и эмбеддинги</p>

        <div className="grid gap-3 sm:grid-cols-2">
          <div>
            <label className="label">Мин. длина текста (симв.)</label>
            <input
              type="number"
              min={0}
              max={5000}
              className="input"
              value={minLength}
              onChange={(e) => setMinLength(Number(e.target.value))}
            />
          </div>
          <div>
            <label className="label">Порог similarity (0 = выключен)</label>
            <input
              type="number"
              min={0}
              max={1}
              step={0.05}
              className="input"
              value={embeddingThreshold}
              onChange={(e) => setEmbeddingThreshold(Number(e.target.value))}
            />
          </div>
        </div>

        <div>
          <label className="label">Стоп-слова / regex (по одному на строку). Казахские слова ищутся только в точной форме: для окончаний используйте /қарыз\w*/i</label>
          <textarea
            className="input min-h-16"
            placeholder={"крипта\nказино\n/бесплатн\\w+/i"}
            value={stopWordsText}
            onChange={(e) => setStopWordsText(e.target.value)}
          />
        </div>

        <div>
          <label className="label">Эталонное описание темы (для cosine similarity)</label>
          <textarea
            className="input min-h-16"
            placeholder="Человек ищет подрядчика или задаёт вопрос по теме..."
            value={referenceText}
            onChange={(e) => setReferenceText(e.target.value)}
          />
          <p className="mt-1 text-xs text-muted">
            Сравниваются слова и их части, а не смысл: пост без общих слов с эталоном будет отсеян при пороге выше 0.
          </p>
        </div>

        {aiEnabled && (
          <>
            <hr className="border-border" />
            <p className="text-xs font-semibold uppercase tracking-wide text-muted">
              Stage 2: DeepSeek классификация
            </p>

            <div>
              <label className="label">Промпт / инструкция для DeepSeek</label>
              <textarea
                className="input min-h-16"
                placeholder="Определи, ищет ли автор услугу/решение..."
                value={aiPrompt}
                onChange={(e) => setAiPrompt(e.target.value)}
              />
            </div>

            <div>
              <div className="mb-1 flex items-center justify-between">
                <label className="label mb-0">Критерии оценки</label>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => setCriteria([...criteria, { name: "", description: "" }])}
                >
                  + Критерий
                </button>
              </div>
              <div className="flex flex-col gap-2">
                {criteria.map((c, idx) => (
                  <div key={idx} className="flex gap-2">
                    <input
                      className="input w-1/3"
                      placeholder="ключ (напр. intent)"
                      value={c.name}
                      onChange={(e) => {
                        const next = [...criteria];
                        next[idx] = { ...c, name: e.target.value };
                        setCriteria(next);
                      }}
                    />
                    <input
                      className="input flex-1"
                      placeholder="описание критерия"
                      value={c.description}
                      onChange={(e) => {
                        const next = [...criteria];
                        next[idx] = { ...c, description: e.target.value };
                        setCriteria(next);
                      }}
                    />
                    <button
                      type="button"
                      className="btn btn-danger btn-sm"
                      onClick={() => setCriteria(criteria.filter((_, i) => i !== idx))}
                    >
                      ✕
                    </button>
                  </div>
                ))}
              </div>
            </div>
          </>
        )}

        <div className="mt-2 flex justify-end gap-2">
          <button type="button" onClick={onClose} className="btn">
            Отмена
          </button>
          <button type="submit" disabled={saving} className="btn btn-primary">
            {saving ? "Сохранение…" : topic ? "Сохранить" : "Создать"}
          </button>
        </div>
      </form>
    </Modal>
  );
}
