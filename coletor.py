"""Coletor para rodar no GitHub Actions (sem precisar do PC ligado).

Faz o mesmo que o servidor.py, sem página local:
lê o painel (somente GET) a cada KVK_INTERVALO s, recalcula a escala e,
quando muda (ou a cada 10 min, como sinal de vida), grava site/data.json no
repositório e manda o GitHub Pages publicar.

Para depois de KVK_DURACAO s (o GitHub limita cada execução a 6 h); a próxima
execução já fica na fila e assume na hora.

Variáveis: KVK_SECRET (secret do painel, vem dos Secrets do repositório),
GITHUB_TOKEN e GITHUB_REPOSITORY (o próprio GitHub fornece).
"""
import json, os, sys, time, urllib.parse

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, AQUI)
import servidor as S  # noqa: E402

DURACAO = int(os.environ.get("KVK_DURACAO", "20700"))   # 5 h 45 min
PAGES_WORKFLOW = os.environ.get("KVK_PAGES_WORKFLOW", "pages.yml")
COLETOR_WORKFLOW = os.environ.get("KVK_COLETOR_WORKFLOW", "coletor.yml")
RAMO = os.environ.get("GITHUB_REF_NAME", "main")


def log(*a):
    print(time.strftime("%H:%M:%S UTC", time.gmtime()), *(S.limpar(x) for x in a), flush=True)


def publicar_pages():
    st, r = S.gh("POST", f"/repos/{S.GH['repo']}/actions/workflows/{PAGES_WORKFLOW}/dispatches", {"ref": RAMO})
    if st != 204:
        log(f"aviso: não consegui pedir a publicação (GitHub {st}: {r.get('message')})")


def encadear():
    """Deixa a próxima execução na fila (ela espera esta terminar e assume na hora).
    O agendamento (cron) do GitHub é só reserva: ele pode atrasar ou nem disparar."""
    st, r = S.gh("POST", f"/repos/{S.GH['repo']}/actions/workflows/{COLETOR_WORKFLOW}/dispatches", {"ref": RAMO})
    if st == 204:
        log("próxima execução já está na fila")
        return True
    log(f"aviso: não consegui deixar a próxima execução na fila (GitHub {st}: {r.get('message')})")
    return False


def enviar(com_pagina=False):
    mudou = False
    if com_pagina:
        mudou |= S.gh_arquivo("site/index.html", S.html_site(), "Página da escala")
    mudou |= S.gh_arquivo("site/data.json", json.dumps(S.pacote("github"), ensure_ascii=False).encode("utf-8"), "Dados da escala")
    if mudou:
        publicar_pages()
    return mudou


def principal():
    s = os.environ.get("KVK_SECRET", "").strip()
    if "secret=" in s:
        s = urllib.parse.parse_qs(urllib.parse.urlsplit(s).query).get("secret", [""])[0]
    if not s:
        sys.exit("Falta o secret KVK_SECRET (Settings > Secrets and variables > Actions).")
    S.SECRET = s
    S.GH = {"repo": os.environ["GITHUB_REPOSITORY"], "token": os.environ["GITHUB_TOKEN"]}
    fim = time.time() + DURACAO

    S.atualizar()
    if not S.estado["data"]:
        sys.exit("Não consegui ler o painel: " + str(S.estado["err"]))
    ultimo = 0.0  # se o 1º envio falhar, a próxima volta tenta de novo
    try:
        enviar(com_pagina=True)
        ultimo = time.time()
        S.pub["pendente"] = False
    except Exception as e:
        log("falha no 1º envio:", e)
    log("no ar; lendo o painel a cada", S.INTERVALO, "s")
    # só encadeia depois de ler o painel com sucesso (se o secret estiver errado, não fica em loop)
    na_fila = encadear()

    while time.time() + S.INTERVALO < fim:
        if not na_fila and time.time() + 15 * 60 > fim:
            na_fila = encadear()
        time.sleep(S.INTERVALO)
        S.atualizar()
        agora = time.time()
        if not (S.pub["pendente"] or agora - ultimo >= S.GH_SINAL_VIDA):
            continue
        try:
            if enviar():
                log("enviado")
            S.pub["pendente"] = False
            ultimo = agora
        except Exception as e:  # tenta de novo na próxima volta
            log("falha ao enviar:", e)
    log("fim desta execução; a próxima assume")


if __name__ == "__main__":
    principal()
