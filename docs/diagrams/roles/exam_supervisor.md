# Exam Supervisor workflow

Role: `exam_supervisor`. This is an operational workflow, not a permission grant; module RBAC, branch scoping, custom access, authentication and endpoint checks remain authoritative.

```mermaid
flowchart LR
    A["Review assigned exam and duty"] --> B["Prepare assigned room / seating"]
    B --> C["Verify student attendance and exam start"]
    C --> D["Monitor exam session and report incident"]
    D --> E{"Issue observed?"}
    E -->|Yes| F["Record supervisor duty / malpractice evidence"]
    E -->|No| G["Complete supervision duty"]
    F --> G
```
