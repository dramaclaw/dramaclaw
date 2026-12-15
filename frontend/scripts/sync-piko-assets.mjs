// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { createHash, randomUUID } from "node:crypto";
import { mkdir, readFile, realpath, rename, rm, writeFile } from "node:fs/promises";
import path from "node:path";
import { setTimeout } from "node:timers/promises";
import { fileURLToPath } from "node:url";
import { loadEnv } from "vite";
import { resolvePikoAssetBase } from "../piko-assets.config.mjs";

const manifest = JSON.parse(await readFile(new URL("./piko-asset-manifest.json", import.meta.url)));

function usedByTests(key) {
  return key.endsWith(".json")
    || /^world\/characters\/.*\.png$/.test(key)
    || /^world\/audio\/grass-step-.*\.wav$/.test(key)
    || /^world\/maps\/welcome-courtyard\/(animals\/.*|effects\/(east-tree-canopy-atlas|west-(garden|grove-rear|hall)-|flying-bird-atlas|thin-cloud).*)\.png$/.test(key);
}

function matchesManifest(bytes, expected) {
  return bytes.length === expected.bytes
    && createHash("sha256").update(bytes).digest("hex") === expected.sha256;
}

async function download(url) {
  for (let attempt = 0; ; attempt++) {
    try {
      const response = await fetch(url, { signal: AbortSignal.timeout(30_000) });
      if (response.ok) return Buffer.from(await response.arrayBuffer());
      await response.body?.cancel();
      if (response.status < 500 && response.status !== 429) {
        throw new Error(`Piko asset request failed (${response.status}): ${url}`, { cause: "permanent" });
      }
      throw new Error(`Piko asset request failed (${response.status}): ${url}`);
    } catch (error) {
      if (error.cause === "permanent" || attempt >= 2) throw error;
      await setTimeout(250 * (attempt + 1));
    }
  }
}

export async function syncPikoAssets({ includeAll = false, assetBase } = {}) {
  const baseUrl = resolvePikoAssetBase(assetBase);
  const localSource = process.env.PIKO_ASSET_SOURCE_DIR;
  const root = fileURLToPath(new URL(
    includeAll ? "../public/piko/" : "../node_modules/.cache/piko/", import.meta.url,
  ));

  async function sync([key, expected]) {
    const destination = path.join(root, key);
    const existing = await readFile(destination).catch(error => {
      if (error.code !== "ENOENT") throw error;
      return null;
    });
    if (existing && matchesManifest(existing, expected)) return;
    if (existing && includeAll) {
      throw new Error(`Refusing to replace a changed Piko authoring file: ${key}`);
    }

    const bytes = localSource
      ? await readFile(path.join(localSource, key))
      : await download(new URL(key, baseUrl));
    if (!matchesManifest(bytes, expected)) {
      throw new Error(`Piko asset does not match the release manifest: ${key}`);
    }
    await mkdir(path.dirname(destination), { recursive: true });
    const temporary = `${destination}.${randomUUID()}.tmp`;
    try {
      await writeFile(temporary, bytes);
      await rename(temporary, destination);
    } finally {
      await rm(temporary, { force: true });
    }
  }

  const assets = Object.entries(manifest).filter(([key]) => includeAll || usedByTests(key));
  for (let start = 0; start < assets.length; start += 8) {
    await Promise.all(assets.slice(start, start + 8).map(sync));
  }
  console.log(`Verified ${assets.length} Piko ${includeAll ? "assets" : "test fixtures"}`);
}

const entryPoint = process.argv[1] && await realpath(process.argv[1]).catch(() => null);
if (entryPoint === fileURLToPath(import.meta.url)) {
  const frontendDir = fileURLToPath(new URL("../", import.meta.url));
  const { VITE_PIKO_ASSET_BASE: assetBase } = loadEnv("development", frontendDir, "VITE_PIKO_ASSET_BASE");
  await syncPikoAssets({ includeAll: process.argv.includes("--all"), assetBase });
}
