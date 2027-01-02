import { useRef, useSyncExternalStore } from "react";
import type { ServiceStatus } from "./api/client";
import { Chat } from "./components/chat";
import { KeyForm } from "./components/key-form";
import { RoleSelector } from "./components/role-selector";
import { ServiceStatusView } from "./components/service-status";
import { LanguageProvider, LanguageSelector, useLanguage } from "./i18n/language";
import { activeEntry, type Session } from "./state/session";

type Props = { session: Session; readStatus: () => Promise<ServiceStatus> };

export function App(props: Props) {
  return (
    <LanguageProvider>
      <Page {...props} />
    </LanguageProvider>
  );
}

function Page({ session, readStatus }: Props) {
  const { messages } = useLanguage();
  const state = useSyncExternalStore(session.subscribe, session.getState);
  const keyField = useRef<HTMLInputElement>(null);
  const active = activeEntry(state);
  return (
    <div className="mx-auto max-w-7xl space-y-6 p-4">
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-line pb-4">
        <div>
          <h1 className="text-xl font-semibold">{messages.title}</h1>
          <p className="text-sm text-muted">{messages.subtitle}</p>
        </div>
        <div className="flex flex-wrap items-center gap-4">
          <ServiceStatusView read={readStatus} />
          <LanguageSelector />
        </div>
      </header>
      <div className="flex flex-col gap-6 lg:flex-row">
        <section className="space-y-4 lg:w-64 lg:shrink-0">
          <h2 className="text-lg font-semibold">{messages.keys.title}</h2>
          <RoleSelector
            session={session}
            state={state}
            onRemoved={() => keyField.current?.focus()}
          />
          <KeyForm session={session} fieldRef={keyField} />
        </section>
        <main className="flex min-w-0 flex-1">
          {active ? (
            <Chat key={active.id} session={session} entry={active} />
          ) : (
            <p className="text-muted">
              {state.entries.length > 0 ? messages.keys.noneActive : messages.keys.noKeys}
            </p>
          )}
        </main>
      </div>
    </div>
  );
}
