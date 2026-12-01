# Paper Checker workflow

Role: `paper_checker`. This is an operational workflow, not a permission grant; module RBAC, branch scoping, custom access, authentication and endpoint checks remain authoritative.

```mermaid
flowchart LR
    A["Open assigned paper / marksheet"] --> B["Review submitted answers"]
    B --> C["Enter marks and feedback"]
    C --> D{"Clarification required?"}
    D -->|Yes| E["Raise CheckerQuery for authorized review"]
    D -->|No| F["Submit marking"]
    E --> F
    F --> G["Authorized workflow publishes result"]
```
