import logging
import mimetypes

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Count, Exists, OuterRef, Prefetch, Q
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme, urlencode
from django.views.decorators.http import require_POST

from . import permissoes as P
from . import servicos as S
from .forms import InstituicaoForm, LoginForm, SetorForm, UsuarioForm
from .models import EventoAuditoria, Instituicao, Perfil, Setor, VinculoSetor

User = get_user_model()


# --- Acesso -----------------------------------------------------------------
class Entrar(auth_views.LoginView):
    template_name = "registration/login.html"
    authentication_form = LoginForm
    redirect_authenticated_user = True

    def form_valid(self, form):
        resp = super().form_valid(form)
        S.sucesso_de_login(form.get_user(), request=self.request)
        return resp


class TrocarSenha(auth_views.PasswordChangeView):
    template_name = "registration/password_change_form.html"

    def get_success_url(self):
        return reverse("painel")

    def get_form_class(self):
        # no primeiro acesso a pessoa acabou de entrar com a senha provisória: não pede de novo
        if P.perfil(self.request.user).troca_senha:
            from django.contrib.auth.forms import SetPasswordForm
            return SetPasswordForm
        return super().get_form_class()

    def get_context_data(self, **kw):
        ctx = super().get_context_data(**kw)
        ctx["obrigatoria"] = P.perfil(self.request.user).troca_senha
        return ctx

    def form_valid(self, form):
        resp = super().form_valid(form)
        p = P.perfil(self.request.user)
        p.troca_senha = False
        p.save(update_fields=["troca_senha", "atualizado_em"])
        S.registrar("senha_trocada", self.request.user, self.request.user, request=self.request)
        messages.success(self.request, "Senha alterada com sucesso.")
        return resp


def identidade(request, qual):
    """Logotipo e assinatura da unidade (públicos: aparecem também na tela de login)."""
    inst = Instituicao.atual()
    arq = {"logo": inst.logo, "faixa": inst.faixa_unidade}.get(qual)
    if arq is None:
        raise Http404
    if arq:
        try:
            tipo = mimetypes.guess_type(arq.name)[0] or "application/octet-stream"
            r = FileResponse(arq.open("rb"), content_type=tipo)
            r["Cache-Control"] = "max-age=300"
            r["X-Content-Type-Options"] = "nosniff"
            return r
        except FileNotFoundError:
            pass
    padrao = {"logo": "ufcimg-marca.png", "faixa": "dgdi.png"}[qual]
    return FileResponse(open(settings.BASE_DIR / "static" / "img" / padrao, "rb"), content_type="image/png")


def erro_403(request, exception=None):
    if getattr(request, "user", None) and request.user.is_authenticated:
        S.registrar("acesso_negado", request.user, descricao=request.path[:200], request=request)
    return render(request, "403.html", {"mensagem": str(exception) if exception else ""}, status=403)


def erro_404(request, exception=None):
    return render(request, "404.html", status=404)


def _tem_vinculo_ativo():
    return Exists(VinculoSetor.objects.filter(usuario=OuterRef("pk"), fim__isnull=True))


# --- Painel e conta ----------------------------------------------------------
@login_required
def painel(request):
    ctx = {"papeis": P.papeis(request.user)}
    ctx.update(_resumo_relatorio(request.user))
    if P.e_admin(request.user):
        ctx["n_usuarios"] = User.objects.filter(is_active=True).count()
        ctx["n_setores"] = Setor.objects.filter(ativo=True).count()
        ctx["n_sem_setor"] = User.objects.filter(is_active=True).filter(~_tem_vinculo_ativo()).count()
        ctx["n_pendentes"] = Perfil.objects.filter(usuario__is_active=True, troca_senha=True).count()
        ctx["eventos"] = EventoAuditoria.objects.select_related("ator", "usuario_alvo", "setor")[:8]
    return render(request, "contas/painel.html", ctx)


def _resumo_relatorio(user):
    """Relatório atual e o trabalho do usuário nele (para a tela inicial)."""
    from relatorio import apresentacao as A
    from relatorio import consistencia
    from relatorio import fluxo as F
    from relatorio.calculo import Calculadora
    from relatorio.html_seguro import texto_puro
    from relatorio.models import Bloco, Secao
    from relatorio.views import ciclo_atual
    c = ciclo_atual()
    if c is None:
        return {}
    calc = Calculadora(c)
    pend = consistencia.verificar(c, calc)
    meus = set(P.setores_ativos(user).values_list("pk", flat=True))
    from relatorio.texto import contar_marcas
    escrito, marcas, com_texto, revisado = set(), {}, set(), set()
    for b in Bloco.objects.filter(secao__ciclo=c, tipo=Bloco.TEXTO).only("secao_id", "conteudo", "config",
                                                                         "atualizado_por_id"):
        com_texto.add(b.secao_id)
        marcas[b.secao_id] = marcas.get(b.secao_id, 0) + contar_marcas(b.conteudo)
        if texto_puro(b.conteudo).strip():
            escrito.add(b.secao_id)
            if b.atualizado_por_id:
                revisado.add(b.secao_id)
    # "texto revisado": alguém já trabalhou no texto deste ano e não ficou trecho marcado para atualizar
    a_revisar = {k for k in escrito if k not in revisado}
    escrito = {k for k in escrito if k in revisado and not marcas.get(k)}
    metas = {}
    for q in calc.quadros.values():
        if A.so_texto(q):
            f, t = A.progresso_quadro(calc, q)
            m = metas.setdefault(q.secao_id, [0, 0])
            m[0] += f
            m[1] += t
    minhas, aguardando = [], []
    f_tot = t_tot = 0
    geral = {"f": 0, "t": 0, "secoes": 0, "escritas": 0, "enviadas": 0, "aprovadas": 0}
    por_setor = {}
    from relatorio.pendentes import secoes_do_fluxo
    do_fluxo = set(secoes_do_fluxo(c).values_list("pk", flat=True))      # 2.22: a mesma base do Ler e do Word
    secoes = [x for x in c.secoes.prefetch_related("setores").select_related("pai") if x.pk in do_fluxo]
    secoes.sort(key=lambda x: ((x.pai.ordem if x.pai else x.ordem), 0 if x.pai is None else 1, x.ordem))
    for s in secoes:
        if s.situacao == Secao.ENVIADA:
            aguardando.append(s)
        f, t = A.progresso_secao(calc, s, numeros=True)
        for alvo in [geral] + [por_setor.setdefault(x.sigla, {"setor": x, "f": 0, "t": 0, "secoes": 0, "escritas": 0,
                                                              "enviadas": 0, "aprovadas": 0}) for x in s.setores.all()]:
            alvo["f"] += f
            alvo["t"] += t
            alvo["secoes"] += 1
            alvo["escritas"] += s.pk in escrito
            alvo["com_texto"] = alvo.get("com_texto", 0) + (s.pk in com_texto)
            alvo["marcas"] = alvo.get("marcas", 0) + marcas.get(s.pk, 0)
            alvo["enviadas"] += s.situacao in (Secao.ENVIADA, Secao.APROVADA)
            alvo["aprovadas"] += s.situacao == Secao.APROVADA
        if not (meus & {x.pk for x in s.setores.all()}):
            continue
        f_tot, t_tot = f_tot + f, t_tot + t
        ps = [p for p in pend if p.quadro.secao_id == s.pk]
        minhas.append({"s": s, "pct": A.percentual(f, t), "tem_dados": t > 0, "escrito": s.pk in escrito,
                       "a_revisar": s.pk in a_revisar, "metas": metas.get(s.pk),
                       "marcas": marcas.get(s.pk, 0), "tem_texto": s.pk in com_texto,
                       "pode": F.pode_editar_texto(user, s), "acoes": F.acoes_possiveis(user, s),
                       **consistencia.resumo(ps)})
    entregues = sum(1 for m in minhas if m["s"].situacao in (Secao.ENVIADA, Secao.APROVADA))
    # prazo e seções paradas (para o Editor-chefe achar o que está atrasado)
    from datetime import date

    from django.db.models import Max

    from relatorio.models import Valor
    hoje = date.today()
    dias = (c.prazo - hoje).days if c.prazo else None
    ultima = {}
    for sid, quando in Bloco.objects.filter(secao__ciclo=c, atualizado_por__isnull=False).values_list(
            "secao_id").annotate(m=Max("atualizado_em")):      # só o que alguém mexeu (não a preparação do sistema)
        ultima[sid] = quando
    for sid, quando in Valor.objects.filter(linha__quadro__ciclo=c, atualizado_por__isnull=False).values_list(
            "linha__quadro__secao_id").annotate(m=Max("atualizado_em")):
        if quando and (sid not in ultima or not ultima[sid] or quando > ultima[sid]):
            ultima[sid] = quando
    paradas = []
    if P.e_master(user) or P.e_admin(user):
        for s in secoes:
            if s.situacao in (Secao.ENVIADA, Secao.APROVADA) or not s.setores.all():
                continue
            paradas.append({"s": s, "ultima": ultima.get(s.pk), "setores": list(s.setores.all()),
                            "atrasada": dias is not None and dias < 0})
        paradas.sort(key=lambda d: (d["ultima"] is not None, d["ultima"] or 0))
    # 2.22: a mesma conta do que falta em todas as telas (relatorio/pendentes.py)
    from relatorio.pendentes import a_preencher
    conta_pend = a_preencher(user, c, calc, pend)
    for m in minhas:
        m["ultima"] = ultima.get(m["s"].pk)
        m["falta"] = conta_pend["por_secao"].get(m["s"].pk, 0)
    from relatorio.pendentes import por_setor as falta_por_setor
    faltas = falta_por_setor(c, calc, pend) if (P.e_master(user) or P.e_admin(user)) else {}
    for d in [geral] + list(por_setor.values()):
        d["pct"] = A.percentual(d["f"], d["t"])
        if "setor" in d:
            d["falta"] = faltas.get(d["setor"].sigla, 0)
    acompanha = P.e_master(user) or P.e_admin(user)
    return {"ciclo": c, "minhas_secoes": minhas, "resumo_ciclo": consistencia.resumo(pend),
            "pct_meus": A.percentual(f_tot, t_tot), "n_escritas": sum(1 for m in minhas if m["escrito"]),
            "n_com_texto": sum(1 for m in minhas if m["tem_texto"]),
            "n_marcas": sum(m["marcas"] for m in minhas),
            "n_entregues": entregues, "aguardando": aguardando if P.e_master(user) else [],
            "falta_total": conta_pend["total"], "conta_pend": conta_pend,
            "primeira_minha": minhas[0]["s"].chave if minhas else "",
            "andamento": geral if acompanha else None,
            "prazo_dias": dias, "paradas": paradas[:12], "n_paradas": len(paradas),
            "n_atrasadas": sum(1 for d in paradas if d["atrasada"]),
            "por_setor": sorted(por_setor.values(), key=lambda d: d["setor"].sigla) if acompanha else []}


@login_required
def conta(request):
    vinculos = VinculoSetor.objects.filter(usuario=request.user).select_related("setor")
    return render(request, "contas/conta.html", {"vinculos": vinculos, "papeis": P.papeis(request.user)})


# --- Usuários ------------------------------------------------------------------
def _situacao(u):
    p = getattr(u, "perfil_sirg", None)
    if not u.is_active:
        return ("inativo", "secondary")
    if p and p.bloqueado:
        return ("bloqueado", "danger")
    if p and p.troca_senha:
        return ("aguardando 1º acesso", "warning")
    return ("ativo", "success")


@login_required
@P.admin_obrigatorio
def usuarios(request):
    q = request.GET.get("q", "").strip()
    setor = request.GET.get("setor", "")
    perfil = request.GET.get("perfil", "")
    situacao = request.GET.get("situacao", "ativos")
    vinc_ativos = Prefetch("vinculos_setor", queryset=VinculoSetor.objects.filter(fim__isnull=True)
                           .select_related("setor"), to_attr="vinculos_ativos")
    qs = User.objects.select_related("perfil_sirg").prefetch_related(vinc_ativos).order_by("first_name", "username")
    if q:
        qs = qs.filter(Q(username__icontains=q) | Q(first_name__icontains=q) | Q(last_name__icontains=q)
                       | Q(email__icontains=q))
    if setor == "sem":
        qs = qs.filter(~_tem_vinculo_ativo())
    elif setor:
        qs = qs.filter(vinculos_setor__setor__sigla=setor, vinculos_setor__fim__isnull=True)
    if perfil == "admin":
        qs = qs.filter(Q(perfil_sirg__e_admin=True) | Q(is_superuser=True))
    elif perfil == "master":
        qs = qs.filter(perfil_sirg__e_master=True)
    if situacao == "ativos":
        qs = qs.filter(is_active=True)
    elif situacao == "inativos":
        qs = qs.filter(is_active=False)
    elif situacao == "pendentes":
        qs = qs.filter(is_active=True, perfil_sirg__troca_senha=True)
    qs = qs.distinct()
    pag = Paginator(qs, 50).get_page(request.GET.get("pagina"))
    linhas = [(u, _situacao(u)) for u in pag]
    params = urlencode({k: v for k, v in request.GET.items() if k != "pagina"})
    return render(request, "contas/usuarios.html", {
        "linhas": linhas, "pag": pag, "q": q, "setor_sel": setor, "perfil_sel": perfil, "situacao_sel": situacao,
        "setores": Setor.objects.all(), "params": params, "total": qs.count()})


@login_required
@P.admin_obrigatorio
def usuario_novo(request):
    form = UsuarioForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        u, senha = S.criar_usuario(login=d["login"], nome=d["nome"], email=d["email"], e_admin=d["e_admin"],
                                   e_master=d["e_master"], setores=d["setores"], ator=request.user, request=request,
                                   e_diagramacao=d["e_diagramacao"])
        if d.get("observacao"):
            Perfil.objects.filter(usuario=u).update(observacao=d["observacao"])
        return render(request, "contas/senha_provisoria.html", {"alvo": u, "senha": senha, "novo": True})
    return render(request, "contas/usuario_form.html", {"form": form, "novo": True})


@login_required
@P.admin_obrigatorio
def usuario(request, pk):
    u = get_object_or_404(User.objects.select_related("perfil_sirg"), pk=pk)
    p = S.obter_perfil(u)
    inicial = {"nome": u.get_full_name(), "login": u.username, "email": u.email, "e_admin": p.e_admin or u.is_superuser,
               "e_master": p.e_master, "e_diagramacao": p.e_diagramacao, "observacao": p.observacao,
               "setores": Setor.objects.filter(vinculos__usuario=u, vinculos__fim__isnull=True)}
    form = UsuarioForm(request.POST or None, initial=inicial, usuario=u)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        mudou = S.atualizar_usuario(u, nome=d["nome"], email=d["email"], e_admin=d["e_admin"] or u.is_superuser,
                                    e_master=d["e_master"], observacao=d["observacao"], ator=request.user,
                                    request=request, e_diagramacao=d["e_diagramacao"])
        inc, enc = S.definir_setores(u, d["setores"], ator=request.user, request=request)
        partes = []
        if inc:
            partes.append("entrou em " + ", ".join(s.sigla for s in inc))
        if enc:
            partes.append("saiu de " + ", ".join(s.sigla for s in enc))
        if mudou:
            partes.append("dados atualizados")
        messages.success(request, f"{u.get_full_name() or u.username}: " + ("; ".join(partes) if partes
                                                                             else "nada foi alterado") + ".")
        return redirect("usuario", pk=u.pk)
    vinculos = VinculoSetor.objects.filter(usuario=u).select_related("setor", "incluido_por", "encerrado_por")
    eventos = EventoAuditoria.objects.filter(Q(usuario_alvo=u) | Q(ator=u)).select_related(
        "ator", "usuario_alvo", "setor")[:30]
    return render(request, "contas/usuario_form.html", {
        "form": form, "alvo": u, "perfil": p, "vinculos": vinculos, "eventos": eventos,
        "situacao": _situacao(u), "e_voce": u == request.user})


@login_required
@P.admin_obrigatorio
@require_POST
def usuario_acao(request, pk, acao):
    u = get_object_or_404(User, pk=pk)
    nome = u.get_full_name() or u.username
    if acao == "senha":
        senha = S.redefinir_senha(u, ator=request.user, request=request)
        return render(request, "contas/senha_provisoria.html", {"alvo": u, "senha": senha, "novo": False})
    if acao == "desbloquear":
        S.desbloquear(u, ator=request.user, request=request)
        messages.success(request, f"{nome} foi desbloqueado(a).")
    elif acao == "desativar":
        if u == request.user:
            messages.error(request, "Você não pode desativar o seu próprio usuário.")
        elif P.e_admin(u) and not S.pode_remover_admin(u):
            messages.error(request, "Este é o único administrador ativo: a plataforma ficaria sem administrador.")
        else:
            S.ativar(u, False, ator=request.user, request=request)
            messages.success(request, f"{nome} foi desativado(a). Os vínculos com setores foram encerrados; "
                                      f"o histórico continua registrado.")
    elif acao == "reativar":
        S.ativar(u, True, ator=request.user, request=request)
        messages.success(request, f"{nome} foi reativado(a). Vincule-o(a) aos setores, se for o caso.")
    else:
        raise Http404
    return redirect("usuario", pk=u.pk)


# --- Setores -------------------------------------------------------------------
@login_required
def setores(request):
    """Todos podem consultar os setores e seus membros; só administradores alteram."""
    qs = Setor.objects.annotate(n_membros=Count("vinculos", filter=Q(vinculos__fim__isnull=True,
                                                                     vinculos__usuario__is_active=True)))
    if request.GET.get("inativos") != "1":
        qs = qs.filter(ativo=True)
    return render(request, "contas/setores.html", {"setores": qs, "mostrar_inativos": request.GET.get("inativos") == "1",
                                                   **_da_montagem(request)})


def _da_montagem(request):
    """Setores abertos pelo passo 1 de "Montar o relatório" (?montagem=ANO): a tela mostra a barra dos passos
    e os links internos levam o parâmetro adiante (2.21)."""
    from relatorio.models import Ciclo
    ano = request.GET.get("montagem") or request.POST.get("montagem") or ""
    c = Ciclo.objects.filter(ano=ano).first() if ano.isdigit() else None
    return {"ciclo_montagem": c, "q_montagem": f"montagem={c.ano}" if c else ""}


@login_required
def setor(request, pk):
    s = get_object_or_404(Setor, pk=pk)
    form = None
    if P.e_admin(request.user):
        form = SetorForm(request.POST or None, instance=s)
        if request.method == "POST" and form.is_valid():
            mudou = form.changed_data
            form.save()
            if mudou:
                S.registrar("setor_alterado", request.user, setor=s, descricao=", ".join(mudou), request=request)
            messages.success(request, f"Setor {s.sigla} salvo.")
            m = _da_montagem(request)["q_montagem"]
            return redirect(reverse("setor", args=[s.pk]) + (f"?{m}" if m else ""))
    vinculos = VinculoSetor.objects.filter(setor=s).select_related("usuario", "incluido_por", "encerrado_por")
    return render(request, "contas/setor.html", {"setor": s, "form": form, "vinculos": vinculos,
                                                 "membros": [v for v in vinculos if v.ativo and v.usuario.is_active],
                                                 **_da_montagem(request)})


@login_required
@P.admin_obrigatorio
def setor_novo(request):
    form = SetorForm(request.POST or None, initial={"ativo": True, "ordem": (Setor.objects.count() + 1) * 10,
                                                    "sigla": (request.GET.get("sigla") or "")[:30]})
    seguinte = request.POST.get("next") or request.GET.get("next") or ""
    if not url_has_allowed_host_and_scheme(seguinte, allowed_hosts={request.get_host()},
                                           require_https=request.is_secure()):
        seguinte = ""
    if request.method == "POST" and form.is_valid():
        s = form.save()
        S.registrar("setor_criado", request.user, setor=s, descricao=s.rotulo, request=request)
        # 2.19: seções da lista colada (Montar o relatório) que citaram esta sigla antes de ela existir
        pedidos = request.session.get("setores_pedidos", {})
        pks = pedidos.pop(s.sigla.upper(), [])
        n = 0
        if pks:
            from relatorio.models import Secao
            for sec in Secao.objects.filter(pk__in=pks):
                sec.setores.add(s)
                n += 1
            request.session["setores_pedidos"] = pedidos
        messages.success(request, f"Setor {s.sigla} criado"
                         + (f" e incluído em {n} {'seção' if n == 1 else 'seções'}" if n else "") + "."
                         + (" Agora cadastre as pessoas dele em Usuários." if seguinte else ""))
        return redirect(seguinte or "setor", **({} if seguinte else {"pk": s.pk}))
    return render(request, "contas/setor.html", {"form": form, "novo": True, "next": seguinte})


# --- Instituição e auditoria ------------------------------------------------------
@login_required
@P.admin_obrigatorio
def instituicao(request):
    inst = Instituicao.atual()
    form = InstituicaoForm(request.POST or None, request.FILES or None, instance=inst)
    if request.method == "POST":
        if request.POST.get("restaurar") in ("logo", "faixa_unidade"):
            campo = request.POST["restaurar"]
            getattr(inst, campo).delete(save=False)
            setattr(inst, campo, "")
            inst.save()
            S.registrar("instituicao_alterada", request.user, descricao=f"{campo} restaurado ao padrão",
                        request=request)
            messages.success(request, "Imagem padrão restaurada.")
            return redirect("instituicao")
        if form.is_valid():
            mudou = form.changed_data
            form.save()
            if mudou:
                S.registrar("instituicao_alterada", request.user, descricao=", ".join(mudou), request=request)
            messages.success(request, "Dados da instituição salvos.")
            return redirect("instituicao")
    return render(request, "contas/instituicao.html", {"form": form, "inst": inst})


@login_required
@P.admin_obrigatorio
def auditoria(request):
    qs = EventoAuditoria.objects.select_related("ator", "usuario_alvo", "setor")
    acao = request.GET.get("acao", "")
    usuario = request.GET.get("usuario", "").strip()
    if acao:
        qs = qs.filter(acao=acao)
    if usuario:
        qs = qs.filter(Q(ator__username__icontains=usuario) | Q(usuario_alvo__username__icontains=usuario)
                       | Q(ator__first_name__icontains=usuario) | Q(usuario_alvo__first_name__icontains=usuario))
    pag = Paginator(qs, 50).get_page(request.GET.get("pagina"))
    params = urlencode({k: v for k, v in request.GET.items() if k != "pagina"})
    return render(request, "contas/auditoria.html", {"pag": pag, "acoes": EventoAuditoria.ACOES, "acao_sel": acao,
                                                     "usuario": usuario, "params": params})


@login_required
def ajuda(request):
    """Manual de uso (docs/MANUAL.md), com sumário lateral."""
    import markdown
    from django.utils.safestring import mark_safe
    arquivo = settings.BASE_DIR / "docs" / "MANUAL.md"
    try:
        texto = arquivo.read_text(encoding="utf-8")
    except OSError:
        raise Http404("O manual não foi encontrado.")
    md = markdown.Markdown(extensions=["tables", "toc", "sane_lists"],
                           extension_configs={"toc": {"toc_depth": "2-2", "permalink": False}})
    html = md.convert(texto)
    titulo = texto.splitlines()[0].lstrip("# ").strip() if texto else "Manual"
    corpo = html.split("</h1>", 1)[-1]
    # o arquivo é parte da plataforma (não vem de usuários); mesmo assim, nada de HTML cru no .md
    return render(request, "contas/ajuda.html", {"titulo": titulo, "conteudo": mark_safe(corpo),
                                                 "sumario": md.toc_tokens})


def implantacoes(limite=8):
    """Últimas instalações feitas pelo implantador automático (Git), gravadas em dados/implantacao.json."""
    import json
    arq = settings.DADOS_DIR / "implantacao.json"
    try:
        dados = json.loads(arq.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return []
    lista = dados if isinstance(dados, list) else [dados]
    return [x for x in lista if isinstance(x, dict)][-limite:][::-1]


def _ler_json(nome):
    import json
    try:
        d = json.loads((settings.DADOS_DIR / nome).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) else None


def envio_para_producao():
    """Na homologação: o que está instalado aqui, o que está na produção e se dá para enviar.

    O botão "Enviar para a produção" só grava dados/pedido_prd.json. Quem instala é o implantador do PC
    (implantacao/git/implantador.ps1), que confere de novo tudo o que está aqui antes de mexer na produção.
    """
    if settings.SIRG_AMBIENTE != "hml":
        return None
    hml = next((i for i in implantacoes(30) if i.get("alvo") == "hml" and i.get("ok") and i.get("commit")), None)
    prd = _ler_json("producao.json") or {}
    pedido = _ler_json("pedido_prd.json")
    motivo = ""
    if pedido:
        motivo = "Já existe um pedido aguardando o implantador (em até 5 minutos)."
    elif not hml:
        motivo = "Ainda não há instalação automática registrada nesta homologação."
    elif settings.SIRG_VERSAO != (hml.get("versao") or settings.SIRG_VERSAO):
        motivo = "A homologação está sendo atualizada. Recarregue a página em alguns minutos."
    elif prd.get("commit") and prd.get("commit") == hml.get("commit"):
        motivo = "A produção já está com este código."
    elif prd.get("versao") and prd.get("versao") == settings.SIRG_VERSAO:
        motivo = (f"A versão {settings.SIRG_VERSAO} já está na produção. Antes de enviar, suba a SIRG_VERSAO "
                  "(config/settings.py) e acrescente a versão em VERSOES.")
    return {"hml": hml, "prd": prd, "pedido": pedido, "motivo": motivo, "pode": not motivo}


@login_required
def sobre(request):
    """Informações sobre o sistema: o que é, quem desenvolveu, versão atual e histórico de versões."""
    ver_implantacao = P.e_master(request.user) or P.e_admin(request.user)
    return render(request, "contas/sobre.html", {
        "versoes": VERSOES, "implantacoes": implantacoes() if ver_implantacao else [],
        "codigo": next((i.get("commit") for i in implantacoes(30) if i.get("alvo") == settings.SIRG_AMBIENTE
                        and i.get("ok")), "") if ver_implantacao else "",
        "envio": envio_para_producao() if ver_implantacao else None})


@login_required
@require_POST
def enviar_producao(request):
    """Homologação: pede ao implantador do PC que instale na produção o código que está aqui."""
    import json

    from django.utils import timezone
    if not (P.e_master(request.user) or P.e_admin(request.user)):
        raise PermissionDenied
    envio = envio_para_producao()
    if envio is None:
        raise Http404
    if not envio["pode"]:
        messages.error(request, envio["motivo"])
    elif request.POST.get("confirmacao", "").strip() != settings.SIRG_VERSAO:
        messages.error(request, f"Para confirmar, digite a versão ({settings.SIRG_VERSAO}).")
    else:
        quem = request.user.get_full_name() or request.user.username
        (settings.DADOS_DIR / "pedido_prd.json").write_text(json.dumps({
            "commit": envio["hml"]["commit"], "versao": settings.SIRG_VERSAO, "quem": quem,
            "usuario": request.user.username, "quando": timezone.localtime().strftime("%d/%m/%Y %H:%M")},
            ensure_ascii=False), encoding="utf-8")
        logging.getLogger("sirg").warning("Pedido de envio para a produção: versão %s, código %s, por %s",
                                          settings.SIRG_VERSAO, envio["hml"]["commit"][:8], request.user.username)
        messages.success(request, f"Pedido enviado: a versão {settings.SIRG_VERSAO} vai para a produção em até "
                                  "5 minutos, com backup antes. O resultado aparece aqui, nas instalações.")
    return redirect("sobre")


# Histórico de versões mostrado na tela "Sobre" (a mais recente primeiro).
VERSOES = [
    ("2.25", "dezembro de 2026", [
        "Fundo da página: o bloco de imagem, de gráfico ou de tabela apaga do fundo a área que ocupa. A foto ou o gráfico do PDF some por baixo do bloco e acompanha o bloco quando ele é movido, redimensionado ou apagado. O que não tem bloco por cima continua no fundo, fixo. A opção Apagar o fundo por baixo vem marcada no bloco novo e pode ser desmarcada. Blocos de antes desta versão não mudam.",
        "Texto curto: novo tipo de bloco no editor (e opção nos blocos de texto que já existem). Fica numa linha só e não passa do máximo de caracteres (60, se não for definido outro). Enter não quebra a linha, e o texto colado vem sem quebras e cortado no máximo.",
        "Tabela com texto e células mescladas: nova tela Mesclar células e larguras, aberta pela estrutura do quadro ou pelo bloco de tabela no editor. Arraste sobre as células e clique em Mesclar. A tela também define a largura de cada coluna, o máximo de caracteres das células de texto e o título da coluna dos rótulos. No Relatório, quem preenche clica na célula de texto e escreve ali mesmo, na página. A célula mesclada é escrita uma vez só, e as células cobertas não contam como a preencher. O Word sai com as mesmas mesclas e larguras.",
        "Célula de texto de tabela aceita até 5.000 caracteres (antes, o que passava de 500 era cortado sem aviso). O tipo Texto curto dos quadros passou a se chamar Texto.",
    ]),
    ("2.24", "novembro de 2026", [
        "Editor de páginas: o texto do PDF que ainda não virou bloco fica onde está no PDF. Antes, cada linha de notas de rodapé, endereços, rótulos de figuras e títulos de duas linhas descia um pouco mais que a anterior, saía da página ou ficava por cima do rodapé e das caixas vizinhas; e rótulos curtos (\"Conselho Diretor\", \"Direção-Geral\") quebravam em duas linhas.",
        "Fundo da página: novo botão Fundo (tecla F) no editor. Arraste sobre a página para marcar uma área e escolha Apagar do fundo (cobre com a cor em volta: traços de grifo, sublinhados de link, logos antigos) ou Manter o texto do PDF no fundo (devolve o texto à área, como imagem, e o tira da lista de texto do PDF: organogramas, cadeias de valor e figuras cujo texto não muda). A imagem original não muda; cada ajuste pode ser desfeito pelo painel.",
    ]),
    ("2.23", "novembro de 2026", [
        "Seções: a lista colada aceita a página em que cada seção começa, como no sumário do PDF (\"Título ...... 51\", \"| p. 51\" ou \"Título, p. 51\"). Antes de gravar, o botão Conferir mostra o que vai ser criado ou atualizado, com setores e páginas, e os avisos. Título que já existe é atualizado (setores e página), não duplicado.",
        "Página prevista: antes de importar o PDF, a tela de Seções guarda a página em que cada seção começa (também no lápis da seção). A conferência da importação já vem com essas páginas e avisa quando o título foi achado em outra. Depois de aplicar o PDF, a lista com páginas passa as páginas para a seção certa, e a conferência mostra \"hoje: p. …\" antes de gravar.",
        "Relatório: ao clicar num número de outro setor, aparece de onde ele vem e quem preenche; o aviso de leitura diz de quem é a seção e aparece uma vez por seção; trecho concluído explica como reabrir. Com a caixa de preencher um número aberta, a barra do trecho sai da frente.",
        "Início do Editor-chefe: coluna A preencher por setor, com o mesmo número que o setor vê, e link para o que falta. Itens do sumário com altura mínima de 24 px (WCAG 2.5.8).",
    ]),
    ("2.22", "novembro de 2026", [
        "Revisão de usabilidade e acessibilidade (heurísticas de Nielsen e WCAG 2.2 AA): o que falta preencher é contado do mesmo jeito em todas as telas (Início, Relatório, O que falta, Quadros de números e Baixar em Word): números das tabelas, metas do PDI, xxxxx do texto e blocos vazios. O botão Faltam leva também às metas do PDI. As seções enviadas e aprovadas têm a mesma base no Início, no Ler e no Word.",
        "Relatório: os xxxxx e os blocos das seções de outros setores ficam em cinza, sem a barra colorida; o destaque amarelo fica só no que a pessoa preenche. O motivo de o envio estar bloqueado aparece escrito ao lado do botão. A barra do trecho (Concluí, Versões) não cobre mais o texto do bloco vizinho. O bloco cujo texto passou do espaço da página fica com contorno vermelho e aviso. \"Desfazer\" da conclusão passou a se chamar \"Reabrir o trecho\".",
        "Editor-chefe: botão Reabrir na faixa da seção aprovada, no Relatório; o envio feito por ele aparece como \"Enviar pelo setor\"; o controle de alterações mostra \"ligado\" ou \"desligado\".",
        "Nomes iguais ao menu: Quadros de números, Baixar em Word (com a descrição do Word no formato das páginas), Conferência dos números e Relatórios (anos), sem \"ciclo\" nas telas. Passo 8 da montagem: Situação e prazo. Plurais sem parênteses (\"3 blocos\", não \"bloco(s)\"). Editor de páginas: atalhos num botão só e o estado dos botões Guias, Texto do PDF e Encaixar visível.",
        "Acessibilidade: os gráficos têm texto alternativo com o título e os valores; os xxxxx e os números das tabelas são botões para o leitor de tela; os botões Dados dizem de qual gráfico são; a dica \"?\" da seção abre também pelo teclado e no toque; contraste corrigido no texto branco das menções ao CEFET-MG e nos botões cinza; o aviso no canto tem o X visível e fica na tela o tempo de ler.",
    ]),
    ("2.21", "novembro de 2026", [
        "Montar o relatório: as oito telas dos passos têm a mesma barra no alto, com a volta para a lista de passos, a indicação \"Passo N de 8\" e os botões do passo anterior e do próximo. Setores, Importar o PDF e Atributos dos blocos, que voltavam para lugares diferentes, agora voltam para a montagem.",
        "Blocos feitos pela pessoa: ao aplicar o PDF, o padrão passa a ser criar só as páginas. No editor, o texto do PDF aparece por cima do fundo (botão Texto do PDF ou tecla T); clicar num texto cria o bloco do tamanho certo, e a pessoa escolhe se o setor escreve (o texto do PDF fica como referência) ou se fica fixo. Shift+clique junta vários textos; desenhar uma área leva os textos de dentro e serve também para imagens e gráficos. \"Deixar como texto fixo\" resolve páginas que não mudam. A sugestão automática de antes continua como opção.",
        "Seções: depois de aplicar o PDF, a tela de Seções mostra a página em que cada seção começa e deixa corrigir. As páginas e os blocos passam para a seção certa; blocos que alguém pôs em outra seção ficam onde estão.",
        "Guias: criar, mudar e apagar guias pelo painel do editor, digitando a posição, sem precisar arrastar da régua; o painel mostra a grade do relatório e avisa quando ela ainda não foi definida; ao arrastar, a posição aparece ao lado da guia.",
        "Os arquivos de tela (JavaScript e CSS) passam a levar a data do arquivo no endereço, para o navegador e o Cloudflare não usarem uma cópia antiga depois de uma atualização. Era o que fazia as guias parecerem não funcionar logo depois da 2.20.",
    ]),
    ("2.20", "novembro de 2026", [
        "Grade das páginas: em Padrão de design, o relatório ganha margens, colunas e medianiz. No editor de páginas, a grade aparece por cima e o bloco encaixa nela ao ser desenhado, movido ou redimensionado (Alt solta livre).",
        "Guias da página: arraste a partir da régua para criar guias só daquela página, para as exceções também ficarem alinhadas. Clique na guia para digitar a posição; arraste para fora da página para apagar; copie as guias para outras páginas.",
        "Blocos fora da grade e das guias ganham uma marca laranja, com o botão Ajustar à grade. Nada se move sozinho quando a grade muda. O botão Guias (ou a tecla G) mostra e esconde a grade.",
    ]),
    ("2.19", "novembro de 2026", [
        "Montar o relatório começa por Setores e pessoas: conferir os setores (que valem para todos os anos) e ver quais não têm ninguém cadastrado, antes de criar as seções.",
        "Na tela de seções, uma sigla da lista colada que ainda não existe ganha o botão para criar o setor, que volta para as seções depois.",
    ]),
    ("2.18", "novembro de 2026", [
        "Montar o relatório: o administrador monta o relatório do ano numa tela só, em passos (seções, PDF diagramado, blocos, atributos, quadros, PDF do ano anterior e abertura da coleta), cada um com a situação e o botão para a tela certa.",
        "Seções: tela própria para criar, ordenar e editar capítulos e seções com os setores, inclusive colando uma lista (o sumário do PDF).",
        "Importação do PDF: antes de aplicar, o administrador confere e corrige a página em que começa cada seção (o sistema sugere, sem IA) e marca as seções de conteúdo fixo.",
        "Blocos vazios: os parágrafos do PDF viram blocos vazios para os setores escreverem, com o texto antigo como consulta (botão “Ano anterior”) e o tamanho sugerindo o mínimo e o máximo; títulos e textos curtos ficam como texto fixo do modelo (só o Editor-chefe altera). O bloco vazio pode aparecer em branco, com a orientação, com lorem ipsum ou com “xxx”.",
        "Editor de blocos: Shift+arrastar seleciona uma área; apagar vários de uma vez; liberar um texto fixo para o setor; textos fixos com número do ano anterior ficam em laranja.",
        "Quadros de números criados por uma tela simples (linhas e colunas, sem fórmulas), com os anos anteriores já travados; o primeiro preenchimento do histórico não pede justificativa.",
        "PDF do relatório anterior enviado pela tela, para consulta dos setores.",
        "O envio ao Editor-chefe exige que não haja bloco vazio (nos relatórios montados a partir do PDF).",
        "O administrador escolhe qual relatório o menu abre para todos; na homologação, um relatório pode ser excluído para recomeçar do zero.",
        "A preparação automática de cada instalação não cria, não altera e não apaga mais os relatórios montados pela tela.",
    ]),
    ("2.17", "novembro de 2026", [
        "O papel “Master” passou a se chamar “Editor-chefe” em todas as telas, mensagens e no manual (as permissões não mudaram).",
        "Menu do alto sempre inteiro na tela: para o administrador, abre em duas colunas em telas largas; em telas baixas, rola e o “Sair” fica sempre à vista.",
    ]),
    ("2.16", "novembro de 2026", [
        "Editor de blocos: o administrador importa o PDF diagramado do ano dentro do sistema (fundo das páginas e caixas de texto) e, na própria página, desenha, move, redimensiona, junta e apaga blocos (texto, gráfico, tabela e imagem), sem depender de desenvolvedor.",
        "Atributos do bloco: setor responsável, descrição do conteúdo esperado, mínimo e máximo de caracteres, com contador e aviso; a cor do bloco segue o setor e as orientações aparecem dentro dos blocos vazios.",
        "Reimportação: se o PDF mudar depois que os setores começaram a escrever, o sistema troca o fundo e reposiciona os blocos sem alterar o texto já escrito.",
        "Em cada trecho: Concluí/Desfazer, navegação entre os trechos pendentes, versões anteriores com opção de voltar, e bloco de imagem inserido pelo setor responsável (com texto alternativo).",
        "Padrão de design: fonte, tamanho e espaçamentos do texto, escolhidos pelo Editor-chefe ou pela diagramação.",
    ]),
    ("2.15", "novembro de 2026", [
        "Enviar para a produção pela homologação: na tela Sobre da homologação, o Editor-chefe ou o administrador confere a versão e clica em “Enviar para a produção”. Em até 5 minutos o PC instala na produção exatamente o código testado na homologação, com backup antes, e o resultado aparece na própria tela.",
        "Tela Sobre: mostra a versão que está na produção e quem pediu cada envio.",
    ]),
    ("2.14.1", "novembro de 2026", [
        "Implantação pelo Git: o código fica num repositório; a homologação se atualiza sozinha quando há código novo aprovado nos testes, e a produção quando sai uma versão marcada (tag), depois de passar pela homologação.",
        "Tela Sobre: para o Editor-chefe e o administrador, mostra o código instalado (commit) e o resultado das últimas instalações automáticas.",
    ]),
    ("2.14", "novembro de 2026", [
        "Gráficos nas páginas: ao preencher os dados, o gráfico se redesenha no mesmo lugar e do mesmo tamanho (antes, voltava no formato antigo, por cima da página).",
        "Painéis que no PDF eram imagem agora são editáveis no lugar: Ouvidoria (tipos e situação das manifestações, resolutividade, rankings por assunto e subassunto como gráficos), painel da LAI, PGEN, gestão de riscos, integridade, principais despesas de investimento, custos e a matriz SWOT.",
        "Word no formato das páginas do RG: cada página do mesmo tamanho, com o fundo e cada caixa de texto, gráfico e tabela no lugar (caixas de texto editáveis no Word).",
        "Faltam N: leva também aos totais e às tabelas da seção que não aparecem nas páginas; conta só o que a pessoa preenche. Números em milhões (R$ 5,82 milhões) são digitados em milhões.",
        "Correções encontradas preenchendo o relatório inteiro pela tela: tabelas maiores que a área, travamento ao abrir dados de outro setor, campos de texto das metas aparecendo como xxxxx.",
    ]),
    ("2.13", "novembro de 2026", [
        "O relatório agora são as páginas do RG 2025 publicado, com a mesma diagramação (cores, fotos, caixas, fontes e posições). Os números a atualizar aparecem como xxxxx, no lugar exato de cada um.",
        "Os gráficos ficam no mesmo lugar da página e são desenhados com os dados da plataforma, já com 2026: clicar no gráfico abre a tabela ao lado.",
        "Cada caixa de texto da página se altera ali mesmo, com o controle de alterações e os comentários. Os números das tabelas citados no texto vêm ligados aos quadros.",
        "Ver como fica: imprimir gera o PDF com as páginas no tamanho do RG.",
    ]),
    ("2.12", "novembro de 2026", [
        "Uma tela só para preencher, escrever e ler: o relatório aparece como o RG 2025 publicado e os números a atualizar vêm como xxxxx; clicar no xxxxx abre o campo para digitar o valor de 2026.",
        "Gráficos e tabelas: o botão “Dados” abre a tabela ao lado do texto; digitado o número de 2026, o gráfico se atualiza na hora.",
        "Botão “Faltam N” leva de um número em branco ao próximo; cada seção mostra quantos faltam e o link para a página do RG 2025 em PDF.",
        "Sem menu lateral: um único menu no alto da tela. Menos texto de orientação na tela.",
        "Os setores editam só o texto que já está no relatório, sempre com o controle de alterações ligado; o Editor-chefe aceita ou recusa. Novos trechos e imagens ficam com o Editor-chefe.",
        "Apêndice trocado pela planilha “Acompanhamento das metas do PDI 2023-2027” (41 metas): cada unidade líder informa situação, justificativa e evidência; o Editor-chefe baixa a planilha preenchida.",
        "Paletas de cores editáveis pela diagramação: criar, importar (.ase, .gpl ou códigos), reordenar, baixar em .ase e escolher a paleta em uso. Novo perfil “Diagramação”.",
        "Ambiente de homologação (porta 8003, faixa laranja) e os instaladores instalar_hml.bat e subir_prd.bat, que leem o pacote .zip direto, sem extrair.",
    ]),
    ("2.11", "novembro de 2026", [
        "Controle de alterações como no Word, em Escrever o relatório: com o botão “Controlar alterações” ligado, o que se digita fica sublinhado em verde e o que se apaga fica riscado, com o nome de quem fez e a hora.",
        "Cada alteração é aceita ou recusada separadamente: clicando nela no texto ou no novo painel de revisão, que lista as alterações por seção, com “Aceitar as N” e “Recusar” da seção inteira.",
        "Comentários presos a um trecho selecionado (marcado em amarelo), com respostas, resolver e reabrir. Quem não escreve a seção também comenta.",
        "Ler o relatório, o Word e o pacote da diagramação levam só o que foi aceito; as alterações pendentes aparecem em O que falta.",
        "O setor aceita ou recusa as alterações do Editor-chefe antes de enviar; o Editor-chefe só aprova a seção sem alterações pendentes.",
        "O modo “Sugerir” do Editor-chefe (sugestão do trecho inteiro) deu lugar ao controle de alterações, que já começa ligado para o Editor-chefe.",
        "Números, imagens e texto colado entram marcados; “Limpar formatação” não apaga as marcas.",
    ]),
    ("2.10", "novembro de 2026", [
        "Correções da auditoria independente de dados e lógica (591 valores conferidos com o RG 2025, sem divergência).",
        "Atualizar não desfaz mais o que o Editor-chefe ajustou: nomes e fórmulas de linhas, regras apagadas e tabelas/gráficos acrescentados ficam como estão.",
        "Total de uma tabela em branco enquanto falta alguma parcela do ano (antes saía uma soma parcial).",
        "Valor digitado diferente do automático passa a impedir o envio até alguém escolher “corrigir” ou “ignorar”.",
        "Regras de mobilidade internacional conferem o ano do relatório (antes olhavam o ano anterior).",
        "Execução orçamentária: Empenhado ≤ dotação, Liquidado ≤ empenhado e Pago ≤ liquidado conferidos em cada grupo de despesa.",
        "Novas conferências: conceitos da CPA × notas da graduação, cursos de pós × Pós-graduação em números, LAI somando 100%, cursos de extensão × natureza das ações.",
        "Números em milhões no texto (ex.: “R$ 570,87 milhões”) passam a vir do quadro e saem na mesma escala.",
        "Percentual digitado fora de 0% a 100% gera aviso; LAI com 2 casas decimais; definição da frota restaurada.",
    ]),
    ("2.9", "novembro de 2026", [
        "Correções do diagnóstico de usabilidade (20 pontos): tabelas e gráficos do RG 2025 colados no texto saem quando o sistema já monta o mesmo objeto.",
        "A tabela que sai numa seção e mora em outra (ex.: Tabela 1 de Execução orçamentária) aparece também na seção onde sai, e conta no “Terminei”.",
        "Início: prazo da coleta com os dias que faltam; para o Editor-chefe, as seções ainda não enviadas, das paradas há mais tempo, com a última alteração e o selo “atrasada”; setores clicáveis.",
        "Célula com valor inválido fica marcada em vermelho, com a mensagem embaixo, e não conta como preenchida; Esc desfaz.",
        "Aviso de variação acima de 50% em todos os quadros por ano, com alerta de provável erro de unidade.",
        "“Enviar ao Editor-chefe” fica desativado, com o motivo, enquanto faltam números ou correções.",
        "O que falta junta os campos em branco de cada tabela numa linha só; “Abrir” leva até a célula, sem colar no topo, já pronta para digitar.",
        "Gráficos de barras com muitos nomes compridos passam para a horizontal.",
        "Inserir número não pula a tela e mostra de onde o número vem.",
        "Primeiro acesso: só a nova senha (sem pedir a provisória de novo), com o botão de mostrar a senha.",
        "Celular: o menu fica recolhido no botão “Menu”. Link “Pular para o conteúdo” e textos cinza mais escuros.",
        "A dotação atualizada da LOA vem da Tabela 1 (um número só).",
    ]),
    ("2.8", "novembro de 2026", [
        "O atualizar.bat para o servidor, atualiza e liga de novo sozinho (pede permissão de administrador ao abrir).",
    ]),
    ("2.7", "novembro de 2026", [
        "Nova tela de entrada no padrão dos sistemas da DGDI: marca da UFCIMG à esquerda, em azul-marinho, e o formulário à direita (no celular, um embaixo do outro).",
        "Botão para mostrar ou esconder a senha ao digitar.",
    ]),
    ("2.6", "novembro de 2026", [
        "Mensagem da dirigente máxima começa em branco (a do ano anterior fica só para consulta).",
        "Excel: nomes de abas que o Excel aceita sem reclamar (sem espaço no fim) e validações só onde há células.",
        "“Terminei: o que faço agora?” confere de novo os números já gravados e leva ao painel do fim, com destaque.",
        "A prévia do gráfico aparece já na tela de números, mesmo sem valores, e diz quais colunas o gráfico usa.",
        "Gráficos com acabamento de publicação: rosca com percentuais de duas casas e total no centro; barras empilhadas com valores em R$ milhões, sem repetir a unidade.",
        "Tela de números mais limpa: uma linha de ajuda (o resto em “Mais ajuda”); a orientação do texto fica só no Escrever.",
        "Planilha “Conferir as conexões” (em O que falta): todas as ligações entre números e relatório, para conferir contra o RG publicado.",
        "Números de normas e processos (ex.: Decisão Normativa nº 198/2022) não são mais ligados a quadros por engano.",
    ]),
    ("2.5", "novembro de 2026", [
        "Nova identidade visual da UFCIMG: marca na tela de entrada, no menu e na capa do Word; telas no azul-marinho e verde-água da marca.",
        "Paleta de gráficos “UFCIMG (azul e verde-água)”, conferida para daltonismo, passa a ser a padrão (o Editor-chefe pode trocar em “Cores dos gráficos”).",
        "“CEFET-MG” passa a “UFCIMG” nos títulos de seções, quadros e gráficos (as metas do PDI mantêm o texto original).",
        "Nos textos, cada menção ao CEFET-MG fica em amarelo e quem escreve escolhe: manter CEFET-MG (fato histórico) ou trocar por UFCIMG.",
        "Word: parágrafos com quebras de linha (dirigentes, obras) ficam alinhados à esquerda, sem espaços esticados.",
    ]),
    ("2.4", "novembro de 2026", [
        "Ajustes do piloto: Preencher os números mostra só as seções do seu setor; “Quem somos” ficou só com a SEGEP.",
        "Pente fino dos números: cerca de 25 quadros novos nos capítulos de orçamento, custos, patrimônio, frota, TI, ouvidoria, sustentabilidade, CPA e governança, com os valores do RG 2025.",
        "Cada quadro diz onde aparece no relatório (e avisa quando é em outra seção); cada gráfico do Escrever diz de qual quadro e setor vêm os números.",
        "Fim da seção claro: painel “Terminei: o que faço agora?”, com o que falta, revisar o texto e Enviar ao Editor-chefe.",
        "Gráficos de barras empilhadas mais legíveis (valores abreviados e total em cima); tabelas com muitos anos abrem na coluna do ano.",
        "Painel de fotos das obras volta a ser um cartão por obra (lugar da foto, nome, situação e valor).",
    ]),
    ("2.3", "outubro de 2026", [
        "Nome novo da instituição: Universidade Federal de Ciência e Inovação de Minas Gerais – UFCIMG.",
        "Nova seção “UFCIMG em números”, com os 14 objetivos estratégicos, na Apresentação.",
        "Paletas de cores para os gráficos, escolhidas pelo Editor-chefe em “Cores dos gráficos”.",
        "atualizar.bat para atualizar com dois cliques; servidor.bat mostra o erro em vez de fechar a janela.",
    ]),
    ("2.2", "outubro de 2026", [
        "Interface mais simples: menu sem cabeçalho, botão do usuário no topo do menu, símbolo do SiRG na aba do navegador e esta tela Sobre.",
        "Escrever o relatório: só as suas seções aparecem com ferramentas; cabeçalho da seção em bloco único; campos que você edita com cor de destaque; chave “Só o que eu escrevo” no sumário.",
        "Texto do RG 2025 sem destaques prévios em amarelo (o marca-texto continua disponível).",
        "Metas do PDI preenchidas no próprio texto; Preencher os números só com números.",
        "Imagens no texto, Ctrl+Z / Ctrl+Y, origem de cada número “[a preencher]”.",
        "Gráficos no formato do RG 2025 (barras com linha e segundo eixo).",
        "Tabelas calculadas aceitam também valor digitado, com aviso de divergência (corrigir ou ignorar).",
        "Filtros em Preencher os números e O que falta.",
        "Assistente de IA retirado.",
    ]),
    ("2.1", "outubro de 2026", [
        "Estrutura e texto do RG 2025 como ponto de partida do RG 2026, com o texto publicado para consulta e link para o PDF.",
        "Apêndice com as metas do PDI por área.",
        "Tabelas calculadas mostram “aguardando dados” enquanto a origem não é preenchida.",
    ]),
    ("2.0", "outubro de 2026", [
        "Plataforma focada no RG 2026, tela inicial em 3 passos, gráfico ao lado das tabelas, documento editável e leitura do texto final.",
    ]),
    ("1.0", "outubro de 2026", [
        "Primeira versão: setores, perfis, preenchimento dos quadros, textos, auditoria, backup e exportação para Word.",
    ]),
]


@login_required
def padrao_design(request):
    """Padrão de design do texto: fonte, tamanho e espaçamentos (as paletas dos gráficos ficam em "Cores")."""
    from decimal import Decimal, InvalidOperation

    from django.core.exceptions import PermissionDenied

    from . import design
    if not P.cuida_das_cores(request.user):
        raise PermissionDenied
    inst = Instituicao.atual()
    if request.method == "POST" and request.POST.get("acao") in ("grade", "grade_limpar"):
        return _salvar_grade(request)
    if request.method == "POST":
        try:
            fonte = request.POST.get("fonte_texto", "")
            tam = int(request.POST.get("tamanho_texto") or 0)
            lin = Decimal(request.POST.get("espaco_linhas") or "0")
            par = int(request.POST.get("espaco_paragrafos") or 0)
        except (ValueError, InvalidOperation):
            fonte, tam, lin, par = None, -1, Decimal("-1"), -1
        if request.POST.get("acao") == "restaurar":
            fonte, tam, lin, par = "", 0, Decimal("0"), 0
        if fonte not in design.FONTES or tam not in design.TAMANHOS or lin not in design.LINHAS \
                or par not in design.PARAGRAFOS:
            messages.error(request, "Valor fora das opções. Escolha nas listas.")
        else:
            inst.fonte_texto, inst.tamanho_texto, inst.espaco_linhas, inst.espaco_paragrafos = fonte, tam, lin, par
            inst.save(update_fields=["fonte_texto", "tamanho_texto", "espaco_linhas", "espaco_paragrafos",
                                     "atualizado_em"])
            S.registrar("instituicao_alterada", request.user, descricao="padrão de design do texto", request=request)
            messages.success(request, "Padrão de design salvo.")
        return redirect("padrao_design")
    return render(request, "contas/padrao_design.html", {
        "inst": inst, "fontes": [(k, v[0]) for k, v in design.FONTES.items()], "tamanhos": design.TAMANHOS,
        "linhas": design.LINHAS, "paragrafos": design.PARAGRAFOS, **_contexto_grade(request)})


def _ciclo_da_grade(request):
    from relatorio.models import Ciclo
    from relatorio.views import ciclo_atual
    ano = request.POST.get("ciclo") or request.GET.get("ciclo")
    if ano and str(ano).isdigit():
        c = Ciclo.objects.filter(ano=int(ano)).first()
        if c:
            return c
    return ciclo_atual()


def _medida_da_pagina(ciclo):
    """Largura e altura mais comuns das páginas do ciclo (as do RG, se ainda não houver páginas)."""
    from collections import Counter
    medidas = Counter(ciclo.paginas.values_list("largura", "altura")) if ciclo else Counter()
    return medidas.most_common(1)[0][0] if medidas else (935.4, 566.9)


def _contexto_grade(request):
    from relatorio import grade as G
    from relatorio.models import Ciclo
    c = _ciclo_da_grade(request)
    larg, alt = _medida_da_pagina(c)
    g = (c.grade or {}) if c else {}
    return {"ciclos_grade": Ciclo.objects.order_by("-ano"), "ciclo_grade": c, "grade": g,
            "grade_dados": {"largura": larg, "altura": alt, "grade": g,
                            "linhas": G.linhas_da_grade(g, larg, alt)},
            "max_colunas": G.MAX_COLUNAS}


def _salvar_grade(request):
    from relatorio import grade as G
    from relatorio.models import Ciclo
    c = _ciclo_da_grade(request)
    url = reverse("padrao_design") + (f"?ciclo={c.ano}" if c else "")
    if c is None:
        messages.error(request, "Não há relatório para receber a grade.")
        return redirect(url)
    if c.situacao == Ciclo.ENCERRADO:
        messages.error(request, "Este relatório está encerrado.")
        return redirect(url)
    larg, alt = _medida_da_pagina(c)
    if request.POST.get("acao") == "grade_limpar":
        nova = {}
    else:
        try:
            nova = G.normalizar_grade({k: request.POST.get(k, "") for k in G.CAMPOS}, larg, alt)
        except G.Invalido as e:
            messages.error(request, str(e))
            return redirect(url)
    c.grade = nova
    c.save(update_fields=["grade"])
    S.registrar("instituicao_alterada", request.user, descricao=f"grade das páginas do {c.titulo}", request=request)
    messages.success(request, "Grade salva. Os blocos que já existem não foram movidos." if nova
                     else "Grade removida. O editor de páginas fica sem grade.")
    return redirect(url)


@login_required
def cores_graficos(request):
    """Paletas de cores dos gráficos: escolher a usada, criar, editar, importar e baixar (Editor-chefe e diagramação)."""
    from django.core.exceptions import PermissionDenied

    from relatorio import graficos, paletas

    from .models import Paleta
    if not P.cuida_das_cores(request.user):
        raise PermissionDenied
    inst = Instituicao.atual()
    if request.method == "POST":
        acao, ch = request.POST.get("acao", "usar"), request.POST.get("paleta", "")
        p = Paleta.objects.filter(chave=ch).first()
        if p is None:
            messages.error(request, "Paleta não encontrada.")
        elif acao == "usar" and ch != inst.paleta_graficos:
            inst.paleta_graficos = ch
            inst.save(update_fields=["paleta_graficos"])
            S.registrar("instituicao_alterada", request.user, descricao=f"cores dos gráficos: {p.nome}", request=request)
            messages.success(request, f"Paleta “{p.nome}” aplicada a todos os gráficos.")
        elif acao == "duplicar":
            nova = Paleta.objects.create(chave=_chave_paleta(f"{p.chave}-copia"), nome=f"{p.nome} (cópia)"[:80],
                                         descricao=p.descricao, cores=list(p.cores), atualizada_por=request.user)
            return redirect("paleta_editar", chave=nova.chave)
        elif acao == "excluir":
            if ch == inst.paleta_graficos:
                messages.error(request, "Esta paleta está em uso. Escolha outra antes de excluir.")
            elif p.sistema:
                messages.error(request, "As paletas que vêm com a plataforma não são excluídas (edite ou restaure).")
            else:
                S.registrar("instituicao_alterada", request.user, descricao=f"paleta excluída: {p.nome}", request=request)
                p.delete()
                messages.success(request, f"Paleta “{p.nome}” excluída.")
        elif acao == "restaurar" and p.sistema and p.chave in paletas.PALETAS:
            orig = paletas.PALETAS[p.chave]
            p.nome, p.descricao, p.cores, p.atualizada_por = orig["nome"], orig["descricao"], list(orig["cores"]), request.user
            p.save()
            messages.success(request, f"Paleta “{p.nome}” voltou às cores originais.")
        return redirect("cores_graficos")
    anos = ["2022", "2023", "2024", "2025", "2026"]
    opcoes = []
    atual = paletas.chave_atual()
    for ch, p in paletas.todas().items():
        opcoes.append({"chave": ch, "nome": p["nome"], "descricao": p["descricao"], "cores": p["cores"],
                       "sistema": p.get("sistema"), "atual": ch == atual, **_amostras(graficos, p["cores"], anos)})
    return render(request, "contas/cores_graficos.html", {"opcoes": opcoes})


def _amostras(graficos, cores, anos):
    barras = graficos.desenhar_com_cores(
        cores, anos, [("Alunos participantes", [168, 145, 148, 145, 152])], "inteiro",
        {"tipo": "barras", "linha": "recursos"}, "", "svg", 4.2,
        ("Recursos utilizados", [472003.38, 620341.2, 666890.0, 671406.99, 690000.0], "moeda", 2), 2)
    pizza = graficos.desenhar_com_cores(
        cores, ["Projeto", "Curso", "Evento", "Programa", "Prestação de serviços", "Outras"],
        [("Ações", [214, 71, 43, 25, 24, 12])], "inteiro", {"tipo": "pizza"}, "", "svg", 4.2, None, 2)
    return {"barras": barras, "pizza": pizza}


def _chave_paleta(base):
    from django.utils.text import slugify

    from .models import Paleta
    raiz = (slugify(base) or "paleta")[:32]
    ch, n = raiz, 2
    while Paleta.objects.filter(chave=ch).exists():
        ch, n = f"{raiz}-{n}", n + 1
    return ch


@login_required
def paleta_editar(request, chave=None):
    """Criar ou editar uma paleta: cores na ordem de uso, importadas de um arquivo (.ase, .gpl, .csv, .json,
    .txt) ou de uma lista colada de códigos #RRGGBB."""
    from django.core.exceptions import PermissionDenied

    from relatorio import graficos, paletas

    from .models import Paleta
    if not P.cuida_das_cores(request.user):
        raise PermissionDenied
    p = get_object_or_404(Paleta, chave=chave) if chave else None
    nome = p.nome if p else ""
    descricao = p.descricao if p else ""
    cores = list(p.cores) if p else ["#285C98", "#2A9C8E", "#E0802A", "#8C6BB8"]
    erros = []
    if request.method == "POST":
        nome = request.POST.get("nome", "").strip()[:80]
        descricao = request.POST.get("descricao", "").strip()[:300]
        cores = [c for c in (paletas.normalizar(x) for x in request.POST.getlist("cor")) if c]
        arq = request.FILES.get("arquivo")
        colado = request.POST.get("colar", "").strip()
        importadas = []
        if arq:
            try:
                importadas = paletas.ler_arquivo(arq.name, arq.read(2_000_000))
            except (ValueError, Exception) as ex:   # arquivo corrompido ou de outro tipo
                erros.append(f"Não foi possível ler o arquivo: {ex}")
            if arq and not importadas and not erros:
                erros.append("O arquivo não tem cores que a plataforma reconheça (.ase, .gpl ou códigos #RRGGBB).")
        if colado:
            importadas += paletas.ler_arquivo("colado.txt", colado.encode())
        if importadas:
            cores = importadas
        cores = cores[:12]
        if not nome:
            erros.append("Dê um nome à paleta.")
        if len(cores) < 2:
            erros.append("A paleta precisa de pelo menos 2 cores.")
        if request.POST.get("acao") == "previa" or importadas or erros:
            if importadas and not erros:
                messages.info(request, f"{len(importadas[:12])} {'cor importada' if len(importadas[:12]) == 1 else 'cores importadas'}. Confira a ordem e clique em Salvar.")
        else:
            if p is None:
                p = Paleta(chave=_chave_paleta(nome))
            p.nome, p.descricao, p.cores, p.atualizada_por = nome, descricao, cores, request.user
            p.save()
            S.registrar("instituicao_alterada", request.user, descricao=f"paleta salva: {p.nome}", request=request)
            messages.success(request, f"Paleta “{p.nome}” salva.")
            return redirect("cores_graficos")
    amostra = _amostras(graficos, cores, ["2022", "2023", "2024", "2025", "2026"]) if len(cores) >= 2 else {}
    return render(request, "contas/paleta_form.html", {"p": p, "nome": nome, "descricao": descricao, "cores": cores,
                                                        "erros": erros, **amostra})


@login_required
def paleta_ase(request, chave):
    """Baixar a paleta como .ase (InDesign/Illustrator: Amostras > Carregar amostras)."""
    from django.core.exceptions import PermissionDenied
    from django.http import HttpResponse

    from relatorio import paletas

    from .models import Paleta
    if not P.cuida_das_cores(request.user):
        raise PermissionDenied
    p = get_object_or_404(Paleta, chave=chave)
    r = HttpResponse(paletas.gerar_ase(p.nome, p.cores), content_type="application/octet-stream")
    r["Content-Disposition"] = f'attachment; filename="paleta-{p.chave}.ase"'
    return r
