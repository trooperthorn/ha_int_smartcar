# Security Policy

## Reporting a vulnerability

Do not open a public issue containing exploit details, credentials, private
addresses, or logs. Use GitHub's private vulnerability-reporting feature for
this repository. If private reporting is unavailable, open a minimal issue
asking the maintainer to establish a private channel; omit technical details.

Include the affected version or commit, prerequisites, impact, a minimal
reproduction, and suggested remediation. Remove tokens, API keys, cookies,
Smartcar client credentials, vehicle identification numbers, location
history, and private network details before sending anything.

## Response targets

These are project targets, not an SLA: acknowledge critical and high reports
in three business days, establish severity and containment in seven, and
publish a coordinated fix or advisory as soon as it is safely validated.
Lower-severity issues are prioritized by exploitability and impact.

## Supported version

Only the latest published release and the default branch receive security
fixes. Operators should keep Home Assistant and this integration current and
retain a tested backup.

## Security boundaries

This is a Home Assistant custom integration. It holds Smartcar OAuth client
credentials and vehicle access tokens in the Home Assistant configuration
entry store, and it exposes a webhook endpoint that Smartcar posts to. It
runs in the same Python process as Home Assistant and every other
integration, so it cannot protect its stored tokens from another integration
running in that process, and it cannot make the Home Assistant instance
itself safe to expose to the internet. The integration verifies the
Smartcar webhook signature, but the operator owns the transport: the webhook
URL must be reachable only over TLS.

### The webhook URL is a bearer secret

The last path segment of the webhook URL, the webhook id in
`/api/webhook/<id>` or the cloudhook id in a Home Assistant Cloud URL, is the
only thing that routes a request to this integration. Anyone who holds the URL
can send requests to it. What that lets them do is bounded:

- A delivery is acted on only when its `SC-Signature` header is a valid
  HMAC-SHA256 of the raw body, keyed by the Application Management Token. A
  request with a missing or wrong signature is answered with 401 and changes
  nothing.
- The `VERIFY` challenge is answered without a signature, so its answer is
  given only for a challenge of 1 to 128 letters, digits, `_` and `-`. Anything
  else, including a missing or non-string challenge, gets a 400 with no digest.
  Because the answer is the same HMAC under the same key as `SC-Signature`,
  this matters: no string in that alphabet is a JSON object, and every body
  the integration acts on is one, so a `VERIFY` answer can never be used as
  the signature of a forged delivery.
- What remains is that the holder can send requests that are rejected, which
  update the **Last Webhook Received** sensor and the diagnostics metadata,
  and can obtain `VERIFY` answers for token-shaped strings, which sign nothing
  the integration accepts.

Treat the URL like a password anyway. Do not paste it into issues, forum
posts, logs or screenshots. The integration hides its last segment in its own
log lines, repair issues, events and diagnostics. It shows the full URL only
to an administrator, on the setup and Reconfigure screens and on the
integration's Configure screen, because pasting it into the Smartcar dashboard
is what those screens are for.

To rotate the URL after it has leaked:

1. Open _Settings_ &rarr; _Devices & Services_ &rarr; _Smartcar_ &rarr;
   **Configure**, turn **Use webhooks** off, clear the Application Management
   Token field, and submit. The entry reloads, and the reload unregisters the
   webhook id that was registered when the entry was set up, so the old URL
   stops reaching the integration at once; no restart is needed. A request to
   it from then on gets an empty 200 from Home Assistant and is handed to
   nothing.
2. Open **Configure** again, turn **Use webhooks** on, paste the Application
   Management Token, and submit. A new webhook id is generated and the screen
   shows the new URL. The old id is not reused.
3. In the Smartcar dashboard, put the new URL in both callback URI fields of
   the webhook and verify it again.

With Home Assistant Cloud, the integration does not delete the old cloudhook
during a rotation: it deletes only the cloudhook for the webhook id the entry
holds when the entry itself is removed, and after a rotation that is the new
id. The old cloudhook stays in your Home Assistant Cloud preferences and keeps
forwarding to the old webhook id, which step 1 unregistered, so Home Assistant
answers with an empty 200 and passes nothing on. Removing and re-adding the
integration also rotates the URL, and it deletes the cloudhook the entry holds
at that moment. If the Application Management Token itself leaked, regenerate
it in the Smartcar dashboard and paste the new one into **Configure**: it is
the signing key on both ends.

Releases are built by the Release workflow from a protected `main` and carry
an SPDX SBOM, SHA-256 checksums, and build provenance attestations. HACS
does not check those attestations; they let an operator verify a download by
hand. The verification commands are in `docs/releasing.md`.
