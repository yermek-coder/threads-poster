export function Banner({
  kind,
  children,
  onClose,
}: {
  kind: "ok" | "error" | "info";
  children: React.ReactNode;
  onClose?: () => void;
}) {
  const color =
    kind === "ok"
      ? "border-ok/40 bg-ok/10 text-ok"
      : kind === "error"
        ? "border-danger/40 bg-danger/10 text-danger"
        : "border-border bg-subtle text-fg";
  return (
    <div className={`mb-4 flex items-start gap-3 rounded-lg border px-3 py-2 text-sm ${color}`} role="status">
      <div className="min-w-0 flex-1 break-words">{children}</div>
      {onClose && (
        <button onClick={onClose} className="opacity-70 hover:opacity-100" aria-label="Скрыть">
          ✕
        </button>
      )}
    </div>
  );
}
