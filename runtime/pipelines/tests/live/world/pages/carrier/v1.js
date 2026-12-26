(function () {
  var pagina = 1;
  var campo = function (id) { return document.getElementById(id); };

  function carregar() {
    var busca = new URLSearchParams({ pagina: pagina, por_pagina: campo('por_pagina').value });
    if (campo('situacao').value) busca.set('situacao', campo('situacao').value);
    if (campo('busca').value.trim()) busca.set('busca', campo('busca').value.trim());
    fetch('/portal/api/envios?' + busca, { credentials: 'same-origin', headers: { 'X-Requested-With': 'XMLHttpRequest' } }).then(function (resposta) {
      if (resposta.status === 401) { location.href = '/entrar'; return; }
      if (resposta.status === 429) { setTimeout(carregar, 1000 * (resposta.headers.get('Retry-After') || 1)); return; }
      return resposta.json().then(mostrar);
    }).catch(function () { aviso('Não foi possível carregar os envios. Atualize a página.'); });
  }

  function mostrar(dados) {
    var corpo = document.querySelector('#envios tbody');
    corpo.textContent = '';
    if (!dados.envios.length) aviso('Nenhum envio encontrado.');
    dados.envios.forEach(function (envio) {
      var linha = corpo.insertRow();
      linha.className = 'linha-envio';
      [envio.codigo, envio.pedido, envio.destinatario, envio.cidade, envio.postagem, envio.previsao, envio.entrega].forEach(function (texto) {
        linha.insertCell().textContent = texto || '-';
      });
      var selo = document.createElement('span');
      selo.className = 'situacao s-' + envio.situacao.normalize('NFD').replace(/[^a-zA-Z ]/g, '').toLowerCase().replace(/ /g, '-');
      selo.textContent = envio.situacao;
      linha.insertCell().appendChild(selo);
    });
    campo('total').textContent = dados.total.toLocaleString('pt-BR') + ' envios';
    campo('pagina').textContent = 'Página ' + dados.pagina + ' de ' + Math.max(dados.paginas, 1);
    campo('anterior').disabled = dados.pagina <= 1;
    campo('proxima').disabled = dados.pagina >= dados.paginas;
  }

  function aviso(texto) {
    var celula = document.createElement('td');
    celula.colSpan = 8;
    celula.className = 'vazio';
    celula.textContent = texto;
    document.querySelector('#envios tbody').replaceChildren(document.createElement('tr'));
    document.querySelector('#envios tbody tr').appendChild(celula);
  }

  function ir(passo) { return function () { pagina += passo; carregar(); }; }
  function filtrar() { pagina = 1; carregar(); }
  campo('anterior').onclick = ir(-1);
  campo('proxima').onclick = ir(1);
  campo('situacao').onchange = campo('por_pagina').onchange = campo('busca').onchange = filtrar;
  carregar();
})();
