# Student workflow

Role: `student`. This is an operational workflow, not a permission grant; module RBAC, branch scoping, custom access, authentication and endpoint checks remain authoritative.

```mermaid
flowchart LR
    A["Sign in and view own profile / timetable"] --> B["Pay fees or review installments"]
    B --> C["Attend class; use supported QR attendance flow"]
    C --> D["Sit scheduled exam and submit answers"]
    D --> E["View published result"]
    E --> F{"Need recheck, leave or course upgrade?"}
    F -->|Recheck| G["Submit recheck request"]
    F -->|Leave| H["Submit student leave request"]
    F -->|Upgrade| I["Initiate upgrade and satisfy fee checks"]
    G --> J["Track authorized review"]
    H --> K["Obtain linked-parent approval when student-submitted"]
    I --> L["Complete authorized course upgrade"]
```
