# `core` - shared lookup data

This standalone process diagram covers the `core` custom API app. Endpoint permissions and branch scope remain authoritative.

```mermaid
flowchart LR
    A["Client requests dropdown data"] --> B{"Authentication state"}
    B -->|Anonymous| C["Return public dropdown set"]
    B -->|Authenticated| D["Return authenticated dropdown set"]
    C --> E["Use lookup values in form workflows"]
    D --> E
```
