// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { expect, test, type Page } from '@playwright/test';

// 撤销栈只有真实浏览器有，jsdom 测不到，所以放在 e2e（#1016 / PR #1019 review）。

async function setDraftAndSelectAll(page: Page, draft: string) {
  await page.evaluate((text) => {
    const editor = document.getElementById('editor')!;
    editor.textContent = text;
    editor.focus();
    const range = document.createRange();
    range.selectNodeContents(editor);
    const selection = window.getSelection()!;
    selection.removeAllRanges();
    selection.addRange(range);
  }, draft);
}

async function paste(page: Page, data: Record<string, string>) {
  await page.evaluate((entries) => {
    const clipboardData = new DataTransfer();
    for (const [type, value] of Object.entries(entries)) clipboardData.setData(type, value);
    document.getElementById('editor')!.dispatchEvent(
      new ClipboardEvent('paste', { clipboardData, bubbles: true, cancelable: true }),
    );
  }, data);
}

const editorHtml = (page: Page) => page.locator('#editor').evaluate((el) => el.innerHTML);

test.beforeEach(async ({ page }) => {
  await page.goto('/e2e/plain-text-paste.html');
  await page.waitForFunction(() => (window as unknown as { fixtureReady?: boolean }).fixtureReady);
});

test('replacing a selected draft by paste can be undone', async ({ page }) => {
  await setDraftAndSelectAll(page, 'original draft');
  await paste(page, { 'text/plain': 'replacement', 'text/html': '<b style="color:#000">replacement</b>' });
  expect(await editorHtml(page)).toBe('replacement');

  await page.keyboard.press('ControlOrMeta+z');
  expect(await editorHtml(page)).toBe('original draft');
});

test('pasted line breaks stay as text, including a trailing one', async ({ page }) => {
  await setDraftAndSelectAll(page, '');
  await paste(page, { 'text/plain': 'A\r\nB\n' });
  expect(await editorHtml(page)).toBe('A\nB\n');
});

test('an HTML-only clipboard is pasted as plain text', async ({ page }) => {
  await setDraftAndSelectAll(page, '');
  await paste(page, { 'text/html': '<p style="color:#000;background:#fff">第一行</p><p>第二<b>行</b></p>' });
  expect(await editorHtml(page)).toBe('第一行\n第二行');
});

const htmlOnlyCases: Array<[string, string, string]> = [
  ['table cells stay separated by tabs', '<table>\n  <tr>\n    <td>12</td>\n    <td>34</td>\n  </tr>\n  <tr><th>a</th><th>b</th></tr>\n</table>', '12\t34\na\tb'],
  ['an explicit trailing <br> is kept', 'A<br>', 'A\n'],
  ['empty paragraphs are kept as blank lines', '<p>A</p><p></p><p>B</p>', 'A\n\nB'],
  ['source whitespace collapses outside <pre>', '<div>\n  Hello\n  world\n</div><pre>x  y\n z</pre>', 'Hello world\nx  y\n z'],
];
for (const [name, html, expected] of htmlOnlyCases) {
  test(`HTML-only clipboard: ${name}`, async ({ page }) => {
    await setDraftAndSelectAll(page, '');
    await paste(page, { 'text/html': html });
    expect(await editorHtml(page)).toBe(expected);
  });
}
