# Senior Tele Caller workflow

Role: `senior_tele_caller`. This is an operational workflow, not a permission grant; module RBAC, branch scoping, custom access, authentication and endpoint checks remain authoritative.

```mermaid
flowchart LR
    A["Review assigned caller / lead workload"] --> B["Make or monitor follow-up calls"]
    B --> C["Record permitted lead stages and next actions"]
    C --> D{"Requires counselling or field visit?"}
    D -->|Yes| E["Route to counsellor / sales"]
    D -->|No| F["Keep in call-back queue"]
    E --> G["Track handoff outcome"]
    F --> G
```
