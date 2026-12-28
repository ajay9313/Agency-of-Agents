import type { ReactNode } from "react";
import { statusLabel, statusTone, type Tone } from "../labels";

export function StatusBadge({
  status,
  label,
  tone,
}: {
  status?: string | null;
  label?: string;
  tone?: Tone;
}) {
  return (
    <span className={`badge ${tone ?? statusTone(status)}`}>
      {label ?? statusLabel(status)}
    </span>
  );
}

export function Disclosure({
  label,
  children,
  asCard = false,
  compact = false,
}: {
  label: string;
  children: ReactNode;
  asCard?: boolean;
  compact?: boolean;
}) {
  const cls = [
    asCard ? "card" : "",
    "disclosure",
    compact ? "disclosure-compact" : "",
  ]
    .filter(Boolean)
    .join(" ");
  return (
    <details className={cls}>
      <summary>{label}</summary>
      <div className="disclosure-body">{children}</div>
    </details>
  );
}
