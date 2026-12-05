# Sales Senior Executive workflow

Role: `sales_senior_executive`. This is an operational workflow, not a permission grant; module RBAC, branch scoping, custom access, authentication and endpoint checks remain authoritative.

```mermaid
flowchart LR
    A["Review permitted CRM / sales workload"] --> B["Create SalesDailyPlan"]
    B --> C["Record calls, visits and SalesDailyActivity"]
    C --> D["Attach visit / selfie / odometer evidence as required"]
    D --> E["Submit sales attendance or odometer item for review"]
    E --> F["Follow up leads and report team activity"]
```
