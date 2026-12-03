"""Tela de células mescladas, larguras e limites de uma tabela (2.25). Administrador e Editor-chefe."""
import json

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render

from . import mesclas as M
from . import permissoes as RP
from .calculo import Calculadora
from .models import Ciclo, Quadro
from .views_atributos import pode_definir_atributos


def _acesso(request, ano, chave):
    if not (pode_definir_atributos(request.user) or RP.pode_estruturar(request.user)):
        raise PermissionDenied("Só o administrador e o Editor-chefe mudam a disposição das tabelas.")
    c = get_object_or_404(Ciclo, ano=ano)
    return c, get_object_or_404(Quadro, ciclo=c, chave=chave)


def dados_da_grade(calc, q):
    linhas = calc.linhas_de(q)
    colunas = calc.colunas_de(q)
    return {
        "linhas": [{"chave": li.chave, "rotulo": li.rotulo} for li in linhas],
        "colunas": [{"chave": M.ROTULO, "rotulo": "Rótulos das linhas", "texto": False}] +
                   [{"chave": c.chave, "rotulo": c.rotulo, "travada": c.travada,
                     "texto": q.tipo_valor == Quadro.TEXTO} for c in colunas],
        "layout": q.layout or {},
    }


@login_required
def quadro_mesclas(request, ano, chave):
    c, q = _acesso(request, ano, chave)
    calc = Calculadora(c)
    if request.method == "POST":
        if c.situacao == Ciclo.ENCERRADO:
            return JsonResponse({"ok": False, "erro": "O relatório está encerrado."}, status=400)
        try:
            d = json.loads(request.body.decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            return JsonResponse({"ok": False, "erro": "Pedido inválido."}, status=400)
        ls, cs = M.chaves(calc, q)
        try:
            novo = M.normalizar(d.get("layout"), ls, cs)
        except M.Invalido as e:
            return JsonResponse({"ok": False, "erro": str(e)}, status=400)
        q.layout = novo
        q._change_reason = "disposição da tabela"
        q.save(update_fields=["layout"])
        n = len(novo.get("mesclas", []))
        return JsonResponse({"ok": True, "layout": novo,
                             "mensagem": "Disposição salva" + (f": {n} mesclage{'ns' if n != 1 else 'm'}." if n else ".")})
    return render(request, "relatorio/quadro_mesclas.html", {
        "ciclo": c, "quadro": q, "dados": dados_da_grade(calc, q),
        "voltar": request.GET.get("voltar", "") if (request.GET.get("voltar", "").startswith("/")
                                                    and not request.GET.get("voltar", "").startswith("//")) else ""})
