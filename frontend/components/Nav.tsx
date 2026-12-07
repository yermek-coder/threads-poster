"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { api, setUnauthorizedHandler } from "@/lib/api";

const LINKS = [
  { href: "/queue", label: "Очередь" },
  { href: "/planner", label: "Планер" },
  { href: "/parser", label: "Парсер" },
  { href: "/accounts", label: "Аккаунты" },
];

export function Nav() {
  const pathname = usePathname();
  const router = useRouter();
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    setUnauthorizedHandler(() => {
      if (window.location.pathname !== "/login") router.push("/login");
    });
  }, [router]);

  if (pathname === "/login") return null;

  async function logout() {
    setBusy(true);
    try {
      await api("/api/logout", { method: "POST", skipAuthRedirect: true });
    } catch {
      /* ignore */
    }
    router.push("/login");
    router.refresh();
  }

  return (
    <header className="sticky top-0 z-30 border-b border-border bg-bg/85 backdrop-blur">
      <div className="mx-auto flex h-14 w-full max-w-5xl items-center gap-1 px-4">
        <span className="mr-3 hidden text-sm font-semibold tracking-tight sm:inline">Threads Poster</span>
        <nav className="flex flex-1 items-center gap-1 overflow-x-auto">
          {LINKS.map((l) => {
            const active = pathname === l.href || pathname.startsWith(`${l.href}/`);
            return (
              <Link
                key={l.href}
                href={l.href}
                className={`rounded-lg px-3 py-1.5 text-sm whitespace-nowrap transition-colors ${
                  active ? "bg-subtle font-medium text-fg" : "text-muted hover:text-fg"
                }`}
              >
                {l.label}
              </Link>
            );
          })}
        </nav>
        <button onClick={logout} disabled={busy} className="rounded-lg px-3 py-1.5 text-sm text-muted hover:text-fg">
          Выйти
        </button>
      </div>
    </header>
  );
}
