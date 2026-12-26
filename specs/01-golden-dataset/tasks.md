# Implementation Tasks: `01-golden-dataset`

- **Spec Reference:** `specs/01-golden-dataset/spec.md` (`Status` must be `Approved` before execution)
- **Delivery Strategy:** Bottom-up TDD (`Red -> Green -> Refactor`), reviewable vertical slices (`<= 400` authored changed lines per commit).

---

## Task Breakdown

### `T1`: Case schema
- **Covers Spec IDs:** `S1.4`, `S1.5`
- **Dependencies:** `None`
- **Route:** `worker`
- **Risk Tier:** `high (PII and compensation data in error messages)`
- **Target Modules / Files:** `src/rag_system/domain/__init__.py`, `src/rag_system/domain/models.py`, `src/rag_system/evaluation/__init__.py`, `src/rag_system/evaluation/dataset.py`, `tests/unit/test_dataset_schema.py`
- **Acceptance Criteria:**
  - [ ] RED: table-driven tests fail for each rule of the schema table, for a sentinel in each rejected value, and for `gold_doc_ids`.
  - [ ] GREEN: tests pass on immutable `Case` and `Evidence` models. Whether `doc_id` exists is not checked here (`S2`).
  - [ ] The commit has at most 400 changed lines.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T2`: JSONL loader
- **Covers Spec IDs:** `S1.1`, `S1.2`, `S1.3`, `S1.4`
- **Dependencies:** `T1`
- **Route:** `worker`
- **Risk Tier:** `high (PII and compensation data in error messages)`
- **Target Modules / Files:** `src/rag_system/evaluation/dataset.py`, `tests/unit/test_dataset_loader.py`
- **Acceptance Criteria:**
  - [ ] RED: table-driven tests fail for each defect of `S1.2` and `S1.3`, and for a sentinel in each kind of defective line.
  - [ ] GREEN: tests pass, and one error reports all defective lines.
  - [ ] The commit has at most 400 changed lines.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T3`: Evidence check against the corpus
- **Covers Spec IDs:** `S2`
- **Dependencies:** `T2`
- **Route:** `worker`
- **Risk Tier:** `high (PII and compensation data in error messages)`
- **Target Modules / Files:** `src/rag_system/evaluation/dataset.py`, `tests/unit/test_dataset_evidence.py`
- **Acceptance Criteria:**
  - [ ] RED: tests on a temporary corpus fail for an unknown document, an absent quote, a repeated quote, an absolute path, `..`, a linked file, a linked directory, and the sentinel of `S2.3`.
  - [ ] GREEN: tests pass.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T4`: Retrieval metrics and aggregation
- **Covers Spec IDs:** `S4`
- **Dependencies:** `T1`
- **Route:** `worker`
- **Risk Tier:** `medium`
- **Target Modules / Files:** `src/rag_system/evaluation/ir_metrics.py`, `tests/unit/test_ir_metrics.py`
- **Acceptance Criteria:**
  - [ ] RED: tests with literal, hand-derived values fail, including repeated documents, short rankings, a language with only `abstain` cases, and the invalid inputs of `S4.3` and `S4.5`.
  - [ ] GREEN: tests pass. No expected value is calculated by the code under test.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T5`: Dataset rules
- **Covers Spec IDs:** `S3.2`, `S3.3`, `S3.4`, `S3.5`, `S3.6`
- **Dependencies:** `T3`
- **Route:** `worker`
- **Risk Tier:** `high (RBAC reference)`
- **Target Modules / Files:** `tests/contract/dataset_rules.py`, `tests/contract/test_dataset_rules.py`
- **Acceptance Criteria:**
  - [ ] RED: each rule function fails to reject a violating synthetic example.
  - [ ] GREEN: each rule rejects its violations and accepts a valid synthetic example; problems hold only identifiers and field names.
  - [ ] The commit has at most 400 changed lines.
- **Verification Command:** `make lint && make fmt && make test`
- **Status:** `[ ] pending`

### `T6`: Dataset v1
- **Covers Spec IDs:** `S3.1`, `S3.2`, `S3.3`, `S3.4`, `S3.5`, `S3.6`
- **Dependencies:** `T5`
- **Route:** `worker`
- **Risk Tier:** `high (RBAC reference; hr_confidential passages)`
- **Target Modules / Files:** `evals/dataset.jsonl`, `tests/contract/test_golden_dataset.py`, `tests/contract/conftest.py`, `tests/contract/test_make_targets.py`
- **Acceptance Criteria:**
  - [ ] RED: the contract test fails without the dataset.
  - [ ] The wheel test copies `evals/` into its temporary project and finds none of its files in the wheel.
  - [ ] GREEN: the 48 cases pass, with every quote copied from the corpus.
  - [ ] Each `no_answer` note lists the terms searched, in English, and the documents read.
  - [ ] `git diff --stat -- knowledge-base/` is empty.
- **Verification Command:** `make lint && make fmt && make test && make build && make scan`
- **Status:** `[ ] pending`

### `T7`: Documentation
- **Covers Spec IDs:** `S6.1`
- **Dependencies:** `T4`, `T6`
- **Route:** `worker`
- **Risk Tier:** `medium`
- **Target Modules / Files:** `docs/ARCHITECTURE.md`, `GLOSSARY.md`, `README.md`
- **Acceptance Criteria:**
  - [ ] The documents match the implemented schema and metrics; the blueprint stays in Spanish.
- **Verification Command:** `make test`
- **Status:** `[ ] pending`

### `T8`: Human review of the dataset
- **Covers Spec IDs:** `S3.7`, `S5`
- **Dependencies:** `T6`, `T7`
- **Route:** `human-only`
- **Risk Tier:** `high (RBAC reference)`
- **Target Modules / Files:** `evals/dataset.review.yaml`, `evals/dataset.jsonl` (corrections only), `tests/contract/test_golden_dataset.py`
- **Acceptance Criteria:**
  - [ ] The agent presents the 24 pairs in the conversation, in batches, without writing them to other files; the user reviews them and requests corrections or confirms.
  - [ ] RED: the test of `S5.2` fails without the record, with each malformed variant of `S5.1`, and with a different hash.
  - [ ] GREEN: after the user's explicit confirmation, the agent writes the record, and the test passes in the same commit.
- **Verification Command:** `make lint && make fmt && make test && make scan`
- **Status:** `[ ] pending`
