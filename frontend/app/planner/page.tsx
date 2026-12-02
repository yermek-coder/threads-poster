"use client";

import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import { Banner } from "@/components/Banner";
import { CharCounter } from "@/components/CharCounter";
import { type Account, ApiError, api, extractIndexErrors } from "@/lib/api";
import { formatDateTime, plural } from "@/lib/format";
import {
  type DraftRow,
  type PlanWarning,
  type SeparatorMode,
  MAX_PARTS,
  MAX_POST_LENGTH,
  autoSplit,
  charCount,
  fromLocalInputValue,
  planPosts,
  splitParts,
  toBulkPayload,
  toLocalInputValue,
  validateRows,
} from "@/lib/planner";

/** A preview row keeps every subpost in its own field; `+++` is only the text form of the same thing. */
type Row = Omit<DraftRow, "text"> & { key: number; parts: string[] };
type AccountMode = "single" | "rotate";

const joinParts = (parts: string[]) => parts.join("\n+++\n");
const toDraft = (r: Row): DraftRow => ({ accountId: r.accountId, time: r.time, text: joinParts(r.parts) });

const DRAFT_KEY = "planner:draft";

function defaultStart(): string {
  const d = new Date(Date.now() + 10 * 60_000);
  d.setMinutes(Math.ceil(d.getMinutes() / 5) * 5, 0, 0);
  return toLocalInputValue(d);
}

let keySeq = 0;

export default function PlannerPage() {
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [loadError, setLoadError] = useState<string | null>(null);

  const [input, setInput] = useState("");
  const [mode, setMode] = useState<SeparatorMode>("dashes");
  const [accountMode, setAccountMode] = useState<AccountMode>("single");
  const [singleId, setSingleId] = useState<number | null>(null);
  const [rotateIds, setRotateIds] = useState<number[]>([]);
  const [start, setStart] = useState("");
  const [interval, setIntervalMin] = useState("60");
  const [jitter, setJitter] = useState("0");

  const [rows, setRows] = useState<Row[] | null>(null);
  const [warnings, setWarnings] = useState<PlanWarning[]>([]);
  const [rowErrors, setRowErrors] = useState<Map<number, string>>(new Map());
  const [formError, setFormError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [success, setSuccess] = useState<number | null>(null);

  useEffect(() => {
    setStart(defaultStart());
    try {
      const saved = localStorage.getItem(DRAFT_KEY);
      if (saved) setInput(saved);
    } catch {
      /* storage unavailable */
    }
    api<Account[]>("/api/accounts")
      .then((list) => {
        const active = list.filter((a) => a.is_active);
        setAccounts(active);
        if (active[0]) setSingleId(active[0].id);
        setRotateIds(active.map((a) => a.id));
      })
      .catch((e: unknown) => setLoadError(e instanceof Error ? e.message : String(e)));
  }, []);

  useEffect(() => {
    try {
      if (input) localStorage.setItem(DRAFT_KEY, input);
      else localStorage.removeItem(DRAFT_KEY);
    } catch {
      /* storage unavailable */
    }
  }, [input]);

  const selectedIds = accountMode === "single" ? (singleId != null ? [singleId] : []) : rotateIds;

  function preview() {
    setFormError(null);
    setSuccess(null);
    setRowErrors(new Map());
    const startDate = fromLocalInputValue(start);
    if (!startDate) return setFormError("Укажите время начала");
    if (selectedIds.length === 0) return setFormError("Выберите хотя бы один аккаунт");
    const { posts, warnings } = planPosts(input, {
      mode,
      start: startDate,
      intervalMin: Number(interval) || 0,
      jitterMin: Number(jitter) || 0,
      accountIds: selectedIds,
    });
    setWarnings(warnings);
    if (posts.length === 0) {
      setRows(null);
      return setFormError("Не найдено ни одного поста");
    }
    setRows(
      posts.map((p) => ({
        key: ++keySeq,
        accountId: p.accountId,
        time: toLocalInputValue(p.scheduledAt),
        parts: splitParts(p.text),
      })),
    );
  }

  function updateRow(key: number, patch: Partial<Row>) {
    setRows((rs) => rs?.map((r) => (r.key === key ? { ...r, ...patch } : r)) ?? null);
  }

  function removeRow(key: number) {
    setRows((rs) => {
      const next = rs?.filter((r) => r.key !== key) ?? null;
      return next && next.length ? next : null;
    });
    setRowErrors(new Map());
  }

  function sortByTime() {
    setRows((rs) => (rs ? [...rs].sort((a, b) => a.time.localeCompare(b.time)) : rs));
    setRowErrors(new Map());
  }

  async function submit() {
    if (!rows) return;
    setFormError(null);
    const drafts = rows.map(toDraft);
    const errs = validateRows(drafts);
    if (errs.length) {
      setRowErrors(new Map(errs.map((e) => [e.index, e.error])));
      return setFormError(`Исправьте ${errs.length} ${plural(errs.length, "строку", "строки", "строк")}`);
    }
    setSubmitting(true);
    try {
      await api("/api/posts/bulk", { method: "POST", json: toBulkPayload(drafts) });
      setSuccess(rows.length);
      setRows(null);
      setWarnings([]);
      setInput("");
      setRowErrors(new Map());
    } catch (e) {
      if (e instanceof ApiError && e.status === 422) {
        const list = extractIndexErrors(e.body);
        if (list.length) {
          const m = new Map<number, string>();
          for (const it of list) m.set(it.index, m.has(it.index) ? `${m.get(it.index)}; ${it.error}` : it.error);
          setRowErrors(m);
          setFormError("Сервер отклонил пакет — ничего не создано. Исправьте отмеченные строки.");
        } else setFormError(e.message);
      } else setFormError(e instanceof Error ? e.message : String(e));
    } finally {
      setSubmitting(false);
    }
  }

  const summary = useMemo(() => {
    if (!rows?.length) return null;
    const times = rows.map((r) => fromLocalInputValue(r.time)).filter((d): d is Date => !!d);
    if (!times.length) return null;
    const min = new Date(Math.min(...times.map((t) => t.getTime())));
    const max = new Date(Math.max(...times.map((t) => t.getTime())));
    return `${rows.length} ${plural(rows.length, "пост", "поста", "постов")} · ${formatDateTime(min.toISOString())} — ${formatDateTime(max.toISOString())}`;
  }, [rows]);

  const blockCount = useMemo(() => planPostsCount(input, mode), [input, mode]);
  const nowMs = Date.now();

  return (
    <div>
      <h1 className="mb-5 text-xl font-semibold">Планер</h1>

      {loadError && <Banner kind="error">{loadError}</Banner>}
      {success != null && (
        <Banner kind="ok" onClose={() => setSuccess(null)}>
          В очередь добавлено {success} {plural(success, "пост", "поста", "постов")}.{" "}
          <Link href="/queue" className="underline">
            Открыть очередь
          </Link>
        </Banner>
      )}
      {!loadError && accounts.length === 0 && (
        <Banner kind="info">
          Нет активных аккаунтов.{" "}
          <Link href="/accounts" className="underline">
            Подключите аккаунт
          </Link>
          , чтобы планировать посты.
        </Banner>
      )}

      <section className="card space-y-5 p-4 sm:p-5">
        <div>
          <div className="mb-1 flex flex-wrap items-end justify-between gap-2">
            <label htmlFor="bulk" className="label mb-0">
              Тексты постов
            </label>
            <div className="flex gap-1 rounded-lg bg-subtle p-0.5 text-xs">
              {(
                [
                  ["dashes", "Разделитель ---"],
                  ["blank", "Пустая строка"],
                ] as const
              ).map(([v, label]) => (
                <button
                  key={v}
                  type="button"
                  onClick={() => setMode(v)}
                  className={`rounded-md px-2 py-1 ${mode === v ? "bg-card font-medium shadow-sm" : "text-muted"}`}
                >
                  {label}
                </button>
              ))}
            </div>
          </div>
          <textarea
            id="bulk"
            className="input min-h-56 font-mono text-[13px] leading-relaxed"
            value={input}
            onChange={(e) => setInput(e.target.value)}
            placeholder={
              mode === "dashes"
                ? "Первый пост\n---\n@2026-12-01 10:30\nПост с точным временем\n---\nТретий пост"
                : "Первый пост\n\n@2026-12-01 10:30\nПост с точным временем\n\nТретий пост"
            }
          />
          <p className="mt-1 text-xs text-muted">
            {mode === "dashes" ? "Посты разделяются строкой ---." : "Посты разделяются пустой строкой."} Строка{" "}
            <code className="rounded bg-subtle px-1">@ГГГГ-ММ-ДД ЧЧ:ММ</code> в начале поста задаёт точное время (ваш
            часовой пояс). Строка <code className="rounded bg-subtle px-1">+++</code> делит пост на цепочку: следующая
            часть публикуется ответом на предыдущую. Тексты длиннее {MAX_POST_LENGTH} символов делятся сами. Найдено
            блоков: {blockCount}.
          </p>
        </div>

        <div>
          <span className="label">Аккаунты</span>
          <div className="mb-2 flex flex-wrap gap-4 text-sm">
            <label className="flex items-center gap-2">
              <input type="radio" checked={accountMode === "single"} onChange={() => setAccountMode("single")} />
              Один аккаунт
            </label>
            <label className="flex items-center gap-2">
              <input type="radio" checked={accountMode === "rotate"} onChange={() => setAccountMode("rotate")} />
              Чередовать между выбранными
            </label>
          </div>
          {accountMode === "single" ? (
            <select
              className="input sm:max-w-xs"
              value={singleId ?? ""}
              onChange={(e) => setSingleId(e.target.value ? Number(e.target.value) : null)}
            >
              {accounts.length === 0 && <option value="">—</option>}
              {accounts.map((a) => (
                <option key={a.id} value={a.id}>
                  @{a.username}
                </option>
              ))}
            </select>
          ) : (
            <div className="flex flex-wrap gap-2">
              {accounts.map((a) => {
                const on = rotateIds.includes(a.id);
                return (
                  <label
                    key={a.id}
                    className={`flex cursor-pointer items-center gap-2 rounded-lg border px-3 py-1.5 text-sm ${
                      on ? "border-accent bg-accent/8" : "border-border"
                    }`}
                  >
                    <input
                      type="checkbox"
                      checked={on}
                      onChange={() =>
                        setRotateIds((ids) =>
                          on ? ids.filter((x) => x !== a.id) : accounts.map((x) => x.id).filter((x) => x === a.id || ids.includes(x)),
                        )
                      }
                    />
                    @{a.username}
                  </label>
                );
              })}
            </div>
          )}
        </div>

        <div className="grid gap-3 sm:grid-cols-[minmax(0,1.4fr)_1fr_1fr]">
          <div>
            <label htmlFor="start" className="label">
              Начало
            </label>
            <input id="start" type="datetime-local" className="input" value={start} onChange={(e) => setStart(e.target.value)} />
          </div>
          <div>
            <label htmlFor="interval" className="label">
              Интервал, мин
            </label>
            <input
              id="interval"
              type="number"
              min={0}
              inputMode="numeric"
              className="input"
              value={interval}
              onChange={(e) => setIntervalMin(e.target.value)}
            />
          </div>
          <div>
            <label htmlFor="jitter" className="label">
              Разброс ±, мин
            </label>
            <input
              id="jitter"
              type="number"
              min={0}
              inputMode="numeric"
              className="input"
              value={jitter}
              onChange={(e) => setJitter(e.target.value)}
            />
          </div>
        </div>

        <div className="flex items-center gap-3">
          <button type="button" className="btn btn-primary" onClick={preview} disabled={!input.trim()}>
            Предпросмотр
          </button>
          {rows && <span className="text-xs text-muted">Повторный предпросмотр перезапишет правки в таблице</span>}
        </div>
      </section>

      {formError && (
        <div className="mt-4">
          <Banner kind="error">{formError}</Banner>
        </div>
      )}

      {warnings.length > 0 && (
        <div className="mt-4">
          <Banner kind="info">
            <ul className="list-inside list-disc">
              {warnings.map((w, i) => (
                <li key={i}>
                  Блок {w.block + 1}: {w.message}
                </li>
              ))}
            </ul>
          </Banner>
        </div>
      )}

      {rows && (
        <section className="mt-6">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <h2 className="font-semibold">Предпросмотр</h2>
            <div className="flex items-center gap-3">
              {summary && <span className="text-xs text-muted">{summary}</span>}
              <button className="btn btn-sm" onClick={sortByTime}>
                Сортировать по времени
              </button>
            </div>
          </div>

          <div className="space-y-2">
            {rows.map((r, i) => {
              const err = rowErrors.get(i);
              const d = fromLocalInputValue(r.time);
              const past = d ? d.getTime() < nowMs - 60_000 : false;
              const over = r.parts.some((p) => charCount(p) > MAX_POST_LENGTH);
              const setPart = (n: number, value: string) =>
                updateRow(r.key, { parts: r.parts.map((p, j) => (j === n ? value : p)) });
              return (
                <div key={r.key} className={`card p-3 ${err ? "border-danger" : ""}`}>
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="w-7 text-sm font-medium text-muted tabular-nums">{i + 1}</span>
                    <select
                      className="input w-auto min-w-36 flex-1 py-1.5 sm:flex-none"
                      value={r.accountId ?? ""}
                      onChange={(e) => updateRow(r.key, { accountId: e.target.value ? Number(e.target.value) : null })}
                      aria-label="Аккаунт"
                    >
                      <option value="">— аккаунт —</option>
                      {accounts.map((a) => (
                        <option key={a.id} value={a.id}>
                          @{a.username}
                        </option>
                      ))}
                    </select>
                    <input
                      type="datetime-local"
                      className={`input w-auto flex-1 py-1.5 sm:flex-none ${past ? "border-danger text-danger" : ""}`}
                      value={r.time}
                      onChange={(e) => updateRow(r.key, { time: e.target.value })}
                      aria-label="Время"
                    />
                    <span className="ml-auto flex items-center gap-3">
                      <button
                        className="text-sm text-muted hover:text-danger"
                        onClick={() => removeRow(r.key)}
                        aria-label="Удалить строку"
                        title="Удалить строку"
                      >
                        ✕
                      </button>
                    </span>
                  </div>
                  {r.parts.map((part, n) => (
                    <div key={n} className={`mt-2 ${n > 0 ? "ml-4 border-l-2 border-border pl-3 sm:ml-7" : ""}`}>
                      <div className="mb-1 flex items-center gap-3">
                        {n > 0 && <span className="text-xs text-muted">подпост {n}</span>}
                        <span className="ml-auto">
                          <CharCounter text={part} />
                        </span>
                        {n > 0 && (
                          <button
                            type="button"
                            className="text-xs text-muted hover:text-danger"
                            onClick={() => updateRow(r.key, { parts: r.parts.filter((_, j) => j !== n) })}
                          >
                            убрать
                          </button>
                        )}
                      </div>
                      <textarea
                        className={`input min-h-20 ${charCount(part) > MAX_POST_LENGTH ? "border-danger" : ""}`}
                        rows={Math.min(10, Math.max(3, part.split("\n").length + 1))}
                        value={part}
                        onChange={(e) => setPart(n, e.target.value)}
                        aria-label={n > 0 ? `Подпост ${n} поста ${i + 1}` : `Текст поста ${i + 1}`}
                      />
                    </div>
                  ))}
                  <div className="mt-2 flex flex-wrap gap-2">
                    {r.parts.length < MAX_PARTS && (
                      <button type="button" className="btn btn-sm" onClick={() => updateRow(r.key, { parts: [...r.parts, ""] })}>
                        + подпост
                      </button>
                    )}
                    {over && (
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => updateRow(r.key, { parts: splitParts(autoSplit(joinParts(r.parts))) })}
                      >
                        Разбить длинный текст
                      </button>
                    )}
                  </div>
                  {err && <p className="mt-1 text-sm text-danger">{err}</p>}
                </div>
              );
            })}
          </div>

          <div className="sticky bottom-0 mt-4 flex justify-end border-t border-border bg-bg/90 py-3 backdrop-blur">
            <button className="btn btn-primary px-4 py-2" onClick={submit} disabled={submitting}>
              {submitting ? "Отправка…" : `Поставить в очередь (${rows.length})`}
            </button>
          </div>
        </section>
      )}
    </div>
  );
}

function planPostsCount(input: string, mode: SeparatorMode): number {
  if (!input.trim()) return 0;
  return planPosts(input, { mode, start: new Date(0), intervalMin: 0, jitterMin: 0, accountIds: [] }).posts.length;
}
