# Branch Manager workflow

Role: `branch_manager`. This is an operational workflow, not a permission grant; module RBAC, branch scoping, custom access, authentication and endpoint checks remain authoritative.

```mermaid
flowchart LR
    A["Review branch dashboard and workload"] --> B["Oversee branch leads, admissions and student records"]
    B --> C["Coordinate batches, timetable, attendance and fees"]
    C --> D["Review student / staff leave when assigned by approval flow"]
    D --> E["View payroll and approve PayrollRun"]
    E --> F["Escalate exceptions to super admin"]
```
