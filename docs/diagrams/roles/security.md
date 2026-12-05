# Security workflow

Role: `security`. This is an operational workflow, not a permission grant; module RBAC, branch scoping, custom access, authentication and endpoint checks remain authoritative.

```mermaid
flowchart LR
    A["Start assigned security shift"] --> B["Record employee attendance"]
    B --> C["Perform assigned premises / access duties"]
    C --> D{"Incident or leave request?"}
    D -->|Incident| E["Report through permitted support / operational path"]
    D -->|Leave| F["Submit LeaveApplication for approval"]
    D -->|Neither| G["Complete shift and check out"]
    E --> H["Complete shift / hand off"]
    F --> H
    G --> H
    H --> I["Review own payslip when payroll is disbursed"]
```
