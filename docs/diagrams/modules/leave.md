# `leave` - employee leave and student leave

This standalone process diagram covers the `leave` custom API app. Endpoint permissions and branch scope remain authoritative.

```mermaid
flowchart LR
    A{"Request type"} -->|Employee| B["Submit LeaveApplication"]
    B --> C["Route first / second approver by role and request context"]
    C --> D{"Approved?"}
    D -->|Yes| E["Update approval state / balance"]
    D -->|No| F["Reject with outcome"]
    A -->|Student| G["Student or linked parent submits StudentLeaveApplication"]
    G --> H{"Submitted by student?"}
    H -->|Yes| I["Require linked-parent approval"]
    H -->|No| J["Route to student-leave admin review"]
    I -->|Approved| J
    I -->|Rejected| F
    J --> K{"Admin decision"}
    K -->|Approve| E
    K -->|Reject| F
```
