# `results` - marking, recheck and publication

This standalone process diagram covers the `results` custom API app. Endpoint permissions and branch scope remain authoritative.

```mermaid
flowchart LR
    A["Receive exam submission / create MarkSheet"] --> B{"Marking mode"}
    B -->|Auto-mark| C["Calculate eligible objective marks"]
    B -->|Paper checker| D["Assign checker and enter marks"]
    D --> E{"Checker query?"}
    E -->|Yes| F["Authorized reviewer resolves CheckerQuery"]
    F --> D
    E -->|No| G["Finalize marksheet"]
    C --> G
    G --> H{"Recheck requested?"}
    H -->|Yes| I["Review RecheckRequest and update marks if approved"]
    I --> G
    H -->|No| J["Publish result when authorized / configured"]
    J --> K["Expose result, analytics and export"]
```
