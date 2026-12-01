# `students` - student profile and lifecycle changes

This standalone process diagram covers the `students` custom API app. Endpoint permissions and branch scope remain authoritative.

```mermaid
flowchart LR
    A["Create / update Student from admission or authorized user action"] --> B["Maintain profile, documents and status history"]
    B --> C["Allocate student to batch"]
    C --> D["Generate / view QR identity and digital ID"]
    D --> E["Issue or view inventory allocations"]
    E --> F{"Course upgrade?"}
    F -->|Yes| G["Initiate upgrade and link fee requirement"]
    G --> H["Verify eligible payment / complete or cancel upgrade"]
    H --> I["Record batch history / upgrade history"]
    F -->|No| J["Continue student lifecycle"]
```
