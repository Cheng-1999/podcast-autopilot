// @vitest-environment jsdom
import React, { act } from "react";
import { createRoot } from "react-dom/client";
import { expect, it, vi } from "vitest";
import { RunControls } from "../src/components/RunControls";

vi.mock("../src/i18n", () => ({ useLocale: () => ({ locale: "en", t: (key: string) => key }) }));
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

it("blocks unverified profiles but preserves cancellation and enables real profiles", () => {
  const container = document.createElement("div"), root = createRoot(container);
  const onRun = vi.fn(), onCancel = vi.fn();
  const render = (profiles: string[], profile: string, profilesUnavailable: boolean, isRunning: boolean) => act(() => root.render(React.createElement(RunControls, {
    profiles, profile, profilesUnavailable, isRunning, model: "small", onRun, onCancel, onProfileChange: vi.fn(), onModelChange: vi.fn(),
  })));
  const button = (key: string) => Array.from(container.querySelectorAll("button")).find(node => node.textContent?.includes(key))!;
  try {
    render([], "default", true, false);
    expect(button("controls.run").disabled).toBe(true);
    act(() => button("controls.run").click());
    expect(onRun).not.toHaveBeenCalled();
    render([], "default", true, true);
    expect(button("controls.cancel").disabled).toBe(false);
    act(() => button("controls.cancel").click());
    expect(onCancel).toHaveBeenCalledOnce();
    render(["interview"], "interview", false, false);
    expect(button("controls.run").disabled).toBe(false);
    act(() => button("controls.run").click());
    expect(onRun).toHaveBeenCalledWith(expect.objectContaining({ profile: "interview" }));
  } finally { act(() => root.unmount()); }
});
