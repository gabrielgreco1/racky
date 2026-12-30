// O Markdown pequeno do ChatDoc (06-servico.md): parágrafo, título, lista, código, negrito, itálico, tabela e link `https` que mostra o endereço. O resto fica
// como foi escrito. Devolve nós de `h`: aqui não existe caminho para HTML. Quem escreve é um agente, que pode ter lido uma página de má-fé: o tempo é
// proporcional ao texto, por isso as procuras são por `indexOf` e a profundidade tem fim.

import {h} from "./view.js";

const DEEP = 5;
const ITEM = /^( *)([-*+]|\d{1,9}[.)])( +)(?=\S)/;
const FENCE = /^ *(```+|~~~+)([^`]*)$/;
const RULER = /^ *\|? *:?-+:? *(\| *:?-+:? *)*\|? *$/;

/** Um texto em blocos, para `part(Markdown, text)`. */
export const Markdown = (text) => h("div.prose", null, blocks(text.replace(/\t/g, "    ").split("\n"), 0));

function blocks(lines, deep) {
  const made = [];
  for (let i = 0; i < lines.length;) {
    const line = lines[i], fence = FENCE.exec(line), title = /^ {0,3}(#{1,6}) +(.*)$/.exec(line);
    if (!line.trim()) i++;
    else if (fence) {
      const from = ++i, end = fence[1];
      while (i < lines.length && !(lines[i].trim().startsWith(end) && !lines[i].trim().slice(end.length).replaceAll(end[0], ""))) i++;
      made.push(Code(lines.slice(from, i++).join("\n")));
    } else if (title) {
      made.push(h(title[1].length < 3 ? "h3" : "h4", null, inline(title[2])));
      i++;
    } else if (line.includes("|") && lines[i + 1]?.includes("-") && RULER.test(lines[i + 1])) {
      const from = i;
      for (i += 2; i < lines.length && lines[i].includes("|"); i++);
      made.push(Grid(lines.slice(from, i)));
    } else if (deep < DEEP && ITEM.test(line)) {
      const from = i, indent = ITEM.exec(line)[1].length;
      // A lista segue enquanto vier outro item, uma linha mais para dentro, ou uma vazia seguida de um dos dois.
      const goes = (one) => one != null && (one.search(/\S/) > indent || ITEM.exec(one)?.[1].length === indent);
      for (i++; i < lines.length && (goes(lines[i]) || !lines[i].trim() && goes(lines[i + 1])); i++);
      made.push(List(lines.slice(from, i), indent, deep));
    } else {
      const from = i;
      for (i++; i < lines.length && lines[i].trim() && !FENCE.test(lines[i]) && !/^ {0,3}#{1,6} /.test(lines[i]) && !(deep < DEEP && ITEM.test(lines[i])); i++);
      made.push(h("p", null, inline(lines.slice(from, i).join("\n"))));
    }
  }
  return made;
}

export const Code = (text) => h("pre.mono", {tabindex: "0"}, text);

function List(lines, indent, deep) {
  const items = [], first = ITEM.exec(lines[0])[2];
  for (const line of lines) {
    const start = ITEM.exec(line);
    if (start?.[1].length === indent) items.push([line.slice(start[0].length)]);
    else items.at(-1).push(line.slice(Math.min(line.search(/\S|$/), indent + 2)));
  }
  return h(/\d/.test(first) ? "ol" : "ul", {start: /\d/.test(first) ? parseInt(first) : null}, items.map((item) => h("li", null, blocks(item, deep + 1))));
}

function Grid([head, ruler, ...rows]) {
  const cells = (line) => line.trim().replace(/^\|/, "").replace(/\|$/, "").split(/(?<!\\)\|/).map((cell) => cell.trim().replaceAll("\\|", "|"));
  const names = cells(head), right = cells(ruler).map((one) => /^-+:$/.test(one));
  const Cell = (tag, text, i) => h(tag, {class: right[i] ? "right" : ""}, inline(text));
  return h("div.table-box", {tabindex: "0"}, h("table", null, h("thead", null, h("tr", null, names.map((one, i) => Cell("th", one, i)))),
    h("tbody", null, rows.map((row) => h("tr", null, cells(row).slice(0, names.length).map((one, i) => Cell("td", one, i)))))));
}

/** As marcas dentro de uma linha. A que não fecha fica como texto. */
function inline(text, deep = 0) {
  const made = [], over = new Set();              // marcas que não aparecem mais daqui para a frente
  let from = 0;
  const find = (what, at) => {
    const found = over.has(what) ? -1 : text.indexOf(what, at);
    if (found < 0) over.add(what);
    return found;
  };
  const put = (start, end, node) => {
    if (start > from) made.push(text.slice(from, start));
    made.push(node);
    return (from = end);
  };
  const special = /[`*_[\\]|https:\/\//g;
  for (let hit; (hit = special.exec(text));) {
    const at = hit.index, end = take(hit[0], at);
    if (end) special.lastIndex = end;
  }
  if (from < text.length) made.push(text.slice(from));
  return made;

  /** Tenta a marca que começa em `at`. Devolve onde ela acaba, ou 0. */
  function take(sign, at) {
    if (sign === "\\") return /[\\`*_[\]|]/.test(text[at + 1] ?? "") ? put(at, at + 2, text[at + 1]) : 0;
    if (sign === "`") {
      const ticks = /`+/y;
      ticks.lastIndex = at;
      const [run] = ticks.exec(text), end = find(run, at + run.length);
      return end < 0 ? at + run.length : put(at, end + run.length, h("code.mono", null, text.slice(at + run.length, end).replace(/^ (.*[^ ].*) $/, "$1")));
    }
    if (sign === "https://") {
      const url = bare(at);
      return url ? put(at, at + url.length, Link(url, "")) : 0;
    }
    if (sign === "[") {
      const middle = find("](", at + 1), end = middle < 0 ? -1 : find(")", middle + 2), url = end < 0 ? "" : text.slice(middle + 2, end);
      const label = text.slice(at + 1, middle);
      return safe(url) && !/[[\n]/.test(label) ? put(at, end + 1, Link(url, label)) : 0;
    }
    if (deep > DEEP || sign === "_" && /\w/.test(text[at - 1] ?? "")) return 0;
    const mark = sign === "*" && text[at + 1] === "*" ? "**" : sign, start = at + mark.length;
    let end = find(mark, start);
    if (mark === "**" && end > 0 && text[end + 2] === "*") end++;       // `**a *b***`: o de dentro fecha primeiro
    if (end <= start || /\s/.test(text[start]) || /\s/.test(text[end - 1]) || mark !== "**" && text[end + 1] === mark
      || mark === "_" && /\w/.test(text[end + 1] ?? "")) return start;
    return put(at, end + mark.length, h(mark === "**" ? "strong" : "em", null, inline(text.slice(start, end), deep + 1)));
  }

  function bare(at) {
    const word = /[^\s<>"`|]+/y;
    word.lastIndex = at;
    let [url] = word.exec(text);
    while (/[.,;:!?*_'\]}]$/.test(url) || url.endsWith(")") && !url.includes("(")) url = url.slice(0, -1);
    return safe(url) && url;
  }
}

/** Só `https:`, e sem nome antes do site: `https://banco.example@outro.example` parece um e é outro. */
function safe(url) {
  if (!/^https:\/\/[^\s]+$/.test(url) || !URL.canParse(url)) return null;
  const read = new URL(url);
  return read.username || read.password ? null : read.href;
}

/** O endereço que aparece é o que o navegador vai abrir, com as letras parecidas já desfeitas. Um nome diferente dele vem antes, nunca no lugar. */
function Link(url, label) {
  const href = safe(url), plain = (one) => one.replace(/^https:\/\//, "").replace(/\/$/, "");
  return h("a", {href, target: "_blank", rel: "noopener noreferrer"},
    label && plain(label) !== plain(href) && [label, " "], h("span.where-to", null, href));
}
