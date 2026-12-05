# Admin Senior Executive workflow

Role: `admin_senior_executive`. This is an operational workflow, not a permission grant; module RBAC, branch scoping, custom access, authentication and endpoint checks remain authoritative.

```mermaid
flowchart LR
    A["Receive branch-scoped student or academic task"] --> B["Update assigned student, batch or attendance records"]
    B --> C["Coordinate fee, exam and result administration"]
    C --> D["Review student-leave requests when routed"]
    D --> E["Record outcome and escalate decisions outside endpoint authority"]
```
