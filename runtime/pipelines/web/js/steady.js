// Uma lista que cresce enquanto a pessoa lê. Quem está na ponta em que as novas chegam acompanha; quem saiu dali fica com a mesma linha no mesmo lugar.
//
//   h("div.body", {ref: steady(true)}, ...)        true = as novas entram embaixo (log, conversa); false = em cima (avisos)
//
// Cada linha da lista leva a classe `row-of`.

const NEAR = 4;
const last = (el) => el.scrollHeight - el.clientHeight - el.scrollTop <= NEAR;

/** A pessoa saiu da ponta para ler outra parte? */
export const reading = (el, end) => !!el?.clientHeight && !(end ? last(el) : el.scrollTop <= NEAR);

export const steady = (end) => (el) => {
  let held = null, away = false, tall = 0;
  const top = (row) => row.getBoundingClientRect().top - el.getBoundingClientRect().top;
  const hold = () => {
    away = reading(el, end);
    if (!away) return void (held = null);
    const rows = el.getElementsByClassName("row-of");
    let [low, high] = [0, rows.length - 1];
    while (low < high) {                     // a primeira linha que ainda aparece
      const middle = (low + high) >> 1;
      rows[middle].getBoundingClientRect().bottom > el.getBoundingClientRect().top ? high = middle : low = middle + 1;
    }
    held = rows[low] && {row: rows[low], top: top(rows[low])};
  };
  const settle = () => {
    if (!away) el.scrollTop = end ? el.scrollHeight : 0;
    else if (held?.row.isConnected) el.scrollTop += top(held.row) - held.top;
  };
  const grows = new MutationObserver(settle), sized = new ResizeObserver(() => {
    if (el.clientHeight && el.clientHeight !== tall) settle();      // o painel fechado não tem altura: ao abrir, vai para a ponta
    tall = el.clientHeight;
  });
  el.addEventListener("scroll", hold, {passive: true});
  grows.observe(el, {childList: true, subtree: true, characterData: true});
  sized.observe(el);
  settle();
  return () => {
    grows.disconnect();
    sized.disconnect();
  };
};
