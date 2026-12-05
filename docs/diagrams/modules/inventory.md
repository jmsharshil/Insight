# `inventory` - stock and allocations

This standalone process diagram covers the `inventory` custom API app. Endpoint permissions and branch scope remain authoritative.

```mermaid
flowchart LR
    A["Create branch ItemCategory and Item"] --> B["Record stock transaction"]
    B --> C["Review current stock / forecast"]
    C --> D{"Issue or allocate item?"}
    D -->|Yes| E["Create ItemAllocation for eligible student / faculty / sales user"]
    E --> F["Record issue and remaining stock"]
    D -->|No| G["Continue stock monitoring"]
```
