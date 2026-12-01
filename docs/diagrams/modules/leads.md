# `leads` - CRM and sales activity

This standalone process diagram covers the `leads` custom API app. Endpoint permissions and branch scope remain authoritative.

```mermaid
flowchart LR
    A["Capture or import lead"] --> B["Assign / reassign lead or review transfer request"]
    B --> C["Create daily sales plan"]
    C --> D["Call, visit and record SalesDailyActivity"]
    D --> E["Attach activity photos and odometer evidence"]
    E --> F{"Review required?"}
    F -->|Odometer| G["Approver accepts or rejects OdometerReading"]
    F -->|Sales attendance| H["CMO first review; super admin final or direct approval"]
    F -->|No| I["Update lead status / follow-up"]
    G --> I
    H --> I
    I --> J{"Lead outcome"}
    J -->|Continue| C
    J -->|Converted| K["Hand off to onboarding admission"]
    J -->|Lost| L["Close lead with outcome"]
```
