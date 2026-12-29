# RFC: ChatGPT plan-backed LLM provider (SIWC)

**Status:** Implemented experimentally; real-account acceptance remains pending
**Scope:** ChatGPT plan usage in self-hosted ArXiv Daily Researcher only
**Operator guide:** [ChatGPT subscription setup](../guides/subscription-providers.md)
**Reviewed:** November 2026

## Decision and limits

ADR supports two independent billing/authentication modes for each of its
CHEAP_LLM and SMART_LLM roles:

- **API Key** (default): retains the existing OpenAI-compatible model/provider
  configuration, endpoints, temperature settings and independently billed API
  usage. Existing installations upgrade without new required variables.
- **ChatGPT subscription** (opt-in): uses the official OpenAI Sign in with
  ChatGPT (SIWC) authorization and the user's eligible subscription allowance.
  It never forwards the OAuth token to a custom API base URL or switches
  silently to API-key billing. Only the `openai_siwc` identifier is accepted.

**Other subscription providers are explicitly out of scope.** This implementation
does not include Copilot, Gemini, Claude, or credential extraction from proprietary
CLIs. Any later provider requires a new, independently approved proposal.

## Architecture (implemented)

```text
LLM workspace: CHEAP_LLM / SMART_LLM (source, model)
   |-- api_key          -> selected API provider's OpenAI-compatible SDK calls
   '-- subscription     -> OpenAI SIWC adapter only
                            |
                            +-- Owner WebUI OAuth (automatic or manual callback)
                            +-- Optional local CLI loopback OAuth
                            +-- Per-issued-client account registry
                            +-- Protected local credential store (0600/0700)
                            +-- Exclusive refresh-token rotation lock
                            +-- Account model catalog via GET /v1/models
                            '-- Restricted POST /v1/responses with SSE stream

Existing AnalysisAgent / KeywordAgent / TrendAgent
               -> shared LLMRequestPool
               -> SIWC chat-shaped adapter
               -> normalized content, JSON and usage
```

The ChatGPT route uses `https://auth.openai.com` for authorization, token
exchange, identity keys and session lifecycle operations, and
`https://api.openai.com/v1` for inference and account-specific model listings.
The main implementation is in
[`subscription_siwc.py`](../../src/utils/subscription_siwc.py) and
[`subscription_state.py`](../../src/utils/subscription_state.py).

## OAuth and credential lifecycle

1. An owner chooses a saved issued registration or adds a new one. The
   authorization request generates fresh random state, nonce and PKCE-S256
   verifier, with `ext_agent_host_id`, official scopes and exact loopback URI.
2. Initial registration starts with `dynamic_agent_client`; the callback's
   `oaiapp_...` client ID is used in the authorization-code exchange. Returning
   sign-in retains the issued client ID and verified identity.
3. Verify signed OIDC ID tokens using OpenAI JWKS, issuer, audience, nonce and
   lifetime. Keep an account registration separate even if emails match.
4. Check the returned `chatgpt.tokens.use.direct` scope: identity login alone
   is **not** permission to use a ChatGPT plan for inference.
5. Persist credentials atomically in the owner-controlled runtime directory;
   rotate refresh tokens under a cross-process lock; preserve tokens on a
   temporary upstream failure; invalidate confirmed terminal grants.
6. Use OIDC discovery for refresh-token revocation. Disconnect always clears
   local tokens and identifies when remote revocation could not be confirmed.

A task's frozen model identity includes the subscription account. An adapter
without an explicit account pins the active issued client ID on its first
inference.
Changing the active account in the WebUI cannot redirect an already running
worker's later inferences to another person's subscription.

## Authorization UI topology

The owner-authenticated WebUI can start sign-in from a local address, a NAS or
a remote hostname. OpenAI opens in a new tab while the original panel remains
available. Its registered `redirect_uri` is always
`http://127.0.0.1:{port}/auth/callback`; the panel's remote origin never replaces
the loopback address. The exact URI is reused for code exchange, following
OpenAI's [sign-in contract](https://developers.openai.com/siwc/token-sharing-open-source/sign-in).

[`app.py`](../../src/modern_webui/app.py) provides two completion routes:

- `GET /auth/callback` handles an automatic local or SSH-forwarded callback.
  It consumes the pending state without requiring the cross-site
  SameSite=Strict cookie, verifies that the initiating owner and credential
  marker remain valid, and redirects to the stored panel origin without OAuth
  query parameters. It does not create a WebUI session.
- `POST /api/subscriptions/authorize/complete` accepts the complete callback
  URL from the original remote panel. It requires the initiating owner's
  authenticated session, including its per-session nonce. Another login for
  the same owner cannot submit the attempt. The supplied URL must match the
  original scheme, `127.0.0.1` host, port and `/auth/callback` path, with no
  user information or fragment. Duplicate query parameters are rejected.

The shared pending attempt contains state, nonce, PKCE verifier, initiating
owner identity, credential marker, session nonce and panel return URL. Attempts
remain valid for five minutes and are held only in server memory; no more than
four can remain pending in a WebUI process. A valid claim consumes the attempt
before token exchange, so a failed exchange needs a fresh sign-in. Expiry or a
WebUI restart also requires a new attempt. This in-memory store does not
support distributing one sign-in across independent WebUI processes.

The manual form in [`app.js`](../../src/modern_webui/static/app.js) holds its
input only transiently. It is excluded from saved configuration and browser
draft storage, and cleared on submission or collapse. A middleware removes
automatic callback queries before application access logging. Deployments
must also keep callback queries and completion request bodies out of upstream
proxy logs. Neither route returns access, refresh or ID tokens.

The **standalone CLI** retains its temporary local loopback listener. SSH
forwarding supports automatic WebUI callbacks, and protected CLI credential
transfer remains an optional migration path for self-hosted hosts.

## API and subscription model selection

The API page maintains API providers separately from task roles. Each provider
owns its Base URL, optional API key and added model IDs. The subscription panel
filters independent account cards by subscription service; only ChatGPT is
implemented. Each authorized account has its own status, an action to make it
current and an action to disconnect that account. Model controls belong to the
current account, with a model list saved per issued registration. The two task
roles independently choose a provider or ChatGPT as their source, then one of
that source's added model IDs. Both subscription roles use the current account.

`runtime/config.json` stores the `llm_workspace` provider metadata, account
model lists and role bindings. API keys use provider-specific environment
entries; OAuth tokens remain in the protected subscription store. Legacy
two-model settings supply the initial workspace view until it is saved.
[`llm_providers.py`](../../src/utils/llm_providers.py) resolves these bindings,
and [`llm_model_identity.py`](../../src/utils/llm_model_identity.py) freezes
the model/account identity for research tasks.

Fetching a catalog is read-only. A role's **Test model** action performs a
short inference request against its selected provider/account and exact model;
it consumes API usage or subscription allowance. Saving source/model changes
applies them to subsequent tasks while running tasks retain their identity.

## Shared proxy routing

OAuth exchange, JWKS lookup, refresh, model listing, inference and revocation
read the saved `proxy.enabled`, `proxy.scope.llm_api`, `proxy.url` and
`proxy.no_proxy` settings. They share
[`llm_proxy.py`](../../src/utils/llm_proxy.py) with API model discovery,
connection probes and Worker calls. Requests and HTTPX adapters apply the
same host, suffix, port, IP and CIDR bypass rules without changing process-wide
environment variables.

An explicit saved proxy is used only when both enable and LLM-scope switches
are set. A matching `no_proxy` rule forces a direct connection, including when
an ambient environment proxy exists. With no saved LLM proxy override, each
HTTP client retains its normal environment behavior. The system browser's
OpenAI page follows the browser's own network settings.

## Restricted inference

- Send the selected exact model slug; the provider determines its availability
  for the chosen ChatGPT account.
- Use the public Responses endpoint, `input` as an array,
  `store=False`, `stream=True`; consume until `response.completed`.
- Preserve system/developer instructions as a stable prefix. Supported models
  use a developer input item with an explicit cache boundary; the compatible
  request uses `instructions`. An explicit cache-control rejection falls back
  once within the same request budget.
- Never include unsupported parameters such as `temperature`, `user`,
  `background`, `max_output_tokens` or `previous_response_id`.
- Map existing JSON-output requests into Responses `text.format` and return
  a chat-shaped result so all existing Agents keep their contracts.
- A structured subscription-limit error stops inference without retrying or
  falling back to paid API calls. A process-local circuit breaker stops later
  requests for the same account in the current worker process.
- Distinguish quota/eligibility/policy errors from temporary routing failures.
  Token accounting is diagnostic only and does not imply remaining monetary
  balance or subscription quota.

## Security and compatibility

- Never store OAuth tokens in `.env`, GitHub Actions secrets, WebUI JSON,
  diagnostic logs, source control, container images, backups or URLs.
- Only owner-authenticated WebUI operations, the local CLI or the explicitly
  authorized self-hosted worker may manage credential storage.
- Credentials transferred to a VM must be protected via SSH, preserving the
  destination VM host ID. Shared hosted runners and multi-tenant SaaS use are
  not supported.
- The legacy API key path remains the default and is not replaced.
- A different model, account or billing mode must invalidate relevant cached
  generation-stage results; protected credential values must never appear in
  audit metadata.

## Tests and acceptance

Automated, secret-free CI exercises:

1. PKCE authorization URL, State/client-ID validation, OIDC identity handling
   with synthetic verifier responses, automatic loopback callback and manual
   remote completion; owner/session binding, expiry, replay, duplicate
   parameters and exact callback matching.
2. Owner-protected file permissions, refresh-token rotation, account
   separation, selection, remote revocation discovery and quota stops.
3. Model availability filtering, requested ChatGPT-only mode, stream
   completion/failure, forbidden sampling-field omission and agent dispatch.
4. Shared saved-proxy routing and bypass rules for catalog, probe, Worker
   inference and subscription lifecycle requests.
5. Chromium interaction checks for opening authorization separately, keeping
   the original panel available and clearing manual callback input.

Relevant regressions are in
[`test_subscription_webui_oauth.py`](../../tests/test_subscription_webui_oauth.py),
[`test_subscription_siwc.py`](../../tests/test_subscription_siwc.py),
[`test_llm_provider_api.py`](../../tests/test_llm_provider_api.py),
[`test_llm_proxy_routing.py`](../../tests/test_llm_proxy_routing.py) and
[`webui_browser_smoke.cjs`](../../tests/webui_browser_smoke.cjs).

No real OpenAI authorization or subscription inference was performed in this
implementation review. **The remaining human acceptance gate** is OpenAI
consent on an eligible ChatGPT account, model listing, a live streamed request,
restart/refresh and optional revoke on a local or self-hosted machine. A
successful mocked CI run is not proof of real plan eligibility.

After login, run `PYTHONPATH=src python -m utils.subscription_siwc smoke --model 'MODEL_SLUG'`,
replacing `MODEL_SLUG` with a catalog slug, and check ChatGPT Settings → Usage. Do not
post credentials, callback codes or account-specific tokens in review comments.

Detailed steps: [ChatGPT subscription operator guide](../guides/subscription-providers.md).

## Official sources

- [OpenAI registration and sign-in](https://developers.openai.com/siwc/token-sharing-open-source/sign-in)
- [OpenAI account and token lifecycle](https://developers.openai.com/siwc/token-sharing-open-source/profiles-and-sessions)
- [OpenAI model listing and streaming](https://developers.openai.com/siwc/token-sharing-open-source/models-and-inference)
- [OpenAI errors and recovery](https://developers.openai.com/siwc/token-sharing-open-source/errors-and-recovery)
- [OpenAI preview limitations](https://developers.openai.com/siwc/token-sharing-open-source/preview-limitations)
- [OpenAI self-hosted VM guidance](https://developers.openai.com/siwc/token-sharing-open-source/self-hosted-vms)
