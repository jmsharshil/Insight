# Senior Business Development Manager workflow

Role: `senior_bdm`. This is an operational workflow, not a permission grant; module RBAC, branch scoping, custom access, authentication and endpoint checks remain authoritative.

```mermaid
flowchart LR
    A["Sign in"] --> B{"Explicit accessible_modules / additional_roles configured?"}
    B -->|No| C["Default RBAC fallback: support and settings only"]
    B -->|Yes| D["Open only explicitly granted modules"]
    D --> E{"CRM endpoint authorizes requested action?"}
    E -->|Yes| F["Work assigned lead / sales task"]
    E -->|No| G["Request access or route task to authorized role"]
    C --> H["Escalate access requirement to administrator"]
    F --> I["Record permitted outcome"]
    G --> H
```
