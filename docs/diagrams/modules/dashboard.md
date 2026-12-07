# `dashboard` - role-scoped dashboard summary

This standalone process diagram covers the `dashboard` custom API app. Endpoint permissions and branch scope remain authoritative.

```mermaid
flowchart LR
    A["Authenticated user requests dashboard"] --> B["Resolve role, branch and permitted data scope"]
    B --> C["Aggregate available operational metrics"]
    C --> D["Return dashboard response"]
    D --> E["Client renders available cards / summaries"]
```
