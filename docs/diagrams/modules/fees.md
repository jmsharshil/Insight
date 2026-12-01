# `fees` - student fees, payments and refunds

This standalone process diagram covers the `fees` custom API app. Endpoint permissions and branch scope remain authoritative.

```mermaid
flowchart LR
    A["Configure FeeStructure and bank account"] --> B["Assign StudentFee and installment plan"]
    B --> C["Applicant / student submits payment"]
    C --> D{"Provider or offline payment?"}
    D -->|Provider| E["Verify webhook / payment status"]
    D -->|Offline| F["Record proof and transaction"]
    E --> G["Authorized user verifies payment"]
    F --> G
    G --> H["Update fee balance and generate / regenerate receipt"]
    H --> I{"Refund requested?"}
    I -->|Yes| J["Create refund; authorized reviewer processes it"]
    I -->|No| K["Show fee overview / report"]
```
