# Counsellor workflow

Role: `counsellor`. This is an operational workflow, not a permission grant; module RBAC, branch scoping, custom access, authentication and endpoint checks remain authoritative.

```mermaid
flowchart LR
    A["Review assigned leads and admissions"] --> B["Contact applicant and record follow-up"]
    B --> C["Explain course, batch and fee options"]
    C --> D{"Applicant proceeds?"}
    D -->|No| E["Schedule follow-up or update lead outcome"]
    D -->|Yes| F["Complete admission details and documents"]
    F --> G["Route payment / approval through authorized roles"]
    G --> H["Follow enrollment and student onboarding"]
```
