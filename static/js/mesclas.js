/*
 * 2.25: mesclar células, larguras e limites de uma tabela (tela "Mesclar células e larguras").
 * Tudo muda só na tela; "Salvar" grava a disposição inteira. Coluna "" = a dos rótulos das linhas.
 */
(function () {
  "use strict";
  var D = JSON.parse(document.getElementById("mx-dados").textContent);
  var CFG = window.SIRG_MX;
  var L = D.linhas, C = D.colunas;
  var lay = D.layout || {};
  var rotulos = lay.rotulos || "";
  var mesclas = (lay.mesclas || []).slice(), larguras = Object.assign({}, lay.larguras || {}), limites = Object.assign({}, lay.limites || {});
  var tab = document.getElementById("mx-grade");
  var ini = null, fim = null, arrastando = false;

  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]; }); }
  function pos(m) { return { i: L.findIndex(function (l) { return l.chave === m.l; }), j: C.findIndex(function (c) { return c.chave === m.c; }) }; }
  function mapa() {
    var dono = {};
    mesclas.forEach(function (m, k) {
      var p = pos(m);
      if (p.i < 0 || p.j < 0) return;
      for (var a = p.i; a < p.i + m.nl; a++) for (var b = p.j; b < p.j + m.nc; b++) dono[a + ":" + b] = k;
    });
    return dono;
  }
  function retangulo() {
    if (!ini) return null;
    var f = fim || ini;
    var r = { i0: Math.min(ini.i, f.i), i1: Math.max(ini.i, f.i), j0: Math.min(ini.j, f.j), j1: Math.max(ini.j, f.j) };
    // a seleção cresce para conter inteiras as mesclas que ela toca
    var mudou = true;
    while (mudou) {
      mudou = false;
      mesclas.forEach(function (m) {
        var p = pos(m), a1 = p.i + m.nl - 1, b1 = p.j + m.nc - 1;
        var toca = !(a1 < r.i0 || p.i > r.i1 || b1 < r.j0 || p.j > r.j1);
        if (toca && (p.i < r.i0 || a1 > r.i1 || p.j < r.j0 || b1 > r.j1)) {
          r.i0 = Math.min(r.i0, p.i); r.i1 = Math.max(r.i1, a1); r.j0 = Math.min(r.j0, p.j); r.j1 = Math.max(r.j1, b1); mudou = true;
        }
      });
    }
    return r;
  }
  function desenhar() {
    var dono = mapa(), r = retangulo();
    var h = "<thead><tr>" + C.map(function (c, j) {
      if (j === 0) return '<th scope="col" class="mini"><label class="mini mb-0 d-block" for="mx-rotulos">Título desta coluna</label><input class="form-control form-control-sm" id="mx-rotulos" maxlength="120" value="' + esc(rotulos) + '" placeholder="(em branco)"></th>';
      return '<th scope="col" class="mini">' + esc(c.rotulo) + (c.travada ? ' <i class="bi bi-lock" title="Ano já publicado"></i>' : "") + "</th>"; }).join("") + "</tr></thead><tbody>";
    L.forEach(function (l, i) {
      h += "<tr>";
      C.forEach(function (c, j) {
        var k = dono[i + ":" + j];
        var attrs = ' data-i="' + i + '" data-j="' + j + '"';
        if (k != null) {
          var m = mesclas[k], p = pos(m);
          if (p.i !== i || p.j !== j) return;                      // coberta: some
          attrs += (m.nl > 1 ? ' rowspan="' + m.nl + '"' : "") + (m.nc > 1 ? ' colspan="' + m.nc + '"' : "");
        }
        var sel = r && i >= r.i0 && i <= r.i1 && j >= r.j0 && j <= r.j1;
        h += '<td class="mx-cel' + (k != null ? " mx-mesclada" : "") + (sel ? " mx-sel" : "") + (j === 0 ? " mx-rot" : "") + '"' + attrs + ">" +
          (j === 0 ? esc(l.rotulo) : (k != null ? '<span class="mini text-secondary">mesclada</span>' : "")) + "</td>";
      });
      h += "</tr>";
    });
    h += '</tbody><tfoot><tr class="mx-larg">' + C.map(function (c) {
      return '<td><label class="mini mb-0 d-block" for="mx-w-' + esc(c.chave || "_") + '">Largura (%)</label><input class="form-control form-control-sm" type="number" min="2" max="95" step="0.5" id="mx-w-' + esc(c.chave || "_") + '" data-larg="' + esc(c.chave) + '" value="' + (larguras[c.chave] != null ? larguras[c.chave] : "") + '" placeholder="auto"></td>';
    }).join("") + '</tr><tr class="mx-lim">' + C.map(function (c, j) {
      if (j === 0 || !c.texto) return "<td></td>";
      return '<td><label class="mini mb-0 d-block" for="mx-n-' + esc(c.chave) + '">Máx. caracteres</label><input class="form-control form-control-sm" type="number" min="1" max="5000" id="mx-n-' + esc(c.chave) + '" data-lim="' + esc(c.chave) + '" value="' + (limites[c.chave] != null ? limites[c.chave] : "") + '" placeholder="sem limite"></td>';
    }).join("") + "</tr></tfoot>";
    tab.innerHTML = h;
    var n = r ? (r.i1 - r.i0 + 1) * (r.j1 - r.j0 + 1) : 0;
    document.getElementById("mx-sel").textContent = !n ? "Nenhuma célula escolhida." : n === 1 ? "1 célula escolhida." : n + " células escolhidas (" + (r.i1 - r.i0 + 1) + " × " + (r.j1 - r.j0 + 1) + ").";
    document.getElementById("mx-mesclar").disabled = n < 2;
    document.getElementById("mx-separar").disabled = !r || !mesclas.some(function (m) { return dentro(m, r); });
  }
  function dentro(m, r) { var p = pos(m); return p.i >= r.i0 && p.i <= r.i1 && p.j >= r.j0 && p.j <= r.j1; }
  function celula(e) { var td = e.target.closest("td.mx-cel"); return td ? { i: +td.dataset.i, j: +td.dataset.j } : null; }
  tab.addEventListener("mousedown", function (e) {
    var c = celula(e);
    if (!c) return;
    e.preventDefault();
    if (e.shiftKey && ini) fim = c; else { ini = c; fim = null; }
    arrastando = true;
    desenhar();
  });
  tab.addEventListener("mouseover", function (e) {
    if (!arrastando) return;
    var c = celula(e);
    if (c && (!fim || c.i !== fim.i || c.j !== fim.j)) { fim = c; desenhar(); }
  });
  document.addEventListener("mouseup", function () { arrastando = false; });
  tab.addEventListener("input", function (e) {
    var t = e.target;
    if (t.id === "mx-rotulos") rotulos = t.value;
    if (t.dataset.larg != null) { if (t.value === "") delete larguras[t.dataset.larg]; else larguras[t.dataset.larg] = parseFloat(t.value); }
    if (t.dataset.lim != null) { if (t.value === "") delete limites[t.dataset.lim]; else limites[t.dataset.lim] = parseInt(t.value, 10); }
  });
  document.getElementById("mx-mesclar").addEventListener("click", function () {
    var r = retangulo();
    if (!r) return;
    mesclas = mesclas.filter(function (m) { return !dentro(m, r); });      // as de dentro viram uma só
    mesclas.push({ l: L[r.i0].chave, c: C[r.j0].chave, nl: r.i1 - r.i0 + 1, nc: r.j1 - r.j0 + 1 });
    ini = { i: r.i0, j: r.j0 }; fim = null;
    status("Mesclagem feita na tela. Salve para gravar.", "");
    desenhar();
  });
  document.getElementById("mx-separar").addEventListener("click", function () {
    var r = retangulo();
    if (!r) return;
    mesclas = mesclas.filter(function (m) { return !dentro(m, r); });
    status("Mesclagem desfeita na tela. Salve para gravar.", "");
    desenhar();
  });
  function status(t, tipo) { var s = document.getElementById("mx-status"); s.textContent = t; s.className = "mini" + (tipo ? " text-" + tipo : ""); }
  document.getElementById("mx-salvar").addEventListener("click", function () {
    status("Salvando…", "secondary");
    fetch(CFG.url, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", "X-CSRFToken": CFG.csrf },
      body: JSON.stringify({ layout: { mesclas: mesclas, larguras: larguras, limites: limites, rotulos: rotulos } }) })
      .then(function (r) { return r.json(); })
      .then(function (j) {
        if (!j.ok) { status(j.erro || "Não foi possível salvar.", "danger"); return; }
        mesclas = (j.layout.mesclas || []).slice(); larguras = Object.assign({}, j.layout.larguras || {}); limites = Object.assign({}, j.layout.limites || {}); rotulos = j.layout.rotulos || "";
        desenhar();
        status(j.mensagem, "success");
      }).catch(function () { status("Sem conexão com o servidor.", "danger"); });
  });
  desenhar();
})();
