import os
import xlrd
from .database import salvar_os_rpc


def converter_data_excel(val, wb, como_iso_timestamp: bool = False):
    """Converte data serial do Excel (.xls) para string YYYY-MM-DD ou ISO timestamp."""
    if isinstance(val, (int, float)) and val > 1000:
        try:
            dt = xlrd.xldate_as_datetime(val, wb.datemode)
            if como_iso_timestamp:
                return dt.strftime("%Y-%m-%dT%H:%M:%S")
            return dt.strftime("%Y-%m-%d")
        except Exception:
            return None
    return None


def importar_arquivo_xls(
    caminho_arquivo: str,
    empresa_id: int = 1,
    rpc_name: str = "garage06_salvar_os",
    executor_padrao: str = "GARAGE 06",
) -> bool:
    """Lê a planilha .xls do Oficina Inteligente, agrupa por OS e grava no Supabase via RPC."""
    print(f"[PROCESS] Abrindo planilha: {caminho_arquivo}")
    if not os.path.exists(caminho_arquivo):
        print(f"[ERRO] Arquivo não encontrado: {caminho_arquivo}")
        return False

    wb = xlrd.open_workbook(caminho_arquivo)
    sheet = wb.sheet_by_index(0)
    print(f"[PROCESS] Planilha: '{sheet.name}' | Total de linhas: {sheet.nrows}")

    os_dict = {}

    for r in range(3, sheet.nrows):
        row = sheet.row_values(r)
        if not any(row) or not row[0]:
            continue

        try:
            os_id = int(float(row[0]))
        except Exception:
            continue

        if os_id not in os_dict:
            dt_os = converter_data_excel(row[1], wb)
            dt_fin = converter_data_excel(row[7], wb, como_iso_timestamp=True)
            dt_fat = converter_data_excel(row[9], wb)

            os_dict[os_id] = {
                "os_id": os_id,
                "empresa_id": empresa_id,
                "data_os": dt_os,
                "cliente_nome": str(row[2]).strip() or "Não informado",
                "pesquisa": str(row[3]).strip() or "Não informado",
                "responsavel": str(row[4]).strip() or "Não informado",
                "veiculo_placa": str(row[5]).strip() or "",
                "veiculo_modelo": str(row[6]).strip() or "Não informado",
                "data_finalizada": dt_fin,
                "situacao": str(row[8]).strip() or "Finalizada",
                "data_faturamento": dt_fat,
                "valor_total": 0.0,
                "custo_total": 0.0,
                "lucro_bruto": 0.0,
                "itens": [],
            }

        v_unit = float(row[14]) if row[14] != "" else 0.0
        qtd = float(row[15]) if row[15] != "" else 1.0
        v_tot = float(row[16]) if row[16] != "" else 0.0
        c_unit = float(row[17]) if row[17] != "" else 0.0
        c_tot = float(row[18]) if row[18] != "" else 0.0

        item_registro = {
            "codigo_item": str(row[10]).strip(),
            "descricao_item": str(row[11]).strip() or "Item",
            "grupo": str(row[12]).strip() or "",
            "area": str(row[13]).strip().upper() or "ITEM",
            "valor_unitario": v_unit,
            "quantidade": qtd,
            "valor_total": v_tot,
            "custo_unitario": c_unit,
            "custo_total": c_tot,
            "executor": str(row[19]).strip() or executor_padrao,
        }

        os_dict[os_id]["itens"].append(item_registro)
        os_dict[os_id]["valor_total"] += v_tot
        os_dict[os_id]["custo_total"] += c_tot
        os_dict[os_id]["lucro_bruto"] += v_tot - c_tot

    total_os = len(os_dict)
    total_itens = sum(len(o["itens"]) for o in os_dict.values())
    total_faturamento = sum(o["valor_total"] for o in os_dict.values())
    print(f"[PROCESS] Identificadas {total_os} OSs distintas com {total_itens} itens.")
    print(f"[PROCESS] Faturamento total calculado: R$ {total_faturamento:,.2f}")

    if total_os == 0:
        print("[AVISO] Nenhuma OS válida encontrada na planilha.")
        return True

    print(f"[BD] Enviando dados para o Supabase via RPC '{rpc_name}'...")
    salvas = 0
    erros = 0

    for os_id, dados in os_dict.items():
        payload_os = {
            "os_id": dados["os_id"],
            "empresa_id": dados["empresa_id"],
            "data_os": dados["data_os"],
            "cliente_nome": dados["cliente_nome"],
            "pesquisa": dados["pesquisa"],
            "responsavel": dados["responsavel"],
            "veiculo_modelo": dados["veiculo_modelo"],
            "veiculo_placa": dados["veiculo_placa"],
            "situacao": dados["situacao"],
            "data_finalizada": dados["data_finalizada"],
            "data_faturamento": dados["data_faturamento"],
            "valor_total": round(dados["valor_total"], 2),
            "custo_total": round(dados["custo_total"], 2),
            "lucro_bruto": round(dados["lucro_bruto"], 2),
        }

        try:
            salvar_os_rpc(rpc_name, payload_os, dados["itens"])
            salvas += 1
            if salvas % 25 == 0 or salvas == total_os:
                print(f"[BD] Processadas {salvas}/{total_os} OSs...")
        except Exception as e:
            erros += 1
            print(f"[ERRO] Falha ao salvar OS #{os_id}: {e}")

    print("=" * 60)
    print(f"[AUDITORIA] Importação concluída | Salvas: {salvas} | Erros: {erros}")
    print("=" * 60)
    return erros == 0
