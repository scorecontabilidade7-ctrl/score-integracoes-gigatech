import os
import sys
import argparse
from pathlib import Path
from datetime import datetime, timedelta, timezone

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

from worker_oficina.database import get_active_clients
from worker_oficina.scraper import baixar_planilha_oficina, TMP_DIR
from worker_oficina.processor import importar_arquivo_xls


def limpar_tmp():
    """Remove planilhas temporárias da pasta tmp_downloads."""
    for f in TMP_DIR.iterdir():
        if f.is_file() and f.suffix.lower() in (".xls", ".xlsx"):
            try:
                f.unlink()
            except Exception as e:
                print(f"[AVISO] Falha ao remover {f}: {e}")


def parse_arguments():
    parser = argparse.ArgumentParser(description="Orquestrador do Robô Oficina Inteligente (Multi-tenant)")
    parser.add_argument("--client-id", type=str, help="UUID específico da loja em oficina_clientes_config")
    parser.add_argument("--mes", type=str, help="Mês alvo no formato MM/YYYY ou número 1-12")
    parser.add_argument("--ano", type=int, help="Ano alvo (ex: 2026) quando --mes for apenas número")
    parser.add_argument("--visivel", action="store_true", help="Abre o navegador visível")
    parser.add_argument("--apenas-baixar", action="store_true", help="Apenas baixa o .xls sem enviar ao Supabase")
    return parser.parse_args()


def resolver_meses_alvo(args, agora: datetime) -> list[str]:
    """Define a lista de meses (MM/YYYY) a processar, incluindo virada de mês até dia 5."""
    env_mes = (os.environ.get("OFICINA_MES") or "").strip()
    env_ano = (os.environ.get("OFICINA_ANO") or "").strip()

    mes_raw = (args.mes or env_mes or "").strip()
    ano_val = args.ano or (int(env_ano) if env_ano.isdigit() else agora.year)

    if mes_raw:
        if "/" in mes_raw:
            return [mes_raw]
        return [f"{int(mes_raw):02d}/{ano_val}"]

    meses = [agora.strftime("%m/%Y")]
    if agora.day <= 5:
        primeiro_dia = agora.replace(day=1)
        mes_anterior = (primeiro_dia - timedelta(days=1)).strftime("%m/%Y")
        meses.append(mes_anterior)
    return meses


def run_pipeline():
    args = parse_arguments()
    agora = datetime.now(TZ_BR)

    env_cid = (os.environ.get("OFICINA_CLIENTE_ID") or "").strip()
    target_client_id = args.client_id or (env_cid if env_cid and env_cid.upper() != "TODOS" else None)

    meses_alvo = resolver_meses_alvo(args, agora)

    print("=" * 60)
    print("[INICIO] INICIANDO WORKER OFICINA INTELIGENTE")
    print(f"[DATA] Hora Brasília: {agora.strftime('%d/%m/%Y %H:%M:%S')}")
    print(f"[ALVO] Meses: {', '.join(meses_alvo)}")
    print("=" * 60)

    clientes = get_active_clients(target_client_id)
    if not clientes:
        print("[AVISO] Nenhum cliente ativo encontrado na tabela oficina_clientes_config.")
        return

    print(f"[INFO] {len(clientes)} loja(s) ativa(s) encontrada(s).")

    sucessos = []
    falhas = []

    for cliente in clientes:
        cid = str(cliente["id"])
        nome = cliente.get("nome_loja", "Desconhecida")
        email = cliente.get("email_login_oficina")
        senha = cliente.get("senha_login_oficina")
        empresa_id = int(cliente.get("empresa_id") or 1)
        rpc_destino = cliente.get("rpc_destino") or "garage06_salvar_os"

        print("-" * 50)
        print(f"[LOJA] Processando: {nome} (ID: {cid} | empresa_id: {empresa_id})")

        if not email or not senha:
            msg = "Credenciais ausentes em oficina_clientes_config."
            print(f"[ERRO] {nome}: {msg}")
            falhas.append({"loja": nome, "erro": msg})
            continue

        loja_ok = True
        for mes_alvo in meses_alvo:
            limpar_tmp()
            try:
                xls_path = baixar_planilha_oficina(
                    email=email,
                    senha=senha,
                    mes_ano=mes_alvo,
                    headless=not args.visivel,
                    client_tag=cid[:8],
                )
                if not args.apenas_baixar:
                    ok_import = importar_arquivo_xls(
                        xls_path,
                        empresa_id=empresa_id,
                        rpc_name=rpc_destino,
                        executor_padrao=nome.upper(),
                    )
                    if not ok_import:
                        raise RuntimeError(f"Falha ao importar OSs de {mes_alvo} no Supabase.")
            except Exception as e:
                print(f"[ERRO] {nome} ({mes_alvo}): {e}")
                falhas.append({"loja": nome, "mes": mes_alvo, "erro": str(e)})
                loja_ok = False
            finally:
                limpar_tmp()

        if loja_ok:
            sucessos.append(nome)

    print("\n" + "=" * 60)
    print("[RESUMO] WORKER OFICINA FINALIZADO.")
    print(f"• Lojas com Sucesso: {len(sucessos)} -> {sucessos}")
    print(f"• Falhas registradas: {len(falhas)} -> {falhas}")
    print("=" * 60)

    if falhas:
        sys.exit(1)


if __name__ == "__main__":
    run_pipeline()
