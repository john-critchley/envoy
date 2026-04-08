# ChatGPT Integration with Notes System

## What You Have

- **gdata-server** running on localhost:8021 with REST API (no auth required locally)
- **OpenAPI spec**: `notes_system_openapi.yaml` (documents all endpoints)
- **Backend**: GDBM database at `/home/john/.agent_notes.gdbm` on noodle

## What's Needed for ChatGPT to Access It

### Option 1: Local Testing (Your Machine Only)
- Use the OpenAPI spec with `http://localhost:8021` endpoint
- ChatGPT cannot access this (localhost is not reachable)
- ✓ Good for testing with local tools only

### Option 2: Public via Apache Proxy (Recommended)
ChatGPT needs a publicly accessible URL.

**Current Setup:**
- Apache on noodle proxies to localhost:8021
- URL pattern: `https://www.critchley.biz/{path}`

**For ChatGPT to access:**
1. Verify Apache proxy is routing `/` or `/api` to port 8021
2. Update OpenAPI spec to use `https://www.critchley.biz` as server URL
3. Remove local `http://localhost:8021` from servers list
4. Add Bearer token to security section (or use OAuth if configured)

**Check current Apache config:**
```bash
ssh noodle "grep -A 5 'Port 8021' /etc/apache2/sites-enabled/*.conf"
```

### Option 3: OAuth + Custom GPT
If OAuth is set up on noodle (gdata_oauth.py):
1. OpenAPI spec references OAuth server
2. ChatGPT prompts user to authenticate
3. Token is obtained and used automatically
4. More secure than Bearer token

## How ChatGPT Uses the OpenAPI Spec

1. **Custom GPT Creation:**
   - Settings → Connectors → Add Custom Connector
   - Paste OpenAPI spec YAML
   - Or upload `notes_system_openapi.yaml`

2. **GPT Actions:**
   - ChatGPT reads the OpenAPI spec
   - Generates actions (getDocument, putDocument, etc.)
   - User can: "Read note envoy", "Write test/10002", "List all documents"

3. **Authentication:**
   - If `security: bearerAuth` is defined, ChatGPT can add token to requests
   - Or use OAuth flow for user login

## Immediate Action Items

### For Local Development:
✓ OpenAPI spec created: `notes_system_openapi.yaml`
- Can test against `http://localhost:8021` locally
- Document operations: get, put, delete, list keys, dump

### To Make ChatGPT-Ready:
1. **Decide on access method:**
   - Public proxy URL: `https://www.critchley.biz/api` (or similar path)
   - Requires Apache to proxy that path to localhost:8021
   
2. **Decide on authentication:**
   - Bearer token (add static token in OpenAPI)
   - OAuth 2.0 (configure in OpenAPI, use gdata_oauth.py)
   - No auth (if behind IP whitelist or VPN)

3. **Update the OpenAPI spec:**
   - Set correct `servers[0].url` to public endpoint
   - Set correct `security` section
   - Include auth credentials

4. **Test with ChatGPT:**
   - Create Custom GPT
   - Upload updated spec
   - Test operations

## Questions to Answer

1. Is Apache already proxying to port 8021? Check:
   ```bash
   curl -I https://www.critchley.biz/  # or /api or other path
   ```

2. Should ChatGPT use:
   - Static Bearer token? (simplest, embedded in spec)
   - OAuth login? (more secure, dynamic)
   - IP-based access? (if behind firewall)

3. What path should ChatGPT use?
   - `https://www.critchley.biz/notes` (suggested)
   - `https://www.critchley.biz/api` 
   - Requires Apache ProxyPass config

## Example Updated OpenAPI (Public)

```yaml
servers:
  - url: https://www.critchley.biz/notes  # Public endpoint
    description: Production (proxied via Apache)

security:
  - bearerAuth: []

components:
  securitySchemes:
    bearerAuth:
      type: http
      scheme: bearer
      bearerFormat: JWT
      description: Use token from ~/.oauth_env on noodle
```

Then add to Apache `/etc/apache2/sites-enabled/100-www.critchley.biz-ssl.conf`:
```apache
ProxyPass /notes http://127.0.0.1:8021
ProxyPassReverse /notes http://127.0.0.1:8021
```

## Files Generated

- `notes_system_openapi.yaml` - Full OpenAPI 3.1.0 spec
  - 5 endpoints: GET/{key}, PUT/{key}, DELETE/{key}, HEAD/{key}, POST /
  - Administrator operations: keys, dump, flush, stop
  - JSONHTL format documentation
  - Bearer token authentication scheme
