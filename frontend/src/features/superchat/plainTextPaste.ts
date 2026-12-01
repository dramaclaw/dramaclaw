// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab

// Agent 输入框（contentEditable）的纯文本粘贴（#1016）：来源网页/文档的字体、颜色、
// 背景色不能跟进来，深色主题下会看不清，后续输入还会继承那段样式。

const HTML_BLOCK_TAGS = new Set([
  "ADDRESS", "ARTICLE", "ASIDE", "BLOCKQUOTE", "DD", "DIV", "DL", "DT", "FIGCAPTION", "FIGURE",
  "FOOTER", "H1", "H2", "H3", "H4", "H5", "H6", "HEADER", "HR", "LI", "OL", "P", "PRE",
  "SECTION", "TABLE", "TR", "UL",
]);

/** 只带 text/html 的剪贴板：取出文字，块级元素和 <br> 落成换行。 */
function htmlToPlainText(html: string): string {
  const body = new DOMParser().parseFromString(html, "text/html").body;
  let out = "";
  const walk = (node: Node): void => {
    if (node.nodeType === Node.TEXT_NODE) {
      out += node.textContent ?? "";
      return;
    }
    if (!(node instanceof Element)) return;
    if (node.tagName === "SCRIPT" || node.tagName === "STYLE") return;
    if (node.tagName === "BR") {
      out += "\n";
      return;
    }
    const block = HTML_BLOCK_TAGS.has(node.tagName);
    if (block && out && !out.endsWith("\n")) out += "\n";
    node.childNodes.forEach(walk);
    if (block && out && !out.endsWith("\n")) out += "\n";
  };
  body.childNodes.forEach(walk);
  return out.replace(/\n$/u, "");
}

/** 剪贴板里的纯文本；没有 text/plain 时从 text/html 提取。都没有（如只有图片）返回空串。 */
export function clipboardPlainText(data: Pick<DataTransfer, "getData">): string {
  const text = data.getData("text/plain") || htmlToPlainText(data.getData("text/html") || "");
  return text.replace(/\r\n?/gu, "\n");
}

function escapeHtml(text: string): string {
  return text.replace(/&/gu, "&amp;").replace(/</gu, "&lt;").replace(/>/gu, "&gt;");
}

/**
 * 在编辑器当前选区处插入纯文本（替换选中内容），光标落到插入文本之后。
 *
 * 优先走 execCommand：这样编辑会进浏览器的撤销栈，Cmd/Ctrl+Z 能恢复被替换的原文。
 * 用 insertHTML 插转义后的文本而不是 insertText——后者会把换行拆成 <div> 段落，
 * 而 white-space: pre-wrap 的编辑器里 insertHTML 会保留文本自带的 "\n"。
 * 浏览器不支持时退回直接改 DOM（这条路不进撤销栈）。
 */
export function insertPlainTextAtSelection(editor: HTMLElement, text: string): void {
  const selection = window.getSelection();
  const inEditor = Boolean(
    selection && selection.rangeCount > 0
      && editor.contains(selection.getRangeAt(0).commonAncestorContainer),
  );
  if (inEditor && typeof document.execCommand === "function"
    && document.execCommand("insertHTML", false, escapeHtml(text))) {
    return;
  }
  let range: Range;
  if (inEditor) {
    range = selection!.getRangeAt(0);
    range.deleteContents();
  } else {
    range = document.createRange();
    range.selectNodeContents(editor);
    range.collapse(false);
  }
  const node = document.createTextNode(text);
  range.insertNode(node);
  range.setStartAfter(node);
  range.collapse(true);
  selection?.removeAllRanges();
  selection?.addRange(range);
}
