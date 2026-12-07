# Associate Business Development Manager workflow

Role: `associate_bdm`. This is an operational workflow, not a permission grant; module RBAC, branch scoping, custom access, authentication and endpoint checks remain authoritative.

```mermaid
flowchart LR
    A["Open permitted CRM / sales queue"] --> B["Review assigned prospects and follow-ups"]
    B --> C["Record permitted calls, visits and lead updates"]
    C --> D{"Prospect ready to convert?"}
    D -->|Yes| E["Refer to counsellor / admission handoff"]
    D -->|No| F["Schedule next sales action"]
    E --> G["Track outcome within assigned access"]
    F --> G
```
