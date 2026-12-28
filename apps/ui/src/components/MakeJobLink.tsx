import { crewBase, crewJobHref } from "@/lib/crewJob";
import { useJobAddress } from "@/lib/netieBar";

/**
 * "Make it a job": opens Netie Crew with this question in its box and a link back to the answer.
 * Crew's address comes from the list of apps (the switcher in the top bar), else from the build
 * setting DMS_CREW_URL. With neither, or without an address to come back to, there is no link.
 */
export function MakeJobLink({ question, address }: { question: string; address: string }) {
  const href = useJobAddress(question, address) || crewJobHref(crewBase(), question, address);
  if (!href) return null;
  return (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      data-testid="answer-make-job"
      title="Opens Netie Crew with this question"
      className="inline-flex min-h-8 items-center text-sm text-[var(--color-ink-muted)] underline-offset-2 hover:underline"
    >
      Make it a job
    </a>
  );
}
