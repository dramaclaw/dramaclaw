// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { syncPikoAssets } from "./sync-piko-assets.mjs";

export default async function setupPikoFixtures(project) {
  await syncPikoAssets({ assetBase: project.vite.config.env.VITE_PIKO_ASSET_BASE });
}
