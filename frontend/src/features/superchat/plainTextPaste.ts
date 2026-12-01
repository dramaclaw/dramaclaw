// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab

// Agent 输入框（contentEditable）的纯文本粘贴（#1016）：来源网页/文档的字体、颜色、
// 背景色不能跟进来，深色主题下会看不清，后续输入还会继承那段样式。

const HTML_BLOCK_TAGS = new Set([
  "ADDRESS", "ARTICLE", "ASIDE", "BLOCKQUOTE", "CAPTION", "DD", "DIV", "DL", "DT", "FIGCAPTION",
  "FIGURE", "FOOTER", "H1", "H2", "H3", "H4", "H5", "H6", "HEADER", "HR", "LI", "OL", "P", "PRE",
  "SECTION", "TABLE", "TR", "UL",
]);
const HTML_SKIPPED_TAGS = new Set(["SCRIPT", "STYLE", "TEMPLATE", "NOSCRIPT"]);
// 这些容器里只含空白的文本节点只是源码排版（缩进/换行），不是内容。
const HTML_LAYOUT_CONTAINERS = new Set(["TABLE", "TBODY", "THEAD", "TFOOT", "TR", "UL", "OL", "DL"]);

/**
 * 只带 text/html 的剪贴板：取出文字。
 * - <br> 是显式换行，原样保留（含末尾的）；
 * - 块元素前后各落一个换行（相邻块不叠加），空段落保留为空行，末尾块补出的那个换行去掉；
 * - 同一行相邻的表格单元格用制表符分隔，避免「12」「34」拼成「1234」；
 * - 非 <pre> 内的空白按 HTML 规则折叠。
 */
function htmlToPlainText(html: string): string {
  const body = new DOMParser().parseFromString(html, "text/html").body;
  let out = "";
  let atLineStart = true;
  let softTrailingBreak = false;
  // 折叠后的结尾空格先挂起：后面还有文字才落下，遇到换行/单元格分隔就丢掉。
  let pendingSpace = false;

  const breakLine = (soft: boolean) => {
    pendingSpace = false;
    out += "\n";
    atLineStart = true;
    softTrailingBreak = soft;
  };
  const emit = (text: string) => {
    if (!text) return;
    if (pendingSpace && !atLineStart) out += " ";
    pendingSpace = false;
    out += text;
    atLineStart = false;
    softTrailingBreak = false;
  };

  const walk = (node: Node, inPre: boolean): void => {
    if (node.nodeType === Node.TEXT_NODE) {
      const raw = node.textContent ?? "";
      if (inPre) {
        emit(raw);
        return;
      }
      const parentTag = node.parentElement?.tagName ?? "";
      if (!raw.trim() && HTML_LAYOUT_CONTAINERS.has(parentTag)) return;
      const collapsed = raw.replace(/[ \t\n\r\f]+/gu, " ");
      const leading = collapsed.startsWith(" ");
      const trimmed = collapsed.trim();
      if (leading && !atLineStart) pendingSpace = true;
      emit(trimmed);
      if (collapsed.endsWith(" ")) pendingSpace = !atLineStart;
      return;
    }
    if (!(node instanceof Element) || HTML_SKIPPED_TAGS.has(node.tagName)) return;
    const tag = node.tagName;
    if (tag === "BR") {
      breakLine(false);
      return;
    }
    if ((tag === "TD" || tag === "TH") && node.previousElementSibling) {
      pendingSpace = false;
      emit("\t");
    }
    const block = HTML_BLOCK_TAGS.has(tag);
    if (block && !atLineStart) breakLine(true);
    const before = out.length;
    const childInPre = inPre || tag === "PRE";
    node.childNodes.forEach((child) => walk(child, childInPre));
    if (!block) return;
    // 空段落（如 <p></p>、<p><br></p> 外的空块）也占一行。
    if (!atLineStart || out.length === before) breakLine(true);
  };

  body.childNodes.forEach((child) => walk(child, false));
  return softTrailingBreak ? out.slice(0, -1) : out;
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
