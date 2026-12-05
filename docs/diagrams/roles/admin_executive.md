# Admin Executive workflow

Role: `admin_executive`. This is an operational workflow, not a permission grant; module RBAC, branch scoping, custom access, authentication and endpoint checks remain authoritative.

```mermaid
flowchart LR
    A["Open assigned student operations queue"] --> B["Maintain student and batch information"]
    B --> C["Record or correct attendance"]
    C --> D["Assist timetable and payroll administration"]
    D --> E["Review routed student-leave requests"]
    E --> F["Escalate exceptional approvals"]
```
