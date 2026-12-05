# Front Desk workflow

Role: `front_desk`. This is an operational workflow, not a permission grant; module RBAC, branch scoping, custom access, authentication and endpoint checks remain authoritative.

```mermaid
flowchart LR
    A["Receive inquiry or walk-in"] --> B["Create / update Lead and contact details"]
    B --> C["Arrange counselling or campus follow-up"]
    C --> D["Record permitted interaction and handoff"]
    D --> E{"Lead ready for admission?"}
    E -->|Yes| F["Refer to counsellor / admission workflow"]
    E -->|No| G["Keep lead in follow-up queue"]
```
