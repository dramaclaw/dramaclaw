// SPDX-License-Identifier: Elastic-2.0
import { pikoAssetFixturePath } from "@/__tests__/piko-asset-fixture";
import { afterEach, expect, it, vi } from "vitest";
import { readFileSync } from "node:fs";
import { Texture, TextureSource, Ticker } from "pixi.js";
import {
  AERIAL_BODY_Z_INDEX,
  AERIAL_LANES,
  AERIAL_LANE_DEPTH,
  AERIAL_SHADOW_Z_INDEX,
  aerialCycleState,
  BIRD_ROUTES,
  birdAtlasFrames,
  CLOUD_ROUTES,
  CLOUDTOP_BIRD_ROUTES,
  CLOUDTOP_CLOUD_ROUTES,
  COURTYARD_BIRD_ATLAS_SRC,
  COURTYARD_CLOUD_SRC,
  createBirdEvent,
  createCloudEvent,
  createCloudtopCloudEvent,
  createMapAerialRuntime,
  createLaneShuffle,
  MARKET_BIRD_ROUTES,
  MARKET_CLOUD_ROUTES,
  AMBER_BIRD_ROUTES,
  AMBER_CLOUD_ROUTES,
  MAX_BIRD_COUNT,
  MAX_CLOUD_COUNT,
} from "./map-aerial-runtime";

afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

it("keeps each aerial transit bounded and fades only at its edges", () => {
  expect(aerialCycleState(0, 10, 30)).toEqual({ visible: true, progress: 0, fade: 0 });
  expect(aerialCycleState(5, 10, 30)).toEqual({ visible: true, progress: 0.5, fade: 1 });
  expect(aerialCycleState(10, 10, 30)).toEqual({ visible: false, progress: 1, fade: 0 });
  expect(aerialCycleState(35, 10, 30).progress).toBe(0.5);
});

it("reads the four registered square bird frames", () => {
  const atlas = new Texture({ source: new TextureSource({ width: 2048, height: 512 }) });
  const frames = birdAtlasFrames(atlas);
  expect(frames.map(texture => texture.frame.x)).toEqual([0, 512, 1024, 1536]);
  expect(frames.every(texture => texture.width === 512 && texture.height === 512)).toBe(true);
  frames.forEach(texture => texture.destroy(false));
  atlas.destroy(true);
});

it("keeps the aerial source assets in their registered RGBA dimensions", () => {
  const readPngContract = (src: string) => {
    const png = readFileSync(pikoAssetFixturePath(`world/maps/welcome-courtyard/${src}`));
    return [png.readUInt32BE(16), png.readUInt32BE(20), png[25]];
  };
  expect(readPngContract(COURTYARD_BIRD_ATLAS_SRC)).toEqual([2048, 512, 6]);
  expect(readPngContract(COURTYARD_CLOUD_SRC)).toEqual([1856, 528, 6]);
});

it("shuffles every aerial lane before repeating and avoids boundary duplicates", () => {
  const next = createLaneShuffle(() => 0, "middle");
  const lanes = Array.from({ length: 6 }, next);
  expect(new Set(lanes.slice(0, 3))).toEqual(new Set(AERIAL_LANES));
  expect(new Set(lanes.slice(3, 6))).toEqual(new Set(AERIAL_LANES));
  expect(lanes[2]).not.toBe(lanes[3]);
});

it("separates upper and lower routes with perspective-scaled depth", () => {
  expect(BIRD_ROUTES.upper.to.y).toBeLessThan(300);
  expect(CLOUD_ROUTES.upper.to.y).toBeLessThan(300);
  expect(BIRD_ROUTES.lower.from.y).toBeGreaterThanOrEqual(750);
  expect(BIRD_ROUTES.lower.to.y).toBeGreaterThanOrEqual(1000);
  expect(CLOUD_ROUTES.lower.from.y).toBeGreaterThanOrEqual(700);
  expect(CLOUD_ROUTES.lower.to.y).toBeGreaterThanOrEqual(900);
  expect(AERIAL_LANE_DEPTH.upper.scale).toBeLessThan(AERIAL_LANE_DEPTH.middle.scale);
  expect(AERIAL_LANE_DEPTH.middle.scale).toBeLessThan(AERIAL_LANE_DEPTH.lower.scale);
  expect(AERIAL_LANE_DEPTH.upper.duration).toBeGreaterThan(AERIAL_LANE_DEPTH.lower.duration);
});

it("routes market flocks over the rooftops, plaza and southern tree line", () => {
  expect(MARKET_BIRD_ROUTES.upper.from.y).toBeLessThan(120);
  expect(MARKET_BIRD_ROUTES.middle.to.y).toBeGreaterThan(500);
  expect(MARKET_BIRD_ROUTES.lower.from.y).toBeGreaterThan(700);
  expect(MARKET_CLOUD_ROUTES.lower.to.y).toBeLessThan(900);
  expect(MARKET_CLOUD_ROUTES.middle.from.y).toBeLessThan(MARKET_BIRD_ROUTES.middle.from.y);
});

it("places cloudtop routes across the ridge and amber routes above the open field", () => {
  expect(CLOUDTOP_BIRD_ROUTES.lower.to.y).toBeGreaterThan(AMBER_BIRD_ROUTES.lower.to.y);
  expect(CLOUDTOP_CLOUD_ROUTES.lower.to.y).toBeGreaterThan(AMBER_CLOUD_ROUTES.lower.to.y);
  expect(AMBER_CLOUD_ROUTES.lower.to.y).toBeLessThan(500);
});

it.each([
  ["welcome-courtyard", 250, 400],
  ["artisan-market", 250, 400],
  ["lantern-canal-street", 285, 430],
  ["cloudtop-slope", 500, 700],
  ["amber-wilds", 100, 300],
] as const)("uses shared textures and opacity with %s's authored sky height", async (mapId, minY, maxY) => {
  vi.stubGlobal("matchMedia", () => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }));
  vi.spyOn(document, "hidden", "get").mockReturnValue(false);
  const atlas = new Texture({ source: new TextureSource({ width: 2048, height: 512 }) });
  const cloud = new Texture({ source: new TextureSource({ width: 1856, height: 528 }) });
  const { Assets } = await import("pixi.js");
  vi.spyOn(Assets, "load").mockResolvedValueOnce(atlas as never).mockResolvedValueOnce(cloud as never);
  const unload = vi.spyOn(Assets, "unload").mockResolvedValue(undefined);
  const resolved: string[] = [];
  const ticker = new Ticker(); ticker.autoStart = false;
  const runtime = (await createMapAerialRuntime({ mapId, ticker,
    resolveAssetUrl: src => { resolved.push(src); return `/welcome-courtyard/${src}`; },
    isDisposed: () => false, random: () => 0 }))!;
  expect(resolved).toEqual([COURTYARD_BIRD_ATLAS_SRC, COURTYARD_CLOUD_SRC]);
  expect(runtime.bodyLayer.label).toBe(`${mapId}-aerial-bodies`);
  ticker.update(1000); ticker.update(1100);
  expect(runtime.clouds[0].y).toBeGreaterThan(minY);
  expect(runtime.clouds[0].y).toBeLessThan(maxY);
  expect(runtime.clouds[0].alpha).toBeCloseTo(0.24 * AERIAL_LANE_DEPTH.middle.alpha);
  expect(runtime.cloudShadows[0].alpha).toBeCloseTo(0.12 * AERIAL_LANE_DEPTH.middle.shadowAlpha);
  runtime.destroy(); ticker.destroy();
  await vi.waitFor(() => expect(unload).toHaveBeenCalledTimes(2));
});

it("bounds the randomized distant flock and cloud-group presets", () => {
  for (const random of [() => 0, () => 0.5, () => 0.999]) {
    const birds = createBirdEvent("upper", random);
    expect(birds.count).toBeGreaterThanOrEqual(2);
    expect(birds.count).toBeLessThanOrEqual(4);
    expect(birds.birds.every(item => item.scale >= 0.086 && item.scale <= 0.13)).toBe(true);
    const clouds = createCloudEvent("lower", random);
    expect(clouds.count).toBeGreaterThanOrEqual(1);
    expect(clouds.count).toBeLessThanOrEqual(3);
    expect(clouds.clouds.every(item => item.width >= 320 && item.width <= 520)).toBe(true);
    expect(clouds.clouds.every(item => item.shadowAlpha < item.alpha)).toBe(true);
  }
});

it("enlarges cliff clouds while preserving shared opacity and adjusting travel timing", () => {
  for (const random of [() => 0, () => 0.5, () => 0.999]) {
    for (const lane of AERIAL_LANES) {
      const original = createCloudEvent(lane, random);
      const cliff = createCloudtopCloudEvent(lane, random);
      expect(cliff.clouds[0].width / original.clouds[0].width).toBeCloseTo(1.75);
      expect(cliff.duration).toBeCloseTo(lane === "upper" ? original.duration / 0.7
        : original.duration * 2 / AERIAL_LANE_DEPTH[lane].duration);
      expect(Math.abs(cliff.clouds[0].drift)).toBeLessThanOrEqual(2.16);
      const route = CLOUDTOP_CLOUD_ROUTES[lane];
      expect(route.to.x).toBeGreaterThan(route.from.x);
      expect(route.to.y).toBe(route.from.y);
      expect(route.arc).toBe(0);
      expect(aerialCycleState(cliff.duration * 0.07, cliff.duration, cliff.duration + cliff.gap, cliff.fadeFraction).fade).toBeCloseTo(0.5);
      expect(cliff.clouds[0].alpha).toBe(original.clouds[0].alpha);
      expect(cliff.clouds[0].shadowAlpha).toBe(original.clouds[0].shadowAlpha);
      expect(cliff.gap).toBeLessThan(original.gap);
    }
  }
});

it("staggers independent clouds, covers central and lower terrain and pauses all passes together", async () => {
  let reduced = false, change = () => {};
  vi.stubGlobal("matchMedia", () => ({ get matches() { return reduced; },
    addEventListener: (_: string, fn: () => void) => { change = fn; }, removeEventListener: vi.fn() }));
  const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(false);
  const atlas = new Texture({ source: new TextureSource({ width: 2048, height: 512 }) });
  const cloud = new Texture({ source: new TextureSource({ width: 1856, height: 528 }) });
  const { Assets } = await import("pixi.js");
  vi.spyOn(Assets, "load").mockResolvedValueOnce(atlas as never).mockResolvedValueOnce(cloud as never);
  vi.spyOn(Assets, "unload").mockResolvedValue(undefined);
  const ticker = new Ticker(); ticker.autoStart = false;
  const runtime = (await createMapAerialRuntime({ mapId: "cloudtop-slope", ticker,
    resolveAssetUrl: src => src, isDisposed: () => false, random: () => 0.5 }))!;
  try {
    expect(runtime.clouds.filter(sprite => sprite.visible)).toHaveLength(3);
    const patterns = new Set<string>();
    const coveredHeights = new Set<number>();
    ticker.update(1000);
    for (let time = 1100; time <= 121000; time += 100) {
      ticker.update(time);
      patterns.add(runtime.clouds.map(sprite => Number(sprite.visible)).join(""));
      for (const sprite of runtime.clouds.filter(sprite => sprite.visible)) {
        if (sprite.x > 700 && sprite.x < 1450 && sprite.alpha > 0.1) {
          coveredHeights.add(Math.round(sprite.y / 100) * 100);
        }
      }
    }
    expect(coveredHeights.has(500)).toBe(true);
    expect(coveredHeights.has(900)).toBe(true);
    expect(patterns.has("111")).toBe(true);
    expect(patterns.has("101") || patterns.has("011")).toBe(true);
    const positions = runtime.clouds.map(sprite => ({ x: sprite.x, y: sprite.y }));
    hidden.mockReturnValue(true); document.dispatchEvent(new Event("visibilitychange"));
    ticker.update(121100);
    expect(ticker.count).toBe(0);
    expect(runtime.clouds.map(sprite => ({ x: sprite.x, y: sprite.y }))).toEqual(positions);
    hidden.mockReturnValue(false); document.dispatchEvent(new Event("visibilitychange"));
    expect(ticker.count).toBe(1);
    reduced = true; change();
    expect(ticker.count).toBe(0);
    expect(runtime.bodyLayer.visible).toBe(false);
  } finally { runtime.destroy(); ticker.destroy(); }
});

it.each(["welcome-courtyard", "artisan-market", "lantern-canal-street", "amber-wilds", "cloudtop-slope"] as const)(
  "%s starts with visible clouds and keeps visible gaps short over five minutes", async mapId => {
    vi.stubGlobal("matchMedia", () => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }));
    vi.spyOn(document, "hidden", "get").mockReturnValue(false);
    const { Assets } = await import("pixi.js");
    vi.spyOn(Assets, "unload").mockResolvedValue(undefined);
    const load = vi.spyOn(Assets, "load");
    for (const initialSeed of [17, 29, 103]) {
      let seed = initialSeed;
      const random = () => { seed = (seed * 1664525 + 1013904223) >>> 0; return seed / 4294967296; };
      load.mockResolvedValueOnce(new Texture({ source: new TextureSource({ width: 2048, height: 512 }) }) as never)
        .mockResolvedValueOnce(new Texture({ source: new TextureSource({ width: 1856, height: 528 }) }) as never);
      const ticker = new Ticker(); ticker.autoStart = false;
      const runtime = (await createMapAerialRuntime({ mapId, ticker, resolveAssetUrl: src => src,
        isDisposed: () => false, random }))!;
      // A visible flag alone does not count: require opacity and at least 60px of the cloud onscreen.
      const visibleCount = () => runtime.clouds.filter(sprite => sprite.visible && sprite.alpha >= 0.06
        && Math.min(2048, sprite.x + Math.abs(sprite.width) / 2)
          - Math.max(0, sprite.x - Math.abs(sprite.width) / 2) >= 60
        && sprite.y + sprite.height / 2 > 0 && sprite.y - sprite.height / 2 < 1152).length;
      try {
        expect(visibleCount()).toBeGreaterThan(0);
        let gap = 0, longestGap = 0, peak = 0;
        ticker.update(1000);
        for (let time = 1100; time <= 301000; time += 100) {
          ticker.update(time);
          const count = visibleCount();
          peak = Math.max(peak, count);
          gap = count ? 0 : gap + 0.1;
          longestGap = Math.max(longestGap, gap);
        }
        expect(longestGap, `seed ${initialSeed}`).toBeLessThan(18);
        expect(peak).toBeLessThanOrEqual(mapId === "cloudtop-slope" ? 3 : 2);
      } finally { runtime.destroy(); ticker.destroy(); }
      await vi.waitFor(() => expect(load).toHaveBeenCalledTimes(2));
      load.mockClear();
    }
  });

it("pairs visible bodies with projected shadows and pauses for reduced motion", async () => {
  let reduced = false, change = () => {};
  const remove = vi.fn();
  vi.stubGlobal("matchMedia", () => ({ get matches() { return reduced; },
    addEventListener: (_: string, fn: () => void) => { change = fn; }, removeEventListener: remove }));
  vi.spyOn(document, "hidden", "get").mockReturnValue(false);
  const birdAtlas = new Texture({ source: new TextureSource({ width: 2048, height: 512 }) });
  const cloudTexture = new Texture({ source: new TextureSource({ width: 1856, height: 528 }) });
  const load = vi.spyOn((await import("pixi.js")).Assets, "load")
    .mockResolvedValueOnce(birdAtlas as never).mockResolvedValueOnce(cloudTexture as never);
  const unload = vi.spyOn((await import("pixi.js")).Assets, "unload").mockResolvedValue(undefined);
  const ticker = new Ticker(); ticker.autoStart = false;
  const runtime = await createMapAerialRuntime({ mapId: "welcome-courtyard", ticker, resolveAssetUrl: src => `/map/${src}`,
    isDisposed: () => false, random: () => 0 });
  expect(runtime).not.toBeNull();
  expect(runtime!.objects.map(object => object.zIndex)).toEqual([AERIAL_SHADOW_Z_INDEX, AERIAL_BODY_Z_INDEX]);
  expect(runtime!.birds).toHaveLength(MAX_BIRD_COUNT);
  expect(runtime!.birdShadows).toHaveLength(MAX_BIRD_COUNT);
  expect(runtime!.birds.filter(sprite => sprite.visible)).toHaveLength(2);
  expect(runtime!.clouds).toHaveLength(MAX_CLOUD_COUNT);
  expect(runtime!.cloudShadows).toHaveLength(MAX_CLOUD_COUNT);
  ticker.update(1000); ticker.update(1100);
  expect(runtime!.clouds[0].alpha).toBeGreaterThan(0);
  expect(runtime!.cloudShadows[0].alpha).toBeLessThan(runtime!.clouds[0].alpha);
  expect(Math.abs(runtime!.clouds[0].width)).toBe(320);
  expect(ticker.count).toBe(1);
  reduced = true; change();
  expect(ticker.count).toBe(0);
  expect(runtime!.bodyLayer.visible).toBe(false);
  reduced = false; change();
  expect(ticker.count).toBe(1);
  runtime!.destroy();
  expect(ticker.count).toBe(0);
  expect(remove).toHaveBeenCalled();
  expect(load).toHaveBeenCalledTimes(2);
  await vi.waitFor(() => expect(unload).toHaveBeenCalledTimes(2));
  ticker.destroy();
});

it("uses the market routes while sharing the courtyard aerial textures", async () => {
  vi.stubGlobal("matchMedia", () => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }));
  vi.spyOn(document, "hidden", "get").mockReturnValue(false);
  const atlas = new Texture({ source: new TextureSource({ width: 2048, height: 512 }) });
  const cloud = new Texture({ source: new TextureSource({ width: 1856, height: 528 }) });
  const { Assets } = await import("pixi.js");
  vi.spyOn(Assets, "load").mockResolvedValueOnce(atlas as never).mockResolvedValueOnce(cloud as never);
  const unload = vi.spyOn(Assets, "unload").mockResolvedValue(undefined);
  const resolved: string[] = [];
  const ticker = new Ticker(); ticker.autoStart = false;
  const runtime = await createMapAerialRuntime({ mapId: "artisan-market", ticker,
    resolveAssetUrl: src => {
      const url = `/piko/world/maps/welcome-courtyard/${src}`;
      resolved.push(url);
      return url;
    }, isDisposed: () => false, random: () => 0 });
  expect(resolved).toEqual([COURTYARD_BIRD_ATLAS_SRC, COURTYARD_CLOUD_SRC]
    .map(src => `/piko/world/maps/welcome-courtyard/${src}`));
  expect(runtime!.bodyLayer.label).toBe("artisan-market-aerial-bodies");
  ticker.update(1000); ticker.update(1100);
  expect(runtime!.bodyLayer.children[runtime!.bodyLayer.children.length - 1].y).toBeGreaterThan(350);
  expect(runtime!.clouds[0].y).toBeGreaterThan(255);
  runtime!.destroy();
  expect(ticker.count).toBe(0);
  await vi.waitFor(() => expect(unload).toHaveBeenCalledTimes(2));
  ticker.destroy();
});

it("releases both aerial assets when the bird atlas is malformed", async () => {
  const { Assets } = await import("pixi.js");
  const malformed = new Texture({ source: new TextureSource({ width: 100, height: 100 }) });
  const cloud = new Texture({ source: new TextureSource({ width: 1856, height: 528 }) });
  vi.spyOn(Assets, "load").mockResolvedValueOnce(malformed as never).mockResolvedValueOnce(cloud as never);
  const unload = vi.spyOn(Assets, "unload").mockResolvedValue(undefined);
  const ticker = new Ticker();
  await expect(createMapAerialRuntime({ mapId: "welcome-courtyard", ticker, resolveAssetUrl: src => src,
    isDisposed: () => false })).rejects.toThrow("four square horizontal frames");
  await vi.waitFor(() => expect(unload).toHaveBeenCalledTimes(2));
  expect(ticker.count).toBe(0);
  ticker.destroy(); malformed.destroy(true); cloud.destroy(true);
});

it("releases partial aerial loads and treats a cancelled map load as cancellation", async () => {
  const { Assets } = await import("pixi.js");
  const cloud = new Texture({ source: new TextureSource({ width: 1856, height: 528 }) });
  const load = vi.spyOn(Assets, "load");
  const unload = vi.spyOn(Assets, "unload").mockResolvedValue(undefined);
  const ticker = new Ticker();
  for (const disposed of [false, true]) {
    load.mockRejectedValueOnce(new Error("missing birds")).mockResolvedValueOnce(cloud as never);
    const result = createMapAerialRuntime({ mapId: "welcome-courtyard", ticker, resolveAssetUrl: src => src, isDisposed: () => disposed });
    if (disposed) expect(await result).toBeNull();
    else await expect(result).rejects.toThrow("missing birds");
  }
  await vi.waitFor(() => expect(unload).toHaveBeenCalledTimes(2));
  expect(ticker.count).toBe(0);
  ticker.destroy(); cloud.destroy(true);
});
