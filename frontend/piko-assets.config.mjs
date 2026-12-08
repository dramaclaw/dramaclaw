// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
export const DEFAULT_PIKO_ASSET_BASE = "https://nfg-web-assets.cdnfg.com/dramaclaw/pikoworld/";

export function resolvePikoAssetBase(override) {
  const input = override?.trim() || DEFAULT_PIKO_ASSET_BASE;
  const url = URL.canParse(input) ? new URL(input) : null;
  if (!url || url.protocol !== "https:" || url.username || url.password || /[?#]/.test(input) || !/^https:\/\/[a-z0-9.\[\]:-]+$/i.test(url.origin)) {
    throw new Error("VITE_PIKO_ASSET_BASE must be an HTTPS URL without credentials, query, or fragment");
  }
  return url.href.endsWith("/") ? url.href : url.href + "/";
}
