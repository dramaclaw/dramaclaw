// SPDX-License-Identifier: Elastic-2.0
import { existsSync, readFileSync } from "node:fs";
import { pikoAssetUrl } from "@/lib/piko-assets";
import manifest from "../../scripts/piko-asset-manifest.json";

const baseUrl = pikoAssetUrl("");

function pikoAssetKey(relativePathOrUrl: string): string {
  return relativePathOrUrl.startsWith(baseUrl) ? relativePathOrUrl.slice(baseUrl.length) : relativePathOrUrl;
}

export function pikoAssetFixturePath(relativePathOrUrl: string): string {
  const key = pikoAssetKey(relativePathOrUrl);
  if (!Object.prototype.hasOwnProperty.call(manifest, key)) throw new Error(`Piko fixture is missing from the release manifest: ${key}`);
  const file = `node_modules/.cache/piko/${key}`;
  if (!existsSync(file)) {
    throw new Error(`Piko fixture has not been synced: ${key}. Check the test fixture selection in scripts/sync-piko-assets.mjs.`);
  }
  return file;
}

export function readPikoFixtureJson(relativePath: string) {
  return JSON.parse(readFileSync(pikoAssetFixturePath(relativePath), "utf8"));
}

export function pikoPublishedAsset(relativePathOrUrl: string) {
  const key = pikoAssetKey(relativePathOrUrl);
  return (manifest as Record<string, { bytes: number; sha256: string }>)[key];
}
