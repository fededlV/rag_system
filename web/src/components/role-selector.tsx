import { useId } from "react";
import { useLanguage } from "../i18n/language";
import type { Session, State } from "../state/session";

type Props = { session: Session; state: State; onRemoved: () => void };

/** The added keys. Another role means another key, because only the service decides the role. */
export function RoleSelector({ session, state, onRemoved }: Props) {
  const { messages } = useLanguage();
  const group = useId();
  if (state.entries.length === 0) return null;
  return (
    <fieldset className="space-y-2">
      <legend className="mb-2 text-sm font-medium">{messages.keys.added}</legend>
      {state.entries.map(({ id, identity, rejected }) => {
        const role = messages.roles[identity.role];
        return (
          <div
            key={id}
            className="flex items-center gap-2 rounded-md border border-line bg-surface p-2 has-checked:border-accent has-checked:bg-accent-soft"
          >
            <label className="flex min-w-0 flex-1 cursor-pointer items-center gap-2">
              <input
                type="radio"
                name={group}
                className="accent-accent"
                checked={state.activeId === id}
                onChange={() => session.select(id)}
              />
              <span className="min-w-0">
                <span className="block font-medium">{role}</span>
                <span className="block text-xs wrap-anywhere text-muted">
                  {identity.client} · {identity.key_id}
                </span>
                {rejected && (
                  <span className="badge bg-danger-soft text-danger">{messages.keys.rejected}</span>
                )}
              </span>
            </label>
            <button
              type="button"
              className="button-quiet"
              aria-label={messages.keys.remove(role)}
              onClick={() => {
                session.remove(id);
                onRemoved();
              }}
            >
              <span aria-hidden="true">×</span>
            </button>
          </div>
        );
      })}
    </fieldset>
  );
}
