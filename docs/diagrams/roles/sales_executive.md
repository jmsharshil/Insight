# Sales Executive workflow

Role: `sales_executive`. This is an operational workflow, not a permission grant; module RBAC, branch scoping, custom access, authentication and endpoint checks remain authoritative.

```mermaid
flowchart LR
    A["Open assigned leads and daily plan"] --> B["Contact lead and log activity"]
    B --> C["Schedule / complete field visit"]
    C --> D["Submit attendance evidence and odometer reading"]
    D --> E["Wait for applicable review; correct rejected evidence"]
    E --> F["Update lead stage or refer successful prospect to admission"]
```
