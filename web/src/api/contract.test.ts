import { expect, test } from "vitest";
import contract from "../../../docs/openapi.json";
import {
  ACCESS_LEVELS,
  CITATION,
  IDENTITY,
  INVALID_REQUEST_PROBLEM,
  PROBLEM,
  PROBLEM_CODES,
  QUERY_REQUEST,
  QUERY_RESPONSE,
  READINESS,
  ROLES,
  type Shape,
} from "./types";

type Schema = {
  $ref?: string;
  type?: string;
  enum?: string[];
  anyOf?: Schema[];
  items?: Schema;
  properties?: Record<string, Schema>;
  required?: string[];
};
type Schemas = Record<string, Schema>;

const SCHEMAS = contract.components.schemas as Schemas;
const SHAPES: Record<string, Shape> = {
  QueryRequest: QUERY_REQUEST,
  QueryResponse: QUERY_RESPONSE,
  CitationResponse: CITATION,
  IdentityResponse: IDENTITY,
  ReadinessResponse: READINESS,
  Problem: PROBLEM,
  InvalidRequestProblem: INVALID_REQUEST_PROBLEM,
  ProblemCode: { values: PROBLEM_CODES },
  Role: { values: ROLES },
  AccessLevel: { values: ACCESS_LEVELS },
};

/** Translate a schema of the contract, with every schema that it refers to. */
function translate(schema: Schema, schemas: Schemas): Shape {
  if (schema.$ref) {
    const target = schemas[schema.$ref.replace("#/components/schemas/", "")];
    if (!target) throw new Error(`no schema for ${schema.$ref}`);
    return translate(target, schemas);
  }
  if (schema.enum) return { values: schema.enum };
  if (schema.anyOf) {
    const options = schema.anyOf.filter((option) => option.type !== "null");
    const shapes = options.map((option) => translate(option, schemas));
    const [first] = shapes;
    const shape: Shape = shapes.length === 1 && first ? first : { either: shapes };
    return options.length < schema.anyOf.length ? { nullable: shape } : shape;
  }
  if (schema.type === "array" && schema.items) return { list: translate(schema.items, schemas) };
  if (schema.type === "object" && schema.properties) {
    const fields = Object.entries(schema.properties).map(([name, property]): [string, Shape] => {
      const shape = translate(property, schemas);
      return [name, schema.required?.includes(name) ? shape : { optional: shape }];
    });
    return { fields: Object.fromEntries(fields) };
  }
  return schema.type as Shape;
}

function different(schemas: Schemas): string[] {
  return Object.entries(SHAPES)
    .filter(([name, shape]) => {
      try {
        expect(translate({ $ref: `#/components/schemas/${name}` }, schemas)).toEqual(shape);
        return false;
      } catch {
        return true;
      }
    })
    .map(([name]) => name);
}

test("the shapes are the ones of the published contract", () => {
  expect(different(SCHEMAS)).toEqual([]);
});

function rename(schema: Schema, from: string, to: string) {
  const { [from]: property, ...others } = schema.properties ?? {};
  schema.properties = { ...others, [to]: property ?? {} };
  schema.required = schema.required?.map((name) => (name === from ? to : name)) ?? [];
}

test.each<[string, string, (schema: Schema) => void, string[]]>([
  ["a renamed field", "IdentityResponse", (s) => rename(s, "client", "name"), ["IdentityResponse"]],
  ["a new field", "Problem", (s) => rename(s, "none", "detail"), ["Problem"]],
  ["an optional field", "Problem", (s) => s.required?.pop(), ["Problem"]],
  [
    "another type",
    "QueryResponse",
    (s) => Object.assign(s.properties?.cost_usd ?? {}, { type: "string" }),
    ["QueryResponse"],
  ],
  ["a nested field", "ReadinessChecks", (s) => rename(s, "qdrant", "store"), ["ReadinessResponse"]],
  [
    "a new role",
    "Role",
    (s) => s.enum?.push("guest"),
    ["QueryResponse", "IdentityResponse", "Role"],
  ],
  [
    "a new code",
    "ProblemCode",
    (s) => s.enum?.push("new_code"),
    ["Problem", "InvalidRequestProblem", "ProblemCode"],
  ],
  [
    "a removed level",
    "AccessLevel",
    (s) => s.enum?.pop(),
    ["QueryResponse", "CitationResponse", "AccessLevel"],
  ],
])("the comparison finds %s", (_, name, change, expected) => {
  const schemas = structuredClone(SCHEMAS);
  change(schemas[name] as Schema);

  expect(different(schemas)).toEqual(expected);
});
