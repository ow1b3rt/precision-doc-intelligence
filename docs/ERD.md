# Entity relationships

```mermaid
erDiagram
    USERS ||--o{ SESSIONS : authenticates
    USERS ||--o{ PEOPLE : owns
    USERS ||--o{ UPLOADS : submits
    USERS ||--o{ JOBS : requests
    USERS ||--o{ NOTIFICATIONS : receives
    USERS ||--o{ AUDIT : acts
    PEOPLE ||--o{ UPLOADS : contains
    PEOPLE ||--o{ DOCUMENTS : groups
    PEOPLE ||--o{ JOBS : scopes
    DOCUMENTS ||--o{ SOURCE_PAGES : orders
    UPLOADS ||--o{ SOURCE_PAGES : supplies
    DOCUMENTS o|--o{ JOBS : targets
    DOCUMENTS ||--o{ TRANSLATIONS : versions
    JOBS o|--o| TRANSLATIONS : produces
    JOBS ||--o{ USAGE : records
    JOBS ||--o{ NOTIFICATIONS : generates
```
