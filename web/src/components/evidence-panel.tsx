import { useEffect, useId, useRef, useSyncExternalStore } from "react";
import type { Citation } from "../api/types";
import { useLanguage } from "../i18n/language";

/** The citation that the user opened, and the button that gets the focus back. */
export type Evidence = { number: number; citation: Citation; trigger: HTMLElement };

type Props = { evidence: Evidence; onClose: () => void };

// The same limit as `min-[769px]` in the classes.
const WIDE = "(min-width: 769px)";

function subscribe(listener: () => void): () => void {
  const query = window.matchMedia(WIDE);
  query.addEventListener("change", listener);
  return () => query.removeEventListener("change", listener);
}

/** One source, next to the conversation, or over it in a narrow window. Its text is plain. */
export function EvidencePanel({ evidence, onClose }: Props) {
  const { messages } = useLanguage();
  const texts = messages.evidence;
  const { number, citation, trigger } = evidence;
  const dialog = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  const isWide = useSyncExternalStore(subscribe, () => window.matchMedia(WIDE).matches);

  useEffect(() => {
    const element = dialog.current;
    if (!element) return;
    if (isWide) element.show();
    else element.showModal();
    return () => {
      element.close();
      trigger.focus();
    };
  }, [isWide, trigger]);

  useEffect(() => {
    // The browser closes only a modal dialog with Escape.
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !event.isComposing) onClose();
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [onClose]);

  return (
    <dialog
      ref={dialog}
      aria-labelledby={titleId}
      onCancel={(event) => {
        event.preventDefault();
        onClose();
      }}
      className="fixed inset-0 m-0 size-full max-h-none max-w-none overflow-y-auto border-line bg-surface p-4 text-ink min-[769px]:sticky min-[769px]:inset-auto min-[769px]:top-4 min-[769px]:h-fit min-[769px]:max-h-[calc(100dvh-2rem)] min-[769px]:w-80 min-[769px]:shrink-0 min-[769px]:rounded-lg min-[769px]:border"
    >
      <div className="mb-4 flex items-center justify-between gap-2">
        <h3 id={titleId} className="font-semibold">
          {texts.title(number)}
        </h3>
        <button type="button" className="button-quiet" aria-label={texts.close} onClick={onClose}>
          <span aria-hidden="true">×</span>
        </button>
      </div>
      <dl className="space-y-3 text-sm wrap-anywhere">
        <Field name={texts.document} value={citation.doc_id} />
        <Field name={texts.section} value={citation.section} />
        <Field name={texts.level} value={messages.levels[citation.access_level]} />
        <div>
          <dt className="font-medium text-muted">{texts.passage}</dt>
          <dd className="mt-1 border-l-4 border-accent bg-accent-soft p-3 whitespace-pre-wrap">
            {citation.cited_text}
          </dd>
        </div>
      </dl>
    </dialog>
  );
}

function Field({ name, value }: { name: string; value: string }) {
  return (
    <div>
      <dt className="font-medium text-muted">{name}</dt>
      <dd>{value}</dd>
    </div>
  );
}
