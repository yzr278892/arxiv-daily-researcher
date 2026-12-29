# ChatGPT subscription (official Sign in with ChatGPT, experimental)

This guide covers **only ChatGPT plan-backed inference** for eligible self-hosted
ArXiv Daily Researcher (ADR) installations. No other consumer subscription
login mechanisms are integrated.

API keys remain the default. When enabled explicitly per CHEAP_LLM or
SMART_LLM role, ChatGPT SIWC uses the user's own authorized subscription
allowance; no OpenAI API key is consumed or billed for those requests.

This integration is experimental. Model eligibility and quotas depend on the
account and its authorized workspace. The model catalog shows the account's
available options. Run the optional one-request check below before relying
on subscription access for scheduled research.

For Docker host access and initial administrator setup, see the
[deployment guide](deployment-en.md#network).

## Supported setups and authentication choices

| Environment | How to complete sign-in |
| --- | --- |
| Self-hosted NAS, remote Docker or VPS | Authorize in a new tab, then submit the full loopback callback URL in the original authenticated WebUI session |
| WebUI reached through `127.0.0.1` | Automatic callback to the local panel, including through an SSH tunnel |
| Locally installed Python application | Built-in CLI loopback OAuth |
| GitHub-hosted Actions runner or shared SaaS | Not supported |

OpenAI requires `redirect_uri` to be
`http://127.0.0.1:{port}/auth/callback`. Keep the generated address unchanged,
including its port; a NAS hostname, public address or `localhost` cannot replace
`127.0.0.1`. This address points to the device running the browser. When it
cannot reach the panel, use the manual completion steps in section B.
See OpenAI's [registration and sign-in requirements](https://developers.openai.com/siwc/token-sharing-open-source/sign-in).

## A. Local CLI sign-in (optional)

From a source checkout on the computer running your browser:

```sh
python -m pip install -r requirements-core.txt
PYTHONPATH=src python -m utils.subscription_siwc login
```

Windows PowerShell:

```powershell
$env:PYTHONPATH = "src"
python -m utils.subscription_siwc login
```

The helper opens OpenAI's real consent screen, starts a temporary
`127.0.0.1` listener, validates State/PKCE/nonce and verifies the signed
ID token. Credentials are saved only after identity validation.
The authorization URL contains no access or refresh token.

The authorization request asks for `chatgpt.tokens.use.direct`; if this
permission is declined, a successful identity login **does not enable**
subscription inference. A new, user-initiated sign-in with the saved registration
requests `prompt=consent` for this declined grant, without prompting on every
normal sign-in.

List the selected account's currently available models (live catalog request,
not a text-generation call):

```sh
PYTHONPATH=src python -m utils.subscription_siwc status
PYTHONPATH=src python -m utils.subscription_siwc models
```

To exercise actual entitlement, perform **one** intentionally
quota-consuming test. Replace `MODEL_SLUG` with an available `slug`:

```sh
PYTHONPATH=src python -m utils.subscription_siwc smoke --model 'MODEL_SLUG'
```

The command must receive a completed SSE response, not only a partial stream.

## B. WebUI sign-in on a NAS, remote host or local computer

Sign in as an **administrator or advanced user** and open
**Configuration → API → Subscription Accounts**. WebUI authentication must
be enabled to manage personal subscription accounts. Use HTTPS when accessing
the panel over the public internet.

1. Choose **Authorize ChatGPT** or **Add account** if another account is
   already saved. OpenAI opens in a new tab while the original panel reveals
   the callback card. If the browser blocks the new tab, use
   **Open the OpenAI authorization page** in the panel.
2. Complete the OpenAI sign-in and consent screen. Allow
   `chatgpt.tokens.use.direct` to enable subscription inference.
3. If the callback opens the panel automatically, authorization is complete.
   For a NAS or remote host, the browser may instead show an unreachable
   `127.0.0.1` page. Copy the **entire URL from that failed page's address bar**.
4. Return to the original panel. Paste the unchanged URL in the callback
   card and choose **Complete sign-in**.
5. Make the authorized account current from its card, fetch models, add the
   ones you need to its model list, and assign task models as described in
   section C.

Within **five minutes of starting sign-in**, submit the callback in the
same authenticated browser session. Each code is valid for a single exchange.
If OpenAI rejects it, choose **Reopen the OpenAI authorization page** and
use the new callback address. On the automatic callback page, choose
**Retry ChatGPT sign-in**. The retry reuses the client registration and
requests a fresh code. If the attempt expired or the WebUI restarted,
begin sign-in again from the subscription settings.

The pasted URL contains a short-lived authorization code. Submit it only to
the original panel, and do not share it in chats or Issues. ADR does not save
the pasted URL in configuration or browser draft storage; the input is cleared
on submission and after successful authorization. Tokens remain on the
server and are excluded from settings exports.

Authorized accounts appear as separate cards, filtered by subscription service;
currently only ChatGPT is supported. Each card lets an administrator or advanced user make it current;
its top-right controls refresh account status or disconnect that account.
Refreshing status does not select an account, fetch models or generate text.
Authorization problems remain visible on the affected card. Adding another
account starts a separate registration. Model controls use the current account,
and each account retains its own available models and saved model list.

### Automatic local and SSH callbacks

For an already configured local source installation, start the panel on the
browser computer:

```sh
PYTHONPATH=src \
  uvicorn modern_webui.app:app --host 127.0.0.1 --port 8501
```

Open `http://127.0.0.1:8501` and follow the sign-in steps above.

For a remote Docker panel, first forward its WebUI port over SSH:

```sh
ssh -N -L 18501:127.0.0.1:8501 user@HOST
```

Replace `user@HOST` with your SSH account and server. Keep the tunnel open,
then sign in to the panel at `http://127.0.0.1:18501` and start authorization
there. The callback returns to the browser computer on that same port and
travels through the tunnel to the panel.

The automatic callback validates the one-time authorization state and returns
to the panel without OAuth query parameters. It does not create a WebUI login
session. If the panel requires secure HTTPS cookies, use its normal HTTPS
address and the manual completion flow instead of signing in through an HTTP
tunnel.

## C. Select LLM billing mode and model

In **Configuration → API**, each task role has a **Source** and **Model**
selector. The low-cost role (CHEAP_LLM) and high-cost role (SMART_LLM)
can use different sources or the same model.

- Under **API Providers**, add a provider with its own Base URL and API key.
  A local compatible service may leave the key empty if it requires no
  authentication. Fetch its catalog or enter an exact model ID to add it.
- Under **Subscription Accounts**, make the required authorized account current
  from its card. Use the current account's **Fetch models** control and add the
  required model IDs to its list. The provider's exact model `slug` is preserved.
  Both task roles use the current subscription account when their source is
  ChatGPT.

Choose a source and one of its added models for each role, then click
**Save all changes**. The selections are saved in `runtime/config.json`.
Existing two-model environment settings are imported into the provider view
when no saved LLM workspace exists. Use the API page to update that workspace.
New tasks use the saved selection; running tasks retain their original account
and model identity.

Either role may stay on API-key billing. Subscription expiration, policy
failure or quota exhaustion produces an error without switching to paid API
requests. Subscription mode uses reasoning effort and omits temperature.

Each role's **Test model** button sends a short inference request through its
selected authentication mode and model. For ChatGPT subscriptions, the panel
requests JSON and checks that the completed response contains the expected
test value. This uses a small amount of subscription allowance. Refreshing
account status or fetching the model catalog sends no inference request. The
CLI `smoke` command checks that a text inference response completes.

For supported GPT-5.6 and later models, subscription requests place fixed
instructions before paper content and mark their cache boundary. The default
provider cache lifetime is retained. An explicit rejection of cache controls
falls back once to the compatible request shape, within the same request
budget. When the Worker has only one request left for the current stage, it
uses the compatible shape immediately. A prefix must meet the provider's
minimum cache length to qualify. See the official
[prompt caching guide](https://developers.openai.com/api/docs/guides/prompt-caching).

## D. Optional transfer of an existing CLI session

A NAS can authorize directly through section B. When migrating an existing
CLI session, OpenAI also documents protected credential transfer to a
self-hosted VM. Complete section A on a machine you control, then transfer
the credential store over an authenticated encrypted channel.

1. On the VM, create **its own** persistent host identifier before importing
   credentials (example container name from the standard Compose deployment):

   ```sh
   docker exec -u 1000:1000 -e PYTHONPATH=/app/src \
     arxiv-daily-researcher python -c \
     'from utils.subscription_state import host_id; print(host_id())'
   ```

   Replace `1000:1000` with your configured Docker `PUID:PGID`.
2. Transfer your local `runtime/subscriptions/openai.json` using SSH/SCP
   into the VM's **own** `runtime/subscriptions/openai.json` (a mounted
   directory shared by Worker and WebUI in the standard Compose setup).
   This file contains the account registry; do not overwrite an existing
   destination registry containing other authorizations.
3. Retain the VM's own `host.json`; **do not** overwrite it with the
   laptop's host identifier. Require directory mode `0700` and file mode
   `0600`, owned by the mapped runtime user. Do not commit these files,
   attach them to GitHub issues, or put them in your usual backup/export.
4. In the remote WebUI, sign in as an administrator or advanced user and make the imported account
   current from its card. Add its models, choose ChatGPT as the source for the
   required task roles, and save settings before starting a new task.

OpenAI documents that transferred sessions currently have limitations for
host-specific attribution and revocation. The VM refreshes the imported
credentials thereafter. Multi-tenant sharing is not supported.

## Network proxy settings

The saved **Network Proxy Settings** under **Configuration → Advanced** apply
when both the proxy and its **LLM API** scope are enabled. API model catalogs,
connection tests, research calls and server-side subscription operations share this routing.
Subscription operations include code exchange, identity-key lookup, token
refresh, model listing, inference and revocation.

Save proxy changes before retrying. Addresses matching the saved `no_proxy`
list use a direct connection; this bypass also overrides an environment proxy.
Without an enabled saved LLM proxy, HTTP clients retain their normal environment
proxy behavior. The OpenAI page opened in your browser uses the browser's own
network settings.

## Local credentials and account lifecycle

ADR stores the current and past issued `oaiapp_...` account registrations
under `runtime/subscriptions/openai.json`, with an independent persistent
host ID in `runtime/subscriptions/host.json`. Files are atomically replaced
with mode `0600` under a `0700` directory on Unix. The directory is
excluded by the repository's `.gitignore`.

Access tokens are short-lived. The worker refreshes using the newest rotating
refresh token and serializes refreshes across processes; account switching
does not change the identity pinned by an already-running research task.
Confirmed terminal grant failures require sign-in again; temporary failures
retain usable credentials.

To manage accounts via CLI:

```sh
PYTHONPATH=src python -m utils.subscription_siwc login --new-account
PYTHONPATH=src python -m utils.subscription_siwc select 'ISSUED_CLIENT_ID'
PYTHONPATH=src python -m utils.subscription_siwc disconnect
```

Replace `ISSUED_CLIENT_ID` with the registration ID shown by `status`.

The CLI `disconnect` command targets the selected account. Disconnection
attempts revocation at the endpoint advertised in OpenAI's OpenID Connect
discovery document, then always clears that account's local tokens. If remote
revocation cannot be confirmed, also disconnect the app in ChatGPT Settings.

## Quota, errors and troubleshooting

- If a model test passes but a daily run fails during scoring, check the
  Worker's image and the model and authorization source for that run. Saved
  model settings apply when a new task starts.
- **Missing keyword scores** can occur when a model skips a term or changes
  its wording. The Worker keeps valid scores for exact matches. If the rest
  of the response is valid and a request remains in the scoring budget, it
  asks for the missing scores once using numbered keys. Papers with unresolved
  errors stay queued. Check the run's failure summary and use the daily
  research page to retry them.
- ChatGPT plan availability, eligibility and model catalog are determined by
  OpenAI, not ADR. App quotas are shared as documented for your subscription.
- A `subscription_sharing_usage_limit_exceeded` response stops further
  subscription requests for the same registered account in the current worker
  process. Check **ChatGPT Settings → Usage**; do not guess the reset time.
- `subscription_sharing_usage_unavailable` is a temporary availability
  failure, not evidence of an exhausted plan. Bounded retries may apply.
- `401/403` may mean invalid auth, insufficient scope, ineligible user,
  region restriction or unsupported route, and should not silently use the
  paid API path.
- Worker token counts are diagnostic and **not** a remaining subscription
  credit balance.
- An expired/revoked login needs reauthorization. If the WebUI's
  unauthenticated mode is active, personal subscription operations are
  intentionally blocked; use the CLI or enable panel authentication.

## Manual acceptance before enabling production use

Verify all five on a self-hosted machine and **never share the tokens**:

1. Initial and returning ChatGPT sign-in and scope acceptance, including manual
   callback completion when using a remote panel.
2. A nonempty model catalog for the selected ChatGPT account.
3. A real `smoke` request with `response.completed`.
4. Worker restart plus token refresh after access-token expiry.
5. Safe disconnect and local credential invalidation.

CI mocks the login and requests; it cannot substitute for these checks.

## Official documentation

- [Registration and sign-in](https://developers.openai.com/siwc/token-sharing-open-source/sign-in)
- [Accounts, refresh and disconnect](https://developers.openai.com/siwc/token-sharing-open-source/profiles-and-sessions)
- [Models and inference](https://developers.openai.com/siwc/token-sharing-open-source/models-and-inference)
- [Self-hosted VM transfer](https://developers.openai.com/siwc/token-sharing-open-source/self-hosted-vms)
- [Errors and recovery](https://developers.openai.com/siwc/token-sharing-open-source/errors-and-recovery)
- [Preview limitations](https://developers.openai.com/siwc/token-sharing-open-source/preview-limitations)
