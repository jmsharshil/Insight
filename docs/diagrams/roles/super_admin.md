# Super Admin workflow

Role: `super_admin`. This is an operational workflow, not a permission grant; module RBAC, branch scoping, custom access, authentication and endpoint checks remain authoritative.

```mermaid
flowchart LR
    A["Configure organization and branches"] --> B["Create users, assign roles and access"]
    B --> C["Oversee CRM, admissions and academic records"]
    C --> D["Finalize eligible admissions"]
    D --> E["Review cross-branch operations and audit trail"]
    E --> F["Generate / approve payroll; accountant or super admin disburses"]
    F --> G["Resolve escalations and monitor reports"]
```
