// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { createHash, randomUUID } from "node:crypto";
import { mkdir, readFile, rename, rm, writeFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

const baseUrl = "https://nfg-web-assets.cdnfg.com/dramaclaw/pikoworld/";
const manifest = JSON.parse(await readFile(new URL("./piko-asset-manifest.json", import.meta.url)));
const localSource = process.env.PIKO_ASSET_SOURCE_DIR;
const includeAll = process.argv.includes("--all");
const root = fileURLToPath(new URL(
  includeAll ? "../public/piko/" : "../node_modules/.cache/piko/", import.meta.url,
));

function usedByTests(key) {
  return key.endsWith(".json")
    || /^world\/characters\/.*\.png$/.test(key)
    || /^world\/audio\/grass-step-.*\.wav$/.test(key)
    || /^world\/maps\/welcome-courtyard\/(animals\/.*|effects\/(east-tree-canopy-atlas|west-(garden|grove-rear|hall)-|flying-bird-atlas|thin-cloud).*)\.png$/.test(key);
}

function verify(key, bytes, expected) {
  if (bytes.length !== expected.bytes || createHash("sha256").update(bytes).digest("hex") !== expected.sha256) {
    throw new Error(`Piko asset does not match the release manifest: ${key}`);
  }
}

async function sync([key, expected]) {
  const destination = path.join(root, key);
  const existing = await readFile(destination).catch(error => {
    if (error.code !== "ENOENT") throw error;
    return null;
  });
  if (existing) {
    verify(key, existing, expected);
    return;
  }

  let bytes;
  if (localSource) {
    bytes = await readFile(path.join(localSource, key));
  } else {
    const response = await fetch(new URL(key, baseUrl), { signal: AbortSignal.timeout(30_000) });
    if (!response.ok) throw new Error(`Piko asset request failed (${response.status}): ${key}`);
    bytes = Buffer.from(await response.arrayBuffer());
  }
  verify(key, bytes, expected);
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
