# Accountant workflow

Role: `accountant`. This is an operational workflow, not a permission grant; module RBAC, branch scoping, custom access, authentication and endpoint checks remain authoritative.

```mermaid
flowchart LR
    A["Review payment proof and fee records"] --> B["Complete admission Level 1 payment approval"]
    B --> C["Reconcile installments, refunds and receipts"]
    C --> D["Review / approve reimbursement claims"]
    D --> E["Generate monthly PayrollRun"]
    E --> F["Review payslips and adjustments"]
    F --> G["Disburse approved payroll"]
```
