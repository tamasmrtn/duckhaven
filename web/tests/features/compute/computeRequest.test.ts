import { describe, expect, it } from "vitest";
import { ApiError } from "@/api/client";
import { isComputeRequired } from "@/features/compute/computeRequest";

describe("isComputeRequired", () => {
  it("is true when nothing runs and the action may not start compute", () => {
    expect(
      isComputeRequired(new ApiError(503, "x", "no_compute_available")),
    ).toBe(true);
  });

  it("is true when the workspace default is stopped or starting", () => {
    for (const reason of ["stopped", "starting"]) {
      expect(
        isComputeRequired(
          new ApiError(503, "x", "default_compute_unavailable", { reason }),
        ),
      ).toBe(true);
    }
  });

  it("is false for a default that starting cannot fix", () => {
    for (const reason of ["incompatible", "runtime_retired", "stopping"]) {
      expect(
        isComputeRequired(
          new ApiError(422, "x", "default_compute_unavailable", { reason }),
        ),
      ).toBe(false);
    }
  });

  it("is false for any other error", () => {
    expect(isComputeRequired(new ApiError(503, "x", "unavailable"))).toBe(
      false,
    );
    expect(isComputeRequired(new Error("boom"))).toBe(false);
    expect(isComputeRequired(null)).toBe(false);
  });
});
