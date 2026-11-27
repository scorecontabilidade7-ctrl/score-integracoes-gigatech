import os
from pathlib import Path
from dotenv import load_dotenv
from supabase import create_client, Client

# Carrega .env da raiz do projeto
load_dotenv(Path(__file__).resolve().parent.parent / ".env")
load_dotenv()

SUPABASE_URL = os.getenv("SUPABASE_URL", "").strip()
SUPABASE_KEY = (
    os.getenv("SUPABASE_KEY")
    or os.getenv("SUPABASE_SERVICE_ROLE_KEY")
    or ""
).strip()

if not SUPABASE_URL or not SUPABASE_KEY:
    raise ValueError(
        "Variáveis do Supabase ausentes (SUPABASE_URL e SUPABASE_KEY / SUPABASE_SERVICE_ROLE_KEY)"
    )

supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)


def get_active_clients(cliente_id: str = None) -> list:
    """Retorna os clientes ativos da tabela oficina_clientes_config."""
    query = supabase.table("oficina_clientes_config").select("*").eq("ativo", True)
    if cliente_id:
        query = query.eq("id", cliente_id)
    res = query.execute()
    return res.data or []


def salvar_os_rpc(rpc_name: str, payload_os: dict, itens: list):
    """Envia uma Ordem de Serviço e seus itens via RPC idempotente no Supabase."""
    return supabase.rpc(
        rpc_name,
        {
            "p_os": payload_os,
            "p_itens": itens,
        },
    ).execute()
