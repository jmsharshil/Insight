# `support` - support queries

This standalone process diagram covers the `support` custom API app. Endpoint permissions and branch scope remain authoritative.

```mermaid
flowchart LR
    A["User creates SupportQuery"] --> B["Assign or route query"]
    B --> C["Requester and assignee exchange SupportQueryMessage"]
    C --> D{"Resolved?"}
    D -->|No| C
    D -->|Yes| E["Close / retain query history"]
```
