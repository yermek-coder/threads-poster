import { describe, expect, it } from "vitest";
import {
  charCount,
  fromLocalInputValue,
  parseBlock,
  planPosts,
  splitBlocks,
  toBulkPayload,
  toLocalInputValue,
  validateRows,
  autoSplit,
  splitLong,
  splitParts,
} from "./planner";

const local = (y: number, mo: number, d: number, h: number, mi: number) => new Date(y, mo - 1, d, h, mi);

describe("splitBlocks", () => {
  it("splits on --- lines, keeps blank lines inside a post, handles CRLF", () => {
    const input = "Первый пост\r\n\r\nвторой абзац\r\n---\r\nВторой\n  ---  \n\n---\nТретий\n";
    expect(splitBlocks(input, "dashes")).toEqual(["Первый пост\n\nвторой абзац", "Второй", "Третий"]);
  });

  it("does not treat inline dashes as a separator", () => {
    expect(splitBlocks("a --- b\n--\nc", "dashes")).toEqual(["a --- b\n--\nc"]);
  });

  it("splits on blank lines in blank mode (multiple/whitespace-only lines too)", () => {
    const input = "один\nстрока два\n\nдва\n \n\n\nтри";
    expect(splitBlocks(input, "blank")).toEqual(["один\nстрока два", "два", "три"]);
  });
});

describe("parseBlock", () => {
  it("extracts a leading @time line as local time", () => {
    const p = parseBlock("@2026-12-01 10:30\nТекст\nещё строка");
    expect(p.text).toBe("Текст\nещё строка");
    expect(p.explicitTime?.getTime()).toBe(local(2026, 12, 1, 10, 30).getTime());
    expect(p.timeError).toBeNull();
  });

  it("accepts T separator and single-digit hour", () => {
    expect(parseBlock("@2026-12-01T9:05\nx").explicitTime?.getTime()).toBe(local(2026, 12, 1, 9, 5).getTime());
  });

  it("flags an invalid date but strips the line", () => {
    const p = parseBlock("@2026-02-30 10:00\nТекст");
    expect(p.explicitTime).toBeNull();
    expect(p.text).toBe("Текст");
    expect(p.timeError).toMatch(/Не удалось/);
  });

  it("leaves @mentions alone", () => {
    const p = parseBlock("@username привет");
    expect(p.text).toBe("@username привет");
    expect(p.explicitTime).toBeNull();
  });
});

describe("planPosts", () => {
  const start = local(2026, 12, 1, 9, 0);

  it("schedules start + k*interval and rotates accounts round-robin", () => {
    const { posts, warnings } = planPosts("a\n---\nb\n---\nc\n---\nd", {
      mode: "dashes",
      start,
      intervalMin: 30,
      jitterMin: 0,
      accountIds: [7, 9],
    });
    expect(warnings).toEqual([]);
    expect(posts.map((p) => p.text)).toEqual(["a", "b", "c", "d"]);
    expect(posts.map((p) => p.accountId)).toEqual([7, 9, 7, 9]);
    expect(posts.map((p) => toLocalInputValue(p.scheduledAt))).toEqual([
      "2026-12-01T09:00",
      "2026-12-01T09:30",
      "2026-12-01T10:00",
      "2026-12-01T10:30",
    ]);
  });

  it("explicit times override and do not consume an interval slot", () => {
    const { posts } = planPosts("a\n---\n@2026-12-05 18:15\nb\n---\nc", {
      mode: "dashes",
      start,
      intervalMin: 60,
      jitterMin: 0,
      accountIds: [1, 2, 3],
    });
    expect(posts.map((p) => toLocalInputValue(p.scheduledAt))).toEqual([
      "2026-12-01T09:00",
      "2026-12-05T18:15",
      "2026-12-01T10:00",
    ]);
    expect(posts.map((p) => p.explicit)).toEqual([false, true, false]);
    expect(posts.map((p) => p.accountId)).toEqual([1, 2, 3]);
  });

  it("applies jitter within ±N minutes and never before start", () => {
    const seq = [0, 0.999999, 0.5];
    let i = 0;
    const { posts } = planPosts("a\n\nb\n\nc", {
      mode: "blank",
      start: local(2026, 12, 1, 9, 0),
      intervalMin: 60,
      jitterMin: 10,
      accountIds: [1],
      random: () => seq[i++ % seq.length]!,
    });
    // a: -10 clamped to start; b: +10; c: 0
    expect(posts.map((p) => toLocalInputValue(p.scheduledAt))).toEqual([
      "2026-12-01T09:00",
      "2026-12-01T10:10",
      "2026-12-01T11:00",
    ]);
  });

  it("skips empty posts with a warning and drops seconds from start", () => {
    const { posts, warnings } = planPosts("@2026-12-01 10:00\n---\nok", {
      mode: "dashes",
      start: new Date(2026, 11, 1, 9, 0, 42, 500),
      intervalMin: 5,
      jitterMin: 0,
      accountIds: [],
    });
    expect(posts).toHaveLength(1);
    expect(posts[0]!.accountId).toBeNull();
    expect(posts[0]!.scheduledAt.getSeconds()).toBe(0);
    expect(warnings).toEqual([{ block: 0, message: "Пустой пост пропущен" }]);
  });
});

describe("rows → payload", () => {
  it("round-trips datetime-local values and emits ISO UTC", () => {
    const d = local(2026, 12, 1, 10, 30);
    expect(fromLocalInputValue(toLocalInputValue(d))?.getTime()).toBe(d.getTime());
    const payload = toBulkPayload([{ accountId: 3, time: "2026-12-01T10:30", text: "  hi  " }]);
    expect(payload).toEqual({ posts: [{ account_id: 3, text: "hi", scheduled_at: d.toISOString() }] });
    expect(payload.posts[0]!.scheduled_at.endsWith("Z")).toBe(true);
  });

  it("validates length (code points), time and account", () => {
    const now = local(2026, 12, 1, 12, 0);
    const errs = validateRows(
      [
        { accountId: 1, time: "2026-12-01T13:00", text: "😀".repeat(500) },
        { accountId: 1, time: "2026-12-01T13:00", text: "x".repeat(501) },
        { accountId: null, time: "2026-12-01T11:00", text: "" },
      ],
      now,
    );
    expect(charCount("😀".repeat(500))).toBe(500);
    expect(errs.map((e) => e.index)).toEqual([1, 2]);
    expect(errs[1]!.error).toMatch(/аккаунт.*пустой текст.*прошлом/);
  });
});

describe("reply chains", () => {
  it("splits on +++ lines and builds replies", () => {
    expect(splitParts("a\n+++\nb\n\n+++\n")).toEqual(["a", "b"]);
    const payload = toBulkPayload([{ accountId: 1, time: "2030-01-01T10:00", text: "a\n+++\nb" }]);
    expect(payload.posts[0]).toMatchObject({ text: "a", replies: ["b"] });
  });

  it("splits long text on sentence boundaries without losing words", () => {
    const text = Array.from({ length: 60 }, (_, i) => `Предложение номер ${i}.`).join(" ");
    const parts = splitLong(text);
    expect(parts.length).toBeGreaterThan(1);
    expect(parts.every((p) => charCount(p) <= 500 && p.endsWith("."))).toBe(true);
    expect(parts.join(" ")).toBe(text);
  });

  it("hard-cuts unbroken text by code points", () => {
    expect(splitLong("😀".repeat(1001)).map(charCount)).toEqual([500, 500, 1]);
  });

  it("leaves fitting posts untouched", () => {
    expect(autoSplit("a\n\n+++\nb")).toBe("a\n\n+++\nb");
  });
});
