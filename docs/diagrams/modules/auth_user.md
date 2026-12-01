# `auth_user` - identity, access and notifications

This standalone process diagram covers the `auth_user` custom API app. Endpoint permissions and branch scope remain authoritative.

```mermaid
flowchart LR
    A["Register or request sign-in"] --> B{"New account / OTP required?"}
    B -->|Yes| C["Verify email or login OTP"]
    B -->|No| D["Validate credentials"]
    C --> D
    D -->|Valid| E["Issue / refresh token and load user profile"]
    D -->|Invalid| F["Return authentication error"]
    E --> G["Apply role modules, branch scope and endpoint authorization"]
    E --> H["Maintain organization, users, passwords and notification tokens"]
```
