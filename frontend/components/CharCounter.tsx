import { MAX_POST_LENGTH, charCount } from "@/lib/planner";

export function CharCounter({ text }: { text: string }) {
  const n = charCount(text);
  const over = n > MAX_POST_LENGTH;
  return (
    <span className={`text-xs tabular-nums ${over ? "font-semibold text-danger" : "text-muted"}`}>
      {n}/{MAX_POST_LENGTH}
    </span>
  );
}
