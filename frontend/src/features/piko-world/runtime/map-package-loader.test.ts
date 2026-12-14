// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { readPikoFixtureJson } from "@/__tests__/piko-asset-fixture";
import { pikoAssetUrl } from "@/lib/piko-assets";
import { resolvePikoAssetBase } from "../../../../piko-assets.config.mjs";
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  loadPikoMapManifest,
  loadPikoMapNavigation,
  loadPikoMapOcclusion,
  loadPikoMapInteractions,
  resolvePikoMapAssetUrl,
} from "./map-package-loader";

const manifest = readPikoFixtureJson("world/maps/welcome-courtyard/manifest.json");
const navigation = readPikoFixtureJson("world/maps/welcome-courtyard/data/navigation.json");
const interactions = readPikoFixtureJson("world/maps/welcome-courtyard/data/interactions.json");
const occlusion = readPikoFixtureJson("world/maps/welcome-courtyard/data/occlusion.json");

function mockJsonResponse(value: unknown) {
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => value,
    }),
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("Piko World map package loader", () => {
  it("normalizes a versioned HTTPS mirror and rejects unsafe overrides", () => {
    expect(resolvePikoAssetBase()).toBe("https://nfg-web-assets.cdnfg.com/dramaclaw/pikoworld/");
    expect(resolvePikoAssetBase("https://mirror.example.test:8443/piko/release-2"))
      .toBe("https://mirror.example.test:8443/piko/release-2/");
    expect(() => resolvePikoAssetBase("http://mirror.example.test/piko")).toThrow("HTTPS");
    expect(() => resolvePikoAssetBase("https://mirror.example.test/piko?v=2")).toThrow("HTTPS");
    expect(() => resolvePikoAssetBase("https://mirror.example.test/piko#")).toThrow("HTTPS");
  });

  it("loads map manifests and relative assets from the CDN", async () => {
    const packageUrl = pikoAssetUrl("world/maps/welcome-courtyard/");
    mockJsonResponse(manifest);
    await loadPikoMapManifest("welcome-courtyard");
    expect(fetch).toHaveBeenCalledWith(`${packageUrl}manifest.json`, expect.anything());
    expect(resolvePikoMapAssetUrl("welcome-courtyard", "base.png?v=1")).toBe(`${packageUrl}base.png?v=1`);
  });

  it.each([
    "../artisan-market/base.png",
    "https://other.example/dramaclaw/pikoworld/world/maps/welcome-courtyard/base.png",
  ])("rejects map assets outside the CDN package: %s", (asset) => {
    expect(() => resolvePikoMapAssetUrl("welcome-courtyard", asset)).toThrow("escaped its package");
  });

  it("validates interaction ownership and forwards cancellation", async () => {
    mockJsonResponse(interactions);
    const { signal } = new AbortController();
    expect((await loadPikoMapInteractions("welcome-courtyard", "data/interactions.json", signal)).interactions).toHaveLength(1);
    expect(fetch).toHaveBeenCalledWith(expect.stringContaining("/welcome-courtyard/data/interactions.json"), { cache: "no-cache", signal });
    await expect(loadPikoMapInteractions("artisan-market", "data/interactions.json")).rejects.toThrow("requested artisan-market");
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: false, status: 404 }));
    await expect(loadPikoMapInteractions("welcome-courtyard", "data/interactions.json")).rejects.toThrow("404");
  });
  it("rejects a manifest belonging to another requested map", async () => {
    mockJsonResponse(manifest);
    await expect(loadPikoMapManifest("artisan-market")).rejects.toThrow(
      "requested artisan-market, received welcome-courtyard",
    );
  });

  it("rejects navigation belonging to another requested map", async () => {
    mockJsonResponse(navigation);
    await expect(
      loadPikoMapNavigation("artisan-market", "data/navigation.json"),
    ).rejects.toThrow("requested artisan-market, received welcome-courtyard");
  });

  it("loads occlusion with cancellation and rejects another map's silhouettes", async () => {
    mockJsonResponse(occlusion);
    const controller = new AbortController();
    expect((await loadPikoMapOcclusion("welcome-courtyard", "data/occlusion.json", controller.signal)).occluders).toHaveLength(32);
    expect(fetch).toHaveBeenCalledWith(expect.stringContaining("/welcome-courtyard/data/occlusion.json"), {
      cache: "no-cache", signal: controller.signal,
    });
    await expect(loadPikoMapOcclusion("artisan-market", "data/occlusion.json")).rejects.toThrow("requested artisan-market");
  });

  it("reports missing occlusion instead of silently allowing characters through scenery", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: false, status: 404 }));
    await expect(loadPikoMapOcclusion("welcome-courtyard", "data/occlusion.json")).rejects.toThrow("404");
  });
});
