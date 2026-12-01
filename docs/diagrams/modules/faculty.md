# `faculty` - faculty operations and class reports

This standalone process diagram covers the `faculty` custom API app. Endpoint permissions and branch scope remain authoritative.

```mermaid
flowchart LR
    A["Create faculty profile, branch and subject rates"] --> B["Assign faculty to batch and timetable"]
    B --> C["Faculty checks in through QR flow when used"]
    C --> D["Teach session and submit SessionReport"]
    D --> E["Record covered subject / chapters"]
    E --> F{"Extra hours requested?"}
    F -->|Yes| G["Create extra-hours request for review"]
    F -->|No| H["Review session summary / history"]
    G --> H
```
