# Payment form destinations

The frontend serves a restrictive Content-Security-Policy. By default,
`form-action` permits only same-origin forms. Hosted Epay/PayBridge checkout uses
a cross-origin form POST and requires an explicit deployment allowlist.

Set this environment variable on the **frontend Nginx container**:

```yaml
CSP_PAYMENT_FORM_ORIGINS: "https://pay.example.test"
```

Replace the example with the public HTTPS origin from the configured checkout
endpoint. Multiple origins are space-separated. Include a non-default port if
used. Do not include paths, trailing slashes, credentials, query strings,
fragments, wildcard hosts, or CSP directives. If the provider redirects the form
to another origin, allow only the exact required destination origins as well.

The startup hook validates the value before Nginx template substitution and
refuses invalid values. An empty/unset value keeps same-origin-only behavior.
The setting changes `form-action` only, not script, connection or frame policy.

Roll out the new frontend image **with the allowlist**, then reload the checkout
page. Verify its response header contains the expected `form-action` origins and
complete a checkout navigation. Existing open tabs retain their previous CSP
until reloaded. This does not change popup behavior or payment webhook handling.

# Hosted OpenFilm preview

Set `CSP_OPENFILM_PREVIEW_ORIGIN` on the frontend Nginx container to the same
HTTPS origin as the API's `SUPERTALE_OPENFILM_STUDIO_PREVIEW_ORIGIN`. The startup
hook accepts one origin without paths or wildcards. It grants autoplay to the
isolated preview frame; leaving it unset preserves the default autoplay policy.
The editor keeps authenticated application URLs. Preview HTML must use a separate
origin with its own TLS ingress, routing only `/api/v1/openfilm-preview/` to the API.

# Piko runtime assets

SaaS, self-hosted, and desktop frontends default to
`https://nfg-web-assets.cdnfg.com/dramaclaw/pikoworld/`. The shared default
is in `frontend/piko-assets.config.mjs`.

Set `VITE_PIKO_ASSET_BASE` to an HTTPS mirror or release prefix when building
the frontend. For Docker, pass `--build-arg VITE_PIKO_ASSET_BASE=...`. The image
adds the configured HTTPS origin to its CSP. The mirror must preserve relative
paths and serve map data and textures with CORS, and media with byte ranges.
For local development, set the same variable in your shell or in
`frontend/.env.local`. The asset sync command reads Vite's development-mode
configuration and the Vitest fixture setup uses the resolved test-mode
configuration (including `.env.test.local`). Shell values take precedence.
An internal mirror works without public internet access.

Publish each future update to a new immutable prefix, such as
`pikoworld/<release>/`, and update the default base and SHA-256 manifest in
the same frontend change. Keep older prefixes reachable for existing tabs and
rollbacks. Treat the initial unversioned prefix as a fixed release. If it ever
needs an emergency in-place update, purge the changed CDN paths, including map
manifests and child JSON. These objects can stay cached at the edge for 30 days,
even when the browser revalidates them.

Nginx sends legacy `GET` and `HEAD` requests under `/piko/` to the initial
release, preserving paths and query strings. Older tabs served directly by the
backend via `DRAMACLAW_FRONTEND_DIST` may need a reload after an upgrade, since
that server does not apply the Nginx redirect.

Git stores the asset manifest in `frontend/scripts/piko-asset-manifest.json`.
Vitest downloads and verifies its fixture subset during setup and CI caches it
by manifest and sync script. Tests that need additional file contents must
include the new fixture in `scripts/sync-piko-assets.mjs`.

For asset authoring, run `node scripts/sync-piko-assets.mjs --all` to restore
the full release under the ignored `public/piko/` directory. Set
`PIKO_ASSET_SOURCE_DIR` to a local copy to sync without network access.
Production builds require no asset sync.
