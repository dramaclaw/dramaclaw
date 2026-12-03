// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { useCreateStyle } from "@/lib/queries/styles";

const json = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api", () => ({ api: { post: () => ({ json }) } }));

function renderCreateStyle() {
  const client = new QueryClient();
  const invalidate = vi.spyOn(client, "invalidateQueries");
  const { result } = renderHook(() => useCreateStyle(), {
    wrapper: ({ children }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>,
  });
  return { mutateAsync: result.current.mutateAsync, invalidate };
}

describe("useCreateStyle", () => {
  it("rejects a refusal without invalidating styles", async () => {
    const error = "Cannot override preset style 'anime'";
    json.mockResolvedValueOnce({ ok: false, error });
    const { mutateAsync, invalidate } = renderCreateStyle();

    await expect(mutateAsync({ id: "anime", name: "Anime", project: "demo", config: {} }))
      .rejects.toThrow(error);
    expect(invalidate).not.toHaveBeenCalled();
  });

  it("resolves a successful save and invalidates styles", async () => {
    const response = { ok: true, data: { id: "custom" } };
    json.mockResolvedValueOnce(response);
    const { mutateAsync, invalidate } = renderCreateStyle();

    await expect(mutateAsync({ id: "custom", name: "Custom", project: "demo", config: {} }))
      .resolves.toEqual(response);
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["styles"] });
  });
});
