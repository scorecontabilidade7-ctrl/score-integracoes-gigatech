"""
Tratamento e limpeza das planilhas exportadas pelo PCNET WEB (.xls em CSV ';').
Remove espaços normais e invisíveis (\xa0, \u200b, \ufeff), separa quantidade e
unidade, converte datas e valores monetários para tipos nativos do Excel, gera
arquivos .xlsx reais prontos para Soma/Média/Contagem/Filtros e produz registros
normalizados com chave_unica determinística para carga no Supabase.
"""

import argparse
import csv
import hashlib
import re
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Iterable

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter


BRL_CURRENCY_FMT = "R$ #,##0.00"
QTY_FMT = "#,##0.000"
DATE_TIME_FMT = "dd/mm/yyyy hh:mm"
INT_FMT = "0"
DEFAULT_CNPJ = "41.539.007/0002-44"


def clean_text(value: str | None) -> str:
    """Remove espaços nas pontas e caracteres invisíveis (NBSP, ZWSP, BOM)."""
    if value is None:
        return ""
    normalized = (
        str(value)
        .replace("\u00a0", " ")
        .replace("\u200b", "")
        .replace("\ufeff", "")
        .replace("\r", " ")
        .replace("\n", " ")
        .replace("\t", " ")
    )
    return re.sub(r" +", " ", normalized).strip()


def safe_excel_text(value: str | None) -> str:
    """Limpa texto e protege contra CSV/Excel Formula Injection."""
    txt = clean_text(value)
    if txt and txt[0] in ("=", "+", "-", "@"):
        return f"'{txt}"
    return txt


def parse_brl_decimal(value: str | float | int | None) -> Decimal:
    """Converte string monetária BR (' R$\\xa01.574,19 ', '-R$ 511.078,92', '1,491,75') em Decimal exato."""
    if value is None:
        return Decimal("0.00")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return Decimal(str(value))
    txt = re.sub(r"\s+", "", clean_text(str(value)).replace("R$", "").replace("%", ""))
    if not txt:
        return Decimal("0.00")
    if "," in txt:
        if txt.count(",") > 1:
            int_part, dec_part = txt.rsplit(",", 1)
            txt = int_part.replace(".", "").replace(",", "") + "." + dec_part
        else:
            txt = txt.replace(".", "").replace(",", ".")
    try:
        return Decimal(txt)
    except InvalidOperation as exc:
        raise ValueError(f"Valor monetário inválido: {value!r}") from exc


def parse_qty_and_unit(value: str | None) -> tuple[Decimal, str]:
    """Separa string como '72.768 KG' ou '1.000 UN' em (Decimal, unidade)."""
    txt = clean_text(value)
    if not txt:
        return Decimal("0.000"), ""
    parts = txt.split(" ", 1)
    num_raw = parts[0]
    unit = parts[1].strip().upper() if len(parts) > 1 else ""

    if "," in num_raw:
        num_norm = num_raw.replace(".", "").replace(",", ".")
    else:
        num_norm = num_raw

    try:
        return Decimal(num_norm), unit
    except InvalidOperation as exc:
        raise ValueError(f"Quantidade inválida: {value!r}") from exc


def parse_br_datetime(value: str | None) -> datetime:
    """Converte 'DD/MM/YYYY HH:MM' (ou com segundos) em datetime nativo."""
    txt = clean_text(value)
    for fmt in ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y"):
        try:
            return datetime.strptime(txt, fmt)
        except ValueError:
            continue
    raise ValueError(f"Data/hora inválida: {value!r}")


def _sha256_key(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _infer_period_from_filenames(input_paths: list[Path]) -> tuple[str, str]:
    """Tenta inferir (YYYY-MM-DD, YYYY-MM-DD) do nome dos arquivos."""
    for p in input_paths:
        m = re.search(r"(\d{4}-\d{2}-\d{2})_a_(\d{4}-\d{2}-\d{2})", p.name)
        if m:
            return m.group(1), m.group(2)
    today_iso = datetime.now().strftime("%Y-%m-%d")
    return today_iso, today_iso


def _read_pcnet_csv_rows(input_paths: Iterable[Path]) -> list[dict[str, str]]:
    """Lê e normaliza cabeçalhos/valores de uma ou mais páginas CSV ';' do PCNET."""
    all_rows: list[dict[str, str]] = []
    for path in input_paths:
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f, delimiter=";")
            if not reader.fieldnames:
                continue
            clean_fields = [clean_text(col) for col in reader.fieldnames]
            for raw_row in reader:
                row_dict = {
                    clean_fields[idx]: clean_text(val)
                    for idx, (_, val) in enumerate(raw_row.items())
                    if idx < len(clean_fields)
                }
                if any(row_dict.values()):
                    all_rows.append(row_dict)
    return all_rows


def style_worksheet(ws, widths_hint: dict[int, int] | None = None) -> None:
    """Aplica cabeçalho estilizado, filtro automático, congelamento e largura."""
    header_fill = PatternFill(start_color="0F4C81", end_color="0F4C81", fill_type="solid")
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")

    for cell in ws[1]:
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center")

    ws.row_dimensions[1].height = 24
    ws.freeze_panes = "A2"
    if ws.max_row >= 1 and ws.max_column >= 1:
        ws.auto_filter.ref = f"A1:{get_column_letter(ws.max_column)}{ws.max_row}"

    for col_idx in range(1, ws.max_column + 1):
        max_len = len(str(ws.cell(row=1, column=col_idx).value or ""))
        for row_idx in range(2, min(ws.max_row + 1, 250)):
            val = ws.cell(row=row_idx, column=col_idx).value
            if val is None:
                continue
            max_len = max(max_len, len(str(val)))
        hint = widths_hint.get(col_idx, 0) if widths_hint else 0
        ws.column_dimensions[get_column_letter(col_idx)].width = min(max(max_len + 4, hint, 11), 50)


def clean_vendas_files(
    input_paths: list[Path],
    output_xlsx: Path,
    empresa_cnpj: str = DEFAULT_CNPJ,
) -> dict:
    """Limpa e consolida arquivos brutos do Rel. de Vendas em .xlsx e registros normalizados."""
    raw_rows = _read_pcnet_csv_rows(input_paths)
    wb = Workbook()
    ws = wb.active
    ws.title = "Vendas"

    headers = ["Tipo", "Número", "Data", "Valor", "Cliente", "Operador"]
    ws.append(headers)

    total_valor = Decimal("0.00")
    records: list[dict] = []
    seen_base_keys: Counter[str] = Counter()

    for row in raw_rows:
        tipo_clean = clean_text(row.get("Tipo"))
        num_str = clean_text(row.get("Número"))
        numero: int | str = int(num_str) if num_str.isdigit() else safe_excel_text(num_str)
        dt = parse_br_datetime(row.get("Data"))
        valor = parse_brl_decimal(row.get("Valor"))
        cliente_clean = clean_text(row.get("Cliente")) or "CONSUMIDOR"
        operador_clean = clean_text(row.get("Operador")) or "SEM OPERADOR"

        total_valor += valor

        # Escreve no Excel limpo (com proteção contra Formula Injection)
        ws.append(
            [
                safe_excel_text(tipo_clean),
                numero,
                dt,
                float(valor),
                safe_excel_text(cliente_clean),
                safe_excel_text(operador_clean),
            ]
        )
        r_idx = ws.max_row
        if isinstance(numero, int):
            ws.cell(row=r_idx, column=2).number_format = INT_FMT
        ws.cell(row=r_idx, column=3).number_format = DATE_TIME_FMT
        ws.cell(row=r_idx, column=4).number_format = BRL_CURRENCY_FMT

        # Chave composta preserva tickets simultâneos com mesmo número em operadores diferentes
        dt_iso = dt.strftime("%Y-%m-%dT%H:%M:%S-03:00")
        base_sig = (
            f"{empresa_cnpj}|{tipo_clean}|{num_str}|{dt_iso}|"
            f"{operador_clean.upper()}|{cliente_clean.upper()}|{valor:.2f}"
        )
        seen_base_keys[base_sig] += 1
        occ = seen_base_keys[base_sig]
        chave_unica = _sha256_key(base_sig if occ == 1 else f"{base_sig}#{occ}")

        records.append(
            {
                "chave_unica": chave_unica,
                "empresa_cnpj": empresa_cnpj,
                "tipo": tipo_clean,
                "numero_ticket": num_str,
                "data_venda": dt_iso,
                "competencia": dt.strftime("%Y-%m"),
                "valor": f"{valor:.2f}",
                "cliente": cliente_clean,
                "operador": operador_clean,
            }
        )

    style_worksheet(ws, widths_hint={1: 13, 2: 12, 3: 18, 4: 15, 5: 30, 6: 22})
    output_xlsx.parent.mkdir(parents=True, exist_ok=True)
    wb.save(str(output_xlsx))

    return {
        "rows": len(records),
        "total_valor": total_valor,
        "output_path": output_xlsx,
        "records": records,
    }


def clean_produtos_files(
    input_paths: list[Path],
    output_xlsx: Path,
    empresa_cnpj: str = DEFAULT_CNPJ,
    periodo_inicio: str | None = None,
    periodo_fim: str | None = None,
) -> dict:
    """Limpa e consolida arquivos brutos do Rel. de Produtos em .xlsx e registros normalizados."""
    raw_rows = _read_pcnet_csv_rows(input_paths)
    inferred_ini, inferred_fim = _infer_period_from_filenames(input_paths)
    p_ini = (periodo_inicio or inferred_ini)[:10]
    p_fim = (periodo_fim or inferred_fim)[:10]
    competencia = p_ini[:7]

    wb = Workbook()
    ws = wb.active
    ws.title = "Produtos"

    headers = [
        "Código",
        "Produto",
        "Quantidade",
        "Unidade",
        "Vr.Unit.",
        "Vr.Bruto",
        "Descontos",
        "Acréscimos",
        "Taxa",
        "Vr.Liq.",
        "Pr.Custo",
        "Lucro Bruto",
        "Vendedor",
    ]
    ws.append(headers)

    total_liquido = Decimal("0.00")
    total_custo = Decimal("0.00")
    total_lucro = Decimal("0.00")
    records: list[dict] = []
    seen_base_keys: Counter[str] = Counter()

    for row in raw_rows:
        codigo_clean = clean_text(row.get("Código"))
        produto_clean = clean_text(row.get("Produto"))
        qtd, unidade = parse_qty_and_unit(row.get("Qnt."))
        vr_unit = parse_brl_decimal(row.get("Vr.Unit."))
        vr_bruto = parse_brl_decimal(row.get("Vr.Bruto"))
        descontos = parse_brl_decimal(row.get("Descontos"))
        acrescimos = parse_brl_decimal(row.get("Acréscimos"))
        taxa = parse_brl_decimal(row.get("Taxa"))
        vr_liq = parse_brl_decimal(row.get("Vr.Liq."))
        pr_custo = parse_brl_decimal(row.get("Pr.Custo"))
        lucro = parse_brl_decimal(row.get("Lucro Bruto"))
        vendedor_clean = clean_text(row.get("Vendedor")) or "SEM VENDEDOR"

        total_liquido += vr_liq
        total_custo += pr_custo
        total_lucro += lucro

        ws.append(
            [
                safe_excel_text(codigo_clean),
                safe_excel_text(produto_clean),
                float(qtd),
                unidade,
                float(vr_unit),
                float(vr_bruto),
                float(descontos),
                float(acrescimos),
                float(taxa),
                float(vr_liq),
                float(pr_custo),
                float(lucro),
                safe_excel_text(vendedor_clean),
            ]
        )
        r_idx = ws.max_row
        ws.cell(row=r_idx, column=1).number_format = "@"
        ws.cell(row=r_idx, column=3).number_format = QTY_FMT
        for money_col in range(5, 13):
            ws.cell(row=r_idx, column=money_col).number_format = BRL_CURRENCY_FMT

        base_sig = f"{empresa_cnpj}|{p_ini}|{p_fim}|{codigo_clean}|{vendedor_clean.upper()}"
        seen_base_keys[base_sig] += 1
        occ = seen_base_keys[base_sig]
        chave_unica = _sha256_key(base_sig if occ == 1 else f"{base_sig}#{occ}")

        records.append(
            {
                "chave_unica": chave_unica,
                "empresa_cnpj": empresa_cnpj,
                "competencia": competencia,
                "periodo_inicio": p_ini,
                "periodo_fim": p_fim,
                "codigo_produto": codigo_clean,
                "produto": produto_clean,
                "quantidade": f"{qtd:.3f}",
                "unidade": unidade or "UN",
                "valor_unitario": f"{vr_unit:.2f}",
                "valor_bruto": f"{vr_bruto:.2f}",
                "descontos": f"{descontos:.2f}",
                "acrescimos": f"{acrescimos:.2f}",
                "taxa": f"{taxa:.2f}",
                "valor_liquido": f"{vr_liq:.2f}",
                "preco_custo": f"{pr_custo:.2f}",
                "lucro_bruto": f"{lucro:.2f}",
                "vendedor": vendedor_clean,
            }
        )

    style_worksheet(ws, widths_hint={1: 11, 2: 38, 3: 13, 4: 10, 10: 14, 11: 14, 12: 14, 13: 20})
    output_xlsx.parent.mkdir(parents=True, exist_ok=True)
    wb.save(str(output_xlsx))

    return {
        "rows": len(records),
        "total_liquido": total_liquido,
        "total_custo": total_custo,
        "total_lucro": total_lucro,
        "output_path": output_xlsx,
        "records": records,
    }


def clean_valorizacao_rows(
    raw_rows: list[dict[str, str]],
    output_xlsx: Path,
    empresa_cnpj: str = "41.539.007/0002-44",
) -> dict:
    """Normaliza linhas extraídas de /valorizacao-estoque, gera Excel tratado e payload para Supabase."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Estoque Atual"

    headers = [
        "Código",
        "Descrição",
        "GTIN",
        "Unidade",
        "Saldo",
        "Preço Custo",
        "Preço Venda",
        "Custo Total",
        "Venda Total",
    ]
    ws.append(headers)

    dedup: dict[str, dict] = {}
    for row in raw_rows:
        codigo = clean_text(row.get("codigo"))
        if not codigo:
            continue
        descricao = clean_text(row.get("descricao")) or "SEM DESCRIÇÃO"
        gtin = clean_text(row.get("gtin"))
        unidade = clean_text(row.get("unidade")).upper() or "UN"
        saldo = parse_brl_decimal(row.get("saldo"))
        preco_custo = parse_brl_decimal(row.get("preco_custo"))
        preco_venda = parse_brl_decimal(row.get("preco_venda"))

        dedup[codigo] = {
            "empresa_cnpj": empresa_cnpj,
            "codigo_produto": codigo,
            "produto": descricao,
            "gtin": gtin,
            "unidade": unidade,
            "quantidade_atual": saldo,
            "custo_unitario": preco_custo,
            "valor_venda_unitario": preco_venda,
        }

    records: list[dict] = []
    total_custo_all = Decimal("0.00")
    total_venda_all = Decimal("0.00")
    total_custo_pos = Decimal("0.00")
    total_venda_pos = Decimal("0.00")
    negative_count = 0

    for item in dedup.values():
        saldo: Decimal = item["quantidade_atual"]
        custo_unit: Decimal = item["custo_unitario"]
        venda_unit: Decimal = item["valor_venda_unitario"]
        custo_tot = (saldo * custo_unit).quantize(Decimal("0.01"))
        venda_tot = (saldo * venda_unit).quantize(Decimal("0.01"))

        total_custo_all += custo_tot
        total_venda_all += venda_tot
        if saldo > 0:
            total_custo_pos += custo_tot
            total_venda_pos += venda_tot
        elif saldo < 0:
            negative_count += 1

        ws.append(
            [
                safe_excel_text(item["codigo_produto"]),
                item["produto"],
                safe_excel_text(item["gtin"]),
                item["unidade"],
                float(saldo),
                float(custo_unit),
                float(venda_unit),
                float(custo_tot),
                float(venda_tot),
            ]
        )
        row_idx = ws.max_row
        ws.cell(row=row_idx, column=5).number_format = "#,##0.000"
        for col in (6, 7, 8, 9):
            ws.cell(row=row_idx, column=col).number_format = "R$ #,##0.00"

        records.append(
            {
                "empresa_cnpj": item["empresa_cnpj"],
                "codigo_produto": item["codigo_produto"],
                "produto": item["produto"],
                "unidade": item["unidade"],
                "quantidade_atual": str(saldo),
                "custo_unitario": str(custo_unit),
                "valor_venda_unitario": str(venda_unit),
            }
        )

    style_worksheet(ws, widths_hint={1: 14, 2: 42, 3: 16, 4: 10, 5: 12, 6: 14, 7: 14, 8: 15, 9: 15})
    output_xlsx.parent.mkdir(parents=True, exist_ok=True)
    wb.save(str(output_xlsx))

    return {
        "rows": len(records),
        "total_custo_all": total_custo_all,
        "total_venda_all": total_venda_all,
        "total_custo_pos": total_custo_pos,
        "total_venda_pos": total_venda_pos,
        "negative_count": negative_count,
        "output_path": output_xlsx,
        "records": records,
    }


def clean_entradas_file(
    input_xlsx: Path,
    output_xlsx: Path,
    empresa_cnpj: str = "41.539.007/0002-44",
    periodo_inicio: str | None = None,
) -> dict:
    """Lê 'Entradas Fiscais.xlsx' (Detalhado), normaliza itens e gera payload para Supabase."""
    import openpyxl

    src_wb = openpyxl.load_workbook(str(input_xlsx), data_only=True)
    src_ws = src_wb.active

    default_year = int((periodo_inicio or datetime.now().strftime("%Y-%m-%d"))[:4])
    period_cell = clean_text(str(src_ws.cell(3, 1).value or ""))
    year_match = re.search(r"/(\d{4})", period_cell)
    if year_match:
        default_year = int(year_match.group(1))

    out_wb = Workbook()
    out_ws = out_wb.active
    out_ws.title = "Entradas Tratadas"
    out_ws.append(
        [
            "Espécie",
            "Série",
            "Número",
            "Emissão",
            "Código",
            "Descrição",
            "CFOP",
            "Valor Contábil",
            "Cancelado",
        ]
    )

    records: list[dict] = []
    occ_counter: dict[tuple, int] = defaultdict(int)
    total_valor = Decimal("0.00")

    for r in range(7, src_ws.max_row + 1):
        especie = clean_text(str(src_ws.cell(r, 1).value or ""))
        codigo_raw = src_ws.cell(r, 6).value
        descricao = clean_text(str(src_ws.cell(r, 8).value or ""))
        if not codigo_raw and not descricao:
            continue
        if isinstance(codigo_raw, (int, float)):
            codigo = str(int(codigo_raw))
        else:
            codigo = clean_text(str(codigo_raw or ""))
        if not codigo:
            continue

        serie = clean_text(str(src_ws.cell(r, 2).value or ""))
        numero = clean_text(str(src_ws.cell(r, 3).value or ""))
        dia_raw = clean_text(str(src_ws.cell(r, 4).value or ""))
        mes_raw = clean_text(str(src_ws.cell(r, 5).value or ""))
        if not (dia_raw.isdigit() and mes_raw.isdigit()):
            continue
        data_emissao = f"{default_year:04d}-{int(mes_raw):02d}-{int(dia_raw):02d}"

        cfop = clean_text(str(src_ws.cell(r, 14).value or ""))
        valor_contabil = parse_brl_decimal(src_ws.cell(r, 13).value).quantize(Decimal("0.01"))
        cancelado_txt = clean_text(str(src_ws.cell(r, 26).value or "")).upper()
        cancelado = cancelado_txt in ("SIM", "S", "TRUE", "1")

        if not cancelado:
            total_valor += valor_contabil

        key_tuple = (
            empresa_cnpj,
            especie,
            serie,
            numero,
            data_emissao,
            codigo,
            cfop,
            f"{valor_contabil:.2f}",
        )
        occ_counter[key_tuple] += 1
        chave_unica = _sha256_key(
            "|".join(key_tuple) + f"|{occ_counter[key_tuple]}"
        )

        out_ws.append(
            [
                especie,
                serie,
                safe_excel_text(numero),
                datetime.strptime(data_emissao, "%Y-%m-%d").date(),
                safe_excel_text(codigo),
                descricao or "SEM DESCRIÇÃO",
                cfop,
                float(valor_contabil),
                "SIM" if cancelado else "NÃO",
            ]
        )
        row_idx = out_ws.max_row
        out_ws.cell(row=row_idx, column=4).number_format = "DD/MM/YYYY"
        out_ws.cell(row=row_idx, column=8).number_format = "R$ #,##0.00"

        records.append(
            {
                "chave_unica": chave_unica,
                "empresa_cnpj": empresa_cnpj,
                "data_emissao": data_emissao,
                "especie": especie,
                "serie": serie,
                "numero_nota": numero,
                "codigo_produto": codigo,
                "produto": descricao or "SEM DESCRIÇÃO",
                "cfop": cfop,
                "valor_contabil": f"{valor_contabil:.2f}",
                "cancelado": cancelado,
            }
        )

    style_worksheet(out_ws, widths_hint={1: 10, 2: 8, 3: 12, 4: 13, 5: 14, 6: 42, 7: 10, 8: 16, 9: 12})
    output_xlsx.parent.mkdir(parents=True, exist_ok=True)
    out_wb.save(str(output_xlsx))

    return {
        "rows": len(records),
        "total_valor": total_valor,
        "output_path": output_xlsx,
        "records": records,
    }


def process_directory(target_dir: Path) -> list[dict]:
    """Agrupa arquivos brutos *_pag*.xls na pasta (ou em brutos/) e gera os *_tratado.xlsx."""
    vendas_groups: dict[str, list[Path]] = defaultdict(list)
    produtos_groups: dict[str, list[Path]] = defaultdict(list)

    candidates = list(target_dir.glob("*.xls"))
    raw_dir = target_dir / "brutos"
    if raw_dir.exists():
        candidates.extend(raw_dir.glob("*.xls"))

    for path in sorted(candidates):
        m_v = re.match(r"^(rel_vendas_.+)_pag\d+\.xls$", path.name, re.I)
        if m_v:
            vendas_groups[m_v.group(1)].append(path)
            continue
        m_p = re.match(r"^(rel_produtos_.+)_pag\d+\.xls$", path.name, re.I)
        if m_p:
            produtos_groups[m_p.group(1)].append(path)

    results: list[dict] = []
    for prefix, files in sorted(vendas_groups.items()):
        out = target_dir / f"{prefix}_tratado.xlsx"
        summary = clean_vendas_files(files, out)
        print(
            f"[Tratamento Vendas] {len(files)} pag(s) -> {out.name} | "
            f"{summary['rows']} linhas | Soma: R$ {summary['total_valor']:.2f}"
        )
        results.append(summary)

    for prefix, files in sorted(produtos_groups.items()):
        out = target_dir / f"{prefix}_tratado.xlsx"
        summary = clean_produtos_files(files, out)
        print(
            f"[Tratamento Produtos] {len(files)} pag(s) -> {out.name} | "
            f"{summary['rows']} linhas | Vr.Liq: R$ {summary['total_liquido']:.2f}"
        )
        results.append(summary)

    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="Tratamento de planilhas brutas do PCNET WEB")
    parser.add_argument("--dir", default="relatorios_pcnet", help="Pasta com os arquivos .xls do PCNET")
    args = parser.parse_args()

    target_dir = Path(args.dir)
    if not target_dir.is_absolute():
        target_dir = Path(__file__).resolve().parent.parent / target_dir

    if not target_dir.exists():
        print(f"Pasta não encontrada: {target_dir}")
        return 1

    results = process_directory(target_dir)
    if not results:
        print(f"Nenhum arquivo bruto (*_pag*.xls) encontrado em {target_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
