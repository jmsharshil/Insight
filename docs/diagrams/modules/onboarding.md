# `onboarding` - admission and enrollment

This standalone process diagram covers the `onboarding` custom API app. Endpoint permissions and branch scope remain authoritative.

```mermaid
flowchart LR
    A["Create Admission, optionally linked to Lead"] --> B["Complete applicant details and upload documents"]
    B --> C["Select fee structure / payment method"]
    C --> D{"Payment path"}
    D -->|Online| E["Create link and verify payment webhook"]
    D -->|Offline| F["Submit evidence for payment verification"]
    D -->|Finance| G["Link finance application and required documents"]
    E --> H["Accountant Level 1 payment approval when required"]
    F --> H
    G --> H
    H --> I{"Admission decision"}
    I -->|Needs correction / rejected| J["Return for correction or reject"]
    I -->|Level 1 approved| K["Super admin finalizes enrollment"]
    I -->|Eligible final approval| K
    K --> L["Create or update Student profile and accounts"]
    L --> M["Write AdmissionStatusHistory"]
```
