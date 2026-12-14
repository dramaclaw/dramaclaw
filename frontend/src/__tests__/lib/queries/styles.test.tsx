// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook } from "@testing-library/react";
import ky from "ky";
import { describe, expect, it, vi } from "vitest";
import { useCreateStyle } from "@/lib/queries/styles";

const fetchMock = vi.hoisted(() => vi.fn<typeof fetch>());
vi.mock("@/lib/api", () => ({
  api: ky.create({ baseUrl: "http://localhost/", fetch: fetchMock }),
}));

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
    fetchMock.mockResolvedValueOnce(Response.json({ ok: false, error }));
    const { mutateAsync, invalidate } = renderCreateStyle();

    await expect(mutateAsync({ id: "anime", name: "Anime", project: "demo", config: {} }))
      .rejects.toThrow(error);
    expect(invalidate).not.toHaveBeenCalled();
  });

  it("rejects with the backend detail without invalidating styles", async () => {
    const detail = "Invalid preview_path";
    fetchMock.mockResolvedValueOnce(Response.json({ detail }, { status: 400, statusText: "Bad Request" }));
    const { mutateAsync, invalidate } = renderCreateStyle();

    await expect(mutateAsync({ id: "custom", name: "Custom", project: "demo", config: {} }))
      .rejects.toMatchObject({ message: detail });
    expect(invalidate).not.toHaveBeenCalled();
  });

  it("rejects a non-JSON error with only the HTTP status text", async () => {
    fetchMock.mockResolvedValueOnce(new Response("upstream failure", { status: 502, statusText: "Bad Gateway" }));
    const { mutateAsync } = renderCreateStyle();

    await expect(mutateAsync({ id: "custom", name: "Custom", project: "demo", config: {} }))
      .rejects.toMatchObject({ message: "Bad Gateway" });
  });

  it.each([
    ["200 {}", Response.json({})],
    ["204 No Content", new Response(null, { status: 204 })],
  ] as const)("rejects %s with an empty message without invalidating styles", async (_, response) => {
    fetchMock.mockResolvedValueOnce(response);
    const { mutateAsync, invalidate } = renderCreateStyle();

    await expect(mutateAsync({ id: "custom", name: "Custom", project: "demo", config: {} }))
      .rejects.toMatchObject({ name: "Error", message: "" });
    expect(invalidate).not.toHaveBeenCalled();
  });

  it("resolves a successful save and invalidates styles", async () => {
    const response = { ok: true, data: { id: "custom" } };
    fetchMock.mockResolvedValueOnce(Response.json(response));
    const { mutateAsync, invalidate } = renderCreateStyle();

    await expect(mutateAsync({ id: "custom", name: "Custom", project: "demo", config: {} }))
      .resolves.toEqual(response);
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["styles"] });
  });
});
