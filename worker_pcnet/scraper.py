from __future__ import annotations

import os
import re
import time
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError, sync_playwright

from worker_pcnet.cleaner import parse_brl_decimal

TMP_DIR = Path(__file__).resolve().parent / "tmp_downloads"
DEBUG_DIR = TMP_DIR / "debug"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)


def dump_debug(page: Page, label: str) -> None:
    """Salva screenshot e HTML em tmp_downloads/debug em caso de falha."""
    try:
        DEBUG_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        page.screenshot(path=str(DEBUG_DIR / f"{label}_{stamp}.png"), full_page=True)
        (DEBUG_DIR / f"{label}_{stamp}.html").write_text(page.content(), encoding="utf-8")
    except Exception:
        pass


def check_captcha_or_block(page: Page) -> None:
    """Aborta caso detecte CAPTCHA, desafio anti-bot ou bloqueio explícito."""
    body_text = (page.locator("body").inner_text() or "").lower()
    markers = ("captcha", "recaptcha", "hcaptcha", "turnstile", "não sou um robô")
    if any(m in body_text for m in markers):
        raise RuntimeError("CAPTCHA_DETECTADO: Automação abortada por política de segurança.")


def wait_loading_finish(page: Page, timeout_ms: int = 15000) -> None:
    """Aguarda estabilização da rede e desaparecimento de loaders."""
    try:
        page.wait_for_load_state("networkidle", timeout=timeout_ms)
    except PlaywrightTimeoutError:
        pass
    try:
        page.wait_for_function(
            """() => {
                const blockers = document.querySelectorAll(
                    '.loading, .spinner-border, .blockUI, .swal2-loading, [aria-busy="true"]'
                );
                for (const el of blockers) {
                    const style = window.getComputedStyle(el);
                    if (style.display !== 'none' && style.visibility !== 'hidden' && el.offsetParent !== null) {
                        return false;
                    }
                }
                return true;
            }""",
            timeout=10000,
        )
    except PlaywrightTimeoutError:
        pass


def handle_existing_session_modal(page: Page, timeout_ms: int = 3500) -> bool:
    """Se aparecer a modal 'Acesso em outra sessão', clica em 'Continuar aqui'."""
    continuar_btn = page.locator(
        "button.btn-danger:has-text('Continuar aqui'), button:has-text('Continuar aqui')"
    ).first
    try:
        continuar_btn.wait_for(state="visible", timeout=timeout_ms)
        print("[Auth] Modal 'Acesso em outra sessão' detectada — clicando em 'Continuar aqui'...")
        continuar_btn.click()
        wait_loading_finish(page, 15000)
        return True
    except PlaywrightTimeoutError:
        return False


def perform_login(page: Page, url: str, email: str, password: str, cnpj: str = "") -> None:
    """Realiza login no PCNET WEB."""
    print(f"[Auth] Acessando PCNET WEB ({email})...")
    page.goto(url, wait_until="domcontentloaded", timeout=45000)
    wait_loading_finish(page, 15000)
    check_captcha_or_block(page)

    email_loc = page.locator(
        "#emailLogin, input[name='email'], input[type='email'], input[placeholder*='mail' i]"
    ).first
    pass_loc = page.locator("#passwordLogin, input[type='password']").first

    email_loc.wait_for(state="visible", timeout=20000)
    pass_loc.wait_for(state="visible", timeout=20000)

    email_loc.fill(email)
    pass_loc.fill(password)

    submit_loc = page.locator(
        "button.btn-block:has-text('Entrar'), button[type='submit'], input[type='submit'], button:has-text('Acessar')"
    ).first
    submit_loc.click()

    cnpj_hint = (cnpj or "")[:10] or "Escolha a Empresa"
    page.wait_for_function(
        """(cnpjHint) => {
            const text = document.body?.innerText || '';
            return (
                location.pathname.includes('/home') ||
                text.includes('Acesso em outra sessão') ||
                text.includes('Continuar aqui') ||
                text.includes('Escolha a Empresa') ||
                (cnpjHint && text.includes(cnpjHint)) ||
                text.toLowerCase().includes('inválid') ||
                text.toLowerCase().includes('incorret')
            );
        }""",
        arg=cnpj_hint,
        timeout=30000,
    )

    body_lower = (page.locator("body").inner_text() or "").lower()
    if "inválid" in body_lower or "incorret" in body_lower:
        raise RuntimeError("LOGIN_INVALIDO: E-mail ou senha rejeitados pelo PCNET WEB.")

    if handle_existing_session_modal(page, timeout_ms=3000):
        page.wait_for_function(
            """(cnpjHint) => {
                const text = document.body?.innerText || '';
                return (
                    location.pathname.includes('/home') ||
                    text.includes('Escolha a Empresa') ||
                    (cnpjHint && text.includes(cnpjHint))
                );
            }""",
            arg=cnpj_hint,
            timeout=30000,
        )
    check_captcha_or_block(page)


def select_company_if_needed(page: Page, cnpj: str) -> None:
    """Seleciona a filial pelo CNPJ caso a modal 'Escolha a Empresa' apareça."""
    if "/home" in page.url:
        wait_loading_finish(page, 15000)
        print(f"[Auth] Sessão ativa na /home (CNPJ {cnpj}).")
        return

    try:
        page.get_by_text("Escolha a Empresa", exact=False).wait_for(state="visible", timeout=10000)
    except PlaywrightTimeoutError:
        if "/home" in page.url:
            return
        raise

    print(f"[Auth] Selecionando empresa CNPJ {cnpj}...")
    selects = page.locator("select")
    selected = False
    for idx in range(selects.count()):
        sel = selects.nth(idx)
        if not sel.is_visible():
            continue
        options = sel.locator("option")
        for opt_idx in range(options.count()):
            opt_text = (options.nth(opt_idx).inner_text() or "").strip()
            if (cnpj and cnpj in opt_text) or "FILIAL" in opt_text.upper():
                opt_val = options.nth(opt_idx).get_attribute("value")
                if opt_val is not None:
                    sel.select_option(value=opt_val)
                    selected = True
                    break
        if selected:
            break

    if not selected and cnpj:
        trigger = page.locator(
            ".select2-selection, [role='combobox'], .vs__dropdown-toggle, .dropdown-toggle"
        ).first
        trigger.click()
        option_loc = page.locator(
            f"li:has-text('{cnpj}'), div[role='option']:has-text('{cnpj}'), *:text-matches('.*{re.escape(cnpj)}.*')"
        ).last
        option_loc.wait_for(state="visible", timeout=10000)
        option_loc.click()

    page.get_by_role("button", name=re.compile(r"Acessar", re.I)).first.click()
    handle_existing_session_modal(page, timeout_ms=4000)
    page.wait_for_url("**/home**", timeout=30000)
    wait_loading_finish(page, 20000)


def is_pcnet_api_response(resp) -> bool:
    """Identifica respostas reais da API do PCNET ignorando rastreadores externos."""
    url = (resp.url or "").lower()
    if "google-analytics.com" in url or "analytics.google.com" in url or "googletagmanager" in url:
        return False
    return (
        ("pdvx.com.br/api/" in url or "/api/" in url)
        and resp.request.resource_type in ("xhr", "fetch")
        and resp.status < 500
    )


def open_pcnet_report(
    page: Page,
    section_label: str,
    report_label: str,
    url_slug: str,
    wait_apply: bool = True,
) -> None:
    """Abre um relatório dentro de Relatórios -> <section_label> com fallback direto por URL."""
    print(f"[Nav] Abrindo {report_label}...")
    origin_match = re.match(r"^(https?://[^/]+)", page.url)
    base = origin_match.group(1) if origin_match else "https://pcnetsistemas.acess.app"

    section_vis = page.locator(f"a:has-text('{section_label}'):visible")
    if section_vis.count() == 0:
        rel_menu = page.locator("a:has-text('Relatórios'):visible").first
        rel_menu.wait_for(state="visible", timeout=15000)
        rel_menu.click()
        time.sleep(0.4)

    report_link = page.locator(f"a:has-text('{report_label}'):visible").first
    if report_link.count() == 0:
        section_menu = page.locator(f"a:has-text('{section_label}'):visible").last
        section_menu.wait_for(state="visible", timeout=10000)
        section_menu.click()
        time.sleep(0.4)
        report_link = page.locator(f"a:has-text('{report_label}'):visible").first

    if report_link.count() > 0:
        report_link.click()
        try:
            page.wait_for_url(f"**/{url_slug}**", timeout=8000)
        except PlaywrightTimeoutError:
            page.goto(f"{base}/{url_slug}", wait_until="domcontentloaded", timeout=30000)
    else:
        page.goto(f"{base}/{url_slug}", wait_until="domcontentloaded", timeout=30000)

    page.wait_for_url(f"**/{url_slug}**", timeout=20000)
    time.sleep(0.8)
    wait_loading_finish(page, 20000)
    if wait_apply:
        page.get_by_role("button", name=re.compile(r"Aplicar", re.I)).first.wait_for(
            state="visible", timeout=20000
        )
    try:
        page.locator("select:visible").first.wait_for(state="visible", timeout=15000)
    except PlaywrightTimeoutError:
        pass
    time.sleep(0.4)


def open_fiscal_report(page: Page, report_label: str, url_slug: str) -> None:
    """Abre um relatório dentro de Relatórios -> Fiscal com fallback direto por URL."""
    open_pcnet_report(page, "Fiscal", report_label, url_slug, wait_apply=True)


def get_report_state_signature(page: Page) -> str:
    """Captura assinatura atual de totais e linhas visíveis para detectar recarga AJAX."""
    return page.evaluate(
        """() => {
            const bodyText = document.body?.innerText || '';
            const totalMatch = (bodyText.match(/\\d+\\s+Total/i) || [''])[0];
            const moneyMatches = (bodyText.match(/R\\$\\s*[\\d.,]+/g) || []).slice(0, 12).join('|');
            const rows = document.querySelectorAll('table tbody tr');
            const rowCount = rows.length;
            const firstRow = rowCount > 0 ? (rows[0].innerText || '').trim().slice(0, 120) : '';
            const lastRow = rowCount > 0 ? (rows[rowCount - 1].innerText || '').trim().slice(0, 120) : '';
            return JSON.stringify({ totalMatch, moneyMatches, rowCount, firstRow, lastRow });
        }"""
    )


def wait_for_table_update(
    page: Page,
    prev_sig: str,
    timeout_s: float = 45.0,
    settle_s: float = 1.5,
) -> None:
    """Aguarda mudança no DOM/cards em relação a prev_sig e estabilização da tabela."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            if get_report_state_signature(page) != prev_sig:
                break
        except Exception:
            pass
        time.sleep(0.4)

    wait_loading_finish(page, 30000)

    for _ in range(10):
        try:
            sig1 = get_report_state_signature(page)
        except Exception:
            sig1 = ""
        time.sleep(settle_s)
        wait_loading_finish(page, 15000)
        try:
            sig2 = get_report_state_signature(page)
        except Exception:
            sig2 = ""
        if sig1 and sig1 == sig2:
            break


def apply_date_filter(page: Page, inicio: str, fim: str, wait_nonzero_card: bool = False) -> None:
    """Seleciona 'entre os dias', preenche data/hora início e fim e clica em Aplicar."""
    print(f"[Filtro] Aplicando 'entre os dias': {inicio} até {fim}...")
    selects = page.locator("select:visible")
    cond_select = None
    for idx in range(selects.count()):
        sel = selects.nth(idx)
        opts_text = sel.inner_text() or ""
        if "entre os dias" in opts_text.lower() or "no período" in opts_text.lower():
            cond_select = sel
            break

    if cond_select is None:
        raise RuntimeError("Seletor de condição ('no período' / 'entre os dias') não encontrado.")

    matched_val = cond_select.evaluate(
        """(el) => {
            for (const opt of el.options) {
                if ((opt.text || '').toLowerCase().includes('entre os dias')) {
                    return opt.value;
                }
            }
            return null;
        }"""
    )
    if matched_val is None:
        raise RuntimeError("Opção 'entre os dias' não encontrada no seletor.")

    cond_select.select_option(value=matched_val)
    cond_select.dispatch_event("change")
    cond_select.dispatch_event("input")
    time.sleep(0.8)

    def _fill_dates_once() -> None:
        dt_loc = page.locator("input[type='datetime-local']:visible")
        is_dt_local = True
        try:
            dt_loc.nth(1).wait_for(state="visible", timeout=6000)
        except PlaywrightTimeoutError:
            # Garante que o evento de troca do select foi processado pelo SPA
            cond_select.select_option(value=matched_val)
            cond_select.dispatch_event("change")
            time.sleep(0.8)
            try:
                dt_loc.nth(1).wait_for(state="visible", timeout=6000)
            except PlaywrightTimeoutError:
                dt_loc = page.locator(
                    "input[type='date']:visible, input[placeholder*='/']:visible, input.flatpickr-input:visible"
                )
                dt_loc.nth(1).wait_for(state="visible", timeout=8000)
                is_dt_local = False

        if is_dt_local:
            s_inp = page.locator("input[type='datetime-local']:visible").nth(0)
            s_inp.fill(inicio)
            s_inp.dispatch_event("input")
            s_inp.dispatch_event("change")
            e_inp = page.locator("input[type='datetime-local']:visible").nth(1)
            e_inp.fill(fim)
            e_inp.dispatch_event("input")
            e_inp.dispatch_event("change")
        else:
            inp_type = (dt_loc.nth(0).get_attribute("type") or "").lower()
            if inp_type == "date":
                dt_loc.nth(0).fill(inicio.split("T")[0])
                dt_loc.nth(1).fill(fim.split("T")[0])
            else:
                def to_br(iso_str: str) -> str:
                    date_part, time_part = iso_str.split("T")
                    y, m, d = date_part.split("-")
                    return f"{d}/{m}/{y} {time_part[:5]}"

                dt_loc.nth(0).fill(to_br(inicio))
                dt_loc.nth(1).fill(to_br(fim))

    try:
        _fill_dates_once()
    except Exception:
        time.sleep(0.8)
        _fill_dates_once()

    prev_sig = get_report_state_signature(page)
    aplicar_btn = page.get_by_role("button", name=re.compile(r"Aplicar", re.I)).first
    try:
        with page.expect_response(is_pcnet_api_response, timeout=120000):
            aplicar_btn.click()
    except PlaywrightTimeoutError:
        pass
    wait_for_table_update(page, prev_sig, timeout_s=90.0, settle_s=1.5)

    if wait_nonzero_card:
        ini_date = inicio.split("T")[0]
        iy, im, idd = ini_date.split("-")
        expected_br = f"{idd}/{im}/{iy}"
        try:
            page.wait_for_function(
                """(expectedDate) => {
                    const rows = document.querySelectorAll('table tbody tr');
                    const bodyText = document.body?.innerText || '';
                    const zeroTot = /Tot\\.\\s*Valor\\s*Líquido\\s*[\\r\\n]+\\s*R\\$\\s*0,00/i.test(bodyText);
                    const hasPeriod = !bodyText.includes('Período:') || bodyText.includes(expectedDate);
                    return rows.length > 0 && !zeroTot && hasPeriod;
                }""",
                arg=expected_br,
                timeout=45000,
            )
        except PlaywrightTimeoutError:
            pass
        time.sleep(1.0)


def read_vendas_screen_total(page: Page) -> Decimal | None:
    """Lê o card roxo Total na tela de Rel. de Vendas."""
    raw = page.evaluate(
        """() => {
            const bodyText = document.body?.innerText || '';
            const match = bodyText.match(/(\\d+)\\s+Total\\s*[\\r\\n]+\\s*R\\$\\s*([\\d.,]+)/i);
            return match ? { count: parseInt(match[1], 10), valor: match[2] } : null;
        }"""
    )
    if not raw:
        return None
    print(f"[Vendas] Card Total na tela: {raw['count']} registros | R$ {raw['valor']}")
    return Decimal(raw["valor"].replace(".", "").replace(",", "."))


def read_produtos_screen_total(page: Page) -> Decimal | None:
    """Lê o card 'Tot. Valor Líquido' na tela de Rel. de Produtos."""
    raw = page.evaluate(
        """() => {
            const bodyText = document.body?.innerText || '';
            const match = bodyText.match(/Tot\\.\\s*Valor\\s*Líquido\\s*[\\r\\n]+\\s*R\\$\\s*([\\d.,]+)/i);
            return match ? match[1] : null;
        }"""
    )
    if not raw:
        return None
    print(f"[Produtos] Card Tot. Valor Líquido na tela: R$ {raw}")
    return Decimal(raw.replace(".", "").replace(",", "."))


def read_valorizacao_screen_totals(page: Page) -> dict[str, Decimal | None]:
    """Lê os cards 'CUSTO TOTAL' e 'VENDA TOTAL' da tela /valorizacao-estoque."""
    raw = page.evaluate(
        """() => {
            const bodyText = document.body?.innerText || '';
            const custoMatch = bodyText.match(/CUSTO\\s+TOTAL\\s*[\\r\\n]+\\s*(-?\\s*R\\$\\s*[\\d.,]+)/i);
            const vendaMatch = bodyText.match(/VENDA\\s+TOTAL\\s*[\\r\\n]+\\s*(-?\\s*R\\$\\s*[\\d.,]+)/i);
            return {
                custo: custoMatch ? custoMatch[1] : null,
                venda: vendaMatch ? vendaMatch[1] : null,
            };
        }"""
    )
    custo = parse_brl_decimal(raw["custo"]) if raw and raw.get("custo") else None
    venda = parse_brl_decimal(raw["venda"]) if raw and raw.get("venda") else None
    if custo is not None or venda is not None:
        print(f"[Estoque] Cards na tela -> Custo Total: {custo} | Venda Total: {venda}")
    return {"custo_total": custo, "venda_total": venda}


def set_page_size_5000(page: Page, page_size: str = "5000") -> None:
    """Altera paginação para o tamanho desejado (padrão 5000 registros por página)."""
    selects = page.locator("select:visible")
    page_select = None
    for idx in range(selects.count()):
        sel = selects.nth(idx)
        opts_text = sel.inner_text() or ""
        if page_size in opts_text and ("1000" in opts_text or "300" in opts_text):
            page_select = sel
            break

    if page_select is None:
        print(f"[Paginação] Seletor {page_size} não localizado; mantendo paginação atual.")
        return

    page_select.scroll_into_view_if_needed()
    try:
        if page_select.input_value() == page_size:
            print(f"[Paginação] Paginação já está em {page_size} registros por página.")
            return
    except Exception:
        pass

    prev_sig = get_report_state_signature(page)
    try:
        with page.expect_response(is_pcnet_api_response, timeout=120000):
            page_select.select_option(value=page_size)
    except PlaywrightTimeoutError:
        pass
    wait_for_table_update(page, prev_sig, timeout_s=90.0, settle_s=1.5)
    print(f"[Paginação] Tabela recarregada com {page.locator('table tbody tr').count()} linhas visíveis.")


def has_table_rows(page: Page, timeout_ms: int = 12000) -> bool:
    """Verifica se há linhas reais na tabela (sem abortar caso período esteja zerado)."""
    try:
        page.wait_for_function(
            """() => Array.from(document.querySelectorAll('table tbody tr'))
                .some(tr => tr.querySelectorAll('td').length > 1 && tr.innerText.trim() !== '')""",
            timeout=timeout_ms,
        )
        wait_loading_finish(page, 15000)
        return True
    except PlaywrightTimeoutError:
        return False


def wait_for_table_rows(page: Page, timeout_ms: int = 180000) -> None:
    """Aguarda linhas de dados reais antes de exportar."""
    try:
        page.wait_for_function(
            """() => Array.from(document.querySelectorAll('table tbody tr'))
                .some(tr => tr.querySelectorAll('td').length > 1 && tr.innerText.trim() !== '')""",
            timeout=timeout_ms,
        )
    except PlaywrightTimeoutError as exc:
        raise RuntimeError(
            "TABELA_VAZIA: o card tem valor, mas a tabela não carregou nenhuma linha. Exportação cancelada."
        ) from exc
    wait_loading_finish(page, 30000)
    print(f"[Paginação] Dados prontos: {page.locator('table tbody tr').count()} linhas.")


def get_first_row_signature(page: Page) -> str:
    return page.evaluate(
        """() => {
            const tr = document.querySelector('table tbody tr');
            return tr ? tr.innerText.trim() : '';
        }"""
    )


def find_export_excel_button(page: Page):
    """Localiza o botão de exportação Excel da tela ativa."""
    candidates = [
        page.locator("button:has-text('Gerar Excel'):visible, a:has-text('Gerar Excel'):visible").first,
        page.locator("button[title*='Excel' i]:visible, a[title*='Excel' i]:visible").first,
        page.locator("button:has(i.fa-file-excel):visible, button:has(i.fa-file-excel-o):visible").first,
    ]
    for loc in candidates:
        try:
            if loc.count() > 0 and loc.is_visible():
                return loc
        except Exception:
            continue

    exatamente_sel = page.locator("select:has(option:text-is('Exatamente')):visible").first
    if exatamente_sel.count() > 0:
        btn = page.locator("button:visible, a:visible").left_of(exatamente_sel).first
        if btn.count() > 0 and btn.is_visible():
            return btn

    raise RuntimeError("Botão de exportação Excel não encontrado na barra de ferramentas.")


def _advance_to_next_page(page: Page, first_sig: str, page_num: int, label: str = "Export") -> bool:
    """Clica em 'Próximo >' se habilitado e aguarda troca efetiva da tabela."""
    next_btn = page.locator("button:has-text('Próximo'):visible, a:has-text('Próximo'):visible").first
    if next_btn.count() == 0 or not next_btn.is_visible():
        return False

    is_disabled = next_btn.evaluate(
        """(el) => {
            const parent = el.closest('li');
            return (
                el.disabled === true ||
                el.getAttribute('disabled') !== null ||
                el.getAttribute('aria-disabled') === 'true' ||
                el.classList.contains('disabled') ||
                (parent && parent.classList.contains('disabled'))
            );
        }"""
    )
    if is_disabled:
        return False

    print(f"[{label}] Avançando para página {page_num + 1}...")
    try:
        with page.expect_response(is_pcnet_api_response, timeout=120000):
            next_btn.click()
    except PlaywrightTimeoutError:
        pass
    wait_loading_finish(page, 45000)

    try:
        page.wait_for_function(
            """(prevSig) => {
                const tr = document.querySelector('table tbody tr');
                return tr && tr.innerText.trim() !== prevSig;
            }""",
            arg=first_sig,
            timeout=25000,
        )
    except PlaywrightTimeoutError:
        print(f"[{label}] Aviso: tabela não mudou após Próximo; encerrando paginação.")
        return False
    return True


def export_all_pages(page: Page, raw_dir: Path, file_prefix: str) -> list[Path]:
    """Exporta todas as páginas carregadas (5000 por página) para raw_dir."""
    raw_dir.mkdir(parents=True, exist_ok=True)
    for stale_file in raw_dir.glob(f"{file_prefix}_pag*.xls*"):
        try:
            stale_file.unlink()
        except OSError:
            pass
    saved_files: list[Path] = []
    page_num = 1
    export_btn = find_export_excel_button(page)

    while True:
        first_sig = get_first_row_signature(page)
        print(f"[Export] Baixando página {page_num} ({file_prefix})...")

        with page.expect_download(timeout=90000) as download_info:
            export_btn.click()
            time.sleep(0.35)
            submenu = page.locator(
                ".dropdown-menu.show >> text=/excel|xlsx/i, [role='menu'] >> text=/excel|xlsx/i"
            ).first
            try:
                if submenu.count() > 0 and submenu.is_visible():
                    submenu.click()
            except Exception:
                pass

        download = download_info.value
        ext = Path(download.suggested_filename or "").suffix or ".xls"
        dest = raw_dir / f"{file_prefix}_pag{page_num}{ext}"
        download.save_as(str(dest))
        saved_files.append(dest)
        print(f"[Export] Salvo bruto: {dest.name} ({dest.stat().st_size} bytes)")

        if not _advance_to_next_page(page, first_sig, page_num, label="Export"):
            break
        page_num += 1

    return saved_files


def scrape_valorizacao_estoque_pages(page: Page) -> list[dict[str, str]]:
    """Extrai todas as linhas de todas as páginas da tabela em /valorizacao-estoque."""
    all_rows: list[dict[str, str]] = []
    page_num = 1

    while True:
        first_sig = get_first_row_signature(page)
        page_rows = page.evaluate(
            """() => {
                const table = document.querySelector('table');
                if (!table) return [];

                const ths = Array.from(table.querySelectorAll('thead th')).map(th =>
                    (th.innerText || '').trim().toLowerCase()
                );
                const findIdx = (patterns, fallback) => {
                    const idx = ths.findIndex(h => patterns.some(p => h.includes(p)));
                    return idx >= 0 ? idx : fallback;
                };

                const idxCodigo = findIdx(['código', 'codigo'], 1);
                const idxDesc = findIdx(['descrição', 'descricao', 'produto'], 2);
                const idxGtin = findIdx(['gtin', 'ean'], 3);
                const idxUn = findIdx(['unidade', 'unid'], 4);
                const idxSaldo = findIdx(['saldo'], 5);
                const idxCusto = findIdx(['preço custo', 'preco custo', 'pr. custo', 'custo'], 6);
                const idxVenda = findIdx(['preço venda', 'preco venda', 'pr. venda', 'venda'], 7);

                const rows = [];
                for (const tr of table.querySelectorAll('tbody tr')) {
                    const tds = Array.from(tr.querySelectorAll('td'));
                    if (tds.length < 8) continue;
                    const getText = (i) => (tds[i] ? (tds[i].innerText || '').trim() : '');
                    const codigo = getText(idxCodigo);
                    if (!codigo) continue;
                    rows.push({
                        codigo,
                        descricao: getText(idxDesc),
                        gtin: getText(idxGtin),
                        unidade: getText(idxUn),
                        saldo: getText(idxSaldo),
                        preco_custo: getText(idxCusto),
                        preco_venda: getText(idxVenda),
                    });
                }
                return rows;
            }"""
        )
        print(f"[Estoque] Página {page_num}: {len(page_rows)} linhas lidas.")
        all_rows.extend(page_rows)

        if not _advance_to_next_page(page, first_sig, page_num, label="Estoque"):
            break
        page_num += 1

    return all_rows


def extract_entradas_excel(
    page: Page,
    inicio_tag: str,
    fim_tag: str,
    raw_dir: Path,
    file_prefix: str,
) -> Path:
    """Abre Relatórios -> Fiscal -> Rel. de Entradas (Detalhado) e baixa o Excel do período."""
    print(f"[Nav] Abrindo Rel. de Entradas ({inicio_tag} a {fim_tag})...")
    ent_link = page.locator("a:has-text('Rel. de Entradas'):visible").first
    if ent_link.count() == 0:
        if page.locator("a:has-text('Fiscal'):visible").count() == 0:
            rel_menu = page.locator("a:has-text('Relatórios'):visible").first
            rel_menu.wait_for(state="visible", timeout=15000)
            rel_menu.click()
            time.sleep(0.5)
        fiscal_menu = page.locator("a:has-text('Fiscal'):visible").last
        fiscal_menu.wait_for(state="visible", timeout=10000)
        fiscal_menu.click()
        time.sleep(0.5)
        ent_link = page.locator("a:has-text('Rel. de Entradas'):visible").first

    ent_link.wait_for(state="visible", timeout=10000)
    ent_link.scroll_into_view_if_needed()
    ent_link.click()

    dl_btn = page.locator("button:has-text('Download Excel'):visible, a:has-text('Download Excel'):visible").first
    try:
        dl_btn.wait_for(state="visible", timeout=6000)
    except PlaywrightTimeoutError:
        ent_link.click(force=True)
        dl_btn.wait_for(state="visible", timeout=15000)

    detalhado_radio = page.locator("input[type='radio'][name='tipoRelatorio'][value='D']:visible").first
    if detalhado_radio.count() > 0 and not detalhado_radio.is_checked():
        detalhado_radio.check()

    dates = page.locator("input[type='date']:visible")
    dates.nth(0).wait_for(state="visible", timeout=10000)
    dates.nth(0).fill(inicio_tag)
    dates.nth(1).fill(fim_tag)
    time.sleep(0.3)

    raw_dir.mkdir(parents=True, exist_ok=True)
    dest = raw_dir / f"{file_prefix}.xlsx"
    print(f"[Entradas] Baixando Excel ({inicio_tag} a {fim_tag})...")
    with page.expect_download(timeout=90000) as dl_info:
        dl_btn.click()
    download = dl_info.value
    download.save_as(str(dest))
    print(f"[Entradas] Salvo bruto: {dest.name} ({dest.stat().st_size} bytes)")

    cancel_btn = page.locator("button:has-text('Cancelar'):visible").first
    if cancel_btn.count() > 0:
        try:
            cancel_btn.click()
            time.sleep(0.3)
        except Exception:
            pass

    return dest


def safe_logout(page: Page) -> None:
    """Encerra a sessão no PCNET ao final da execução."""
    try:
        sair_btn = page.locator("a:has-text('Sair'):visible, button:has-text('Sair'):visible").first
        if sair_btn.count() > 0 and sair_btn.is_visible():
            sair_btn.click(timeout=5000)
            time.sleep(0.8)
            print("[Cleanup] Sessão PCNET encerrada (Sair).")
    except Exception:
        pass


def _build_proxy_config() -> dict | None:
    server = (os.getenv("PCNET_PROXY_SERVER") or "").strip()
    if not server:
        return None
    cfg: dict[str, str] = {"server": server}
    user = (os.getenv("PCNET_PROXY_USERNAME") or "").strip()
    pwd = (os.getenv("PCNET_PROXY_PASSWORD") or "").strip()
    if user:
        cfg["username"] = user
    if pwd:
        cfg["password"] = pwd
    return cfg


def extract_pcnet_reports(
    pcnet_url: str,
    email: str,
    password: str,
    cnpj: str,
    inicio: str,
    fim: str,
    inicio_tag: str,
    fim_tag: str,
    run_vendas: bool,
    run_produtos: bool,
    run_estoque: bool,
    run_entradas: bool,
    raw_dir: Path,
    file_tag: str,
    headless: bool = True,
) -> dict:
    """Executa login e extrai os relatórios solicitados do PCNET WEB."""
    raw_dir.mkdir(parents=True, exist_ok=True)
    vendas_prefix = f"vendas_{file_tag}"
    produtos_prefix = f"produtos_vendidos_{file_tag}"
    entradas_prefix = f"entradas_produtos_{file_tag}"

    result: dict = {
        "vendas_raw_files": [],
        "vendas_screen_total": None,
        "produtos_raw_files": [],
        "produtos_screen_total": None,
        "estoque_raw_rows": [],
        "estoque_screen_totals": {},
        "entradas_raw_file": None,
    }

    proxy_cfg = _build_proxy_config()

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=headless,
            proxy=proxy_cfg,
            args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"],
        )
        context = browser.new_context(
            accept_downloads=True,
            viewport={"width": 1366, "height": 900},
            user_agent=USER_AGENT,
        )
        page = context.new_page()
        try:
            perform_login(page, pcnet_url, email, password, cnpj=cnpj)
            select_company_if_needed(page, cnpj)

            if run_vendas:
                open_fiscal_report(page, "Rel. de Vendas", "relatorio-vendas")
                apply_date_filter(page, inicio, fim)
                result["vendas_screen_total"] = read_vendas_screen_total(page)
                if has_table_rows(page):
                    set_page_size_5000(page, "5000")
                    wait_for_table_rows(page)
                    result["vendas_raw_files"] = export_all_pages(page, raw_dir, vendas_prefix)
                else:
                    print("[Vendas] Nenhuma linha retornada para o período (movimento zerado).")

            if run_produtos:
                open_fiscal_report(page, "Rel. de Produtos", "relatorio-produtos")
                apply_date_filter(page, inicio, fim, wait_nonzero_card=True)
                result["produtos_screen_total"] = read_produtos_screen_total(page)
                if has_table_rows(page):
                    set_page_size_5000(page, "5000")
                    wait_for_table_rows(page)
                    result["produtos_raw_files"] = export_all_pages(page, raw_dir, produtos_prefix)
                else:
                    print("[Produtos] Nenhuma linha retornada para o período (movimento zerado).")

            if run_estoque:
                open_pcnet_report(
                    page,
                    "Estoque",
                    "Valorização Estoque",
                    "valorizacao-estoque",
                    wait_apply=False,
                )
                wait_for_table_rows(page)
                set_page_size_5000(page, "5000")
                result["estoque_screen_totals"] = read_valorizacao_screen_totals(page)
                result["estoque_raw_rows"] = scrape_valorizacao_estoque_pages(page)

            if run_entradas:
                result["entradas_raw_file"] = extract_entradas_excel(
                    page, inicio_tag, fim_tag, raw_dir, entradas_prefix
                )
        except Exception:
            dump_debug(page, "sync_error")
            raise
        finally:
            safe_logout(page)
            context.close()
            browser.close()

    return result
