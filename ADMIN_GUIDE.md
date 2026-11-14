# User Administration Guide

This guide explains how to administer users in the Writing Assistant application.

## Quick Start

Installing the package (`pip install talkpipe-writing-assistant` or
`pip install -e .` from a checkout) provides two console commands:
`writing-assistant-create-superuser` and `writing-assistant-admin`.
From a source checkout you can equivalently run `python create_superuser.py`
and `python admin_users.py` in the repository root.

### 1. Create a Superuser (First Time Setup)

```bash
writing-assistant-create-superuser
```

This creates an admin account that can manage other users via the API.

### 2. Use the Admin CLI Tool

```bash
# List all users
writing-assistant-admin list

# Show detailed user info
writing-assistant-admin info user@example.com

# Delete a user (and all their documents)
writing-assistant-admin delete user@example.com

# Reset a user's password
writing-assistant-admin reset-password user@example.com

# Deactivate/activate a user
writing-assistant-admin toggle-active user@example.com

# Make a user a superuser
writing-assistant-admin make-superuser user@example.com

# Show help
writing-assistant-admin help
```

## Administration Methods

### Method 1: Command-Line Admin Tool (Recommended)

The `writing-assistant-admin` command provides a simple interface for common tasks:

**List all users:**
```bash
$ writing-assistant-admin list

ID                                     Email                          Active   Super    Documents  Created
-------------------------------------------------------------------------------------------------------------------------
a1b2c3d4-e5f6-7890-abcd-ef1234567890  admin@example.com              Yes      Yes      5          2025-10-12 14:30
b2c3d4e5-f6a7-8901-bcde-f12345678901  user@example.com               Yes      No       12         2025-10-12 15:45
```

**Delete a user:**
```bash
$ writing-assistant-admin delete user@example.com

User: user@example.com
ID: b2c3d4e5-f6a7-8901-bcde-f12345678901
Documents: 12
Created: 2025-10-12 15:45:23

Are you sure you want to delete this user? (yes/no): yes
✓ User 'user@example.com' and all associated data deleted successfully.
```

**Reset password:**
```bash
$ writing-assistant-admin reset-password user@example.com

Resetting password for: user@example.com
New password: ********
Confirm password: ********
✓ Password reset successfully for user@example.com
```

### Method 2: REST API (Requires Superuser Token)

First, login as a superuser to get a token:

```bash
# Login
curl -X POST http://localhost:8001/auth/jwt/login \
  -H "Content-Type: application/x-www-form-urlencoded" \
  -d "username=admin@example.com&password=yourpassword"

# Response: {"access_token": "eyJ...", "token_type": "bearer"}
```

Then use the token for admin operations:

**Check the token (your own email and user id):**
```bash
curl -H "Authorization: Bearer <token>" \
  http://localhost:8001/auth/check
```

There is no list-users endpoint; look up ids with the `writing-assistant-admin`
command or in the database (Methods 1 and 3). Users change their own email
and password in the apps (Settings → Account in the web UI, File → Account
in the TUI); the fastapi-users `/users/me` routes are not mounted.

**Read a user (superuser):**
```bash
curl -H "Authorization: Bearer <superuser_token>" \
  http://localhost:8001/users/{user_id}
```

**Update a user (deactivate, change email, etc.):**
```bash
curl -X PATCH \
  -H "Authorization: Bearer <superuser_token>" \
  -H "Content-Type: application/json" \
  -d '{"is_active": false}' \
  http://localhost:8001/users/{user_id}
```

**Delete a user:**
```bash
curl -X DELETE \
  -H "Authorization: Bearer <superuser_token>" \
  http://localhost:8001/users/{user_id}
```

### Method 3: Direct Database Access

For advanced operations, you can access the SQLite database directly:

```bash
# Open the database
sqlite3 ~/.writing_assistant/writing_assistant.db

# List all users
SELECT id, email, is_active, is_superuser, created_at FROM users;

# Deactivate a user
UPDATE users SET is_active = 0 WHERE email = 'user@example.com';

# Delete a user (will cascade to documents and snapshots)
DELETE FROM users WHERE email = 'user@example.com';

# Count documents per user
SELECT u.email, COUNT(d.id) as doc_count
FROM users u
LEFT JOIN documents d ON u.id = d.user_id
GROUP BY u.id;

# Exit
.quit
```

**Database Schema:**
```sql
-- Users table
users (
    id UUID PRIMARY KEY,
    email VARCHAR(320) UNIQUE NOT NULL,
    hashed_password VARCHAR(1024) NOT NULL,
    is_active BOOLEAN DEFAULT TRUE,
    is_superuser BOOLEAN DEFAULT FALSE,
    is_verified BOOLEAN DEFAULT FALSE,
    created_at TIMESTAMP,
    preferences TEXT
)

-- Documents table (foreign key to users)
documents (
    id INTEGER PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    filename VARCHAR(255) NOT NULL,
    title VARCHAR(500),
    content TEXT NOT NULL,
    created_at TIMESTAMP,
    updated_at TIMESTAMP
)

-- Snapshots table (foreign key to documents)
document_snapshots (
    id INTEGER PRIMARY KEY,
    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    snapshot_name VARCHAR(500) NOT NULL,
    content TEXT NOT NULL,
    created_at TIMESTAMP
)
```

## Server-Wide AI Defaults

Users normally pick an AI source and model themselves (Settings → AI
Settings, in the web or terminal interface). To provide one centrally —
typical together with `--disable-custom-env-vars`, so connection details
stay on the server — set TalkPipe's default source and model in the
environment the server starts from:

```bash
export TALKPIPE_DEFAULT_MODEL_SOURCE=ollama          # openai | anthropic | ollama
export TALKPIPE_DEFAULT_MODEL_NAME=llama3.1:8b
export TALKPIPE_OLLAMA_SERVER_URL=http://ollama-host:11434   # for ollama
# or, for a cloud API:
#   export TALKPIPE_DEFAULT_MODEL_SOURCE=anthropic
#   export TALKPIPE_DEFAULT_MODEL_NAME=claude-sonnet-4-5
#   export ANTHROPIC_API_KEY=sk-ant-...                  # OPENAI_API_KEY for openai
writing-assistant --host 0.0.0.0 --disable-custom-env-vars
```

Accounts that leave AI Source on "Server default" and Model blank then use
that model; a source/model chosen by a user overrides it. The same keys can
live in `~/.talkpipe.toml` (`default_model_source`, `default_model_name`)
of the account running the server. Cloud keys (`OPENAI_API_KEY`,
`ANTHROPIC_API_KEY`) go in the server's environment too — not in
`~/.talkpipe.toml`, which the provider SDKs do not read. The README's [LLM providers](README.md#llm-providers) section
lists every source and variable.

## Reference Libraries

A reference library is a folder on the **server** whose documents
suggestions can draw on (README, [Reference library](README.md#reference-library)).
Because the server reads that folder on a user's behalf, the feature is
**off on a server with accounts** until you name the folders that may be
used:

```bash
export TALKPIPE_DOCUMENT_ROOTS=/srv/reference:/srv/more   # ':'-separated
writing-assistant --host 0.0.0.0
```

- Every account can then index and search any folder under those roots;
  there is no per-user separation, so put only material all users may read
  there. Paths are resolved (symlinks followed) before the check, so a link
  that points outside a root is refused.
- Indexing writes a hidden `.tpvault` folder inside the library folder, so
  the server needs write access to it. If you also set `TALKPIPE_VAULT_ROOT`,
  indexes are kept under that directory instead.
- The embedding model used for indexing is the server's
  (`TALKPIPE_EMBEDDING_SOURCE` / `TALKPIPE_EMBEDDING_MODEL`; by default a
  small local model downloaded on first use), not a user's AI Settings.
- `writing-assistant --no-login` is not restricted: its one local user
  already has the machine's files.

## Common Tasks

### Creating the First Admin User

```bash
writing-assistant-create-superuser
```

Follow the prompts to enter email and password.

### Resetting a Forgotten Password

```bash
writing-assistant-admin reset-password user@example.com
```

This is the supported way. Users have no self-service reset: the application
sends no email, so the `/auth/forgot-password` endpoint can only write its
reset token to the server's log (see Security Best Practices below).

### Deactivating a User (Soft Delete)

```bash
# Deactivate (user can't login but data is preserved)
writing-assistant-admin toggle-active user@example.com

# Reactivate later
writing-assistant-admin toggle-active user@example.com
```

### Permanently Deleting a User and All Their Data

```bash
writing-assistant-admin delete user@example.com
```

**Warning:** This deletes:
- The user account
- All their documents
- All their document snapshots
- Their preferences

This action cannot be undone!

### Promoting a User to Administrator

```bash
writing-assistant-admin make-superuser user@example.com
```

Superusers can:
- Access all API endpoints
- Manage other users via the API
- View and modify any user's data

### Viewing User Statistics

```bash
writing-assistant-admin list
```

Shows:
- User ID
- Email
- Active status
- Superuser status
- Number of documents
- Account creation date

### Getting Detailed User Information

```bash
writing-assistant-admin info user@example.com
```

Shows:
- All user fields
- List of their documents
- Document metadata

## Security Best Practices

1. **Protect Superuser Credentials**: Superusers have full access to all data
2. **Use Strong Passwords**: Minimum 8 characters (enforced)
3. **Deactivate Instead of Delete**: When possible, deactivate users rather than deleting them
4. **Regular Backups**: Copy `~/.writing_assistant/writing_assistant.db` regularly —
   and treat the copy as a secret: an API key a user typed into AI Settings →
   Connection is stored unencrypted in that user's `preferences`, so a backup
   carries everyone's cloud credentials. Running with
   `--disable-custom-env-vars` keeps keys out of the database altogether
5. **Set JWT Secret**: `WRITING_ASSISTANT_SECRET` is **not** generated per
   install — left unset it falls back to a fixed placeholder that every install
   shares, so anyone can forge a login token. Set it to a strong random value
   (`python -c "import secrets; print(secrets.token_urlsafe(32))"`) before the
   server is reachable from another machine; the server prints a warning when
   it is and the variable is still unset. Changing it invalidates existing logins
6. **Database Permissions**: Ensure only authorized users can access the database file
7. **Treat the Server Log as Sensitive**: there is no mail delivery, so
   `POST /auth/forgot-password` (and the verification route) writes its token
   into the server's log, where it is as good as the account's password. Reset
   passwords with `writing-assistant-admin reset-password` instead

## Troubleshooting

**"User not found"**
- Check spelling of email address
- Use `writing-assistant-admin list` to see all users

**"Permission denied" when accessing database**
- Check file permissions: `ls -la ~/.writing_assistant/writing_assistant.db`
- Ensure you have read/write access

**Commands won't run**
- Make sure the package is installed (`pip install talkpipe-writing-assistant`
  or `pip install -e .` from a checkout)
- Check the command works: `writing-assistant-admin help`

**Database is locked**
- Stop the server before running admin commands
- SQLite doesn't handle concurrent writes well

## API Documentation

For full API documentation, visit:
```
http://localhost:8001/docs
```

This shows all available endpoints including user management routes.

## Custom Database Location

If using a custom database location:

```bash
# Set the database path
export WRITING_ASSISTANT_DB_PATH=/path/to/database.db

# Or specify in the admin command
WRITING_ASSISTANT_DB_PATH=/path/to/database.db writing-assistant-admin list
```

## Backup and Restore

**Backup:**
```bash
# Copy the entire database
cp ~/.writing_assistant/writing_assistant.db ~/backups/db-$(date +%Y%m%d).db

# Or export specific user data
sqlite3 ~/.writing_assistant/writing_assistant.db ".dump users documents" > backup.sql
```

**Restore:**
```bash
# Restore from backup
cp ~/backups/db-20251012.db ~/.writing_assistant/writing_assistant.db

# Or import SQL dump
sqlite3 ~/.writing_assistant/writing_assistant.db < backup.sql
```
