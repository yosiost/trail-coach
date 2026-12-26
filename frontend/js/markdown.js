/* Markdown for coach replies: headings, lists, tables, bold, inline code, code
 * blocks, dividers. Nodes are built with textContent only, so a reply can't inject HTML. */

function mdCells(line) {
  return line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map(c => c.trim());
}

const MD_DIVIDER = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/;
const MD_ITEM = /^(\s*)(?:([-*+])|(\d+)[.)])\s+(.*)$/;

// Text -> blocks. Anything not recognised stays a paragraph, as typed.
function parseMarkdown(text) {
  const lines = String(text).replace(/\r/g, "").split("\n");
  const blocks = [];
  let para = null;
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    let m;
    if (/^\s*```/.test(line)) {
      const code = [];
      while (++i < lines.length && !/^\s*```/.test(lines[i])) code.push(lines[i]);
      blocks.push({ type: "code", text: code.join("\n") });
      para = null;
    } else if (line.includes("|") && MD_DIVIDER.test(lines[i + 1] || "") && lines[i + 1].includes("|")) {
      const table = { type: "table", head: mdCells(line), rows: [] };
      for (i += 2; i < lines.length && lines[i].includes("|"); i++) table.rows.push(mdCells(lines[i]));
      i--;
      blocks.push(table);
      para = null;
    } else if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) {  // before lists: "- - -"
      blocks.push({ type: "rule" });
      para = null;
    } else if ((m = line.match(/^#{1,6}\s+(.*)$/))) {
      blocks.push({ type: "heading", text: m[1] });
      para = null;
    } else if ((m = line.match(MD_ITEM))) {
      const ordered = m[3] != null;
      let list = blocks[blocks.length - 1];
      // A nested item of the other kind stays in the list it sits under.
      if (!list || list.type !== "list" || (list.ordered !== ordered && !m[1])) {
        list = { type: "list", ordered, start: ordered ? Number(m[3]) : 1, items: [] };
        blocks.push(list);
      }
      list.items.push({ text: m[4], ordered, depth: m[1].length >= 2 ? 1 : 0 });
      para = null;
    } else if (!line.trim()) {
      para = null;
    } else if (para) {
      para.text += `\n${line}`;
    } else {
      blocks.push(para = { type: "para", text: line });
    }
  }
  return blocks;
}

// A line of text -> [kind, text] pieces: "text", "strong" or "code".
function parseInline(text) {
  return String(text).split(/(\*\*[^\n]+?\*\*|`[^`\n]+`)/).filter(Boolean).map(piece => {
    if (piece.length > 4 && piece.startsWith("**") && piece.endsWith("**")) return ["strong", piece.slice(2, -2)];
    if (piece.length > 2 && piece.startsWith("`") && piece.endsWith("`")) return ["code", piece.slice(1, -1)];
    return ["text", piece];
  });
}

function renderMarkdown(host, text) {
  const el = (tag, parent) => parent.appendChild(document.createElement(tag));
  const inline = (node, value) => parseInline(value).forEach(([kind, piece]) => {
    if (kind === "text") node.append(piece);
    else el(kind, node).textContent = piece;
  });
  const auto = node => { node.dir = "auto"; return node; };
  // Streaming rebuilds the reply on every token: keep sideways scroll positions.
  const scrollers = () => [...host.querySelectorAll(".md-table, pre")];
  const scrolled = scrollers().map(node => node.scrollLeft);
  host.textContent = "";
  parseMarkdown(text).forEach(block => {
    if (block.type === "code") {
      el("pre", host).textContent = block.text;
    } else if (block.type === "rule") {
      el("hr", host);
    } else if (block.type === "heading") {
      inline(auto(el("h4", host)), block.text);
    } else if (block.type === "para") {
      inline(auto(el("p", host)), block.text);
    } else if (block.type === "list") {
      // Direction sits on the list alone: an item with its own dir would leave
      // the list left-to-right and hang Hebrew markers outside the bubble.
      const list = auto(el(block.ordered ? "ol" : "ul", host));
      if (block.ordered) list.start = block.start;
      let last = null, sub = null;
      block.items.forEach(item => {
        if (item.depth && last) {
          sub = sub || el(item.ordered ? "ol" : "ul", last);
          inline(el("li", sub), item.text);
        } else {
          last = el("li", list);
          sub = null;
          inline(last, item.text);
        }
      });
    } else {
      // Direction sits on the scroll box, so a Hebrew table opens at its first column.
      const wrap = auto(el("div", host));
      wrap.className = "md-table";
      const table = el("table", wrap);
      const row = (parent, cells, tag) => {
        const tr = el("tr", parent);
        cells.forEach(c => inline(el(tag, tr), c));
      };
      row(el("thead", table), block.head, "th");
      const body = el("tbody", table);
      block.rows.forEach(cells => row(body, cells, "td"));
    }
  });
  scrollers().forEach((node, i) => { node.scrollLeft = scrolled[i] || 0; });
}
