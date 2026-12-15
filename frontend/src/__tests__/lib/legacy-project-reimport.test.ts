import { expect, it, vi } from "vitest";
import { jsonWithBackendError, LEGACY_PROJECT_REIMPORT_EVENT } from "@/lib/api-errors";

it("opens the reimport prompt only for a retired project response", async () => {
  const prompt = vi.fn();
  window.addEventListener(LEGACY_PROJECT_REIMPORT_EVENT, prompt);
  try {
    for (const body of [
      { ok: true },
      { ok: false, code: "NOVEL_IMPORT_REQUIRED" },
      { ok: false, code: "LEGACY_PROJECT_REIMPORT_REQUIRED" },
    ]) {
      const result = await jsonWithBackendError(Promise.resolve(Response.json(body)));
      expect(result).toEqual(body);
      expect(prompt).toHaveBeenCalledTimes(body.code === "LEGACY_PROJECT_REIMPORT_REQUIRED" ? 1 : 0);
    }
  } finally {
    window.removeEventListener(LEGACY_PROJECT_REIMPORT_EVENT, prompt);
  }
});
