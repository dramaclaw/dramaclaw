// SPDX-License-Identifier: Elastic-2.0
import { readFileSync } from "node:fs";
import { pikoAssetUrl } from "@/lib/piko-assets";
import manifest from "../../scripts/piko-asset-manifest.json";

const baseUrl = pikoAssetUrl("");

export function pikoAssetFixturePath(url: string): string {
  if (!url.startsWith(baseUrl)) throw new Error(`Unexpected Piko asset URL: ${url}`);
  return `node_modules/.cache/piko/${url.slice(baseUrl.length)}`;
}

export function readPikoFixtureJson(relativePath: string) {
  return JSON.parse(readFileSync(pikoAssetFixturePath(pikoAssetUrl(relativePath)), "utf8"));
}

export function pikoPublishedAsset(relativePathOrUrl: string) {
  const key = relativePathOrUrl.startsWith(baseUrl)
    ? relativePathOrUrl.slice(baseUrl.length)
    : relativePathOrUrl;
  return (manifest as Record<string, { bytes: number; sha256: string }>)[key];
}
