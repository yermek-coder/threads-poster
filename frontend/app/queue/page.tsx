"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Banner } from "@/components/Banner";
import { CharCounter } from "@/components/CharCounter";
import { Modal } from "@/components/Modal";
import { StatusBadge } from "@/components/StatusBadge";
import { type Account, type Post, type PostList, type PostStatus, api } from "@/lib/api";
import { STATUS_LABELS, dayKey, dayLabel, formatDateTime, formatTime } from "@/lib/format";
import { MAX_POST_LENGTH, charCount, fromLocalInputValue, toLocalInputValue } from "@/lib/planner";

const REFRESH_MS = 15_000;
const LIMIT = 200;
const STATUSES: PostStatus[] = ["scheduled", "publishing", "published", "failed", "canceled"];

export default function QueuePage() {
  const [status, setStatus] = useState<PostStatus | "">("");
  const [accountId, setAccountId] = useState<string>("");
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [data, setData] = useState<PostList | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [updatedAt, setUpdatedAt] = useState<Date | null>(null);
  const [loading, setLoading] = useState(false);
  const [editing, setEditing] = useState<Post | null>(null);
  const [busyId, setBusyId] = useState<number | null>(null);
  const reqSeq = useRef(0);

  const load = useCallback(async () => {
    const seq = ++reqSeq.current;
    const qs = new URLSearchParams({ limit: String(LIMIT), offset: "0" });
    if (status) qs.set("status", status);
    if (accountId) qs.set("account_id", accountId);
    setLoading(true);
    try {
      const res = await api<PostList>(`/api/posts?${qs}`);
      if (seq !== reqSeq.current) return;
      setData(res);
      setError(null);
      setUpdatedAt(new Date());
    } catch (e) {
      if (seq === reqSeq.current) setError(e instanceof Error ? e.message : String(e));
    } finally {
      if (seq === reqSeq.current) setLoading(false);
    }
  }, [status, accountId]);

  useEffect(() => {
    void load();
    const t = setInterval(() => {
      if (document.visibilityState === "visible") void load();
    }, REFRESH_MS);
    const onVis = () => document.visibilityState === "visible" && void load();
    document.addEventListener("visibilitychange", onVis);
    return () => {
      clearInterval(t);
      document.removeEventListener("visibilitychange", onVis);
    };
  }, [load]);

  useEffect(() => {
    api<Account[]>("/api/accounts")
      .then(setAccounts)
      .catch(() => {});
  }, []);

  const groups = useMemo(() => {
    if (!data) return [];
    const asc = status === "scheduled" || status === "publishing";
    const sorted = [...data.items].sort((a, b) => {
      const d = new Date(a.scheduled_at).getTime() - new Date(b.scheduled_at).getTime();
      return asc ? d : -d;
    });
    const map = new Map<string, { label: string; items: Post[] }>();
    const now = new Date();
    for (const p of sorted) {
      const d = new Date(p.scheduled_at);
      const k = dayKey(d);
      let g = map.get(k);
      if (!g) map.set(k, (g = { label: dayLabel(d, now), items: [] }));
      g.items.push(p);
    }
    return [...map.entries()].map(([key, g]) => ({ key, ...g }));
  }, [data, status]);

  async function act(p: Post, action: "cancel" | "publish-now" | "retry" | "delete") {
    const confirms: Record<typeof action, string | null> = {
      cancel: "Отменить публикацию? В цепочке отменятся и следующие части.",
      "publish-now": "Опубликовать сейчас? Пост уйдёт в ближайшие ~20 секунд.",
      retry: null,
      delete:
        p.root_id == null && p.replies.length ? "Удалить всю цепочку безвозвратно?" : "Удалить пост безвозвратно?",
    };
    const q = confirms[action];
    if (q && !confirm(q)) return;
    setBusyId(p.id);
    setNotice(null);
    try {
      if (action === "cancel") await api(`/api/posts/${p.id}/cancel`, { method: "POST" });
      else if (action === "publish-now") await api(`/api/posts/${p.id}/publish-now`, { method: "POST" });
      else if (action === "retry")
        // failed → scheduled (attempts reset) at "now"
        await api(`/api/posts/${p.id}`, { method: "PATCH", json: { scheduled_at: new Date().toISOString() } });
      else await api(`/api/posts/${p.id}`, { method: "DELETE" });
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusyId(null);
    }
  }

  return (
    <div>
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-xl font-semibold">Очередь</h1>
        <div className="flex items-center gap-3 text-xs text-muted">
          {updatedAt && <span>обновлено {updatedAt.toLocaleTimeString("ru-RU")}</span>}
          <button className="btn btn-sm" onClick={() => void load()} disabled={loading}>
            {loading ? "…" : "Обновить"}
          </button>
        </div>
      </div>

      <div className="mb-5 grid grid-cols-2 gap-2 sm:flex sm:items-center">
        <select
          className="input sm:w-48"
          value={status}
          onChange={(e) => setStatus(e.target.value as PostStatus | "")}
          aria-label="Статус"
        >
          <option value="">Все статусы</option>
          {STATUSES.map((s) => (
            <option key={s} value={s}>
              {STATUS_LABELS[s]}
            </option>
          ))}
        </select>
        <select
          className="input sm:w-48"
          value={accountId}
          onChange={(e) => setAccountId(e.target.value)}
          aria-label="Аккаунт"
        >
          <option value="">Все аккаунты</option>
          {accounts.map((a) => (
            <option key={a.id} value={a.id}>
              @{a.username}
            </option>
          ))}
        </select>
        {data && (
          <span className="col-span-2 text-xs text-muted sm:ml-auto">
            {data.total > data.items.length ? `показано ${data.items.length} из ${data.total}` : `всего ${data.total}`}
          </span>
        )}
      </div>

      {error && <Banner kind="error" onClose={() => setError(null)}>{error}</Banner>}
      {notice && <Banner kind="ok" onClose={() => setNotice(null)}>{notice}</Banner>}

      {!data && !error && <p className="text-sm text-muted">Загрузка…</p>}
      {data && data.items.length === 0 && (
        <div className="card p-8 text-center text-sm text-muted">Постов нет.</div>
      )}

      <div className="space-y-6">
        {groups.map((g) => (
          <section key={g.key}>
            <h2 className="mb-2 text-sm font-semibold text-muted">
              {g.label} <span className="font-normal">· {g.items.length}</span>
            </h2>
            <div className="card divide-y divide-border">
              {g.items.map((p) => (
                <div key={p.id}>
                  {[p, ...p.replies].map((part, i, parts) => (
                    <div key={part.id} className={i > 0 ? "ml-4 border-l-2 border-border sm:ml-6" : ""}>
                      <PostRow
                        post={part}
                        chain={parts.length > 1 || part.root_id != null ? { index: i, parts } : null}
                        busy={busyId === part.id}
                        onEdit={() => setEditing(part)}
                        onAction={(a) => act(part, a)}
                      />
                    </div>
                  ))}
                </div>
              ))}
            </div>
          </section>
        ))}
      </div>

      {editing && (
        <EditModal
          post={editing}
          accounts={accounts}
          onClose={() => setEditing(null)}
          onSaved={() => {
            setEditing(null);
            setNotice("Изменения сохранены");
            void load();
          }}
        />
      )}
    </div>
  );
}

function PostRow({
  post: p,
  chain,
  busy,
  onEdit,
  onAction,
}: {
  post: Post;
  chain: { index: number; parts: Post[] } | null;
  busy: boolean;
  onEdit: () => void;
  onAction: (a: "cancel" | "publish-now" | "retry" | "delete") => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const long = p.text.length > 280 || p.text.split("\n").length > 4;
  const editable = p.status === "scheduled" || p.status === "failed" || p.status === "canceled";
  const isReply = !!chain && chain.index > 0;
  const previous = isReply ? chain.parts[chain.index - 1] : undefined;
  // A part can't be revived or forced while the one it replies to is failed or canceled.
  const blocked = previous?.status === "failed" || previous?.status === "canceled";
  const canPublishNow = !previous || previous.status === "published";
  const hasOut = !isReply && !!chain?.parts.some((x) => x.status === "published" || x.status === "publishing");

  return (
    <div className={`p-3 sm:p-4 ${busy ? "opacity-60" : ""}`}>
      <div className="mb-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-sm">
        {!isReply && (
          <>
            <span className="font-semibold tabular-nums">{formatTime(p.scheduled_at)}</span>
            <span className="text-muted">@{p.account_username ?? p.account_id}</span>
          </>
        )}
        {chain && (
          <span className="text-xs text-muted">
            часть {chain.index + 1} из {chain.parts.length}
          </span>
        )}
        <StatusBadge status={p.status} />
        {p.attempts > 0 && p.status !== "published" && (
          <span className="text-xs text-muted">попыток: {p.attempts}</span>
        )}
        {p.published_at && p.status === "published" && (
          <span className="text-xs text-muted">опубл. {formatDateTime(p.published_at)}</span>
        )}
      </div>
      <p
        className={`text-sm break-words whitespace-pre-wrap ${!expanded && long ? "line-clamp-4" : ""} ${
          p.status === "canceled" ? "text-muted" : ""
        }`}
      >
        {p.text}
      </p>
      {long && (
        <button className="mt-0.5 text-xs text-muted hover:text-fg" onClick={() => setExpanded((v) => !v)}>
          {expanded ? "свернуть" : "показать полностью"}
        </button>
      )}
      {p.last_error && p.status !== "published" && (
        <p className="mt-1.5 text-xs break-words text-danger">{p.last_error}</p>
      )}
      <div className="mt-2 flex flex-wrap gap-1.5">
        {p.permalink && (
          <a href={p.permalink} target="_blank" rel="noopener noreferrer" className="btn btn-sm">
            Открыть в Threads ↗
          </a>
        )}
        {editable && !(blocked && p.status !== "scheduled") && (
          <button className="btn btn-sm" disabled={busy} onClick={onEdit}>
            Редактировать
          </button>
        )}
        {p.status === "scheduled" && (
          <>
            {canPublishNow && (
              <button className="btn btn-sm" disabled={busy} onClick={() => onAction("publish-now")}>
                Опубликовать сейчас
              </button>
            )}
            <button className="btn btn-sm" disabled={busy} onClick={() => onAction("cancel")}>
              Отменить
            </button>
          </>
        )}
        {p.status === "failed" && !blocked && (
          <button className="btn btn-sm" disabled={busy} onClick={() => onAction("retry")}>
            Повторить
          </button>
        )}
        {p.status !== "published" && p.status !== "publishing" && !hasOut && (
          <button className="btn btn-sm btn-danger" disabled={busy} onClick={() => onAction("delete")}>
            Удалить
          </button>
        )}
      </div>
    </div>
  );
}

function EditModal({
  post,
  accounts,
  onClose,
  onSaved,
}: {
  post: Post;
  accounts: Account[];
  onClose: () => void;
  onSaved: () => void;
}) {
  const [text, setText] = useState(post.text);
  const [time, setTime] = useState(() => toLocalInputValue(new Date(post.scheduled_at)));
  const [acc, setAcc] = useState(post.account_id);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const reschedules = post.status !== "scheduled";
  const isReply = post.root_id != null;
  const accountLocked =
    isReply || (post.replies.length > 0 && [post, ...post.replies].some((p) => p.status === "published" || p.status === "publishing"));

  async function save(e: React.FormEvent) {
    e.preventDefault();
    const d = fromLocalInputValue(time);
    const len = charCount(text.trim());
    if (acc == null) return setError("Выберите аккаунт");
    if (!d) return setError("Неверное время");
    if (len === 0) return setError("Пустой текст");
    if (len > MAX_POST_LENGTH) return setError(`Текст длиннее ${MAX_POST_LENGTH} символов`);
    const timeChanged = time !== toLocalInputValue(new Date(post.scheduled_at));
    // A waiting continuation keeps its (already passed) time while only its text changes.
    if ((timeChanged || reschedules) && d.getTime() < Date.now() - 60_000) return setError("Время в прошлом");

    const patch: Record<string, unknown> = {};
    if (text.trim() !== post.text) patch.text = text.trim();
    if (timeChanged || reschedules) patch.scheduled_at = d.toISOString();
    if (acc !== post.account_id) patch.account_id = acc;
    if (Object.keys(patch).length === 0) return onClose();

    setSaving(true);
    setError(null);
    try {
      await api(`/api/posts/${post.id}`, { method: "PATCH", json: patch });
      onSaved();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setSaving(false);
    }
  }

  const activeAccounts = accounts.filter((a) => a.is_active || a.id === post.account_id);

  return (
    <Modal title="Редактировать пост" onClose={onClose}>
      <form onSubmit={save} className="space-y-4">
        {reschedules && (
          <p className="rounded-lg bg-subtle px-3 py-2 text-xs text-muted">
            После сохранения пост снова станет запланированным.
          </p>
        )}
        <div className="grid gap-3 sm:grid-cols-2">
          <div>
            <label className="label" htmlFor="edit-acc">
              Аккаунт
            </label>
            <select
              id="edit-acc"
              className="input"
              disabled={accountLocked}
              value={acc ?? ""}
              onChange={(e) => setAcc(e.target.value ? Number(e.target.value) : null)}
            >
              {acc == null && <option value="">— аккаунт удалён, выберите —</option>}
              {activeAccounts.map((a) => (
                <option key={a.id} value={a.id}>
                  @{a.username}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label className="label" htmlFor="edit-time">
              Время
            </label>
            <input
              id="edit-time"
              type="datetime-local"
              className="input"
              disabled={isReply && !reschedules}
              value={time}
              onChange={(e) => setTime(e.target.value)}
            />
          </div>
        </div>
        <div>
          <div className="mb-1 flex items-center justify-between">
            <label className="label mb-0" htmlFor="edit-text">
              Текст
            </label>
            <CharCounter text={text} />
          </div>
          <textarea id="edit-text" className="input min-h-40" value={text} onChange={(e) => setText(e.target.value)} />
        </div>
        {error && <p className="text-sm text-danger">{error}</p>}
        <div className="flex justify-end gap-2">
          <button type="button" className="btn" onClick={onClose}>
            Отмена
          </button>
          <button type="submit" className="btn btn-primary" disabled={saving}>
            {saving ? "Сохранение…" : "Сохранить"}
          </button>
        </div>
      </form>
    </Modal>
  );
}
