# House Keeping workflow

Role: `house_keeping`. This is an operational workflow, not a permission grant; module RBAC, branch scoping, custom access, authentication and endpoint checks remain authoritative.

```mermaid
flowchart LR
    A["Start assigned shift"] --> B["Record employee attendance"]
    B --> C["Perform assigned facilities work"]
    C --> D{"Leave needed?"}
    D -->|Yes| E["Submit LeaveApplication for approval"]
    D -->|No| F["Complete shift and check out"]
    E --> F
    F --> G["Review own payslip when payroll is disbursed"]
```
