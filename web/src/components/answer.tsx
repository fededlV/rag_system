import type { Element, ElementContent, Root, RootContent } from "hast";
import Markdown from "react-markdown";
import type { Answer } from "../api/types";
import { useLanguage } from "../i18n/language";
import type { Language } from "../i18n/messages";
import type { Evidence } from "./evidence-panel";

const ALLOWED = ["p", "br", "strong", "em", "ul", "ol", "li", "code"];
const BLOCKS = ["p", "ul", "ol", "li"];
const PARAGRAPHS = ["h1", "h2", "h3", "h4", "h5", "h6", "pre"];

type Props = { answer: Answer; onOpen: (evidence: Evidence) => void };

/** An answer of the service. Its text is not trusted. */
export function AnswerView({ answer, onOpen }: Props) {
  const { language, messages } = useLanguage();
  const texts = messages.answer;
  const style = answer.abstained ? "border-warn bg-warn-soft" : "border-line bg-surface";
  return (
    <div className={`space-y-3 rounded-lg border p-4 ${style}`}>
      <Badges answer={answer} />
      <SafeMarkdown text={answer.answer} language={answer.language} />
      {answer.citations.length > 0 && (
        <div className="space-y-2">
          <p className="text-sm font-medium">{texts.sources}</p>
          <ol className="flex flex-wrap gap-2">
            {answer.citations.map((citation, index) => (
              // biome-ignore lint/suspicious/noArrayIndexKey: an answer never changes.
              <li key={index} className="max-w-full">
                <button
                  type="button"
                  className="badge cursor-pointer bg-accent-soft py-1 text-left wrap-anywhere"
                  aria-label={texts.openSource(index + 1, citation.doc_id)}
                  onClick={({ currentTarget }) =>
                    onOpen({ number: index + 1, citation, trigger: currentTarget })
                  }
                >
                  {index + 1} · {citation.doc_id}
                </button>
              </li>
            ))}
          </ol>
        </div>
      )}
      <dl className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted">
        <Detail name={texts.model} value={answer.model} />
        <Detail name={texts.retrieval} value={formatTime(answer.retrieval_ms, language)} />
        <Detail
          name={texts.generation}
          value={
            answer.generation_ms === null
              ? texts.notApplicable
              : formatTime(answer.generation_ms, language)
          }
        />
        <Detail name={texts.cost} value={formatCost(answer.cost_usd, language)} />
      </dl>
    </div>
  );
}

function Badges({ answer }: { answer: Answer }) {
  const { abstained, degraded, cached } = useLanguage().messages.answer;
  if (!answer.abstained && !answer.degraded && !answer.cached) return null;
  return (
    <p className="flex flex-wrap gap-2">
      {answer.abstained && <span className="badge border border-warn text-warn">{abstained}</span>}
      {answer.degraded && <span className="badge border border-warn text-warn">{degraded}</span>}
      {answer.cached && <span className="badge border border-control text-muted">{cached}</span>}
    </p>
  );
}

function Detail({ name, value }: { name: string; value: string }) {
  return (
    <div className="flex gap-1">
      <dt>{name}:</dt>
      <dd className="wrap-anywhere">{value}</dd>
    </div>
  );
}

function formatTime(milliseconds: number, language: Language): string {
  const inSeconds = milliseconds >= 1000;
  return new Intl.NumberFormat(language, {
    style: "unit",
    unit: inSeconds ? "second" : "millisecond",
    maximumFractionDigits: inSeconds ? 1 : 0,
  }).format(inSeconds ? milliseconds / 1000 : milliseconds);
}

function formatCost(dollars: number, language: Language): string {
  return new Intl.NumberFormat(language, {
    style: "currency",
    currency: "USD",
    maximumFractionDigits: 6,
  }).format(dollars);
}

/** Show a few elements of Markdown. Everything else keeps only its text. */
export function SafeMarkdown({ text, language }: { text: string; language: Language }) {
  return (
    <div lang={language} className="answer wrap-anywhere">
      <Markdown rehypePlugins={[() => simplify]} allowedElements={ALLOWED} unwrapDisallowed>
        {text}
      </Markdown>
    </div>
  );
}

function simplify(tree: Root): void {
  tree.children = groupText(tree.children.flatMap(simplifyNode));
}

function simplifyNode(node: RootContent): ElementContent[] {
  if (node.type === "raw") return [{ type: "text", value: node.value }];
  if (node.type === "text") return [node];
  if (node.type !== "element") return [];
  if (node.tagName === "img") return [{ type: "text", value: String(node.properties.alt ?? "") }];
  if (node.tagName === "pre") return [paragraph([{ type: "text", value: textOf(node).trim() }])];
  const children = dropLayout(node.children.flatMap(simplifyNode));
  if (PARAGRAPHS.includes(node.tagName)) return [paragraph(children)];
  if (!ALLOWED.includes(node.tagName)) return children;
  // Without its first number, the list would show other numbers than the answer.
  const { start } = node.properties;
  const properties = node.tagName === "ol" && typeof start === "number" ? { start } : {};
  return [{ ...node, properties, children }];
}

/** Drop the line breaks of the source between blocks, which `pre-line` would show. */
function dropLayout(nodes: ElementContent[]): ElementContent[] {
  return nodes.filter((node, index) => {
    if (node.type !== "text" || node.value !== "\n") return true;
    const [previous, next] = [nodes[index - 1], nodes[index + 1]];
    return previous && next && !isBlock(previous) && !isBlock(next) && !isElement(previous, "br");
  });
}

/** Put the text that has no block, such as raw HTML, in paragraphs. */
function groupText(nodes: ElementContent[]): ElementContent[] {
  const result: ElementContent[] = [];
  let open: Element | null = null;
  for (const node of dropLayout(nodes)) {
    if (isBlock(node)) {
      open = null;
      result.push(node);
    } else if (open) {
      open.children.push(node);
    } else {
      open = paragraph([node]);
      result.push(open);
    }
  }
  return result;
}

function isElement(node: ElementContent, ...names: string[]): boolean {
  return node.type === "element" && names.includes(node.tagName);
}

function isBlock(node: ElementContent): boolean {
  return isElement(node, ...BLOCKS);
}

function paragraph(children: ElementContent[]): Element {
  return { type: "element", tagName: "p", properties: {}, children };
}

function textOf(node: ElementContent): string {
  if (node.type === "text") return node.value;
  return node.type === "element" ? node.children.map(textOf).join("") : "";
}
