# `reports` - operational reports and exports

This standalone process diagram covers the `reports` custom API app. Endpoint permissions and branch scope remain authoritative.

```mermaid
flowchart LR
    A["Select report type"] --> B{"Students / attendance / fees / timetable / exams / payroll / leads / leave"}
    B --> C["Apply permitted organization, branch, date and role scope"]
    C --> D["Aggregate source records"]
    D --> E["Return report result"]
    E --> F{"Export requested?"}
    F -->|Yes| G["Generate authorized report export"]
    F -->|No| H["Display report"]
```
