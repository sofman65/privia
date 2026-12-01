# Privia ERD

```mermaid
erDiagram
    ORGANIZATIONS {
        string id PK "UUID"
        string name "not null"
        timestamptz created_at "not null"
    }

    USERS {
        string id PK "UUID"
        string organization_id FK "references ORGANIZATIONS.id"
        string email UK "unique, indexed, not null"
        string full_name "nullable"
        string password_hash "not null, default ''"
        string role "not null, default 'member'"
        string provider "nullable"
        string provider_account_id "nullable"
        string avatar_url "nullable"
        timestamptz created_at "not null"
    }

    CONVERSATIONS {
        string id PK "UUID"
        string user_id FK "references USERS.id"
        string title "not null"
        string status "empty | active"
        timestamptz created_at "not null"
        timestamptz updated_at "not null"
    }

    MESSAGES {
        string id PK "UUID"
        string conversation_id FK "references CONVERSATIONS.id"
        string role "user | assistant | system"
        text content "not null"
        string mode "nullable: chat | rag | refusal | stub"
        jsonb sources "structured citations, default []"
        float confidence "nullable"
        timestamptz created_at "not null"
    }

    ORGANIZATIONS ||--o{ USERS : has
    USERS ||--o{ CONVERSATIONS : owns
    CONVERSATIONS ||--o{ MESSAGES : contains
```

## Constraints

- `USERS.email` is unique (`ix_users_email`).
- `USERS.organization_id -> ORGANIZATIONS.id` is `ON DELETE RESTRICT`; every user gets a personal organization at signup.
- `CONVERSATIONS.user_id -> USERS.id` and `MESSAGES.conversation_id -> CONVERSATIONS.id` are `ON DELETE CASCADE`.
- Partial unique index `ix_conversations_one_empty_per_user`: `UNIQUE (user_id) WHERE status = 'empty'`.
- The `vector` extension is enabled; documents and chunks (organization-scoped) arrive in Milestone 1.

```mermaid
flowchart LR
  subgraph BROWSER["User Browser"]
    U[User]
  end

  subgraph FE["Frontend - Next.js App Router"]
    MW["Route Guard (proxy.ts)"]
    MKT["Marketing + Auth Pages"]
    APP["Chat Workspace UI"]
  end

  subgraph BE["Backend (FastAPI, async)"]
    AU["Auth Routes (/auth/login, /signup, /me, /logout, /oauth/*)"]
    CH["Chat Routes (/query, /stream, /ws/chat)"]
    CV["Conversation Routes (/conversations)"]
    SV["Chat service (start_turn / finish_turn)"]
    CE["ChatEngine boundary (stream → Token… Final)"]
    ST["StubChatEngine (default)"]
  end

  subgraph DB["PostgreSQL 17 + pgvector"]
    PG[("organizations, users,\nconversations, messages")]
  end

  subgraph EXT["External Services"]
    OP[("OAuth Providers\nGoogle / GitHub")]
    LLM[("LLM / RAG pipeline")]
  end

  U --> MW
  MW --> MKT
  MW --> APP

  MKT -->|"login / signup (httpOnly cookie)"| AU
  AU <-->|"OAuth redirect + callback"| OP

  APP -->|"cookie or Bearer"| CH
  APP --> CV

  CH --> SV
  CV --> SV
  SV --> PG
  AU --> PG

  CH --> CE
  CE --> ST
  CE -. "Milestone 2: RagEngine" .-> LLM

  CH -->|"SSE / WS: token, sources, done"| APP
```
