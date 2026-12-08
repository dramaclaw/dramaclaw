// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
const PIKO_ASSET_BASE_URL = "https://nfg-web-assets.cdnfg.com/dramaclaw/pikoworld/";

export function pikoAssetUrl(relativePath: string): string {
  return `${PIKO_ASSET_BASE_URL}${relativePath}`;
}
