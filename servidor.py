"""Escala de ministérios AO VIVO.

Lê (somente GET, as mesmas exportações do botão "Export" do painel) os dados do
planejador a cada INTERVALO segundos e recalcula a escala.

- No seu PC: página em http://127.0.0.1:8799/ que se atualiza sozinha.
- No GitHub (opcional): envia a página e os dados para um repositório seu;
  o GitHub Pages publica em https://<usuario>.github.io/<repositorio>/ (1 a 3 min de atraso).
  Só envia quando algo muda (e um "sinal de vida" a cada 10 min).

Nada é alterado no painel do KvK. O secret do painel e a chave do GitHub ficam só
na memória (não são salvos em arquivo). Só o nome do repositório fica em github.json.

Uso: iniciar.bat   (ou: python -I servidor.py)
Variáveis opcionais: KVK_SECRET, KVK_GH_REPO (usuario/repositorio ou "-" para não publicar),
KVK_GH_TOKEN, KVK_INTERVALO, KVK_PORTA, KVK_SEM_NAVEGADOR.
"""
import base64, getpass, hashlib, json, os, sys, threading, time, urllib.error, urllib.parse, urllib.request, webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, AQUI)
import otimizar  # noqa: E402

try:
    sys.stdout.reconfigure(errors="replace"); sys.stderr.reconfigure(errors="replace")
except Exception:
    pass

BASE = os.environ.get("KVK_BASE", "https://kvk.thecloudytales.com/admin/2026kvk30nov")
INTERVALO = max(30, int(os.environ.get("KVK_INTERVALO", "60")))
PORTA = int(os.environ.get("KVK_PORTA", "8799"))
TEMPLATE = os.path.join(AQUI, "template.html")
SNAPSHOT = os.path.join(AQUI, "escala-ministerios.html")
CONFIG_GH = os.path.join(AQUI, "github.json")
GH_API = os.environ.get("KVK_GH_API", "https://api.github.com")
GH_MIN_ENVIO = 60        # no máximo um envio por minuto (junta mudanças seguidas)
GH_SINAL_VIDA = max(60, int(os.environ.get("KVK_GH_SINAL", "600")))  # reenvia a cada 10 min mesmo sem mudança, para a página saber que o PC está ligado

WORKFLOW = """name: Publicar pagina
on:
  push:
  workflow_dispatch:
permissions:
  contents: read
  pages: write
  id-token: write
concurrency:
  group: pages
  cancel-in-progress: false
jobs:
  deploy:
    environment:
      name: github-pages
      url: ${{ steps.deployment.outputs.page_url }}
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/configure-pages@v5
      - uses: actions/upload-pages-artifact@v3
        with:
          path: site
      - id: deployment
        uses: actions/deploy-pages@v4
        continue-on-error: true
      # o GitHub às vezes falha em achar o pacote recém-enviado; espera e tenta de novo
      - if: steps.deployment.outcome == 'failure'
        run: sleep 30
      - if: steps.deployment.outcome == 'failure'
        uses: actions/deploy-pages@v4
"""

estado = {"data": None, "ok_at": None, "last_try": None, "err": None}
trava = threading.Lock()
acordar = threading.Event()
ultima_leitura = [0.0]
SECRET = ""
GH = None  # {"repo": "usuario/nome", "token": "..."}
pub = {"pendente": False, "ultimo": 0.0, "url": None}


def agora():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def limpar(msg):
    msg = str(msg)
    for s in (SECRET, GH and GH.get("token")):
        if s:
            msg = msg.replace(s, "***")
    return msg


# ---------------------------------------------------------------- painel do KvK (só leitura)

def baixar(caminho):
    url = f"{BASE}/{caminho}?secret={urllib.parse.quote(SECRET)}"
    req = urllib.request.Request(url, headers={"User-Agent": "kvk-escala-local/1.0"})
    with urllib.request.urlopen(req, timeout=25) as r:
        return r.read().decode("utf-8-sig")


def atualizar():
    t = agora()
    ultima_leitura[0] = time.time()
    try:
        texto = baixar("export_submissions")
        try:
            subs = json.loads(texto)
        except ValueError:
            raise RuntimeError("resposta inesperada do painel (secret errado ou evento mudou?)")
        csvs = {k: baixar(f"export/{k}") for k, _ in otimizar.DAYS}
        data, avisos = otimizar.calcular(subs, csvs, generated=t)
        with trava:
            mudou = not estado["data"] or estado["data"]["ver"] != data["ver"]
            estado.update(data=data, ok_at=t, last_try=t, err=None)
        if mudou:
            pub["pendente"] = True
            try:  # mantém a cópia fixa (abrir direto do arquivo) igual à última leitura
                html = otimizar.montar_html(open(TEMPLATE, encoding="utf-8").read(), data)
                open(SNAPSHOT, "w", encoding="utf-8").write(html)
            except OSError as e:
                print("não salvei a cópia fixa:", e)
            resumo = ", ".join(f"{d['key']}: {d['inscritos']} inscritos/{len(d['actions'])} ações" for d in data["days"])
            print(time.strftime("%H:%M:%S"), "dados novos →", resumo)
            for a in avisos:
                print("   aviso:", a)
    except Exception as e:  # mantém os últimos dados bons
        with trava:
            estado.update(last_try=t, err=limpar(e))
        print(time.strftime("%H:%M:%S"), "falha ao ler o painel:", limpar(e))


def laco():
    while True:
        acordar.wait(INTERVALO)
        acordar.clear()
        atualizar()


def pacote(modo):
    """O mesmo JSON que a página consulta (local em /data.json, no GitHub em site/data.json)."""
    with trava:
        data = estado["data"]
        status = {k: estado[k] for k in ("ok_at", "last_try", "err")}
    return {"ver": data["ver"], "data": data, "status": dict(status, interval=INTERVALO, mode=modo)}


# ---------------------------------------------------------------- GitHub (opcional)

def gh(metodo, caminho, corpo=None):
    req = urllib.request.Request(
        GH_API + caminho, method=metodo,
        data=json.dumps(corpo).encode() if corpo is not None else None,
        headers={"Authorization": f"Bearer {GH['token']}", "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "kvk-escala-local/1.0",
                 "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            b = r.read()
            return r.status, (json.loads(b) if b else {})
    except urllib.error.HTTPError as e:
        b = e.read()
        try:
            return e.code, (json.loads(b) if b else {})
        except ValueError:
            return e.code, {"message": b[:200].decode("utf-8", "replace")}


def blob_sha(conteudo):
    return hashlib.sha1(b"blob %d\0" % len(conteudo) + conteudo).hexdigest()


def gh_arquivo(caminho, conteudo, mensagem):
    """Cria/atualiza um arquivo do repositório. Não faz nada se já estiver igual."""
    url = f"/repos/{GH['repo']}/contents/{caminho}"
    st, atual = gh("GET", url)
    sha = atual.get("sha") if st == 200 and isinstance(atual, dict) else None
    if sha and sha == blob_sha(conteudo):
        return False
    corpo = {"message": mensagem, "content": base64.b64encode(conteudo).decode()}
    if sha:
        corpo["sha"] = sha
    st, r = gh("PUT", url, corpo)
    if st not in (200, 201):
        raise RuntimeError(f"GitHub {st} ao enviar {caminho}: {r.get('message')}")
    return True


def html_site():
    with trava:
        data = dict(estado["data"], mode="github")
    return otimizar.montar_html(open(TEMPLATE, encoding="utf-8").read(), data).encode("utf-8")


def preparar_github():
    repo = GH["repo"]
    st, info = gh("GET", f"/repos/{repo}")
    if st != 200:
        raise RuntimeError(f"não achei o repositório {repo} (GitHub {st}: {info.get('message')}). Confira o nome e a chave.")
    # 1) liga o GitHub Pages no modo "GitHub Actions"
    st, pg = gh("GET", f"/repos/{repo}/pages")
    if st == 404:
        st, pg = gh("POST", f"/repos/{repo}/pages", {"build_type": "workflow"})
    elif st == 200 and pg.get("build_type") != "workflow":
        st, pg = gh("PUT", f"/repos/{repo}/pages", {"build_type": "workflow"})
    if st not in (200, 201, 204):
        print(f"   ⚠ não consegui ligar o GitHub Pages pela chave (GitHub {st}: {pg.get('message')}).")
        print("     Ligue à mão: no repositório, Settings > Pages > Source: GitHub Actions.")
    st, pg = gh("GET", f"/repos/{repo}/pages")
    dono, nome = repo.split("/", 1)
    pub["url"] = pg.get("html_url") if st == 200 and pg.get("html_url") else f"https://{dono.lower()}.github.io/{nome}/"
    # 2) página e dados primeiro, o workflow por último (assim a 1ª publicação já sai completa)
    gh_arquivo("site/index.html", html_site(), "Página da escala")
    pub["tpl"] = hash_template()
    gh_arquivo("site/data.json", json.dumps(pacote("github"), ensure_ascii=False).encode("utf-8"), "Dados da escala")
    gh_arquivo(".github/workflows/pages.yml", WORKFLOW.encode("utf-8"), "Publicação automática no GitHub Pages")
    pub.update(pendente=False, ultimo=time.time())


def hash_template():
    try:
        return hashlib.sha1(open(TEMPLATE, "rb").read()).hexdigest()
    except OSError:
        return None


def publicador():
    while True:
        time.sleep(5)
        agora_s = time.time()
        h = hash_template()
        if h and h != pub.get("tpl"):  # o visual da página mudou: reenvia a página
            try:
                gh_arquivo("site/index.html", html_site(), "Página da escala (visual novo)")
                pub["tpl"] = h
                print(time.strftime("%H:%M:%S"), "página nova enviada ao GitHub")
            except Exception as e:
                print(time.strftime("%H:%M:%S"), "falha ao enviar a página nova:", limpar(e))
        if not ((pub["pendente"] and agora_s - pub["ultimo"] >= GH_MIN_ENVIO) or agora_s - pub["ultimo"] >= GH_SINAL_VIDA):
            continue
        pub["pendente"] = False
        try:
            enviou = gh_arquivo("site/data.json", json.dumps(pacote("github"), ensure_ascii=False).encode("utf-8"), "Dados da escala")
            pub["ultimo"] = agora_s
            if enviou:
                print(time.strftime("%H:%M:%S"), "enviado ao GitHub (a página atualiza em 1 a 3 min)")
        except Exception as e:
            pub.update(pendente=True, ultimo=agora_s - GH_MIN_ENVIO + 30)  # tenta de novo em ~30 s
            print(time.strftime("%H:%M:%S"), "falha ao enviar ao GitHub:", limpar(e))


# ---------------------------------------------------------------- página local

class Pagina(BaseHTTPRequestHandler):
    def _enviar(self, corpo, tipo, codigo=200):
        b = corpo.encode("utf-8")
        self.send_response(codigo)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        caminho = urllib.parse.urlsplit(self.path).path
        if caminho in ("/", "/index.html", "/escala-ministerios.html"):
            with trava:
                data = estado["data"]
            self._enviar(otimizar.montar_html(open(TEMPLATE, encoding="utf-8").read(), data), "text/html; charset=utf-8")
        elif caminho == "/data.json":
            self._enviar(json.dumps(pacote("local"), ensure_ascii=False), "application/json; charset=utf-8")
        else:
            self._enviar("não encontrado", "text/plain; charset=utf-8", 404)

    def do_POST(self):
        if urllib.parse.urlsplit(self.path).path == "/refresh":
            if time.time() - ultima_leitura[0] >= 10:  # no máximo uma leitura extra a cada 10 s
                acordar.set()
            self._enviar("{}", "application/json")
        else:
            self._enviar("não encontrado", "text/plain; charset=utf-8", 404)

    def log_message(self, *a):
        pass


# ---------------------------------------------------------------- início

def perguntar(texto, secreto=False):
    try:
        return (getpass.getpass(texto) if secreto else input(texto)).strip()
    except EOFError:
        return ""


def ler_secret():
    s = os.environ.get("KVK_SECRET") or perguntar("Cole o secret (ou o link do painel admin) e tecle Enter: ", True)
    if "secret=" in s:
        s = urllib.parse.parse_qs(urllib.parse.urlsplit(s).query).get("secret", [""])[0]
    if not s:
        sys.exit("Sem secret, não dá para ler o painel.")
    return s


def ler_github():
    repo = os.environ.get("KVK_GH_REPO")
    if repo is None:
        try:
            repo = json.load(open(CONFIG_GH, encoding="utf-8")).get("repo", "")
        except (OSError, ValueError):
            repo = perguntar("Repositório do GitHub para publicar (usuario/nome), ou Enter para não publicar: ")
            if repo:
                json.dump({"repo": repo}, open(CONFIG_GH, "w", encoding="utf-8"))
    repo = (repo or "").strip().strip("/")
    if repo.startswith("https://github.com/"):
        repo = repo[len("https://github.com/"):]
    if not repo or repo == "-" or repo.count("/") != 1:
        return None
    token = os.environ.get("KVK_GH_TOKEN") or perguntar(f"Cole a chave (token) do GitHub para {repo} e tecle Enter: ", True)
    if not token:
        print("Sem chave do GitHub: vou rodar só no PC.")
        return None
    return {"repo": repo, "token": token}


class Copia:
    """Mostra na janela e grava em ultimo-log.txt (sem secret nem chave), para diagnóstico."""
    def __init__(self, orig, arq):
        self.orig, self.arq = orig, arq

    def write(self, s):
        self.orig.write(s)
        try:
            self.arq.write(limpar(s)); self.arq.flush()
        except Exception:
            pass

    def flush(self):
        self.orig.flush()


def principal():
    global SECRET, GH
    SECRET = ler_secret()
    GH = ler_github()
    print("Lendo o painel (somente leitura)...")
    atualizar()
    if not estado["data"]:
        sys.exit("Não consegui ler os dados. Confira o secret e a internet e tente de novo.")
    threading.Thread(target=laco, daemon=True).start()
    if GH:
        print(f"Preparando o GitHub ({GH['repo']})...")
        try:
            preparar_github()
            threading.Thread(target=publicador, daemon=True).start()
            print(f"Link para a aliança (fixo): {pub['url']}")
            print("   (na primeira vez o GitHub leva 1 a 3 min para colocar no ar)")
        except Exception as e:
            print("⚠ GitHub não ficou pronto:", limpar(e))
            print("   Sigo só no PC. Corrija e abra o iniciar.bat de novo.")
    srv = ThreadingHTTPServer(("127.0.0.1", PORTA), Pagina)
    url = f"http://127.0.0.1:{PORTA}/"
    print(f"Página no seu PC: {url}  (lê o painel a cada {INTERVALO} s). Feche esta janela para parar.")
    if not os.environ.get("KVK_SEM_NAVEGADOR"):
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    import traceback
    _log = open(os.path.join(AQUI, "ultimo-log.txt"), "w", encoding="utf-8")
    sys.stdout, sys.stderr = Copia(sys.stdout, _log), Copia(sys.stderr, _log)
    print(time.strftime("%Y-%m-%d %H:%M:%S"), "iniciando", sys.version.split()[0])
    try:
        principal()
    except SystemExit as e:
        if e.code not in (None, 0):
            print("PAROU:", e.code)
            raise SystemExit(1)
        raise
    except BaseException:
        print("ERRO INESPERADO:")
        traceback.print_exc()
        sys.exit(1)
