from __future__ import annotations

import argparse
import calendar
import os
import shutil
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

try:
    from zoneinfo import ZoneInfo

    TZ_BR = ZoneInfo("America/Sao_Paulo")
except Exception:
    TZ_BR = timezone(timedelta(hours=-3))

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

CURRENT_DIR = Path(__file__).resolve().parent
sys.path.append(str(CURRENT_DIR.parent))

from worker_pcnet.cleaner import (
    clean_entradas_file,
    clean_produtos_files,
    clean_valorizacao_rows,
    clean_vendas_files,
)
from worker_pcnet.database import (
    call_supabase_rpc,
    get_active_clients,
    upload_records_in_batches,
)
from worker_pcnet.scraper import TMP_DIR, extract_pcnet_reports


def limpar_tmp() -> None:
    """Remove arquivos temporários de downloads anteriores."""
    if not TMP_DIR.exists():
        return
    for item in TMP_DIR.iterdir():
        if item.name == "debug":
            continue
        try:
            if item.is_dir():
                shutil.rmtree(item, ignore_errors=True)
            else:
                item.unlink()
        except Exception as exc:
            print(f"[AVISO] Falha ao remover {item}: {exc}")


def parse_arguments():
    parser = argparse.ArgumentParser(
        description="Orquestrador do Robô PCNET WEB (3A Frios / Multi-tenant)"
    )
    parser.add_argument("--client-id", type=str, help="UUID específico da loja em pcnet_clientes_config")
    parser.add_argument("--data-inicial", type=str, help="Data inicial (dd/mm/yyyy ou YYYY-MM-DD)")
    parser.add_argument("--data-final", type=str, help="Data final (dd/mm/yyyy ou YYYY-MM-DD)")
    parser.add_argument("--mes", type=str, help="Mês alvo (MM/YYYY ou YYYY-MM)")
    parser.add_argument("--inicio", type=str, help="Início ISO (YYYY-MM-DDTHH:MM ou YYYY-MM-DD)")
    parser.add_argument("--fim", type=str, help="Fim ISO (YYYY-MM-DDTHH:MM ou YYYY-MM-DD)")
    parser.add_argument(
        "--only",
        choices=["auto", "vendas", "produtos", "ambos", "estoque", "entradas", "todos"],
        default="auto",
        help="Escopo de extração (padrão: auto conforme horário)",
    )
    parser.add_argument("--visivel", action="store_true", help="Abre o navegador visível")
    parser.add_argument(
        "--apenas-baixar",
        action="store_true",
        help="Apenas baixa e trata os arquivos sem enviar ao Supabase",
    )
    return parser.parse_args()


def _parse_date_to_iso(raw: str) -> str:
    """Converte dd/mm/yyyy ou YYYY-MM-DD para YYYY-MM-DD."""
    val = raw.strip()
    if "/" in val:
        parts = val.split("/")
        if len(parts) == 3:
            d, m, y = parts
            return f"{int(y):04d}-{int(m):02d}-{int(d):02d}"
    if "T" in val:
        return val.split("T")[0]
    return val


def _month_bounds(year: int, month: int, max_day: int | None = None) -> tuple[str, str]:
    last_day = calendar.monthrange(year, month)[1]
    if max_day is not None:
        last_day = min(last_day, max_day)
    inicio = f"{year:04d}-{month:02d}-01T00:00"
    fim = f"{year:04d}-{month:02d}-{last_day:02d}T23:59"
    return inicio, fim


def resolve_execution_jobs(args, agora: datetime) -> list[dict]:
    """
    Define os blocos (período + relatórios) a executar.
    Otimizado para Supabase Free Plan:
      - 10:00 / 12:00 / 15:00: apenas D-0 (hoje) com vendas + produtos ('ambos').
      - 20:00 (fechamento): mês atual completo com 'todos' (vendas, produtos, estoque, entradas)
        + mês anterior ('ambos') nos dias 1 a 3.
    """
    env_di = (os.environ.get("PCNET_DATA_INICIAL") or "").strip()
    env_df = (os.environ.get("PCNET_DATA_FINAL") or "").strip()
    env_mes = (os.environ.get("PCNET_MES") or "").strip()
    env_only = (os.environ.get("PCNET_ONLY") or "").strip().lower()

    only_mode = args.only if args.only != "auto" else (env_only or "auto")
    if only_mode not in ("auto", "vendas", "produtos", "ambos", "estoque", "entradas", "todos"):
        only_mode = "auto"

    # 1) Datas explícitas (--data-inicial / --data-final / --inicio / --fim)
    di_raw = args.data_inicial or args.inicio or env_di
    df_raw = args.data_final or args.fim or env_df
    if di_raw or df_raw:
        ini_date = _parse_date_to_iso(di_raw or df_raw)
        fim_date = _parse_date_to_iso(df_raw or di_raw)
        inicio = di_raw if (di_raw and "T" in di_raw) else f"{ini_date}T00:00"
        fim = df_raw if (df_raw and "T" in df_raw) else f"{fim_date}T23:59"
        scope = "ambos" if only_mode == "auto" else only_mode
        return [{"inicio": inicio, "fim": fim, "scope": scope, "label": f"Manual ({ini_date} a {fim_date})"}]

    # 2) Mês explícito (--mes / PCNET_MES)
    mes_raw = (args.mes or env_mes).strip()
    if mes_raw:
        if "/" in mes_raw:
            mm, yyyy = mes_raw.split("/")
            year, month = int(yyyy), int(mm)
        elif "-" in mes_raw:
            yyyy, mm = mes_raw.split("-")
            year, month = int(yyyy), int(mm)
        else:
            year, month = agora.year, int(mes_raw)
        max_d = agora.day if (year == agora.year and month == agora.month) else None
        inicio, fim = _month_bounds(year, month, max_day=max_d)
        scope = "todos" if only_mode == "auto" else only_mode
        return [{"inicio": inicio, "fim": fim, "scope": scope, "label": f"Mês {month:02d}/{year:04d}"}]

    # 3) Execução automática agendada (ou disparo manual sem filtros)
    if only_mode != "auto":
        if only_mode == "todos":
            inicio, fim = _month_bounds(agora.year, agora.month, max_day=agora.day)
            return [{"inicio": inicio, "fim": fim, "scope": "todos", "label": f"Mês atual ({agora.strftime('%m/%Y')})"}]
        today_iso = agora.strftime("%Y-%m-%d")
        return [{"inicio": f"{today_iso}T00:00", "fim": f"{today_iso}T23:59", "scope": only_mode, "label": f"Hoje ({today_iso})"}]

    # Modo 'auto': Seg-Sáb 20:00 e Domingo 14:00 fazem fechamento completo; demais horários apenas D-0 (ambos)
    is_closure = (agora.hour >= 20) or (agora.weekday() == 6 and agora.hour >= 14)
    if is_closure:
        inicio, fim = _month_bounds(agora.year, agora.month, max_day=agora.day)
        jobs = [
            {
                "inicio": inicio,
                "fim": fim,
                "scope": "todos",
                "label": f"Fechamento diário ({agora.strftime('%m/%Y')})",
            }
        ]
        if agora.day <= 3:
            prev_last_day = agora.replace(day=1) - timedelta(days=1)
            p_ini, p_fim = _month_bounds(prev_last_day.year, prev_last_day.month)
            jobs.append(
                {
                    "inicio": p_ini,
                    "fim": p_fim,
                    "scope": "ambos",
                    "label": f"Fechamento mês anterior ({prev_last_day.strftime('%m/%Y')})",
                }
            )
        return jobs

    today_iso = agora.strftime("%Y-%m-%d")
    return [
        {
            "inicio": f"{today_iso}T00:00",
            "fim": f"{today_iso}T23:59",
            "scope": "ambos",
            "label": f"Parcial D-0 ({today_iso})",
        }
    ]


def _scope_flags(scope: str) -> tuple[bool, bool, bool, bool]:
    run_vendas = scope in ("vendas", "ambos", "todos")
    run_produtos = scope in ("produtos", "ambos", "todos")
    run_estoque = scope in ("estoque", "todos")
    run_entradas = scope in ("entradas", "todos")
    return run_vendas, run_produtos, run_estoque, run_entradas


def process_job_for_client(
    cliente: dict,
    job: dict,
    agora: datetime,
    headless: bool,
    upload_supabase: bool,
) -> None:
    cid = str(cliente["id"])
    nome = cliente.get("nome_loja", "Desconhecida")
    email = (cliente.get("email_login_pcnet") or "").strip()
    senha = (cliente.get("senha_login_pcnet") or "").strip()
    pcnet_url = (cliente.get("pcnet_url") or "https://pcnetsistemas.acess.app/login").strip()
    cnpj = (cliente.get("cnpj") or "").strip()

    if not email or not senha:
        raise RuntimeError(f"Credenciais ausentes em pcnet_clientes_config para {nome}.")

    inicio = job["inicio"]
    fim = job["fim"]
    scope = job["scope"]
    inicio_tag = inicio.split("T")[0]
    fim_tag = fim.split("T")[0]
    today_tag = agora.strftime("%Y-%m-%d")
    file_tag = f"{cid[:8]}_{inicio_tag}_a_{fim_tag}"

    run_vendas, run_produtos, run_estoque, run_entradas = _scope_flags(scope)

    print(
        f"[JOB] {nome} | {job['label']} | Escopo: {scope} | "
        f"Período: {inicio} -> {fim}"
    )

    limpar_tmp()
    raw_dir = TMP_DIR / f"raw_{cid[:8]}"
    out_dir = TMP_DIR / f"out_{cid[:8]}"
    out_dir.mkdir(parents=True, exist_ok=True)

    extracted = extract_pcnet_reports(
        pcnet_url=pcnet_url,
        email=email,
        password=senha,
        cnpj=cnpj,
        inicio=inicio,
        fim=fim,
        inicio_tag=inicio_tag,
        fim_tag=fim_tag,
        run_vendas=run_vendas,
        run_produtos=run_produtos,
        run_estoque=run_estoque,
        run_entradas=run_entradas,
        raw_dir=raw_dir,
        file_tag=file_tag,
        headless=headless,
    )

    # 1) Vendas
    if run_vendas and extracted["vendas_raw_files"]:
        vendas_xlsx = out_dir / f"vendas_{file_tag}_tratado.xlsx"
        vendas_summary = clean_vendas_files(
            extracted["vendas_raw_files"], vendas_xlsx, empresa_cnpj=cnpj
        )
        print(
            f"[Vendas Tratado] {vendas_summary['rows']} linhas | "
            f"Soma: R$ {vendas_summary['total_valor']:.2f}"
        )
        if upload_supabase and vendas_summary["records"]:
            saved = upload_records_in_batches(
                "d3af_upsert_vendas", vendas_summary["records"]
            )
            vendas_screen_total = extracted["vendas_screen_total"]
            call_supabase_rpc(
                "d3af_insert_sync_log",
                {
                    "p_log": {
                        "relatorio": "vendas",
                        "periodo_inicio": f"{inicio}:00-03:00",
                        "periodo_fim": f"{fim}:59-03:00",
                        "status": "success",
                        "registros_lidos": vendas_summary["rows"],
                        "registros_gravados": saved,
                        "valor_tela": str(vendas_screen_total) if vendas_screen_total is not None else "",
                        "valor_arquivo": f"{vendas_summary['total_valor']:.2f}",
                    }
                },
            )
            print(f"[Supabase] {saved} registro(s) gravado(s) em dashboard_3afrios.vendas.")

    # 2) Produtos Vendidos
    if run_produtos and extracted["produtos_raw_files"]:
        produtos_xlsx = out_dir / f"produtos_{file_tag}_tratado.xlsx"
        produtos_summary = clean_produtos_files(
            extracted["produtos_raw_files"],
            produtos_xlsx,
            empresa_cnpj=cnpj,
            periodo_inicio=inicio_tag,
            periodo_fim=fim_tag,
        )
        print(
            f"[Produtos Tratado] {produtos_summary['rows']} linhas | "
            f"Vr.Liq: R$ {produtos_summary['total_liquido']:.2f}"
        )
        produtos_screen_total = extracted["produtos_screen_total"]
        if produtos_screen_total is not None and abs(
            produtos_summary["total_liquido"] - produtos_screen_total
        ) > Decimal("0.01"):
            raise RuntimeError(
                f"Divergência em produtos: arquivo R$ {produtos_summary['total_liquido']:.2f} "
                f"!= card da tela R$ {produtos_screen_total:.2f}."
            )
        if upload_supabase and produtos_summary["records"]:
            saved = upload_records_in_batches(
                "d3af_upsert_produtos_vendidos", produtos_summary["records"]
            )
            call_supabase_rpc(
                "d3af_insert_sync_log",
                {
                    "p_log": {
                        "relatorio": "produtos",
                        "periodo_inicio": f"{inicio}:00-03:00",
                        "periodo_fim": f"{fim}:59-03:00",
                        "status": "success",
                        "registros_lidos": produtos_summary["rows"],
                        "registros_gravados": saved,
                        "valor_tela": str(produtos_screen_total) if produtos_screen_total is not None else "",
                        "valor_arquivo": f"{produtos_summary['total_liquido']:.2f}",
                    }
                },
            )
            print(f"[Supabase] {saved} registro(s) gravado(s) em dashboard_3afrios.produtos_vendidos.")

    # 3) Estoque Atual
    if run_estoque and extracted["estoque_raw_rows"]:
        estoque_xlsx = out_dir / f"estoque_atual_{today_tag}_tratado.xlsx"
        estoque_summary = clean_valorizacao_rows(
            extracted["estoque_raw_rows"], estoque_xlsx, empresa_cnpj=cnpj
        )
        print(
            f"[Estoque Tratado] {estoque_summary['rows']} SKUs | "
            f"Custo Pos: R$ {estoque_summary['total_custo_pos']:.2f} | "
            f"Negativos: {estoque_summary['negative_count']}"
        )
        if upload_supabase and estoque_summary["records"]:
            saved = upload_records_in_batches(
                "d3af_upsert_estoque_atual",
                estoque_summary["records"],
                replace_first_batch=True,
            )
            custo_tela = extracted["estoque_screen_totals"].get("custo_total")
            call_supabase_rpc(
                "d3af_insert_sync_log",
                {
                    "p_log": {
                        "relatorio": "estoque_atual",
                        "periodo_inicio": f"{today_tag}T00:00:00-03:00",
                        "periodo_fim": f"{today_tag}T23:59:59-03:00",
                        "status": "success",
                        "registros_lidos": estoque_summary["rows"],
                        "registros_gravados": saved,
                        "valor_tela": str(custo_tela) if custo_tela is not None else "",
                        "valor_arquivo": f"{estoque_summary['total_custo_all']:.2f}",
                    }
                },
            )
            print(f"[Supabase] {saved} SKU(s) atualizado(s) em dashboard_3afrios.estoque_atual.")

    # 4) Entradas de Produtos
    entradas_raw_file = extracted["entradas_raw_file"]
    if run_entradas and entradas_raw_file and entradas_raw_file.exists():
        entradas_xlsx = out_dir / f"entradas_{file_tag}_tratado.xlsx"
        entradas_summary = clean_entradas_file(
            entradas_raw_file,
            entradas_xlsx,
            empresa_cnpj=cnpj,
            periodo_inicio=inicio_tag,
        )
        print(
            f"[Entradas Tratado] {entradas_summary['rows']} linhas | "
            f"Valor Contábil: R$ {entradas_summary['total_valor']:.2f}"
        )
        if upload_supabase and entradas_summary["records"]:
            saved = upload_records_in_batches(
                "d3af_upsert_entradas_produtos", entradas_summary["records"]
            )
            call_supabase_rpc(
                "d3af_insert_sync_log",
                {
                    "p_log": {
                        "relatorio": "entradas",
                        "periodo_inicio": f"{inicio_tag}T00:00:00-03:00",
                        "periodo_fim": f"{fim_tag}T23:59:59-03:00",
                        "status": "success",
                        "registros_lidos": entradas_summary["rows"],
                        "registros_gravados": saved,
                        "valor_tela": f"{entradas_summary['total_valor']:.2f}",
                        "valor_arquivo": f"{entradas_summary['total_valor']:.2f}",
                    }
                },
            )
            print(f"[Supabase] {saved} registro(s) gravado(s) em dashboard_3afrios.entradas_produtos.")

    limpar_tmp()


def run_pipeline() -> None:
    args = parse_arguments()
    agora = datetime.now(TZ_BR)

    env_cid = (os.environ.get("PCNET_CLIENTE_ID") or "").strip()
    target_client_id = args.client_id or (
        env_cid if env_cid and env_cid.upper() != "TODOS" else None
    )

    jobs = resolve_execution_jobs(args, agora)

    print("=" * 60)
    print("[INICIO] INICIANDO WORKER PCNET WEB")
    print(f"[DATA] Hora Brasília: {agora.strftime('%d/%m/%Y %H:%M:%S')}")
    print(f"[JOBS] {', '.join(j['label'] for j in jobs)}")
    print("=" * 60)

    clientes = get_active_clients(target_client_id)
    if not clientes:
        print("[AVISO] Nenhum cliente ativo encontrado na tabela pcnet_clientes_config.")
        return

    print(f"[INFO] {len(clientes)} loja(s) ativa(s) encontrada(s).")

    sucessos: list[str] = []
    falhas: list[dict] = []

    for cliente in clientes:
        nome = cliente.get("nome_loja", "Desconhecida")
        print("-" * 50)
        try:
            for job in jobs:
                process_job_for_client(
                    cliente=cliente,
                    job=job,
                    agora=agora,
                    headless=not args.visivel,
                    upload_supabase=not args.apenas_baixar,
                )
            sucessos.append(nome)
        except Exception as exc:
            print(f"[ERRO] {nome}: {exc}", file=sys.stderr)
            falhas.append({"loja": nome, "erro": str(exc)})

    print("=" * 60)
    print(f"[RESUMO] Sucessos: {len(sucessos)} | Falhas: {len(falhas)}")
    if falhas:
        for f in falhas:
            print(f" - FALHA {f['loja']}: {f['erro']}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    run_pipeline()
