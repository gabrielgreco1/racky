// A camada de desenho: funções devolvem nós, `mount` compara com o que está na tela e toca só no que mudou.
//
//   h("button.quiet.tab", {on: {click: go}, "aria-pressed": "true"}, icon("plus"), "Add")
//   part(Rows, doc, chosen)                 só chama Rows(doc, chosen) de novo quando um dos argumentos é outro
//   mount(element, () => h("main", ...))    devolve a função que redesenha
//
// Filho com `key` guarda o próprio elemento quando a ordem muda. Texto é sempre nó de texto: aqui não existe caminho para HTML.

const SVG = "http://www.w3.org/2000/svg";

/** props: `key`, `class`, `style` {nome: valor}, `on` {evento: função}, `ref` (elemento, quem tinha o foco) => limpeza, `value`, `checked`; o resto é
 *  atributo. null e false não desenham. */
export function h(tag, props, ...children) {
  const [name, ...classes] = tag.split(".");
  const given = props ?? {};
  return {name, key: given.key, props: given, class: [...classes, given.class].filter(Boolean).join(" "),
    children: children.flat(Infinity).filter((c) => c != null && c !== false && c !== true)};
}

/** O que uma parte lê vem nos argumentos: o que ela buscar por fora fica velho na tela. */
export const part = (draw, ...args) => ({draw, args});
export const keyed = (key, item) => ({...item, key});

export function mount(root, draw) {
  let shown = [];
  return () => {
    const focused = document.activeElement, late = [];
    shown = children(root, shown, [draw()].flat().filter(Boolean), false, late);
    late.forEach((run) => run(focused));
    if (focused?.isConnected && focused !== document.body && document.activeElement === document.body) focused.focus({preventScroll: true});
  };
}

const node = (made) => (typeof made === "object" ? made : {text: String(made)});
const same = (a, b) => a.draw === b.draw && a.name === b.name && a.key === b.key;

/** Cada item desenhado guarda `el` e `kids`; o de `part` guarda `inner`, o que a função devolveu. */
function children(parent, old, wanted, svg, late) {
  const now = wanted.map(node), byKey = new Map(), loose = [];
  for (const item of old) item.key == null || byKey.has(item.key) ? loose.push(item) : byKey.set(item.key, item);
  const before = now.map((item) => {
    const found = item.key == null ? loose.find((one) => same(one, item)) : byKey.get(item.key);
    if (!found || !same(found, item)) return null;
    item.key == null ? loose.splice(loose.indexOf(found), 1) : byKey.delete(item.key);
    return found;
  });
  for (const item of [...byKey.values(), ...loose]) remove(item);        // antes de pôr os novos: assim quem fica não precisa andar
  let at = parent.firstChild;
  now.forEach((item, i) => {
    const was = before[i]?.el;
    before[i] ? change(before[i], item, svg, late) : create(item, svg, late);
    if (was && was === at) at = item.el;
    if (item.el === at) at = at.nextSibling;
    else place(parent, item.el, at);
  });
  return now;
}

/** `moveBefore` leva o elemento sem perder foco, rolagem nem animação; onde não existe, o foco volta em `mount`. */
const place = (parent, el, before) => (el.isConnected && parent.moveBefore ? parent.moveBefore(el, before) : parent.insertBefore(el, before));

function create(item, svg, late) {
  if (item.text != null) item.el = document.createTextNode(item.text);
  else if (item.draw) {
    item.inner = node(item.draw(...item.args) || "");
    create(item.inner, svg, late);
    item.el = item.inner.el;
  } else {
    svg ||= item.name === "svg";
    item.el = svg ? document.createElementNS(SVG, item.name) : document.createElement(item.name);
    if (item.class) item.el.setAttribute("class", item.class);
    fill(item, {}, [], svg, late);
    if (item.props.ref) late.push((focused) => (item.el.whenGone = item.props.ref(item.el, focused)));
  }
}

function change(old, item, svg, late) {
  item.el = old.el;
  if (item.text != null) old.text !== item.text && (item.el.data = item.text);
  else if (item.draw) {
    item.inner = old.inner;
    if (item.args.length === old.args.length && item.args.every((arg, i) => arg === old.args[i])) return;
    item.inner = node(item.draw(...item.args) || "");
    if (same(old.inner, item.inner)) change(old.inner, item.inner, svg, late);
    else {
      create(item.inner, svg, late);
      old.el.replaceWith(item.inner.el);
      leave(old.inner);
    }
    item.el = item.inner.el;
  } else {
    if (item.class !== old.class) item.el.setAttribute("class", item.class);
    fill(item, old.props, old.kids, svg || item.name === "svg", late);
  }
}

function fill(item, was, kids, svg, late) {
  const {el, props} = item;
  for (const name of new Set([...Object.keys(was), ...Object.keys(props)])) attribute(el, name, was[name], props[name]);
  item.kids = children(el, kids, item.children, svg, late);
  // Depois dos filhos (a lista de um `select` já existe), e só quando o pedido mudou: o que a pessoa está digitando fica.
  if (props.value !== was.value && el.value !== String(props.value ?? "")) el.value = props.value ?? "";
  if (props.checked !== was.checked) el.checked = !!props.checked;
}

function attribute(el, name, was, is) {
  if (name === "style") {
    for (const one of Object.keys(was ?? {})) if (is?.[one] == null) el.style.removeProperty(one);
    for (const one of Object.keys(is ?? {})) if (is[one] != null && is[one] !== was?.[one]) el.style.setProperty(one, is[one]);
  } else if (name === "on") listen(el, is ?? {});
  else if (was !== is && !["key", "class", "ref", "value", "checked"].includes(name))
    is == null || is === false ? el.removeAttribute(name) : el.setAttribute(name, is === true ? "" : is);
}

/** Um ouvinte por evento, para sempre; a função de agora fica em `does`. Trocar a função não mexe no elemento. */
function listen(el, on) {
  el.does ??= {on, heard: new Set(), handleEvent: (event) => el.does.on[event.type]?.(event)};
  el.does.on = on;
  for (const type of Object.keys(on).filter((type) => !el.does.heard.has(type))) {
    el.does.heard.add(type);
    el.addEventListener(type, el.does, {passive: false});
  }
}

function remove(item) {
  leave(item);
  item.el.remove();
}

function leave(item) {
  if (item.inner) return leave(item.inner);
  item.kids?.forEach(leave);
  item.el.whenGone?.();
}
