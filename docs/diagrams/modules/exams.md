# `exams` - exam setup and sitting

This standalone process diagram covers the `exams` custom API app. Endpoint permissions and branch scope remain authoritative.

```mermaid
flowchart LR
    A["Create exam for branch, batch / subject"] --> B["Select papers, questions, checkers and supervisors"]
    B --> C["Configure exam materials and rules"]
    C --> D["Prepare seating and supervisor duty"]
    D --> E["Student starts exam session"]
    E --> F["Save answers and monitor session / screen / geo events"]
    F --> G{"Submit or incident?"}
    G -->|Submit| H["Submit answers or upload OMR / paper"]
    G -->|Incident| I["Record ScreenEvent / MalpracticeReport for review"]
    H --> J["Hand submission to results and marking workflow"]
```
