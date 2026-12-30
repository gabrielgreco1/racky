// Uma tabela de dados: `columns` e `rows` como em DataBody e em `data` (05-telas.md). Tudo já vem escrito do serviço.

import {h} from "./view.js";

/** A primeira coluna dá nome à linha. Tabela larga rola de lado na própria caixa, que por isso é uma parada do Tab. */
export const Table = ({columns, rows}, label) => h("div.table-box", {tabindex: "0", role: "region", "aria-label": label}, h("table", null,
  h("thead", null, h("tr", null, columns.map((column) => h("th", {key: column.id, scope: "col", class: column.align}, column.label)))),
  h("tbody", null, rows.map((row) => h("tr", {key: row.key}, row.cells.map((cell, i) => h(i ? "td" : "th", {
    scope: i ? null : "row", class: `${columns[i].align} ${columns[i].mono ? "mono" : ""}`}, h("div.cut", null, cell))))))));
