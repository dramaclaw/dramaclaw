// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { expect, test } from '@playwright/test';

for (const theme of ['light', 'dark']) {
  test(`model parameters cover the prompt and receive clicks in ${theme} mode`, async ({ page }) => {
    await page.goto(`/e2e/model-picker.html?placement=top&parameters&theme=${theme}`);
    const trigger = page.getByRole('button');
    const prompt = page.getByRole('textbox');
    await prompt.fill('Keep my edited prompt');
    await trigger.click();
    const panel = page.getByRole('dialog');
    await expect(panel).toBeVisible();
    await expect(panel).toHaveCSS('opacity', '1');
    expect(await panel.evaluate(el => {
      const ctx = document.createElement('canvas').getContext('2d')!;
      ctx.fillStyle = getComputedStyle(el).backgroundColor;
      ctx.fillRect(0, 0, 1, 1);
      return ctx.getImageData(0, 0, 1, 1).data[3];
    })).toBe(255);
    const box = (await panel.boundingBox())!;
    const editor = (await prompt.boundingBox())!;
    const x = Math.max(box.x, editor.x) + 8, y = Math.max(box.y, editor.y) + 8;
    expect(x).toBeLessThan(Math.min(box.x + box.width, editor.x + editor.width));
    expect(y).toBeLessThan(Math.min(box.y + box.height, editor.y + editor.height));
    expect(await panel.evaluate((el, point) => el.contains(document.elementFromPoint(point.x, point.y)), {x, y})).toBe(true);
    await page.locator('#picker-fixture').evaluate(el => { el.style.transform = 'translate(60px, -20px)'; });
    await expect.poll(async () => Math.round((await panel.boundingBox())!.x - box.x)).toBe(60);
    await panel.getByLabel('Watermark').check();
    await panel.getByLabel('Format').selectOption({label: 'mov'});
    await page.keyboard.press('Escape');
    await expect(panel).toHaveCount(0);
    await expect(trigger).toBeFocused();
    await trigger.click();
    await expect(panel.getByLabel('Watermark')).toBeChecked();
    await expect(panel.getByLabel('Format')).toHaveValue('string:mov');
    await prompt.click({position:{x:380, y:10}});
    await expect(panel).toHaveCount(0);
    await expect(prompt).toHaveText('Keep my edited prompt');
  });
}
