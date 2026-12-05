# `scheduler` - scheduled task lifecycle

This standalone process diagram covers the `scheduler` custom API app. Endpoint permissions and branch scope remain authoritative.

```mermaid
flowchart LR
    A["Task is created or due"] --> B["Scheduler selects runnable task"]
    B --> C["Run registered task handler"]
    C --> D{"Execution result"}
    D -->|Success| E["Persist completion state"]
    D -->|Failure| F["Persist failure / retry state"]
    F -->|Retry eligible| B
    A --> G["Authorized operator may cancel or restart task"]
```
