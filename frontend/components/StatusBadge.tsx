import type { PostStatus } from "@/lib/api";
import { STATUS_LABELS } from "@/lib/format";

const STYLES: Record<PostStatus, string> = {
  scheduled: "bg-accent/12 text-accent",
  publishing: "bg-warn/15 text-warn",
  published: "bg-ok/12 text-ok",
  failed: "bg-danger/12 text-danger",
  canceled: "bg-subtle text-muted",
};

export function StatusBadge({ status }: { status: PostStatus }) {
  return (
    <span className={`inline-flex rounded-full px-2 py-0.5 text-xs font-medium ${STYLES[status]}`}>
      {STATUS_LABELS[status]}
    </span>
  );
}
