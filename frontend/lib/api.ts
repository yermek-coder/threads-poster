export type PostStatus = "scheduled" | "publishing" | "published" | "failed" | "canceled";

export interface Account {
  id: number;
  username: string;
  name: string | null;
  avatar_url: string | null;
  token_expires_at: string | null;
  is_active: boolean;
  last_error: string | null;
  scopes?: string | null;
  stats: { scheduled: number; published: number; failed: number };
}

export interface AccountLimit {
  quota_usage: number | null;
  quota_total: number | null;
}

export interface Post {
  id: number;
  /** Set on continuations of a reply chain. */
  root_id: number | null;
  position: number;
  /** Continuations, filled on root posts. */
  replies: Post[];
  /** null once the account was disconnected (posts keep their history). */
  account_id: number | null;
  account_username: string | null;
  text: string;
  scheduled_at: string;
  status: PostStatus;
  attempts: number;
  last_error: string | null;
  permalink: string | null;
  published_at: string | null;
  batch_id: string | null;
  created_at: string;
}

export interface PostList {
  items: Post[];
  total: number;
}

export type ParsedPostStatus = "pending" | "accepted" | "rejected_stage1" | "rejected_ai" | "error";

export interface TopicCriterion {
  name: string;
  description: string;
}

export interface ParseTopic {
  id: number;
  name: string;
  account_id: number | null;
  account_username: string | null;
  queries: string[];
  search_type: "RECENT" | "TOP";
  is_active: boolean;
  interval_minutes: number;
  quiet_start_hour: number | null;
  quiet_end_hour: number | null;
  min_length: number;
  allow_quote_posts: boolean;
  stop_words: string[];
  reference_text: string;
  embedding_threshold: number;
  ai_enabled: boolean;
  ai_prompt: string;
  ai_criteria: TopicCriterion[];
  last_run_at: string | null;
  next_run_at: string | null;
  last_status: string | null;
  last_error: string | null;
  last_run_stats: Record<string, number> | null;
  stats: {
    pending: number;
    accepted: number;
    rejected_stage1: number;
    rejected_ai: number;
    error: number;
  };
  is_running: boolean;
  created_at: string;
}

export interface ParsedPost {
  id: number;
  topic_id: number;
  topic_name: string | null;
  threads_post_id: string;
  author_username: string | null;
  text: string;
  permalink: string | null;
  media_type: string | null;
  is_reply: boolean;
  is_quote_post: boolean;
  post_timestamp: string | null;
  matched_query: string | null;
  status: ParsedPostStatus;
  stage1_reason: string | null;
  embedding_score: number | null;
  ai_is_relevant: boolean | null;
  ai_score: number | null;
  ai_criteria_scores: Record<string, number> | null;
  ai_intent: string | null;
  ai_reasoning: string | null;
  created_at: string;
}

export interface ParsedPostList {
  items: ParsedPost[];
  total: number;
  intents: string[];
}

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
    public body: unknown,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

type UnauthorizedHandler = () => void;
let onUnauthorized: UnauthorizedHandler = () => {
  if (typeof window !== "undefined" && window.location.pathname !== "/login") {
    window.location.assign("/login");
  }
};

/** Registered by <AuthWatcher/> so that 401 → router.push("/login"). */
export function setUnauthorizedHandler(fn: UnauthorizedHandler) {
  onUnauthorized = fn;
}

function messageFrom(body: unknown, status: number): string {
  if (body && typeof body === "object") {
    const b = body as Record<string, unknown>;
    if (typeof b.detail === "string") return b.detail;
    if (typeof b.error === "string") return b.error;
    if (typeof b.message === "string") return b.message;
    if (Array.isArray(b.detail)) {
      const msgs = b.detail
        .map((d) => (d && typeof d === "object" ? ((d as Record<string, unknown>).msg ?? (d as Record<string, unknown>).error) : null))
        .filter((m): m is string => typeof m === "string");
      if (msgs.length) return msgs.join("; ");
    }
  }
  if (status === 429) return "Слишком много попыток, попробуйте позже";
  if (status >= 500) return `Ошибка сервера (${status})`;
  return `Ошибка запроса (${status})`;
}

/** Fetch wrapper for same-origin `/api/*`. Throws ApiError on non-2xx; on 401 redirects to /login. */
export async function api<T = unknown>(
  path: string,
  init: Omit<RequestInit, "body"> & { json?: unknown; skipAuthRedirect?: boolean } = {},
): Promise<T> {
  const { json, skipAuthRedirect, headers, ...rest } = init;
  let res: Response;
  try {
    res = await fetch(path.startsWith("/api") ? path : `/api${path}`, {
      credentials: "same-origin",
      cache: "no-store",
      ...rest,
      headers: {
        Accept: "application/json",
        ...(json !== undefined ? { "Content-Type": "application/json" } : {}),
        ...headers,
      },
      body: json !== undefined ? JSON.stringify(json) : undefined,
    });
  } catch {
    throw new ApiError(0, "Нет связи с сервером", null);
  }

  const text = await res.text();
  let body: unknown = null;
  if (text) {
    try {
      body = JSON.parse(text);
    } catch {
      body = text;
    }
  }

  if (res.status === 401 && !skipAuthRedirect) {
    onUnauthorized();
    throw new ApiError(401, "Требуется вход", body);
  }
  if (!res.ok) throw new ApiError(res.status, messageFrom(body, res.status), body);
  return body as T;
}

/**
 * Extract per-row errors from a 422 of `POST /posts/bulk`.
 * Supports `{detail:[{index,error}]}`, `{errors:[{index,error}]}`, a bare array,
 * and FastAPI validation errors (`loc: ["body","posts",i,...]`).
 */
export function extractIndexErrors(body: unknown): { index: number; error: string }[] {
  const out: { index: number; error: string }[] = [];
  const visit = (list: unknown) => {
    if (!Array.isArray(list)) return;
    for (const item of list) {
      if (!item || typeof item !== "object") continue;
      const it = item as Record<string, unknown>;
      if (typeof it.index === "number") {
        out.push({ index: it.index, error: String(it.error ?? it.msg ?? it.message ?? "ошибка") });
      } else if (Array.isArray(it.loc)) {
        const i = it.loc.findIndex((x) => x === "posts");
        const idx = i >= 0 ? it.loc[i + 1] : undefined;
        if (typeof idx === "number") out.push({ index: idx, error: String(it.msg ?? "ошибка") });
      }
    }
  };
  if (Array.isArray(body)) visit(body);
  else if (body && typeof body === "object") {
    const b = body as Record<string, unknown>;
    visit(b.errors);
    visit(b.detail);
    if (b.detail && typeof b.detail === "object" && !Array.isArray(b.detail)) {
      visit((b.detail as Record<string, unknown>).errors);
    }
  }
  return out;
}
