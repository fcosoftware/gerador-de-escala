// Executa o script do app original (Gerador_de_Escala_de_Folga.html) no Node com um DOM mínimo,
// aplica um roteiro de ações e imprime os instantâneos em JSON. Uso: node harness_original.js roteiro.json
const fs = require('fs'), path = require('path'), vm = require('vm');

const html = fs.readFileSync(path.join(__dirname, '..', 'Gerador_de_Escala_de_Folga.html'), 'utf8');
const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]);
const codigo = scripts[scripts.length - 1];
const roteiro = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));

function elemento(id) {
  const ouvintes = {};
  let valor = '';
  const el = {
    id, innerHTML: '', textContent: '', disabled: false, hidden: false, dataset: {}, rows: [], _ops: [],
    style: {setProperty() {}},
    classList: {toggle() {}, add() {}},
    get value() { return valor; },
    set value(v) { valor = v; },
    get options() {
      return el._ops.length ? el._ops : [...el.innerHTML.matchAll(/value="([^"]*)"/g)].map(m => ({value: m[1]}));
    },
    add(o) { el._ops.push(o); },
    addEventListener(t, fn) { (ouvintes[t] = ouvintes[t] || []).push(fn); },
    dispara(t, ev) { (ouvintes[t] || []).forEach(fn => fn(ev)); },
    querySelector() { return elemento('x'); },
    querySelectorAll() { return []; },
    closest() { return elemento('x'); },
    focus() {},
  };
  return el;
}
const els = {};
const store = new Map();
const ctx = {
  console, setTimeout, clearTimeout, Promise, JSON, Math, Date, Object, Array, Set, Map, String, Number, Boolean,
  parseInt, isNaN, Infinity, RegExp, Error,
  document: {
    getElementById: id => els[id] || (els[id] = elemento(id)),
    querySelector: () => elemento('q'), querySelectorAll: () => [], addEventListener() {}, hidden: false,
  },
  localStorage: {getItem: k => store.has(k) ? store.get(k) : null, setItem: (k, v) => store.set(k, String(v))},
  addEventListener() {},
  Option: function (t, v) { this.text = t; this.value = String(v); },
};
ctx.window = ctx;
vm.createContext(ctx);
// valores iniciais dos campos, como no HTML (o 1º option de cada select ou o selected)
for (const [id, v] of Object.entries({setor: 'DEPOSITO', semana: '1', horas: '44', intgeral: '01:30', todos: '',
                                       todosrod: '', nmeses: '3', alvo: 'all'}))
  ctx.document.getElementById(id).value = v;

const api = `
;globalThis.__api = {
  snap() {
    const {a, m, list} = ctx(), nd = ndias(a, m);
    const offs = list.map(e => finalOff(e, a, m));
    const r = {
      ano: a, mes: m, semente: SEMENTE, ini: INI,
      grade: list.map(e => e.nome + ':' + [...Array(nd).keys()].map(i => layer(e, a, m, i + 1) || '-').join(',')),
      fx: list.map(e => [e.s.fixa, e.s.extra]),
      bad: validar(list, offs, a, m),
      avisos: [...$('avisos').innerHTML.matchAll(/<div class="msg warn">(.*?)<\\/div>/g)].map(x => x[1]),
      status: $('status').textContent,
    };
    r.emps = emps.map(e => [e.nome, e.escala, e.domingo, e.rod, !!e.mulher, !!e.ult, e.sai, ultMostra(e)]);
    return r;
  },
  hist() { return {hist: JSON.parse(localStorage.getItem('escala-hist') || '{}'), fx: JSON.parse(localStorage.getItem('escala-fx') || '{}')}; },
};`;
vm.runInContext(codigo + api, ctx);
const $ = id => ctx.document.getElementById(id);
const alvo = {target: null};

function muda(i, k, v) {
  const target = {dataset: {i: String(i), k}, value: typeof v === 'boolean' ? '' : String(v), checked: !!v,
                  closest: () => elemento('tr')};
  $('emps').dispara('change', {target});
}

const saida = {inicio: {ano: +$('ano').value, mes: +$('mes').value}, snaps: []};
for (const p of roteiro) {
  switch (p.op) {
    case 'change': muda(p.i, p.k, p.v); break;
    case 'passo': ({1: $('p1'), 2: $('p2'), 3: $('p3')}[p.passos.length === 3 ? 0 : p.passos[0]] || $('pall')).onclick(); break;
    case 'seguintes': $('nmeses').value = String(p.n); $('seguintes').onclick(); break;
    case 'mes': $('ano').value = String(p.ano); $('mes').value = String(p.mes); $('mes').onchange(); break;
    case 'cfg': $(p.campo).value = p.v; $(p.campo).onchange(); break;
    case 'celula': $('out').dispara('click', {target: {closest: () => ({dataset: {i: String(p.i), d: String(p.d)}})}}); break;
    case 'outra': (p.dir < 0 ? $('antcomb') : $('outra')).onclick(); break;
    case 'todos': $('todos').value = p.v; $('todos').onchange(); break;
    case 'todosrod': $('todosrod').value = p.v; $('todosrod').onchange(); break;
    case 'alvo': $('alvo').value = p.v; break;
    case 'limpar': $('limpar').onclick(); break;
    case 'snap': saida.snaps.push(ctx.__api.snap()); break;
    default: throw new Error('op desconhecida: ' + p.op);
  }
}
saida.final = ctx.__api.hist();
process.stdout.write(JSON.stringify(saida));
process.exit(0);
