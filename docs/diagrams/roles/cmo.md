# CMO workflow

Role: `cmo`. This is an operational workflow, not a permission grant; module RBAC, branch scoping, custom access, authentication and endpoint checks remain authoritative.

```mermaid
flowchart LR
    A["Review CRM and sales activity"] --> B["Monitor lead / campaign and branch outcomes"]
    B --> C["Review sales attendance first-stage approvals when submitted"]
    C --> D{"Approve?"}
    D -->|Yes| E["Forward to super admin for final approval"]
    D -->|No| F["Return with rejection / correction reason"]
    E --> G["Review permitted reports and operational trends"]
```
