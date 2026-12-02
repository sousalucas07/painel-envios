import os
import re
import time
from datetime import date, datetime, timedelta, timezone
import requests
from sheets import FUSO_BR, agora_br, conectar_planilha_ativa as conectar_planilha

# ==============================================================================
# CONFIGURAÇÕES DE API (Lendo do .env ou Secrets)
# ==============================================================================
def obter_secret(chave):
    try:
        import streamlit as st
        if hasattr(st, "secrets") and chave in st.secrets:
            return st.secrets[chave]
    except Exception:
        pass
    return os.getenv(chave, "")

WEBHOOK_URL = obter_secret("BITRIX_WEBHOOK_URL")

# Trocar de número = trocar a instância: defina WHATCRM_INSTANCE (e WHATCRM_TOKEN, se a conta for outra).
WHATCRM_BASE = "https://api.whatcrm.online/v3/instance" + (
    obter_secret("WHATCRM_INSTANCE") or "5e4033fa60963d7ce8e7e7fa4fd4adea"
)
WHATCRM_URL = f"{WHATCRM_BASE}/sendMessage"
WHATCRM_HEADERS = {
    "Content-Type": "application/json",
    "X-Whappim-Token": obter_secret("WHATCRM_TOKEN"),
    "Origin": "https://web.whatcrm.online",
    "Referer": "https://web.whatcrm.online/"
}

PALAVRAS_ERRO = [
    "RETURN", "RETURNED", "DEVOLVIDO", "REFUSED", "FAILURE",
    "UNDELIVERED", "UNAVAILABLE", "INCORRECT ADDRESS", "WRONG ADDRESS",
    "NO SUCH NUMBER", "ALERT", "EXCEPTION", "FORWARDED", "HELD",
    "NOTICE LEFT", "ATTEMPTED", "LOST", "MISSING", "DELAYED"
]

# ==============================================================================
# MENSAGENS E REGRAS DE WHATSAPP POR TRECHO DO ENVIO
# ==============================================================================
MSG_COLETADO = "Olá! Passando para avisar que o seu envelope foi coletado pela USPS e já está a caminho! 🚚💨 Qualquer novidade, volto a te avisar."

MSG_CHEGOU_CLIENTE = """Olá, boa tarde. Tudo bom?

Verifiquei pelo link da USPS que o envelope chegou hoje. 🎉

Você confirma esse recebimento?"""

MSG_CHEGOU_CONSULADO = """Olá, boa tarde. Tudo bom?

Verifiquei pelo link da USPS que o documento chegou no consulado. 🎉

Só atualizando mesmo. Vamos seguir acompanhando por aqui.

Qualquer dúvida é só chamar."""

# Para cada trecho: qual mensagem sai em cada evento ("coleta" = saiu pela USPS, "entrega" = chegou).
# Trecho que não está aqui (ou sem mensagem para o evento) = NÃO avisa o cliente.
REGRAS_WHATSAPP = {
    # Escritório -> Cliente (IDA, e a ida do IDA + RETORNO): avisa na coleta e na entrega
    "ESCRITORIO_CLIENTE": {"coleta": MSG_COLETADO, "entrega": MSG_CHEGOU_CLIENTE},
    # Cliente -> Consulado: avisa só quando chega no consulado
    "CLIENTE_CONSULADO": {"entrega": MSG_CHEGOU_CONSULADO},
    # Consulado -> Cliente: avisa só quando chega na casa do cliente
    "CONSULADO_CLIENTE": {"entrega": MSG_CHEGOU_CLIENTE},
    # Cliente -> Escritório (RETORNO) e envios internos do escritório: nunca avisa
    "RETORNO": {},
    "INTERNO": {},
}

def classificar_envio(tipo_envio):
    """Converte o valor da coluna 'tipo de envio' da planilha no trecho do envio."""
    t = str(tipo_envio).upper().strip().replace(" ", "")

    # Envios internos do escritório (ajuste as palavras se usar outro nome na planilha)
    if any(p in t for p in ["DPT", "INTERNO", "ESCRIT"]):
        return "INTERNO"

    if t == "RETORNO":
        return "RETORNO"

    # Na ida + retorno, o rastreio cadastrado é o da ida (escritório -> cliente)
    if t in ["IDA", "IDA+RETORNO"]:
        return "ESCRITORIO_CLIENTE"

    tem_cli_con = "CLI-CON" in t
    tem_con_cli = "CON-CLI" in t

    # Rótulo combinado "Cli - Con / Con - Cli": o rastreio cadastrado é o da ida (cliente -> consulado)
    if tem_cli_con:
        return "CLIENTE_CONSULADO"
    if tem_con_cli:
        return "CONSULADO_CLIENTE"

    return "DESCONHECIDO"

def obter_shippo_key():
    try:
        import streamlit as st
        if hasattr(st, "secrets") and "SHIPPO_LIVE_KEY" in st.secrets:
            return st.secrets["SHIPPO_LIVE_KEY"]
    except Exception:
        pass
    return os.getenv("SHIPPO_LIVE_KEY", "")

DDDS_BR = {
    11, 12, 13, 14, 15, 16, 17, 18, 19, 21, 22, 24, 27, 28, 31, 32, 33, 34, 35, 37, 38,
    41, 42, 43, 44, 45, 46, 47, 48, 49, 51, 53, 54, 55, 61, 62, 63, 64, 65, 66, 67, 68, 69,
    71, 73, 74, 75, 77, 79, 81, 82, 83, 84, 85, 86, 87, 88, 89, 91, 92, 93, 94, 95, 96, 97, 98, 99,
}

def limpar_telefone(telefone):
    numeros = re.sub(r"\D", "", str(telefone or ""))
    if not numeros:
        return ""

    # Brasil já com DDI (55 + 10 ou 11 dígitos)
    if len(numeros) in (12, 13) and numeros.startswith("55"):
        return numeros

    # Celular do Brasil sem DDI: DDD válido + 9 + 8 dígitos.
    # Vem antes da regra dos EUA porque DDD 11-19 também começa com 1. Não há ambiguidade:
    # nos EUA nenhum código de área tem 9 no meio (faixa reservada), então "1X9..." nunca é EUA.
    if len(numeros) == 11 and int(numeros[:2]) in DDDS_BR and numeros[2] == "9":
        return "55" + numeros

    # EUA já com DDI (1 + 10 dígitos)
    if len(numeros) == 11 and numeros.startswith("1"):
        return numeros

    # 10 dígitos = EUA sem o 1 (os clientes moram nos EUA; celular BR hoje sempre tem 11 dígitos).
    # ponytail: fixo BR de 10 dígitos sem 55 cai aqui como EUA; cadastrar com +55 no Bitrix resolve.
    if len(numeros) == 10:
        return "1" + numeros

    if len(numeros) == 11:
        return "55" + numeros

    return numeros

# ==============================================================================
# INTEGRACÃO 1: BUSCAR APENAS O TELEFONE NO BITRIX24
# ==============================================================================
def obter_telefone_bitrix(deal_id):
    """Consulta o Bitrix usando o ID do Negócio para retornar o WhatsApp do cliente."""
    if not deal_id:
        return None

    if not WEBHOOK_URL or not str(WEBHOOK_URL).startswith("http"):
        print("   ⚠️ BITRIX_WEBHOOK_URL não configurada ou inválida nas Secrets!", flush=True)
        return None

    try:
        base_url = WEBHOOK_URL.rstrip('/')
        url_deal = f"{base_url}/crm.deal.get.json"
        res_deal = requests.get(url_deal, params={"id": deal_id}, timeout=10)

        if res_deal.status_code != 200:
            print(f"   ⚠️ Bitrix retornou HTTP {res_deal.status_code} ao buscar Negócio #{deal_id}", flush=True)
            return None

        data_deal = res_deal.json()
        contact_id = data_deal.get("result", {}).get("CONTACT_ID")

        if not contact_id:
            print(f"   ⚠️ Negócio #{deal_id} sem Contato vinculado.", flush=True)
            return None

        url_contact = f"{base_url}/crm.contact.get.json"
        res_contact = requests.get(url_contact, params={"id": contact_id}, timeout=10)

        if res_contact.status_code != 200:
            print(f"   ⚠️ Bitrix retornou HTTP {res_contact.status_code} ao buscar Contato #{contact_id}", flush=True)
            return None

        data_contact = res_contact.json()
        phones = data_contact.get("result", {}).get("PHONE", [])

        if phones and len(phones) > 0:
            return limpar_telefone(phones[0].get("VALUE"))

        print(f"   ⚠️ Contato #{contact_id} sem telefone cadastrado.", flush=True)
        return None
    except Exception as e:
        print(f"   ⚠️ Erro ao consultar telefone no Bitrix: {type(e).__name__}", flush=True)
        return None

# ==============================================================================
# INTEGRACÃO 2: CRIAR TAREFA DE ALERTA SE HOUVER ERRO/SLA
# ==============================================================================
def criar_tarefa_bitrix(deal_id, titulo, descricao, responsavel_id=71104):
    """Cria uma tarefa urgente no Bitrix24 apenas quando algo dá errado."""
    if not deal_id or not WEBHOOK_URL or not str(WEBHOOK_URL).startswith("http"):
        return

    base_url = WEBHOOK_URL.rstrip('/')
    url = f"{base_url}/tasks.task.add.json"
    prazo_hoje = datetime.now().strftime("%Y-%m-%d 18:00:00")

    payload = {
        "fields": {
            "TITLE": titulo,
            "DESCRIPTION": descricao,
            "RESPONSIBLE_ID": responsavel_id,
            "PRIORITY": 2,  
            "DEADLINE": prazo_hoje,
            "UF_CRM_TASK": [f"D_{deal_id}"]
        }
    }
    try:
        res = requests.post(url, json=payload, timeout=10)
        if res.status_code == 200:
            print(f"   🚨 Tarefa de Alerta gerada no Bitrix24: '{titulo}'", flush=True)
        else:
            print(f"   ⚠️ Falha ao criar tarefa no Bitrix (HTTP {res.status_code})", flush=True)
    except Exception as e:
        print(f"   ⚠️ Erro ao gerar tarefa no Bitrix: {type(e).__name__}", flush=True)

# ==============================================================================
# INTEGRAÇÃO 3: ANDAR COM O CARD DO PASSAPORTE (SPA 1060) QUANDO O ENVELOPE É ENTREGUE
# ==============================================================================
# Só move o card; não manda mensagem (o SMS dessas etapas foi tirado do Bitrix em 02/12/2026)
# e nunca finaliza. Só avança: card fora das etapas de origem (já adiante ou em outra fase) fica onde está.
# funil -> trecho entregue -> (etapa destino, etapas de origem permitidas)
_ENVIO_34 = ("DT1060_34:UC_5JK4VC", "DT1060_34:UC_77TKOB")   # -18: Preparando Envio, Acompanhando Envios
_ENVIO_36 = ("DT1060_36:UC_WWJNV7", "DT1060_36:UC_459Q7S")   # +18: idem
MOVER_CARD = {
    34: {  # Passaporte -18
        "CLIENTE_CONSULADO": ("DT1060_34:UC_1I399P", _ENVIO_34),  # -> Acompanhando Emissão
        "CONSULADO_CLIENTE": ("DT1060_34:UC_8QR4VO",              # -> Confirmando Recebimento
                              _ENVIO_34 + ("DT1060_34:UC_1I399P", "DT1060_34:UC_D3226Y")),
    },
    36: {  # Passaporte +18
        "CLIENTE_CONSULADO": ("DT1060_36:UC_216475", _ENVIO_36),
        "CONSULADO_CLIENTE": ("DT1060_36:UC_ZA2658",
                              _ENVIO_36 + ("DT1060_36:UC_216475", "DT1060_36:UC_9E3Y0T")),
    },
}


def etapa_destino(categoria, etapa_atual, trecho):
    """Etapa para onde o card vai quando o trecho é entregue, ou None (não mexe). Função pura (testável)."""
    regra = MOVER_CARD.get(int(categoria or 0), {}).get(trecho)
    if not regra or etapa_atual not in regra[1]:
        return None
    return regra[0]


def mover_card_passaporte(deal_id, tipo_envio):
    """Envelope entregue: avança o card de passaporte do pedido. Falha só vira log (o rastreio segue)."""
    trecho = classificar_envio(tipo_envio)
    if not deal_id or trecho not in ("CLIENTE_CONSULADO", "CONSULADO_CLIENTE"):
        return
    if not WEBHOOK_URL or not str(WEBHOOK_URL).startswith("http"):
        return
    base_url = WEBHOOK_URL.rstrip('/')
    try:
        res = requests.post(f"{base_url}/crm.item.list.json", json={
            "entityTypeId": 1060, "filter": {"parentId2": int(deal_id), "categoryId": list(MOVER_CARD)},
            "select": ["id", "categoryId", "stageId"]}, timeout=10)
        cards = res.json().get("result", {}).get("items", [])
        for card in cards:
            alvo = etapa_destino(card["categoryId"], card["stageId"], trecho)
            if not alvo:
                print(f"   ⏭️ Card {card['id']} do Negócio #{deal_id} em {card['stageId']}: não mexo.", flush=True)
                continue
            r = requests.post(f"{base_url}/crm.item.update.json", json={
                "entityTypeId": 1060, "id": card["id"], "fields": {"stageId": alvo}}, timeout=10)
            ok = r.status_code == 200 and "error" not in r.json()
            print(f"   {'➡️' if ok else '⚠️ Falhou:'} Card {card['id']} do Negócio #{deal_id}: "
                  f"{card['stageId']} -> {alvo}", flush=True)
    except Exception as e:
        print(f"   ⚠️ Não movi o card do Negócio #{deal_id}: {type(e).__name__}", flush=True)

# ==============================================================================
# DISPARO DIRETO DO WHATSAPP (WHATCRM)
# ==============================================================================
def whatsapp_conectado():
    """A instância tem sessão de WhatsApp? Se a consulta falhar, responde True (o envio decide)."""
    try:
        status = requests.get(f"{WHATCRM_BASE}/status", headers=WHATCRM_HEADERS, timeout=10).json()
    except Exception:
        return True
    # Sem sessão o WhatCRM responde "init"; com sessão, "authenticated".
    return status.get("accountStatus") == "authenticated"


def enviar_whatsapp_direto(telefone, mensagem):
    """Dispara a mensagem diretamente via WhatCRM. Devolve True se o WhatCRM aceitou o envio."""
    if not telefone: return False

    if not whatsapp_conectado():
        print("   ⚠️ WhatCRM sem sessão de WhatsApp (número desconectado): mensagem não enviada.", flush=True)
        return False

    payload = {
        "chatId": f"{telefone}@c.us",
        "body": mensagem
    }

    try:
        res = requests.post(WHATCRM_URL, json=payload, headers=WHATCRM_HEADERS, timeout=10)
        if res.status_code in [200, 201]:
            print(f"   💬 WhatsApp enviado via WhatCRM para ...{str(telefone)[-4:]}!", flush=True)
            return True
        print(f"   ⚠️ Falha WhatCRM ({res.status_code}): {res.text}", flush=True)
    except Exception as e:
        print(f"   ⚠️ Erro de conexão com WhatCRM: {e}", flush=True)
    return False

# ==============================================================================
# ENGINE DE REGRAS E PREDICADOS
# ==============================================================================
# Se o status ANTERIOR (da planilha) já começava com um destes, o envelope já saiu do pré-envio.
PREFIXOS_JA_EM_MOVIMENTO = ("TRANSIT", "DELIVERED", "RETURNED", "FAILURE")

# Aviso que falhou fica na coluna WHATSAPP PENDENTE da planilha ("evento|data") e é reenviado a cada ciclo.
COL_PENDENTE = "WHATSAPP PENDENTE"
DIAS_REENVIO = 2  # depois disso a mensagem ("chegou hoje") já não serve: vira tarefa para avisar à mão


def evento_whatsapp(novo_status, status_anterior):
    """"coleta", "entrega" ou None para uma mudança de status. Função pura (testável).

    "coleta" = PRIMEIRA vez que o rastreio sai do pré-envio e vira TRANSIT (qualquer texto do USPS:
               "USPS in possession of item", "Accepted at...", "Picked Up"...). Só dispara uma vez.
    "entrega" = quando vira DELIVERED (e não repete se já estava entregue).
    """
    status_upper = str(novo_status).upper().strip()
    anterior_upper = str(status_anterior).upper().strip()
    if "DELIVERED" in status_upper:
        return None if anterior_upper.startswith("DELIVERED") else "entrega"
    if status_upper.startswith("TRANSIT"):
        return None if anterior_upper.startswith(PREFIXOS_JA_EM_MOVIMENTO) else "coleta"
    return None


def avisar_cliente(deal_id, tipo_envio, evento):
    """Manda o aviso do evento. False só quando o envio falhou (vale tentar de novo)."""
    trecho = classificar_envio(tipo_envio)
    msg = REGRAS_WHATSAPP.get(trecho, {}).get(evento)
    if not msg:
        print(f"   🔕 Tipo '{tipo_envio}' ({trecho}), evento '{evento}': sem WhatsApp ao cliente.", flush=True)
        return True
    telefone = obter_telefone_bitrix(deal_id)
    return not telefone or enviar_whatsapp_direto(telefone, msg)


def pendencia(pendente, hoje=None):
    """Lê a célula "evento|AAAA-MM-DD": devolve (evento, venceu). Função pura (testável)."""
    evento, _, desde = str(pendente).strip().partition("|")
    try:
        dias = ((hoje or agora_br().date()) - date.fromisoformat(desde)).days
    except ValueError:
        return evento, True  # célula ilegível: não manda às cegas
    return evento, dias > DIAS_REENVIO


def reenviar_pendente(deal_id, tipo_envio, pendente):
    """Tenta de novo o aviso que falhou. Devolve o novo valor da célula ("" = resolvido)."""
    evento, venceu = pendencia(pendente)
    if venceu:
        criar_tarefa_bitrix(
            deal_id,
            f"📵 CLIENTE NÃO AVISADO ({evento}): {tipo_envio} - Negócio #{deal_id}",
            f"O WhatsApp de {evento} do envio {tipo_envio} do pedido #{deal_id} falhou por mais de"
            f" {DIAS_REENVIO} dias (número desconectado?). O sistema parou de tentar. Avise o cliente manualmente.",
        )
        return ""
    print(f"   🔁 Reenviando WhatsApp pendente ({evento}) do Negócio #{deal_id}...", flush=True)
    return "" if avisar_cliente(deal_id, tipo_envio, evento) else pendente


def processar_regras_automacao(deal_id, novo_status, tipo_envio="IDA", data_evento_str=None, status_anterior=""):
    """Devolve (evento, enviado): o aviso que a mudança pede e se ele saiu."""
    status_upper = str(novo_status).upper().strip()
    tipo_envio = str(tipo_envio).upper().strip()

    # REGRA 1: EXCEÇÕES E FALHAS USPS -> Criar Tarefa no Bitrix
    if any(palavra in status_upper for palavra in PALAVRAS_ERRO):
        titulo = f"⚠️ EXCEÇÃO USPS: Negócio #{deal_id} ({tipo_envio})"
        descricao = f"O rastreio do Negócio #{deal_id} apresentou uma falha:\nStatus: {novo_status}"
        criar_tarefa_bitrix(deal_id, titulo, descricao)
        return None, True

    # REGRA 2: DISPARO DE WHATSAPP (depende do trecho do envio)
    evento = evento_whatsapp(novo_status, status_anterior)
    return evento, not evento or avisar_cliente(deal_id, tipo_envio, evento)

# ==============================================================================
# SLA: TAREFA NO BITRIX QUANDO O ENVIO PASSA DO PRAZO (checado em TODO ciclo)
# ==============================================================================
# trecho -> (dias, a partir de quando conta)
#   "saida"   = 1º evento da USPS depois do pré-envio (tempo parado em PRE_TRANSIT não conta)
#   "criacao" = coluna DATA (passaporte: a etiqueta fica em pré-envio até o consulado postar)
# Trecho fora daqui (RETORNO interno, D55 - DPT etc.) não tem prazo.
PRAZOS_SLA = {
    "ESCRITORIO_CLIENTE": (7, "saida"),
    "RETORNO": (30, "saida"),
    "CLIENTE_CONSULADO": (10, "saida"),
    "CONSULADO_CLIENTE": (70, "criacao"),
}

LINK_RASTREIO_USPS = "https://tools.usps.com/go/TrackConfirmAction?tLabels="

def tarefa_sla_existe(deal_id, rastreio, marca="ALERTA (+"):
    """Já existe tarefa de alerta (título com `marca`) deste rastreio no negócio? Na dúvida responde True (não duplica).

    Procura nas tarefas de alerta do negócio: o rastreio aparece no título (tarefas antigas)
    ou no link da descrição (tarefas novas).
    """
    try:
        res = requests.post(
            f"{WEBHOOK_URL.rstrip('/')}/tasks.task.list.json",
            json={"filter": {"UF_CRM_TASK": f"D_{deal_id}", "%TITLE": marca},
                  "select": ["ID", "TITLE", "DESCRIPTION"]},
            timeout=10,
        )
        res.raise_for_status()
        tarefas = res.json().get("result", {}).get("tasks", [])
        return any(rastreio in f"{t.get('title', '')} {t.get('description', '')}" for t in tarefas)
    except Exception as e:
        print(f"   ⚠️ Não consegui checar tarefas de SLA no Bitrix ({type(e).__name__}); alerta adiado.", flush=True)
        return True

def dias_atrasado(tipo_envio, status, data_saida, data_criacao_str, agora=None):
    """Devolve (prazo, dias) se o envio estourou o prazo, senão None. Função pura (testável)."""
    status_upper = str(status).upper()
    if "DELIVERED" in status_upper or any(p in status_upper for p in PALAVRAS_ERRO):
        return None  # entregue, ou a exceção da USPS já gerou tarefa própria
    regra = PRAZOS_SLA.get(classificar_envio(tipo_envio))
    if not regra:
        return None
    prazo, base = regra
    agora = agora or datetime.now(timezone.utc)
    if base == "saida":
        inicio = data_saida
    else:
        try:
            inicio = datetime.fromisoformat(str(data_criacao_str).strip()).replace(tzinfo=FUSO_BR)
        except ValueError:
            return None
    if not inicio:
        return None  # ainda em pré-envio
    dias = (agora - inicio).days
    return (prazo, dias) if dias > prazo else None

def verificar_sla(deal_id, rastreio, tipo_envio, status, data_saida, data_criacao_str):
    atraso = dias_atrasado(tipo_envio, status, data_saida, data_criacao_str)
    if not atraso or not deal_id or tarefa_sla_existe(deal_id, rastreio):
        return
    prazo, dias = atraso
    criar_tarefa_bitrix(
        deal_id,
        f"⚠️ ALERTA (+{prazo} dias): {tipo_envio} - Negócio #{deal_id}",
        f"Envio {tipo_envio} sem entrega há {dias} dias (prazo: {prazo}).\nStatus atual: {status}"
        f"\nRastreio: {LINK_RASTREIO_USPS}{rastreio}",
    )

# ==============================================================================
# ETIQUETA PARADA (USPS: vale 30 dias após a compra, com tolerância na prática; Shippo: reembolso até 90 dias)
# ==============================================================================
DIAS_AVISO_PARADA = 30        # tarefa: 30 dias em pré-envio, sem nenhuma movimentação
DIAS_REEMBOLSO_AUTO = 87      # 3 dias antes do prazo final da Shippo (90 dias): pede o reembolso sozinho
LIMITE_REEMBOLSOS_CICLO = 10  # o reembolso é irreversível: trava contra reembolso em massa por engano
# O aviso só vale para etiqueta que completa os 30 dias a partir desta data
# (as que já estavam paradas quando a regra entrou não geram tarefa).
INICIO_AVISO_PARADA = date(2026, 11, 24)
MARCA_AVISO_PARADA = "SEM POSTAGEM"


def fase_validade(status, data_criacao_str, tipo_envio="", hoje=None):
    """"aviso", "reembolso" ou None para uma etiqueta ainda não postada. Função pura (testável)."""
    if not str(status).upper().startswith("PRE TRANSIT"):
        return None  # postada, entregue ou sem resposta da USPS
    try:
        compra = datetime.fromisoformat(str(data_criacao_str).strip()).date()
    except ValueError:
        return None
    idade = ((hoje or agora_br().date()) - compra).days
    if idade >= DIAS_REEMBOLSO_AUTO:
        return "reembolso"
    if (
        idade >= DIAS_AVISO_PARADA
        and compra + timedelta(days=DIAS_AVISO_PARADA) >= INICIO_AVISO_PARADA
        # Consulado -> Cliente fica em pré-envio até o consulado postar: já tem o alerta de 70 dias
        and classificar_envio(tipo_envio) != "CONSULADO_CLIENTE"
    ):
        return "aviso"
    return None


# Etiqueta cancelada: só avisa o cliente nos trechos em que é ele quem posta.
MSG_CANCELADA = {
    "RETORNO": (
        "A etiqueta de retorno do seu pedido {pedido} (rastreio final {final}) não foi postada dentro do prazo e foi cancelada."
        "\n\nPor favor, não utilize mais essa etiqueta: os Correios podem recusar ou devolver o envelope."
        "\n\nSe você ainda precisa enviar os documentos para o nosso escritório, responda esta mensagem e emitimos uma nova etiqueta."
    ),
    "CLIENTE_CONSULADO": (
        "A etiqueta para envio dos seus documentos ao consulado, do pedido {pedido} (rastreio final {final}),"
        " não foi postada dentro do prazo e foi cancelada."
        "\n\nPor favor, não utilize mais essa etiqueta: o envelope pode ser recusado ou devolvido pelos Correios."
        "\n\nSe você ainda vai enviar os documentos ao consulado, responda esta mensagem e emitimos uma nova etiqueta."
    ),
}


def mensagem_cancelamento(tipo_envio, nome, pedido, rastreio):
    """Texto do WhatsApp da etiqueta cancelada, ou None se o trecho não avisa o cliente. Função pura (testável)."""
    corpo = MSG_CANCELADA.get(classificar_envio(tipo_envio))
    if not corpo:
        return None
    primeiro = str(nome).split()[0].title() if str(nome).strip() else ""
    saudacao = f"Olá, {primeiro}! Tudo bem?" if primeiro else "Olá! Tudo bem?"
    return f"{saudacao}\n\n{corpo.format(pedido=pedido, final=rastreio[-4:])}"


def ida_postada(pedido, compras):
    """A ida do pedido chegou a sair? True = sim; False = tem ida, nenhuma postada; None = pedido sem ida na Shippo.

    `compras`: transações da Shippo (referência = "<pedido> <tipo>"). Função pura (testável).
    """
    status = [
        tx.get("tracking_status")
        for tx in compras
        if tx.get("status") != "ERROR"
        and (tx.get("metadata") or "").partition(" ")[0] == str(pedido)
        and classificar_envio((tx.get("metadata") or "").partition(" ")[2]) == "ESCRITORIO_CLIENTE"
    ]
    if not status:
        return None
    return any(s in ("TRANSIT", "DELIVERED") for s in status)


def avisar_validade(deal_id, rastreio, tipo_envio, nome, data_criacao_str):
    """Tarefa única por etiqueta: 30 dias comprada e ninguém postou."""
    if not deal_id or tarefa_sla_existe(deal_id, rastreio, MARCA_AVISO_PARADA):
        return
    compra = datetime.fromisoformat(str(data_criacao_str).strip()).date()
    reembolso = compra + timedelta(days=DIAS_REEMBOLSO_AUTO)
    criar_tarefa_bitrix(
        deal_id,
        f"⏳ ETIQUETA {DIAS_AVISO_PARADA} DIAS {MARCA_AVISO_PARADA}: {tipo_envio} - Negócio #{deal_id}",
        f"A etiqueta {tipo_envio} do pedido #{deal_id} ({nome}) foi comprada em {compra:%d/%m/%Y}"
        f" e está há {(agora_br().date() - compra).days} dias sem nenhuma movimentação na USPS."
        "\nA validade oficial é de 30 dias. Depois disso a USPS costuma aceitar, mas sem garantia."
        "\nSe o envio ainda vai acontecer, cobre a postagem."
        f"\nSe continuar parada, o sistema pede o reembolso sozinho em {reembolso:%d/%m/%Y}"
        " e a etiqueta deixa de valer."
        f"\nRastreio: {LINK_RASTREIO_USPS}{rastreio}",
    )


def reembolsar_vencidas(vencidas, em_movimento=()):
    """Pede o reembolso das etiquetas nunca postadas, 3 dias antes do prazo da Shippo. `vencidas`: (rastreio, pedido, tipo, nome).

    Só as compradas pela Shippo; a consulta barra etiqueta com scan na USPS ou fora do prazo.
    `em_movimento`: (pedido, trecho) que já seguiu com outra etiqueta; nesses o cliente não recebe o aviso.
    Também não recebe se a ida do pedido nunca foi postada (a etiqueta nem chegou até ele).
    """
    import emissao_shippo as emi

    try:
        recentes = emi.compras_recentes()
    except Exception as e:
        print(f"   ⚠️ Não consegui buscar as compras na Shippo ({type(e).__name__}); reembolso adiado.", flush=True)
        return
    compras = {tx.get("tracking_number"): tx for tx in recentes if tx.get("status") == "SUCCESS"}
    feitos = 0
    for rastreio, deal_id, tipo_envio, nome in vencidas:
        if feitos >= LIMITE_REEMBOLSOS_CICLO:
            print("   ⏸️ Limite de reembolsos do ciclo atingido; o restante fica para o próximo.", flush=True)
            break
        if rastreio not in compras:
            continue  # não foi comprada pela Shippo (ou tem mais de 90 dias)
        try:
            c = emi.consultar_reembolso(rastreio, compras[rastreio])
            if c["bloqueio"]:
                print(f"   ⏭️ Sem reembolso #{deal_id} {tipo_envio} (…{rastreio[-4:]}): {c['bloqueio']}", flush=True)
                continue
            status = emi.reembolsar_e_registrar(c, deal_id, nome, tipo_envio)
        except Exception as e:
            print(f"   ⚠️ Falha no reembolso #{deal_id} {tipo_envio} (…{rastreio[-4:]}): {type(e).__name__}", flush=True)
            continue
        if status == "ERROR":
            print(f"   ⏭️ A Shippo recusou o reembolso #{deal_id} {tipo_envio} (…{rastreio[-4:]}).", flush=True)
            continue
        feitos += 1
        print(f"   ↩️ Etiqueta não usada reembolsada: #{deal_id} {tipo_envio} (…{rastreio[-4:]}), US$ {c['valor']:.2f} ({status})", flush=True)
        mensagem = mensagem_cancelamento(tipo_envio, nome, deal_id, rastreio)
        if not mensagem:
            aviso_cliente = "O cliente não foi avisado (esse tipo de envio não tem aviso)."
        elif (deal_id, classificar_envio(tipo_envio)) in em_movimento:
            aviso_cliente = "O cliente não foi avisado: o pedido já seguiu com outra etiqueta do mesmo tipo."
        elif ida_postada(deal_id, recentes) is False:
            aviso_cliente = "O cliente não foi avisado: a ida deste pedido nunca foi postada."
        elif telefone := obter_telefone_bitrix(deal_id):
            if enviar_whatsapp_direto(telefone, mensagem):
                aviso_cliente = "O cliente foi avisado por WhatsApp que a etiqueta foi cancelada."
            else:
                aviso_cliente = "O cliente NÃO foi avisado (falha no WhatsApp). Avise manualmente."
        else:
            aviso_cliente = "O cliente NÃO foi avisado (sem telefone no Bitrix). Avise manualmente."
        criar_tarefa_bitrix(
            deal_id,
            f"↩️ ETIQUETA NÃO USADA E REEMBOLSADA: {tipo_envio} - Negócio #{deal_id}",
            f"A etiqueta {tipo_envio} do pedido #{deal_id} ({nome}), comprada em {c['criada']},"
            f" não foi postada em {DIAS_REEMBOLSO_AUTO} dias."
            f"\nPara não perder o valor (a Shippo só reembolsa até 90 dias), o sistema pediu o reembolso de US$ {c['valor']:.2f} à Shippo. O crédito entra na próxima fatura."
            "\nNÃO use mais essa etiqueta: a USPS pode confiscar o envelope."
            "\nSe o envio ainda for necessário, emita uma etiqueta nova."
            f"\n{aviso_cliente}"
            f"\nRastreio cancelado: {LINK_RASTREIO_USPS}{rastreio}",
        )


# ==============================================================================
# CONSULTAS SHIPPO E PLANILHA
# ==============================================================================
def extrair_apenas_numeros_rastreio(texto):
    if not texto: return ""
    numeros = re.findall(r'\d{15,30}', str(texto))
    return numeros[0] if numeros else str(texto).strip()

def consultar_shippo(tracking_code):
    shippo_key = obter_shippo_key()
    if not shippo_key: return None, None, None, None

    url = "https://api.goshippo.com/tracks/"
    headers = {"Authorization": f"ShippoToken {shippo_key}", "Content-Type": "application/json"}
    payload = {"carrier": "usps", "tracking_number": tracking_code}

    try:
        response = requests.post(url, json=payload, headers=headers, timeout=10)
        if response.status_code in [200, 201]:
            data = response.json() or {}
            tracking_status = data.get("tracking_status") or {}
            status_macro = str(tracking_status.get("status", "")).replace("_", " ").title()
            detalhe = tracking_status.get("status_details", "")
            data_iso = tracking_status.get("status_date", "")

            data_status = None
            if data_iso:
                try:
                    dt_obj = datetime.fromisoformat(str(data_iso).replace("Z", "+00:00"))
                    data_evento = dt_obj.astimezone(FUSO_BR).strftime("%Y-%m-%d %H:%M")
                    data_status = dt_obj
                except Exception:
                    data_evento = str(data_iso)
            else:
                data_evento = agora_br().strftime("%Y-%m-%d %H:%M")

            # 1º evento fora do pré-envio = quando a USPS recebeu o envelope (base do SLA)
            data_saida = min(
                (
                    datetime.fromisoformat(str(e["status_date"]).replace("Z", "+00:00"))
                    for e in data.get("tracking_history") or []
                    if e.get("status_date") and e.get("status") not in ("PRE_TRANSIT", "UNKNOWN")
                ),
                default=None,
            )

            status_final = f"{status_macro} - {detalhe}" if detalhe else status_macro
            return (
                status_final if status_macro else "AGUARDANDO ATUALIZAR STATUS",
                data_evento, data_saida, data_status,
            )
        return None, None, None, None
    except Exception:
        return None, None, None, None

# Entregue há mais de N dias sai da planilha do painel (a auditoria guarda a compra)
DIAS_MANTER_ENTREGUE = 15
LIMITE_EXCLUSOES_CICLO = 30  # o restante sai nos próximos ciclos (cota do Google Sheets)

def rodar_monitoramento():
    print("\n🚀 INICIANDO MONITORAMENTO AUTOMÁTICO (SHIPPO + WHATCRM)...", flush=True)
    sheet = conectar_planilha()
    if not sheet: return

    try:
        valores = sheet.get_all_values()
        if not valores or len(valores) <= 1: return
        cabecalho = [str(c).upper().strip() for c in valores[0]]
    except Exception as e:
        print(f"❌ Erro ao ler planilha: {e}", flush=True)
        return

    idx_status = next((i + 1 for i, c in enumerate(cabecalho) if "STATUS" in c), 7)
    idx_atualizacao = next((i + 1 for i, c in enumerate(cabecalho) if "ATUALIZA" in c), 8)
    idx_rastreio = next((i + 1 for i, c in enumerate(cabecalho) if "RASTREIO" in c), 5)
    idx_nome = next((i + 1 for i, c in enumerate(cabecalho) if "NOME" in c), 4)
    idx_deal = next((i + 1 for i, c in enumerate(cabecalho) if "ID" in c or "DEAL" in c or "NEGOCIO" in c), None)
    idx_tipo = next((i + 1 for i, c in enumerate(cabecalho) if "TIPO" in c or "ENVIO" in c), None)
    idx_data = next((i + 1 for i, c in enumerate(cabecalho) if c == "DATA"), None)
    idx_pendente = next((i + 1 for i, c in enumerate(cabecalho) if "PENDENTE" in c), None)
    if not idx_pendente:  # primeira execução: cria a coluna no fim
        idx_pendente = len(cabecalho) + 1
        sheet.update_cell(1, idx_pendente, COL_PENDENTE)

    linhas = valores[1:]
    mudancas = 0
    entregues_antigos = []  # (rastreio, pedido, tipo)
    vencidas = []  # (rastreio, pedido, tipo, nome)
    # ponytail: só enxerga o painel (entregue sai após 15 dias); cruzar com a auditoria se aparecer aviso indevido
    em_movimento = set()  # (pedido, trecho) com etiqueta já postada
    for index, row in enumerate(linhas, start=2):
        if len(row) < idx_rastreio: continue
        
        rastreio = str(row[idx_rastreio - 1])
        status_atual = str(row[idx_status - 1]).strip() if len(row) >= idx_status else ""
        nome = str(row[idx_nome - 1]) if len(row) >= idx_nome else "Cliente"
        deal_id = str(row[idx_deal - 1]).strip() if idx_deal and len(row) >= idx_deal else ""
        tipo_envio = str(row[idx_tipo - 1]).strip() if idx_tipo and len(row) >= idx_tipo else "IDA"
        data_criacao = str(row[idx_data - 1]).strip() if idx_data and len(row) >= idx_data else ""
        pendente = str(row[idx_pendente - 1]).strip() if len(row) >= idx_pendente else ""
        novo_pendente = pendente

        tracking_code = extrair_apenas_numeros_rastreio(rastreio)
        if not tracking_code: continue

        print(f"🔎 Checando linha {index}...", flush=True)
        novo_status, data_evento, data_saida, data_status = consultar_shippo(tracking_code)

        if novo_status and novo_status.upper() != status_atual.upper():
            print(f"   ✨ Mudança Detectada: '{status_atual}' ➔ '{novo_status}'", flush=True)
            
            # 1. Atualiza Planilha
            sheet.update_cell(index, idx_status, novo_status)
            sheet.update_cell(index, idx_atualizacao, data_evento)
            mudancas += 1
            
            # 2. Executa Disparo de WhatsApp e/ou Alertas de Erro
            if deal_id:
                evento, enviado = processar_regras_automacao(deal_id, novo_status, tipo_envio, data_evento, status_atual)
                if evento:  # aviso novo substitui o pendente antigo (coleta atrasada não sai depois da entrega)
                    novo_pendente = "" if enviado else f"{evento}|{agora_br():%Y-%m-%d}"
                if evento == "entrega":
                    mover_card_passaporte(deal_id, tipo_envio)

        # 2b. Aviso que falhou num ciclo anterior: tenta de novo
        if pendente and novo_pendente == pendente and deal_id:
            novo_pendente = reenviar_pendente(deal_id, tipo_envio, pendente)
        if novo_pendente != pendente:
            sheet.update_cell(index, idx_pendente, novo_pendente)

        # 3. SLA: todo ciclo, mesmo sem mudança (envelope parado é justamente o caso do alerta)
        if novo_status:
            verificar_sla(deal_id, tracking_code, tipo_envio, novo_status, data_saida, data_criacao)

        # 4. Entregue há mais de 15 dias (data da entrega segundo a USPS): marca para sair do painel
        if (
            novo_status and "DELIVERED" in novo_status.upper() and data_status
            and (datetime.now(timezone.utc) - data_status).days > DIAS_MANTER_ENTREGUE
        ):
            entregues_antigos.append((tracking_code, deal_id, tipo_envio))

        # 5. Etiqueta parada: avisa aos 30 dias; sem postagem até 3 dias antes do prazo da Shippo, entra na fila do reembolso
        fase = fase_validade(novo_status, data_criacao, tipo_envio) if novo_status else None
        if novo_status and novo_status.upper().startswith(PREFIXOS_JA_EM_MOVIMENTO):
            em_movimento.add((deal_id, classificar_envio(tipo_envio)))
        if fase == "aviso":
            avisar_validade(deal_id, tracking_code, tipo_envio, nome, data_criacao)
        elif fase == "reembolso":
            vencidas.append((tracking_code, deal_id, tipo_envio, nome))

        time.sleep(0.2)

    if vencidas:
        reembolsar_vencidas(vencidas, em_movimento)

    if entregues_antigos:
        from sheets import deletar_envios_sheets

        lote = entregues_antigos[:LIMITE_EXCLUSOES_CICLO]
        nao_apagados = set(deletar_envios_sheets([r for r, _, _ in lote], pausa=1))
        for rastreio, pedido, tipo in lote:
            if rastreio not in nao_apagados:
                print(f"   🗑️ Entregue há +{DIAS_MANTER_ENTREGUE} dias, saiu do painel: #{pedido} {tipo} (…{rastreio[-4:]})", flush=True)
        print(f"🧹 {len(lote) - len(nao_apagados)} linhas entregues removidas do painel.", flush=True)

    print(f"✅ Monitoramento concluído! {mudancas} etiquetas atualizadas.", flush=True)
   
if __name__ == "__main__":
    # EXECUÇÃO DE PRODUÇÃO
    rodar_monitoramento()

    # DEAL_ID_TESTE = "86994"
    # SEU_TELEFONE = "5583991573227"  # O teu número de teste
    #
    # print(
    #     f"\n🧪 INICIANDO TESTE CONTROLADO DA NOVA VERSÃO (NEGÓCIO"
    #     f" #{DEAL_ID_TESTE})...\n"
    # )
    #
    # # 1. Testar se o Python consegue ir ao Bitrix capturar o telefone
    # print("1️⃣ A buscar o telefone do contacto no Bitrix24...")
    # tel_bitrix = obter_telefone_bitrix(DEAL_ID_TESTE)
    # print(f"   📞 Telefone retornado pela API do Bitrix: {tel_bitrix}")
    #
    # # Se a API não retornar telefone (ou se quiseres garantir), usa o SEU_TELEFONE
    # tel_destino = tel_bitrix if tel_bitrix else SEU_TELEFONE
    # print(f"   🎯 O WhatsApp de teste será enviado para: {tel_destino}\n")
    #
    # # 2. Testar o disparo direto via WhatCRM
    # print("2️⃣ A disparar mensagem de teste de postagem via WhatCRM...")
    # mensagem_teste = (
    #     "🧪 TESTE DA NOVA VERSÃO: O teu envelope foi coletado pela USPS e já"
    #     " está a caminho! 🚚💨 (Disparo 100% Python)"
    # )
    #
    # enviar_whatsapp_direto(tel_destino, mensagem_teste)
    #
    # print(
    #     "\n🏁 Teste concluído! Dá uma olhada no teu WhatsApp para confirmar o"
    #     " recebimento!"
    # )