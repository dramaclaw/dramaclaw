// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { resolvePikoAssetBase } from "../../piko-assets.config.mjs";

const PIKO_ASSET_BASE_URL = resolvePikoAssetBase(import.meta.env.VITE_PIKO_ASSET_BASE);

export function pikoAssetUrl(relativePath: string): string {
  return `${PIKO_ASSET_BASE_URL}${relativePath}`;
}
