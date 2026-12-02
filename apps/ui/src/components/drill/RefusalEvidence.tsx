import { formatRefusalEvidence, type RefusalEvidence as Evidence } from "@/lib/drillApi";

type Props = {
  items: Evidence[];
};

/** List API-sent evidence sentences. Empty input renders nothing. */
export function RefusalEvidence({ items }: Props) {
  if (!items.length) return null;
  return (
    <ul data-testid="refusal-evidence" className="mt-2 space-y-1 text-sm text-[var(--color-ink)]">
      {items.map((item, index) => (
        <li key={`${item.code ?? item.label}-${index}`} data-testid="refusal-evidence-item">
          {formatRefusalEvidence(item)}
        </li>
      ))}
    </ul>
  );
}
