import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from dotenv import load_dotenv
from supabase import Client, create_client

load_dotenv(Path(__file__).resolve().parent.parent / ".env")
load_dotenv()

SUPABASE_URL = (
    os.getenv("SUPABASE_URL")
    or os.getenv("VITE_SUPABASE_URL")
    or ""
).strip()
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
    """Retorna os clientes ativos da tabela pcnet_clientes_config."""
    query = supabase.table("pcnet_clientes_config").select("*").eq("ativo", True)
    if cliente_id:
        query = query.eq("id", cliente_id)
    res = query.execute()
    return res.data or []


def call_supabase_rpc(fn_name: str, payload: dict):
    """Chama uma RPC do Supabase via HTTPS usando apenas stdlib."""
    endpoint = f"{SUPABASE_URL.rstrip('/')}/rest/v1/rpc/{fn_name}"
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "apikey": SUPABASE_KEY,
    }
    # Chaves modernas sb_secret_* não são JWT: não enviar Authorization: Bearer
    if not SUPABASE_KEY.startswith("sb_secret_"):
        headers["Authorization"] = f"Bearer {SUPABASE_KEY}"
    req = urllib.request.Request(
        endpoint,
        data=body,
        method="POST",
        headers=headers,
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as err:
        detail = err.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Erro HTTP {err.code} na RPC {fn_name}: {detail}") from err


def upload_records_in_batches(
    fn_name: str,
    records: list[dict],
    batch_size: int = 500,
    replace_first_batch: bool = False,
) -> int:
    """Envia registros normalizados para o Supabase em lotes seguros, ignorando listas vazias."""
    if not records:
        return 0
    total_saved = 0
    for i in range(0, len(records), batch_size):
        chunk = records[i : i + batch_size]
        payload: dict = {"p_rows": chunk}
        if replace_first_batch:
            payload["p_replace_all"] = i == 0
        affected = call_supabase_rpc(fn_name, payload)
        total_saved += int(affected or len(chunk))
    return total_saved
