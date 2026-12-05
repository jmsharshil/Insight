# `payroll` - payroll run and payslips

This standalone process diagram covers the `payroll` custom API app. Endpoint permissions and branch scope remain authoritative.

```mermaid
flowchart LR
    A["Configure branch late policy and eligible employee data"] --> B["Accountant / super admin generates PayrollRun"]
    B --> C["Compute PaySlip records and linked payroll inputs"]
    C --> D["Review and adjust payslips / extra-hours approvals"]
    D --> E{"Payroll approval"}
    E -->|Changes needed| D
    E -->|Branch manager / super admin approves| F["Approve PayrollRun"]
    F --> G["Accountant / super admin disburses"]
    G --> H["Employees view own payslips"]
```
