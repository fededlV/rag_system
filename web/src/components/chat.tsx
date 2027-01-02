import { type FormEvent, type KeyboardEvent, useCallback, useId, useRef, useState } from "react";
import { useLanguage } from "../i18n/language";
import { canSend, type Entry, type Session } from "../state/session";
import { AnswerView } from "./answer";
import { type Evidence, EvidencePanel } from "./evidence-panel";
import { ProblemNotice, useCountdown } from "./problem";

type Props = { session: Session; entry: Entry };

/** The conversation of one key. Its parent gives it the ID of the key as the React `key`. */
export function Chat({ session, entry }: Props) {
  const { messages } = useLanguage();
  const { turns, pending, problem } = entry.conversation;
  const [evidence, setEvidence] = useState<Evidence | null>(null);
  const close = useCallback(() => setEvidence(null), []);
  const isEmpty = turns.length === 0 && pending === null;
  return (
    <div className="flex min-w-0 flex-1 gap-6">
      <section className="flex min-w-0 flex-1 flex-col gap-4">
        <h2 className="text-lg font-semibold">
          {messages.chat.conversation(messages.roles[entry.identity.role])}
        </h2>
        {/* Each region is announced when it changes, and not when the conversation opens. */}
        <div role="log" aria-label={messages.chat.answer} className="space-y-4">
          {isEmpty && <p className="text-muted">{messages.chat.empty}</p>}
          {turns.map((turn) => (
            <article key={turn.id} className="space-y-2">
              <Question text={turn.question} />
              <AnswerView answer={turn.answer} onOpen={setEvidence} />
            </article>
          ))}
          {pending !== null && (
            <div className="space-y-2">
              <Question text={pending} />
              <p className="animate-pulse text-muted motion-reduce:animate-none">
                {messages.chat.pending}
              </p>
            </div>
          )}
        </div>
        <div role="status">{problem && <ProblemNotice problem={problem} />}</div>
        {entry.rejected && <p className="text-sm text-danger">{messages.keys.rejectedNotice}</p>}
        <QuestionForm session={session} entry={entry} />
      </section>
      {evidence && <EvidencePanel evidence={evidence} onClose={close} />}
    </div>
  );
}

function Question({ text }: { text: string }) {
  const { messages } = useLanguage();
  return (
    <div className="rounded-lg bg-accent-soft p-3">
      <p className="text-xs font-medium text-muted">{messages.chat.you}</p>
      <p className="whitespace-pre-wrap wrap-anywhere">{text}</p>
    </div>
  );
}

function QuestionForm({ session, entry }: Props) {
  const { messages } = useLanguage();
  const { id, conversation } = entry;
  const field = useRef<HTMLTextAreaElement>(null);
  const [questionId, dateId, hintId] = [useId(), useId(), useId()];
  // It renders the form again when the wait ends.
  useCountdown(conversation.problem?.blockedUntil ?? null);

  function submit(event: FormEvent) {
    event.preventDefault();
    // The button is disabled while the question is pending, and would lose the focus.
    field.current?.focus();
    void session.send(id);
  }

  function onKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    // Safari ends the composition before this event, and marks it only with the code 229.
    const isComposing = event.nativeEvent.isComposing || event.keyCode === 229;
    if (event.key === "Enter" && !event.shiftKey && !isComposing) {
      event.preventDefault();
      // As the button does, it stops at an incomplete date, which would be left out.
      event.currentTarget.form?.requestSubmit();
    }
  }

  return (
    <form onSubmit={submit} className="space-y-3 border-t border-line pt-4" autoComplete="off">
      <div className="space-y-1">
        <label htmlFor={questionId} className="block text-sm font-medium">
          {messages.chat.question}
        </label>
        <textarea
          ref={field}
          id={questionId}
          rows={3}
          className="field w-full"
          value={conversation.draft}
          readOnly={conversation.pending !== null}
          onKeyDown={onKeyDown}
          onChange={(event) => session.edit(id, { draft: event.target.value })}
        />
        <p className="text-xs text-muted">{messages.chat.independent}</p>
      </div>
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div className="min-w-0 space-y-1">
          <label htmlFor={dateId} className="block text-sm font-medium">
            {messages.chat.date}
          </label>
          <input
            id={dateId}
            type="date"
            className="field"
            aria-describedby={hintId}
            value={conversation.date}
            readOnly={conversation.pending !== null}
            onChange={(event) => session.edit(id, { date: event.target.value })}
          />
          <p id={hintId} className="text-xs text-muted">
            {messages.chat.dateHint}
          </p>
        </div>
        <button type="submit" className="button" disabled={!canSend(entry, Date.now())}>
          {messages.chat.send}
        </button>
      </div>
    </form>
  );
}
