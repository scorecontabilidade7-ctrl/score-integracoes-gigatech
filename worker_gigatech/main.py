import os
import sys
import shutil
from datetime import datetime, timedelta, timezone
from dotenv import load_dotenv

try:
    from zoneinfo import ZoneInfo
    TZ_BR = ZoneInfo("America/Sao_Paulo")
except Exception:
    TZ_BR = timezone(timedelta(hours=-3))

from database import get_active_clients
from scraper import extrair_dados, TMP_DIR
from processor import (
    process_vendas_excel,
    process_vendedores_pdf,
    process_ranking_pdf,
    process_clientes_novos,
    process_estoque_excel,
    process_fechamento_caixa
)

load_dotenv()

def limpar_tmp():
    """Apaga os arquivos temporários da pasta de downloads."""
    print("[SISTEMA] Limpando pasta temporária...")
    for filename in os.listdir(TMP_DIR):
        file_path = os.path.join(TMP_DIR, filename)
        try:
            if os.path.isfile(file_path):
                os.remove(file_path)
        except Exception as e:
            print(f"[ERRO] Falha ao deletar {file_path}: {e}")

def main():
    print("="*60)
    print(" INICIANDO ORQUESTRADOR GIGA TECH V2 (MULTI-TENANT)")
    print("="*60)
    
    # Parâmetros do Kestra via env vars (ou default)
    cliente_id = os.getenv("KESTRA_CLIENTE_ID")
    if cliente_id and cliente_id.strip().upper() == "TODOS":
        cliente_id = None

    # Se não vier data, significa que rodou pelo Cron (Agendador horário). Pegamos D-0 (hoje em Brasília).
    hoje = datetime.now(TZ_BR).strftime("%d/%m/%Y")
    
    data_inicial = os.getenv("KESTRA_DATA_INICIAL") or hoje
    data_final = os.getenv("KESTRA_DATA_FINAL") or hoje
    
    print(f"[PARAMS] Cliente ID: {cliente_id or 'TODOS'}")
    print(f"[PARAMS] Período: {data_inicial} até {data_final}\n")

    # 2. BUSCAR CLIENTES
    clientes = get_active_clients(cliente_id)
    if not clientes:
        print("[AVISO] Nenhum cliente ativo encontrado para processar.")
        sys.exit(0)
        
    print(f"[BD] {len(clientes)} cliente(s) ativo(s) encontrado(s).")
    
    # 3. LOOP DE CLIENTES
    for cliente in clientes:
        nome_loja = cliente.get("nome_loja", "Desconhecida")
        cid = str(cliente["id"])
        
        print("\n" + "-"*50)
        print(f"[CLIENTE] Iniciando processamento: {nome_loja} ({cid})")
        print("-"*50)
        
        # Limpar antes de iniciar o cliente
        limpar_tmp()
        
        # Extrair dados (Playwright)
        arquivos = extrair_dados(cliente, data_inicial, data_final)
        
        if not arquivos:
            print(f"[ERRO] Falha ao extrair dados do cliente {nome_loja}. Pulando para o próximo.")
            continue
            
        # 3) Limpar e Processar Arquivos Individualmente (Idempotência sob demanda)
        from database import (
            clean_vendas,
            clean_vendedores,
            clean_ranking_vendedores,
            clean_clientes_novos,
            clean_estoque,
            clean_fechamento_caixa
        )

        vendas = arquivos.get("vendas_excel")
        if vendas:
            try:
                clean_vendas(cid, data_inicial, data_final)
                process_vendas_excel(vendas, cid)
            except Exception as e:
                print(f"[ERRO] Falha ao limpar/processar vendas do cliente {nome_loja}: {e}")
        
        vendedores = arquivos.get("vendedores_pdf")
        if vendedores:
            try:
                clean_vendedores(cid, data_inicial, data_final)
                process_vendedores_pdf(vendedores, cid)
            except Exception as e:
                print(f"[ERRO] Falha ao limpar/processar vendedores do cliente {nome_loja}: {e}")
        
        ranking = arquivos.get("ranking_pdf")
        if ranking:
            if data_inicial == data_final:
                try:
                    clean_ranking_vendedores(cid, data_inicial, data_final)
                    process_ranking_pdf(ranking, cid, nome_loja=nome_loja, save_to_db=True)
                except Exception as e:
                    print(f"[ERRO] Falha ao limpar/processar ranking de vendedores do cliente {nome_loja}: {e}")
            else:
                print(f"[AVISO] Ranking não gravado no banco pois o período não é diário ({data_inicial} até {data_final}).")
        
        clientes_pdf = arquivos.get("clientes_pdf")
        if clientes_pdf:
            try:
                clean_clientes_novos(cid, data_inicial, data_final)
                process_clientes_novos(clientes_pdf, cid)
            except Exception as e:
                print(f"[ERRO] Falha ao limpar/processar clientes novos do cliente {nome_loja}: {e}")
        
        estoque = arquivos.get("estoque_excel")
        if estoque:
            try:
                clean_estoque(cid)
                process_estoque_excel(estoque, cid)
            except Exception as e:
                print(f"[ERRO] Falha ao limpar/processar estoque do cliente {nome_loja}: {e}")

        fechamento = arquivos.get("fechamento_pdf")
        if fechamento:
            try:
                clean_fechamento_caixa(cid, data_inicial, data_final)
                process_fechamento_caixa(fechamento, cid)
            except Exception as e:
                print(f"[ERRO] Falha ao limpar/processar fechamento do caixa do cliente {nome_loja}: {e}")
        
        print(f"[CLIENTE] Processamento concluído para: {nome_loja}")

    # Limpeza final
    limpar_tmp()
    print("\n" + "="*60)
    print(" ORQUESTRADOR FINALIZADO COM SUCESSO!")
    print("="*60)

if __name__ == "__main__":
    main()
