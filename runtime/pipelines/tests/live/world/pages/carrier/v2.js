const one = (name) => document.querySelector(name);
const COLUMNS = [
  ['Referência', (item) => item.referencia], ['Rastreio', (item) => item.rastreio], ['Cliente', (item) => item.cliente.nome],
  ['Destino', (item) => item.cliente.destino], ['Peso', (item) => item.peso], ['Coletado', (item) => item.coletado_em],
  ['Prazo', (item) => item.prazo], ['Entregue', (item) => item.entregue_em], ['Status', (item) => item.status],
];
let page = 1;

function cell(text, kind) {
  const box = document.createElement('div');
  box.className = kind;
  box.textContent = text ?? '';
  return box;
}

async function load() {
  const asked = new URLSearchParams({ page, size: 50 });
  document.querySelectorAll('[data-filter]').forEach((field) => field.value && asked.set(field.dataset.filter, field.value));
  const answer = await fetch(`/api/v2/remessas?${asked}`);
  if (answer.status === 401) return location.assign('/entrar');
  if (answer.status === 429) return setTimeout(load, 1000 * Number(answer.headers.get('Retry-After') || 1));
  const { meta, items } = await answer.json();
  const head = COLUMNS.map(([title]) => cell(title, 'grid-head'));
  const rows = items.flatMap((item) => COLUMNS.map(([title, read]) => {
    const box = cell(read(item), 'grid-cell');
    if (title === 'Status') box.dataset.status = item.status;
    return box;
  }));
  one('[data-list]').replaceChildren(...head, ...rows);
  one('[data-count]').textContent = meta.count.toLocaleString('pt-BR');
  one('[data-pager]').replaceChildren(...[['‹', page - 1], [`${meta.page} de ${Math.max(meta.pages, 1)}`, 0], ['›', page + 1]].map(([text, next]) => {
    const button = document.createElement('button');
    button.textContent = text;
    button.disabled = next < 1 || next > meta.pages;
    button.onclick = () => { page = next; load(); };
    return button;
  }));
}

document.querySelectorAll('[data-filter]').forEach((field) => { field.onchange = () => { page = 1; load(); }; });
load();
