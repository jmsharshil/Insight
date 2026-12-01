# `auditlog` - audit history

This standalone process diagram covers the `auditlog` custom API app. Endpoint permissions and branch scope remain authoritative.

```mermaid
flowchart LR
    A["Authenticated activity is recorded by audit integration"] --> B["AuditLog stores actor, organization and request/action details"]
    B --> C["Authorized user filters audit entries"]
    C --> D{"Lookup"}
    D -->|By user| E["Read that user's audit history"]
    D -->|By record| F["Read audit detail"]
    C --> G["Flush operation when authorized"]
```
