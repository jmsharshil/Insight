# `branch` - branch management

This standalone process diagram covers the `branch` custom API app. Endpoint permissions and branch scope remain authoritative.

```mermaid
flowchart LR
    A["Authorized user creates / updates Branch"] --> B["Associate branch with organization and operational records"]
    B --> C["Assign users to primary / accessible branches"]
    C --> D["Read branch summary"]
    D --> E["Apply branch scoping in downstream workflows"]
```
