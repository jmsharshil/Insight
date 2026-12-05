# `schofee_finance` - finance partner application

This standalone process diagram covers the `schofee_finance` custom API app. Endpoint permissions and branch scope remain authoritative.

```mermaid
flowchart LR
    A["Create or retrieve FinanceApplication for Admission"] --> B["Create applicant / co-applicant participants"]
    B --> C["Collect and verify partner-required OTP / identity steps"]
    C --> D["Upload and link FinanceDocument records"]
    D --> E["Map local course to partner course"]
    E --> F["Create partner student / loan request"]
    F --> G{"Partner response / required action"}
    G -->|Pending action| C
    G -->|Complete| H["Return finance status to admission / payment workflow"]
```
