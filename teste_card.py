"""Regra de mover o card de passaporte na entrega. Rodar: python teste_card.py"""
from tracker import classificar_envio, etapa_destino

CC, CCLI = "CLIENTE_CONSULADO", "CONSULADO_CLIENTE"

# +18: chegou no consulado -> Acompanhando Emissão (de Preparando Envio ou Acompanhando Envios)
assert etapa_destino(36, "DT1060_36:UC_459Q7S", CC) == "DT1060_36:UC_216475"
assert etapa_destino("36", "DT1060_36:UC_WWJNV7", CC) == "DT1060_36:UC_216475"
# +18: chegou no cliente -> Confirmando Recebimento (inclusive vindo de Acompanhando Emissão e da etapa "-")
assert etapa_destino(36, "DT1060_36:UC_216475", CCLI) == "DT1060_36:UC_ZA2658"
assert etapa_destino(36, "DT1060_36:UC_9E3Y0T", CCLI) == "DT1060_36:UC_ZA2658"
# -18: mesmas regras
assert etapa_destino(34, "DT1060_34:UC_77TKOB", CC) == "DT1060_34:UC_1I399P"
assert etapa_destino(34, "DT1060_34:UC_1I399P", CCLI) == "DT1060_34:UC_8QR4VO"

# Nunca volta, nunca finaliza, não mexe em etapa fora da fase de envio
assert etapa_destino(36, "DT1060_36:UC_216475", CC) is None       # já adiante
assert etapa_destino(36, "DT1060_36:UC_ZA2658", CCLI) is None     # já em Confirmando
assert etapa_destino(36, "DT1060_36:SUCCESS", CCLI) is None       # finalizado
assert etapa_destino(36, "DT1060_36:UC_1K8U17", CC) is None       # ainda no e-consular
assert etapa_destino(36, "DT1060_36:UC_459Q7S", "ESCRITORIO_CLIENTE") is None
assert etapa_destino(38, "DT1060_38:NEW", CC) is None              # outro serviço (Título)
assert all(d not in ("DT1060_34:SUCCESS", "DT1060_36:SUCCESS")
           for c in (34, 36) for t in (CC, CCLI) for d in [etapa_destino(c, "x", t)])

# Tipos da planilha caem no trecho certo
assert classificar_envio("Cli - Con") == CC
assert classificar_envio("Cli - Con / Con - Cli") == CC
assert classificar_envio("Con - Cli") == CCLI
print("ok")
