# BOMBO Creator Agent Service

Pi SDK-backed, read-only content planning agent. The package exposes an embeddable module and an internal HTTP server for FastAPI-to-Node requests.

## Runtime contract

`createCreatorAgent` accepts the BOMBO API base URL, the authenticated user's access token, and a server-validated account ID. Every data request forwards the access token so FastAPI remains responsible for authentication and account ownership checks. The model cannot provide an account ID to any tool.

The in-memory Pi session enables only three custom tools.

- `get_account_strategy`
- `get_account_baseline`
- `get_user_references`

Pi built-in filesystem, shell, and write tools are disabled. Tools call the existing FastAPI endpoints and have a 15 second timeout. Dispose the session after the request or task ends.

The HTTP endpoint is `POST /internal/topics`. The server requires explicit service, backend, provider, model, and API-key configuration. It binds to `127.0.0.1` by default. Docker Compose explicitly sets `CREATOR_HTTP_HOST=0.0.0.0` on a dedicated bridge shared with the backend; the service has no published host port. The Agent image uses Node `22.19.0-alpine` to meet the Pi SDK engine requirement.

The endpoint and Pi runtime are covered by fake-model and isolated HTTP tests. UI streaming and draft persistence are not included.

## Development

```bash
npm install
npm test
```

`npm test` builds TypeScript and runs the Agent and HTTP boundary tests. The Compose service uses `npm start` (`node dist/server.js`). Required runtime environment variables are `CREATOR_SERVICE_SECRET`, `BOMBO_API_BASE_URL`, `CREATOR_MODEL_PROVIDER`, `CREATOR_MODEL_ID`, and `CREATOR_MODEL_API_KEY`; `CREATOR_HTTP_HOST` and `CREATOR_HTTP_PORT` are optional and default to `127.0.0.1` and `8765`.
