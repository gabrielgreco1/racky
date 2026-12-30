// Os miolos do painel que só mostram: cada função recebe `body` como está em PanelDoc (05-telas.md) e o documento inteiro.

import {button, mark, tone} from "./bits.js";
import {icon} from "./icons.js";
import {chooseFile, chooseRow, more, now} from "./panel-doc.js";
import {h, part} from "./view.js";

/** "More": o que vem antes do que está na tela. */
const More = (body) => body.more && h("button.do.outline.older", {type: "button", "aria-disabled": now.paging ? "true" : null, on: {click: more}}, "More");

/** Nome de arquivo corta no meio: o fim é o que diz qual é. */
export const Path = (text) => h("span.path.mono", {title: text}, h("span.path-start", null, text.slice(0, -14)), h("span", null, text.slice(-14)));

/** O sinal de cada coisa conferida. */
export const Sign = (state) => (state === "waiting" ? h("span.sign-of.ring") : h("span.sign-of", {class: `ink t-${state === "ok" ? "good" : "bad"}`},
  icon(state === "ok" ? "check" : "cross", 15, 2.4)));
const SAID = {ok: "Passed", bad: "Failed", waiting: "Waiting"};
export const spoken = (state) => h("span.unseen", null, `${SAID[state]}: `);

export const fileMark = (path) => mark(path.endsWith(".py") ? {logo: "python"} : {icon: "file"}, 14);

// ---- What arrives e Live

export const Arrives = ({way, request, fields, proof}) => h("div.arrives", null,
  h("div.way", null, way.map((stop, i) => [i > 0 && h("span.line-to", {"aria-hidden": "true"}),
    h("span.stop", null, mark(stop.mark, 24), h("span", null, h("span.stop-name", null, stop.title), h("span.stop-does", null, stop.text)))])),
  h("div.sides", null,
    h("div.box.asked", null, h("div.box-head.mono.cut", null, h("span.verb", null, request.method), request.address),
      h("div.sent.mono", {tabindex: "0", role: "region", "aria-label": request.address}, h("div.wide-lines", null,
        request.lines.map(({text, used}) => h("span.ln", {class: used ? "used" : ""}, text))))),
    h("div.became", null, h("table.grid.framed", null, h("thead", null, h("tr", null, fields.columns.map((name) => h("th", {scope: "col"}, name)))),
      h("tbody", null, fields.rows.map(([field, column, value]) => h("tr", null,
        h("td.mono", null, field), h("td.mono", null, column), h("td", null, value))))))),
  proof && h("div.proof", {class: tone(proof.tone)}, icon(proof.icon, 15), h("span", null, proof.text)));

export const Live = (body) => [h("table.grid.feed", null, h("tbody", null, body.rows.map((row) => ({...part(Event, row.id, row.at, row.title, row.event,
  row.text, row.took, row.tone, row.mark_text, JSON.stringify(row.mark)), key: row.id})))), More(body)];

const Event = (id, at, title, event, text, took, how, label, logo) => h("tr.row-of", null, h("td.mono.when", null, at),
  h("th", {scope: "row"}, h("span.with-mark", null, mark(JSON.parse(logo), 16), title)), h("td.mono.what", null, event),
  h("td.said", {class: how === "good" ? "" : `ink ${tone(how)}`}, h("div.cut", null, text)), h("td", null, label && h("span.badge.t-info", null, label)),
  h("td.mono.took", {class: `ink ${tone(how)}`}, took));

// ---- linhas

/** A linha toda se clica; com o teclado, o nome dela é o botão. Enquanto a origem da nova não chega, a da outra fica apagada: ela não é desta linha. */
export function Data(body, doc) {
  const {columns, rows, source, selected} = body, chosen = now.row ?? selected, still = chosen !== (selected ?? null);
  const picks = doc.node !== "pipeline" && (source || rows.some((row) => row.key));
  return h("div.sides.data", null,
    h("div.sheet-of", {tabindex: "0", role: "region", "aria-label": doc.caption ?? doc.title}, h("table.grid.framed", null,
      h("thead", null, h("tr", null, columns.map((one, i) => h("th", {key: one.id, scope: "col", class: `${one.align} ${size(one, i)}`}, one.label)))),
      h("tbody", null, rows.map((row) => ({...part(Row, row.cells.join("\u0000"), row.key, columns, row.key === chosen, picks), key: row.id})))), More(body)),
    source && h("div.origin", {"aria-live": "polite", "aria-busy": String(still), class: still ? "still" : ""}, h("div.strong", null, source.title),
      source.items.map((item) => h("div", {key: item.label}, h("div.source-label", null, item.label),
        h("div.source-text", {class: item.mono ? "mono" : ""}, item.marks.map((it) => mark(it, 15)), h("span", null, item.text))))));
}

/** A largura de cada coluna vem do que ela guarda: o nome da linha é a maior, data e número são estreitas. */
const size = ({align, mono}, i) => (i === 0 ? "col-name" : align === "right" ? "col-number" : mono ? "col-date" : "col-text");

const Row = (cells, key, columns, on, picks) => h("tr.row-of", {class: on ? "on" : "", on: picks ? {click: () => chooseRow(key)} : {}},
  cells.split("\u0000").map((cell, i) => {
    const {align, mono} = columns[i], look = `${align} ${mono ? "mono" : ""} ${size(columns[i], i)}`;
    if (i) return h("td", {class: look}, h("div.cut", null, cell));
    return h("th", {scope: "row", class: look}, picks ? h("button.cut", {type: "button", "aria-pressed": String(on)}, cell) : h("div.cut", null, cell));
  }));

export const Held = (body) => [h("table.grid.feed", null, h("tbody", null, body.rows.map((row) => h("tr.row-of", {key: row.id}, h("td.mono.when", null, row.at),
  h("th", {scope: "row"}, h("span.with-mark", null, mark(row.mark, 16), row.title)),
    h("td.said.ink.t-warn", null, h("div.cut", null, row.text)))))), More(body)];

export const Versions = ({rows}, doc, to) => h("table.grid.feed.versions", null, h("tbody", null, rows.map((row) => h("tr", {key: row.version},
  h("td.mono.when", null, row.version), h("td.when", null, row.at), h("th", {scope: "row"}, row.why, row.text && h("span.ink.t-warn", null, row.text)),
  h("td.what", null, row.by), h("td.do-it", null, row.current ? h("span.badge.t-good", null, "Live now") : button(row.action, to))))));

// ---- texto do código, do log e dos comandos

const Line = (n, text, op) => h("span.ln", {class: op === "+" ? "add" : op === "-" ? "del" : ""}, h("span.number-of", {"aria-hidden": "true"}, n),
  op ? `${op} ${text}` : text);
const PIECE = 100;                     // um arquivo de 5.000 linhas: o navegador só desenha os pedaços que aparecem

export function Code({files, file, lines}) {
  const pieces = Array.from({length: Math.ceil(lines.length / PIECE)}, (_, i) => lines.slice(i * PIECE, (i + 1) * PIECE));
  return h("div.box", null, h("div.box-head", null, files.length > 1 ? files.map((one) => h("button.quiet.file", {key: one.path, type: "button",
    title: one.path, "aria-pressed": String(one.path === file), on: {click: () => one.path !== file && chooseFile(one.path)}}, fileMark(one.path), one.label))
    : [fileMark(file), Path(file)]),
  h("div.text.mono", {tabindex: "0", role: "region", "aria-label": file}, h("div.wide-lines", null,
    pieces.map((piece) => h("div.piece", {style: {"--lines": piece.length}}, piece.map((line) => part(Line, line.n, line.text, line.op)))))));
}

const Said = (at, text, how) => h("div.row-of", {class: how === "neutral" ? "" : `ink ${tone(how)}`}, at && h("span.at", null, at), h("span", null, text));
export const Logs = (body) => [More(body), h("div.log.mono", {role: "log", "aria-live": "off"},
  body.lines.map((line) => ({...part(Said, line.at, line.text, line.tone), key: line.id})))];

export const Terminal = ({lines}) => h("div.log.typed.mono", {role: "log", "aria-live": "off"}, lines.map((line) => h("div.row-of",
  {class: line.tone === "neutral" ? line.who ? "asked-for" : "" : `ink ${tone(line.tone)}`}, h("span.who", null, mark(line.mark, 14), line.who),
    h("span", null, line.text))));

// ---- construção e vazio

export const Build = ({checks, progress, text}, doc) => h("div.build", null,
  h("div.with-mark", null, mark(doc.mark, 20), h("span", null, h("span.strong", null, doc.title), " ", h("span.dim", null, text))),
  h("div.track", {role: "progressbar", "aria-label": doc.title, "aria-valuenow": Math.round(progress * 100)},
    h("span", {style: {width: `${progress * 100}%`}})),
  h("div.checked", null, checks.map((one) => h("div", {key: one.text, class: `is-${one.state}`}, Sign(one.state),
    h("span", null, spoken(one.state), one.text)))));

export const Empty = ({title, text, action}, doc, to) => h("div.nothing", null, action && doc && mark(doc.mark, 44),
  h("div", null, h("div.nothing-title", null, title), text && h("div.nothing-text", null, text)), button(action, to));
