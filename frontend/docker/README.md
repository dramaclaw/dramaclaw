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

SaaS, self-hosted, and desktop frontends load Piko assets directly from
`https://nfg-web-assets.cdnfg.com/dramaclaw/pikoworld/`. The base URL is defined
in `src/lib/piko-assets.ts`. Piko World requires network access in every edition.

Nginx redirects legacy `GET` and `HEAD` requests under `/piko/` to the CDN,
preserving relative paths and query strings for pages opened before the upgrade.

Git stores the asset manifest in `frontend/scripts/piko-asset-manifest.json`.
From `frontend/`, `pnpm test` downloads and verifies the fixtures it needs.
For asset authoring, run `node scripts/sync-piko-assets.mjs --all` to restore the
full set under the ignored `public/piko/` directory. Set
`PIKO_ASSET_SOURCE_DIR` to a local copy of the assets to restore without network
access. Builds use the CDN URLs and do not need to sync assets first.
