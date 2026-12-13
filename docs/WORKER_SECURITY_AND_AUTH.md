# DESIGNOO — Worker Security, Trust Channels, and Authentication (`WORKER_SECURITY_AND_AUTH.md`)

> **Phase Boundary Notice:** Phase 1 defines the JSON Schemas, security contracts, `ErrorCode` taxonomy, `ExpectedJobContext` schema/TypeScript interface, and fail-closed trust documentation. Phase 3 implements the authoritative TypeScript `ExpectedJobContext`, `SEM-08`–`SEM-15` Manifest semantic gates, registry activity/commercial-approval precedence, and alternative approval checks (`tests/contracts/manifest-semantics.ts`). Part 2 runtime components referenced below (PostgreSQL `designoo_worker_ro` client, S3/MinIO object fetcher, internal HTTPS mTLS Asset Registry client, FastAPI Bearer auth server, lease sweeper, and headless Blender execution) are **NOT implemented in Phases 1–3**.

## 1. Authoritative Trust Boundary & `ExpectedJobContext`

The Blender Worker (`WORKER_ENV` in `'dev' | 'pilot' | 'production'`, read strictly from worker process environment and never defaulted silently to `'pilot'`) **never** trusts client-supplied approval, confirmation, tenant IDs, storage keys, or mock flags inside `SceneManifest`.

### `ExpectedJobContext` Contract

Every semantic/runtime verification outside `dev` requires a server-constructed `ExpectedJobContext` (`common.v1.schema.json#/$defs/ExpectedJobContext`) injected by the caller / job claim handler:

- Required fields (`additionalProperties: false`): `organization_id` (UUID), `project_id` (UUID), `version_id` (UUID), `alternative_id` (UUID), `dss_id` (UUID), and `dss_schema_version` (`"1.0.0"`).
- **Pilot Source:** Server-side Pilot API job store or Phase 1/3 contract test harness constructed outside the submitted `SceneManifest`.
- **Future Production Source (Part 2):** Queried from PostgreSQL read-only role `designoo_worker_ro` (TLS `sslmode=verify-full`) by joining `render_jobs`, `projects`, `project_versions`, `design_alternatives`, and `dss_records`.
- **Fail-Closed Cross-Check:** Missing or invalid `ExpectedJobContext` in `pilot`/`production`, unexpected extra properties, malformed UUIDs/`dss_schema_version`, or any mismatch across `ExpectedJobContext`, `Manifest.job_context`, `authoritativeDss.{project_id, dss_id, schema_version}`, and `authoritativeAlternative.{organization_id, project_id, alternative_id, dss_id}`, MUST immediately halt dependent validation with `FORBIDDEN_TENANT_ACCESS`.

## 2. Authoritative Trust Channels & Validation Ownership

| Resource | Authoritative Owner (Phase 1–3 Spec / Part 2 Runtime) | Identity, Integrity & Fail-Closed Rules |
| :--- | :--- | :--- |
| **Structural Payloads** | JSON Schema Draft 2020-12 (`contracts/schemas/*.v1.schema.json`) | Structural shapes, enums, bounds, bidirectional confirmation (`D-5`), 6-gate commercial-approval invariants (`D-2`), and alternative feasibility/MVP-room rules (`D-3`, `D-6`). |
| **Job / Tenant / Version Metadata** | **Phase 1–3 TS:** `ExpectedJobContext` + `validateExpectedJobContext` + `SEM-14`/`SEM-15`<br>**Part 2 Runtime:** PostgreSQL `designoo_worker_ro` (TLS `verify-full`) | Worker verifies `organization_id`, `project_id`, `version_id`, `alternative_id`, `dss_id`, and `dss_schema_version` against authoritative rows/context before element parity checks (`FORBIDDEN_TENANT_ACCESS`). |
| **Immutable DSS & Alternative Bytes** | **Phase 1–3 TS:** `SEM-07`, `SEM-10`, `SEM-14`, `SEM-15`<br>**Part 2 Runtime:** Private Object Storage (`TRUSTED_STORAGE_HOST`, S3/MinIO IAM read-only) | Keys derived strictly as `dss/{project_id}/{dss_id}.json` and `alternatives/{project_id}/{alternative_id}.json` (`INVALID_STORAGE_KEY`); SHA-256 verified (`DSS_HASH_MISMATCH`, `ALTERNATIVE_HASH_MISMATCH`); `human_confirmed` & full `validateDssSemantics` enforced (`UNCONFIRMED_PRODUCTION_GEOMETRY`); `DesignAlternative.approval_status` checked (`ALTERNATIVE_NOT_APPROVED`); `rule_validation_passed` & `PLANNED` room status checked (`LAYOUT_RULE_VALIDATION_FAILED`, `LAYOUT_INTEGRITY_MISMATCH`). |
| **Asset & Material Registries** | **Phase 1–3 TS:** `asset-metadata.v1`, `material-registry.v1`, `SEM-06`, `SEM-10`<br>**Part 2 Runtime:** Internal HTTPS Registry (`ASSET_REGISTRY_URL`, mTLS + Bearer) | Authoritative lookup mandatory in `pilot`/`production` (`ASSET_REGISTRY_UNREACHABLE` if missing). Deterministic precedence: `ASSET_NOT_FOUND` -> `ASSET_INACTIVE` (`is_active !== true` in `pilot`/`production`) -> `ASSET_NOT_COMMERCIAL_APPROVED` (`commercial_approved !== true` or non-`approved` status or active revocation) -> `sku`/`asset_storage_key`/`asset_format` parity. Materials enforce `MATERIAL_NOT_FOUND` -> `ASSET_NOT_COMMERCIAL_APPROVED`. Historical catalog records with `is_active: false` remain schema-valid. |
| **Deliverables Staging & Promotion** | **Part 2 Runtime Only:** Object Storage (`staging/*` -> `deliverables/*`) | Outputs promote from staging to `deliverables/{project_id}/{job_id}/*` immediately prior to fenced `UPDATE ... WHERE status='uploading_deliverables' AND lease_generation=:gen`. |

## 3. Environment Mode Matrix (`dev` vs. `pilot` vs. `production`)

| Control | `dev` | `pilot` | `production` |
| :--- | :--- | :--- | :--- |
| **`ExpectedJobContext`** | Optional (enforced if provided) | **Mandatory** (`FORBIDDEN_TENANT_ACCESS`) | **Mandatory** (`FORBIDDEN_TENANT_ACCESS`) |
| **DSS `human_confirmed` & `SEM-07` Gate** | Optional unless `human_confirmed === true` or `status === 'confirmed'` | **Mandatory** (`UNCONFIRMED_PRODUCTION_GEOMETRY`) | **Mandatory** (`UNCONFIRMED_PRODUCTION_GEOMETRY`) |
| **`DesignAlternative.approval_status`** | Allows `draft` or `approved`; rejects `rejected` (`ALTERNATIVE_NOT_APPROVED`) | Requires `approved` (`ALTERNATIVE_NOT_APPROVED`) | Requires `approved` (`ALTERNATIVE_NOT_APPROVED`) |
| **Asset & Material Registries** | Verified if supplied | **Mandatory**; requires `commercial_approved: true` & `is_active: true` | **Mandatory**; requires `commercial_approved: true` & `is_active: true` |
| **`mock_fixture` Inputs (`SEM-10`)** | Allowed | Allowed if flags consistent | **Forbidden** (`MOCK_INPUT_FORBIDDEN_IN_PROD`) |
| **Camera Count (`SEM-09`)** | `1..5` | `3..5` | `3..5` |

## 4. Outbound Network Allowlist (Part 2 Target Architecture)

Worker containers run in a network-isolated subnet with **zero general internet access**. Egress firewall rules allow **only**:
1. PostgreSQL cluster (`DB_HOST:5432`, TLS).
2. Internal Object Storage host (`STORAGE_HOST:443`, TLS).
3. Internal Asset & Material Registry service (`ASSET_REGISTRY_HOST:443`, mTLS).

All external HTTP/HTTPS destinations, metadata endpoints (`169.254.169.254`), and arbitrary URLs are blocked at both network policy and schema/validation layers (`INVALID_STORAGE_KEY`).

## 5. API-to-Worker Authentication & Secret Rotation (Part 2 Target Architecture)

- **Transport & Auth:** Internal mTLS plus `Authorization: Bearer <WORKER_SHARED_SECRET>` on all `/v1/jobs/*` and `/health/details` endpoints.
- **Secret Storage:** Stored exclusively in server-side Secret Manager / environment variables (`WORKER_SHARED_SECRET_CURRENT`, `WORKER_SHARED_SECRET_NEXT`). Never placed in `VITE_*` or frontend bundles.
- **Zero-Downtime Rotation (every 90 days):** Populate `WORKER_SHARED_SECRET_NEXT` -> deploy -> switch API caller -> promote to `WORKER_SHARED_SECRET_CURRENT` -> remove old secret.

## 6. Status Guards, Lease Fencing & `INTERNAL_ERROR` Policy (Part 2 Target Architecture)

- Every state-changing DB `UPDATE` MUST guard on **expected `status`**, `worker_id` (when active), and **`lease_generation`**:
  - Active transition: `WHERE job_id = :id AND status = :expected_status AND worker_id = :wid AND lease_generation = :gen`.
  - Sweeper recovery on expired lease: atomically sets `status = 'retrying'`, `worker_id = NULL`, `lease_generation = lease_generation + 1`, `lease_expires_at = NULL`, `WHERE job_id = :id AND status = :expected_active_status AND lease_generation = :expected_gen` (never increments `attempt_count`).
- **Unexpected Exception Policy (`INTERNAL_ERROR`):** Any unhandled Python/runtime exception in any active state (`validating_manifest`, `verifying_assets`, `building_scene`, `exporting_assets`, `rendering`, `uploading_deliverables`) immediately terminates any child process group (`os.killpg`), cleans `/tmp/designoo_jobs/{job_id}`, writes sanitized diagnostics (no secrets/credentials logged), and performs a fenced transition to terminal `failed` with `error_code = 'INTERNAL_ERROR'`.

## 7. Logging & Sensitive-Data Handling

- Never log Bearer tokens, DB passwords, full client design brief text, or raw DXF coordinates in error summaries.
- Blender runs as unprivileged non-root UID with `--factory-startup --disable-autoexec` and read-only manifest input; user strings are never interpolated into Python code.
