# `attendance` - student and employee attendance

This standalone process diagram covers the `attendance` custom API app. Endpoint permissions and branch scope remain authoritative.

```mermaid
flowchart LR
    A{"Attendance subject"} -->|Student| B["Select batch / timetable or start supported QR flow"]
    B --> C["Validate student, branch, slot and scan constraints"]
    C -->|Valid| D["Create AttendanceRecord and QRScanLog"]
    C -->|Invalid| E["Reject scan; retain relevant alert / violation"]
    B -->|Manual| F["Authorized staff records or correct attendance"]
    D --> G["Review history, register, reports and defaulters"]
    F --> G
    A -->|Employee| H["Record EmployeeAttendanceRecord check-in / check-out"]
    H --> I["Review employee history and violations"]
```
