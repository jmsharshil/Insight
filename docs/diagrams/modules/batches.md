# `batches` - academic structure, batch and timetable

This standalone process diagram covers the `batches` custom API app. Endpoint permissions and branch scope remain authoritative.

```mermaid
flowchart LR
    A["Configure Course and CourseLevel"] --> B["Create Syllabus, modules, Subjects and Chapters"]
    B --> C["Create Batch and assign branch / fee structure"]
    C --> D["Assign students and faculty"]
    D --> E["Create timetable slots and classrooms"]
    E --> F["Confirm and publish timetable"]
    F --> G["Expose student / faculty timetable and exports"]
```
