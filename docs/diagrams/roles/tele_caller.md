# Tele Caller workflow

Role: `tele_caller`. This is an operational workflow, not a permission grant; module RBAC, branch scoping, custom access, authentication and endpoint checks remain authoritative.

```mermaid
flowchart LR
    A["Open assigned call list"] --> B["Call lead and record outcome"]
    B --> C{"Interested?"}
    C -->|No / later| D["Set follow-up and next contact"]
    C -->|Yes| E["Escalate warm lead to counsellor / sales"]
    D --> F["Continue permitted lead updates"]
    E --> F
```
