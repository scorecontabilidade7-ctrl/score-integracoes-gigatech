import os
import time
import calendar
from pathlib import Path
from datetime import datetime, timezone, timedelta
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError

try:
    from zoneinfo import ZoneInfo
    TZ_BR = ZoneInfo("America/Sao_Paulo")
except Exception:
    TZ_BR = timezone(timedelta(hours=-3))

TMP_DIR = Path(__file__).resolve().parent / "tmp_downloads"
TMP_DIR.mkdir(parents=True, exist_ok=True)


def calcular_datas_mes(mes_ano: str = None):
    """Recebe 'MM/YYYY' ou None (mês atual em Brasília) e retorna (data_ini, data_fim, sufixo)."""
    if mes_ano:
        dt = datetime.strptime(mes_ano, "%m/%Y")
    else:
        dt = datetime.now(TZ_BR)

    ultimo_dia = calendar.monthrange(dt.year, dt.month)[1]
    data_ini = f"01/{dt.month:02d}/{dt.year}"
    data_fim = f"{ultimo_dia:02d}/{dt.month:02d}/{dt.year}"
    sufixo = f"{dt.year}_{dt.month:02d}"
    return data_ini, data_fim, sufixo


def baixar_planilha_oficina(
    email: str,
    senha: str,
    mes_ano: str = None,
    headless: bool = True,
    client_tag: str = "loja",
) -> str | None:
    """
    Acessa o portal Oficina Inteligente via Playwright, solicita o relatório Excel
    'Listagem de OS's c/ Itens*' do mês alvo e retorna o caminho local do .xls baixado.
    """
    data_ini, data_fim, sufixo = calcular_datas_mes(mes_ano)
    print(f"[SCRAPER] Período alvo: {data_ini} até {data_fim} (Headless: {headless})")

    proxy_server = os.environ.get("OFICINA_PROXY_SERVER") or os.environ.get("PROXY_SERVER") or "http://gw.dataimpulse.com:823"
    proxy_user = os.environ.get("OFICINA_PROXY_USERNAME") or os.environ.get("PROXY_USERNAME") or "de9db9d999591d0fb9c4__cr.br"
    proxy_pass = os.environ.get("OFICINA_PROXY_PASSWORD") or os.environ.get("PROXY_PASSWORD") or "a2f82db49c7476e3"

    launch_kwargs = {
        "headless": headless,
        "args": ["--no-sandbox", "--disable-dev-shm-usage"],
    }
    if proxy_server and proxy_server.strip().lower() not in ("none", "off", "false"):
        if "://" not in proxy_server:
            proxy_server = f"http://{proxy_server}"
        proxy_dict = {"server": proxy_server}
        if proxy_user:
            proxy_dict["username"] = proxy_user
        if proxy_pass:
            proxy_dict["password"] = proxy_pass
        launch_kwargs["proxy"] = proxy_dict
        print(f"[SCRAPER] Proxy configurado: {proxy_server.split('@')[-1]}")

    with sync_playwright() as p:
        browser = p.chromium.launch(**launch_kwargs)
        context = browser.new_context(accept_downloads=True)
        page = context.new_page()
        page.on("dialog", lambda dialog: dialog.accept())

        try:
            # 1. Login
            print("[SCRAPER] [1/5] Acessando portal Oficina Inteligente...")
            resp = page.goto("https://sistemaoficinainteligente.com.br/Entrar.aspx", wait_until="domcontentloaded", timeout=40000)
            http_status = resp.status if resp else "desconhecido"
            print(f"[SCRAPER] [1/5] HTTP {http_status} | URL: {page.url} | Título: {page.title()}")

            captcha_input = page.locator("#hdfReCaptchaValidar")
            try:
                captcha_input.wait_for(state="attached", timeout=15000)
            except PlaywrightTimeoutError:
                body_preview = " ".join((page.inner_text("body") or "").split())[:300]
                raise RuntimeError(
                    f"Elemento #hdfReCaptchaValidar não encontrado (HTTP {http_status}, Título='{page.title()}', Preview='{body_preview}')."
                )

            # Verifica se o portal ativou reCAPTCHA
            captcha_flag = captcha_input.get_attribute("value")
            if captcha_flag == "1":
                raise RuntimeError(
                    "Bloqueio CAPTCHA detectado (#hdfReCaptchaValidar=1). Abortando por segurança para evitar bloqueio da conta."
                )

            page.fill("#Login1_UserName", email)
            page.fill("#Login1_Password", senha)
            page.click("#Login1_btnEntrar")
            page.wait_for_load_state("networkidle", timeout=40000)

            if "Entrar.aspx" in page.url:
                raise RuntimeError("Falha no login do Oficina Inteligente. Verifique usuário/senha ou alertas na página.")

            print(f"[SCRAPER] [1/5] Login realizado com sucesso! ({page.url.split('?')[0]})")

            # 2. Navegação para Relatórios de Vendas
            print("[SCRAPER] [2/5] Abrindo Relatórios de Vendas...")
            page.goto("https://sistemaoficinainteligente.com.br/wfRelatorioOperacao.aspx", timeout=40000)
            page.wait_for_load_state("networkidle", timeout=40000)

            # 3. Filtros e solicitação do relatório
            print(f"[SCRAPER] [3/5] Configurando filtros ({data_ini} a {data_fim}, Excel)...")
            page.fill("#ctl00_cph_txtDataInicial", "")
            page.fill("#ctl00_cph_txtDataInicial", data_ini)
            page.fill("#ctl00_cph_txtDataFinal", "")
            page.fill("#ctl00_cph_txtDataFinal", data_fim)

            page.check("#ctl00_cph_rblExportacao_0")
            page.check("#ctl00_cph_rblFormato_1")
            page.check("#ctl00_cph_rblConferenciaData_0")

            print("[SCRAPER] [3/5] Solicitando 'Listagem de OS's c/ Itens*'...")
            page.click("#ctl00_cph_btnConferenciaOSItem")

            btn_ok_modal = page.locator("#ctl00_cph_btnRelatorioEmProcessamentoFechar")
            link_visivel = page.locator("a:has-text('Meus Processamentos'):visible").first

            try:
                btn_ok_modal.wait_for(state="visible", timeout=20000)
                print("[SCRAPER] [3/5] Solicitação registrada no servidor!")
            except PlaywrightTimeoutError:
                print("[SCRAPER] [3/5] Modal demorou, navegando para Meus Processamentos...")

            if link_visivel.count() > 0:
                link_visivel.click()
            else:
                page.goto("https://sistemaoficinainteligente.com.br/wfProcessamento.aspx", timeout=40000)

            page.wait_for_load_state("networkidle", timeout=40000)

            # 4. Polling no iframe aguardando "Processado"
            print("[SCRAPER] [4/5] Aguardando geração do Excel em Meus Processamentos...")
            max_tentativas = 45  # 45 x 4s = 3 minutos
            link_download_pronto = None

            page.wait_for_selector("iframe", timeout=20000)

            for tentativa in range(1, max_tentativas + 1):
                frame_proc = None
                for f in page.frames:
                    if "Processamento" in f.url or f.locator("#btnAtualizar").count() > 0:
                        frame_proc = f
                        break

                if frame_proc:
                    primeira_linha = frame_proc.locator("table tr").filter(has_text="Listagem de OS's com Itens").first
                    if primeira_linha.count() > 0:
                        texto_linha = primeira_linha.inner_text()
                        btn_download = primeira_linha.locator("a:has-text('Clique aqui para download')").first
                        if "Processado" in texto_linha and btn_download.count() > 0 and btn_download.is_visible():
                            print(f"[SCRAPER] [4/5] Relatório pronto na tentativa {tentativa}!")
                            link_download_pronto = btn_download
                            break

                    print(f"[SCRAPER] [4/5] Tentativa {tentativa}/{max_tentativas}: Aguardando processamento...")
                    time.sleep(4)
                    btn_atualizar = frame_proc.locator("#btnAtualizar")
                    if btn_atualizar.count() > 0 and btn_atualizar.is_visible():
                        btn_atualizar.click()
                        page.wait_for_timeout(1500)
                else:
                    print(f"[SCRAPER] [4/5] Tentativa {tentativa}/{max_tentativas}: Aguardando iframe...")
                    time.sleep(3)

            if not link_download_pronto:
                raise RuntimeError("Timeout: O relatório demorou mais de 3 minutos para ficar pronto.")

            # 5. Download
            with page.expect_download(timeout=30000) as download_info:
                link_download_pronto.click()

            download = download_info.value
            caminho_destino = str(TMP_DIR / f"ConferenciaOSItem_{sufixo}_{client_tag}.xls")
            download.save_as(caminho_destino)
            print(f"[SCRAPER] [5/5] Planilha salva em: {caminho_destino}")
            return caminho_destino

        finally:
            context.close()
            browser.close()
