# Printers workflow

Role: `printers`. This is an operational workflow, not a permission grant; module RBAC, branch scoping, custom access, authentication and endpoint checks remain authoritative.

```mermaid
flowchart LR
    A["Receive print-material request"] --> B["Check item and branch stock"]
    B --> C{"Available?"}
    C -->|No| D["Record / escalate stock shortage"]
    C -->|Yes| E["Issue item and record allocation / transaction"]
    E --> F["Confirm fulfillment to requester"]
```
