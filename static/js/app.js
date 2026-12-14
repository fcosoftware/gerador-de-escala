// Interface do Gerador de Escala de Folga: envia cada ação ao servidor (Python) e aplica o HTML devolvido.
const $ = id => document.getElementById(id);
const MESES = ['Janeiro','Fevereiro','Março','Abril','Maio','Junho','Julho','Agosto','Setembro','Outubro','Novembro','Dezembro'];
const papel = document.body.dataset.papel || 'admin';
const esc = s => String(s).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));

MESES.forEach((m, i) => $('mes').add(new Option(m, i)));
const hoje = new Date(); // abre no mês e ano correntes
$('mes').value = hoje.getMonth(); $('ano').value = hoje.getFullYear();

let versao = -1, activeEmp = -1, fila = Promise.resolve(), tmrInput;
const pendente = new Map(); // digitação de nome/matrícula aguardando envio
const ui = () => ({ano: +$('ano').value, mes: +$('mes').value, alvo: $('alvo').value || 'all'});

const CSRF = document.querySelector('meta[name=csrf]')?.content || '';
// sessão expirada ou encerrada: volta para o login
const P = new URL(document.currentScript.src).pathname.replace(/\/static\/js\/.*$/, '');
const checaSessao = r => { if (r.status === 401) { location.href = P + '/login'; throw new Error('sessão expirada'); } return r; };

async function post(corpo) {
  const r = checaSessao(await fetch(P + '/api/acao', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-CSRF-Token': CSRF},
                                                  body: JSON.stringify(corpo)}));
  const v = await r.json();
  if (!r.ok) throw new Error(v.erro || r.statusText);
  return v;
}

// grava já ao digitar: junta as teclas e envia antes de qualquer outra ação, para manter a ordem
function enviaDigitacao() {
  clearTimeout(tmrInput);
  for (const [chave, valor] of pendente) {
    const [i, k] = chave.split('|');
    fila = fila.then(() => post({tipo: 'input', i: +i, k, valor, ui: ui()}).then(v => { versao = v.versao; }).catch(() => {}));
  }
  pendente.clear();
}

function acao(tipo, dados = {}, demorada = false) {
  enviaDigitacao();
  fila = fila.then(async () => {
    const antes = $('status').textContent;
    document.body.style.cursor = 'progress';
    if (demorada) $('status').textContent = 'Gerando…';
    try {
      const v = await post({tipo, ...dados, ui: ui()});
      if (demorada && v.status == null) $('status').textContent = antes;
      aplica(v);
    } catch (e) {
      $('status').textContent = 'Erro: ' + e.message;
    } finally {
      document.body.style.cursor = '';
    }
  });
  return fila;
}

const marcaAtivo = () => $('emps').querySelectorAll('tr').forEach((tr, i) => tr.classList.toggle('editing', i === activeEmp));
const setSeLivre = (el, v) => { if (document.activeElement !== el) el.value = v; };

function aplica(v) {
  if (v.versao != null) versao = v.versao;
  if (v.emps_html == null) return;
  const f = document.activeElement;
  const foco = f && f.closest && f.closest('#emps') && f.dataset.k != null
    ? {i: f.dataset.i, k: f.dataset.k, sel: f.type === 'text' || !f.type ? [f.selectionStart, f.selectionEnd] : null} : null;
  $('emps').innerHTML = v.emps_html;
  document.querySelector('.emp').style.setProperty('--nome-ch', v.nome_ch);
  marcaAtivo();
  $('alvo').innerHTML = v.alvo_opcoes.map(([val, t]) => `<option value="${val}">${esc(t)}</option>`).join('');
  $('alvo').value = v.alvo;
  $('todos').value = v.todos; $('todosrod').value = v.todosrod;
  if ($('comb')) $('comb').textContent = v.comb;
  $('avisos').innerHTML = v.avisos_html;
  $('out').innerHTML = v.grade_html;
  if (v.hist) { $('histtit').textContent = v.hist.titulo; $('histsub').textContent = v.hist.sub; $('histb').innerHTML = v.hist.html; }
  $('baixar').disabled = !v.baixar;
  const salvas = v.salvas || [];
  const atual = salvas.find(s => s.atual);
  const sel = $('salvas'), btnSalvar = $('salvar'), btnAbrir = $('abrir');
  if (sel) {
    // evita disparar onchange ao remontar a lista depois de Salvar
    const onSalvas = sel.onchange; sel.onchange = null;
    sel.innerHTML = salvas.length
      ? salvas.map(s => `<option value="${esc(s.valor)}"${s.atual ? ' selected' : ''}>${esc(s.rotulo)}${s.atual ? ' (aberta)' : ''}</option>`).join('')
      : '<option value="">Nenhuma escala salva — clique em Salvar escala</option>';
    if (atual) sel.value = atual.valor;
    sel.onchange = onSalvas;
  }
  if (btnAbrir) btnAbrir.disabled = !salvas.length;
  const btnApagar = $('apagar-salva'), btnLimparSalvas = $('limpar-salvas');
  if (btnApagar) btnApagar.disabled = !salvas.length;
  if (btnLimparSalvas) btnLimparSalvas.disabled = !salvas.length;
  if (btnSalvar) btnSalvar.disabled = false;  // sempre clicável
  if (v.status != null) $('status').textContent = v.status;
  $('mes').value = v.mes; setSeLivre($('ano'), v.ano);
  setSeLivre($('setor'), v.cfg.setor); $('horas').value = v.cfg.horas; $('intgeral').value = v.cfg.int; $('semana').value = v.cfg.semana;
  if (foco) {
    const el = $('emps').querySelector(`[data-i="${foco.i}"][data-k="${foco.k}"]`);
    if (el) { el.focus(); try { if (foco.sel) el.setSelectionRange(...foco.sel); } catch (e) {} }
  }
  if (v.foco_novo) $('emps').querySelector('tr:last-child [data-k=nome]')?.focus();
  aplicaPapel();
}

// Administrador e Edição: cadastrar/editar a escala; Consulta: só ver e baixar
function aplicaPapel() {
  if (papel === 'admin' || papel === 'editor') return;
  document.querySelectorAll('main input,main select,main button')
    .forEach(el => { if (el.id !== 'baixar') el.disabled = true; });
}

// funcionário em edição fica destacado
document.addEventListener('click', ev => {
  const row = ev.target.closest('#emps tr');
  activeEmp = row ? [...$('emps').rows].indexOf(row) : -1;
  marcaAtivo();
});
// largura da coluna Nome acompanha o maior nome (em caracteres)
function ajustaNome() {
  const nomes = [...$('emps').querySelectorAll('[data-k=nome]')].map(x => x.value.length);
  document.querySelector('.emp').style.setProperty('--nome-ch', Math.max(12, ...nomes));
}
$('emps').addEventListener('input', ev => {
  const t = ev.target, k = t.dataset.k;
  if (t.dataset.i != null) { activeEmp = +t.dataset.i; t.closest('tr')?.classList.add('editing'); }
  if (k === 'nome' || k === 'mat') {
    if (k === 'nome') ajustaNome();
    pendente.set(`${t.dataset.i}|${k}`, t.value);
    clearTimeout(tmrInput); tmrInput = setTimeout(enviaDigitacao, 400);
  }
});
$('emps').addEventListener('change', ev => {
  const t = ev.target, k = t.dataset.k; if (k == null) return;
  activeEmp = +t.dataset.i;
  acao('change', {i: +t.dataset.i, k, valor: t.type === 'checkbox' ? t.checked : t.value});
});
$('emps').addEventListener('click', ev => {
  const fx = ev.target.closest('[data-ferx]'); if (fx) return acao('ferx', {i: +fx.dataset.ferx});
  const del = ev.target.closest('[data-del]'); if (del) acao('del', {i: +del.dataset.del});
});
$('add').onclick = () => acao('add');
$('todos').onchange = () => acao('todos', {valor: $('todos').value});
$('todosrod').onchange = () => acao('todosrod', {valor: $('todosrod').value});
$('p1').onclick = () => acao('passo', {passos: [1]});
$('p2').onclick = () => acao('passo', {passos: [2]});
$('p3').onclick = () => acao('passo', {passos: [3]});
$('pall').onclick = () => acao('passo', {passos: [1, 2, 3]}, true);
$('limpar').onclick = () => acao('limpar');
$('seguintes').onclick = () => acao('seguintes', {n: +$('nmeses').value}, true);
$('salvar').onclick = () => {
  $('status').textContent = 'Salvando…';
  acao('salvar');
};
function abrirSalva() {
  const [a, m] = ($('salvas').value || '').split('-').map(Number);
  if (!Number.isFinite(a) || !Number.isFinite(m)) return $('status').textContent = 'Escolha uma escala salva.';
  $('status').textContent = 'Abrindo escala salva…';
  acao('abrir', {ano: a, mes: m}, true);  // restaura Funcionários + grade gravados
}
$('abrir').onclick = abrirSalva;
$('salvas').onchange = abrirSalva;  // selecionar já exibe em Funcionários e na grade
$('apagar-salva').onclick = () => {
  const [a, m] = ($('salvas').value || '').split('-').map(Number);
  if (!Number.isFinite(a) || !Number.isFinite(m)) return $('status').textContent = 'Escolha uma escala salva para remover.';
  if (!confirm(`Remover a escala salva de ${MESES[m]} ${a} da lista? A tela atual não muda.`)) return;
  $('status').textContent = 'Removendo…';
  acao('apagar_salva', {ano: a, mes: m});
};
$('limpar-salvas').onclick = () => {
  if (!$('salvas').value) return $('status').textContent = 'Não há escalas salvas para limpar.';
  if (!confirm('Remover TODAS as escalas da lista “Escalas salvas”? A tela atual não muda.')) return;
  $('status').textContent = 'Limpando…';
  acao('apagar_salva', {todas: 1});
};
$('mes').onchange = () => acao('mes', {}, true);
$('ano').onchange = () => acao('mes', {}, true);
for (const campo of ['setor', 'semana', 'horas', 'intgeral'])
  $(campo).onchange = () => acao('cfg', {campo, valor: $(campo).value}, campo === 'semana');
// clique na célula marca ou tira a folga
$('out').addEventListener('click', ev => {
  const t = ev.target.closest('td[data-d]'); if (!t) return;
  acao('celula', {i: +t.dataset.i, d: +t.dataset.d});
});

$('baixar').onclick = () => {
  enviaDigitacao();
  fila = fila.then(async () => {
    const st = t => { $('status').textContent = t; };
    try {
      st('Gerando planilha…');
      const r = checaSessao(await fetch(P + '/api/planilha', {
        method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-CSRF-Token': CSRF},
        body: JSON.stringify({ano: +$('ano').value, mes: +$('mes').value}),
      }));
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).erro || r.statusText);
      const resta = r.headers.get('X-Escalas-Restantes'), el = $('t-escalas');
      if (resta !== null && el) el.textContent = resta;
      const cd = r.headers.get('Content-Disposition') || '', m = /filename\*=UTF-8''([^;]+)/.exec(cd);
      const nome = m ? decodeURIComponent(m[1]) : 'Escala_Folga.xlsx';
      const u = URL.createObjectURL(await r.blob());
      const l = document.createElement('a'); l.href = u; l.download = nome; document.body.appendChild(l); l.click(); l.remove();
      setTimeout(() => URL.revokeObjectURL(u), 4000); st('Planilha gerada: ' + nome);
    } catch (err) { st('Erro ao gerar a planilha: ' + (err && err.message || err)); }
  });
};

// outras abas/pessoas usando o mesmo servidor: quando a escala muda lá, atualiza aqui (se não estiver digitando)
setInterval(async () => {
  if (document.hidden || pendente.size) return;
  const a = document.activeElement;
  if (a && a.matches && a.matches('main input:not([type=checkbox]), main select')) return;
  try {
    const v = await checaSessao(await fetch(P + '/api/versao')).json();
    if (v.versao !== versao) acao('ver');
  } catch (e) {}
}, 5000);
addEventListener('pagehide', enviaDigitacao);

acao('init', {}, true);
