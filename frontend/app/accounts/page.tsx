"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useState } from "react";
import { Banner } from "@/components/Banner";
import { type Account, type AccountLimit, api } from "@/lib/api";
import { daysUntil, formatDate, plural } from "@/lib/format";

export default function AccountsPage() {
  return (
    <Suspense>
      <Accounts />
    </Suspense>
  );
}

function Accounts() {
  const router = useRouter();
  const params = useSearchParams();
  const [connected, setConnected] = useState<string | null>(null);
  const [oauthError, setOauthError] = useState<string | null>(null);
  const [accounts, setAccounts] = useState<Account[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const c = params.get("connected");
    const e = params.get("error");
    if (c || e) {
      setConnected(c);
      setOauthError(e);
      router.replace("/accounts", { scroll: false });
    }
  }, [params, router]);

  const load = useCallback(async () => {
    try {
      setAccounts(await api<Account[]>("/api/accounts"));
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  async function disconnect(a: Account) {
    if (!confirm(`Отключить @${a.username}? Его запланированные посты будут отменены.`)) return;
    try {
      await api(`/api/accounts/${a.id}`, { method: "DELETE" });
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  return (
    <div>
      <div className="mb-5 flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-xl font-semibold">Аккаунты</h1>
        {/* Plain link: the backend answers with a 302 to threads.net */}
        <a href="/api/auth/threads/start" className="btn btn-primary">
          + Подключить аккаунт Threads
        </a>
      </div>

      {connected && (
        <Banner kind="ok" onClose={() => setConnected(null)}>
          Аккаунт <b>@{connected}</b> подключён.
        </Banner>
      )}
      {oauthError && (
        <Banner kind="error" onClose={() => setOauthError(null)}>
          Не удалось подключить аккаунт: {oauthError}
        </Banner>
      )}
      {error && <Banner kind="error">{error}</Banner>}

      <p className="mb-5 text-sm text-muted">
        Аккаунт должен быть добавлен в приложение Meta как <b>Threads Tester</b> и принять приглашение (Threads →
        Настройки → Аккаунт → Сайты и приложения → Приглашения), иначе авторизация не пройдёт.
      </p>

      {accounts === null && !error && <p className="text-sm text-muted">Загрузка…</p>}
      {accounts?.length === 0 && (
        <div className="card p-8 text-center text-sm text-muted">Пока нет подключённых аккаунтов.</div>
      )}

      <div className="grid gap-3 sm:grid-cols-2">
        {accounts?.map((a) => <AccountCard key={a.id} account={a} onDisconnect={() => disconnect(a)} />)}
      </div>
    </div>
  );
}

function AccountCard({ account: a, onDisconnect }: { account: Account; onDisconnect: () => void }) {
  const [limit, setLimit] = useState<AccountLimit | null>(null);
  const [limitError, setLimitError] = useState(false);

  useEffect(() => {
    if (!a.is_active) return;
    api<AccountLimit>(`/api/accounts/${a.id}/limit`)
      .then(setLimit)
      .catch(() => setLimitError(true));
  }, [a.id, a.is_active]);

  const days = a.token_expires_at ? daysUntil(a.token_expires_at) : null;
  const tokenTone = days === null ? "text-muted" : days < 0 ? "text-danger" : days < 7 ? "text-warn" : "text-muted";

  return (
    <div className="card flex flex-col gap-3 p-4">
      <div className="flex items-center gap-3">
        {a.avatar_url ? (
          // eslint-disable-next-line @next/next/no-img-element
          <img src={a.avatar_url} alt="" className="size-11 shrink-0 rounded-full bg-subtle object-cover" />
        ) : (
          <div className="flex size-11 shrink-0 items-center justify-center rounded-full bg-subtle text-sm font-semibold text-muted">
            {a.username.slice(0, 1).toUpperCase()}
          </div>
        )}
        <div className="min-w-0 flex-1">
          <div className="truncate font-medium">@{a.username}</div>
          {a.name && <div className="truncate text-sm text-muted">{a.name}</div>}
        </div>
        {!a.is_active && (
          <span className="rounded-full bg-danger/12 px-2 py-0.5 text-xs font-medium text-danger">неактивен</span>
        )}
      </div>

      <dl className="grid grid-cols-3 gap-2 text-center">
        <Stat label="в очереди" value={a.stats.scheduled} />
        <Stat label="опубликовано" value={a.stats.published} />
        <Stat label="ошибок" value={a.stats.failed} danger={a.stats.failed > 0} />
      </dl>

      <div className="space-y-1 text-sm">
        <div className={tokenTone}>
          Токен:{" "}
          {a.token_expires_at && days !== null
            ? days < 0
              ? `истёк ${formatDate(a.token_expires_at)}`
              : `до ${formatDate(a.token_expires_at)} (${days} ${plural(days, "день", "дня", "дней")})`
            : "—"}
        </div>
        <div className="text-muted">
          Квота за 24 ч:{" "}
          {limit ? (
            <span
              className={
                limit.quota_usage != null && limit.quota_total != null && limit.quota_usage >= limit.quota_total
                  ? "text-danger"
                  : ""
              }
            >
              {limit.quota_usage ?? "?"} / {limit.quota_total ?? "?"}
            </span>
          ) : limitError ? (
            "недоступна"
          ) : a.is_active ? (
            "…"
          ) : (
            "—"
          )}
        </div>
        {a.last_error && <div className="break-words text-danger">Ошибка: {a.last_error}</div>}
      </div>

      <div className="mt-auto flex justify-end">
        <button className="btn btn-sm btn-danger" onClick={onDisconnect}>
          Отключить
        </button>
      </div>
    </div>
  );
}

function Stat({ label, value, danger }: { label: string; value: number; danger?: boolean }) {
  return (
    <div className="rounded-lg bg-subtle px-2 py-2">
      <dd className={`text-lg font-semibold tabular-nums ${danger ? "text-danger" : ""}`}>{value}</dd>
      <dt className="text-xs text-muted">{label}</dt>
    </div>
  );
}
