"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { ApiError, api } from "@/lib/api";

export default function LoginPage() {
  const router = useRouter();
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api<{ authenticated: boolean }>("/api/me", { skipAuthRedirect: true })
      .then((r) => r.authenticated && router.replace("/queue"))
      .catch(() => {});
  }, [router]);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!password) return;
    setBusy(true);
    setError(null);
    try {
      await api("/api/login", { method: "POST", json: { password }, skipAuthRedirect: true });
      router.replace("/queue");
      router.refresh();
    } catch (err) {
      setError(
        err instanceof ApiError && (err.status === 401 || err.status === 403)
          ? "Неверный пароль"
          : err instanceof Error
            ? err.message
            : "Ошибка входа",
      );
      setBusy(false);
    }
  }

  return (
    <div className="flex min-h-[70dvh] items-center justify-center">
      <form onSubmit={submit} className="card w-full max-w-sm p-6">
        <h1 className="mb-1 text-lg font-semibold">Threads Poster</h1>
        <p className="mb-5 text-sm text-muted">Введите пароль для входа</p>
        <label htmlFor="password" className="label">
          Пароль
        </label>
        <input
          id="password"
          type="password"
          autoComplete="current-password"
          autoFocus
          className="input"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
        />
        {error && <p className="mt-2 text-sm text-danger">{error}</p>}
        <button type="submit" className="btn btn-primary mt-4 w-full py-2" disabled={busy || !password}>
          {busy ? "Вход…" : "Войти"}
        </button>
      </form>
    </div>
  );
}
