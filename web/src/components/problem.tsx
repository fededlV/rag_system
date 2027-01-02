import { useEffect, useState } from "react";
import { useLanguage } from "../i18n/language";
import type { Problem } from "../state/session";

/** Return the whole seconds until a time, and update them while it is in the future. */
export function useCountdown(until: number | null): number {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    if (until === null) return;
    setNow(Date.now());
    const timer = setInterval(() => {
      // With two reads, the timer could stop while the state is still before the end.
      const current = Date.now();
      setNow(current);
      if (current >= until) clearInterval(timer);
    }, 250);
    return () => clearInterval(timer);
  }, [until]);
  return until === null ? 0 : Math.max(0, Math.ceil((until - now) / 1000));
}

/** What failed, in the language of the interface. It never shows the text of the server. */
export function ProblemNotice({ problem }: { problem: Problem }) {
  const { messages } = useLanguage();
  const seconds = useCountdown(problem.blockedUntil);
  const { reason, requestId, mayBeBilled } = problem.failure;
  return (
    <div className="space-y-1 rounded-md border border-danger bg-danger-soft p-3 text-sm text-danger">
      <p className="font-medium">{messages.failures[reason]}</p>
      {mayBeBilled && <p>{messages.failure.mayBeBilled}</p>}
      {/* A live region would read every second. */}
      {seconds > 0 && <p aria-live="off">{messages.failure.wait(seconds)}</p>}
      {requestId && (
        <p className="text-xs wrap-anywhere">{messages.failure.requestId(requestId)}</p>
      )}
    </div>
  );
}
