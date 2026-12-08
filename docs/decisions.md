# Decisions

Dated decisions, each with the alternative that was rejected and why.

## 2026-12-07: diagnostics carry no VIN, location or account identifiers

A diagnostics dump is pasted into public issues, and it leaked in four places.
`last_webhook_request_raw` kept the body of a rejected or unparsable request as
one string, which `async_redact_data` cannot look inside. The parsed copy,
`last_webhook_request`, kept the VIN, because the VIN signal carries it under
the generic key `value`, along with the user id, the vehicle id and Smartcar's
`webhookId`. The `data` and `signal_store` sections, the entry's `vehicles` and
the entry's `unique_id` were keyed by, or made of, vehicle ids. The entry's
`user_id` was not in `TO_REDACT` either.

Now the raw body is replaced by its length and a note. Signals in the
`Location` and `VehicleIdentification` groups are matched by code or group, in
the parsed copy and in the coordinator data, and every value in their body is
redacted while the keys stay. The `user` object is redacted whole and the
`vehicle` object loses its id but keeps make, model and year. Vehicle ids are
replaced by `vehicle_1`, `vehicle_2` and so on, in the entry's order, so the
sections still line up. A final pass redacts any string that still contains one
of the entry's own vehicle ids, VINs, user id, webhook id or cloudhook id.

Rejected alternative: keep the raw body of a 401 so a signature mismatch can be
reproduced byte for byte. That needs the exact bytes Smartcar signed, which no
redacted form preserves, and a stale Application Management Token, the usual
cause, is diagnosed from the 401 itself. The debug log still records the raw
body for an operator who needs it and decides to share it.

## 2026-12-07: VERIFY answers only a token-shaped challenge

The VERIFY answer is `HMAC-SHA256(management token, challenge)`, and the
`SC-Signature` that authenticates a delivery is `HMAC-SHA256(management token,
raw body)`. The handler answered VERIFY without a signature and hashed whatever
`data.challenge` held, so anyone holding the webhook URL could send the JSON of a
forged delivery as the challenge, receive its valid signature, and then post that
delivery to be accepted as if Smartcar had sent it. A malformed VERIFY (no
challenge, or a non-string one) raised inside the handler instead, which Home
Assistant turns into an empty 200.

The handler now answers only a challenge that fully matches
`[A-Za-z0-9_-]{1,128}` and answers anything else, including a missing or
non-string challenge, with `400 invalid_challenge` and no digest. Smartcar's
documentation describes the challenge only as a random string, and its example
is a UUID, so the alphabet was not widened. That alphabet contains no `{`, and
every body the handler acts on is a JSON object, so no answer can be a valid
signature for one.

Rejected alternative: require and verify `SC-Signature` on VERIFY. Smartcar's
callback verification page, read on the same day, says VERIFY carries the same
header and that an unverified challenge must never be hashed, and that would be
the stronger fix. This handler has answered unsigned challenges since the fork
began, the event reference page for VERIFY does not mention the header, and no
live VERIFY has been captured to confirm it is present and computed over the raw
body. Requiring it on that evidence risks a webhook that can never verify. Once a
live VERIFY confirms the header, requiring it is the next step; the challenge
pattern stays either way, as defense in depth.

## 2026-12-07: two upstream fixes ported by hand from wbyoung/smartcar

The fork's coordinator, entity layout and webhook troubleshooting path have
diverged far enough from upstream that a merge or cherry-pick does not apply,
so these were ported by hand onto the fork's own code and tests.

- Upstream 92a6b3f (with the snapshot update in 3977e6e): the charge limit
  number falls back to `charge-chargelimits.activeLimit` when `values` holds
  no global unconditional limit. Some vehicles (the VW ID.7, and the Jaguar
  I-PACE and Polestar 2 webhook fixtures in this repository) send
  `{"values": [], "activeLimit": 90, "unit": "percent"}`, and the entity was
  unavailable for them. The coordinator's percent conversion rescales only
  `values`, so `activeLimit` is still a whole percent and is used as is.
- Upstream 092954e: `redact_webhook_url` in `webhooks.py` replaces the last
  path segment of a webhook or cloudhook URL with `**REDACTED**`. That segment
  is a bearer secret: anyone holding it can post events to the instance. The
  fork's comments called the URL "not secret", which was wrong. Upstream
  redacted one log line; the fork exposed the URL or id in more places, and
  all of them are now redacted: the `Registering webhook` debug line, the
  `Smartcar webhook match` debug line and the no-match warning (the expected
  URL and every callback URI read from the application), the
  `no_matching_webhook` repair issue placeholders (and so the
  `smartcar_issue_raised` event), the `Removing Smartcar cloudhook` debug
  line (which logged the bare id), and the diagnostics dump (`webhook_url`,
  and `webhook_id` in the entry data, which `TO_REDACT` did not cover).

Rejected alternative: keep the full URL in the `no_matching_webhook` repair
issue because the user needs it to fix the dashboard. Repair issues are
persisted in `.storage`, screenshotted into bug reports and copied onto the
bus by `smartcar_issue_raised`; the full URL is already shown, to an admin
only, on the integration's Configure screen, and the repair text now points
there. The config and options flow screens still show the full URL, because
pasting it into the Smartcar dashboard is their purpose.

Not ported, because the fork already covers them differently: the
deprecated config entry reloading fix, the v3 VIN signal 404 fix, the
permission error log level, and the minimum Home Assistant version. Upstream's
read-only door lock binary sensor (a36d4f9) was not ported either; the fork
has no equivalent yet (the `lock` entity needs both `read_security` and
`control_security`), and adding one is a feature for a separate change.

## 2026-09-22: release-drafter removed in favor of merge-driven CalVer releases

`release-drafter` ran on every push to `main` and failed on every one of
them. It parses tags as semantic versions, so the calendar tags this
repository publishes (`2026.09.22.1`) did not parse and it resolved the next
version as `v0.1.0`. It then failed again with "Resource not accessible by
integration", because the workflow declared no `contents: write` permission
and release-drafter creates a draft release. The workflow therefore produced
nothing but a red run on main, and every release was actually created by hand
with `gh release create`.

The hand-driven path had a second defect. The manifest version on `main`
stayed at `0.1.0`, and `.github/update_hacs_manifest.py` patched the version
only inside the release asset at packaging time. The tree and the artifact
disagreed, so nothing but the packaging script enforced the invariant HACS
depends on, and a release built any other way would have shipped `0.1.0`.

The replacement is the release and security baseline used across the other
Home Assistant repositories: the manifest on `main` holds the real version, a
merge to `main` publishes it, and `prepare-release.yml` opens the next bump.
Release notes come from `--generate-notes`, which builds them from the
squash-merged pull request titles that `pr-lint` already forces to be
conventional commits. That covers what release-drafter was configured to
produce, without a second version scheme.

Rejected alternatives:

- Teach release-drafter the calendar scheme with `version-resolver` and a
  `version-template`. It would still be a second place that decides a version,
  competing with the manifest, and the invariant would still be enforced
  nowhere.
- Keep `release.yaml` firing on `release: published` and keep creating
  releases by hand. This keeps a human in the path of the version invariant,
  which is exactly where the `0.1.0` drift came from.

`.github/release-drafter.yml`, `.github/workflows/release-drafter.yaml`,
`.github/workflows/release.yaml`, and `.github/update_hacs_manifest.py` were
deleted in the same change.

## 2026-09-22: the HACS asset keeps the name smartcar.zip

`hacs.json` sets `zip_release` with `filename: smartcar.zip`, and installed
clients look for exactly that asset name on each release. The deterministic
archive built by `scripts/build_release_artifacts.py` therefore keeps the
name and keeps the contents of `custom_components/smartcar` as its root, which
is what the previous `zip -r` step produced.
