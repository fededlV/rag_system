// The part of `docs/openapi.json` that the interface uses. The shapes exist at run time, so that
// they check the answers and a test can compare them with the contract. The types come from them.

export type Shape =
  | "string"
  | "integer"
  | "number"
  | "boolean"
  | { readonly nullable: Shape }
  | { readonly optional: Shape }
  | { readonly either: readonly Shape[] }
  | { readonly values: readonly string[] }
  | { readonly list: Shape }
  | { readonly fields: { readonly [name: string]: Shape } };

type OptionalNames<F> = {
  [K in keyof F]: F[K] extends { readonly optional: Shape } ? K : never;
}[keyof F];

export type Infer<S> = S extends "string"
  ? string
  : S extends "integer" | "number"
    ? number
    : S extends "boolean"
      ? boolean
      : S extends { readonly nullable: infer N }
        ? Infer<N> | null
        : S extends { readonly optional: infer O }
          ? Infer<O>
          : S extends { readonly either: readonly (infer E)[] }
            ? Infer<E>
            : S extends { readonly values: readonly (infer V)[] }
              ? V
              : S extends { readonly list: infer L }
                ? Infer<L>[]
                : S extends { readonly fields: infer F }
                  ? { [K in Exclude<keyof F, OptionalNames<F>>]: Infer<F[K]> } & {
                      [K in OptionalNames<F>]?: Infer<F[K]>;
                    }
                  : never;

export const ROLES = ["viewer", "sales", "hr", "admin"] as const;
export const ACCESS_LEVELS = ["public", "sales", "hr_confidential"] as const;
export const PROBLEM_CODES = [
  "query_blocked",
  "unauthorized",
  "forbidden",
  "not_found",
  "method_not_allowed",
  "ingestion_running",
  "body_too_large",
  "unsupported_media_type",
  "invalid_request",
  "rate_limited",
  "internal_error",
  "generation_failed",
  "overloaded",
  "auth_unavailable",
  "circuit_open",
  "budget_exhausted",
  "ledger_unavailable",
  "index_unavailable",
  "store_unavailable",
  "model_unavailable",
] as const;

export const IDENTITY = {
  fields: { key_id: "string", client: "string", role: { values: ROLES } },
} as const satisfies Shape;

export const QUERY_REQUEST = {
  fields: { question: "string", as_of_date: { optional: "string" } },
} as const satisfies Shape;

export const CITATION = {
  fields: {
    chunk_id: "string",
    doc_id: "string",
    section: "string",
    cited_text: "string",
    access_level: { values: ACCESS_LEVELS },
  },
} as const satisfies Shape;

export const QUERY_RESPONSE = {
  fields: {
    answer: "string",
    abstained: "boolean",
    citations: { list: CITATION },
    role: { values: ROLES },
    model: "string",
    prompt_version: "string",
    language: { values: ["es", "en"] },
    cost_usd: "number",
    input_tokens: { nullable: "integer" },
    output_tokens: { nullable: "integer" },
    retrieval_ms: "number",
    generation_ms: { nullable: "number" },
    degraded: "boolean",
    cached: "boolean",
    request_id: "string",
  },
} as const satisfies Shape;

export const READINESS = {
  fields: {
    ready: "boolean",
    checks: {
      fields: {
        qdrant: "boolean",
        index: "boolean",
        model: "boolean",
        ledger: "boolean",
        keys: "boolean",
      },
    },
  },
} as const satisfies Shape;

const PROBLEM_FIELDS = {
  type: "string",
  title: "string",
  status: "integer",
  code: { values: PROBLEM_CODES },
  request_id: "string",
} as const;

export const PROBLEM = { fields: PROBLEM_FIELDS } as const satisfies Shape;

export const INVALID_REQUEST_PROBLEM = {
  fields: {
    ...PROBLEM_FIELDS,
    errors: {
      list: {
        fields: { location: { list: { either: ["string", "integer"] } }, reason: "string" },
      },
    },
  },
} as const satisfies Shape;

export type Role = (typeof ROLES)[number];
export type AccessLevel = (typeof ACCESS_LEVELS)[number];
export type ProblemCode = (typeof PROBLEM_CODES)[number];
export type Identity = Infer<typeof IDENTITY>;
export type QueryRequest = Infer<typeof QUERY_REQUEST>;
export type Citation = Infer<typeof CITATION>;
export type Answer = Infer<typeof QUERY_RESPONSE>;
export type Readiness = Infer<typeof READINESS>;
export type CheckName = keyof Readiness["checks"];

/** Tell whether a value has a shape. Fields that the shape does not have are accepted. */
export function matches<S extends Shape>(shape: S, value: unknown): value is Infer<S> {
  return check(shape, value);
}

function check(shape: Shape, value: unknown): boolean {
  if (typeof shape === "string") {
    if (shape === "integer") return Number.isInteger(value);
    if (shape === "number") return Number.isFinite(value);
    return typeof value === shape;
  }
  if ("nullable" in shape) return value === null || check(shape.nullable, value);
  if ("optional" in shape) return value === undefined || check(shape.optional, value);
  if ("either" in shape) return shape.either.some((option) => check(option, value));
  if ("values" in shape) return typeof value === "string" && shape.values.includes(value);
  if ("list" in shape)
    return Array.isArray(value) && value.every((item) => check(shape.list, item));
  if (typeof value !== "object" || value === null) return false;
  const record = value as Record<string, unknown>;
  return Object.entries(shape.fields).every(([name, field]) => check(field, record[name]));
}
