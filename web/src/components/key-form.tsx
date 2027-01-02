import { type FormEvent, type RefObject, useId, useState } from "react";
import { useLanguage } from "../i18n/language";
import type { AddResult, Session } from "../state/session";
import { ProblemNotice, useCountdown } from "./problem";

type Props = { session: Session; fieldRef: RefObject<HTMLInputElement | null> };

export function KeyForm({ session, fieldRef }: Props) {
  const { messages } = useLanguage();
  const [text, setText] = useState("");
  const [isPending, setIsPending] = useState(false);
  const [result, setResult] = useState<AddResult | null>(null);
  const [fieldId, hintId] = [useId(), useId()];
  const wait = useCountdown(result?.kind === "failed" ? result.problem.blockedUntil : null);
  const isBlocked = isPending || wait > 0 || text.trim() === "";

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (isBlocked) return;
    setIsPending(true);
    setResult(null);
    const added = await session.add(text);
    setIsPending(false);
    setResult(added);
    if (added.kind === "added") setText("");
  }

  return (
    <form onSubmit={submit} className="space-y-2" autoComplete="off">
      <label htmlFor={fieldId} className="block text-sm font-medium">
        {messages.keys.label}
      </label>
      <input
        ref={fieldRef}
        id={fieldId}
        type="password"
        autoComplete="off"
        spellCheck={false}
        className="field w-full"
        aria-describedby={hintId}
        value={text}
        readOnly={isPending}
        onChange={(event) => setText(event.target.value)}
      />
      <p id={hintId} className="text-xs text-muted">
        {messages.keys.hint}
      </p>
      <button type="submit" className="button w-full" disabled={isBlocked}>
        {isPending ? messages.keys.adding : messages.keys.add}
      </button>
      <div role="status">
        {result?.kind === "invalid" && <Notice text={messages.keys.invalid} />}
        {result?.kind === "repeated" && (
          <Notice text={messages.keys.repeated(messages.roles[result.role])} />
        )}
        {result?.kind === "failed" && <ProblemNotice problem={result.problem} />}
      </div>
    </form>
  );
}

function Notice({ text }: { text: string }) {
  return <p className="text-sm text-danger">{text}</p>;
}
