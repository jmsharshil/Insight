# Parent workflow

Role: `parents`. This is an operational workflow, not a permission grant; module RBAC, branch scoping, custom access, authentication and endpoint checks remain authoritative.

```mermaid
flowchart LR
    A["Sign in and select linked student"] --> B["View permitted timetable, fees and attendance"]
    B --> C["View published exam results"]
    C --> D{"Student leave request awaits parent?"}
    D -->|Yes| E["Approve / reject linked student's leave request"]
    D -->|No| F["Continue monitoring student"]
    E --> G["Route approved request to administrative review"]
```
