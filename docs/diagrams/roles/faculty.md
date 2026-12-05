# Faculty workflow

Role: `faculty`. This is an operational workflow, not a permission grant; module RBAC, branch scoping, custom access, authentication and endpoint checks remain authoritative.

```mermaid
flowchart LR
    A["Review assigned batch and timetable"] --> B["Check in through faculty QR flow when used"]
    B --> C["Teach scheduled session"]
    C --> D["Submit SessionReport and covered chapters"]
    D --> E["Record / verify attendance or request extra hours"]
    E --> F["Support assigned exam / marking tasks where authorized"]
    F --> G["Review own payroll / operational notifications when accessible"]
```
