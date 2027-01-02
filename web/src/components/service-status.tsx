import { useEffect, useState } from "react";
import type { ServiceStatus } from "../api/client";
import { useLanguage } from "../i18n/language";
import type { Messages } from "../i18n/messages";

const INTERVAL_MS = 30_000;

type Status = ServiceStatus | { state: "loading" };
type Props = { read: () => Promise<ServiceStatus> };

const COLORS: Record<Status["state"], string> = {
  loading: "bg-control",
  ready: "bg-accent",
  not_ready: "bg-warn",
  unreachable: "bg-danger",
};

/** Whether the service can answer. It is only information, and does not prevent a question. */
export function ServiceStatusView({ read }: Props) {
  const { messages } = useLanguage();
  const [status, setStatus] = useState<Status>({ state: "loading" });

  useEffect(() => {
    let isRunning = false;
    let isMounted = true;
    async function check() {
      if (isRunning || document.hidden) return;
      isRunning = true;
      const result = await read();
      isRunning = false;
      if (isMounted) setStatus(result);
    }
    void check();
    const timer = setInterval(check, INTERVAL_MS);
    document.addEventListener("visibilitychange", check);
    return () => {
      isMounted = false;
      clearInterval(timer);
      document.removeEventListener("visibilitychange", check);
    };
  }, [read]);

  return (
    <p className="flex items-center gap-2 text-sm">
      <span aria-hidden="true" className={`size-2.5 rounded-full ${COLORS[status.state]}`} />
      <span>
        {messages.status.label}: {describe(status, messages.status)}
      </span>
    </p>
  );
}

function describe(status: Status, texts: Messages["status"]): string {
  if (status.state === "not_ready") {
    return texts.notReady(status.failed.map((name) => texts.checks[name]).join(", "));
  }
  return texts[status.state];
}
