import { act, renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({ catalog: vi.fn(), quote: vi.fn() }));
vi.mock("@/features/canvas/hooks/useFreezoneImageModels", () => ({
  useFreezoneImageModels: mocks.catalog,
}));
vi.mock("@/lib/queries/generation-credit-cost", () => ({
  useGenerationCreditCost: mocks.quote,
}));

import { useDerivedImageCost } from "@/features/canvas/ui/ImageDerivedActions";

describe("Derived image pricing", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.quote.mockReturnValue({ isLoading: false, error: null });
  });

  it.each(["LingShan-G26-Fast", "opaque-image-model-id"])(
    "resolves G26 Fast with catalog ID %s",
    (id) => {
      mocks.catalog.mockReturnValue({ models: [{
        id, catalogId: id, providerId: "newapi", apiModel: "LingShan-G26-Fast",
        derivedOutputFormats: ["gif","svg"],
      }] });
      const { result } = renderHook(() => useDerivedImageCost("svg"));
      expect(result.current.available).toBe(true);
      expect(mocks.quote).toHaveBeenLastCalledWith(
        "feature", "freezone.image_generate",
        expect.objectContaining({ params: expect.objectContaining({
          catalog_id: id, pricing_model: "LingShan-G26-Fast",
          quality: "low", size: "1K", pricing_quantity: 1,
        }) }),
      );
    },
  );

  it("only quotes formats enabled in the current catalog", () => {
    mocks.catalog.mockReturnValue({ models: [{
      apiModel: "LingShan-G26-Fast", providerId: "newapi", derivedOutputFormats: ["gif"],
    }] });
    expect(renderHook(() => useDerivedImageCost("gif")).result.current.available).toBe(true);
    expect(renderHook(() => useDerivedImageCost("svg")).result.current.available).toBe(false);
    expect(mocks.quote).toHaveBeenLastCalledWith("feature", null, expect.any(Object));
  });

  it("defaults to Fast and switches the quote and catalog ID together", () => {
    const pro = {
      id: "pro-id", catalogId: "pro-id", providerId: "newapi", apiModel: "LingShan-G26-Pro",
      derivedOutputFormats: ["gif"],
    };
    const fast = { ...pro, id: "fast-id", catalogId: "fast-id", apiModel: "LingShan-G26-Fast" };
    mocks.catalog.mockReturnValue({ models: [pro, fast] });
    const { result, rerender } = renderHook(() => useDerivedImageCost("gif"));
    expect(result.current.model).toEqual(fast);
    act(() => result.current.picker.onChange(pro.id));
    expect(result.current.model).toEqual(pro);
    expect(mocks.quote).toHaveBeenLastCalledWith(
      "feature", "freezone.image_generate",
      expect.objectContaining({ params: expect.objectContaining({
        catalog_id: "pro-id", image_selection: pro.apiModel, pricing_model: pro.apiModel,
      }) }),
    );
    mocks.catalog.mockReturnValue({ models: [fast] });
    rerender();
    expect(result.current.available).toBe(false);
    expect(mocks.quote).toHaveBeenLastCalledWith("feature", null, expect.any(Object));
  });

  it("allows a Pro-only catalog and honors its per-format settings", () => {
    const pro = {
      catalogId: "pro-id", providerId: "newapi", apiModel: "LingShan-G26-Pro",
      derivedOutputFormats: ["gif"],
    };
    mocks.catalog.mockReturnValue({ models: [pro] });
    expect(renderHook(() => useDerivedImageCost("gif")).result.current.model).toEqual(pro);
    expect(renderHook(() => useDerivedImageCost("svg")).result.current.available).toBe(false);
  });

  it("does not substitute an unrelated image model", () => {
    mocks.catalog.mockReturnValue({ models: [{
      id: "LingShan-G2", apiModel: "LingShan-G2", providerId: "newapi",
    }] });
    const { result } = renderHook(() => useDerivedImageCost("svg"));
    expect(result.current.available).toBe(false);
    expect(mocks.quote).toHaveBeenLastCalledWith("feature", null, expect.any(Object));
  });
});
