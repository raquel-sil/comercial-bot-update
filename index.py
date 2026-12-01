import hashlib
import hmac
import logging
import os
import re
from datetime import datetime, timezone
from typing import Optional
from zoneinfo import ZoneInfo

import requests
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from google.cloud import firestore
from pydantic import BaseModel

load_dotenv()
logger = logging.getLogger("outreach")

# Na Vercel não existe gcloud login: a conta de serviço vem como JSON em GCP_SA_JSON
if os.getenv("GCP_SA_JSON") and not os.getenv("GOOGLE_APPLICATION_CREDENTIALS"):
    _caminho_sa = "/tmp/service-account.json"
    with open(_caminho_sa, "w", encoding="utf-8") as _f:
        _f.write(os.environ["GCP_SA_JSON"])
    os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = _caminho_sa

# ---------------------------------------------------------------------------
# Configuração
# ---------------------------------------------------------------------------
PROJECT_ID = os.getenv("GOOGLE_CLOUD_PROJECT", "startrh-raquel-lab")
_db = None


def get_db():
    """Cria o cliente do Firestore só quando precisar, para o app subir mesmo sem credencial."""
    global _db
    if _db is None:
        _db = firestore.Client(project=PROJECT_ID)
    return _db

COLLECTION_CONTATOS = "contatos_outreach"
COLLECTION_CONTADORES = "contadores_outreach"
FUSO = ZoneInfo("America/Sao_Paulo")  # o "dia" do limite diário segue o fuso do Brasil

SIMULAR = os.getenv("SIMULAR_UNIPILE", "true").lower() == "true"
UNIPILE_DSN = os.getenv("UNIPILE_DSN", "https://api1.unipile.com:13340")
UNIPILE_API_KEY = os.getenv("UNIPILE_API_KEY", "")
ACCOUNT_ID = os.getenv("ACCOUNT_ID", "")

LIMITE_DIARIO = 60
LIMITE_POR_EMPRESA = 3

# Status de cada contato
PENDENTE = "pendente"   # reservado, envio em andamento
ENVIADO = "enviado"     # confirmado pela Unipile
FALHOU = "falhou"       # recusado pela Unipile (não foi enviado); cota devolvida
INCERTO = "incerto"     # timeout/5xx: pode ter sido enviado; cota mantida

CARGOS_PERMITIDOS = [
    r"\brh\b", r"recursos humanos", r"recrutamento", r"sele[çc][ãa]o",
    r"talent acquisition", r"business partner", r"talent partner",
    r"headhunter interno", r"people partner", r"people & culture",
]

EXCLUSAO_CONSULTORIA = [
    "consultoria", "consulting", "staffing", "outsourcing",
    "recruitment agency", "assessoria", "headhunting", "executive search",
]


# Empresas que NÃO devem ser abordadas: homologadas, em homologação e em negociação ativa.
# Cada entrada: nome oficial -> apelidos (marcas, abreviações) que também devem bloquear.
# Para empresas de um mesmo grupo, acrescente as marcas do grupo nos apelidos.
EMPRESAS_BLOQUEADAS = {
    "Banco Mercantil": ['mercantil'],
    "L'Oréal": ['loreal', 'l oreal'],
    "Vero Internet": [],
    "Braveo": [],
    "Bridgestone": [],
    "Estapar": [],
    "Farmácias Pague Menos": ['pague menos', 'pague menos farmacias'],
    "Ibacem Agricola Comercio E Exportacao": ['ibacem'],
    "Italac": [],
    "Renner": [],
    "Fluxobras": [],
    "G2 Tecnologia": [],
    "Gimba": [],
    "Grupo Piracanjuba": ['piracanjuba'],
    "JFL": [],
    "New dog": [],
    "River Capital": [],
    "Rocha e Queiroz Advogados": ['rocha queiroz'],
    "RTE Rodonaves Transportes e Encomendas": ['rodonaves', 'rte rodonaves'],
    "Schulz": [],
    "Skechers": [],
    "SumUp": [],
}

# Grupos empresariais: uma empresa "mãe" e suas marcas/empresas do mesmo grupo.
# Preencha se souber os vínculos. Ex.: {"Grupo X": ["marca A", "marca B"]}
GRUPOS_EMPRESARIAIS: dict[str, list[str]] = {}

_SUFIXOS_LEGAIS = {"sa", "s a", "ltda", "eireli", "me", "epp", "do brasil", "brasil", "brazil", "group", "holding"}
_LIMIAR_SIMILARIDADE = 0.9


def _normalizar_nome(nome: str) -> str:
    import unicodedata
    texto = unicodedata.normalize("NFKD", nome).encode("ascii", "ignore").decode("ascii").lower()
    texto = texto.replace("'", "").replace("´", "").replace("`", "")  # "L'Oréal" -> "loreal"
    texto = re.sub(r"[^a-z0-9 ]", " ", texto)
    texto = re.sub(r"\s+", " ", texto).strip()
    # Remove sufixos societários no fim do nome ("Renner S.A." -> "renner")
    trocou = True
    while trocou:
        trocou = False
        for suf in sorted(_SUFIXOS_LEGAIS, key=len, reverse=True):
            if texto.endswith(" " + suf) and len(texto) > len(suf) + 1:
                texto = texto[: -len(suf) - 1].strip()
                trocou = True
    return texto


def _lista_bloqueio() -> set[str]:
    nomes: set[str] = set()
    for oficial, apelidos in EMPRESAS_BLOQUEADAS.items():
        nomes.add(_normalizar_nome(oficial))
        nomes.update(_normalizar_nome(a) for a in apelidos)
    for mae, marcas in GRUPOS_EMPRESARIAIS.items():
        nomes.add(_normalizar_nome(mae))
        nomes.update(_normalizar_nome(m) for m in marcas)
    return {n for n in nomes if n}


_BLOQUEIO_NORM = _lista_bloqueio()


def empresa_bloqueada(empresa: str) -> bool:
    import difflib
    alvo = _normalizar_nome(empresa)
    if not alvo:
        return False
    for bloqueada in _BLOQUEIO_NORM:
        if alvo == bloqueada:
            return True
        # Nomes com várias palavras: alvo contém o nome bloqueado inteiro, em palavras inteiras
        if len(bloqueada) >= 5 and re.search(rf"(^| ){re.escape(bloqueada)}( |$)", alvo):
            return True
        # Erros de digitação: só em nomes longos, para não confundir nomes curtos parecidos
        if len(bloqueada) >= 8 and difflib.SequenceMatcher(None, alvo, bloqueada).ratio() >= _LIMIAR_SIMILARIDADE:
            return True
    return False


app = FastAPI(title="LinkedIn Outreach RH Tracker (GCP)")

API_TOKEN = os.getenv("API_TOKEN", "")

VERSAO = "flat-diagnostico-1"


@app.get("/")
@app.get("/api/ping")
def diagnostico(request: Request):
    """Rota pública só para diagnóstico: mostra o caminho que o servidor recebe. Não expõe segredos."""
    return {
        "ok": True,
        "versao": VERSAO,
        "caminho_recebido": request.url.path,
        "metodo": request.method,
    }


def exigir_token(x_api_token: Optional[str] = Header(default=None)):
    """Sem token válido, ninguém envia nem lê o histórico."""
    if not API_TOKEN:
        raise HTTPException(status_code=500, detail="API_TOKEN não configurado no servidor.")
    if not x_api_token or not hmac.compare_digest(x_api_token, API_TOKEN):
        raise HTTPException(status_code=401, detail="Token inválido.")

@app.exception_handler(Exception)
async def erro_inesperado(request, exc):
    logger.exception("Erro inesperado em %s", request.url.path)
    return JSONResponse(
        status_code=500,
        content={"erro": type(exc).__name__, "mensagem": str(exc)[:300]},
    )


app.add_middleware(
    CORSMiddleware,
    allow_origins=[],
    allow_origin_regex=r"chrome-extension://.*|http://(localhost|127\.0\.0\.1)(:\d+)?",
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)


# ---------------------------------------------------------------------------
# Erros de domínio
# ---------------------------------------------------------------------------
class ErroNegocio(Exception):
    """Regra de negócio violada antes de qualquer envio (409/429)."""
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


class EnvioRecusado(Exception):
    """A Unipile respondeu com erro 4xx: a mensagem NÃO foi enviada."""


class EnvioIncerto(Exception):
    """Timeout, erro de conexão ou 5xx: a mensagem PODE ter sido enviada."""


# ---------------------------------------------------------------------------
# Regras de conteúdo
# ---------------------------------------------------------------------------
def cargo_valido(cargo: str) -> bool:
    texto = cargo.lower()
    return any(re.search(padrao, texto) for padrao in CARGOS_PERMITIDOS)


def empresa_valida(empresa_nome: str, empresa_setor: Optional[str] = None) -> bool:
    texto = f"{empresa_nome} {empresa_setor or ''}".lower()
    return not any(termo in texto for termo in EXCLUSAO_CONSULTORIA)


# ---------------------------------------------------------------------------
# Helpers de contadores
# ---------------------------------------------------------------------------
def _hoje() -> str:
    return datetime.now(FUSO).date().isoformat()


def _chave_empresa(empresa: str) -> str:
    # Hash para o id do documento não quebrar com "/" ou caracteres especiais
    normalizada = empresa.strip().lower()
    return hashlib.sha256(normalizada.encode("utf-8")).hexdigest()[:32]


def _ref_contador_dia(dia: str):
    return get_db().collection(COLLECTION_CONTADORES).document(f"dia_{dia}")


def _ref_contador_empresa(empresa: str):
    return get_db().collection(COLLECTION_CONTADORES).document(f"empresa_{_chave_empresa(empresa)}")


def _valor_contador(snap) -> int:
    if not snap.exists:
        return 0
    return (snap.to_dict() or {}).get("total", 0)


# ---------------------------------------------------------------------------
# 1) RESERVA: transação atômica que checa duplicidade e limites e já grava
#    o contato como "pendente". Ou tudo acontece, ou nada.
# ---------------------------------------------------------------------------
@firestore.transactional
def _reservar_envio(transaction, dados: "OutreachPayload", dia: str, empresa_key: str):
    contato_ref = get_db().collection(COLLECTION_CONTATOS).document(dados.profile_id)
    diario_ref = _ref_contador_dia(dia)
    empresa_ref = _ref_contador_empresa(dados.empresa)

    # Todas as leituras antes de qualquer escrita (exigência das transações)
    contato_snap = contato_ref.get(transaction=transaction)
    diario_snap = diario_ref.get(transaction=transaction)
    empresa_snap = empresa_ref.get(transaction=transaction)

    # Quem teve envio recusado (falhou) não recebeu nada: pode ser contatada de novo
    if contato_snap.exists and (contato_snap.to_dict() or {}).get("status") != FALHOU:
        raise ErroNegocio(409, "Esta pessoa já foi contatada anteriormente.")

    if _valor_contador(diario_snap) >= LIMITE_DIARIO:
        raise ErroNegocio(429, f"Limite diário geral ({LIMITE_DIARIO}) atingido.")

    if _valor_contador(empresa_snap) >= LIMITE_POR_EMPRESA:
        raise ErroNegocio(429, f"Limite por empresa ({LIMITE_POR_EMPRESA}) atingido.")

    agora = datetime.now(timezone.utc)
    transaction.set(contato_ref, {
        "profile_id": dados.profile_id,
        "nome": dados.nome,
        "cargo": dados.cargo,
        "empresa": dados.empresa,
        "empresa_lower": empresa_key,
        "mensagem": dados.mensagem,
        "status": PENDENTE,
        "data_envio": agora.isoformat(),
        "data_envio_dia": dia,
    })
    transaction.set(diario_ref, {"total": firestore.Increment(1), "dia": dia}, merge=True)
    transaction.set(empresa_ref, {"total": firestore.Increment(1), "empresa": empresa_key}, merge=True)


def reservar_envio(dados: "OutreachPayload", dia: str):
    empresa_key = dados.empresa.strip().lower()
    _reservar_envio(get_db().transaction(), dados, dia, empresa_key)


# ---------------------------------------------------------------------------
# 2) Envio pela Unipile
# ---------------------------------------------------------------------------
def disparar_mensagem_unipile(recipient_id: str, texto: str):
    if SIMULAR:
        logger.info("[SIMULAÇÃO] Mensagem para %s: '%s...'", recipient_id, texto[:40])
        return {"status": "simulado"}

    headers = {"X-API-KEY": UNIPILE_API_KEY, "Content-Type": "application/json"}
    url = f"{UNIPILE_DSN}/api/v1/chats"
    payload = {"account_id": ACCOUNT_ID, "attendees_ids": [recipient_id], "text": texto}

    try:
        res = requests.post(url, json=payload, headers=headers, timeout=15)
    except requests.RequestException as e:
        # Não sabemos se chegou: timeout ou queda de conexão
        raise EnvioIncerto(str(e))

    if res.status_code in (200, 201):
        return res.json()
    if 400 <= res.status_code < 500:
        # Erro do cliente: a Unipile rejeitou, então não foi enviada
        raise EnvioRecusado(f"Erro Unipile ({res.status_code}): {res.text}")
    # 5xx: o servidor pode ter processado antes de falhar
    raise EnvioIncerto(f"Erro Unipile ({res.status_code}): {res.text}")


# ---------------------------------------------------------------------------
# 3) CONFIRMAÇÃO / LIBERAÇÃO: batch atômico (ou tudo, ou nada)
# ---------------------------------------------------------------------------
def _atualizar_status(profile_id: str, status: str, detalhe: Optional[str] = None):
    dados = {"status": status, "data_status": datetime.now(timezone.utc).isoformat()}
    if detalhe:
        dados["detalhe_erro"] = detalhe[:500]
    get_db().collection(COLLECTION_CONTATOS).document(profile_id).update(dados)


def _liberar_cota(profile_id: str, dia: str, empresa: str, detalhe: str):
    """Envio recusado: marca como falhou e devolve a cota aos contadores."""
    batch = get_db().batch()
    contato_ref = get_db().collection(COLLECTION_CONTATOS).document(profile_id)
    batch.update(contato_ref, {
        "status": FALHOU,
        "detalhe_erro": detalhe[:500],
        "data_status": datetime.now(timezone.utc).isoformat(),
    })
    batch.set(_ref_contador_dia(dia), {"total": firestore.Increment(-1)}, merge=True)
    batch.set(_ref_contador_empresa(empresa), {"total": firestore.Increment(-1)}, merge=True)
    batch.commit()


# ---------------------------------------------------------------------------
# Modelos e endpoints
# ---------------------------------------------------------------------------
class OutreachPayload(BaseModel):
    profile_id: str
    nome: str
    cargo: str
    empresa: str
    empresa_setor: Optional[str] = None
    mensagem: str


@app.post("/api/enviar", dependencies=[Depends(exigir_token)])
def registrar_e_enviar(dados: OutreachPayload):
    # Validações de conteúdo: não tocam no banco, então vêm primeiro
    if not cargo_valido(dados.cargo):
        raise HTTPException(status_code=400, detail="Cargo fora do perfil de RH/R&S buscado.")
    if not empresa_valida(dados.empresa, dados.empresa_setor):
        raise HTTPException(status_code=400, detail="Empresas de consultoria/outsourcing estão bloqueadas.")
    if empresa_bloqueada(dados.empresa):
        raise HTTPException(status_code=400, detail="Empresa não pode ser abordada (homologada, em homologação ou em negociação).")

    dia = _hoje()

    # Fase 1: reserva (duplicidade + limites + gravação "pendente", tudo numa transação)
    try:
        reservar_envio(dados, dia)
    except ErroNegocio as e:
        raise HTTPException(status_code=e.status, detail=e.detail)

    # Fase 2: envio
    try:
        disparar_mensagem_unipile(dados.profile_id, dados.mensagem)
    except EnvioRecusado as e:
        _liberar_cota(dados.profile_id, dia, dados.empresa, str(e))
        raise HTTPException(status_code=502, detail=str(e))
    except EnvioIncerto as e:
        # Mantém a cota e o bloqueio de duplicidade: é mais seguro não reenviar
        _atualizar_status(dados.profile_id, INCERTO, str(e))
        logger.warning("Envio incerto para %s: %s", dados.profile_id, e)
        raise HTTPException(
            status_code=502,
            detail="Não foi possível confirmar o envio. Verifique no LinkedIn antes de tentar de novo.",
        )

    # Fase 3: confirmação
    try:
        _atualizar_status(dados.profile_id, ENVIADO)
    except Exception:
        # A mensagem já saiu. O contato continua "pendente" e bloqueado, o que impede reenvio.
        logger.exception("Mensagem enviada para %s, mas falhou ao marcar como enviado", dados.profile_id)

    return {"status": "sucesso", "modo_simulado": SIMULAR}


@app.get("/api/dashboard", dependencies=[Depends(exigir_token)])
def obter_dashboard():
    dia = _hoje()
    total_hoje = _valor_contador(_ref_contador_dia(dia).get())

    docs = (
        get_db().collection(COLLECTION_CONTATOS)
        .order_by("data_envio", direction=firestore.Query.DESCENDING)
        .limit(50)
        .stream()
    )

    historico = []
    for doc in docs:
        item = doc.to_dict()
        if item.get("status") != ENVIADO:
            continue  # só mostra o que foi confirmado
        historico.append({
            "nome": item.get("nome"),
            "cargo": item.get("cargo"),
            "empresa": item.get("empresa"),
            "data_envio": item.get("data_envio"),
        })

    return {
        "limite_diario": LIMITE_DIARIO,
        "enviados_hoje": total_hoje,
        "vagas_restantes_hoje": max(0, LIMITE_DIARIO - total_hoje),
        "historico": historico,
    }


if __name__ == "__main__":
    import uvicorn
    logging.basicConfig(level=logging.INFO)
    uvicorn.run(app, host="127.0.0.1", port=8000)
