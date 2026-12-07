# `reimbursements` - expense claim review

This standalone process diagram covers the `reimbursements` custom API app. Endpoint permissions and branch scope remain authoritative.

```mermaid
flowchart LR
    A["Eligible employee submits Reimbursement with proof"] --> B["Validate claimant, branch and claim data"]
    B --> C["Accountant review when required"]
    C --> D{"Approve or reject"}
    D -->|Reject| E["Store rejection and return outcome"]
    D -->|Approve| F["Authorized approver approves claim"]
    F --> G["Link approved claim to PayrollRun / PaySlip when applicable"]
    G --> H["Expose claim summary and status"]
```
