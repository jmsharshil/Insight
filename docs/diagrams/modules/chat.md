# `chat` - direct / group chat and messaging

This standalone process diagram covers the `chat` custom API app. Endpoint permissions and branch scope remain authoritative.

```mermaid
flowchart LR
    A["Create / open direct or group ChatRoom"] --> B["Manage permitted room participants"]
    B --> C["Upload attachment if needed"]
    C --> D["Send Message"]
    D --> E["Create read receipt / update unread state"]
    E --> F["Read, edit or delete message subject to access rules"]
    D --> G["Process WhatsApp webhook messages where configured"]
```
