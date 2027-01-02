# Blueprint de Arquitectura — Sistema RAG Profesional (Insurellm)

> **Propósito de este documento:** Ser la **fuente principal de conocimiento** del proyecto. **No es una spec monolítica:** define el sistema objetivo, las decisiones tecnológicas, los límites de arquitectura, el presupuesto de modelos y el mapa de fases para que cada cambio se especifique en **specs pequeñas, enfocadas y falsables** dentro de `specs/<fase-o-feature>/spec.md`.

---

## 1. Resumen ejecutivo

Construiremos un sistema **RAG (Retrieval-Augmented Generation)** completo, bilingüe (**ES ↔ EN**), resiliente y observable sobre la base de conocimiento de **Insurellm** (`knowledge-base/`).

| Dimensión | Decisión |
|---|---|
| **Objetivo** | Responder preguntas en español e inglés con citas verificables, control de acceso (RBAC), abstención honesta y evaluación cuantitativa continua. |
| **LLM principal** | API comercial de **Anthropic** (`Haiku 5.5` para desarrollo/demo y evaluación de rutina; `Sonnet 5.6` para evaluaciones finales y escalado). |
| **Vector Store** | **Qdrant** local virtualizado en **Docker** (persistencia en volumen, pre-filtrado nativo por metadatos). |
| **Búsqueda** | Híbrida dentro de **Qdrant**: **Dense + Sparse (BM25 nativo)** fusionada con **RRF**. **Reranker** desacoplado, activado solo si demuestra mejora medible. |
| **Interfaces** | **FastAPI** (API REST), **CLI** (ingesta, consulta y evals) y **UI web de chat** con panel de métricas de evaluación y desempeño. |
| **Evaluación** | Golden dataset previo al retrieval, métricas deterministas de IR y operación, **DeepEval** con `Haiku 5.5` (rutina) y `Sonnet 5.6` (subconjunto final), y comparación contra un **baseline sin RAG**. |
| **Presupuesto objetivo** | **\$3,05** de uso planificado sobre un tope de **\$5,00** (39% de margen). Recalculado con el piloto medido de la Fase 6. |
| **Seguridad** | **RBAC** aplicado en la recuperación (*pre-filtering*), defensa contra *prompt injection*, redacción de PII en logs y *cost guard*. |

---

## 2. Diagnóstico del Knowledge Base (`knowledge-base/`)

El corpus actual contiene **76 archivos Markdown** (~304 KB de texto, ~40.500 palabras, ~75.000 tokens estimados), todos en **inglés**, organizados en 4 dominios:

| Carpeta | Docs | Palabras (aprox.) | Contenido y estructura | Sensibilidad / RBAC por defecto |
|---|---:|---:|---|---|
| `company/` | 4 | ~2.000 | Visión general, cultura, carreras, historia | `public` |
| `products/` | 8 | ~4.500 | `Summary`, `Features`, `Pricing`, `2025-2026 Roadmap` | `public` |
| `contracts/` | 32 | ~22.300 | Fecha, duración, tier, pago mensual, renovación, soporte, firmas | `sales` |
| `employees/` | 32 | ~11.800 | Datos personales (DOB), rol, ubicación, **salarios**, historial y evaluaciones | `hr_confidential` |

### Hallazgos reales que condicionan la arquitectura

1. **Idioma cruzado (ES ↔ EN):** el corpus está en inglés, pero el sistema debe soportar consultas y respuestas en **español e inglés**.
2. **Datos sensibles (PII / compensación):** los salarios y evaluaciones de `employees/` no deben filtrarse a usuarios sin permiso; los contratos (`contracts/`) contienen precios y términos comerciales.
3. **Inconsistencias y preguntas numéricas:** `company/overview.md` afirma *"32 active contracts"*, pero su propio desglose por producto suma `7 + 7 + 6 + 6 + 3 + 4 + 2 + 2 = 37`. Los archivos reales son **32, exactamente 4 por producto**: el total coincide y el desglose no (solo Homellm es correcto). Esto confirma la necesidad de:
   - extraer **metadatos estructurados** en ingesta,
   - exigir **citas exactas** por documento y sección,
   - permitir que el sistema **reporte contradicciones** cuando dos fuentes discrepan en vez de inventar un número.
4. **Contratos incompletos o con plazo inicial vencido:** algunos conservan campos sin completar (`[Start Date]` en Apex Reinsurance y Belvedere Insurance, `[Insert Start Date]` en Greenstone) y otros ya superaron su plazo inicial (ej. TechDrive: octubre de 2024, 12 meses). La metadata debe admitir valores nulos, y toda pregunta sobre contratos "activos" requiere una **fecha de referencia explícita** (`as_of_date`) y considerar la renovación automática.
5. **Formatos heterogéneos:** la fecha aparece como `Contract Date`, `Effective Date` o dentro de una cláusula. El extractor debe reportar cobertura por campo y nunca inventar valores faltantes.
6. **El corpus completo entra en el contexto de Haiku 5.5** (1M tokens). Por eso el valor de RAG debe demostrarse contra un baseline sin retrieval (sección 10).

### Procedencia de los datos

Insurellm y todas las personas, salarios y contratos del corpus son **ficticios**. El README debe indicarlo y acreditar el origen. Los 76 archivos son idénticos a `week5/knowledge-base/` del repositorio público del curso [`ed-donner/llm_engineering`](https://github.com/ed-donner/llm_engineering) (licencia **MIT**, © 2024 Ed Donner). La atribución y el texto de la licencia están en `THIRD_PARTY_NOTICES.md`.

---

## 3. Stack tecnológico y decisiones clave

| Capa | Tecnología elegida | Justificación / Notas |
|---|---|---|
| **Lenguaje y gestión** | Python **3.12** (fijado con `uv`), Pydantic v2 | Tipado estricto y validación de configuración al arrancar. Se fija 3.12 para reducir riesgos de compatibilidad con dependencias de ML. |
| **LLM (Generación y Juez)** | API de **Anthropic** (`claude-haiku-5-5`, `claude-sonnet-5-6`) | Bajo costo y máxima velocidad en desarrollo/rutina con Haiku; mayor rigor y eliminación de sesgo de auto-evaluación con Sonnet en evals finales. |
| **Embeddings (decisión crítica)** | **Adaptador local primero** detrás del puerto `Embedder` (inicial: `intfloat/multilingual-e5-small`, 384 dim.; comparación offline: `BAAI/bge-m3`) + **1 collection por modelo en Qdrant** | **Importante:** Anthropic no ofrece endpoint nativo de embeddings. Se implementa primero solo el adaptador local (costo \$0) para validar ES ↔ EN. El equipo de referencia tiene 4 núcleos y 14 GB de RAM, sin GPU NVIDIA detectada, por lo que se empieza con el modelo liviano. E5 requiere los prefijos `query: ` y `passage: `. En una fase posterior se evaluará **`voyage-4`** (aprovechando sus **200M tokens gratis**) según resultados de retrieval y volumen de tokens. |
| **Vector Store** | **Qdrant** en Docker (`docker-compose.yml`) | Excelente soporte de *payload filtering* para RBAC, snapshots, métricas de salud y paridad local/producción. |
| **Índice léxico** | **Sparse vectors BM25 en Qdrant** (`qdrant/bm25`, calculado por el servidor, con modificador `IDF`) | Captura términos exactos (nombres, productos, montos). Comparte almacenamiento, ciclo de vida y **filtro RBAC** con la búsqueda densa: evita un segundo índice que sincronizar y proteger. |
| **Fusión y Reranking** | **RRF** en la Query API de Qdrant + reranker multilingüe opcional | Fijar `k` de RRF explícitamente (valor inicial `60`; el valor por defecto de Qdrant es `2`). El reranker queda **desactivado por defecto**: se habilita solo si mejora `nDCG@k`/`MRR` con latencia aceptable en CPU. Si falla o supera su timeout, se degrada a RRF. |
| **API Backend** | **FastAPI** + Uvicorn | Contratos tipados con Pydantic y contrato OpenAPI 3.1 publicado en [`docs/openapi.json`](openapi.json), sin páginas de documentación interactiva. Un solo proceso en loopback. Sin streaming: las citas se validan después de la generación, así que el texto parcial podría retirarse ([ADR-0007](adr/0007-rest-api-keys-and-budget-reservations.md)). |
| **CLI** | **Typer** + Rich | Comandos claros para ingesta incremental, `reindex` por modelo de embeddings (Fase 4), consulta interactiva, ejecución de evals y diagnóstico. |
| **Frontend (UI Chat + Métricas)** | **React + Vite + TypeScript + Tailwind CSS** con gráficos (Recharts/ECharts) | **Confirmado.** Control total sobre UX/UI, estética cuidada, visualización clara de citas, cambio de rol (RBAC) y dashboard de métricas (`09-web-ui-metrics`). El mismo servicio entrega el build estático ([ADR-0008](adr/0008-same-origin-web-ui-with-keys-in-memory.md)). |
| **Evaluación** | **DeepEval** + módulo propio de métricas de IR y telemetría | DeepEval cubre `Faithfulness`, `Answer Relevancy` y `Answer Correctness` con juez Anthropic. Las métricas de retrieval (`Recall@k`, `Precision@k`, `Hit Rate@k`, `MRR`, `nDCG@k`) y `Abstención correcta` se calculan de forma **determinista** (costo \$0). |
| **Observabilidad** | Logs estructurados JSON (`structlog` / stdlib JSON) + SQLite local para histórico de evals y trazas | Permite calcular `p50`/`p95`, costo por consulta y tasa de errores sin levantar un stack pesado desde el día 1. |
| **Citas** | Bloques `search_result` de la **Messages API** con `citations.enabled: true` | La API devuelve `source`, `cited_text` e índices del bloque citado, sin parsear citas escritas por el modelo. La unidad mínima citable es el bloque: dividir los chunks en bloques cortos para obtener citas precisas. |
| **Calidad** | `pytest`, `ruff`, `mypy`, GitHub Actions (CI) | Tests unitarios, de integración y de contrato; verificación automática en cada PR **desde la Fase 0**. |

---

## 4. Arquitectura del sistema

La arquitectura sigue **puertos y adaptadores (clean/hexagonal ligero)**: la lógica de negocio depende de protocolos en `domain/ports.py`, no de SDKs concretos. La CLI y la API comparten el mismo pipeline de consulta (`application/query.py`): los mismos guardrails, caché, retrieval, citas, costos y trazas.

```mermaid
flowchart TB
    subgraph Ingesta["Pipeline de Ingesta (Offline / Idempotente)"]
        KB["knowledge-base/*.md"] --> L["Loader + Hash SHA-256"]
        L --> M["Extractor de Metadata + RBAC"]
        M --> C["Chunker Markdown (H1/H2/H3 + max tokens)"]
        C --> EMB["Embedder Multilingüe"]
        EMB --> Q[("Qdrant (Docker)\nCalcula BM25 en el servidor")]
        C --> Q
    end

    subgraph Online["Pipeline de Consulta (Online / Resiliente)"]
        U["UI Chat / Cliente HTTP"] --> API["FastAPI: API key con rol + Rate Limit"]
        CLI["CLI (rag ask)"] --> QP
        API --> QP["Query Processor (Detección idioma + Traducción/Expansión para BM25)"]
        QP --> HY["Consulta híbrida Qdrant\n(Dense + BM25, un único filtro RBAC, RRF)"]
        HY --> RR["Reranker opcional\n(Timeout y Fallback a RRF)"]
        RR --> AB{"Gate de Evidencia\n(score mínimo)"}
        AB -- "Insuficiente" --> ABS["Abstención Estructurada\n(no alucina)"]
        AB -- "Suficiente" --> GEN["Generador Anthropic\n(citas nativas search_result, anti-injection)"]
        GEN --> VER["Verificador de Citas + Cost Guard"]
        ABS --> OUT["Respuesta + Citas + Traza"]
        VER --> OUT
    end

    subgraph EvalObs["Observabilidad y Evaluación"]
        OUT --> TEL[("Store de Trazas y Métricas (SQLite/JSONL)")]
        DS["evals/dataset.jsonl"] --> RUN["Runner: IR Determinista + DeepEval"]
        RUN --> J1["Juez Rutina: Haiku 5.5"]
        RUN --> J2["Juez Final: Sonnet 5.6"]
        RUN --> TEL
        TEL --> DASH["Sección de Métricas en UI"]
    end

    Q --> HY
```

---

## 5. Estrategia de modelos, presupuesto (\$5) y decisión de escalado

El proyecto sigue un plan estricto de asignación de presupuesto sobre **\$5,00** totales, reservando el **39% como margen**.

### Modelos, IDs de API y precios de referencia (`configs/pricing.yaml`)

| Modelo | Claude API ID | Latencia | Precio Input / MTok | Precio Output / MTok | Rol en este proyecto |
|---|---|---|---:|---:|---|
| **Claude Haiku 5.5** | `claude-haiku-5-5` | Fastest | \$0,10 (≤100k tokens) | \$0,50 (≤100k tokens) | Desarrollo, demo y evaluaciones de rutina |
| **Claude Sonnet 5.6** | `claude-sonnet-5-6` | Fast | \$2,00 | \$10,00 | Evaluaciones finales y escalado puntual |
| Claude Opus 5.6 | `claude-opus-5-6` | Moderate | \$4,00 | \$20,00 | Fuera del plan inicial de \$5 |
| Claude Fable 5.2 | `claude-fable-5-2` | Moderate | \$8,00 | \$40,00 | Fuera del plan inicial de \$5 |

### Asignación de presupuesto objetivo (\$3,05 / \$5,00)

| Uso | Volumen estimado | Modelo | Costo estimado |
|---|---|---|---:|
| Preguntas de desarrollo y demo | 1.500 consultas | **Haiku 5.5** | \$0,75 |
| Baseline sin RAG | 1 corrida del golden dataset, con prompt caching | **Haiku 5.5** | \$0,10 |
| Evaluaciones de rutina | 150 casos × 3 métricas | **Haiku 5.5** | \$0,60 |
| Evaluaciones finales | 15 casos × 3 métricas | **Sonnet 5.6** | \$1,05 |
| Ampliación de la Fase 6 tras el piloto (evaluación y baseline) | — | **Haiku 5.5** y **Sonnet 5.6** | \$0,55 |
| **Total planificado** | — | — | **\$3,05** |
| **Margen de seguridad** | — | — | **\$1,95** |

**Supuestos (provisionales):** ~8 llamadas al juez por caso, con ~2.000 tokens de entrada y ~500 de salida cada una. Resulta en ~\$0,004 por caso con Haiku y ~\$0,07 con Sonnet: evaluar 100 casos con Sonnet costaría ~\$7 y excedería el tope. DeepEval realiza varias llamadas por métrica, y los tokens de razonamiento de Sonnet 5.6 (siempre activo) se cobran como salida.

**Piloto obligatorio:** antes de cualquier corrida completa, evaluar **5 casos** con cada juez, registrar llamadas, tokens y costo reales, y recalcular esta tabla. Los 5 casos cuentan dentro de los volúmenes indicados.

**Resultado del piloto (Fase 6, 5 casos de `calibration`, \$0,604 en total con un primer intento detenido):**

| Medida por caso | Baseline sin RAG | RAG |
|---|---:|---:|
| Generación con Haiku 5.5 (promedio, con escrituras de caché) | \$0,0427 | \$0,0007 |
| Juez Haiku 5.5 | \$0,0007 (3 llamadas) | \$0,0017 (6 llamadas) |
| Juez Sonnet 5.6 | \$0,0042 (1 llamada) | \$0,0456 (6 llamadas) |

El corpus permitido ocupa 25.081 tokens para `viewer`, 129.317 para `sales`, 79.023 para `hr` y 183.259 para `admin`. Escribir en caché el prefijo de `admin` cuesta ~\$0,115 porque supera los 100.000 tokens. Con estas cifras, las corridas completas de la Fase 6 costarían ~\$1,50 y la fase ~\$2,10, por encima de los \$1,75 asignados al principio a evaluación y baseline. El 2026-12-31 se aprobó subir ese límite a \$2,30, con el piloto incluido.

**Costo real de la Fase 6:** \$2,232 de \$2,30. Las cuatro corridas completas costaron \$1,628: baseline `all` \$0,364, RAG `all` \$0,050, baseline `final` \$0,363 y RAG `final` \$0,851. Esta última superó la proyección (\$0,72) porque se reanudó una vez para repetir 3 casos con fallos del juez.

> **Precio por tramo:** en Haiku 5.5, un prompt de más de 100.000 tokens paga \$0,50 / \$2,50 por MTok. El *Cost Guard* debe contemplar ambos tramos y las tarifas de caché.

> **Por qué Sonnet 5.6 en la evaluación final:** evita el sesgo de que **Haiku 5.5** sea el único que corrige sus propias respuestas y da una medida más confiable antes de cerrar una versión.

### Protocolo de 4 pasos para decidir si cambiar de modelo

```mermaid
flowchart TD
    S1["1. Correr 30–50 preguntas de prueba con Haiku 5.5"] --> S2{"¿Recall@k es bajo?"}
    S2 -- "Sí" --> FIX_R["2. Arreglar el RETRIEVAL\n(chunking, embeddings, BM25, query ES->EN, reranker)\nUn modelo más caro no puede usar un chunk que no llegó"]
    FIX_R --> S1
    S2 -- "No (Recall bueno)" --> S3{"¿Fallan Faithfulness o Correctness?"}
    S3 -- "No" --> OK["Mantener Haiku 5.5"]
    S3 -- "Sí" --> FIX_P["3. Ajustar primero el PROMPT\n(grounding, citas, idioma, abstención)"]
    FIX_P --> S3B{"¿Sigue fallando?"}
    S3B -- "No" --> OK
    S3B -- "Sí" --> S4["4. Correr las mismas preguntas con Sonnet 5.6\n(~$0,50 por 50, sin contar el juez) y comparar métricas"]
```

### Controles técnicos de costo (*Cost Guard*)

- **Caché de respuestas/evaluaciones** particionado por rol sobre 17 dimensiones (`query_hash` NFC, `role`, `model_id`, `prompt_version`, `prompt_sha256`, `index_state_hash`, configuración de retrieval/reranker y `as_of_date`), excluyendo respuestas respaldadas por `hr_confidential` ([ADR-0005](adr/0005-resilience-cache-guardrails-and-prompt-versioning.md)).
- **Límite duro configurable** (`MAX_BUDGET_USD`, `MAX_COST_PER_QUERY_USD`) que alerta o bloquea llamadas si se acerca al tope.
- **Reservas durables** ([ADR-0007](adr/0007-rest-api-keys-and-budget-reservations.md)): cada llamada paga reserva su costo estimado en `<ledger_path>.reservations.sqlite3` antes de enviarse, en una transacción exclusiva entre hilos y procesos. Se rechaza si gasto + reservas + estimación supera el tope. El ledger JSONL sigue siendo el único registro de gasto.
- **Reservas sin resolver:** si el proceso muere o no se puede registrar el costo, la reserva queda y reduce el presupuesto disponible, porque la llamada pudo facturarse. `rag budget --release-stale` convierte las de más de una hora en gasto estimado: **no devuelve presupuesto**.
- **Cálculo en tiempo real** de costo por llamada a partir de `input_tokens`, `output_tokens` y tabla de precios en `configs/pricing.yaml`.

---

## 6. Estructura objetivo del repositorio

```text
rag_system/
├── .github/workflows/ci.yml        # Lint, tipos y tests desde la Fase 0
├── knowledge-base/                 # Corpus original (solo lectura)
├── docs/
│   ├── ARCHITECTURE.md             # Este documento (fuente principal para specs)
│   └── openapi.json                # Contrato publicado de la API REST
├── specs/                          # Specs pequeñas y falsables por fase/feature
│   └── <feature-slug>/
│       ├── spec.md
│       └── tasks.md
├── configs/
│   ├── settings.yaml               # Chunking, top_k, RRF, thresholds, timeouts, modelos
│   └── pricing.yaml                # Precios por millón de tokens (Haiku 5.5, Sonnet 5.6)
├── src/rag_system/
│   ├── config.py                   # Pydantic Settings (.env + YAML)
│   ├── domain/
│   │   ├── models.py               # Document, Chunk, Citation, Role, QueryResult, EvalRecord
│   │   └── ports.py                # Tokenizer, Embedder, VectorStore, Reranker, LLMClient
│   ├── application/
│   │   ├── factories.py            # Construcción de los adaptadores
│   │   ├── query.py                # Pipeline de consulta compartido por la CLI y la API
│   │   ├── ingestion.py            # Ingesta en segundo plano y consultas que se superponen
│   │   └── stats.py                # Métricas operativas para la CLI y la API
│   ├── security/
│   │   ├── api_keys.py             # API keys con rol: solo se guardan sus digests
│   │   ├── rbac.py                 # Roles, permisos y traducción a un único filtro Qdrant
│   │   └── guardrails.py           # Sanitización, límites, anti prompt-injection, redacción PII
│   ├── ingestion/
│   │   ├── loader.py               # Lectura recursiva + SHA-256
│   │   ├── metadata.py             # doc_type, entity, product, date, access_level
│   │   ├── chunker.py              # Split por encabezados Markdown + sub-split entre líneas
│   │   └── pipeline.py             # Orquestación idempotente (altas/cambios/bajas)
│   ├── retrieval/
│   │   ├── query_processor.py      # Detección de idioma ES/EN + expansión/traducción para BM25
│   │   ├── model_files.py          # Descarga y verificación del modelo local
│   │   ├── dense.py                # Vectorización densa de documentos y consultas (ONNX)
│   │   ├── qdrant_store.py         # Adaptador de Qdrant: BM25 en el servidor y filtro RBAC
│   │   ├── hybrid.py               # Consulta híbrida en Qdrant: filtro RBAC + RRF
│   │   └── reranker.py             # Cross-Encoder desacoplado con fallback
│   ├── generation/
│   │   ├── prompts.py              # Prompts versionados (sistema, citas, abstención)
│   │   ├── anthropic_transport.py  # Único emisor de pedidos pagos: retries, circuit breaker y ledger
│   │   ├── anthropic_client.py     # Adaptador Anthropic con tracking de tokens y costo
│   │   └── service.py              # Gate de evidencia, generación, validación de citas
│   ├── resilience/
│   │   ├── policies.py             # Timeouts, retries (backoff + jitter), circuit breaker
│   │   ├── pricing.py              # Lectura y validación de configs/pricing.yaml
│   │   ├── cost_guard.py           # Topes de gasto y ledger de costos
│   │   ├── reservations.py         # Reservas durables de presupuesto (SQLite)
│   │   └── cache.py                # Caché de consultas y evals
│   ├── observability/
│   │   ├── telemetry.py            # Logging JSON, correlation_id, timings por etapa
│   │   └── store.py                # Persistencia SQLite de trazas y corridas de evaluación
│   ├── evaluation/
│   │   ├── ir_metrics.py           # Recall@k, Precision@k, Hit Rate@k, MRR, nDCG@k
│   │   ├── judge.py                # Juez de Anthropic para DeepEval, con telemetría desactivada
│   │   ├── generation_metrics.py   # Faithfulness, Relevancy, Correctness (juez configurable)
│   │   ├── runner.py               # Corridas durables y reanudables, con tope de gasto
│   │   ├── baseline.py             # Baseline sin RAG (corpus permitido completo en contexto)
│   │   ├── abstention.py           # Evaluación determinista de abstención correcta
│   │   ├── aggregates.py           # Agregación p50/p95, costo/consulta, tasa de errores
│   │   ├── operations.py           # Métricas operativas de `rag stats`
│   │   └── report.py               # Umbrales y comparación entre RAG y baseline
│   ├── cli/
│   │   ├── main.py                 # CLI con Typer (ingest, ask, budget, stats, etc.)
│   │   ├── api_key.py              # rag api-key create, list y revoke
│   │   ├── eval.py                 # rag eval y rag eval-report
│   │   └── serve.py                # rag serve: verificaciones, carga del modelo y proceso Uvicorn
│   └── api/
│       ├── app.py                  # Composición del servicio FastAPI
│       ├── auth.py                 # Autenticación, rate limit y autorización de /v1
│       ├── middleware.py           # ID y log de cada request, límite del body
│       ├── errors.py               # Errores RFC 9457 sin datos enviados por el cliente
│       ├── openapi.py              # Esquema OpenAPI: errores y credenciales
│       ├── routes/                 # health, me, query, ingest, operations (metrics, evals, traces) y web
│       └── schemas.py              # Contratos REST tipados
├── web/                            # UI de Chat (React + Vite + TS + Tailwind); el dashboard es `09-web-ui-metrics`
│   ├── src/
│   │   ├── api/                    # Cliente tipado, comparado con docs/openapi.json
│   │   ├── components/             # Keys, selector de rol, chat, respuesta, evidencia y estado
│   │   ├── i18n/                   # Textos en español e inglés
│   │   └── state/                  # Keys y conversaciones en memoria
│   ├── e2e/                        # Pruebas en Chromium, que inicia pytest
│   └── package.json
├── evals/
│   ├── dataset.jsonl               # Golden dataset (30–50+ preguntas ES/EN, roles, abstención)
│   └── reports/                    # Reportes JSON/Markdown de corridas de evaluación
├── tests/
│   ├── unit/
│   ├── integration/
│   └── contract/
├── docker-compose.yml              # Servicio Qdrant (y opcionalmente API/web en fase final)
├── pyproject.toml
├── Makefile
├── README.md                       # En inglés: demo, resultados y procedencia de datos
├── LICENSE                         # MIT
├── THIRD_PARTY_NOTICES.md          # Atribución del corpus
├── .gitignore                      # Incluye .env
└── .env.example
```

---

## 7. Datos, chunking, metadatos y RBAC

### Estrategia de chunking

- **Primer nivel:** división por encabezados Markdown (`#`, `##`, `###`) para respetar límites semánticos (`Pricing`, `Renewal`, `Compensation History`, `Roadmap`).
- **Segundo nivel:** si una sección supera `max_tokens` (valor inicial: `400` tokens con `overlap` de `40`), dividirla entre líneas. Una línea que por sí sola supera el máximo se divide entre palabras.
- **Contextual header injection:** anteponer una línea breve de contexto a cada chunk antes de embeber (ej.: `[type=contract | product=Carllm | client=TechDrive Insurance | section=Renewal]`) para mejorar la recuperación cuando un párrafo pierde su sujeto.

### Payload mínimo por chunk en Qdrant

```json
{
  "chunk_id": "uuid-v5-determinista",
  "doc_id": "contracts/Contract with TechDrive Insurance for Carllm.md",
  "doc_type": "contract",
  "entity": "TechDrive Insurance",
  "product": "Carllm",
  "section": "Renewal",
  "language": "en",
  "access_level": "sales",
  "content_hash": "sha256-del-documento",
  "chunk_index": 2,
  "token_count": 185,
  "contract_date": "2025-05-02",
  "embedding_model": "modelo@revisión",
  "fingerprint": "sha256-de-todo-lo-que-determina-el-documento-indexado",
  "text": "..."
}
```

### Matriz RBAC (aplicada en *pre-filtering*, nunca solo en el prompt)

| Rol | `public` (`company/`, `products/`) | `sales` (`contracts/`) | `hr_confidential` (`employees/`) |
|---|:---:|:---:|:---:|
| `public` / `viewer` | Sí | No | No |
| `sales` | Sí | Sí | No |
| `hr` | Sí | No | Sí |
| `admin` | Sí | Sí | Sí |

> **Regla de seguridad:** si un usuario con rol `viewer` pregunta por el salario de un empleado, el retriever **jamás** devuelve esos chunks; el sistema debe responder con abstención/falta de acceso sin revelar si el dato existe.

> **Único punto de control:** una sola función traduce el rol a un filtro de Qdrant, aplicado a las ramas densa y sparse. El puerto `VectorStore` exige un rol en toda búsqueda; no existe una variante sin filtro.

> **Alcance del selector de rol:** el selector de la UI es una herramienta de demostración, no autenticación. La API obtiene el rol de la API key, que el servidor verifica, y nunca de un rol enviado por el cliente. Por eso, cambiar de rol en la UI es usar la key de otro rol: la persona agrega una key por rol, y cada key tiene su propia conversación.

### Collections en Qdrant (1 por modelo de embeddings) y comando `reindex` (Fase 4)

- **Convención de nombre:** `<prefix>_<model_slug>_<dim>` (ej. `insurellm_multilingual_e5_small_384`, `insurellm_bge_m3_1024`, y a futuro `insurellm_voyage_4_<dim>`).
- **Por qué:** incluir el nombre del modelo y la dimensión evita colisiones al cambiar de embedder y permite **comparar modelos lado a lado** sin sobrescribir índices.
- **Comando CLI `reindex` (Fase 4, junto con el segundo modelo):** comando explícito (ej. `rag reindex --embedder <modelo> [--recreate]`) que:
  1. crea la collection correspondiente si no existe (validando dimensión y métrica de distancia),
  2. re-embebe e indexa el corpus completo (vectores densos y sparse en el mismo punto),
  3. registra `index_version` y `embedding_model` para trazabilidad en las evaluaciones.
- **Alcance inicial:** implementar **solo el adaptador local** en la primera etapa; evaluar el salto a **`voyage-4`** (200M tokens gratis) después de medir las métricas iniciales y el consumo real de tokens.

### Ingesta idempotente e incremental

El estado de la ingesta vive en Qdrant, sin manifiesto local (ver [ADR-0002](adr/0002-ingestion-state-and-embedding-runtime.md)).

1. Dividir todo el corpus y calcular el `fingerprint` de cada documento: textos de los chunks, metadatos con su nivel de acceso, y modelos denso y BM25. El identificador de cada punto depende de ese valor.
2. Validar todo el corpus antes de la primera escritura.
3. Comparar los identificadores esperados con los que existen en Qdrant:
   - **Sin cambios:** omitir, sin calcular embeddings ni escribir.
   - **Modificado:** borrar chunks antiguos de ese `doc_id` e insertar los nuevos.
   - **Eliminado del disco:** purgar sus chunks huérfanos en Qdrant.

Si una corrida se interrumpe, la siguiente completa el índice.

---

## 8. Estrategia bilingüe (ES ↔ EN)

Como los 76 documentos están en inglés y las consultas pueden llegar en **español o inglés**:

1. **Detección de idioma** de la consulta (`es` / `en`).
2. **Retrieval semántico (Dense):** embeddings multilingües para cruzar `ES → EN` directamente en el mismo espacio vectorial.
3. **Retrieval léxico (BM25):** si la consulta está en español, generar una **expansión/traducción breve de términos clave al inglés** para no perder matches exactos (`"salario"` → `"salary compensation"`, `"renovación"` → `"renewal"`).
   - Opción económica: glosario/diccionario de dominio + traducción ligera solo cuando el idioma detectado sea `es`.
4. **Generación:** responder **siempre en el mismo idioma de la pregunta**.
5. **Citas:** mantener las citas apuntando al `doc_id` y `section` original en inglés (con extracto fiel del chunk recuperado).

---

## 9. Resiliencia, seguridad y guardrails

| Aspecto | Mecanismo |
|---|---|
| **Timeouts** | Timeout explícito por componente (Qdrant, Reranker, Anthropic). |
| **Retries** | Backoff exponencial con *jitter* solo en errores transitorios no facturados (`429`, `500`, `503`, `529`, `ConnectError`, `ConnectTimeout`), respetando `Retry-After`. Los fallos ambiguos post-envío (`502`, `504`, cualquier otro `5xx` no listado, `ReadTimeout`, `WriteTimeout`, `ReadError`, `RemoteProtocolError`) **no se reintentan** y registran costo estimado para proteger el tope de \$5 ([ADR-0005](adr/0005-resilience-cache-guardrails-and-prompt-versioning.md)). |
| **Circuit Breaker** | Apertura temporal ante fallos consecutivos del proveedor externo para evitar cascadas. |
| **Degradación elegante** | Si el reranker falla o hace timeout, continuar con ranking RRF y marcar `degraded: true` en la respuesta y la traza. |
| **Anti prompt-injection** | Tratar el texto recuperado como **datos no confiables** delimitados en el prompt; prohibir seguir instrucciones embebidas dentro de documentos. |
| **Abstención verificable** | Abstenerse sin llamar al LLM si la evidencia no supera un umbral calibrado con el golden dataset. Usar la **similitud densa** (o el score del reranker, si está activo), nunca el score RRF: depende del ranking y no mide relevancia absoluta. |
| **Privacidad en logs** | Opción para redactar/hashear consultas y evitar volcar contenido `hr_confidential` en texto plano en logs de consola. |
| **Autenticación** | API keys aleatorias, cada una con un solo rol, que se crean, listan y revocan con `rag api-key`. El archivo `0600` guarda digests SHA-256. Una revocación rige desde el request siguiente. Un archivo dañado o con permisos de más cierra `/v1` con `503`. |
| **Rate limiting y entrada** | En la API, 30 requests por minuto por key y 30 autenticaciones fallidas por minuto por dirección, sin bloquear las keys válidas. Body de hasta 64 KiB, preguntas de hasta 2.000 caracteres y campos desconocidos rechazados. |
| **Concurrencia en la API** | Hasta 4 consultas a la vez, sin cola: la siguiente recibe `503` con `Retry-After`. Una sola ingesta a la vez; una respuesta que se superpone con ella se marca `degraded: true` y no se guarda en caché. |
| **Errores de la API** | `application/problem+json` (RFC 9457) con un `code` estable y el `request_id`, sin valores enviados, mensajes de excepción ni rutas de archivos. |
| **Interfaz web** | Mismo origen que la API y `Content-Security-Policy` estricta, sin `unsafe-inline`. Las keys y las conversaciones viven solo en la memoria de la pestaña. El texto de las respuestas no es confiable: se muestran pocos elementos de Markdown, y nunca HTML, enlaces ni imágenes ([ADR-0008](adr/0008-same-origin-web-ui-with-keys-in-memory.md)). |
| **Exposición** | Solo loopback, porque las keys viajan sin TLS. Sin CORS. TLS y exposición pública quedan para la Fase 9. |

---

## 10. Evaluación y observabilidad

### Catálogo completo de métricas

Las definiciones formales de las métricas deterministas de retrieval y su agregación (`recall_gap`, `MRR`, desempate de documentos repetidos en `nDCG@k`) están especificadas en `specs/01-golden-dataset/spec.md` (`S4`).

| Categoría | Métrica | Método de cálculo | Objetivo / Uso |
|---|---|---|---|
| **Retrieval** | `Recall@k` | Determinista (vs `gold_doc_ids` / `gold_chunks`) | ¿Llegaron los documentos necesarios? (Primera métrica a mirar) |
| **Retrieval** | `Precision@k` | Determinista | Proporción de chunks recuperados que son realmente relevantes |
| **Retrieval** | `Hit Rate@k` | Determinista | % de consultas con al menos 1 chunk relevante en top-`k` |
| **Retrieval** | `MRR` | Determinista | Qué tan arriba aparece el primer resultado relevante |
| **Retrieval** | `nDCG@k` | Determinista (relevancia graduada opcional) | Calidad global del ordenamiento |
| **Generación** | `Faithfulness` (Groundedness) | **DeepEval** (juez Anthropic) | % de afirmaciones respaldadas por el contexto recuperado |
| **Generación** | `Answer Relevancy` | **DeepEval** (juez Anthropic) | Pertinencia de la respuesta frente a la pregunta |
| **Generación** | `Answer Correctness` | **DeepEval** (juez Anthropic vs `expected_answer`) | Exactitud factual y cobertura respecto a la respuesta esperada |
| **Generación** | `Abstención correcta` | Determinista + verificación de flags | % de preguntas sin evidencia o sin permiso donde el sistema se abstuvo correctamente |
| **Operación** | Latencia `p50` / `p95` (retrieval) | Telemetría por etapa (`ms`) | Rendimiento de Qdrant + BM25 + RRF + Reranker |
| **Operación** | Latencia `p50` / `p95` (generación) | Telemetría por etapa (`ms`) | Rendimiento de la API de Anthropic |
| **Operación** | Costo por consulta | Tokens × `configs/pricing.yaml` | Control del presupuesto de \$5 |
| **Operación** | Tasa de errores | `errores / total_requests` | Salud y resiliencia operativa |

### Diseño del Golden Dataset (`evals/dataset.jsonl`)

Se construye **antes del retrieval (Fase 1)** y se versiona. Cada caso incluye pregunta, idioma, rol, categoría, partición (`calibration` o `report`), comportamiento esperado, respuesta esperada, `as_of_date` cuando corresponda y `evidence` (pares `{doc_id, quote}` copiados del corpus, de los cuales se deriva `gold_doc_ids`). Separar un subconjunto de calibración de otro de reporte evita ajustar umbrales sobre los mismos casos que se publican.

Apuntar inicialmente a **30–50 preguntas** bien balanceadas:
- Preguntas **directas de 1 documento** (ES y EN).
- Preguntas **multi-documento** (comparaciones, agregaciones).
- Preguntas **con nombres/números exactos** (donde BM25 brilla).
- Preguntas **de control RBAC** (usuario `viewer` intentando leer `employees/` o `contracts/`).
- Preguntas **sin respuesta en el KB** (para medir `Abstención correcta`).
- Preguntas sobre **contradicciones reales** (ej. total de 32 contratos vs desglose que suma 37 vs 4 archivos por producto).
- Preguntas **temporales y con datos faltantes** (contratos vencidos o con campos sin completar).

### Umbrales de aceptación (provisionales)

Se ratifican en la spec de cada fase, con las primeras mediciones a la vista. Una vez aprobados, no se relajan sin registrar el motivo.

| Métrica | Umbral inicial | Tipo |
|---|---:|---|
| Chunks no autorizados recuperados (RBAC) | **0** | Bloqueante |
| Citas que apuntan a un chunk recuperado | **100%** | Bloqueante |
| `Recall@5` global | ≥ 0,85 | Objetivo |
| Diferencia de `Recall@5` entre ES y EN | ≤ 0,10 | Objetivo |
| `Abstención correcta` | ≥ 0,90 | Objetivo |
| `Faithfulness` | ≥ 0,85 | Objetivo |

### Baseline sin RAG

Pregunta a responder: **¿para qué usar RAG si el corpus entra completo en el contexto?** Se ejecuta el mismo golden dataset con Haiku 5.5 y todos los documentos permitidos para el rol en el prompt, con prompt caching. Se comparan correctitud, citas, abstención, latencia, costo por consulta y comportamiento al crecer el corpus. **El resultado se publica aunque no favorezca a RAG.**

**Resultado (2026-12-31, partición `report`, [reporte completo](../evals/reports/rag-20261231T224013Z-175e32.md)):** con este corpus, que entra completo en el contexto, el baseline responde mejor y RAG cuesta mucho menos.

| Métrica | RAG | Baseline | Mejor |
|---|---:|---:|---|
| Corrección (22 casos, juez Haiku) | 0,718 | 0,941 | Baseline |
| Corrección (15 casos, juez Sonnet) | 0,827 | 0,960 | Baseline |
| Relevancia (22 casos, juez Haiku) | 0,970 | 0,936 | RAG |
| Relevancia (15 casos, juez Haiku) | 0,924 | 0,958 | Baseline |
| Abstenciones falsas | 4 de 22 | 0 de 22 | Baseline |
| Abstenciones correctas | 10 de 10 | 10 de 10 | Empate |
| Costo medio de generación por consulta | \$0,00045 | \$0,01088 | RAG |
| Latencia total p50 / p95 | 3,2 s / 5,8 s | 3,5 s / 6,4 s | RAG |

- **Umbrales:** se cumplen los dos bloqueantes y todos los objetivos, salvo `Faithfulness` (0,817 con el juez de rutina, por debajo de 0,85).
- **Causa principal:** no es el retrieval (`Recall@5` de 1,0). RAG pierde por 4 abstenciones falsas, por las preguntas temporales y por una pregunta que combina varios documentos. En 2 de esas abstenciones el gate de evidencia frenó la pregunta antes de generar.
- **Límite conocido:** cuando dos chunks empatan en el último puesto de RRF, Qdrant puede devolver cualquiera de los dos. Ocurre en 1 de las 22 preguntas y explica el `Recall@5` de 0,967 en la corrida con el juez final.
- **Costo del baseline:** incluye una reanudación que repitió 2 casos y volvió a escribir 2 prefijos en caché. Sin esas 2 generaciones repetidas, el promedio es \$0,0105.
- **Alcance:** la muestra es chica y los resultados son descriptivos, sin afirmar significancia estadística.

### Juez LLM en DeepEval

- **Rutina:** `Haiku 5.5` (control de regresión barato en cada iteración).
- **Final / Hitos:** `Sonnet 5.6` sobre un subconjunto fijo de 15 casos (auditoría independiente para evitar auto-evaluación de Haiku).

---

## 11. Diseño UX/UI de la interfaz web (`web/`)

La UI prioriza **claridad, confianza y trazabilidad**, evitando ruido visual y respetando principios modernos de UX/UI (jerarquía clara, contraste accesible, tipografía legible, modo oscuro o claro según el sistema, diseño responsivo y estados vacíos/carga/error cuidados).

> **Estado:** el chat está construido (`08-web-ui-chat`). El dashboard y el inspector quedan para `09-web-ui-metrics`. `/v1/query` no devuelve scores, y las trazas no guardan preguntas, respuestas ni pasos intermedios: lo que dependa de esos datos requiere una decisión en esa spec.

### Secciones principales

1. **Chat Principal (`/`)**
   - Encabezado con el estado del servicio (`/ready`) y el selector de idioma de la interfaz (español o inglés).
   - Barra lateral con las keys agregadas, que funciona como **selector de rol RBAC**. Cada key tiene una conversación, que se pierde al recargar la página. Cada pregunta se responde por separado.
   - Área de conversación: respuestas limpias con **chips de citas numeradas**, indicador de modelo usado (`Haiku 5.5` / `Sonnet 5.6`), badge de **abstención** o **degradación** cuando aplique, y metadatos compactos por mensaje (`retrieval ms`, `gen ms`, `costo \$`).
   - Panel lateral desplegable de **Fuentes / Evidencia**: muestra el documento, la sección, el nivel de acceso y el fragmento exacto que respalda cada cita. No muestra scores, que solo ordenan resultados. Hasta 768 píxeles de ancho es un diálogo modal.
2. **Dashboard de Evaluación y Desempeño (`/metrics`)**
   - **Tarjetas KPI** con resumen ejecutivo y barra de presupuesto consumido (`\$X.XX / \$5.00`).
   - **Bloque Retrieval:** `Recall@k`, `Precision@k`, `Hit Rate@k`, `MRR`, `nDCG@k` (gráficos de barras y evolución entre corridas).
   - **Bloque Generación:** `Faithfulness`, `Answer Relevancy`, `Answer Correctness`, `Abstención correcta` + indicador de qué juez generó la corrida (`Haiku 5.5` vs `Sonnet 5.6`).
   - **Bloque Operación:** latencia `p50` y `p95` comparando **Retrieval vs Generación**, costo promedio/acumulado por consulta y tasa de errores.
   - **Comparativa de corridas:** permite comparar `Haiku 5.5` vs `Sonnet 5.6` o versión de prompt A vs B (materializando el protocolo de 4 pasos).
3. **Inspector de Consultas / Trazas (`/traces`)** *(opcional en la fase de UI)*
   - Tabla filtrable por rol, idioma, abstención, error o modelo.
   - Detalle paso a paso: query original → query expandida → top-k dense vs BM25 → RRF → rerank → prompt/respuesta.

---

## 12. Plan de fases y mapa de Specs derivables

Cada fase está pensada para traducirse en **1 o 2 specs pequeñas y falsables** en `specs/<slug>/spec.md`:

| Fase | Nombre | Alcance principal | Spec(s) sugerida(s) | Criterio de salida (hecho) |
|---|---|---|---|---|
| **Fase 0** | **Fundación y CI** | Estructura `src/`, `pyproject.toml`, `configs/`, `.env.example`, `.gitignore`, licencia, README inicial, `docker-compose.yml` con Qdrant, logging base, `Makefile` y GitHub Actions. | `00-foundation` | Qdrant saludable, config validada, smoke tests y CI en verde. |
| **Fase 1** | **Golden Dataset y Métricas IR** | Dataset v1 (30–50 casos), esquema validado, métricas IR deterministas y umbrales. | `01-golden-dataset` | Dataset revisado por una persona; métricas verificadas contra ejemplos calculados a mano. |
| **Fase 2** | **Ingesta, Chunking y RBAC** | Loader SHA-256, metadata, chunker con contexto, matriz RBAC e ingesta idempotente de vectores densos y sparse. | `02-ingestion-pipeline` | Los 76 docs indexados, re-run sin cambios = 0 re-embeds, filtros RBAC testeados. |
| **Fase 3** | **Flujo mínimo de punta a punta** | Búsqueda densa con RBAC, Haiku 5.5, citas nativas, abstención básica, registro de costo con límite duro y comando `ask` en la CLI. | `03-walking-skeleton` | **Primera demo visible:** pregunta ES/EN por CLI con citas válidas, y primera medición de IR. |
| **Fase 4** | **Retrieval Híbrido (ES/EN)** | Query processor bilingüe, BM25 + RRF en Qdrant, comando `reindex`, comparación `e5-small` vs `bge-m3` y experimento de reranker. | `04-hybrid-retrieval` | Umbrales de retrieval cumplidos; cada componente agregado justifica su mejora sobre la Fase 3. |
| **Fase 5** | **Resiliencia y Cost Guard completo** | Prompts versionados, gate calibrado, retries/timeouts/circuit breaker, caché y guardrails. | `05-generation-resilience` | Fallos simulados degradan correctamente; abstención dentro del umbral; presupuesto respetado. |
| **Fase 6** | **Evaluación y Baseline** | Piloto de costos, runner DeepEval (Haiku rutina / Sonnet final), baseline sin RAG, persistencia SQLite y comandos `eval` y `stats`. | `06-evaluation-suite` | Reporte reproducible de IR + Generación + Operación y comparación RAG vs baseline. |
| **Fase 7** | **API REST (FastAPI)** | Comandos `rag serve` y `rag api-key`. Endpoints públicos `/health`, `/ready` y `/openapi.json`; con API key, `/v1/query` (todos los roles) y `/v1/ingest`, `/v1/metrics`, `/v1/evals` y `/v1/traces` (solo `admin`). Rate limiting, reservas de presupuesto y pruebas de contrato. | `07-api-service` | OpenAPI limpio, `p50`/`p95` registrados por etapa, tests de integración y RBAC verdes. |
| **Fase 8** | **UI Web (Chat + Métricas)** | Chat con citas y selector de rol + dashboard de métricas y comparativa de corridas. | `08-web-ui-chat` y `09-web-ui-metrics` | Flujo E2E validado en navegador, responsivo y accesible, sin errores de consola/red. |
| **Fase 9** | **Publicación** | Endurecimiento, documentación operativa, README final con resultados y demo pública con límite de gasto o, en su defecto, video. | `10-release` | Una persona externa entiende el proyecto desde el README, ve la demo y puede reproducirlo. |

---

## 13. Checklist de decisiones confirmadas

- [x] IDs exactos de modelo Anthropic confirmados: `claude-haiku-5-5` y `claude-sonnet-5-6` (precios documentados en `configs/pricing.yaml`).
- [x] Embeddings: **adaptador local primero**, **1 collection por modelo en Qdrant** con nombre y dimensión en el identificador, y comando CLI `reindex` (Fase 4). Evaluación futura de `voyage-4` (200M tokens gratis) según métricas y consumo de las primeras fases.
- [x] Stack de UI confirmado: `web/` con **React + Vite + TypeScript + Tailwind CSS**.
- [x] Estado de la ingesta en Qdrant, sin manifiesto local (ADR-0002).
- [x] BM25 como sparse vectors, calculado por el servidor de Qdrant, con un único filtro RBAC y `k` de RRF explícito.
- [x] Citas nativas de Anthropic mediante bloques `search_result`.
- [x] Embedder inicial `multilingual-e5-small`; en Fase 4 se adoptó `bge-m3` INT8 híbrido como default tras los resultados medidos en `report` y el reranker queda desactivado por defecto ([ADR-0004](adr/0004-hybrid-retrieval-multi-model-and-reranker.md)).
- [x] Golden dataset antes del retrieval, baseline sin RAG y CI desde la Fase 0.
- [x] API con keys ligadas a un rol, en lugar de usuarios con JWT, y reservas durables de presupuesto ([ADR-0007](adr/0007-rest-api-keys-and-budget-reservations.md)).
- [x] Python 3.12 y `make` como task runner.
- [x] Procedencia de `knowledge-base/` verificada (MIT, `ed-donner/llm_engineering`) y código propio bajo licencia **MIT**.
- [ ] Elegir formato de publicación (demo pública o video) antes de la Fase 9.
- [ ] Pendiente para cuando comencemos: crear `ANTHROPIC_API_KEY` en `.env` (Fase 0) y confirmar si `knowledge-base/` se ingesta tal cual (incluyendo las inconsistencias de contratos como casos de prueba del golden dataset).

## Siguiente paso

`ai-workflow` y las *High-Risk Surfaces* de `AGENTS.md` ya están configurados. Redactar `specs/00-foundation/spec.md` (y su `tasks.md`) tomando este blueprint como referencia.
