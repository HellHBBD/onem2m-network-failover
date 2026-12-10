# Shared contract assets

Each schema corresponds to a fixture by filename. All fixtures are synthetic examples, not test results. `status.active_path` is the newest confirmed/observed state, whereas `latest_telemetry.active_path` can lag because it was sampled before the switch. Never infer command success solely from telemetry. JSON Schema checks structure, not authorization, event ordering, cross-record semantics, freshness or actual CSE behavior. These require runtime tests.

Contract changes require review by A/B/C; update docs, schemas, examples and consumer tests together.

`openapi.yaml` is OpenAPI 3.1 in JSON-compatible YAML syntax. Schema references are relative local files; validation runs offline. `python-api.md` fixes the client boundary. `measurement` defines JSONL records. Contract tests include synthetic negative examples for selected cross-field and cross-record rules; these are not runtime authorization or control tests.
