// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { render, screen } from "@testing-library/react";
import i18next from "i18next";
import { I18nextProvider } from "react-i18next";
import { expect, it, vi } from "vitest";
import translation from "../../../public/locales/en/translation.json";
import { TaskRow } from "@/routes/_app/projects.$project/tasks";

it("shows the translated task type in the project task row", async () => {
  const i18n = i18next.createInstance();
  await i18n.init({ lng: "en", resources: { en: { translation } } });
  const task = {
    task_type: "sketch_grid_generation",
    username: "user",
    project: "demo",
    episode: 0,
    status: "completed" as const,
    progress: 1,
  };

  render(
    <I18nextProvider i18n={i18n}>
      <TaskRow task={task} onCancel={vi.fn()} onDelete={vi.fn()} cancelling={false} deleting={false} />
    </I18nextProvider>,
  );

  expect(screen.queryByText(task.task_type)).not.toBeInTheDocument();
  expect(screen.getByText(translation.tasks.types.sketch_grid_generation)).toBeInTheDocument();
});
