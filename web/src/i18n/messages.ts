// Every text of the interface. The compiler checks that both catalogs have the same keys.

import type { Failure } from "../api/client";
import type { AccessLevel, CheckName, Role } from "../api/types";

export type Language = "es" | "en";

export type Messages = {
  title: string;
  subtitle: string;
  language: string;
  roles: Record<Role, string>;
  levels: Record<AccessLevel, string>;
  failures: Record<Failure["reason"], string>;
  failure: {
    mayBeBilled: string;
    requestId: (id: string) => string;
    wait: (seconds: number) => string;
  };
  keys: {
    title: string;
    label: string;
    hint: string;
    add: string;
    adding: string;
    invalid: string;
    repeated: (role: string) => string;
    added: string;
    use: (role: string, client: string, id: string) => string;
    remove: (role: string) => string;
    rejected: string;
    rejectedNotice: string;
    noneActive: string;
    noKeys: string;
  };
  chat: {
    conversation: (role: string) => string;
    empty: string;
    independent: string;
    question: string;
    date: string;
    dateHint: string;
    send: string;
    pending: string;
    you: string;
    answer: string;
  };
  answer: {
    abstained: string;
    degraded: string;
    cached: string;
    sources: string;
    openSource: (number: number, document: string) => string;
    model: string;
    retrieval: string;
    generation: string;
    cost: string;
    notApplicable: string;
  };
  evidence: {
    title: (number: number) => string;
    document: string;
    section: string;
    level: string;
    passage: string;
    close: string;
  };
  status: {
    label: string;
    loading: string;
    ready: string;
    notReady: (checks: string) => string;
    unreachable: string;
    checks: Record<CheckName, string>;
  };
};

const en: Messages = {
  title: "Insurellm RAG",
  subtitle: "Answers with verifiable sources",
  language: "Language",
  roles: { viewer: "Viewer", sales: "Sales", hr: "Human Resources", admin: "Administrator" },
  levels: { public: "Public", sales: "Sales", hr_confidential: "HR confidential" },
  failures: {
    query_blocked: "The security filter blocked this question. Write it in another way.",
    unauthorized: "The service does not accept this key.",
    forbidden: "This key cannot do that.",
    not_found: "The service does not have that address.",
    method_not_allowed: "The service does not accept that request.",
    ingestion_running: "The documents are already being indexed.",
    body_too_large: "The question is too large.",
    unsupported_media_type: "The service does not accept that type of content.",
    invalid_request: "The question or the date is not valid. The question may be too long.",
    rate_limited: "Too many requests in a short time.",
    internal_error: "The service had an internal error.",
    generation_failed: "The language model did not give an answer.",
    overloaded: "The service is answering other questions.",
    auth_unavailable: "The service cannot check keys now.",
    circuit_open: "The language model is failing, so the service paused its use.",
    budget_exhausted: "The budget of the project does not allow this question.",
    ledger_unavailable: "The service cannot record its costs now.",
    index_unavailable: "The document index is not available.",
    store_unavailable: "The data of the service is not available.",
    model_unavailable: "The search model is not available.",
    unexpected: "The service gave an answer that this page does not understand.",
    network: "There is no connection to the service.",
  },
  failure: {
    mayBeBilled: "The question may have been billed. Sending it again can cost money again.",
    requestId: (id) => `Request: ${id}`,
    wait: (seconds) => `You can try again in ${seconds} s.`,
  },
  keys: {
    title: "Access keys",
    label: "API key",
    hint: "Only this tab keeps it, and reloading the page forgets it. The service decides its role.",
    add: "Add key",
    adding: "Checking the key…",
    invalid: "The key is not valid.",
    repeated: (role) => `There is already a key for ${role}. Remove it first.`,
    added: "Role",
    use: (role, client, id) => `${role}, client ${client}, key ${id}`,
    remove: (role) => `Remove the key for ${role}`,
    rejected: "Rejected",
    rejectedNotice: "The service rejected this key. Remove it to add another one.",
    noneActive: "Select a role to continue.",
    noKeys: "Add a key to start asking.",
  },
  chat: {
    conversation: (role) => `Conversation as ${role}`,
    empty: "Ask about the company, its products, or anything else that your role can read.",
    independent: "Each question is answered on its own, without the previous ones.",
    question: "Question",
    date: "Reference date",
    dateHint: "Optional. For example, to know which contracts were active on that day.",
    send: "Ask",
    pending: "Looking for sources and writing the answer…",
    you: "You",
    answer: "Answer",
  },
  answer: {
    abstained: "Not enough evidence",
    degraded: "Limited search",
    cached: "Saved answer",
    sources: "Sources",
    openSource: (number, document) => `Open source ${number}: ${document}`,
    model: "Model",
    retrieval: "Search",
    generation: "Writing",
    cost: "Cost",
    notApplicable: "not applicable",
  },
  evidence: {
    title: (number) => `Source ${number}`,
    document: "Document",
    section: "Section",
    level: "Access level",
    passage: "Cited passage",
    close: "Close the source",
  },
  status: {
    label: "Service",
    loading: "checking…",
    ready: "ready",
    notReady: (checks) => `not ready: ${checks}`,
    unreachable: "unreachable",
    checks: {
      qdrant: "database",
      index: "document index",
      model: "search model",
      ledger: "cost record",
      keys: "access keys",
    },
  },
};

const es: Messages = {
  title: "Insurellm RAG",
  subtitle: "Respuestas con fuentes verificables",
  language: "Idioma",
  roles: { viewer: "Lectura", sales: "Ventas", hr: "Recursos Humanos", admin: "Administración" },
  levels: { public: "Público", sales: "Ventas", hr_confidential: "Confidencial de RR. HH." },
  failures: {
    query_blocked: "El filtro de seguridad bloqueó esta pregunta. Escríbala de otra manera.",
    unauthorized: "El servicio no acepta esta clave.",
    forbidden: "Esta clave no permite hacer eso.",
    not_found: "El servicio no tiene esa dirección.",
    method_not_allowed: "El servicio no acepta esa solicitud.",
    ingestion_running: "Los documentos ya se están indexando.",
    body_too_large: "La pregunta es demasiado grande.",
    unsupported_media_type: "El servicio no acepta ese tipo de contenido.",
    invalid_request: "La pregunta o la fecha no es válida. Quizás la pregunta es demasiado larga.",
    rate_limited: "Hubo demasiadas solicitudes en poco tiempo.",
    internal_error: "El servicio tuvo un error interno.",
    generation_failed: "El modelo de lenguaje no dio una respuesta.",
    overloaded: "El servicio está respondiendo otras preguntas.",
    auth_unavailable: "El servicio no puede verificar claves en este momento.",
    circuit_open: "El modelo de lenguaje está fallando y el servicio pausó su uso.",
    budget_exhausted: "El presupuesto del proyecto no permite esta pregunta.",
    ledger_unavailable: "El servicio no puede registrar sus costos en este momento.",
    index_unavailable: "El índice de documentos no está disponible.",
    store_unavailable: "Los datos del servicio no están disponibles.",
    model_unavailable: "El modelo de búsqueda no está disponible.",
    unexpected: "El servicio dio una respuesta que esta página no entiende.",
    network: "No hay conexión con el servicio.",
  },
  failure: {
    mayBeBilled:
      "Es posible que la pregunta se haya cobrado. Enviarla de nuevo puede costar otra vez.",
    requestId: (id) => `Solicitud: ${id}`,
    wait: (seconds) => `Puede volver a intentarlo en ${seconds} s.`,
  },
  keys: {
    title: "Claves de acceso",
    label: "Clave de API",
    hint: "Solo esta pestaña la conserva, y se olvida al recargar la página. El servicio decide su rol.",
    add: "Agregar clave",
    adding: "Verificando la clave…",
    invalid: "La clave no es válida.",
    repeated: (role) => `Ya hay una clave para ${role}. Quítela primero.`,
    added: "Rol",
    use: (role, client, id) => `${role}, cliente ${client}, clave ${id}`,
    remove: (role) => `Quitar la clave de ${role}`,
    rejected: "Rechazada",
    rejectedNotice: "El servicio rechazó esta clave. Quítela para agregar otra.",
    noneActive: "Seleccione un rol para continuar.",
    noKeys: "Agregue una clave para empezar a preguntar.",
  },
  chat: {
    conversation: (role) => `Conversación como ${role}`,
    empty: "Pregunte sobre la empresa, sus productos o lo que su rol permita leer.",
    independent: "Cada pregunta se responde por separado, sin las anteriores.",
    question: "Pregunta",
    date: "Fecha de referencia",
    dateHint: "Opcional. Por ejemplo, para saber qué contratos estaban activos ese día.",
    send: "Preguntar",
    pending: "Buscando fuentes y escribiendo la respuesta…",
    you: "Usted",
    answer: "Respuesta",
  },
  answer: {
    abstained: "Sin evidencia suficiente",
    degraded: "Búsqueda limitada",
    cached: "Respuesta guardada",
    sources: "Fuentes",
    openSource: (number, document) => `Abrir la fuente ${number}: ${document}`,
    model: "Modelo",
    retrieval: "Búsqueda",
    generation: "Redacción",
    cost: "Costo",
    notApplicable: "no corresponde",
  },
  evidence: {
    title: (number) => `Fuente ${number}`,
    document: "Documento",
    section: "Sección",
    level: "Nivel de acceso",
    passage: "Fragmento citado",
    close: "Cerrar la fuente",
  },
  status: {
    label: "Servicio",
    loading: "verificando…",
    ready: "listo",
    notReady: (checks) => `no está listo: ${checks}`,
    unreachable: "sin conexión",
    checks: {
      qdrant: "base de datos",
      index: "índice de documentos",
      model: "modelo de búsqueda",
      ledger: "registro de costos",
      keys: "claves de acceso",
    },
  },
};

export const MESSAGES: Record<Language, Messages> = { en, es };
