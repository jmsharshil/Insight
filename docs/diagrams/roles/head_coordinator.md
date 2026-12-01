# Head Coordinator workflow

Role: `head_coordinator`. This is an operational workflow, not a permission grant; module RBAC, branch scoping, custom access, authentication and endpoint checks remain authoritative.

```mermaid
flowchart LR
    A["Review academic operations"] --> B["Coordinate batches, subjects and timetable"]
    B --> C["Coordinate faculty and attendance"]
    C --> D["Prepare exam and result operations"]
    D --> E["Review routed academic / student-leave work"]
    E --> F["Escalate branch or final approval decisions"]
```
