/**
 * Pure planner logic: split bulk text into posts, extract optional `@YYYY-MM-DD HH:MM`
 * time lines, compute schedule (start + interval ± jitter) and distribute posts
 * round-robin across accounts. All "wall clock" values are in the browser's local
 * timezone; conversion to ISO UTC happens in `toBulkPayload`.
 */

export const MAX_POST_LENGTH = 500;
export const MAX_PARTS = 25;
/** A `+++` line splits one post into a reply chain. */
const PART_LINE = /^\s*\+{3,}\s*$/m;
const PART_JOIN = "\n+++\n";

export type SeparatorMode = "dashes" | "blank";

export interface ParsedBlock {
  text: string;
  /** Exact time from a leading `@YYYY-MM-DD HH:MM` line (local time), if present and valid. */
  explicitTime: Date | null;
  /** Set when the block had a time line that could not be parsed. */
  timeError: string | null;
}

export interface PlanOptions {
  mode: SeparatorMode;
  /** First auto-scheduled post time (local). Seconds are dropped. */
  start: Date;
  /** Minutes between consecutive auto-scheduled posts. */
  intervalMin: number;
  /** Random spread ±N minutes applied to auto-scheduled posts. */
  jitterMin: number;
  /** Accounts to rotate over (round-robin by post index). Empty → accountId null. */
  accountIds: number[];
  /** Injectable RNG in [0, 1) for tests. */
  random?: () => number;
}

export interface PlannedPost {
  text: string;
  accountId: number | null;
  scheduledAt: Date;
  explicit: boolean;
}

export interface PlanWarning {
  /** 0-based index of the source block. */
  block: number;
  message: string;
}

export interface PlanResult {
  posts: PlannedPost[];
  warnings: PlanWarning[];
}

const MINUTE = 60_000;
const SEPARATOR_LINE = /^\s*-{3,}\s*$/;
const TIME_LINE_PREFIX = /^@\s*\d{4}-\d{1,2}-\d{1,2}/;
const TIME_LINE = /^@\s*(\d{4})-(\d{1,2})-(\d{1,2})(?:[ T]+(\d{1,2}):(\d{2}))\s*$/;

export function normalizeNewlines(s: string): string {
  return s.replace(/\r\n?/g, "\n");
}

/** Split raw input into trimmed, non-empty blocks. */
export function splitBlocks(input: string, mode: SeparatorMode): string[] {
  const text = normalizeNewlines(input);
  let parts: string[];
  if (mode === "dashes") {
    parts = [];
    let cur: string[] = [];
    for (const line of text.split("\n")) {
      if (SEPARATOR_LINE.test(line)) {
        parts.push(cur.join("\n"));
        cur = [];
      } else {
        cur.push(line);
      }
    }
    parts.push(cur.join("\n"));
  } else {
    // One or more empty (whitespace-only) lines separate posts.
    parts = text.split(/\n[ \t]*\n(?:[ \t]*\n)*/);
  }
  return parts.map((p) => p.trim()).filter((p) => p.length > 0);
}

/** Build a local Date from components, or null if they don't form a real date/time. */
export function makeLocalDate(y: number, mo: number, d: number, h: number, mi: number): Date | null {
  if (mo < 1 || mo > 12 || d < 1 || d > 31 || h < 0 || h > 23 || mi < 0 || mi > 59) return null;
  const date = new Date(y, mo - 1, d, h, mi, 0, 0);
  if (date.getFullYear() !== y || date.getMonth() !== mo - 1 || date.getDate() !== d) return null;
  return date;
}

/** Parse one block: optional leading `@YYYY-MM-DD HH:MM` line + post text. */
export function parseBlock(block: string): ParsedBlock {
  const lines = normalizeNewlines(block).split("\n");
  const first = (lines[0] ?? "").trim();
  if (!TIME_LINE_PREFIX.test(first)) {
    return { text: block.trim(), explicitTime: null, timeError: null };
  }
  const rest = lines.slice(1).join("\n").trim();
  const m = TIME_LINE.exec(first);
  const date = m
    ? makeLocalDate(Number(m[1]), Number(m[2]), Number(m[3]), Number(m[4]), Number(m[5]))
    : null;
  if (!date) {
    return {
      text: rest,
      explicitTime: null,
      timeError: `Не удалось разобрать время «${first}» (ожидается @ГГГГ-ММ-ДД ЧЧ:ММ) — время рассчитано автоматически`,
    };
  }
  return { text: rest, explicitTime: date, timeError: null };
}

function floorToMinute(d: Date): Date {
  const r = new Date(d.getTime());
  r.setSeconds(0, 0);
  return r;
}

/**
 * Plan posts. Auto times: k-th auto post (k = 0,1,2… counting only posts without
 * an explicit time) gets `start + k*interval ± jitter`, never earlier than `start`.
 * Accounts are assigned round-robin by post index (explicit-time posts included).
 */
export function planPosts(input: string, opts: PlanOptions): PlanResult {
  const random = opts.random ?? Math.random;
  const start = floorToMinute(opts.start);
  const interval = Math.max(0, Number.isFinite(opts.intervalMin) ? opts.intervalMin : 0);
  const jitter = Math.max(0, Number.isFinite(opts.jitterMin) ? Math.floor(opts.jitterMin) : 0);
  const accounts = opts.accountIds;

  const posts: PlannedPost[] = [];
  const warnings: PlanWarning[] = [];
  let autoIndex = 0;

  splitBlocks(input, opts.mode).forEach((block, blockIndex) => {
    const parsed = parseBlock(block);
    if (parsed.timeError) warnings.push({ block: blockIndex, message: parsed.timeError });
    if (splitParts(parsed.text).length === 0) {
      warnings.push({ block: blockIndex, message: "Пустой пост пропущен" });
      return;
    }

    let scheduledAt: Date;
    if (parsed.explicitTime) {
      scheduledAt = parsed.explicitTime;
    } else {
      const base = start.getTime() + Math.round(autoIndex * interval * MINUTE);
      const offsetMin = jitter > 0 ? Math.round((random() * 2 - 1) * jitter) : 0;
      scheduledAt = new Date(Math.max(start.getTime(), base + offsetMin * MINUTE));
      autoIndex += 1;
    }

    const accountId = accounts.length > 0 ? (accounts[posts.length % accounts.length] ?? null) : null;
    const text = autoSplit(parsed.text);
    if (text !== parsed.text) {
      warnings.push({ block: blockIndex, message: `Длинный текст разбит на цепочку (частей: ${splitParts(text).length})` });
    }
    posts.push({ text, accountId, scheduledAt, explicit: parsed.explicitTime !== null });
  });

  return { posts, warnings };
}

/** Character count as Threads/Python count it (code points, not UTF-16 units). */
export function charCount(text: string): number {
  return Array.from(text).length;
}

/** Parts of a reply chain: trimmed, non-empty. A plain post is a single part. */
export function splitParts(text: string): string[] {
  return normalizeNewlines(text)
    .split(new RegExp(PART_LINE.source, "m"))
    .map((p) => p.trim())
    .filter((p) => p.length > 0);
}

/** Cut an over-long text, preferring paragraph, then line, sentence and word boundaries. */
export function splitLong(text: string, max: number = MAX_POST_LENGTH): string[] {
  const out: string[] = [];
  let rest = text.trim();
  while (charCount(rest) > max) {
    // One extra character, so a boundary sitting exactly at the limit is found.
    const window = Array.from(rest).slice(0, max + 1).join("");
    let cut = 0;
    for (const boundary of [/\n[ \t]*\n/g, /\n/g, /[.!?…]\s/g, /\s/g]) {
      for (const m of window.matchAll(boundary)) {
        const end = m.index + (/^\s/.test(m[0]) ? 0 : 1);
        // Ignore boundaries that would leave a very short part.
        if (end > window.length / 3) cut = end;
      }
      if (cut) break;
    }
    if (!cut) cut = Array.from(rest).slice(0, max).join("").length;
    out.push(rest.slice(0, cut).trim());
    rest = rest.slice(cut).trim();
  }
  if (rest) out.push(rest);
  return out;
}

/** Rewrite a post so that every part fits the limit; unchanged if it already does. */
export function autoSplit(text: string): string {
  const parts = splitParts(text);
  if (parts.every((p) => charCount(p) <= MAX_POST_LENGTH)) return text;
  return parts.flatMap((p) => splitLong(p)).join(PART_JOIN);
}

const pad = (n: number) => String(n).padStart(2, "0");

/** Date → value for <input type="datetime-local"> (local time, minute precision). */
export function toLocalInputValue(d: Date): string {
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

/** <input type="datetime-local"> value → Date (local), or null if empty/invalid. */
export function fromLocalInputValue(value: string): Date | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(value.trim());
  if (!m) return null;
  return makeLocalDate(Number(m[1]), Number(m[2]), Number(m[3]), Number(m[4]), Number(m[5]));
}

export interface DraftRow {
  accountId: number | null;
  /** datetime-local value */
  time: string;
  text: string;
}

export interface RowError {
  index: number;
  error: string;
}

/** Client-side validation mirroring the backend rules (text 1..500, time in future, account set). */
export function validateRows(rows: DraftRow[], now: Date = new Date()): RowError[] {
  const errors: RowError[] = [];
  rows.forEach((row, index) => {
    const problems: string[] = [];
    if (row.accountId == null) problems.push("не выбран аккаунт");
    const parts = splitParts(row.text);
    if (parts.length === 0) problems.push("пустой текст");
    if (parts.length > MAX_PARTS) problems.push(`в цепочке больше ${MAX_PARTS} частей`);
    parts.forEach((p, i) => {
      const len = charCount(p);
      const where = parts.length > 1 ? `часть ${i + 1}: ` : "";
      if (len > MAX_POST_LENGTH) problems.push(`${where}текст длиннее ${MAX_POST_LENGTH} символов (${len})`);
    });
    const d = fromLocalInputValue(row.time);
    if (!d) problems.push("неверное время");
    else if (d.getTime() < now.getTime() - MINUTE) problems.push("время в прошлом");
    if (problems.length) errors.push({ index, error: problems.join("; ") });
  });
  return errors;
}

export interface BulkPayload {
  posts: { account_id: number; text: string; replies?: string[]; scheduled_at: string }[];
}

/** Convert validated rows into the `POST /api/posts/bulk` body (times → ISO UTC). */
export function toBulkPayload(rows: DraftRow[]): BulkPayload {
  return {
    posts: rows.map((r) => {
      const d = fromLocalInputValue(r.time);
      if (!d || r.accountId == null) throw new Error("Invalid row: validate before building payload");
      const [text = "", ...replies] = splitParts(r.text);
      return {
        account_id: r.accountId,
        text,
        ...(replies.length ? { replies } : {}),
        scheduled_at: d.toISOString(),
      };
    }),
  };
}
