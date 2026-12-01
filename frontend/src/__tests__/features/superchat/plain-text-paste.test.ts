// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { describe, expect, it } from "vitest";

import { clipboardPlainText } from "@/features/superchat/plainTextPaste";

const clipboard = (data: Record<string, string>) => ({ getData: (type: string) => data[type] ?? "" });
const fromHtml = (html: string) => clipboardPlainText(clipboard({ "text/html": html }));

// 撤销栈相关的行为只有真实浏览器能测，见 e2e/plain-text-paste.e2e.ts；这里覆盖纯转换逻辑。
describe("clipboardPlainText", () => {
  it("prefers text/plain and normalizes CRLF", () => {
    expect(clipboardPlainText(clipboard({ "text/plain": "A\r\nB\rC", "text/html": "<b>x</b>" }))).toBe("A\nB\nC");
  });

  it("returns empty for a clipboard without text (e.g. image only)", () => {
    expect(clipboardPlainText(clipboard({}))).toBe("");
  });

  it.each([
    ["block elements become single line breaks", '<p style="color:#000">第一行</p><p>第二<b>行</b></p>', "第一行\n第二行"],
    ["adjacent table cells keep a tab", "<table>\n <tr>\n  <td>12</td>\n  <td>34</td>\n </tr>\n <tr><th>a</th><th>b</th></tr>\n</table>", "12\t34\na\tb"],
    ["an explicit trailing <br> is kept", "A<br>", "A\n"],
    ["empty paragraphs are kept as blank lines", "<p>A</p><p></p><p>B</p>", "A\n\nB"],
    ["whitespace collapses outside <pre>", "<div>\n  Hello\n  world\n</div><pre>x  y\n z</pre>", "Hello world\nx  y\n z"],
    ["inline spacing between elements survives", "<b>a</b> <i>b</i>", "a b"],
    ["script and style content is dropped", "<style>p{}</style>A<script>alert(1)</script>", "A"],
  ])("HTML only: %s", (_name, html, expected) => {
    expect(fromHtml(html)).toBe(expected);
  });
});
